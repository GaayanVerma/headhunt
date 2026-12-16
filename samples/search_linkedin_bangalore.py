#!/usr/bin/env python3
"""LinkedIn-only people-search sweep: Bangalore backend/full-stack, allowed colleges.

Runs role x college keyword queries through PeopleSearchScraper with a Greater
Bengaluru geo filter, pre-filters by headline, and appends to a resumable pool
(candidates/bangalore_pool.json). Completed queries are tracked so reruns resume.
"""
from __future__ import annotations

import argparse
import asyncio
import itertools
import json
import random
import re
from pathlib import Path
from urllib.parse import urlencode

from linkedin_scraper.core.browser import BrowserManager
from linkedin_scraper import is_logged_in, wait_for_manual_login
from linkedin_scraper.scrapers.people_search import PeopleSearchScraper

GEO_URN_BENGALURU = "90009633"  # Greater Bengaluru Area

ROLES = [
    "backend engineer",
    "full stack engineer",
    "software engineer",
    "product engineer",
    "SDE",
]
COLLEGES = [
    "IIT Delhi",
    "IIT Bombay",
    "IIT Roorkee",
    "IIT Ahmedabad",
    "IIT Hyderabad",
    "BITS Pilani",
    "BITS Goa",
    "BITS Hyderabad",
    "DTU",
    "NSIT",
]

JUNK = re.compile(
    r"\b(senior|sr\.?|lead|staff|principal|manager|director|head|architect|vp|founder|cto|ceo|"
    r"intern|trainee|student|recruiter|talent|hiring|front[\s\-]?end|android|ios|qa|sdet|"
    r"fresher|looking for|seeking|aspiring)\b",
    re.I,
)


class BangaloreSearchScraper(PeopleSearchScraper):
    def _build_search_url(self, keywords=None, location=None) -> str:  # noqa: D401
        params = {
            "origin": "FACETED_SEARCH",
            "geoUrn": json.dumps([GEO_URN_BENGALURU]),
        }
        if keywords:
            params["keywords"] = keywords
        return f"https://www.linkedin.com/search/results/people/?{urlencode(params)}"


async def main(args) -> None:
    root = Path(__file__).resolve().parent.parent
    pool_path = root / args.pool
    state_path = pool_path.with_suffix(".state.json")
    pool = json.loads(pool_path.read_text()) if pool_path.exists() else []
    done_q = set(json.loads(state_path.read_text())) if state_path.exists() else set()
    seen = {r["linkedin_url"] for r in pool}

    queries = [f"{role} {college}" for college, role in itertools.product(COLLEGES, ROLES)]
    todo = [q for q in queries if q not in done_q]
    print(f"queries total {len(queries)}, remaining {len(todo)}, pool {len(pool)}", flush=True)

    async with BrowserManager(headless=False) as browser:
        await browser.load_session(str(root / "linkedin_session.json"))
        await browser.page.goto("https://www.linkedin.com/feed/")
        await asyncio.sleep(3)
        if not await is_logged_in(browser.page):
            print("Session expired: log in in the opened window (10 min). Search continues in this same window.", flush=True)
            await browser.page.goto("https://www.linkedin.com/login")
            await wait_for_manual_login(browser.page, timeout=600000)
            await browser.save_session(str(root / "linkedin_session.json"))
            print("Logged in; session saved. Starting search.", flush=True)
        scraper = BangaloreSearchScraper(browser.page)
        empty_streak = 0
        for i, q in enumerate(todo, 1):
            college = next(c for c in COLLEGES if q.endswith(c))
            try:
                results = await scraper.search(keywords=q, limit=args.per_query, max_pages=args.pages, page_delay=3.0)
            except Exception as exc:  # noqa: BLE001
                print(f"[{i}/{len(todo)}] {q}: ERROR {str(exc)[:120]}", flush=True)
                empty_streak += 1
                if empty_streak >= 4:
                    print("4 consecutive failures/empties - stopping (checkpoint/rate limit?)", flush=True)
                    break
                await asyncio.sleep(60)
                continue
            added = 0
            for r in results:
                if r.linkedin_url in seen or JUNK.search(r.headline or ""):
                    continue
                seen.add(r.linkedin_url)
                pool.append({
                    "name": r.name,
                    "linkedin_url": r.linkedin_url,
                    "headline": r.headline or "",
                    "location": r.location or "",
                    "college": college,
                    "query": q,
                })
                added += 1
            empty_streak = empty_streak + 1 if not results else 0
            done_q.add(q)
            pool_path.write_text(json.dumps(pool, indent=1))
            state_path.write_text(json.dumps(sorted(done_q)))
            print(f"[{i}/{len(todo)}] {q}: {len(results)} found, +{added} kept, pool {len(pool)}", flush=True)
            if empty_streak >= 4:
                print("4 consecutive empty queries - stopping", flush=True)
                break
            await asyncio.sleep(random.uniform(8, 15))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--pool", default="candidates/bangalore_pool.json")
    ap.add_argument("--per-query", type=int, default=30)
    ap.add_argument("--pages", type=int, default=3)
    asyncio.run(main(ap.parse_args()))
