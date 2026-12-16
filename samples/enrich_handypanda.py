#!/usr/bin/env python3
"""Deep-scrape the HandyPanda tier-1 pool (top N by fit_score) via LinkedIn session.

Resumable: one JSON line per profile in candidates/handypanda_enriched.jsonl;
URLs already there are skipped. Reuses LeanPersonScraper from enrich_tier1_pool.py.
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

ROOT = Path(__file__).resolve().parent.parent


async def main(args) -> None:
    pool = json.loads((ROOT / args.pool).read_text())
    pool.sort(key=lambda r: -r["fit_score"])
    out = ROOT / args.out
    done = set()
    if out.exists():
        done = {norm(d["url"]) for d in map(json.loads, filter(str.strip, out.read_text().splitlines())) if "error" not in d}
    todo = [r for r in pool[: args.top] if norm(r["linkedin_url"]) not in done]
    print(f"top {args.top} of {len(pool)}; already done: {len(done)}; scraping: {len(todo)}", flush=True)

    fails = 0
    async with BrowserManager(headless=False) as browser:
        await browser.load_session(str(ROOT / "linkedin_session.json"))
        scraper = LeanPersonScraper(browser.page)
        for i, r in enumerate(todo, 1):
            url = norm(r["linkedin_url"])
            try:
                data = await scraper.scrape_lean(url)
                fails = 0
            except Exception as exc:  # noqa: BLE001
                data = {"url": url, "error": str(exc)[:200]}
                fails += 1
            data["search"] = {k: r[k] for k in ("headline", "college", "fit_score", "signals", "snippet")}
            with out.open("a") as f:
                f.write(json.dumps(data, ensure_ascii=False) + "\n")
            print(f"[{i}/{len(todo)}] {data.get('name') or url} {'ERR ' + data['error'] if 'error' in data else 'ok'}", flush=True)
            if fails >= 5:
                print("5 consecutive failures - stopping (possible checkpoint/rate limit/expired session)", flush=True)
                break
            await asyncio.sleep(random.uniform(9, 16))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--top", type=int, default=100)
    ap.add_argument("--pool", default="candidates/handypanda_tier1_pool.json")
    ap.add_argument("--out", default="candidates/handypanda_enriched.jsonl")
    asyncio.run(main(ap.parse_args()))
