#!/usr/bin/env python3
"""Run one raw Google X-ray query via Serper and collect N unique LinkedIn profiles.

Paginates the exact query first. If Google runs dry before --limit, tops up with
variants that split the role/city/college OR-groups (tech + AI groups and
exclusions kept intact). Each result records which query found it.

Usage:
    python samples/search_xray_query.py
    python samples/search_xray_query.py --limit 100 --no-variants
    python samples/search_xray_query.py --query 'site:in.linkedin.com/in/ ...' --output candidates/x.xlsx
"""

from __future__ import annotations

import argparse
import asyncio
import itertools
import json
import re
from pathlib import Path
from typing import Dict, List

from linkedin_scraper.sourcing.serp_client import SerperClient
from linkedin_scraper.sourcing.xray import parse_xray_result

DEFAULT_QUERY = (
    'site:in.linkedin.com/in/ ("founding engineer" OR "software engineer") (Bangalore OR Bengaluru) '
    '(python OR typescript OR "node.js") (llm OR "ai agents" OR "prompt engineering" OR langchain) '
    '("IIT" OR "Indian Institute of Technology" OR "BITS Pilani" OR "IISc") -intitle:"profiles" -inurl:"dir/"'
)

# Split groups for the default query's top-up variants.
ROLES = ['"founding engineer"', '"software engineer"']
CITIES = ["Bangalore", "Bengaluru"]
COLLEGES = ['"IIT"', '"Indian Institute of Technology"', '"BITS Pilani"', '"IISc"']
FIXED = '(python OR typescript OR "node.js") (llm OR "ai agents" OR "prompt engineering" OR langchain)'
EXCLUDE = '-intitle:"profiles" -inurl:"dir/"'
AI_TERMS = ['llm', '"ai agents"', '"prompt engineering"', 'langchain']

BAD_TITLE = re.compile(r"\bprofiles?\b.*\blinkedin\b|^\d+\+?\s+\w+ profiles", re.I)


def norm_url(url: str) -> str:
    url = url.split("?")[0].split("#")[0].rstrip("/").lower()
    url = re.sub(r"^https?://([a-z]{2,3}\.)?(www\.)?linkedin\.com", "https://www.linkedin.com", url)
    return url


def variant_queries() -> List[str]:
    out = []
    for role, city, college in itertools.product(ROLES, CITIES, COLLEGES):
        out.append(f"site:in.linkedin.com/in/ {role} {city} {FIXED} {college} {EXCLUDE}")
    # Second tier: also split the AI group (narrower queries surface different hits).
    for role, college, ai in itertools.product(ROLES, COLLEGES, AI_TERMS):
        out.append(
            f'site:in.linkedin.com/in/ {role} (Bangalore OR Bengaluru) (python OR typescript OR "node.js") '
            f"{ai} {college} {EXCLUDE}"
        )
    return out


async def collect(client: SerperClient, query: str, found: Dict[str, dict], limit: int, max_pages: int) -> None:
    for page in range(1, max_pages + 1):
        if len(found) >= limit:
            return
        try:
            raw = await client.search(query, num=10, page=page)
        except Exception as exc:
            print(f"    page {page}: error {exc}")
            return
        new = 0
        for r in raw:
            if BAD_TITLE.search(r.title or ""):
                continue
            p = parse_xray_result(r, query)
            if p is None:
                continue
            key = norm_url(p.linkedin_url)
            if key in found:
                continue
            found[key] = {
                "rank": len(found) + 1,
                "name": p.name,
                "headline": p.headline,
                "location": p.location,
                "linkedin_url": key,
                "snippet": r.snippet,
                "search_query": query,
            }
            new += 1
            if len(found) >= limit:
                break
        print(f"    page {page}: {len(raw)} hits, {new} new (total {len(found)})")
        if not raw or new == 0:
            return




def write_xlsx(rows: List[dict], path: Path) -> None:
    from openpyxl import Workbook
    from openpyxl.styles import Font

    wb = Workbook()
    ws = wb.active
    ws.title = "Candidates"
    cols = ["rank", "name", "headline", "location", "linkedin_url", "snippet", "search_query"]
    ws.append([c.replace("_", " ").title() for c in cols])
    for c in ws[1]:
        c.font = Font(bold=True)
    for r in rows:
        ws.append([r.get(c) for c in cols])
        ws.cell(row=ws.max_row, column=5).hyperlink = r["linkedin_url"]
    for col, width in zip("ABCDEFG", [6, 28, 50, 22, 50, 80, 60]):
        ws.column_dimensions[col].width = width
    wb.save(path)


async def main(query: str, limit: int, max_pages: int, use_variants: bool, output: Path) -> None:
    found: Dict[str, dict] = {}
    async with SerperClient() as client:
        print(f"Original query:\n  {query}")
        await collect(client, query, found, limit, max_pages)
        from_original = len(found)
        if len(found) < limit and use_variants and query == DEFAULT_QUERY:
            print(f"\nOriginal query exhausted at {from_original}; topping up with variants")
            for q in variant_queries():
                if len(found) >= limit:
                    break
                print(f"  {q}")
                await collect(client, q, found, limit, max_pages)

    rows = sorted(found.values(), key=lambda r: r["rank"])
    output.parent.mkdir(parents=True, exist_ok=True)
    json_path = output.with_suffix(".json")
    json_path.write_text(json.dumps(rows, indent=2, ensure_ascii=False))
    write_xlsx(rows, output.with_suffix(".xlsx"))
    print(f"\n{len(rows)} unique candidates ({from_original} from original query)")
    print(f"Wrote {json_path} and {output.with_suffix('.xlsx')}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--query", default=DEFAULT_QUERY)
    ap.add_argument("--limit", type=int, default=100)
    ap.add_argument("--max-pages", type=int, default=15)
    ap.add_argument("--no-variants", action="store_true")
    ap.add_argument("--output", default="candidates/xray_founding_ai_blr_top100.xlsx")
    a = ap.parse_args()
    asyncio.run(main(a.query, a.limit, a.max_pages, not a.no_variants, Path(a.output)))
