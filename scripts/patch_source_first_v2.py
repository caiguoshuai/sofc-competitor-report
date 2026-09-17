from pathlib import Path

path = Path("scripts/package_handoff.py")
text = path.read_text(encoding="utf-8")

if "def build_source_info_html(" in text and '"source_info": str(source_info.relative_to(root))' in text:
    print("Source-first patch already applied")
    raise SystemExit(0)

start = text.index("def wrap_html(item: dict[str, Any]) -> str:\n")
end = text.index("\ndef filename_from_url", start)
new_block = r"""def _wrap_document(title: str, lang: str, body: str, source_url: str = "", meta_lines: list[str] | None = None) -> str:
    safe_title = html.escape(title or "Untitled")
    safe_url = html.escape(source_url or "", quote=True)
    meta = "<br>".join(html.escape(x) for x in (meta_lines or []) if x)
    source_line = f'<br>Original source: <a href="{safe_url}">{safe_url}</a>' if safe_url else ""
    return f'''<!doctype html>
<html lang="{html.escape(lang or 'en')}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{safe_title}</title>
<style>body{{max-width:960px;margin:36px auto;padding:0 22px;font-family:Arial,"Microsoft YaHei",sans-serif;line-height:1.75;color:#222}}h1,h2,h3{{line-height:1.35}}.meta{{color:#666;border-bottom:1px solid #ddd;padding-bottom:16px;margin-bottom:22px}}.note{{background:#f5f5f5;padding:12px 16px;border-radius:8px}}a{{word-break:break-all}}blockquote{{margin:16px 0;padding:0 16px;border-left:3px solid #bbb;color:#444}}</style>
</head><body><h1>{safe_title}</h1><div class="meta">{meta}{source_line}</div>{body}</body></html>'''


def build_source_info_html(item: dict[str, Any]) -> str:
    raw = str(item.get("source_info_html") or "").strip()
    if raw:
        return raw
    original_title = str(item.get("original_title") or item.get("title") or "Untitled")
    lang = str(item.get("original_language") or "en")
    source_url = str(item.get("source_url") or "")
    published = str(item.get("published") or "Unknown")
    author = str(item.get("author_or_org") or item.get("source") or "")
    source = str(item.get("source") or "")
    body = ['<p class="note">Source-first archive. This page preserves original metadata, structure and selected short excerpts where available; use the original URL for the full copyrighted text.</p>']
    sections = item.get("source_sections") or []
    if isinstance(sections, list):
        for section in sections:
            if not isinstance(section, dict):
                continue
            heading = html.escape(str(section.get("heading") or "Section"))
            body.append(f"<h2>{heading}</h2>")
            facts = section.get("facts") or []
            if isinstance(facts, list) and facts:
                body.append("<ul>" + "".join(f"<li>{html.escape(str(x))}</li>" for x in facts) + "</ul>")
            excerpt = str(section.get("excerpt") or "").strip()
            if excerpt:
                body.append(f"<blockquote>{html.escape(excerpt)}</blockquote>")
    if len(body) == 1:
        body.append("<p>No structured source details were supplied. Open the original source link above.</p>")
    return _wrap_document(original_title, lang, "\n".join(body), source_url, [
        f"Published: {published}",
        f"Author/organization: {author}" if author else "",
        f"Source: {source}" if source else "",
    ])


def build_analysis_html(item: dict[str, Any]) -> str:
    raw = str(item.get("analysis_zh_html") or "").strip()
    if raw:
        return raw
    legacy = str(item.get("offline_html") or "").strip()
    if legacy:
        return legacy
    body = str(item.get("body_markdown") or item.get("detailed_paraphrase") or item.get("why_relevant") or "").strip()
    paras = []
    for part in re.split(r"\n\s*\n", body):
        part = part.strip()
        if part:
            paras.append("<p>" + html.escape(part).replace("\n", "<br>") + "</p>")
    title = str(item.get("title") or item.get("original_title") or "资料分析")
    return _wrap_document(
        f"中文分析｜{title}", "zh-CN", "\n".join(paras) or "<p>暂无中文分析。</p>",
        str(item.get("source_url") or ""),
        [f"发布日期：{item.get('published') or '未知'}", f"来源：{item.get('source') or ''}"],
    )
"""
text = text[:start] + new_block + text[end:]

text = text.replace(
    '目录仅作导航，详细内容见各条目的 offline_copy.html。',
    '目录优先链接 source_info.html（原始信息页）；analysis_zh.html 为中文辅助分析。',
    1,
)

old_loop = """            rel = html.escape(row[\"offline_copy\"], quote=True)
            title = html.escape(row[\"title\"])
            company = html.escape(row.get(\"company\", \"\"))
            published = html.escape(row.get(\"published\", \"\") or \"未知\")
            source = html.escape(row.get(\"source\", \"\"))
            parts.append(f'<div class=\"item\"><a href=\"{rel}\"><strong>{title}</strong></a><div class=\"meta\">{company}｜{published}｜{source}</div></div>')
"""
new_loop = """            rel = html.escape(row[\"source_info\"], quote=True)
            analysis_rel = html.escape(row[\"analysis_zh\"], quote=True)
            title = html.escape(row.get(\"original_title\") or row[\"title\"])
            company = html.escape(row.get(\"company\", \"\"))
            published = html.escape(row.get(\"published\", \"\") or \"未知\")
            source = html.escape(row.get(\"source\", \"\"))
            parts.append(f'<div class=\"item\"><a href=\"{rel}\"><strong>{title}</strong></a> · <a href=\"{analysis_rel}\">中文分析</a><div class=\"meta\">{company}｜{published}｜{source}</div></div>')
"""
if old_loop not in text:
    raise SystemExit("Could not find index loop block")
text = text.replace(old_loop, new_loop, 1)

old_files = """        offline = item_dir / \"offline_copy.html\"
        offline.write_text(wrap_html(item), encoding=\"utf-8\")
"""
new_files = """        source_info = item_dir / \"source_info.html\"
        source_info.write_text(build_source_info_html(item), encoding=\"utf-8\")
        analysis_zh = item_dir / \"analysis_zh.html\"
        analysis_zh.write_text(build_analysis_html(item), encoding=\"utf-8\")
        offline = item_dir / \"offline_copy.html\"
        offline.write_text(source_info.read_text(encoding=\"utf-8\"), encoding=\"utf-8\")
"""
if old_files not in text:
    raise SystemExit("Could not find offline file block")
text = text.replace(old_files, new_files, 1)

old_meta = """            \"title\": title,
            \"published\": str(item.get(\"published\") or \"\"),
            \"source\": str(item.get(\"source\") or \"\"),
"""
new_meta = """            \"title\": title,
            \"original_title\": str(item.get(\"original_title\") or title),
            \"original_language\": str(item.get(\"original_language\") or \"\"),
            \"author_or_org\": str(item.get(\"author_or_org\") or \"\"),
            \"published\": str(item.get(\"published\") or \"\"),
            \"source\": str(item.get(\"source\") or \"\"),
"""
if old_meta not in text:
    raise SystemExit("Could not find metadata block")
text = text.replace(old_meta, new_meta, 1)

old_manifest = """            **metadata,
            \"offline_copy\": str(offline.relative_to(root)).replace(\"\\\\\", \"/\"),
            \"metadata_file\": str((item_dir / \"metadata.json\").relative_to(root)).replace(\"\\\\\", \"/\"),
"""
new_manifest = """            **metadata,
            \"source_info\": str(source_info.relative_to(root)).replace(\"\\\\\", \"/\"),
            \"analysis_zh\": str(analysis_zh.relative_to(root)).replace(\"\\\\\", \"/\"),
            \"offline_copy\": str(offline.relative_to(root)).replace(\"\\\\\", \"/\"),
            \"metadata_file\": str((item_dir / \"metadata.json\").relative_to(root)).replace(\"\\\\\", \"/\"),
"""
if old_manifest not in text:
    raise SystemExit("Could not find manifest block")
text = text.replace(old_manifest, new_manifest, 1)

path.write_text(text, encoding="utf-8")
print("Applied source-first archive patch")
