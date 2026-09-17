from pathlib import Path

main_path = Path("scripts/main.py")
text = main_path.read_text(encoding="utf-8")

if "def discover_from_source_page(" not in text:
    anchor = "\ndef dedupe(candidates: list[Candidate], limit: int) -> list[Candidate]:\n"
    insert = r'''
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

'''
    if anchor not in text:
        raise SystemExit("dedupe anchor not found")
    text = text.replace(anchor, "\n" + insert + anchor, 1)

old = '''                for domain in competitor.get("domains", []):
                    official = sitemap_urls(session, domain, lookback_days)
                    for item in official:
                        item.competitor = competitor["name"]
                    candidates.extend(official)
                print(f"[INFO] Official sitemap candidates: {len(candidates)}")

                ddg = discover_with_duckduckgo(session, competitor)
'''
new = '''                explicit_count = 0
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
'''
if old in text:
    text = text.replace(old, new, 1)
elif "Explicit source candidates" not in text:
    raise SystemExit("main discovery anchor not found")

old2 = '''                candidates = dedupe(candidates, max_articles)
                comp_dir = report_dir / slugify(competitor["name"], 50)
'''
new2 = '''                candidates = [c for c in candidates if candidate_allowed(c, competitor)]
                candidates = dedupe(candidates, max_articles)
                comp_dir = report_dir / slugify(competitor["name"], 50)
'''
if old2 in text:
    text = text.replace(old2, new2, 1)
elif "candidate_allowed(c, competitor)" not in text:
    raise SystemExit("dedupe call anchor not found")

main_path.write_text(text, encoding="utf-8")

cfg = '''lookback_days: 3
max_articles_per_competitor: 8
max_images_per_article: 40

competitors:
  - name: Bloom Energy
    domains:
      - bloomenergy.com
    relevance_keywords:
      - sofc
      - solid oxide
      - fuel cell
      - electrolyzer
      - electrolyser
      - hydrogen
      - data center
      - data centre
      - ai power
    exclude_keywords:
      - wikipedia
      - careers
      - jobs
    source_pages:
      - label: Bloom Resources
        url: https://www.bloomenergy.com/resources/
        max_links: 10
        require_keywords: true
      - label: Bloom Newsroom
        url: https://www.bloomenergy.com/newsroom/
        max_links: 12
        require_keywords: true
      - label: Bloom Events
        url: https://www.bloomenergy.com/events/
        max_links: 8
        require_keywords: true
    queries:
      - 'Bloom Energy SOFC'
      - 'Bloom Energy solid oxide fuel cell'
      - 'Bloom Energy electrolyzer SOEC'
      - 'Bloom Energy data center fuel cell'

  - name: FuelCell Energy
    domains:
      - fuelcellenergy.com
    relevance_keywords:
      - fuel cell
      - sofc
      - solid oxide
      - electrolyzer
      - electrolyser
      - hydrogen
      - carbon capture
    exclude_keywords:
      - careers
      - jobs
      - brand identity
    queries:
      - 'FuelCell Energy SOFC'
      - 'FuelCell Energy solid oxide'
      - 'FuelCell Energy electrolyzer'

  - name: Ceres
    domains:
      - ceres.tech
    relevance_keywords:
      - sofc
      - soec
      - solid oxide
      - fuel cell
      - electrolyser
      - electrolyzer
      - hydrogen
      - steelcell
      - data centre
      - data center
    exclude_keywords:
      - page not found
      - careers
      - jobs
    source_pages:
      - label: Ceres Newsroom
        url: https://www.ceres.tech/newsroom/
        max_links: 12
        require_keywords: true
    queries:
      - 'Ceres Power SOFC'
      - 'Ceres solid oxide fuel cell'
      - 'Ceres SOEC'

  - name: Bosch
    domains:
      - bosch.com
      - bosch-presse.de
    relevance_keywords:
      - sofc
      - solid oxide
      - fuel cell
      - hydrogen
      - electrolyzer
      - electrolyser
    exclude_keywords:
      - careers
      - jobs
      - supply chain
      - business partners
      - industry 4.0
    queries:
      - 'Bosch SOFC'
      - 'Bosch solid oxide fuel cell'
      - 'Bosch fuel cell power module'

  - name: Elcogen
    domains:
      - elcogen.com
    relevance_keywords:
      - sofc
      - soec
      - solid oxide
      - fuel cell
      - electrolyzer
      - electrolyser
      - hydrogen
    exclude_keywords:
      - careers
      - jobs
    queries:
      - 'Elcogen SOFC'
      - 'Elcogen solid oxide fuel cell'
      - 'Elcogen SOEC'

  - name: Doosan
    domains:
      - doosan.com
    relevance_keywords:
      - sofc
      - solid oxide
      - fuel cell
      - hydrogen
      - clean energy
    exclude_keywords:
      - careers
      - jobs
    source_pages:
      - label: Doosan Press Release
        url: https://www.doosan.com/en/media-center/press-release/
        max_links: 12
        require_keywords: true
    queries:
      - 'Doosan SOFC'
      - 'Doosan solid oxide fuel cell'
      - 'Doosan fuel cell hydrogen'

  - name: Industry Events - IEEE Nashville
    domains:
      - ewh.ieee.org
    relevance_keywords:
      - sofc
      - soec
      - solid oxide
      - fuel cell
      - hydrogen
      - electrolyzer
      - electrolyser
    exclude_keywords:
      - archive
    source_pages:
      - label: IEEE Nashville Events
        url: https://ewh.ieee.org/r3/nashville/events/
        max_links: 8
        require_keywords: true
        allow_external: true
    queries: []
'''
Path("config/competitors.yaml").write_text(cfg, encoding="utf-8")
