from pathlib import Path

path = Path("scripts/report_v3.py")
text = path.read_text(encoding="utf-8")

# Reject finance/stock framed Google News items even if they mention technical terms.
old = '''    if finance_hits and not tech_hits:\n        return False, f"财经/股票类标题：{finance_hits[0].strip()}"\n    if not tech_hits:\n'''
new = '''    if finance_hits:\n        return False, f"财经/股票类标题：{finance_hits[0].strip()}"\n    if not tech_hits:\n'''
if old in text:
    text = text.replace(old, new, 1)
elif 'if finance_hits:' not in text:
    raise SystemExit("external_title_ok anchor not found")

# Treat finance-labelled aggregators as finance framing too.
old = '''    "ticks down", "gains %", "falls %",\n)\n'''
new = '''    "ticks down", "gains %", "falls %", " finance",\n)\n'''
if old in text:
    text = text.replace(old, new, 1)
elif '" finance"' not in text:
    raise SystemExit("finance terms anchor not found")

# Stronger same-event matcher: title similarity OR a shared numeric/technical marker
# plus at least one more shared meaningful token. This catches multiple rewrites of
# the same 800V / project / order announcement without merging generic fuel-cell news.
anchor = '''def dedupe_candidates(candidates: list[Candidate], limit: int) -> list[Candidate]:\n'''
insert = '''def same_event(a: str, b: str) -> bool:\n    if similar_title(a, b):\n        return True\n    aa, bb = token_set(a), token_set(b)\n    shared = aa & bb\n    numeric_shared = {t for t in shared if any(ch.isdigit() for ch in t)}\n    if numeric_shared and len(shared) >= 2:\n        return True\n    # Named project markers are strong enough when paired with one common token.\n    low_a, low_b = a.lower(), b.lower()\n    for phrase in ("project phoenix", "dc-native", "dc native"):\n        if phrase in low_a and phrase in low_b and len(shared) >= 1:\n            return True\n    return False\n\n\ndef dedupe_candidates(candidates: list[Candidate], limit: int) -> list[Candidate]:\n'''
if "def same_event(" not in text:
    if anchor not in text:
        raise SystemExit("dedupe anchor not found")
    text = text.replace(anchor, insert, 1)

# Use same_event in per-competitor and cross-competitor dedupe.
text = text.replace('any(similar_title(checked["title"], x["title"]) for x in valid)', 'any(same_event(checked["title"], x["title"]) for x in valid)')
text = text.replace('same_story = similar_title(checked["title"], old_meta.get("title", ""))', 'same_story = same_event(checked["title"], old_meta.get("title", ""))')

# If a later archive render produces a tiny error page (e.g. "403"), fall back
# to the text captured during preflight rather than saving the error as article.md.
old = '''        text = trafilatura.extract(rendered, url=page.url, include_links=True, include_tables=True, output_format="markdown") or validated["body"]\n        (article_dir / "article.md").write_text(text, encoding="utf-8")\n'''
new = '''        extracted = trafilatura.extract(rendered, url=page.url, include_links=True, include_tables=True, output_format="markdown")\n        text = extracted if extracted and len(extracted.strip()) >= 300 else validated["body"]\n        (article_dir / "article.md").write_text(text, encoding="utf-8")\n'''
if old in text:
    text = text.replace(old, new, 1)
elif "len(extracted.strip()) >= 300" not in text:
    raise SystemExit("article fallback anchor not found")

path.write_text(text, encoding="utf-8")
print("v4.1 patch applied")
