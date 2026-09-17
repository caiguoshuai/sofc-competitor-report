from pathlib import Path

path = Path("scripts/report_v3.py")
text = path.read_text(encoding="utf-8")

# 1) Add title-level filters for external news.
anchor = '''SOFT_404_PATTERNS = (\n    "page not found", "404 not found", "404 error", "we couldn't find",\n    "we could not find", "the page you are looking for", "oops! page",\n)\n'''
insert = '''SOFT_404_PATTERNS = (\n    "page not found", "404 not found", "404 error", "we couldn't find",\n    "we could not find", "the page you are looking for", "oops! page",\n)\nFINANCIAL_TITLE_TERMS = (\n    " stock", "stocks", "shares", "share price", "price target", "nyse", "nasdaq",\n    "s&p 500", "s&p500", "trading", "trades up", "trades down", "still a buy",\n    "stronger buy", "buy rating", "sell rating", "analyst rating", "market cap",\n    "earnings call", "earnings estimate", "investor alert", "why are ", "ticks up",\n    "ticks down", "gains %", "falls %",\n)\nTECH_TITLE_TERMS = (\n    "sofc", "soec", "solid oxide", "fuel cell", "electrolyzer", "electrolyser",\n    "hydrogen", "data center", "data centre", "power system", "power module",\n    "deployment", "deploy", "project", "order", "contract", "partnership",\n    "partner", "collaboration", "manufacturing", "factory", "plant", "technology",\n    "microgrid", "dc-native", "800v",\n)\n'''
if "FINANCIAL_TITLE_TERMS" not in text:
    if anchor not in text:
        raise SystemExit("constants anchor not found")
    text = text.replace(anchor, insert, 1)

# 2) Require external RSS titles to look like technical/project news, and reject finance-only stories.
anchor = '''def relevance_ok(candidate: Candidate, competitor: dict[str, Any], title: str, body: str) -> tuple[bool, str]:\n'''
insert = '''def external_title_ok(candidate: Candidate, title: str) -> tuple[bool, str]:\n    if candidate.discovery_method != "google_news_rss":\n        return True, ""\n    probe = f" {title} ".lower()\n    tech_hits = [term for term in TECH_TITLE_TERMS if term in probe]\n    finance_hits = [term for term in FINANCIAL_TITLE_TERMS if term in probe]\n    if finance_hits and not tech_hits:\n        return False, f"财经/股票类标题：{finance_hits[0].strip()}"\n    if not tech_hits:\n        return False, "外部新闻标题未命中技术/项目关键词"\n    return True, ""\n\n\ndef relevance_ok(candidate: Candidate, competitor: dict[str, Any], title: str, body: str) -> tuple[bool, str]:\n'''
if "def external_title_ok(" not in text:
    if anchor not in text:
        raise SystemExit("relevance anchor not found")
    text = text.replace(anchor, insert, 1)

old = '''        if is_soft_404(title, body):\n            return None, "soft 404 / Page not found"\n        ok, reason = relevance_ok(candidate, competitor, title, body)\n'''
new = '''        if is_soft_404(title, body):\n            return None, "soft 404 / Page not found"\n        ok, reason = external_title_ok(candidate, title)\n        if not ok:\n            return None, reason\n        ok, reason = relevance_ok(candidate, competitor, title, body)\n'''
if old in text:
    text = text.replace(old, new, 1)
elif "external_title_ok(candidate, title)" not in text:
    raise SystemExit("preflight title-filter anchor not found")

# 3) Metadata records all competitors related to a single archived source.
old = '''        "published": validated["published"], "saved_images": [], "has_mhtml": False,\n        "has_screenshot": False, "error": "",\n'''
new = '''        "published": validated["published"], "saved_images": [], "has_mhtml": False,\n        "has_screenshot": False, "error": "",\n        "related_competitors": [competitor["name"]],\n'''
if old in text:
    text = text.replace(old, new, 1)
elif '"related_competitors": [competitor["name"]]' not in text:
    raise SystemExit("metadata anchor not found")

# 4) Surface cross-competitor relation in summary.
old = '''            lines.append(f"  - 来源：{m.get('source') or ''}")\n            lines.append(f"  - 原文：{m.get('final_url') or m.get('url')}")\n'''
new = '''            lines.append(f"  - 来源：{m.get('source') or ''}")\n            related = m.get("related_competitors") or [m.get("competitor", "Unknown")]\n            if len(related) > 1:\n                lines.append(f"  - 相关竞品：{', '.join(related)}")\n            lines.append(f"  - 原文：{m.get('final_url') or m.get('url')}")\n'''
if old in text:
    text = text.replace(old, new, 1)
elif '相关竞品' not in text:
    raise SystemExit("summary anchor not found")

# 5) Add global de-duplication. Exact final URL or strongly similar title is archived once;
#    later competitor hits are attached to the first item's related_competitors list.
old = '''    metas: list[dict[str, Any]] = []\n    rejected: list[dict[str, str]] = []\n    with sync_playwright() as p:\n'''
new = '''    metas: list[dict[str, Any]] = []\n    rejected: list[dict[str, str]] = []\n    global_items: list[dict[str, Any]] = []\n    with sync_playwright() as p:\n'''
if old in text:
    text = text.replace(old, new, 1)
elif "global_items:" not in text:
    raise SystemExit("global items anchor not found")

old = '''                    if any(similar_title(checked["title"], x["title"]) for x in valid):\n                        rejected.append({"competitor": competitor["name"], "title": checked["title"], "url": checked["final_url"], "reason": "同一事件重复报道"})\n                        print(f"[SKIP] {checked['title']} :: duplicate story")\n                        continue\n                    valid.append(checked)\n'''
new = '''                    if any(similar_title(checked["title"], x["title"]) for x in valid):\n                        rejected.append({"competitor": competitor["name"], "title": checked["title"], "url": checked["final_url"], "reason": "同一事件重复报道"})\n                        print(f"[SKIP] {checked['title']} :: duplicate story")\n                        continue\n                    duplicate = None\n                    checked_url = normalize_url(checked["final_url"])\n                    for entry in global_items:\n                        old_meta = entry["meta"]\n                        same_url = normalize_url(old_meta.get("final_url") or old_meta.get("url") or "") == checked_url\n                        same_story = similar_title(checked["title"], old_meta.get("title", ""))\n                        if same_url or same_story:\n                            duplicate = entry\n                            break\n                    if duplicate:\n                        old_meta = duplicate["meta"]\n                        related = list(old_meta.get("related_competitors") or [old_meta.get("competitor", "Unknown")])\n                        if competitor["name"] not in related:\n                            related.append(competitor["name"])\n                            old_meta["related_competitors"] = related\n                            duplicate["metadata_path"].write_text(\n                                json.dumps(old_meta, ensure_ascii=False, indent=2), encoding="utf-8"\n                            )\n                        rejected.append({\n                            "competitor": competitor["name"], "title": checked["title"],\n                            "url": checked["final_url"],\n                            "reason": f"跨竞品重复，已关联至：{old_meta.get('competitor', 'Unknown')}",\n                        })\n                        print(f"[SKIP] {checked['title']} :: global duplicate -> {old_meta.get('competitor')}")\n                        continue\n                    valid.append(checked)\n'''
if old in text:
    text = text.replace(old, new, 1)
elif "global duplicate ->" not in text:
    raise SystemExit("global dedupe anchor not found")

old = '''                    if meta.get("status") == "archived":\n                        metas.append(meta)\n                    else:\n'''
new = '''                    if meta.get("status") == "archived":\n                        metas.append(meta)\n                        global_items.append({"meta": meta, "metadata_path": folder / "metadata.json"})\n                    else:\n'''
if old in text:
    text = text.replace(old, new, 1)
elif 'global_items.append({"meta": meta' not in text:
    raise SystemExit("global registry anchor not found")

path.write_text(text, encoding="utf-8")
print("v4 patch applied")
