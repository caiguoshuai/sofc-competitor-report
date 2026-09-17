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
from playwright.sync_api import Browser, BrowserContext, Page, sync_playwright

TZ = ZoneInfo("Asia/Shanghai")
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/140.0 Safari/537.36"
)
NEWS_PATH_HINTS = (
    "/news", "/press", "/media", "/blog", "/article", "/stories",
    "/insights", "/updates", "/release", "/event",
)
GENERIC_LINK_TEXT = {
    "learn more", "read more", "more", "view more", "see more", "details",
    "products", "applications", "technology", "resources", "news", "newsroom",
    "media", "events", "contact", "let's talk", "partners", "blog", "home",
}
GLOBAL_URL_EXCLUDES = (
    "/careers", "/career", "/jobs", "/job/", "linkedin.com/jobs",
    "wikipedia.org", "/privacy", "/terms", "/cookie", "/contact",
)
SOFT_404_PATTERNS = (
    "page not found", "404 not found", "404 error", "we couldn't find",
    "we could not find", "the page you are looking for", "oops! page",
)
FINANCIAL_TITLE_TERMS = (
    " stock", "stocks", "shares", "share price", "price target", "nyse", "nasdaq",
    "s&p 500", "s&p500", "trading", "trades up", "trades down", "still a buy",
    "stronger buy", "buy rating", "sell rating", "analyst rating", "market cap",
    "earnings call", "earnings estimate", "investor alert", "why are ", "ticks up",
    "ticks down", "gains %", "falls %", " finance",
)
TECH_TITLE_TERMS = (
    "sofc", "soec", "solid oxide", "fuel cell", "electrolyzer", "electrolyser",
    "hydrogen", "data center", "data centre", "power system", "power module",
    "deployment", "deploy", "project", "order", "contract", "partnership",
    "partner", "collaboration", "manufacturing", "factory", "plant", "technology",
    "microgrid", "dc-native", "800v",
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
    source_type: str = "news"
    allow_unknown_date: bool = False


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
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        pass
    patterns = [
        (r"\b(20\d{2})[-/.](\d{1,2})[-/.](\d{1,2})\b", "ymd"),
        (r"\b(\d{1,2})[-/.](\d{1,2})[-/.](20\d{2})\b", "dmy"),
    ]
    for pattern, mode in patterns:
        m = re.search(pattern, raw)
        if not m:
            continue
        try:
            a, b, c = map(int, m.groups())
            y, mo, d = (a, b, c) if mode == "ymd" else (c, b, a)
            return datetime(y, mo, d, tzinfo=timezone.utc)
        except ValueError:
            pass
    months = {
        "january": 1, "february": 2, "march": 3, "april": 4, "may": 5,
        "june": 6, "july": 7, "august": 8, "september": 9, "october": 10,
        "november": 11, "december": 12, "jan": 1, "feb": 2, "mar": 3,
        "apr": 4, "jun": 6, "jul": 7, "aug": 8, "sep": 9, "sept": 9,
        "oct": 10, "nov": 11, "dec": 12,
    }
    m = re.search(
        r"\b(january|february|march|april|may|june|july|august|september|october|november|december|jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec)\s+(\d{1,2})(?:st|nd|rd|th)?[,]?\s+(20\d{2})\b",
        raw, flags=re.I,
    )
    if m:
        try:
            return datetime(int(m.group(3)), months[m.group(1).lower()], int(m.group(2)), tzinfo=timezone.utc)
        except ValueError:
            pass
    return None


def normalize_url(url: str) -> str:
    try:
        p = urllib.parse.urlsplit(url)
        query = [(k, v) for k, v in urllib.parse.parse_qsl(p.query, keep_blank_values=True)
                 if not k.lower().startswith("utm_")]
        return urllib.parse.urlunsplit((p.scheme, p.netloc.lower(), p.path.rstrip("/"), urllib.parse.urlencode(query), ""))
    except Exception:
        return url


def title_from_url(url: str) -> str:
    path = urllib.parse.urlsplit(url).path.strip("/")
    part = urllib.parse.unquote(path.split("/")[-1]) if path else urllib.parse.urlsplit(url).netloc
    return re.sub(r"[-_]+", " ", part).strip() or url


def token_set(text: str) -> set[str]:
    stop = {
        "the", "a", "an", "and", "or", "of", "for", "to", "in", "on", "at",
        "with", "from", "by", "is", "are", "new", "latest", "energy", "company",
        "news", "press", "release",
    }
    return {x for x in re.findall(r"[a-z0-9]+", text.lower()) if len(x) > 2 and x not in stop}


def similar_title(a: str, b: str) -> bool:
    aa, bb = token_set(a), token_set(b)
    if not aa or not bb:
        return False
    score = len(aa & bb) / len(aa | bb)
    return score >= 0.48 or (len(aa & bb) >= 6 and score >= 0.38)


def same_event(a: str, b: str) -> bool:
    if similar_title(a, b):
        return True
    aa, bb = token_set(a), token_set(b)
    shared = aa & bb
    numeric_shared = {t for t in shared if any(ch.isdigit() for ch in t)}
    if numeric_shared and len(shared) >= 2:
        return True
    # Named project markers are strong enough when paired with one common token.
    low_a, low_b = a.lower(), b.lower()
    for phrase in ("project phoenix", "dc-native", "dc native"):
        if phrase in low_a and phrase in low_b and len(shared) >= 1:
            return True
    return False


def dedupe_candidates(candidates: list[Candidate], limit: int) -> list[Candidate]:
    candidates = sorted(candidates, key=lambda c: (c.priority, c.published == "", c.title.lower()))
    out: list[Candidate] = []
    seen_urls: set[str] = set()
    for item in candidates:
        if not item.title or not item.url:
            continue
        key = normalize_url(item.url)
        if key in seen_urls:
            continue
        if any(similar_title(item.title, old.title) for old in out):
            continue
        seen_urls.add(key)
        out.append(item)
        if len(out) >= limit:
            break
    return out


def sitemap_candidates(session: requests.Session, competitor: dict[str, Any], lookback_days: int) -> list[Candidate]:
    cutoff = datetime.now(timezone.utc) - timedelta(days=lookback_days + 1)
    out: list[Candidate] = []
    for domain in competitor.get("domains", []):
        queue = [f"https://{domain}/sitemap.xml"]
        try:
            robots = session.get(f"https://{domain}/robots.txt", timeout=12)
            if robots.ok:
                for line in robots.text.splitlines():
                    if line.lower().startswith("sitemap:"):
                        sm = line.split(":", 1)[1].strip()
                        if sm.startswith("http") and sm not in queue:
                            queue.append(sm)
        except Exception:
            pass
        seen_maps: set[str] = set()
        while queue and len(seen_maps) < 18:
            sm_url = queue.pop(0)
            if sm_url in seen_maps:
                continue
            seen_maps.add(sm_url)
            try:
                r = session.get(sm_url, timeout=18)
                if not r.ok or not r.content:
                    continue
                root = ET.fromstring(r.content)
            except Exception:
                continue
            tag = root.tag.rsplit("}", 1)[-1].lower()
            if tag == "sitemapindex":
                children: list[tuple[int, str]] = []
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
                    if any(x in low for x in ("news", "press", "post", "blog", "article", "event", "media")):
                        score += 10
                    dt = parse_date(lastmod)
                    if dt and dt >= cutoff:
                        score += 6
                    children.append((score, loc))
                children.sort(reverse=True)
                queue.extend(x[1] for x in children[:18])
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
                if not loc:
                    continue
                dt = parse_date(lastmod)
                if not dt or dt < cutoff:
                    continue
                low = urllib.parse.urlsplit(loc).path.lower()
                if not any(h in low for h in NEWS_PATH_HINTS):
                    core = [str(x).lower() for x in competitor.get("core_keywords", [])]
                    if not any(k.replace(" ", "-") in low or k.replace(" ", "_") in low for k in core):
                        continue
                out.append(Candidate(
                    competitor=competitor["name"], title=title_from_url(loc), url=loc,
                    published=dt.date().isoformat(), source=domain,
                    why_relevant="官网 sitemap 近期更新", discovery_method="official_sitemap", priority=12,
                ))
    return out


def rss_candidates(competitor: dict[str, Any], lookback_days: int) -> list[Candidate]:
    cutoff = datetime.now(timezone.utc) - timedelta(days=lookback_days + 1)
    out: list[Candidate] = []
    queries = list(competitor.get("queries", []))
    for domain in competitor.get("domains", []):
        queries.append(f"{competitor['name']} site:{domain}")
    for query in queries:
        url = "https://news.google.com/rss/search?q=" + urllib.parse.quote(query) + "&hl=en-US&gl=US&ceid=US:en"
        try:
            feed = feedparser.parse(url)
            for entry in feed.entries[:18]:
                published = ""
                if getattr(entry, "published_parsed", None):
                    dt = datetime(*entry.published_parsed[:6], tzinfo=timezone.utc)
                    if dt < cutoff:
                        continue
                    published = dt.date().isoformat()
                out.append(Candidate(
                    competitor=competitor["name"], title=getattr(entry, "title", "").strip(),
                    url=getattr(entry, "link", "").strip(), published=published,
                    source=getattr(getattr(entry, "source", None), "title", "") or "Google News",
                    why_relevant=f"Google News RSS：{query}", discovery_method="google_news_rss", priority=35,
                ))
        except Exception as exc:
            print(f"[WARN] RSS failed {query}: {exc}", file=sys.stderr)
    return out


def source_page_candidates(browser: Browser, competitor: dict[str, Any], source_cfg: dict[str, Any], lookback_days: int) -> list[Candidate]:
    url = str(source_cfg.get("url", "")).strip()
    if not url:
        return []
    label = str(source_cfg.get("label") or urllib.parse.urlsplit(url).netloc)
    source_type = str(source_cfg.get("type", "news"))
    max_links = int(source_cfg.get("max_links", 12))
    keywords = [str(x).lower() for x in source_cfg.get("keywords", competitor.get("relevance_keywords", []))]
    allow_external = bool(source_cfg.get("allow_external", False))
    allow_unknown_date = bool(source_cfg.get("allow_unknown_date", False))
    root_host = urllib.parse.urlsplit(url).netloc.lower()
    cutoff = datetime.now(timezone.utc) - timedelta(days=lookback_days + 1)
    future_limit = datetime.now(timezone.utc) + timedelta(days=int(source_cfg.get("future_days", 120)))
    context = browser.new_context(user_agent=USER_AGENT, viewport={"width": 1440, "height": 1000}, ignore_https_errors=True)
    page = context.new_page()
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=60000)
        try:
            page.wait_for_load_state("networkidle", timeout=8000)
        except Exception:
            pass
        page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        page.wait_for_timeout(800)
        rows = page.evaluate(r"""() => {
          const selectors = [
            'article a[href]', '[class*="card"] a[href]', '[class*="news"] a[href]',
            '[class*="press"] a[href]', '[class*="event"] a[href]', '[class*="resource"] a[href]',
            'main li a[href]', 'main a[href]'
          ];
          const seen = new Set(), out = [];
          for (const sel of selectors) {
            for (const a of document.querySelectorAll(sel)) {
              if (seen.has(a.href)) continue;
              if (a.closest('nav,header,footer')) continue;
              seen.add(a.href);
              const box = a.closest('article,li,[class*="card"],[class*="item"],[class*="news"],[class*="press"],[class*="event"],[class*="resource"],section,div');
              out.push({
                href: a.href,
                title: (a.innerText || a.textContent || a.getAttribute('aria-label') || '').trim(),
                context: ((box && box.innerText) || '').trim().slice(0, 1400),
                selector: sel
              });
            }
          }
          return out;
        }""")
    except Exception as exc:
        print(f"[WARN] Explicit source failed {url}: {exc}", file=sys.stderr)
        return []
    finally:
        context.close()
    out: list[Candidate] = []
    seen: set[str] = set()
    for row in rows if isinstance(rows, list) else []:
        href = str(row.get("href", "")).strip()
        title = re.sub(r"\s+", " ", str(row.get("title", "")).strip())
        ctx = re.sub(r"\s+", " ", str(row.get("context", "")).strip())
        if not href.startswith("http") or normalize_url(href) == normalize_url(url):
            continue
        host = urllib.parse.urlsplit(href).netloc.lower()
        if not allow_external and host != root_host and not host.endswith("." + root_host):
            continue
        if len(title) < 7 or title.lower() in GENERIC_LINK_TEXT:
            continue
        blob = f"{title} {href} {ctx}".lower()
        if keywords and not any(k in blob for k in keywords):
            continue
        key = normalize_url(href)
        if key in seen:
            continue
        dt = parse_date(ctx)
        if source_type == "event":
            if dt and (dt < cutoff or dt > future_limit):
                continue
        else:
            if dt and dt < cutoff:
                continue
            if not dt and not allow_unknown_date:
                # Let the article preflight recover a date from metadata, but keep the pool small.
                pass
        seen.add(key)
        out.append(Candidate(
            competitor=competitor["name"], title=title[:240], url=href,
            published=dt.date().isoformat() if dt else "", source=label,
            why_relevant=f"指定信息源：{label}", discovery_method="explicit_source_page", priority=3,
            source_type=source_type, allow_unknown_date=allow_unknown_date,
        ))
        if len(out) >= max_links:
            break
    return out


def resolve_google_news(page: Page) -> str:
    try:
        if "news.google.com" not in urllib.parse.urlsplit(page.url).netloc:
            return page.url
        external = page.evaluate(r"""() => {
          const links = [...document.querySelectorAll('a[href^="http"]')].map(a => a.href);
          return links.find(u => {
            try {
              const h = new URL(u).hostname;
              return h && !h.endsWith('google.com') && !h.endsWith('googleusercontent.com');
            } catch(e) { return false; }
          }) || '';
        }""")
        return external or page.url
    except Exception:
        return page.url


def extract_page_date(page: Page, fallback: str = "") -> str:
    try:
        values = page.evaluate(r"""() => {
          const vals = [];
          const add = v => { if (v && !vals.includes(v)) vals.push(v); };
          for (const s of [
            'meta[property="article:published_time"]', 'meta[name="article:published_time"]',
            'meta[name="date"]', 'meta[itemprop="datePublished"]', 'meta[property="datePublished"]'
          ]) {
            document.querySelectorAll(s).forEach(x => add(x.content || x.getAttribute('datetime')));
          }
          document.querySelectorAll('time[datetime]').forEach(x => add(x.getAttribute('datetime')));
          document.querySelectorAll('script[type="application/ld+json"]').forEach(x => {
            try {
              const walk = obj => {
                if (!obj) return;
                if (Array.isArray(obj)) return obj.forEach(walk);
                if (typeof obj !== 'object') return;
                add(obj.datePublished); add(obj.uploadDate);
                Object.values(obj).forEach(walk);
              };
              walk(JSON.parse(x.textContent));
            } catch(e) {}
          });
          return vals;
        }""")
        for value in values if isinstance(values, list) else []:
            dt = parse_date(str(value))
            if dt:
                return dt.date().isoformat()
    except Exception:
        pass
    dt = parse_date(fallback)
    return dt.date().isoformat() if dt else ""


def is_soft_404(title: str, body: str) -> bool:
    probe = (title + "\n" + body[:1800]).lower()
    return any(p in probe for p in SOFT_404_PATTERNS) or bool(re.search(r"(^|\D)404(\D|$)", title))


def excluded_url(url: str, competitor: dict[str, Any]) -> str:
    low = url.lower()
    for token in list(GLOBAL_URL_EXCLUDES) + [str(x).lower() for x in competitor.get("exclude_url_keywords", [])]:
        if token and token in low:
            return token
    return ""


def external_title_ok(candidate: Candidate, title: str) -> tuple[bool, str]:
    if candidate.discovery_method != "google_news_rss":
        return True, ""
    probe = f" {title} ".lower()
    tech_hits = [term for term in TECH_TITLE_TERMS if term in probe]
    finance_hits = [term for term in FINANCIAL_TITLE_TERMS if term in probe]
    if finance_hits:
        return False, f"财经/股票类标题：{finance_hits[0].strip()}"
    if not tech_hits:
        return False, "外部新闻标题未命中技术/项目关键词"
    return True, ""


def relevance_ok(candidate: Candidate, competitor: dict[str, Any], title: str, body: str) -> tuple[bool, str]:
    blob = f"{title}\n{candidate.title}\n{body[:22000]}".lower()
    for token in competitor.get("exclude_keywords", []):
        if str(token).lower() in blob[:5000]:
            return False, f"排除词命中：{token}"
    core = [str(x).lower() for x in competitor.get("core_keywords", [])]
    rel = [str(x).lower() for x in competitor.get("relevance_keywords", [])]
    if candidate.discovery_method == "explicit_source_page":
        if rel and not any(k in blob for k in rel):
            return False, "指定源页面正文未命中相关关键词"
    elif core and not any(k in blob for k in core):
        return False, "正文未命中核心 SOFC/SOEC/燃料电池关键词"
    return True, ""


def preflight(browser: Browser, candidate: Candidate, competitor: dict[str, Any], lookback_days: int) -> tuple[dict[str, Any] | None, str]:
    cutoff = datetime.now(timezone.utc) - timedelta(days=lookback_days + 1)
    future_limit = datetime.now(timezone.utc) + timedelta(days=120)
    context = browser.new_context(user_agent=USER_AGENT, viewport={"width": 1280, "height": 900}, ignore_https_errors=True)
    page = context.new_page()
    try:
        response = page.goto(candidate.url, wait_until="domcontentloaded", timeout=45000)
        try:
            page.wait_for_load_state("networkidle", timeout=7000)
        except Exception:
            pass
        final_url = resolve_google_news(page)
        if final_url != page.url:
            response = page.goto(final_url, wait_until="domcontentloaded", timeout=45000)
            try:
                page.wait_for_load_state("networkidle", timeout=7000)
            except Exception:
                pass
        final_url = page.url
        if response is not None and response.status >= 400:
            return None, f"HTTP {response.status}"
        token = excluded_url(final_url, competitor)
        if token:
            return None, f"最终 URL 排除：{token}"
        title = page.title().strip() or candidate.title
        try:
            body = page.locator("article, main, body").first.inner_text(timeout=5000)
        except Exception:
            body = page.locator("body").inner_text(timeout=5000)
        if is_soft_404(title, body):
            return None, "soft 404 / Page not found"
        ok, reason = external_title_ok(candidate, title)
        if not ok:
            return None, reason
        ok, reason = relevance_ok(candidate, competitor, title, body)
        if not ok:
            return None, reason
        published = extract_page_date(page, candidate.published)
        dt = parse_date(published)
        if candidate.source_type == "event":
            if dt and (dt < cutoff or dt > future_limit):
                return None, f"活动日期超出窗口：{published}"
        else:
            if dt and dt < cutoff:
                return None, f"发布日期超出窗口：{published}"
            if not dt and not candidate.allow_unknown_date:
                return None, "无法确认发布日期"
        rendered = page.content()
        return {
            "candidate": candidate,
            "final_url": final_url,
            "title": title,
            "published": published,
            "body": body,
            "rendered": rendered,
        }, ""
    except Exception as exc:
        return None, f"{type(exc).__name__}: {exc}"
    finally:
        context.close()


def safe_ext(url: str, content_type: str) -> str:
    ext = Path(urllib.parse.urlsplit(url).path).suffix.lower()
    if ext in {".jpg", ".jpeg", ".png", ".webp", ".gif", ".svg", ".avif"}:
        return ext
    guessed = mimetypes.guess_extension((content_type or "").split(";")[0].strip()) or ".bin"
    return ".jpg" if guessed == ".jpe" else guessed


def article_image_urls(page: Page) -> list[dict[str, Any]]:
    try:
        return page.evaluate(r"""() => {
          const root = document.querySelector('article') || document.querySelector('main') || document.body;
          const seen = new Set(), out = [];
          const push = (u, kind, w=0, h=0) => {
            if (!u) return;
            try { u = new URL(u, location.href).href; } catch(e) { return; }
            if (!/^https?:/i.test(u) || seen.has(u)) return;
            seen.add(u); out.push({url:u, kind, width:Number(w)||0, height:Number(h)||0});
          };
          root.querySelectorAll('img').forEach(img => {
            push(img.currentSrc || img.src || img.dataset.src || img.dataset.lazySrc, 'img', img.naturalWidth, img.naturalHeight);
            const ss = img.getAttribute('srcset') || img.getAttribute('data-srcset') || '';
            ss.split(',').forEach(p => push(p.trim().split(/\s+/)[0], 'srcset', img.naturalWidth, img.naturalHeight));
          });
          root.querySelectorAll('source[srcset]').forEach(s => {
            (s.getAttribute('srcset') || '').split(',').forEach(p => push(p.trim().split(/\s+/)[0], 'picture'));
          });
          const og = document.querySelector('meta[property="og:image"],meta[name="twitter:image"]');
          if (og) push(og.content, 'meta');
          return out;
        }""") or []
    except Exception:
        return []


def reader_html(meta: dict[str, Any], text: str, images: list[str]) -> str:
    imgs = "\n".join(f'<figure><img src="{html.escape(x)}"></figure>' for x in images)
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{html.escape(meta['title'])}</title><style>body{{font-family:Arial,'Microsoft YaHei',sans-serif;max-width:1000px;margin:40px auto;padding:0 24px;line-height:1.75;color:#222}}.meta{{background:#f5f5f5;padding:14px 18px;border-radius:8px}}pre{{white-space:pre-wrap;font-family:inherit;font-size:16px}}img{{max-width:100%;height:auto}}</style></head><body><h1>{html.escape(meta['title'])}</h1><div class="meta"><div><b>竞品：</b>{html.escape(meta['competitor'])}</div><div><b>日期：</b>{html.escape(meta.get('published') or '未知')}</div><div><b>来源：</b>{html.escape(meta.get('source') or '')}</div><div><b>原文：</b><a href="{html.escape(meta['final_url'])}">{html.escape(meta['final_url'])}</a></div><div><b>归档：</b>page.mhtml 为高保真离线快照，screenshot.jpg 为视觉兜底。</div></div><pre>{html.escape(text)}</pre><h2>正文图片</h2>{imgs or '<p>未保存正文图片。</p>'}</body></html>"""


def archive_selected(browser: Browser, validated: dict[str, Any], competitor: dict[str, Any], article_dir: Path, max_images: int) -> dict[str, Any]:
    cand: Candidate = validated["candidate"]
    meta = asdict(cand)
    meta.update({
        "status": "archived", "title": validated["title"], "final_url": validated["final_url"],
        "published": validated["published"], "saved_images": [], "has_mhtml": False,
        "has_screenshot": False, "error": "",
        "related_competitors": [competitor["name"]],
    })
    article_dir.mkdir(parents=True, exist_ok=True)
    context: BrowserContext = browser.new_context(user_agent=USER_AGENT, viewport={"width": 1440, "height": 1000}, ignore_https_errors=True)
    page = context.new_page()
    try:
        page.goto(validated["final_url"], wait_until="domcontentloaded", timeout=60000)
        try:
            page.wait_for_load_state("networkidle", timeout=10000)
        except Exception:
            pass
        for _ in range(12):
            page.evaluate("window.scrollBy(0, Math.max(700, window.innerHeight * 0.8))")
            page.wait_for_timeout(180)
        page.evaluate("window.scrollTo(0,0)")
        page.wait_for_timeout(300)
        rendered = page.content()
        (article_dir / "rendered.html").write_text(rendered, encoding="utf-8", errors="ignore")
        try:
            cdp = context.new_cdp_session(page)
            snap = cdp.send("Page.captureSnapshot", {"format": "mhtml"})
            if snap.get("data"):
                (article_dir / "page.mhtml").write_text(snap["data"], encoding="utf-8", errors="ignore")
                meta["has_mhtml"] = True
        except Exception as exc:
            meta["mhtml_error"] = str(exc)
        try:
            page.screenshot(path=str(article_dir / "screenshot.jpg"), full_page=True, type="jpeg", quality=65, timeout=30000)
            meta["has_screenshot"] = True
        except Exception as exc:
            meta["screenshot_error"] = str(exc)
        extracted = trafilatura.extract(rendered, url=page.url, include_links=True, include_tables=True, output_format="markdown")
        text = extracted if extracted and len(extracted.strip()) >= 300 else validated["body"]
        (article_dir / "article.md").write_text(text, encoding="utf-8")
        rows = article_image_urls(page)
        rows.sort(key=lambda x: (0 if x.get("kind") in {"img", "picture", "meta"} else 1, -(int(x.get("width") or 0) * int(x.get("height") or 0))))
        assets = article_dir / "assets"
        saved: list[str] = []
        details: list[dict[str, Any]] = []
        seen_urls: set[str] = set()
        for row in rows:
            if len(saved) >= max_images:
                break
            image_url = str(row.get("url", ""))
            if not image_url or image_url in seen_urls:
                continue
            seen_urls.add(image_url)
            w, h = int(row.get("width") or 0), int(row.get("height") or 0)
            if w and h and (w < 180 or h < 120) and row.get("kind") != "meta":
                continue
            try:
                ir = context.request.get(image_url, headers={"Referer": page.url}, timeout=18000, fail_on_status_code=False)
                if not ir.ok:
                    continue
                ctype = ir.headers.get("content-type", "")
                data = ir.body()
                if not ctype.lower().startswith("image/") or len(data) < 5000 or len(data) > 10_000_000:
                    continue
                assets.mkdir(exist_ok=True)
                ext = safe_ext(image_url, ctype)
                p = assets / f"image_{len(saved)+1:03d}{ext if ext != '.bin' else '.img'}"
                p.write_bytes(data)
                rel = str(Path("assets") / p.name)
                saved.append(rel)
                details.append({"url": image_url, "file": rel, "bytes": len(data), "width": w, "height": h})
            except Exception:
                continue
        meta["saved_images"] = saved
        meta["image_details"] = details
        (article_dir / "index.html").write_text(reader_html(meta, text, saved), encoding="utf-8")
    except Exception as exc:
        meta["status"] = "failed"
        meta["error"] = f"{type(exc).__name__}: {exc}"
        (article_dir / "FAILED.txt").write_text(meta["error"], encoding="utf-8")
    finally:
        context.close()
    (article_dir / "metadata.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return meta


def write_summary(report_dir: Path, metas: list[dict[str, Any]], rejected: list[dict[str, str]], run_time: datetime, lookback_days: int) -> str:
    lines = [
        f"# SOFC/SOEC 竞品情报日报 - {run_time:%Y-%m-%d}", "",
        f"检索窗口：最近 {lookback_days} 天", f"有效归档：{len(metas)}；预筛丢弃：{len(rejected)}", "",
        "仅归档通过日期、最终 URL、soft-404 和正文相关性复核的条目。完整网页见 page.mhtml，视觉兜底见 screenshot.jpg。", "",
    ]
    by_comp: dict[str, list[dict[str, Any]]] = {}
    for m in metas:
        by_comp.setdefault(m.get("competitor", "Unknown"), []).append(m)
    for name, rows in by_comp.items():
        lines += [f"## {name}", ""]
        for m in rows:
            lines.append(f"- {m.get('title','')}")
            lines.append(f"  - 日期：{m.get('published') or '未知'}")
            lines.append(f"  - 来源：{m.get('source') or ''}")
            related = m.get("related_competitors") or [m.get("competitor", "Unknown")]
            if len(related) > 1:
                lines.append(f"  - 相关竞品：{', '.join(related)}")
            lines.append(f"  - 原文：{m.get('final_url') or m.get('url')}")
            lines.append(f"  - 正文图片：{len(m.get('saved_images') or [])} 张；MHTML：{'是' if m.get('has_mhtml') else '否'}；截图：{'是' if m.get('has_screenshot') else '否'}")
        lines.append("")
    summary = "\n".join(lines)
    (report_dir / "summary.md").write_text(summary, encoding="utf-8")
    (report_dir / "manifest.json").write_text(json.dumps(metas, ensure_ascii=False, indent=2), encoding="utf-8")
    (report_dir / "rejected.json").write_text(json.dumps(rejected, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary


def create_full_zip(report_dir: Path, dist_dir: Path, date_str: str) -> Path:
    dist_dir.mkdir(parents=True, exist_ok=True)
    out = dist_dir / f"SOFC_competitor_full_{date_str}.zip"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for p in report_dir.rglob("*"):
            if p.is_file():
                zf.write(p, arcname=str(p.relative_to(report_dir.parent)))
    return out


def create_email_zip(report_dir: Path, dist_dir: Path, date_str: str, max_raw_mb: int, images_per_article: int) -> Path:
    out = dist_dir / f"SOFC_competitor_email_{date_str}.zip"
    budget = max_raw_mb * 1024 * 1024
    used = 0
    allowed_names = {"summary.md", "manifest.json", "article.md", "index.html", "metadata.json"}
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for p in sorted(report_dir.rglob("*")):
            if not p.is_file():
                continue
            rel = p.relative_to(report_dir.parent)
            if p.name in allowed_names:
                zf.write(p, arcname=str(rel))
                used += p.stat().st_size
        article_dirs = sorted({p.parent.parent for p in report_dir.rglob("assets/*") if p.is_file()})
        for d in article_dirs:
            imgs = sorted((d / "assets").glob("*"))[:images_per_article]
            for p in imgs:
                size = p.stat().st_size
                if used + size > budget:
                    break
                zf.write(p, arcname=str(p.relative_to(report_dir.parent)))
                used += size
    return out


def send_mail(zip_path: Path, summary: str, date_str: str) -> bool:
    if os.getenv("SEND_EMAIL", "true").lower() not in {"1", "true", "yes", "y"}:
        print("[INFO] SEND_EMAIL disabled; skipping mail.")
        return False
    smtp_host = os.getenv("SMTP_HOST", "smtp.qq.com").strip() or "smtp.qq.com"
    smtp_port = int(os.getenv("SMTP_PORT", "465"))
    user = os.getenv("SMTP_USER", "").strip()
    password = os.getenv("SMTP_PASSWORD", "").replace(" ", "").strip()
    recipients = os.getenv("REPORT_TO", "").strip()
    if not user or not password or not recipients:
        print("[WARN] SMTP secrets incomplete; skipping email.", file=sys.stderr)
        return False
    data = zip_path.read_bytes()
    max_mb = float(os.getenv("MAX_EMAIL_ATTACHMENT_MB", "22"))
    if len(data) > max_mb * 1024 * 1024:
        print(f"[WARN] Email ZIP {len(data)/1024/1024:.1f} MB > {max_mb} MB; skipping email.", file=sys.stderr)
        return False
    msg = EmailMessage()
    msg["From"], msg["To"] = user, recipients
    msg["Subject"] = f"SOFC/SOEC 竞品情报日报 {date_str}"
    msg.set_content(summary[:18000] + ("\n\n（完整摘要见附件）" if len(summary) > 18000 else ""))
    msg.add_attachment(data, maintype="application", subtype="zip", filename=zip_path.name)
    with smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=40) as smtp:
        smtp.login(user, password)
        smtp.send_message(msg)
    print(f"[INFO] Email sent via {smtp_host}:{smtp_port} to {recipients}")
    return True


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default="config/competitors.yaml")
    parser.add_argument("--output-root", default="output")
    parser.add_argument("--dist", default="dist")
    parser.add_argument("--lookback-days", type=int, default=None)
    args = parser.parse_args()
    cfg = load_config(Path(args.config))
    lookback_days = args.lookback_days or int(cfg.get("lookback_days", 3))
    max_articles = int(cfg.get("max_articles_per_competitor", 5))
    pool_limit = int(cfg.get("candidate_pool_per_competitor", 28))
    max_images = int(cfg.get("max_images_per_article", 12))
    run_time = datetime.now(TZ)
    date_str = run_time.strftime("%Y-%m-%d")
    report_dir = Path(args.output_root) / date_str
    if report_dir.exists():
        shutil.rmtree(report_dir)
    report_dir.mkdir(parents=True, exist_ok=True)
    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.8,zh-CN;q=0.6"})
    metas: list[dict[str, Any]] = []
    rejected: list[dict[str, str]] = []
    global_items: list[dict[str, Any]] = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=["--disable-dev-shm-usage", "--no-sandbox", "--disable-blink-features=AutomationControlled"])
        try:
            for competitor in cfg.get("competitors", []):
                print(f"\n=== {competitor['name']} ===")
                candidates: list[Candidate] = []
                explicit_count = 0
                for source_cfg in competitor.get("source_pages", []):
                    rows = source_page_candidates(browser, competitor, source_cfg, lookback_days)
                    explicit_count += len(rows)
                    candidates.extend(rows)
                site_rows = sitemap_candidates(session, competitor, lookback_days)
                rss_rows = rss_candidates(competitor, lookback_days)
                candidates.extend(site_rows)
                candidates.extend(rss_rows)
                print(f"[INFO] explicit={explicit_count}, sitemap={len(site_rows)}, rss={len(rss_rows)}")
                candidates = dedupe_candidates(candidates, pool_limit)
                valid: list[dict[str, Any]] = []
                for cand in candidates:
                    checked, reason = preflight(browser, cand, competitor, lookback_days)
                    if not checked:
                        rejected.append({"competitor": competitor["name"], "title": cand.title, "url": cand.url, "reason": reason})
                        print(f"[SKIP] {cand.title} :: {reason}")
                        continue
                    if any(same_event(checked["title"], x["title"]) for x in valid):
                        rejected.append({"competitor": competitor["name"], "title": checked["title"], "url": checked["final_url"], "reason": "同一事件重复报道"})
                        print(f"[SKIP] {checked['title']} :: duplicate story")
                        continue
                    duplicate = None
                    checked_url = normalize_url(checked["final_url"])
                    for entry in global_items:
                        old_meta = entry["meta"]
                        same_url = normalize_url(old_meta.get("final_url") or old_meta.get("url") or "") == checked_url
                        same_story = same_event(checked["title"], old_meta.get("title", ""))
                        if same_url or same_story:
                            duplicate = entry
                            break
                    if duplicate:
                        old_meta = duplicate["meta"]
                        related = list(old_meta.get("related_competitors") or [old_meta.get("competitor", "Unknown")])
                        if competitor["name"] not in related:
                            related.append(competitor["name"])
                            old_meta["related_competitors"] = related
                            duplicate["metadata_path"].write_text(
                                json.dumps(old_meta, ensure_ascii=False, indent=2), encoding="utf-8"
                            )
                        rejected.append({
                            "competitor": competitor["name"], "title": checked["title"],
                            "url": checked["final_url"],
                            "reason": f"跨竞品重复，已关联至：{old_meta.get('competitor', 'Unknown')}",
                        })
                        print(f"[SKIP] {checked['title']} :: global duplicate -> {old_meta.get('competitor')}")
                        continue
                    valid.append(checked)
                    if len(valid) >= max_articles:
                        break
                print(f"[INFO] validated={len(valid)}")
                comp_dir = report_dir / slugify(competitor["name"], 50)
                for idx, checked in enumerate(valid, start=1):
                    folder = comp_dir / f"{idx:02d}_{slugify(checked['title'])}"
                    meta = archive_selected(browser, checked, competitor, folder, max_images)
                    if meta.get("status") == "archived":
                        metas.append(meta)
                        global_items.append({"meta": meta, "metadata_path": folder / "metadata.json"})
                    else:
                        rejected.append({"competitor": competitor["name"], "title": checked["title"], "url": checked["final_url"], "reason": meta.get("error", "archive failed")})
                    time.sleep(0.2)
        finally:
            browser.close()
    summary = write_summary(report_dir, metas, rejected, run_time, lookback_days)
    dist = Path(args.dist)
    full_zip = create_full_zip(report_dir, dist, date_str)
    email_zip = create_email_zip(
        report_dir, dist, date_str,
        int(cfg.get("email_raw_budget_mb", 18)), int(cfg.get("email_images_per_article", 6)),
    )
    print(f"[INFO] Full ZIP: {full_zip.stat().st_size/1024/1024:.1f} MB")
    print(f"[INFO] Email ZIP: {email_zip.stat().st_size/1024/1024:.1f} MB")
    try:
        send_mail(email_zip, summary, date_str)
    except Exception as exc:
        print(f"[ERROR] Email failed: {type(exc).__name__}: {exc}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
