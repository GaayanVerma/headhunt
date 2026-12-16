#!/usr/bin/env python3
"""Deep-scrape the Bangalore LinkedIn-search pool with PersonScraper (lean sections).

Resumable: appends one JSON line per profile to candidates/bangalore_enriched.jsonl
and skips URLs already present. Uses linkedin_session.json.
"""
import argparse
import asyncio
import json
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from enrich_tier1_pool import LeanPersonScraper, norm  # noqa: E402

from linkedin_scraper.core.browser import BrowserManager  # noqa: E402


async def main(args) -> None:
    root = Path(__file__).resolve().parent.parent
    pool = json.loads((root / args.pool).read_text())
    out = root / "candidates/bangalore_enriched.jsonl"
    done = set()
    if out.exists():
        done = {norm(json.loads(l)["url"]) for l in out.read_text().splitlines() if l.strip()}
    todo = [r for r in pool if norm(r["linkedin_url"]) not in done][: args.max]
    print(f"pool: {len(pool)}; done: {len(done)}; scraping: {len(todo)}", flush=True)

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
            await asyncio.sleep(random.uniform(8, 14))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--max", type=int, default=400)
    ap.add_argument("--pool", default="candidates/bangalore_pool.json")
    asyncio.run(main(ap.parse_args()))
