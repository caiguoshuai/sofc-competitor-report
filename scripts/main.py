#!/usr/bin/env python3
from __future__ import annotations

import argparse
import html
import json
import mimetypes
import os
import re
import shutil
import smtplib
import sys
import time
import urllib.parse
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import feedparser
import requests
import trafilatura
import yaml
from bs4 import BeautifulSoup
from playwright.sync_api import Browser, BrowserContext, Error as PlaywrightError, Page, sync_playwright

TZ = ZoneInfo("Asia/Shanghai")
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/128.0 Safari/537.36"
)

NEWS_PATH_HINTS = (
    "/news", "/press", "/media", "/blog", "/article", "/stories",
    "/insights", "/updates", "/release", "/events",
)


@dataclass
class Candidate:
    competitor: str
    title: str
    url: str
    published: str = ""
    source: str = ""
    why_relevant: str = ""
    discovery_method: str = ""
    priority: int = 50


def slugify(value: str, max_len: int = 90) -> str:
    value = re.sub(r'[\\/:*?"<>|]', "_", value)
    value = re.sub(r"\s+", "_", value.strip())
    value = re.sub(r"_+", "_", value)
    return (value[:max_len] or "article").strip("_.")


def load_config(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def parse_date(value: str) -> datetime | None:
    if not value:
        return None
    value = value.strip()
    try:
        if value.endswith("Z"):
            return datetime.fromisoformat(value[:-1] + "+00:00")
        dt = datetime.fromisoformat(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        return None


def normalize_url(url: str) -> str:
    try:
        p = urllib.parse.urlsplit(url)
        query = urllib.parse.parse_qsl(p.query, keep_blank_values=True)
        query = [(k, v) for k, v in query if not k.lower().startswith("utm_")]
        return urllib.parse.urlunsplit(
            (p.scheme, p.netloc.lower(), p.path.rstrip("/"), urllib.parse.urlencode(query), "")
        )
    except Exception:
        return url


def candidate_title_from_url(url: str) -> str:
    path = urllib.parse.urlsplit(url).path.strip("/")
    if not path:
        return urllib.parse.urlsplit(url).netloc
    part = urllib.parse.unquote(path.split("/")[-1])
    part = re.sub(r"[-_]+", " ", part).strip()
    return part or url


def sitemap_urls(session: requests.Session, domain: str, lookback_days: int, max_sitemaps: int = 20) -> list[Candidate]:
    cutoff = datetime.now(timezone.utc) - timedelta(days=lookback_days + 1)
    queue = [f"https://{domain}/sitemap.xml"]
    try:
        robots = session.get(f"https://{domain}/robots.txt", timeout=15)
        if robots.ok:
            for line in robots.text.splitlines():
                if line.lower().startswith("sitemap:"):
                    sm = line.split(":", 1)[1].strip()
                    if sm.startswith("http") and sm not in queue:
                        queue.append(sm)
    except Exception:
        pass
    seen_maps: set[str] = set()
    out: list[Candidate] = []

    while queue and len(seen_maps) < max_sitemaps:
        url = queue.pop(0)
        if url in seen_maps:
            continue
        seen_maps.add(url)
        try:
            r = session.get(url, timeout=20)
            if r.status_code >= 400 or not r.content:
                continue
            root = ET.fromstring(r.content)
        except Exception:
            continue

        tag = root.tag.rsplit("}", 1)[-1].lower()
        if tag == "sitemapindex":
            children: list[tuple[str, str]] = []
            for node in root:
                loc = ""
                lastmod = ""
                for child in node:
                    ctag = child.tag.rsplit("}", 1)[-1].lower()
                    if ctag == "loc":
                        loc = (child.text or "").strip()
                    elif ctag == "lastmod":
                        lastmod = (child.text or "").strip()
                if not loc:
                    continue
                score = 0
                low = loc.lower()
                if any(h.strip("/") in low for h in ("news", "post", "blog", "press", "article", "story", "media")):
                    score += 10
                if lastmod:
                    dt = parse_date(lastmod)
                    if dt and dt >= cutoff:
                        score += 5
                children.append((loc, str(score)))
            children.sort(key=lambda x: int(x[1]), reverse=True)
            queue.extend(loc for loc, _ in children[:max_sitemaps])
            continue

        if tag != "urlset":
            continue

        for node in root:
            loc = ""
            lastmod = ""
            for child in node:
                ctag = child.tag.rsplit("}", 1)[-1].lower()
                if ctag == "loc":
                    loc = (child.text or "").strip()
                elif ctag == "lastmod":
                    lastmod = (child.text or "").strip()
            if not loc or domain not in urllib.parse.urlsplit(loc).netloc:
                continue
            dt = parse_date(lastmod)
            low = urllib.parse.urlsplit(loc).path.lower()
            recent = dt is not None and dt >= cutoff
            newsy = any(h in low for h in NEWS_PATH_HINTS)
            if not recent and not newsy:
                continue
            published = dt.date().isoformat() if dt else ""
            out.append(
                Candidate(
                    competitor="",
                    title=candidate_title_from_url(loc),
                    url=loc,
                    published=published,
                    source=domain,
                    why_relevant="官网 sitemap 中发现的近期页面" if recent else "官网 sitemap 新闻类页面（日期未知）",
                    discovery_method="official_sitemap",
                    priority=10 if recent else 45,
                )
            )

    return out


def discover_with_duckduckgo(session: requests.Session, competitor: dict[str, Any]) -> list[Candidate]:
    out: list[Candidate] = []
    for query in competitor.get("queries", []):
        try:
            r = session.get(
                "https://html.duckduckgo.com/html/",
                params={"q": query},
                timeout=25,
                headers={"Referer": "https://duckduckgo.com/"},
            )
            if r.status_code >= 400:
                continue
            soup = BeautifulSoup(r.text, "html.parser")
            for a in soup.select("a.result__a")[:10]:
                href = a.get("href", "")
                title = " ".join(a.stripped_strings)
                if not href or not title:
                    continue
                p = urllib.parse.urlsplit(href)
                if "duckduckgo.com" in p.netloc:
                    qs = urllib.parse.parse_qs(p.query)
                    href = urllib.parse.unquote(qs.get("uddg", [href])[0])
                if not href.startswith("http"):
                    continue
                out.append(
                    Candidate(
                        competitor=competitor["name"],
                        title=title,
                        url=href,
                        source=urllib.parse.urlsplit(href).netloc,
                        why_relevant=f"免费网页搜索命中：{query}",
                        discovery_method="duckduckgo_html",
                        priority=30,
                    )
                )
            time.sleep(0.6)
        except Exception as exc:
            print(f"[WARN] DuckDuckGo search failed for {query}: {exc}", file=sys.stderr)
    return out


def discover_with_rss(competitor: dict[str, Any], lookback_days: int) -> list[Candidate]:
    cutoff = datetime.now(timezone.utc) - timedelta(days=lookback_days + 1)
    result: list[Candidate] = []
    queries = list(competitor.get("queries", []))
    for domain in competitor.get("domains", []):
        queries.append(f"{competitor['name']} site:{domain}")

    for query in queries:
        rss_url = (
            "https://news.google.com/rss/search?q="
            + urllib.parse.quote(query)
            + "&hl=en-US&gl=US&ceid=US:en"
        )
        try:
            feed = feedparser.parse(rss_url)
            for entry in feed.entries[:20]:
                published = ""
                if getattr(entry, "published_parsed", None):
                    dt = datetime(*entry.published_parsed[:6], tzinfo=timezone.utc)
                    if dt < cutoff:
                        continue
                    published = dt.date().isoformat()
                result.append(
                    Candidate(
                        competitor=competitor["name"],
                        title=getattr(entry, "title", "").strip(),
                        url=getattr(entry, "link", "").strip(),
                        published=published,
                        source=getattr(getattr(entry, "source", None), "title", "") or "Google News",
                        why_relevant=f"Google News RSS 命中：{query}",
                        discovery_method="google_news_rss",
                        priority=40,
                    )
                )
        except Exception as exc:
            print(f"[WARN] RSS discovery failed for {query}: {exc}", file=sys.stderr)
    return result



def _source_date(text: str) -> str:
    """Best-effort date extraction from listing-card text."""
    if not text:
        return ""
    patterns = [
        r"\b(20\d{2})[-/.](\d{1,2})[-/.](\d{1,2})\b",
        r"\b(\d{1,2})[-/.](\d{1,2})[-/.](20\d{2})\b",
    ]
    for idx, pattern in enumerate(patterns):
        m = re.search(pattern, text)
        if not m:
            continue
        try:
            if idx == 0:
                y, mo, d = map(int, m.groups())
            else:
                d, mo, y = map(int, m.groups())
            return datetime(y, mo, d, tzinfo=timezone.utc).date().isoformat()
        except ValueError:
            pass
    months = {
        "january": 1, "february": 2, "march": 3, "april": 4,
        "may": 5, "june": 6, "july": 7, "august": 8,
        "september": 9, "october": 10, "november": 11, "december": 12,
        "jan": 1, "feb": 2, "mar": 3, "apr": 4, "jun": 6,
        "jul": 7, "aug": 8, "sep": 9, "sept": 9, "oct": 10,
        "nov": 11, "dec": 12,
    }
    m = re.search(
        r"\b(january|february|march|april|may|june|july|august|september|october|november|december|jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec)\s+(\d{1,2})(?:st|nd|rd|th)?[,]?\s+(20\d{2})\b",
        text,
        flags=re.I,
    )
    if m:
        try:
            return datetime(int(m.group(3)), months[m.group(1).lower()], int(m.group(2)), tzinfo=timezone.utc).date().isoformat()
        except ValueError:
            pass
    return ""


def discover_from_source_page(
    browser: Browser,
    competitor: dict[str, Any],
    source_cfg: dict[str, Any],
    lookback_days: int,
) -> list[Candidate]:
    """Open an explicitly curated listing page and turn its relevant links into candidates."""
    source_url = str(source_cfg.get("url", "")).strip()
    if not source_url:
        return []
    label = str(source_cfg.get("label") or urllib.parse.urlsplit(source_url).netloc)
    max_links = int(source_cfg.get("max_links", 12))
    require_keywords = bool(source_cfg.get("require_keywords", True))
    keywords = [str(x).lower() for x in source_cfg.get("keywords", competitor.get("relevance_keywords", [])) if str(x).strip()]
    allow_external = bool(source_cfg.get("allow_external", False))
    cutoff = datetime.now(timezone.utc) - timedelta(days=lookback_days + 1)
    root_host = urllib.parse.urlsplit(source_url).netloc.lower()

    context = browser.new_context(
        user_agent=USER_AGENT,
        viewport={"width": 1440, "height": 1000},
        locale="en-US",
        ignore_https_errors=True,
    )
    page = context.new_page()
    try:
        page.goto(source_url, wait_until="domcontentloaded", timeout=60000)
        try:
            page.wait_for_load_state("networkidle", timeout=10000)
        except Exception:
            pass
        auto_scroll(page)
        rows = page.evaluate(
            """() => [...document.querySelectorAll('a[href]')].map((a, i) => ({
              href: a.href,
              title: (a.innerText || a.textContent || a.getAttribute('aria-label') || '').trim(),
              context: ((a.closest('article,li,section,div') || a.parentElement)?.innerText || '').trim().slice(0, 1000),
              index: i
            }))"""
        )
    except Exception as exc:
        print(f"[WARN] Explicit source failed {source_url}: {exc}", file=sys.stderr)
        return []
    finally:
        try:
            context.close()
        except Exception:
            pass

    out: list[Candidate] = []
    seen: set[str] = set()
    for row in rows if isinstance(rows, list) else []:
        href = str(row.get("href", "")).strip()
        title = re.sub(r"\s+", " ", str(row.get("title", "")).strip())
        context_text = re.sub(r"\s+", " ", str(row.get("context", "")).strip())
        if not href.startswith("http") or normalize_url(href) == normalize_url(source_url):
            continue
        host = urllib.parse.urlsplit(href).netloc.lower()
        if not allow_external and host != root_host and not host.endswith("." + root_host):
            continue
        if not title or len(title) < 5:
            continue
        blob = f"{title} {href} {context_text}".lower()
        if require_keywords and keywords and not any(k in blob for k in keywords):
            continue
        key = normalize_url(href)
        if key in seen:
            continue
        published = _source_date(context_text)
        dt = parse_date(published)
        if dt and dt < cutoff:
            continue
        seen.add(key)
        idx = int(row.get("index") or 0)
        out.append(
            Candidate(
                competitor=competitor["name"],
                title=title[:240],
                url=href,
                published=published,
                source=label,
                why_relevant=f"指定信息源：{label}",
                discovery_method="explicit_source_page",
                priority=3 + min(idx // 8, 12),
            )
        )
        if len(out) >= max_links:
            break
    return out


def candidate_allowed(candidate: Candidate, competitor: dict[str, Any]) -> bool:
    """Cheap pre-archive noise filter; explicit curated sources are already filtered separately."""
    blob = f"{candidate.title} {candidate.url} {candidate.source}".lower()
    for token in competitor.get("exclude_keywords", []):
        if str(token).lower() in blob:
            return False
    if candidate.discovery_method == "official_sitemap" and not candidate.published:
        keywords = [str(x).lower() for x in competitor.get("relevance_keywords", [])]
        if keywords and not any(k in blob for k in keywords):
            return False
    return True


def dedupe(candidates: list[Candidate], limit: int) -> list[Candidate]:
    candidates = sorted(candidates, key=lambda c: (c.priority, c.published == "", c.title.lower()))
    seen_urls: set[str] = set()
    seen_titles: set[str] = set()
    out: list[Candidate] = []
    for item in candidates:
        if not item.title or not item.url:
            continue
        url_key = normalize_url(item.url)
        title_key = re.sub(r"\W+", "", item.title).lower()
        if url_key in seen_urls or (title_key and title_key in seen_titles):
            continue
        seen_urls.add(url_key)
        if title_key:
            seen_titles.add(title_key)
        out.append(item)
        if len(out) >= limit:
            break
    return out


def safe_ext(url: str, content_type: str) -> str:
    ext = Path(urllib.parse.urlsplit(url).path).suffix.lower()
    if ext in {".jpg", ".jpeg", ".png", ".webp", ".gif", ".svg", ".avif"}:
        return ext
    guessed = mimetypes.guess_extension((content_type or "").split(";")[0].strip()) or ".bin"
    return ".jpg" if guessed == ".jpe" else guessed


def auto_scroll(page: Page) -> None:
    try:
        page.evaluate(
            """async () => {
              const sleep = ms => new Promise(r => setTimeout(r, ms));
              let last = 0;
              for (let i = 0; i < 24; i++) {
                window.scrollBy(0, Math.max(700, window.innerHeight * 0.85));
                await sleep(250);
                const h = document.documentElement.scrollHeight;
                if (h === last && window.scrollY + window.innerHeight >= h - 10) break;
                last = h;
              }
              await sleep(800);
              window.scrollTo(0, 0);
              await sleep(300);
            }"""
        )
    except Exception:
        pass


def extract_image_urls(page: Page) -> list[dict[str, Any]]:
    try:
        rows = page.evaluate(
            """() => {
              const out = [];
              const seen = new Set();
              const push = (url, kind, w=0, h=0) => {
                if (!url || !/^https?:/i.test(url) || seen.has(url)) return;
                seen.add(url);
                out.push({url, kind, width: Number(w)||0, height: Number(h)||0});
              };

              document.querySelectorAll('meta[property="og:image"],meta[name="twitter:image"]').forEach(m => {
                push(new URL(m.content, location.href).href, 'meta');
              });

              document.querySelectorAll('img').forEach(img => {
                const u = img.currentSrc || img.src || img.dataset.src || img.dataset.lazySrc;
                try { push(new URL(u, location.href).href, 'img', img.naturalWidth, img.naturalHeight); } catch(e) {}
                const ss = img.getAttribute('srcset') || img.getAttribute('data-srcset') || '';
                ss.split(',').forEach(part => {
                  const raw = part.trim().split(/\s+/)[0];
                  if (!raw) return;
                  try { push(new URL(raw, location.href).href, 'srcset', img.naturalWidth, img.naturalHeight); } catch(e) {}
                });
              });

              document.querySelectorAll('source[srcset]').forEach(s => {
                (s.getAttribute('srcset') || '').split(',').forEach(part => {
                  const raw = part.trim().split(/\s+/)[0];
                  if (!raw) return;
                  try { push(new URL(raw, location.href).href, 'picture'); } catch(e) {}
                });
              });

              Array.from(document.querySelectorAll('*')).slice(0, 6000).forEach(el => {
                const bg = getComputedStyle(el).backgroundImage || '';
                for (const match of bg.matchAll(/url\(["']?(.*?)["']?\)/g)) {
                  try { push(new URL(match[1], location.href).href, 'background'); } catch(e) {}
                }
              });
              return out;
            }"""
        )
        return rows if isinstance(rows, list) else []
    except Exception:
        return []


def render_reader_html(candidate: Candidate, text: str, images: list[str], final_url: str) -> str:
    image_html = "\n".join(
        f'<figure><img src="{html.escape(p)}" loading="lazy"></figure>' for p in images
    )
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(candidate.title)}</title>
<style>
body{{font-family:Arial,"Microsoft YaHei",sans-serif;max-width:1000px;margin:40px auto;padding:0 24px;line-height:1.75;color:#222}}
h1{{line-height:1.25}} .meta{{background:#f5f5f5;padding:14px 18px;border-radius:8px;margin-bottom:24px}}
pre{{white-space:pre-wrap;font-family:inherit;font-size:16px}} img{{max-width:100%;height:auto}} figure{{margin:24px 0}}
a{{word-break:break-all}}
</style>
</head>
<body>
<h1>{html.escape(candidate.title)}</h1>
<div class="meta">
<div><b>竞品：</b>{html.escape(candidate.competitor)}</div>
<div><b>发布日期：</b>{html.escape(candidate.published or '未知')}</div>
<div><b>发现方式：</b>{html.escape(candidate.discovery_method)}</div>
<div><b>原文：</b><a href="{html.escape(final_url)}">{html.escape(final_url)}</a></div>
<div><b>相关性：</b>{html.escape(candidate.why_relevant)}</div>
<div><b>高保真归档：</b>请优先打开同目录下 <code>page.mhtml</code>；网页原貌兜底见 <code>screenshot.jpg</code>。</div>
</div>
<pre>{html.escape(text)}</pre>
<h2>已保存图片</h2>
{image_html or '<p>未单独保存到可用图片；page.mhtml 仍可能包含页面资源。</p>'}
</body></html>"""


def save_browser_archive(
    context: BrowserContext,
    page: Page,
    candidate: Candidate,
    article_dir: Path,
    max_images: int,
) -> dict[str, Any]:
    meta: dict[str, Any] = asdict(candidate)
    meta.update(
        {
            "status": "pending",
            "final_url": candidate.url,
            "saved_images": [],
            "has_mhtml": False,
            "has_screenshot": False,
            "error": "",
        }
    )
    article_dir.mkdir(parents=True, exist_ok=True)

    response = page.goto(candidate.url, wait_until="domcontentloaded", timeout=60000)
    try:
        page.wait_for_load_state("networkidle", timeout=12000)
    except Exception:
        pass
    auto_scroll(page)

    final_url = page.url

    # Google News RSS often points to a wrapper page. Prefer the first external article link.
    try:
        if "news.google.com" in urllib.parse.urlsplit(final_url).netloc:
            external = page.evaluate(
                """() => {
                  const links = [...document.querySelectorAll('a[href^="http"]')].map(a => a.href);
                  return links.find(u => {
                    try {
                      const h = new URL(u).hostname;
                      return h && !h.endsWith('google.com') && !h.endsWith('googleusercontent.com');
                    } catch(e) { return false; }
                  }) || '';
                }"""
            )
            if external:
                response = page.goto(external, wait_until="domcontentloaded", timeout=60000)
                try:
                    page.wait_for_load_state("networkidle", timeout=10000)
                except Exception:
                    pass
                auto_scroll(page)
                final_url = page.url
    except Exception:
        pass

    meta["final_url"] = final_url
    if response is not None:
        meta["http_status"] = response.status

    title = page.title().strip()
    if title and candidate.discovery_method == "official_sitemap":
        candidate.title = title
        meta["title"] = title

    rendered_html = page.content()
    (article_dir / "rendered.html").write_text(rendered_html, encoding="utf-8", errors="ignore")

    try:
        cdp = context.new_cdp_session(page)
        snap = cdp.send("Page.captureSnapshot", {"format": "mhtml"})
        mhtml_data = snap.get("data", "")
        if mhtml_data:
            (article_dir / "page.mhtml").write_text(mhtml_data, encoding="utf-8", errors="ignore")
            meta["has_mhtml"] = True
    except Exception as exc:
        meta["mhtml_error"] = f"{type(exc).__name__}: {exc}"

    try:
        page.screenshot(
            path=str(article_dir / "screenshot.jpg"),
            full_page=True,
            type="jpeg",
            quality=68,
            timeout=30000,
        )
        meta["has_screenshot"] = True
    except Exception as exc:
        meta["screenshot_error"] = f"{type(exc).__name__}: {exc}"

    extracted = trafilatura.extract(
        rendered_html,
        url=final_url,
        include_links=True,
        include_tables=True,
        include_images=False,
        output_format="markdown",
    ) or ""
    if len(extracted.strip()) < 200:
        try:
            extracted = page.locator("article, main, body").first.inner_text(timeout=5000)
        except Exception:
            soup = BeautifulSoup(rendered_html, "html.parser")
            for tag in soup(["script", "style", "noscript", "svg"]):
                tag.decompose()
            extracted = "\n".join(x.strip() for x in soup.stripped_strings)

    (article_dir / "article.md").write_text(extracted, encoding="utf-8")

    assets_dir = article_dir / "assets"
    saved_images: list[str] = []
    image_meta: list[dict[str, Any]] = []
    rows = extract_image_urls(page)

    # Favor actual content-sized images; keep meta/OG image even if dimensions are unknown.
    rows.sort(
        key=lambda x: (
            0 if x.get("kind") in {"meta", "img", "picture"} else 1,
            -int(x.get("width") or 0) * int(x.get("height") or 0),
        )
    )

    for row in rows:
        if len(saved_images) >= max_images:
            break
        image_url = str(row.get("url", ""))
        if not image_url:
            continue
        try:
            ir = context.request.get(
                image_url,
                headers={"Referer": final_url},
                timeout=20000,
                fail_on_status_code=False,
            )
            if not ir.ok:
                continue
            ctype = ir.headers.get("content-type", "")
            if not ctype.lower().startswith("image/"):
                continue
            data = ir.body()
            if len(data) < 2500 or len(data) > 15_000_000:
                continue
            width = int(row.get("width") or 0)
            height = int(row.get("height") or 0)
            if width and height and width < 120 and height < 120 and row.get("kind") != "meta":
                continue
            assets_dir.mkdir(parents=True, exist_ok=True)
            ext = safe_ext(image_url, ctype)
            if ext == ".bin":
                ext = ".img"
            img_path = assets_dir / f"image_{len(saved_images)+1:03d}{ext}"
            img_path.write_bytes(data)
            rel = str(Path("assets") / img_path.name)
            saved_images.append(rel)
            image_meta.append(
                {
                    "url": image_url,
                    "file": rel,
                    "kind": row.get("kind", ""),
                    "width": width,
                    "height": height,
                    "bytes": len(data),
                }
            )
        except Exception:
            continue

    meta["saved_images"] = saved_images
    meta["image_details"] = image_meta
    meta["rendered_title"] = title
    meta["status"] = "archived"
    (article_dir / "index.html").write_text(
        render_reader_html(candidate, extracted, saved_images, final_url),
        encoding="utf-8",
    )
    return meta


def save_requests_fallback(
    session: requests.Session,
    candidate: Candidate,
    article_dir: Path,
    error_prefix: str,
) -> dict[str, Any]:
    meta: dict[str, Any] = asdict(candidate)
    meta.update(
        {
            "status": "failed",
            "final_url": candidate.url,
            "saved_images": [],
            "has_mhtml": False,
            "has_screenshot": False,
            "error": error_prefix,
        }
    )
    try:
        r = session.get(candidate.url, timeout=35, allow_redirects=True)
        r.raise_for_status()
        meta["final_url"] = r.url
        meta["http_status"] = r.status_code
        ctype = r.headers.get("content-type", "")
        if "html" in ctype.lower() or "text" in ctype.lower():
            (article_dir / "rendered.html").write_text(r.text, encoding="utf-8", errors="ignore")
            text = trafilatura.extract(
                r.text,
                url=r.url,
                include_links=True,
                include_tables=True,
                output_format="markdown",
            ) or ""
            (article_dir / "article.md").write_text(text, encoding="utf-8")
            (article_dir / "index.html").write_text(
                render_reader_html(candidate, text, [], r.url), encoding="utf-8"
            )
            meta["status"] = "fallback_archived"
        else:
            (article_dir / "source.bin").write_bytes(r.content)
            meta["status"] = "saved_non_html"
    except Exception as exc:
        meta["error"] = f"{error_prefix}; fallback: {type(exc).__name__}: {exc}"
        (article_dir / "FAILED.txt").write_text(meta["error"], encoding="utf-8")
    return meta


def archive_article(
    browser: Browser,
    session: requests.Session,
    candidate: Candidate,
    article_dir: Path,
    max_images: int,
) -> dict[str, Any]:
    article_dir.mkdir(parents=True, exist_ok=True)
    context = browser.new_context(
        user_agent=USER_AGENT,
        viewport={"width": 1440, "height": 1000},
        locale="en-US",
        timezone_id="Asia/Shanghai",
        ignore_https_errors=True,
    )
    page = context.new_page()
    try:
        meta = save_browser_archive(context, page, candidate, article_dir, max_images)
    except Exception as exc:
        prefix = f"Playwright: {type(exc).__name__}: {exc}"
        print(f"[WARN] Browser archive failed: {prefix}", file=sys.stderr)
        meta = save_requests_fallback(session, candidate, article_dir, prefix)
    finally:
        try:
            context.close()
        except Exception:
            pass

    (article_dir / "metadata.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return meta


def write_summary(
    report_dir: Path,
    all_meta: list[dict[str, Any]],
    run_time: datetime,
    lookback_days: int,
) -> str:
    archived = [m for m in all_meta if m.get("status") in {"archived", "fallback_archived", "saved_non_html"}]
    failed = [m for m in all_meta if m.get("status") == "failed"]
    lines = [
        f"# SOFC/SOEC 竞品情报日报 - {run_time:%Y-%m-%d}",
        "",
        f"检索窗口：最近 {lookback_days} 天",
        f"发现条目：{len(all_meta)}；成功归档：{len(archived)}；抓取失败：{len(failed)}",
        "",
        "归档说明：优先查看每篇目录下的 page.mhtml（浏览器高保真快照）和 screenshot.jpg（整页视觉兜底）。",
        "",
    ]
    by_competitor: dict[str, list[dict[str, Any]]] = {}
    for m in all_meta:
        by_competitor.setdefault(m.get("competitor", "Unknown"), []).append(m)

    for competitor, rows in by_competitor.items():
        lines += [f"## {competitor}", ""]
        for m in rows:
            state = "OK" if m.get("status") == "archived" else m.get("status", "unknown")
            lines.append(f"- [{state}] {m.get('title','')}")
            if m.get("published"):
                lines.append(f"  - 日期：{m['published']}")
            if m.get("why_relevant"):
                lines.append(f"  - 相关性：{m['why_relevant']}")
            lines.append(f"  - 原文：{m.get('final_url') or m.get('url')}")
            lines.append(f"  - 图片：{len(m.get('saved_images') or [])} 张；MHTML：{'是' if m.get('has_mhtml') else '否'}；截图：{'是' if m.get('has_screenshot') else '否'}")
            if m.get("error"):
                lines.append(f"  - 错误：{m['error']}")
        lines.append("")

    summary = "\n".join(lines)
    (report_dir / "summary.md").write_text(summary, encoding="utf-8")
    (report_dir / "manifest.json").write_text(
        json.dumps(all_meta, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return summary


def create_zip(report_dir: Path, dist_dir: Path, date_str: str) -> Path:
    dist_dir.mkdir(parents=True, exist_ok=True)
    zip_path = dist_dir / f"SOFC_competitor_intelligence_{date_str}.zip"
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for file in report_dir.rglob("*"):
            if file.is_file():
                zf.write(file, arcname=str(file.relative_to(report_dir.parent)))
    return zip_path


def send_mail(zip_path: Path, summary: str, date_str: str) -> bool:
    if os.getenv("SEND_EMAIL", "true").lower() not in {"1", "true", "yes", "y"}:
        print("[INFO] SEND_EMAIL disabled; skipping mail.")
        return False

    user = os.getenv("GMAIL_USER", "").strip()
    password = os.getenv("GMAIL_APP_PASSWORD", "").replace(" ", "").strip()
    recipients = os.getenv("REPORT_TO", "").strip()
    if not user or not password or not recipients:
        print("[WARN] Gmail secrets incomplete; ZIP will remain as GitHub Actions artifact.", file=sys.stderr)
        return False

    data = zip_path.read_bytes()
    max_mb = float(os.getenv("MAX_EMAIL_ATTACHMENT_MB", "22"))
    if len(data) > max_mb * 1024 * 1024:
        print(
            f"[WARN] ZIP is {len(data)/1024/1024:.1f} MB, above configured email limit {max_mb} MB; skipping email. Full ZIP remains in Actions artifact.",
            file=sys.stderr,
        )
        return False

    msg = EmailMessage()
    msg["From"] = user
    msg["To"] = recipients
    msg["Subject"] = f"SOFC/SOEC 竞品情报日报 {date_str}"
    body = summary
    if len(body) > 18_000:
        body = body[:18_000] + "\n\n（正文过长，完整内容见附件 summary.md）"
    msg.set_content(body)
    msg.add_attachment(data, maintype="application", subtype="zip", filename=zip_path.name)

    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=40) as smtp:
        smtp.login(user, password)
        smtp.send_message(msg)
    print(f"[INFO] Email sent to {recipients}")
    return True


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default="config/competitors.yaml")
    parser.add_argument("--output-root", default="output")
    parser.add_argument("--dist", default="dist")
    parser.add_argument("--lookback-days", type=int, default=None)
    args = parser.parse_args()

    config = load_config(Path(args.config))
    lookback_days = args.lookback_days or int(config.get("lookback_days", 3))
    max_articles = int(config.get("max_articles_per_competitor", 8))
    max_images = int(config.get("max_images_per_article", 40))

    run_time = datetime.now(TZ)
    date_str = run_time.strftime("%Y-%m-%d")
    report_dir = Path(args.output_root) / date_str
    if report_dir.exists():
        shutil.rmtree(report_dir)
    report_dir.mkdir(parents=True, exist_ok=True)

    session = requests.Session()
    session.headers.update(
        {
            "User-Agent": USER_AGENT,
            "Accept-Language": "en-US,en;q=0.8,zh-CN;q=0.6",
        }
    )

    all_meta: list[dict[str, Any]] = []

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=[
                "--disable-dev-shm-usage",
                "--no-sandbox",
                "--disable-blink-features=AutomationControlled",
            ],
        )
        try:
            for competitor in config.get("competitors", []):
                print(f"\n=== {competitor['name']} ===")
                candidates: list[Candidate] = []

                explicit_count = 0
                for source_cfg in competitor.get("source_pages", []):
                    explicit = discover_from_source_page(browser, competitor, source_cfg, lookback_days)
                    candidates.extend(explicit)
                    explicit_count += len(explicit)
                print(f"[INFO] Explicit source candidates: {explicit_count}")

                for domain in competitor.get("domains", []):
                    official = sitemap_urls(session, domain, lookback_days)
                    for item in official:
                        item.competitor = competitor["name"]
                    candidates.extend(official)
                print(f"[INFO] Official sitemap candidates: {len(candidates) - explicit_count}")

                ddg = discover_with_duckduckgo(session, competitor)
                candidates.extend(ddg)
                print(f"[INFO] DuckDuckGo candidates: {len(ddg)}")

                rss = discover_with_rss(competitor, lookback_days)
                candidates.extend(rss)
                print(f"[INFO] Google News RSS candidates: {len(rss)}")

                candidates = [c for c in candidates if candidate_allowed(c, competitor)]
                candidates = dedupe(candidates, max_articles)
                comp_dir = report_dir / slugify(competitor["name"], 50)

                for idx, candidate in enumerate(candidates, start=1):
                    print(f"[{idx}/{len(candidates)}] {candidate.title}")
                    folder = comp_dir / f"{idx:02d}_{slugify(candidate.title)}"
                    meta = archive_article(browser, session, candidate, folder, max_images)
                    all_meta.append(meta)
                    time.sleep(0.3)
        finally:
            browser.close()

    summary = write_summary(report_dir, all_meta, run_time, lookback_days)
    zip_path = create_zip(report_dir, Path(args.dist), date_str)
    print(f"[INFO] ZIP created: {zip_path} ({zip_path.stat().st_size/1024/1024:.1f} MB)")

    try:
        send_mail(zip_path, summary, date_str)
    except Exception as exc:
        print(f"[ERROR] Email failed: {type(exc).__name__}: {exc}", file=sys.stderr)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
