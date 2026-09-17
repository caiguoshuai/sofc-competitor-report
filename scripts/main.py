#!/usr/bin/env python3
from __future__ import annotations

import argparse
import email.utils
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
import zipfile
from dataclasses import dataclass, asdict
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

try:
    from openai import OpenAI
except Exception:
    OpenAI = None

TZ = ZoneInfo("Asia/Shanghai")
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/128.0 Safari/537.36"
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


def slugify(value: str, max_len: int = 90) -> str:
    value = re.sub(r"[\\/:*?\"<>|]", "_", value)
    value = re.sub(r"\s+", "_", value.strip())
    value = re.sub(r"_+", "_", value)
    return (value[:max_len] or "article").strip("_.")


def load_config(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def parse_json_array(text: str) -> list[dict[str, Any]]:
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.I)
    text = re.sub(r"\s*```$", "", text)
    start, end = text.find("["), text.rfind("]")
    if start >= 0 and end > start:
        text = text[start : end + 1]
    data = json.loads(text)
    if not isinstance(data, list):
        raise ValueError("Expected a JSON array")
    return [x for x in data if isinstance(x, dict)]


def discover_with_openai(competitor: dict[str, Any], lookback_days: int) -> list[Candidate]:
    api_key = os.getenv("OPENAI_API_KEY", "").strip()
    if not api_key or OpenAI is None:
        return []

    model = os.getenv("OPENAI_MODEL", "gpt-5.6-luna")
    domains = competitor.get("domains", [])
    queries = competitor.get("queries", [])
    prompt = f"""
Find meaningful public updates from the last {lookback_days} days about this SOFC/SOEC competitor.
Competitor: {competitor['name']}
Preferred official domains: {', '.join(domains)}
Topics/queries: {', '.join(queries)}

Prioritize official company pages, press releases, product/technology updates, partnerships,
projects, contracts, factory/capacity changes, patents/technical publications, policy-relevant moves,
and credible major-media reporting. Prefer official URLs when available.

Return ONLY a JSON array. Each object must contain:
- title
- url
- published (YYYY-MM-DD if known, otherwise empty string)
- source
- why_relevant (1 short Chinese sentence)

Return at most 12 items. Do not invent URLs. Exclude generic evergreen pages unless they materially changed recently.
""".strip()

    client = OpenAI(api_key=api_key)
    response = client.responses.create(
        model=model,
        tools=[{"type": "web_search"}],
        input=prompt,
    )
    rows = parse_json_array(response.output_text)
    result: list[Candidate] = []
    for row in rows:
        url = str(row.get("url", "")).strip()
        title = str(row.get("title", "")).strip()
        if not url or not title:
            continue
        result.append(
            Candidate(
                competitor=competitor["name"],
                title=title,
                url=url,
                published=str(row.get("published", "") or ""),
                source=str(row.get("source", "") or ""),
                why_relevant=str(row.get("why_relevant", "") or ""),
                discovery_method="openai_web_search",
            )
        )
    return result


def discover_with_rss(competitor: dict[str, Any], lookback_days: int) -> list[Candidate]:
    """No-key fallback using Google News RSS. URLs may be Google News redirect links."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=lookback_days + 1)
    result: list[Candidate] = []
    queries = list(competitor.get("queries", []))
    domains = competitor.get("domains", [])
    for domain in domains:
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
                        why_relevant=f"命中检索词：{query}",
                        discovery_method="google_news_rss",
                    )
                )
        except Exception as exc:
            print(f"[WARN] RSS discovery failed for {query}: {exc}", file=sys.stderr)
    return result


def normalize_url(url: str) -> str:
    try:
        p = urllib.parse.urlsplit(url)
        query = urllib.parse.parse_qsl(p.query, keep_blank_values=True)
        query = [(k, v) for k, v in query if not k.lower().startswith("utm_")]
        return urllib.parse.urlunsplit((p.scheme, p.netloc.lower(), p.path.rstrip("/"), urllib.parse.urlencode(query), ""))
    except Exception:
        return url


def dedupe(candidates: list[Candidate], limit: int) -> list[Candidate]:
    seen_urls: set[str] = set()
    seen_titles: set[str] = set()
    out: list[Candidate] = []
    for item in candidates:
        if not item.title or not item.url:
            continue
        url_key = normalize_url(item.url)
        title_key = re.sub(r"\W+", "", item.title).lower()
        if url_key in seen_urls or title_key in seen_titles:
            continue
        seen_urls.add(url_key)
        seen_titles.add(title_key)
        out.append(item)
        if len(out) >= limit:
            break
    return out


def safe_ext(url: str, content_type: str) -> str:
    ext = Path(urllib.parse.urlsplit(url).path).suffix.lower()
    if ext in {".jpg", ".jpeg", ".png", ".webp", ".gif"}:
        return ext
    guessed = mimetypes.guess_extension((content_type or "").split(";")[0].strip()) or ".jpg"
    return ".jpg" if guessed == ".jpe" else guessed


def article_image_urls(soup: BeautifulSoup, base_url: str) -> list[str]:
    urls: list[str] = []
    for selector, attr in [
        ('meta[property="og:image"]', "content"),
        ('meta[name="twitter:image"]', "content"),
    ]:
        node = soup.select_one(selector)
        if node and node.get(attr):
            urls.append(urllib.parse.urljoin(base_url, node.get(attr)))
    for img in soup.find_all("img"):
        src = img.get("src") or img.get("data-src") or img.get("data-lazy-src")
        if src:
            urls.append(urllib.parse.urljoin(base_url, src))
    deduped: list[str] = []
    seen: set[str] = set()
    for u in urls:
        if u.startswith("http") and u not in seen:
            seen.add(u)
            deduped.append(u)
    return deduped


def render_offline_html(candidate: Candidate, text: str, images: list[str], final_url: str) -> str:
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
</div>
<pre>{html.escape(text)}</pre>
<h2>已保存图片</h2>
{image_html or '<p>未保存到可用图片。</p>'}
</body></html>"""


def archive_article(session: requests.Session, candidate: Candidate, article_dir: Path, max_images: int) -> dict[str, Any]:
    article_dir.mkdir(parents=True, exist_ok=True)
    meta: dict[str, Any] = asdict(candidate)
    meta.update({"status": "pending", "final_url": candidate.url, "saved_images": [], "error": ""})

    try:
        resp = session.get(candidate.url, timeout=35, allow_redirects=True)
        resp.raise_for_status()
        final_url = resp.url
        content_type = resp.headers.get("content-type", "")
        meta["final_url"] = final_url
        meta["http_status"] = resp.status_code
        meta["content_type"] = content_type

        if "html" not in content_type.lower() and "text" not in content_type.lower():
            raw_path = article_dir / "source.bin"
            raw_path.write_bytes(resp.content)
            meta["status"] = "saved_non_html"
            return meta

        source_html = resp.text
        (article_dir / "source.html").write_text(source_html, encoding="utf-8", errors="ignore")

        extracted = trafilatura.extract(
            source_html,
            url=final_url,
            include_links=True,
            include_tables=True,
            output_format="markdown",
        ) or ""
        if len(extracted.strip()) < 200:
            soup_fallback = BeautifulSoup(source_html, "html.parser")
            for tag in soup_fallback(["script", "style", "noscript", "svg"]):
                tag.decompose()
            extracted = "\n".join(x.strip() for x in soup_fallback.stripped_strings)

        (article_dir / "article.md").write_text(extracted, encoding="utf-8")

        soup = BeautifulSoup(source_html, "html.parser")
        assets_dir = article_dir / "assets"
        saved_images: list[str] = []
        for idx, image_url in enumerate(article_image_urls(soup, final_url)[: max_images * 3], start=1):
            if len(saved_images) >= max_images:
                break
            try:
                ir = session.get(image_url, timeout=20, stream=True, headers={"Referer": final_url})
                ir.raise_for_status()
                ctype = ir.headers.get("content-type", "")
                if not ctype.lower().startswith("image/"):
                    continue
                data = ir.content
                if len(data) < 4_000 or len(data) > 12_000_000:
                    continue
                assets_dir.mkdir(parents=True, exist_ok=True)
                ext = safe_ext(image_url, ctype)
                img_path = assets_dir / f"image_{len(saved_images)+1:02d}{ext}"
                img_path.write_bytes(data)
                saved_images.append(str(Path("assets") / img_path.name))
                time.sleep(0.15)
            except Exception:
                continue

        meta["saved_images"] = saved_images
        meta["status"] = "archived"
        (article_dir / "index.html").write_text(
            render_offline_html(candidate, extracted, saved_images, final_url),
            encoding="utf-8",
        )
    except Exception as exc:
        meta["status"] = "failed"
        meta["error"] = f"{type(exc).__name__}: {exc}"
        (article_dir / "FAILED.txt").write_text(meta["error"], encoding="utf-8")
    finally:
        (article_dir / "metadata.json").write_text(
            json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    return meta


def write_summary(report_dir: Path, all_meta: list[dict[str, Any]], run_time: datetime, lookback_days: int) -> str:
    archived = [m for m in all_meta if m.get("status") == "archived"]
    failed = [m for m in all_meta if m.get("status") == "failed"]
    lines = [
        f"# SOFC/SOEC 竞品情报日报 - {run_time:%Y-%m-%d}",
        "",
        f"检索窗口：最近 {lookback_days} 天",
        f"发现条目：{len(all_meta)}；成功归档：{len(archived)}；抓取失败：{len(failed)}",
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

    msg = EmailMessage()
    msg["From"] = user
    msg["To"] = recipients
    msg["Subject"] = f"SOFC/SOEC 竞品情报日报 {date_str}"
    body = summary
    if len(body) > 18_000:
        body = body[:18_000] + "\n\n（正文过长，完整内容见附件 summary.md）"
    msg.set_content(body)
    data = zip_path.read_bytes()
    msg.add_attachment(data, maintype="application", subtype="zip", filename=zip_path.name)

    max_mb = float(os.getenv("MAX_EMAIL_ATTACHMENT_MB", "22"))
    if len(data) > max_mb * 1024 * 1024:
        print(
            f"[WARN] ZIP is {len(data)/1024/1024:.1f} MB, above configured email limit {max_mb} MB; skipping email.",
            file=sys.stderr,
        )
        return False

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
    max_images = int(config.get("max_images_per_article", 8))

    run_time = datetime.now(TZ)
    date_str = run_time.strftime("%Y-%m-%d")
    report_dir = Path(args.output_root) / date_str
    if report_dir.exists():
        shutil.rmtree(report_dir)
    report_dir.mkdir(parents=True, exist_ok=True)

    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.8,zh-CN;q=0.6"})

    all_meta: list[dict[str, Any]] = []
    for competitor in config.get("competitors", []):
        print(f"\n=== {competitor['name']} ===")
        candidates: list[Candidate] = []
        try:
            candidates = discover_with_openai(competitor, lookback_days)
            if candidates:
                print(f"[INFO] OpenAI web search found {len(candidates)} candidates")
        except Exception as exc:
            print(f"[WARN] OpenAI discovery failed: {exc}", file=sys.stderr)

        if not candidates:
            candidates = discover_with_rss(competitor, lookback_days)
            print(f"[INFO] RSS fallback found {len(candidates)} candidates")

        candidates = dedupe(candidates, max_articles)
        comp_dir = report_dir / slugify(competitor["name"], 50)
        for idx, candidate in enumerate(candidates, start=1):
            print(f"[{idx}/{len(candidates)}] {candidate.title}")
            folder = comp_dir / f"{idx:02d}_{slugify(candidate.title)}"
            meta = archive_article(session, candidate, folder, max_images)
            all_meta.append(meta)
            time.sleep(0.4)

    summary = write_summary(report_dir, all_meta, run_time, lookback_days)
    zip_path = create_zip(report_dir, Path(args.dist), date_str)
    print(f"[INFO] ZIP created: {zip_path} ({zip_path.stat().st_size/1024/1024:.1f} MB)")

    try:
        send_mail(zip_path, summary, date_str)
    except Exception as exc:
        print(f"[ERROR] Email failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        # Do not fail the whole run: the ZIP artifact is still valuable.

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
