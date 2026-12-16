#!/usr/bin/env python3
"""
Find Product Engineer / Product Developer candidates from tier-1 Indian
colleges in Bangalore, with 2-4 years of experience and mandatory startup
experience. Ranks by GSoC / open-source signals. Exports Excel + JSON.

Everything LinkedIn-side (people search + profile visits) runs in ONE
Playwright session loaded from linkedin_session.json. The startup check runs
off-browser through Google (Serper.dev SERP API) + Claude classification,
cached per company.

Pipeline:
  1. Discovery - LinkedIn people search, one query per (title x college term),
     Bengaluru geo filter. Cards cached to <cache-dir>/search_cards.json.
  2. Enrichment - per profile, education + experience only via
     samples/scrape_person_edu_exp.py (trimmed copy of scrape_person.py).
     Cached to <cache-dir>/profiles.json so interrupted runs resume.
  3. Hard filters (cheap first): tier-1 college -> ever held a Product
     Engineer/Developer title (any seniority, non-intern) -> 2-4 yrs full-time
     experience -> Bangalore -> at least one startup employer (Google check).
  4. Rank (signals from headline + role titles/companies): GSoC +30, open source +20, current title match +10, +5 per extra
     startup. Stops once --target candidates pass.

College matching rules (full forms + pitfalls) live in
linkedin_scraper/sourcing/product_engineer_filters.py.

Usage:
    python samples/search_product_engineer_tier1.py --target 100
    python samples/search_product_engineer_tier1.py --skip-search   # reuse cached cards
"""
import argparse
import asyncio
import json
import random
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from dotenv import load_dotenv

from linkedin_scraper import BrowserManager, is_logged_in, wait_for_manual_login
from linkedin_scraper.core.exceptions import AuthenticationError
from linkedin_scraper.llm.anthropic_client import DEFAULT_MODEL, AnthropicLLMClient
from linkedin_scraper.llm.json_parsing import complete_with_json_retry
from linkedin_scraper.scrapers.people_search import PeopleSearchScraper
from linkedin_scraper.scrapers.person import PersonScraper
from linkedin_scraper.sourcing.product_engineer_filters import (
    TITLE_RE,
    find_tier1_education,
    full_time_months,
    graduation_year,
    heuristic_is_startup,
    is_bangalore,
    match_college,
    normalize_company,
    oss_signals,
    roles_from_experiences,
    title_roles,
)
from linkedin_scraper.sourcing.serp_client import SerperClient
from scrape_person_edu_exp import scrape_education_experience  # sibling script in samples/

BENGALURU_GEO_URN = '["105214831"]'

TITLES = ["product engineer", "product developer"]
COLLEGE_TERMS = [
    "IIT", '"Indian Institute of Technology"',
    "NIT", '"National Institute of Technology"', "NITK",
    "IIIT", '"International Institute of Information Technology"',
    "DTU", '"Delhi Technological University"',
    "NSIT", "NSUT",
    '"BITS Pilani"', '"Birla Institute of Technology and Science"',
    "IISc",
]
EXTRA_QUERIES = ["product engineer GSoC", "product engineer open source", "product engineer startup"]

MIN_MONTHS, MAX_MONTHS = 21, 51  # 2-4 yrs, ±3 months for LinkedIn's inclusive month counting


class StopRun(Exception):
    """LinkedIn checkpoint / logout / throttling - stop cleanly, keep caches."""


def load_json(path: Path, default):
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return default


def save_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def check_blocked(url: str) -> None:
    if any(marker in url for marker in ("/checkpoint", "/authwall", "/login", "/uas/")):
        raise StopRun(f"LinkedIn redirected to {url} - resolve it in the browser window, then re-run")


# ---------------------------------------------------------------------------
# 1. Discovery
# ---------------------------------------------------------------------------

def build_queries() -> List[str]:
    queries = [f"{title} {college}" for title in TITLES for college in COLLEGE_TERMS]
    return queries + EXTRA_QUERIES


async def discover(browser: BrowserManager, args, cache: Dict[str, Dict]) -> Dict[str, Dict]:
    scraper = PeopleSearchScraper(browser.page)
    queries = build_queries()
    done = set(cache.get("_queries_done", []))
    cards: Dict[str, Dict] = cache.setdefault("cards", {})

    for index, query in enumerate(queries, start=1):
        if query in done:
            continue
        print(f"[search {index}/{len(queries)}] {query}", flush=True)
        results = []
        for attempt in range(1, 4):
            try:
                results = await scraper.search(
                    keywords=query,
                    limit=args.per_query,
                    max_pages=args.max_pages,
                    page_delay=2.5,
                    extra_params={"geoUrn": BENGALURU_GEO_URN},
                    include_hidden=True,
                )
                break
            except AuthenticationError as exc:
                raise StopRun(str(exc))
            except Exception as exc:
                check_blocked(browser.page.url)
                print(f"  attempt {attempt} failed: {exc}", flush=True)
                await asyncio.sleep(5 * attempt)
        new = 0
        for r in results:
            if r.linkedin_url not in cards:
                cards[r.linkedin_url] = r.model_dump()
                new += 1
        print(f"  {len(results)} results, {new} new, {len(cards)} unique", flush=True)
        done.add(query)
        cache["_queries_done"] = sorted(done)
        save_json(args.cache_dir / "search_cards.json", cache)
        await asyncio.sleep(args.query_delay + random.uniform(0, 2))
    return cards


def prerank(card: Dict) -> int:
    headline = card.get("headline") or ""
    score = 0
    if TITLE_RE.search(headline):
        score += 2
    if match_college(headline):
        score += 1
    if is_bangalore(card.get("location")):
        score += 1
    return score


# ---------------------------------------------------------------------------
# 2. Enrichment
# ---------------------------------------------------------------------------

async def enrich(browser: BrowserManager, person_scraper: PersonScraper, url: str) -> Dict[str, Any]:
    """Education + experience only, via samples/scrape_person_edu_exp.py."""
    data = await scrape_education_experience(person_scraper, url)
    check_blocked(browser.page.url)
    data["scraped_at"] = datetime.now().isoformat(timespec="seconds")
    return data


# ---------------------------------------------------------------------------
# Startup check (Google via Serper + Claude), cached per company
# ---------------------------------------------------------------------------

STARTUP_SYSTEM = (
    "You classify whether a company is a startup, for a recruiter. Use ONLY the Google "
    "search snippets provided plus well-established public knowledge. Return JSON only."
)

STARTUP_PROMPT = """Company name as written on a LinkedIn profile: {company}
(The candidate works in Bangalore, India. The company itself can be headquartered anywhere -
location does not matter. LinkedIn names can be ambiguous; prefer the tech/product company
that would plausibly employ a software engineer.)

Google results for: {query}
{snippets}

Decide whether this company is START-UP TYPE: an independent, venture-funded or bootstrapped
technology/product company founded in 2005 or later (seed through late-stage, including
unicorns such as Razorpay, CRED, Zepto, Postman). Judge what the company was while it was
independent: a startup that later IPO'd or was acquired is still start-up type, and you must
report the year of that exit separately.
NOT start-up type: large MNCs and their captives/GCCs, IT services/consulting/outsourcing
firms, government/PSUs, universities, banks, companies founded before 2005, and units
created inside large corporations.
If the results are about a different company with a similar name, or too thin to decide,
set startup_type to false and confidence to "low".

Return exactly this JSON:
{{"startup_type": true|false, "founded": <year or null>,
  "exit_year": <year it IPO'd or was acquired by a larger company, or null if still independent and private>,
  "stage": "seed|early|growth|late-stage private|public|acquired|mnc|services|other|unknown",
  "reason": "<one sentence citing the evidence>", "confidence": "high|medium|low",
  "evidence_urls": ["<url>", ...]}}"""


def _validate_startup_json(parsed: dict) -> None:
    if not isinstance(parsed.get("startup_type"), bool):
        raise ValueError("startup_type must be a boolean")
    if parsed.get("exit_year") is not None and not isinstance(parsed.get("exit_year"), int):
        raise ValueError("exit_year must be an int or null")
    if not isinstance(parsed.get("reason"), str):
        raise ValueError("reason must be a string")


class StartupChecker:
    def __init__(self, cache_path: Path, model: str):
        self.cache_path = cache_path
        self.cache: Dict[str, Dict] = load_json(cache_path, {})
        self.serper = SerperClient()
        self.llm = AnthropicLLMClient(model=model)

    async def aclose(self) -> None:
        await self.serper.aclose()

    async def check(self, company: str) -> Dict:
        key = normalize_company(company)
        if not key:
            return {"is_startup": False, "reason": "empty company name"}
        if key in self.cache:
            return self.cache[key]

        if key in {"self-employed", "freelance", "freelancer"}:
            verdict = {"is_startup": False, "reason": "self-employed/freelance", "source": "rule"}
        else:
            query = f'"{company}" startup company founded funding India'
            try:
                hits = await self.serper.search(query, num=8)
            except Exception as exc:
                hits = []
                print(f"    Serper failed for {company}: {exc}", flush=True)
            snippets = [f"- {h.title} | {h.link}\n  {h.snippet or ''}" for h in hits]
            try:
                parsed, _, model = await complete_with_json_retry(
                    self.llm,
                    STARTUP_SYSTEM,
                    STARTUP_PROMPT.format(company=company, query=query, snippets="\n".join(snippets) or "(no results)"),
                    schema_validator=_validate_startup_json,
                    max_tokens=600,
                )
                verdict = {**parsed, "source": f"google+{model}"}
                verdict["is_startup"] = parsed["startup_type"] and parsed.get("confidence") != "low"
            except Exception as exc:
                ok, reason = heuristic_is_startup(company, [h.snippet or "" for h in hits])
                verdict = {
                    "is_startup": ok,
                    "reason": f"heuristic ({reason}); LLM failed: {exc}",
                    "evidence_urls": [h.link for h in hits[:3]],
                    "source": "google+heuristic",
                }
        verdict["company"] = company
        if verdict["source"] != "google+heuristic":  # retry LLM failures on the next run
            self.cache[key] = verdict
            save_json(self.cache_path, self.cache)
        return verdict


# ---------------------------------------------------------------------------
# 3. Filters + ranking
# ---------------------------------------------------------------------------

async def evaluate(profile: Dict, card: Dict, checker: StartupChecker) -> Tuple[Optional[Dict], str]:
    """Return (candidate_row, '') on pass, or (None, reason) on the first failed filter."""
    colleges = find_tier1_education(profile.get("educations", []))
    if not colleges:
        names = "; ".join(e.get("institution_name") or "?" for e in profile.get("educations", []))
        return None, f"college: no tier-1 degree ({names or 'no education parsed'})"

    roles = roles_from_experiences(profile.get("experiences", []))
    if not roles:
        return None, "experience: no roles parsed"
    pe_roles = title_roles(roles)
    if not pe_roles:
        return None, "title: never held Product Engineer/Developer (full-time)"

    grad = graduation_year(profile.get("educations", []))
    months = full_time_months(roles, grad)
    if not (MIN_MONTHS <= months <= MAX_MONTHS):
        return None, f"experience: {months / 12:.1f} yrs full-time (need 2-4)"

    if not is_bangalore(profile.get("location"), card.get("location")):
        return None, f"location: {profile.get('location') or card.get('location')}"

    # Earliest full-time start per employer, so the pre-exit check uses when they joined.
    joined: Dict[str, Tuple[str, Tuple[int, int]]] = {}
    for role in roles:
        key = normalize_company(role.company)
        if role.is_full_time and key and (key not in joined or role.start < joined[key][1]):
            joined[key] = (role.company, role.start)
    seen = set(joined)
    startups = []
    for company, start in joined.values():
        verdict = await checker.check(company)
        exit_year = verdict.get("exit_year")
        # Counts if the candidate joined while the company was still an independent startup.
        if verdict.get("is_startup") and (not exit_year or start[0] <= exit_year):
            startups.append(verdict)
    if not startups:
        return None, f"startup: none of {sorted(seen)} classified as a startup"

    texts = [card.get("headline")]
    texts += [f"{e.get('position_title')} {e.get('institution_name')}" for e in profile.get("experiences", [])]
    signals = oss_signals(texts)
    current_match = any(r.is_current for r in pe_roles)
    score = (30 if signals.gsoc else 0) + (20 if signals.open_source else 0) + (10 if current_match else 0) + 5 * (len(startups) - 1)

    current_role = next((r for r in roles if r.is_current and r.is_full_time), roles[0])
    return {
        "name": profile.get("name") or card.get("name"),
        "linkedin_url": profile.get("resolved_url") or profile["url"],
        "headline": card.get("headline"),
        "location": profile.get("location") or card.get("location"),
        "current_role": f"{current_role.title} @ {current_role.company}",
        "product_title_roles": "; ".join(f"{r.title} @ {r.company} ({r.date_text.split('·')[0].strip()})" for r in pe_roles),
        "currently_product_titled": current_match,
        "college": "; ".join(f"{c.group}: {c.institution}" + (f" ({c.degree})" if c.degree else "") for c in colleges),
        "graduation_year": grad,
        "full_time_yoe": round(months / 12, 1),
        "startups": "; ".join(f"{v['company']} [{v.get('stage', '?')}]" for v in startups),
        "startup_evidence": "; ".join(
            f"{v['company']}: {v.get('reason', '')} {(v.get('evidence_urls') or [''])[0]}".strip() for v in startups
        ),
        "gsoc": signals.gsoc,
        "open_source": signals.open_source,
        "oss_evidence": " | ".join(signals.evidence[:3]),
        "score": score,
    }, ""


def export_excel(rows: List[Dict], path: Path) -> None:
    from openpyxl import Workbook
    from openpyxl.styles import Font

    columns = [
        ("Rank", None), ("Name", "name"), ("LinkedIn URL", "linkedin_url"), ("Current Role", "current_role"),
        ("Product Engineer/Developer Roles", "product_title_roles"), ("Currently PE/PD", "currently_product_titled"),
        ("Tier-1 College", "college"), ("Grad Year", "graduation_year"), ("Full-time YOE", "full_time_yoe"),
        ("Startups", "startups"), ("Startup Evidence (Google)", "startup_evidence"),
        ("GSoC", "gsoc"), ("Open Source", "open_source"), ("OSS Evidence", "oss_evidence"),
        ("Score", "score"), ("Location", "location"), ("Headline", "headline"),
    ]
    wb = Workbook()
    ws = wb.active
    ws.title = "Candidates"
    ws.append([c[0] for c in columns])
    for cell in ws[1]:
        cell.font = Font(bold=True)
    for rank, row in enumerate(rows, start=1):
        ws.append([rank if key is None else row.get(key) for _, key in columns])
        link = ws.cell(row=rank + 1, column=3)
        link.hyperlink = row["linkedin_url"]
        link.style = "Hyperlink"
    widths = [6, 24, 45, 40, 55, 10, 55, 9, 10, 40, 70, 7, 11, 60, 7, 28, 50]
    for i, w in enumerate(widths, start=1):
        ws.column_dimensions[ws.cell(row=1, column=i).column_letter].width = w
    ws.freeze_panes = "B2"
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)


async def ensure_login(browser: BrowserManager, session: Path) -> None:
    """If the saved cookies are dead, log in manually in THIS browser and re-save them."""
    await browser.page.goto("https://www.linkedin.com/feed/", wait_until="domcontentloaded")
    await asyncio.sleep(3)
    if await is_logged_in(browser.page):
        print("Logged in with saved cookies", flush=True)
        return
    print("\n>>> Saved cookies are no longer valid. LOG IN TO LINKEDIN IN THE BROWSER WINDOW (5 min) <<<", flush=True)
    await browser.page.goto("https://www.linkedin.com/login", wait_until="domcontentloaded")
    await wait_for_manual_login(browser.page, timeout=300000)
    await browser.save_session(str(session))
    print(f"Login detected; fresh cookies saved to {session}", flush=True)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--session", default="linkedin_session.json")
    p.add_argument("--target", type=int, default=100)
    p.add_argument("--max-profiles", type=int, default=600, help="Cap on new profile visits this run")
    p.add_argument("--per-query", type=int, default=50)
    p.add_argument("--max-pages", type=int, default=5)
    p.add_argument("--query-delay", type=float, default=4.0)
    p.add_argument("--profile-delay", type=float, default=6.0)
    p.add_argument("--cache-dir", type=Path, default=Path("candidates/product_engineer_cache"))
    p.add_argument("--output", default="")
    p.add_argument("--skip-search", action="store_true", help="Reuse cached search cards, skip discovery")
    p.add_argument("--model", default=DEFAULT_MODEL)
    return p.parse_args()


async def main() -> int:
    load_dotenv()
    args = parse_args()
    session = Path(args.session)
    if not session.exists():
        print(f"Session not found: {session}. Run samples/create_session.py")
        return 1

    stamp = datetime.now().strftime("%Y%m%d_%H%M")
    output = Path(args.output or f"candidates/product_engineer_tier1_blr_{stamp}.xlsx")
    search_cache_path = args.cache_dir / "search_cards.json"
    profiles_path = args.cache_dir / "profiles.json"
    search_cache = load_json(search_cache_path, {})
    profiles: Dict[str, Dict] = load_json(profiles_path, {})
    checker = StartupChecker(args.cache_dir / "companies.json", args.model)

    passed: Dict[str, Dict] = {}
    rejects: Dict[str, str] = {}
    stop_reason = ""

    async def judge(url: str) -> None:
        profile = profiles[url]
        if profile.get("error"):
            rejects[url] = f"scrape error: {profile['error']}"
            return
        row, reason = await evaluate(profile, cards.get(url, {}), checker)
        if row and any(r["linkedin_url"] == row["linkedin_url"] for r in passed.values()):
            rejects[url] = f"duplicate of {row['linkedin_url']}"
        elif row:
            passed[url] = row
            print(f"  PASS ({len(passed)}/{args.target}) {row['name']} | {row['full_time_yoe']}y | {row['college'][:50]} | score {row['score']}", flush=True)
        else:
            rejects[url] = reason
            print(f"  reject: {reason[:110]}", flush=True)

    try:
        async with BrowserManager(headless=False) as browser:
            await browser.load_session(str(session))
            print("Session loaded (single Playwright session for all LinkedIn traffic)", flush=True)
            await ensure_login(browser, session)

            cards = search_cache.get("cards", {})
            if not args.skip_search:
                cards = await discover(browser, args, search_cache)
            print(f"\n{len(cards)} unique search cards", flush=True)

            # Re-evaluate already-cached profiles first (no LinkedIn traffic)
            for url in list(profiles):
                if url in cards and len(passed) < args.target:
                    await judge(url)

            queue = sorted((u for u in cards if u not in profiles), key=lambda u: -prerank(cards[u]))
            person_scraper = PersonScraper(browser.page)
            visits = 0
            for url in queue:
                if len(passed) >= args.target:
                    break
                if visits >= args.max_profiles:
                    stop_reason = f"hit --max-profiles {args.max_profiles}"
                    break
                visits += 1
                print(f"[profile {visits}] {cards[url].get('name')} - {url}", flush=True)
                try:
                    profiles[url] = await enrich(browser, person_scraper, url)
                    pr = profiles[url]
                    print(f"  scraped {pr.get('name')} -> {pr.get('resolved_url')} | {len(pr.get('experiences', []))} exp, {len(pr.get('educations', []))} edu", flush=True)
                except (StopRun, AuthenticationError):
                    raise
                except Exception as exc:
                    check_blocked(browser.page.url)
                    profiles[url] = {"url": url, "error": str(exc)[:300]}
                save_json(profiles_path, profiles)
                await judge(url)
                await asyncio.sleep(args.profile_delay + random.uniform(0, 3))
    except (StopRun, AuthenticationError) as exc:
        stop_reason = f"stopped early: {exc}"
        print(f"\n!! {stop_reason}", flush=True)
    finally:
        await checker.aclose()

    rows = sorted(passed.values(), key=lambda r: (-r["score"], -r["full_time_yoe"]))[: args.target]
    print("\n" + "=" * 60)
    print(f"Profiles evaluated: {len(passed) + len(rejects)} | passed: {len(rows)}")
    if stop_reason:
        print(f"Note: {stop_reason}")
    if rows:
        export_excel(rows, output)
        save_json(output.with_suffix(".json"), rows)
        print(f"Excel: {output}\nJSON:  {output.with_suffix('.json')}")
    save_json(output.with_name(output.stem + "_rejects.json"), rejects)
    print(f"Rejects log: {output.with_name(output.stem + '_rejects.json')}")
    for i, r in enumerate(rows[:10], start=1):
        print(f"  {i:2}. [{r['score']:3}] {r['name']} | {r['current_role'][:45]} | {r['college'][:40]}")
    return 0 if rows else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
