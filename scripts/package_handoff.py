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
import urllib.parse
import zipfile
from email.message import EmailMessage
from pathlib import Path
from typing import Any

import requests

CATEGORIES = [
    "01_国内竞品与产线建设",
    "02_海外系统厂商与商业化",
    "03_技术平台与供应链合作",
    "04_论文专利政策与行业趋势",
]
USER_AGENT = "Mozilla/5.0 (compatible; SOFC-Competitor-Archive/1.0)"


def safe_name(value: str, limit: int = 90) -> str:
    value = re.sub(r'[\\/:*?"<>|]', "_", value or "")
    value = re.sub(r"\s+", "_", value.strip())
    value = re.sub(r"_+", "_", value)
    return (value[:limit] or "item").strip("._")


def load_handoff(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("handoff root must be an object")
    date_str = str(data.get("date", "")).strip()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date_str):
        raise ValueError("handoff.date must be YYYY-MM-DD")
    if not isinstance(data.get("items"), list):
        raise ValueError("handoff.items must be an array")
    return data


def wrap_html(item: dict[str, Any]) -> str:
    raw = str(item.get("offline_html") or "").strip()
    if raw:
        return raw
    body = str(item.get("body_markdown") or item.get("detailed_paraphrase") or "").strip()
    paras = []
    for part in re.split(r"\n\s*\n", body):
        part = part.strip()
        if part:
            paras.append("<p>" + html.escape(part).replace("\n", "<br>") + "</p>")
    title = html.escape(str(item.get("title") or "未命名资料"))
    source_url = html.escape(str(item.get("source_url") or ""), quote=True)
    published = html.escape(str(item.get("published") or "未知"))
    source = html.escape(str(item.get("source") or ""))
    content = "\n".join(paras) or "<p>未提供离线正文。</p>"
    return f'''<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title}</title>
<style>body{{max-width:920px;margin:36px auto;padding:0 22px;font-family:Arial,"Microsoft YaHei",sans-serif;line-height:1.75;color:#222}}h1{{line-height:1.35}}.meta{{color:#666;border-bottom:1px solid #ddd;padding-bottom:16px;margin-bottom:22px}}a{{word-break:break-all}}</style>
</head><body><h1>{title}</h1><div class="meta">日期：{published}<br>来源：{source}<br>原文：<a href="{source_url}">{source_url}</a></div>{content}</body></html>'''


def filename_from_url(url: str, fallback: str, content_type: str = "") -> str:
    name = Path(urllib.parse.unquote(urllib.parse.urlsplit(url).path)).name
    if not name or "." not in name:
        ext = mimetypes.guess_extension(content_type.split(";")[0].strip()) if content_type else None
        name = fallback + (ext or "")
    return safe_name(name, 120)


def download_resource(session: requests.Session, url: str, dest_dir: Path, fallback: str,
                      budget: dict[str, int], per_file_limit: int) -> dict[str, Any]:
    result: dict[str, Any] = {"url": url, "saved": False}
    if not url:
        result["error"] = "empty url"
        return result
    target = None
    written = 0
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


def build_index(root: Path, data: dict[str, Any], manifest: list[dict[str, Any]]) -> None:
    date_str = data["date"]
    summary = html.escape(str(data.get("summary") or ""))
    grouped: dict[str, list[dict[str, Any]]] = {c: [] for c in CATEGORIES}
    for row in manifest:
        grouped.setdefault(row["category"], []).append(row)
    parts = [f'''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>SOFC竞品情报 {date_str}</title><style>body{{max-width:1100px;margin:32px auto;padding:0 24px;font-family:Arial,"Microsoft YaHei",sans-serif;line-height:1.65;color:#222}}h1,h2{{line-height:1.35}}.summary{{background:#f5f5f5;padding:16px 18px;border-radius:8px}}.item{{margin:12px 0 18px;padding-bottom:12px;border-bottom:1px solid #eee}}.meta{{color:#666;font-size:14px}}a{{word-break:break-all}}</style></head><body><h1>SOFC竞品情报｜{date_str}</h1><div class="summary">{summary or "今日无重大新增。"}</div><p>共收录 <strong>{len(manifest)}</strong> 条资料。目录仅作导航，详细内容见各条目的 offline_copy.html。</p>''']
    for category in CATEGORIES:
        rows = grouped.get(category, [])
        parts.append(f"<h2>{html.escape(category)}（{len(rows)}）</h2>")
        if not rows:
            parts.append("<p>无新增。</p>")
            continue
        for row in rows:
            rel = html.escape(row["offline_copy"], quote=True)
            title = html.escape(row["title"])
            company = html.escape(row.get("company", ""))
            published = html.escape(row.get("published", "") or "未知")
            source = html.escape(row.get("source", ""))
            parts.append(f'<div class="item"><a href="{rel}"><strong>{title}</strong></a><div class="meta">{company}｜{published}｜{source}</div></div>')
    parts.append("</body></html>")
    (root / "INDEX.html").write_text("\n".join(parts), encoding="utf-8")


def package(data: dict[str, Any], output_root: Path, dist: Path) -> Path:
    date_str = data["date"]
    root = output_root / f"SOFC竞品情报_{date_str}"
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

    for index, item in enumerate(data.get("items", []), start=1):
        if not isinstance(item, dict):
            continue
        category = str(item.get("category") or CATEGORIES[1])
        if category not in CATEGORIES:
            category = CATEGORIES[1]
        title = str(item.get("title") or f"资料_{index}")
        company = str(item.get("company") or "Unknown")
        item_dir = root / category / f"{index:02d}_{safe_name(company, 35)}_{safe_name(title, 70)}"
        item_dir.mkdir(parents=True, exist_ok=True)
        offline = item_dir / "offline_copy.html"
        offline.write_text(wrap_html(item), encoding="utf-8")

        resources: dict[str, list[dict[str, Any]]] = {"images": [], "documents": []}
        for n, image in enumerate(item.get("images") or [], start=1):
            if isinstance(image, str):
                url, extra = image, {}
            elif isinstance(image, dict):
                url, extra = str(image.get("url") or ""), image
            else:
                continue
            row = download_resource(session, url, item_dir / "images", f"image_{n:03d}", budget, per_file_limit)
            if extra.get("caption"):
                row["caption"] = extra["caption"]
            resources["images"].append(row)

        for n, doc in enumerate(item.get("documents") or [], start=1):
            if isinstance(doc, str):
                url, extra = doc, {}
            elif isinstance(doc, dict):
                url, extra = str(doc.get("url") or ""), doc
            else:
                continue
            fallback = safe_name(str(extra.get("filename") or f"document_{n:03d}"), 90)
            resources["documents"].append(download_resource(session, url, item_dir / "documents", fallback, budget, per_file_limit))

        metadata = {
            "category": category,
            "company": company,
            "title": title,
            "published": str(item.get("published") or ""),
            "source": str(item.get("source") or ""),
            "source_url": str(item.get("source_url") or ""),
            "why_relevant": str(item.get("why_relevant") or ""),
            "archive_status": str(item.get("archive_status") or "archived"),
            "resources": resources,
        }
        (item_dir / "metadata.json").write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
        source_map = item.get("source_map") if isinstance(item.get("source_map"), dict) else {}
        source_map = {**source_map, "source_url": metadata["source_url"], "resource_downloads": resources}
        (item_dir / "source_map.json").write_text(json.dumps(source_map, ensure_ascii=False, indent=2), encoding="utf-8")
        manifest.append({
            **metadata,
            "offline_copy": str(offline.relative_to(root)).replace("\\", "/"),
            "metadata_file": str((item_dir / "metadata.json").relative_to(root)).replace("\\", "/"),
            "source_map_file": str((item_dir / "source_map.json").relative_to(root)).replace("\\", "/"),
        })

    (root / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    build_index(root, data, manifest)
    dist.mkdir(parents=True, exist_ok=True)
    # Keep the outer ZIP filename ASCII for maximum compatibility with corporate mail gateways.
    zip_path = dist / f"SOFC_competitor_handoff_{date_str}.zip"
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
    recipients_raw = os.getenv("REPORT_TO", "").strip()
    if not user or not password or not recipients_raw:
        raise RuntimeError("SMTP_USER / SMTP_PASSWORD / REPORT_TO is incomplete")
    recipients = split_recipients(recipients_raw)
    if not recipients:
        raise RuntimeError("REPORT_TO has no valid recipient")
    max_mb = float(os.getenv("MAX_EMAIL_ATTACHMENT_MB", "20"))
    size_mb = zip_path.stat().st_size / 1024 / 1024
    if size_mb > max_mb:
        raise RuntimeError(f"ZIP {size_mb:.1f} MB exceeds mail limit {max_mb:.1f} MB")
    count = len(data.get("items") or [])
    summary = str(data.get("summary") or "今日无重大新增。")
    msg = EmailMessage()
    msg["From"] = user
    msg["To"] = ", ".join(recipients)
    # Use an ASCII subject during delivery diagnostics to reduce encoding variables.
    msg["Subject"] = f"SOFC competitor handoff {data['date']}"
    msg.set_content(f"本次收录 {count} 条资料。\n\n{summary[:8000]}\n\n完整分类归档见附件。")
    msg.add_attachment(zip_path.read_bytes(), maintype="application", subtype="zip", filename=zip_path.name)

    # Also deliver a blind copy to the QQ sender itself. This gives us a control path:
    # if QQ receives its own copy but the corporate mailbox does not, the block is downstream.
    envelope_recipients = list(dict.fromkeys(recipients + [user]))
    with smtplib.SMTP_SSL(host, port, timeout=45) as smtp:
        smtp.login(user, password)
        refused = smtp.send_message(msg, from_addr=user, to_addrs=envelope_recipients)
    if refused:
        raise RuntimeError(f"SMTP refused {len(refused)} recipient(s)")
    print(
        f"[INFO] SMTP accepted all recipients via {host}:{port}; "
        f"to_count={len(recipients)}; control_copy=sender; attachment={zip_path.name}"
    )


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
