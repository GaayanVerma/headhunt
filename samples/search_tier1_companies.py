"""Company-targeted tier-1 X-ray sweep: product-led companies x tier-1 colleges (Serper).

Produces candidates/cardboard_tier1_pool2.json (same row schema as the pool from
search_tier1_fullstack.py) excluding URLs already in pool 1.
"""
import asyncio
import itertools
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import search_tier1_fullstack as S  # noqa: E402
from linkedin_scraper.sourcing.serp_client import SerperClient  # noqa: E402

COMPANIES = [
    "CRED", "Zerodha", "Glean", "Emergent", "Razorpay", "Groww", "Zepto", "Swiggy", "Zomato", "Meesho",
    "PhonePe", "Slice", "Postman", "Juspay", "Dream11", "ShareChat", "Urban Company", "Atlan", "Hasura",
    "Notion", "Atlassian", "Uber", "Google", "Microsoft", "Adobe", "Flipkart", "Smallcase", "Cashfree",
    "Chargebee", "BrowserStack", "Rapido", "Jupiter", "Navi", "Cult.fit", "Lenskart", "Scaler", "Unacademy",
    "Rippling", "Stripe", "Coinbase", "Figma", "Vercel", "Supabase", "Replit", "Cursor", "Sprinklr", "Clevertap",
]
ROLE = '"Software Engineer" OR "Software Development Engineer" OR SDE OR "Product Engineer" OR "Full Stack" OR Backend'


async def main() -> None:
    root = Path(__file__).resolve().parent.parent
    pool1 = json.loads((root / "candidates/cardboard_tier1_pool.json").read_text())
    seen = {r["linkedin_url"].rstrip("/") for r in pool1}
    qs = []
    for comp, (cname, cq) in itertools.product(COMPANIES, S.COLLEGE_QUERY.items()):
        qs.append((cname, f'site:linkedin.com/in/ ({ROLE}) "{comp}" ({cq}) India {S.EXCLUDE}'))
    print(len(qs), "queries", flush=True)
    found: dict[str, dict] = {}
    sem = asyncio.Semaphore(4)
    async with SerperClient() as client:

        async def one(cname, q):
            async with sem:
                try:
                    res = await client.search(q, num=10, page=1)
                except Exception as exc:  # noqa: BLE001
                    print("fail", str(exc)[:60])
                    return
            for r in res:
                if "linkedin.com/in/" not in r.link:
                    continue
                url = "https://www.linkedin.com/in/" + r.link.rstrip("/").split("/")[-1]
                if url in seen or url in found:
                    continue
                found[url] = {"title": r.title or "", "snippet": r.snippet or "", "url": url, "query_college": cname}

        await asyncio.gather(*(one(c, q) for c, q in qs))
    print("new raw profiles:", len(found), flush=True)

    rows = []
    for url, d in found.items():
        title = d["title"]
        headline = title.split(" - ", 1)[1] if " - " in title else title
        text = f"{title} {d['snippet']}"
        college = S.college_of(text)
        if not college or S.SENIOR.search(headline) or S.HARDWARE.search(headline):
            continue
        if S.FRONTEND.search(headline) and not re.search(r"full[\s\-]?stack|back[\s\-]?end|product engineer", headline, re.I):
            continue
        if not S.SOFTWARE.search(text) or not S.BACKEND_OR_FS.search(text):
            continue
        rows.append({"name": S.clean_name(title), "linkedin_url": url, "headline": headline, "college": college,
                     "est_years_exp": None, "fit_score": 0, "snippet": d["snippet"]})
    print("kept after text filters:", len(rows))
    (root / "candidates/cardboard_tier1_pool2.json").write_text(json.dumps(rows, indent=2))


asyncio.run(main())
