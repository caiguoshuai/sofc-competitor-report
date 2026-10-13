#!/usr/bin/env python3
from __future__ import annotations

import argparse
import html
import hashlib
import json
import mimetypes
import os
import re
import shutil
import smtplib
import urllib.parse
import zipfile
from email.message import EmailMessage
from pathlib import Path
from typing import Any

import requests
from playwright.sync_api import sync_playwright

CATEGORIES = [
    "01_国内竞品与产业链",
    "02_海外SOFC系统厂商",
    "03_SOEC与电解制氢",
    "04_供应链材料与核心部件",
    "05_论文专利政策趋势",
]

CATEGORY_ALIASES = {
    "01_国内竞品与产线建设": "01_国内竞品与产业链",
    "02_海外系统厂商与商业化": "02_海外SOFC系统厂商",
    "03_技术平台与供应链合作": "04_供应链材料与核心部件",
    "04_论文专利政策与行业趋势": "05_论文专利政策趋势",
}

CONTENT_SELECTORS = [
    ".TRS_Editor",
    ".article-content",
    ".article_content",
    ".news_content",
    ".news-content",
    ".content",
    "article",
    "main",
]
USER_AGENT = "Mozilla/5.0 (compatible; SOFC-Competitor-Archive/2.0)"
MAX_SOURCE_WORDS = 200
MAX_PAGE_IMAGES = 8


def safe_name(value: str, limit: int = 90) -> str:
    value = re.sub(r'[\\/:*?"<>|]', "_", value or "")
    value = re.sub(r"\s+", "_", value.strip())
    value = re.sub(r"_+", "_", value)
    return (value[:limit] or "item").strip("._")


def short_path_name(value: str, limit: int, identity: str = "") -> str:
    """Keep archive paths short and stable, without losing full titles in HTML."""
    full = safe_name(value, 10000)
    if len(full) <= limit and not identity:
        return full
    digest = hashlib.sha256((identity or value).encode("utf-8")).hexdigest()[:10]
    return f"{full[:limit - 11].rstrip('._') or 'item'}_{digest}"


def company_path_name(company: str) -> str:
    return short_path_name(company, 42)


def article_path_name(title: str, source_url: str) -> str:
    return short_path_name(title, 48, source_url or title)


def load_handoff(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("handoff root must be an object")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(data.get("date", ""))):
        raise ValueError("handoff.date must be YYYY-MM-DD")
    if not isinstance(data.get("items"), list):
        raise ValueError("handoff.items must be an array")
    return data


def first_meta(page, names: list[str]) -> str:
    for name in names:
        value = page.locator(f'meta[name="{name}"]').first.get_attribute("content") if page.locator(f'meta[name="{name}"]').count() else None
        if not value and page.locator(f'meta[property="{name}"]').count():
            value = page.locator(f'meta[property="{name}"]').first.get_attribute("content")
        if value:
            return value.strip()
    return ""


def trim_words(text: str, limit: int = MAX_SOURCE_WORDS) -> str:
    words = re.findall(r"\S+", text or "")
    if len(words) <= limit:
        return " ".join(words)
    return " ".join(words[:limit]) + " …"


def extract_page(page, source_url: str) -> dict[str, Any]:
    page.goto(source_url, wait_until="domcontentloaded", timeout=45000)
    try:
        page.wait_for_load_state("networkidle", timeout=12000)
    except Exception:
        pass
    page.wait_for_timeout(1500)

    canonical = ""
    if page.locator('link[rel="canonical"]').count():
        canonical = page.locator('link[rel="canonical"]').first.get_attribute("href") or ""
    lang = page.locator("html").first.get_attribute("lang") or ""
    title = page.title().strip()
    author = first_meta(page, ["author", "article:author"])
    published = first_meta(page, ["article:published_time", "date", "publish-date", "datePublished"])
    description = first_meta(page, ["description", "og:description"])

    # Enterprise/government sites often use CMS-specific divs rather than semantic
    # article/main elements. Score every matching candidate and keep the richest
    # visible text block instead of trusting the first selector blindly.
    candidates: list[dict[str, Any]] = []
    for selector in CONTENT_SELECTORS:
        locator = page.locator(selector)
        for i in range(min(locator.count(), 8)):
            try:
                text = locator.nth(i).inner_text(timeout=4000).strip()
            except Exception:
                continue
            normalized = re.sub(r"\\s+", " ", text).strip()
            if len(normalized) >= 120:
                candidates.append({"selector": selector, "index": i, "text": text, "length": len(normalized)})

    if candidates:
        best = max(candidates, key=lambda row: row["length"])
        body_text = str(best["text"])
        content_selector = str(best["selector"])
        content_index = int(best["index"])
    else:
        body_text = page.locator("body").inner_text(timeout=5000)
        content_selector = "body"
        content_index = 0

    content_root = page.locator(content_selector).nth(content_index)
    headings = content_root.locator("h1, h2, h3").all_inner_texts()
    headings = [re.sub(r"\\s+", " ", x).strip() for x in headings if x.strip()][:40]
    clean_body = re.sub(r"\\n{3,}", "\\n\\n", body_text).strip()
    excerpt = trim_words(re.sub(r"\\s+", " ", clean_body), MAX_SOURCE_WORDS)

    images = content_root.locator("img").evaluate_all(
        """(imgs) => imgs.map((img) => {
          const fig = img.closest('figure');
          const cap = fig ? fig.querySelector('figcaption') : null;
          const lazy = img.dataset.src || img.getAttribute('data-original') ||
                       img.getAttribute('data-lazy-src') || img.getAttribute('data-url') || '';
          // Prefer the explicit lazy-load source: many enterprise CMS pages keep a
          // placeholder in src/currentSrc until the image scrolls into view.
          const raw = lazy || img.currentSrc || img.getAttribute('src') || '';
          let url = raw;
          try { url = raw ? new URL(raw, document.baseURI).href : ''; } catch (_) {}
          return {
            url,
            alt: img.alt || '',
            caption: cap ? cap.innerText.trim() : '',
            width: img.naturalWidth || img.width || 0,
            height: img.naturalHeight || img.height || 0
          };
        }).filter(x => x.url && !x.url.startsWith('data:'))"""
    )
    seen = set()
    clean_images = []
    for row in images:
        url = str(row.get("url") or "")
        if not url or url in seen:
            continue
        seen.add(url)
        if int(row.get("width") or 0) and int(row.get("height") or 0):
            if int(row.get("width") or 0) < 180 or int(row.get("height") or 0) < 120:
                continue
        clean_images.append(row)
        if len(clean_images) >= MAX_PAGE_IMAGES:
            break

    return {
        "requested_url": source_url,
        "final_url": page.url,
        "canonical_url": canonical,
        "title": title,
        "language": lang,
        "author": author,
        "published_meta": published,
        "description": description,
        "headings": headings,
        "source_excerpt": excerpt,
        "article_text": clean_body,
        "content_selector": content_selector,
        "images": clean_images,
    }


def filename_from_url(url: str, fallback: str, content_type: str = "") -> str:
    name = Path(urllib.parse.unquote(urllib.parse.urlsplit(url).path)).name
    if not name or "." not in name:
        ext = mimetypes.guess_extension(content_type.split(";")[0].strip()) if content_type else None
        name = fallback + (ext or "")
    return safe_name(name, 120)


def download_resource(session: requests.Session, url: str, dest_dir: Path, fallback: str,
                      budget: dict[str, int], per_file_limit: int) -> dict[str, Any]:
    result: dict[str, Any] = {"url": url, "saved": False}
    target = None
    written = 0
    if not url:
        result["error"] = "empty url"
        return result
    try:
        with session.get(url, timeout=30, stream=True, allow_redirects=True) as response:
            result["status_code"] = response.status_code
            result["final_url"] = response.url
            if not response.ok:
                result["error"] = f"HTTP {response.status_code}"
                return result
            ctype = response.headers.get("content-type", "")
            name = filename_from_url(response.url, fallback, ctype)
            dest_dir.mkdir(parents=True, exist_ok=True)
            target = dest_dir / name
            with target.open("wb") as f:
                for chunk in response.iter_content(65536):
                    if not chunk:
                        continue
                    if written + len(chunk) > per_file_limit:
                        raise ValueError("resource exceeds per-file limit")
                    if budget["used"] + len(chunk) > budget["limit"]:
                        raise ValueError("resource budget exhausted")
                    f.write(chunk)
                    written += len(chunk)
                    budget["used"] += len(chunk)
            result.update({"saved": True, "file": target.name, "bytes": written, "content_type": ctype})
            return result
    except Exception as exc:
        if target and target.exists():
            try:
                budget["used"] -= target.stat().st_size
                target.unlink()
            except Exception:
                pass
        result["error"] = f"{type(exc).__name__}: {exc}"
        return result


def render_paragraphs(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return '<p class="muted">暂无。</p>'
    return "".join(f"<p>{html.escape(p.strip())}</p>" for p in re.split(r"\n\s*\n", text) if p.strip())


def build_source_html(item: dict[str, Any], capture: dict[str, Any], image_rows: list[dict[str, Any]]) -> str:
    original_title = str(item.get("original_title") or capture.get("title") or item.get("title") or "Source information")
    published = str(item.get("published") or capture.get("published_meta") or "")
    author = str(item.get("author_or_org") or capture.get("author") or item.get("source") or "")
    final_url = str(capture.get("final_url") or item.get("source_url") or "")
    language = str(item.get("original_language") or capture.get("language") or "")
    description = str(capture.get("description") or "")
    excerpt = str(capture.get("source_excerpt") or "")
    image_html = []
    for row in image_rows:
        caption = html.escape(str(row.get("caption") or row.get("alt") or ""))
        src_url = html.escape(str(row.get("url") or ""), quote=True)
        if row.get("saved") and row.get("file"):
            local = html.escape("original/images/" + str(row["file"]), quote=True)
            image_html.append(f'<figure><img src="{local}"><figcaption>{caption}</figcaption><a class="small" href="{src_url}">查看原图 URL</a></figure>')
    return f'''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>原始来源｜{html.escape(original_title)}</title>
<style>body{{max-width:900px;margin:42px auto;padding:0 24px;font-family:Arial,"Microsoft YaHei",sans-serif;line-height:1.75;color:#202124}}h1{{font-size:28px;line-height:1.35}}h2{{margin-top:34px}}.card{{background:#f7f8fa;border:1px solid #e6e8eb;border-radius:12px;padding:18px 20px}}.grid{{display:grid;grid-template-columns:110px 1fr;gap:8px 18px}}.label,.muted{{color:#6b7280}}a{{color:#1558d6;word-break:break-all}}figure{{margin:28px 0}}img{{max-width:100%;height:auto;border-radius:8px}}figcaption,.small{{font-size:14px;color:#6b7280}}</style></head><body>
<p><a href="index.html">← 返回情报阅读页</a></p><h1>原始来源</h1>
<div class="card grid"><div class="label">标题</div><div>{html.escape(original_title)}</div><div class="label">来源</div><div>{html.escape(author)}</div><div class="label">发布日期</div><div>{html.escape(published)}</div><div class="label">语言</div><div>{html.escape(language)}</div><div class="label">原始网址</div><div><a href="{html.escape(final_url, quote=True)}">{html.escape(final_url)}</a></div></div>
<h2>来源描述</h2>{render_paragraphs(description)}
<h2>关键原文摘录</h2>{render_paragraphs(excerpt)}
<h2>原始页面存档</h2><div class="card"><a href="original/page.html">HTML 快照</a> · <a href="original/page.mhtml">MHTML</a> · <a href="original/screenshot.png">整页截图</a> · <a href="browser_capture.json">抓取记录</a></div>
<h2>提取图片</h2>{''.join(image_html) if image_html else '<p class="muted">未发现可归档图片。</p>'}
</body></html>'''


def fallback_analysis_html(item: dict[str, Any]) -> str:
    raw = str(item.get("analysis_zh_html") or item.get("offline_html") or "").strip()
    if raw:
        return raw
    text = str(item.get("why_relevant") or "暂无中文分析。")
    return f'<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><title>中文分析</title></head><body><h1>中文分析</h1><p>{html.escape(text)}</p></body></html>'


def build_article_markdown(item: dict[str, Any], capture: dict[str, Any]) -> str:
    title = str(item.get("original_title") or item.get("title") or capture.get("title") or "未命名资料")
    source = str(item.get("source") or item.get("author_or_org") or capture.get("author") or "")
    url = str(capture.get("final_url") or item.get("source_url") or "")
    published = str(item.get("published") or capture.get("published_meta") or "")
    body = str(capture.get("article_text") or "").strip()
    return f"# {title}\n\n来源：{source}\n\nURL：{url}\n\n日期：{published}\n\n## 正文\n\n{body or '未能自动提取正文，请查看 source_info.html 或原始来源。'}\n"


def build_article_index(item: dict[str, Any], capture: dict[str, Any], image_rows: list[dict[str, Any]]) -> str:
    raw_title = str(item.get("original_title") or item.get("title") or "资料")
    title = html.escape(raw_title)
    company = html.escape(str(item.get("company") or ""))
    category = html.escape(str(item.get("category") or ""))
    published = html.escape(str(item.get("published") or capture.get("published_meta") or ""))
    source_url = html.escape(str(capture.get("final_url") or item.get("source_url") or ""), quote=True)
    ai = item.get("ai_analysis") if isinstance(item.get("ai_analysis"), dict) else {}
    one_line = str(ai.get("one_line") or item.get("why_relevant") or "").strip()
    key_facts = ai.get("key_facts") if isinstance(ai.get("key_facts"), list) else []
    facts_html = []
    for fact in key_facts:
        if isinstance(fact, dict):
            facts_html.append(f'<div class="fact"><span>{html.escape(str(fact.get("label") or "信息"))}</span><strong>{html.escape(str(fact.get("value") or ""))}</strong></div>')
        elif fact:
            facts_html.append(f'<div class="fact"><strong>{html.escape(str(fact))}</strong></div>')
    sections = [
        ("发生了什么", ai.get("what_happened")),
        ("为什么值得关注", ai.get("why_it_matters")),
        ("对 SOFC / SOEC 行业的意义", ai.get("industry_significance")),
        ("竞品与历史背景", ai.get("competitive_context")),
    ]
    analysis_html = "".join(f'<section><h2>{name}</h2>{render_paragraphs(value)}</section>' for name, value in sections if str(value or "").strip())
    follow = ai.get("follow_up") if isinstance(ai.get("follow_up"), list) else []
    follow_html = "".join(f"<li>{html.escape(str(x))}</li>" for x in follow if str(x).strip())
    body = str(capture.get("article_text") or "").strip()
    body_html = render_paragraphs(body)
    imgs = []
    for row in image_rows:
        if row.get("saved") and row.get("file"):
            cap = html.escape(str(row.get("caption") or row.get("alt") or ""))
            imgs.append(f'<figure><img src="original/images/{html.escape(str(row["file"]), quote=True)}"><figcaption>{cap}</figcaption></figure>')
    legacy_note = "" if ai else '<p class="legacy">这是旧版 handoff：本页使用 why_relevant 作为摘要；新生成情报会展示完整结构化 AI 分析。</p>'
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{title}</title>
<style>body{{max-width:920px;margin:42px auto;padding:0 24px;font-family:Arial,"Microsoft YaHei",sans-serif;line-height:1.78;color:#202124}}h1{{font-size:30px;line-height:1.35;margin-bottom:10px}}h2{{font-size:21px;margin-top:38px}}.meta{{color:#6b7280;margin-bottom:28px}}.lead{{font-size:19px;background:#f5f7fa;border-left:4px solid #3f66d4;padding:18px 20px;border-radius:6px}}.facts{{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:12px;margin:20px 0}}.fact{{border:1px solid #e3e6eb;border-radius:10px;padding:14px 16px}}.fact span{{display:block;color:#6b7280;font-size:13px;margin-bottom:4px}}.nav{{background:#f7f8fa;border-radius:10px;padding:14px 18px;margin:32px 0}}.legacy{{color:#8a5b00;background:#fff8e6;padding:10px 14px;border-radius:8px}}.article{{border-top:1px solid #e5e7eb;margin-top:42px;padding-top:8px}}figure{{margin:28px 0}}img{{max-width:100%;height:auto;border-radius:8px}}figcaption{{color:#6b7280;font-size:14px}}a{{color:#1558d6}}</style></head><body>
<h1>{title}</h1><div class="meta">{company} · {category} · {published} · <a href="{source_url}">原始网页 ↗</a></div>
<h2>一句话结论</h2><div class="lead">{html.escape(one_line) if one_line else "暂无摘要。"}</div>{legacy_note}
{('<h2>核心信息</h2><div class="facts">' + ''.join(facts_html) + '</div>') if facts_html else ''}
{analysis_html}
{('<section><h2>后续值得追踪</h2><ul>' + follow_html + '</ul></section>') if follow_html else ''}
<div class="article"><h2>原始正文</h2>{body_html}{''.join(imgs)}</div>
<div class="nav"><strong>证据与存档：</strong> <a href="source_info.html">原始来源信息</a> · <a href="original/page.html">网页快照</a> · <a href="original/page.mhtml">MHTML</a> · <a href="original/screenshot.png">整页截图</a> · <a href="article.md">Markdown 正文</a> · <a href="metadata.json">Metadata</a></div>
</body></html>"""


def build_company_indexes(root: Path, manifest: list[dict[str, Any]]) -> None:
    companies: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for row in manifest:
        companies.setdefault((row["category"], row["company"]), []).append(row)
    for (category, company), rows in companies.items():
        company_dir = root / category / company_path_name(company)
        parts = [f'<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{html.escape(company)}</title><style>body{{max-width:960px;margin:36px auto;padding:0 24px;font-family:Arial,"Microsoft YaHei",sans-serif;line-height:1.7}}li{{margin:12px 0}}</style></head><body><h1>{html.escape(company)}</h1><h2>收录资料</h2><ul>']
        for row in sorted(rows, key=lambda x: x.get("published", ""), reverse=True):
            rel = Path(row["article_index_file"]).relative_to(Path(category) / company_path_name(company))
            parts.append(f'<li>{html.escape(row.get("published") or "未知日期")}｜<a href="{html.escape(str(rel).replace(chr(92), "/"), quote=True)}">{html.escape(row["original_title"] or row["title"])}</a></li>')
        parts.append("</ul></body></html>")
        (company_dir / "index.html").write_text("\n".join(parts), encoding="utf-8")


def build_index(root: Path, data: dict[str, Any], manifest: list[dict[str, Any]]) -> None:
    summary = html.escape(str(data.get("summary") or ""))
    grouped: dict[str, dict[str, list[dict[str, Any]]]] = {c: {} for c in CATEGORIES}
    for row in manifest:
        grouped.setdefault(row["category"], {}).setdefault(row["company"], []).append(row)
    parts = [f'<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>SOFC竞品情报 {data["date"]}</title><style>body{{max-width:1050px;margin:36px auto;padding:0 24px;font-family:Arial,"Microsoft YaHei",sans-serif;line-height:1.7;color:#222}}.summary{{background:#f5f5f5;padding:16px 18px;border-radius:8px}}li{{margin:10px 0}}</style></head><body><h1>SOFC竞品情报｜{data["date"]}</h1><div class="summary">{summary or "今日无重大新增。"}</div><p>按“分类 → 公司 → 文章”组织，可离线浏览。</p>']
    for category in CATEGORIES:
        companies = grouped.get(category, {})
        parts.append(f"<h2>{html.escape(category)}</h2>")
        if not companies:
            parts.append("<p>无新增。</p>")
            continue
        parts.append("<ul>")
        for company, rows in sorted(companies.items()):
            href = f"{category}/{company_path_name(company)}/index.html"
            parts.append(f'<li><a href="{html.escape(href, quote=True)}"><strong>{html.escape(company)}</strong></a>（{len(rows)} 篇）</li>')
        parts.append("</ul>")
    parts.append("</body></html>")
    (root / "INDEX.html").write_text("\n".join(parts), encoding="utf-8")


def package(data: dict[str, Any], output_root: Path, dist: Path) -> Path:
    root = output_root / f"SOFC竞品情报_{data['date']}"
    if root.exists():
        shutil.rmtree(root)
    root.mkdir(parents=True)
    for category in CATEGORIES:
        (root / category).mkdir(parents=True, exist_ok=True)

    budget = {"used": 0, "limit": int(os.getenv("RESOURCE_BUDGET_MB", "15")) * 1024 * 1024}
    per_file_limit = int(os.getenv("RESOURCE_PER_FILE_MB", "8")) * 1024 * 1024
    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT})
    manifest: list[dict[str, Any]] = []

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, args=["--disable-dev-shm-usage", "--no-sandbox"])
        context = browser.new_context(user_agent=USER_AGENT, locale="en-US")
        try:
            for index, item in enumerate(data.get("items", []), start=1):
                if not isinstance(item, dict):
                    continue
                raw_category = str(item.get("category") or CATEGORIES[1])
                category = CATEGORY_ALIASES.get(raw_category, raw_category)
                if category not in CATEGORIES:
                    category = CATEGORIES[1]
                company = str(item.get("company") or "Unknown")
                title = str(item.get("title") or f"资料_{index}")
                original_title = str(item.get("original_title") or title)
                company_dir = root / category / company_path_name(company)
                source_url = str(item.get("source_url") or "").strip()
                item_dir = company_dir / "文章" / article_path_name(original_title, source_url)
                item_dir.mkdir(parents=True, exist_ok=True)
                capture: dict[str, Any] = {"error": "source_url missing"}
                if source_url:
                    page = context.new_page()
                    try:
                        capture = extract_page(page, source_url)
                        original_dir = item_dir / "original"
                        original_dir.mkdir(parents=True, exist_ok=True)
                        (original_dir / "page.html").write_text(page.content(), encoding="utf-8")
                        try:
                            page.screenshot(path=str(original_dir / "screenshot.png"), full_page=True)
                        except Exception as exc:
                            capture["screenshot_error"] = f"{type(exc).__name__}: {exc}"
                        try:
                            cdp = context.new_cdp_session(page)
                            snapshot = cdp.send("Page.captureSnapshot", {"format": "mhtml"})
                            (original_dir / "page.mhtml").write_text(str(snapshot.get("data") or ""), encoding="utf-8")
                            cdp.detach()
                        except Exception as exc:
                            capture["mhtml_error"] = f"{type(exc).__name__}: {exc}"
                    except Exception as exc:
                        capture = {"requested_url": source_url, "error": f"{type(exc).__name__}: {exc}"}
                    finally:
                        page.close()

                image_rows = []
                for n, row in enumerate(capture.get("images") or [], start=1):
                    d = download_resource(session, str(row.get("url") or ""), item_dir / "original" / "images", f"image_{n:03d}", budget, per_file_limit)
                    d.update({"alt": row.get("alt", ""), "caption": row.get("caption", ""), "width": row.get("width", 0), "height": row.get("height", 0)})
                    image_rows.append(d)

                document_rows = []
                for n, doc in enumerate(item.get("documents") or [], start=1):
                    if isinstance(doc, str):
                        url, extra = doc, {}
                    elif isinstance(doc, dict):
                        url, extra = str(doc.get("url") or ""), doc
                    else:
                        continue
                    fallback = safe_name(str(extra.get("filename") or f"document_{n:03d}"), 90)
                    row = download_resource(session, url, item_dir / "documents", fallback, budget, per_file_limit)
                    if extra.get("description"):
                        row["description"] = extra["description"]
                    document_rows.append(row)

                source_info = item_dir / "source_info.html"
                source_info.write_text(build_source_html(item, capture, image_rows), encoding="utf-8")
                analysis_html = fallback_analysis_html(item)
                analysis_file = item_dir / "analysis.html"
                analysis_file.write_text(analysis_html, encoding="utf-8")
                # Keep the legacy filename during migration.
                (item_dir / "analysis_zh.html").write_text(analysis_html, encoding="utf-8")
                (item_dir / "article.md").write_text(build_article_markdown(item, capture), encoding="utf-8")
                article_index = item_dir / "index.html"
                article_index.write_text(build_article_index(item, capture, image_rows), encoding="utf-8")
                (item_dir / "browser_capture.json").write_text(json.dumps(capture, ensure_ascii=False, indent=2), encoding="utf-8")

                metadata = {
                    "category": category,
                    "company": company,
                    "title": title,
                    "original_title": original_title,
                    "original_language": str(item.get("original_language") or capture.get("language") or ""),
                    "published": str(item.get("published") or capture.get("published_meta") or ""),
                    "author_or_org": str(item.get("author_or_org") or capture.get("author") or item.get("source") or ""),
                    "source": str(item.get("source") or ""),
                    "source_url": source_url,
                    "final_url": str(capture.get("final_url") or source_url),
                    "why_relevant": str(item.get("why_relevant") or ""),
                    "ai_analysis": item.get("ai_analysis") if isinstance(item.get("ai_analysis"), dict) else {},
                    "archive_status": str(item.get("archive_status") or ("source captured" if not capture.get("error") else "source capture incomplete")),
                    "images": image_rows,
                    "documents": document_rows,
                }
                (item_dir / "metadata.json").write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
                source_map = item.get("source_map") if isinstance(item.get("source_map"), dict) else {}
                source_map = {**source_map, "browser_capture": capture, "resource_downloads": {"images": image_rows, "documents": document_rows}}
                (item_dir / "source_map.json").write_text(json.dumps(source_map, ensure_ascii=False, indent=2), encoding="utf-8")
                manifest.append({
                    **metadata,
                    "source_info_file": str(source_info.relative_to(root)).replace("\\", "/"),
                    "analysis_file": str(analysis_file.relative_to(root)).replace("\\", "/"),
                    "article_index_file": str(article_index.relative_to(root)).replace("\\", "/"),
                })
        finally:
            context.close()
            browser.close()

    (root / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    build_company_indexes(root, manifest)
    build_index(root, data, manifest)
    dist.mkdir(parents=True, exist_ok=True)
    zip_path = dist / f"SOFC_competitor_handoff_{data['date']}.zip"
    if zip_path.exists():
        zip_path.unlink()
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for p in sorted(root.rglob("*")):
            if p.is_file():
                zf.write(p, arcname=str(Path(root.name) / p.relative_to(root)))
    return zip_path


def split_recipients(raw: str) -> list[str]:
    return [x.strip() for x in re.split(r"[,;]", raw) if x.strip()]


def send_mail(zip_path: Path, data: dict[str, Any]) -> None:
    if os.getenv("SEND_EMAIL", "true").lower() not in {"1", "true", "yes", "y"}:
        print("[INFO] SEND_EMAIL disabled; skipping mail.")
        return
    host = os.getenv("SMTP_HOST", "smtp.qq.com").strip() or "smtp.qq.com"
    port = int(os.getenv("SMTP_PORT", "465"))
    user = os.getenv("SMTP_USER", "").strip()
    password = os.getenv("SMTP_PASSWORD", "").replace(" ", "").strip()
    recipients = split_recipients(os.getenv("REPORT_TO", "").strip())
    if not user or not password or not recipients:
        raise RuntimeError("SMTP_USER / SMTP_PASSWORD / REPORT_TO is incomplete")
    max_mb = float(os.getenv("MAX_EMAIL_ATTACHMENT_MB", "20"))
    size_mb = zip_path.stat().st_size / 1024 / 1024
    if size_mb > max_mb:
        raise RuntimeError(f"ZIP {size_mb:.1f} MB exceeds mail limit {max_mb:.1f} MB")
    msg = EmailMessage()
    msg["From"] = user
    msg["To"] = ", ".join(recipients)
    msg["Subject"] = f"SOFC competitor source-first archive {data['date']}"
    msg.set_content(f"本次收录 {len(data.get('items') or [])} 条资料。\n\n主阅读页：index.html（AI 分析 + 原始正文）\n证据核验页：source_info.html\n\n{str(data.get('summary') or '')[:6000]}")
    msg.add_attachment(zip_path.read_bytes(), maintype="application", subtype="zip", filename=zip_path.name)
    envelope = list(dict.fromkeys(recipients + [user]))
    with smtplib.SMTP_SSL(host, port, timeout=45) as smtp:
        smtp.login(user, password)
        refused = smtp.send_message(msg, from_addr=user, to_addrs=envelope)
    if refused:
        raise RuntimeError(f"SMTP refused {len(refused)} recipient(s)")
    print(f"[INFO] SMTP accepted all recipients via {host}:{port}; to_count={len(recipients)}; control_copy=sender; attachment={zip_path.name}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--handoff", required=True)
    parser.add_argument("--output-root", default="handoff_output")
    parser.add_argument("--dist", default="dist_handoff")
    args = parser.parse_args()
    data = load_handoff(Path(args.handoff))
    zip_path = package(data, Path(args.output_root), Path(args.dist))
    print(f"[INFO] Built {zip_path} ({zip_path.stat().st_size / 1024 / 1024:.1f} MB)")
    send_mail(zip_path, data)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
