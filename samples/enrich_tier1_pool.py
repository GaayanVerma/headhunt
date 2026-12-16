#!/usr/bin/env python3
"""Deep-scrape the tier-1 X-ray pool with PersonScraper (name/about/experience/education only).

Resumable: appends one JSON line per profile to candidates/cardboard_enriched.jsonl
and skips URLs already present. Uses the saved linkedin_session.json cookies.
"""
import argparse
import asyncio
import json
import random
import re
from pathlib import Path

from linkedin_scraper.core.browser import BrowserManager
from linkedin_scraper.scrapers.person import PersonScraper

JUNK = re.compile(
    r"fresher|looking for|immediate joiner|immidiate|student|aspiring|intern\b|seeking|artist|"
    r"\bMCA\b|\bM\.?Tech\b|MTech|'2[5-9]\b|\b202[7-9]\b|\bECE 26\b|XLRI|BCA|certified",
    re.I,
)


def norm(u: str) -> str:
    return u.split("?")[0].rstrip("/") + "/"


class LeanPersonScraper(PersonScraper):
    """Only the sections needed to verify college / YOE / role."""

    async def scrape_lean(self, url: str) -> dict:
        await self.navigate_and_wait(url)
        await self.ensure_logged_in()
        await self.page.wait_for_selector("main", timeout=10000)
        await self.wait_and_focus(1)
        name, location = await self._get_name_and_location()
        about = await self._get_about()
        await self.scroll_page_to_half()
        await self.wait_and_focus(1.0)
        await self.scroll_page_to_bottom(pause_time=1.0, max_scrolls=5)
        exps = await self._get_experiences(url)
        edus = await self._get_educations(url)
        return {
            "url": url,
            "name": name,
            "location": location,
            "about": about,
            "experiences": [e.model_dump() for e in exps],
            "educations": [e.model_dump() for e in edus],
        }


async def main(args) -> None:
    root = Path(__file__).resolve().parent.parent
    pool = json.loads((root / args.pool).read_text())
    pool = [r for r in pool if not JUNK.search(r["headline"])]
    import sys
    sys.path.insert(0, str(Path(__file__).parent))
    from search_tier1_fullstack import college_of
    pool = [r for r in pool if college_of(r["headline"] + " " + r["snippet"])]
    out = root / "candidates/cardboard_enriched.jsonl"
    done = set()
    if out.exists():
        done = {norm(json.loads(l)["url"]) for l in out.read_text().splitlines() if l.strip()}
    todo = [r for r in pool if norm(r["linkedin_url"]) not in done][: args.max]
    print(f"pool after junk filter: {len(pool)}; already done: {len(done)}; scraping: {len(todo)}", flush=True)

    fails = 0
    async with BrowserManager(headless=False) as browser:
        await browser.load_session(str(root / "linkedin_session.json"))
        scraper = LeanPersonScraper(browser.page)
        for i, r in enumerate(todo, 1):
            url = norm(r["linkedin_url"])
            try:
                data = await scraper.scrape_lean(url)
                data["search_headline"] = r["headline"]
                data["query_college"] = r["college"]
                fails = 0
            except Exception as exc:  # noqa: BLE001
                data = {"url": url, "error": str(exc)[:200]}
                fails += 1
            with out.open("a") as f:
                f.write(json.dumps(data) + "\n")
            print(f"[{i}/{len(todo)}] {data.get('name') or url} {'ERR ' + data['error'] if 'error' in data else 'ok'}", flush=True)
            if fails >= 5:
                print("5 consecutive failures - stopping (possible checkpoint/rate limit)", flush=True)
                break
            await asyncio.sleep(random.uniform(9, 16))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--max", type=int, default=250)
    ap.add_argument("--pool", default="candidates/cardboard_tier1_pool.json")
    asyncio.run(main(ap.parse_args()))
