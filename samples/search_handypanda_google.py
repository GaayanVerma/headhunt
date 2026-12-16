#!/usr/bin/env python3
"""HandyPanda Founding Engineer — Google X-ray sweep (via Serper), tier-1 colleges only.

JD: Gurgaon, 2-7 YOE, backend-leaning full-stack TypeScript (Next.js/React, Expo/RN,
tRPC/Prisma/Postgres), AWS migration (big plus), LLM/WhatsApp automation, 0->1 ownership,
consumer product.

Fans out site:in.linkedin.com/in/ queries over role x tier-1 college x JD facet x geo,
then keeps only profiles whose title/snippet actually names a tier-1 college (Google's
quoted-term match can come from anywhere on the page, so we re-verify). Profiles that
match everything except a visible college go to a separate "unverified" file, to be
checked by enrichment rather than silently dropped.

Usage:
    python samples/search_handypanda_google.py
    python samples/search_handypanda_google.py --limit 150 --pages 3 --dry-run
"""

from __future__ import annotations

import argparse
import asyncio
import itertools
import json
import re
from pathlib import Path

from linkedin_scraper.sourcing.serp_client import SerperClient

SITE = "site:in.linkedin.com/in/"
EXCLUDE = '-intitle:"profiles" -inurl:"dir/" -intern -student -recruiter -"talent acquisition"'

# The user's seed query, run first and verbatim (minus the URL encoding).
SEED = (
    f'{SITE} "Founding Engineer" "Gurgaon" "full-stack development" "backend development" '
    f'"aws" "typescript" "postgres" "llm" -intitle:"profiles" -inurl:"dir/"'
)

ROLES = [
    '"founding engineer"',
    '("full stack" OR "full-stack" OR fullstack) engineer',
    '("backend engineer" OR "backend developer" OR "software engineer")',
    '("SDE 2" OR "SDE-2" OR "SDE II" OR "SDE 3" OR "senior software engineer")',
]

GEOS = [
    "(Gurgaon OR Gurugram)",
    '(Delhi OR "New Delhi" OR Noida OR NCR)',
    "(Bangalore OR Bengaluru)",  # relocation candidates
    "(Mumbai OR Pune OR Hyderabad)",  # relocation candidates
]

# Each facet pairs the core stack with one JD theme. Splitting themes keeps queries
# narrow enough for Google to return different people per query.
CORE = '(typescript OR "node.js" OR nodejs OR nestjs)'
FACETS = {
    "stack": f'{CORE} ("next.js" OR nextjs OR react) (postgres OR postgresql OR prisma OR trpc)',
    "aws": f'{CORE} (aws OR "cloud migration" OR "amazon web services" OR kubernetes OR terraform)',
    "llm": f'{CORE} (llm OR "generative ai" OR genai OR openai OR whatsapp OR "ai agents")',
    "zero_to_one": f'{CORE} ("0 to 1" OR "0-1" OR "zero to one" OR "founding team" OR "early stage" OR "built from scratch")',
    "consumer": f'{CORE} (consumer OR b2c OR marketplace OR "react native" OR expo)',
    # Engineers at consumer-product companies with big NCR/Bangalore teams (no stack term:
    # their snippets rarely list tech, and the company already implies product engineering).
    "consumer_cos": '(Zomato OR Blinkit OR "Urban Company" OR Swiggy OR Zepto OR CRED OR Meesho OR Paytm OR PhonePe OR Cars24 OR Spinny OR OYO OR MakeMyTrip OR Policybazaar OR CarDekho OR Lenskart)',
    "consumer_cos2": '(Delhivery OR Naukri OR "Info Edge" OR Dream11 OR Groww OR Razorpay OR Rapido OR Flipkart OR Myntra OR Nykaa OR Licious OR BharatPe OR MobiKwik OR Jupiter OR Slice OR "Pristyn Care")',
    "funded_startup": '("Y Combinator" OR "YC W" OR "YC S" OR "Peak XV" OR Sequoia OR Accel OR Elevation OR Lightspeed OR Blume OR Nexus) (startup OR "founding" OR "early")',
}

# Tier-1 set used for this search. Query strings stay short (Google caps ~32 words).
COLLEGE_QUERY = {
    "IIT": '("IIT Delhi" OR "IIT Bombay" OR "IIT Kanpur" OR "IIT Madras" OR "IIT Kharagpur" OR "IIT Roorkee" OR "IIT Guwahati" OR "IIT BHU")',
    "IIT_long": '"Indian Institute of Technology"',
    "BITS": '("BITS Pilani" OR "Birla Institute of Technology and Science")',
    "IIIT": '("IIIT Hyderabad" OR "IIIT Delhi" OR "IIIT Bangalore" OR "IIIT-H" OR "IIITD")',
    "NIT": '("NIT Trichy" OR "NIT Warangal" OR "NIT Surathkal" OR "NIT Calicut" OR "NIT Kurukshetra")',
    "DTU_NSUT": '("Delhi Technological University" OR DTU OR "Delhi College of Engineering" OR NSUT OR NSIT)',
    "IISc": '("IISc" OR "Indian Institute of Science")',
}

IIT_CAMPUS = r"(delhi|bombay|mumbai|kanpur|madras|chennai|kharagpur|kgp|roorkee|guwahati|bhu|varanasi|hyderabad|indore|\(?ism\)?|dhanbad|ropar|gandhinagar|mandi|patna|bhubaneswar|jodhpur)"
COLLEGE_PATTERNS = {
    # (case-sensitive abbreviation regex, case-insensitive long-form regex)
    "IIT": (rf"\bIIT[\s,\-\(]*(?i:{IIT_CAMPUS})\b|\bIIT[\s-]?(KGP|BHU|ISM)\b", rf"indian institute of technology[\s,\-\(]*{IIT_CAMPUS}"),
    "BITS Pilani": (r"\bBITS[\s,\-]*(Pilani|Goa|Hyderabad)\b", r"birla institute of technology (and|&) science"),
    "IIIT": (r"\bIIIT[\s\-]?(H|D|B|Hyderabad|Delhi|Bangalore|Bengaluru)\b|\bIIITD\b|\bIIITB\b", r"international institute of information technology|indraprastha institute of information technology"),
    "NIT": (r"\bNIT[\s,\-]*(Trichy|Tiruchirappalli|Warangal|Surathkal|Karnataka|Calicut|Kurukshetra|Rourkela|Allahabad|MNNIT)\b|\bMNNIT\b|\bNITK\b", r"national institute of technology[\s,\-]*(tiruchirappalli|trichy|warangal|karnataka|surathkal|calicut|kurukshetra|rourkela)"),
    "DTU": (r"\bDTU\b|\bDCE\b", r"delhi technological university|delhi college of engineering"),
    "NSUT": (r"\bNSIT\b|\bNSUT\b", r"netaji subhas"),
    "IISc": (r"\bIISc\b", r"indian institute of science\b(?! education)"),
}

TOO_SENIOR = re.compile(r"\b(vp|vice president|director|head of|principal|chief|cto|ceo|engineering manager|architect)\b", re.I)
NON_ENG = re.compile(r"\b(recruiter|talent|hr\b|sales|marketing|designer|product manager|data analyst|qa\b|tester)\b", re.I)
SOFTWARE = re.compile(r"engineer|developer|\bsde\b|full[\s\-]?stack|back[\s\-]?end|founding|software", re.I)
YEAR_TAG = re.compile(r"(?:class of|batch of|['’])\s?(\d{2}|20\d{2})\b|\b(20[12]\d)\s*[-–]\s*(20[12]\d)\b")

SIGNALS = [
    # (label, regex, points)
    ("gurgaon", r"gurgaon|gurugram", 12),
    ("ncr", r"delhi|noida|\bncr\b", 4),
    ("founding", r"founding (engineer|team|member)|first engineer|early (engineer|employee)", 15),
    ("0to1", r"0\s?(to|->|-)\s?1|zero to one|from scratch|greenfield", 10),
    ("ex_founder", r"\b(co-?founder|founder)\b", 6),
    ("typescript", r"typescript|\bts\b", 8),
    ("node", r"node\.?js|nestjs|express", 5),
    ("next_react", r"next\.?js|react\b", 5),
    ("react_native", r"react native|expo\b", 6),
    ("trpc_prisma", r"trpc|prisma", 10),
    ("postgres", r"postgres|postgresql|neon\b", 6),
    ("backend", r"back[\s\-]?end|distributed systems|microservices|scalab", 8),
    ("full_stack", r"full[\s\-]?stack", 6),
    ("aws", r"\baws\b|amazon web services|cloud migration|terraform|kubernetes|\becs\b|\beks\b|lambda", 10),
    ("llm", r"\bllm|generative ai|genai|openai|gpt|ai agents?|langchain|whatsapp", 8),
    ("consumer", r"consumer|b2c|marketplace|d2c|home services", 8),
    ("observability", r"sentry|posthog|monitoring|observability", 3),
]


def college_of(text: str) -> str | None:
    for name, (abbr, long_) in COLLEGE_PATTERNS.items():
        if re.search(abbr, text) or re.search(long_, text, re.I):
            return name
    return None


def est_yoe(text: str) -> int | None:
    """Rough YOE from a graduation year hint (e.g. "IIT Delhi '19", "2015 - 2019")."""
    for m in YEAR_TAG.finditer(text):
        raw = m.group(3) or m.group(1)
        if not raw:
            continue
        y = int(raw) + 2000 if len(raw) == 2 else int(raw)
        if 2008 <= y <= 2026:
            return 2026 - y
    return None


def build_queries(facets: list[str] | None = None, geos: list[int] | None = None, seed: bool = True) -> list[tuple[str, str]]:
    qs = [("seed", SEED)] if seed else []
    for (fname, facet), (cname, cq), (gi, geo), role in itertools.product(
        FACETS.items(), COLLEGE_QUERY.items(), enumerate(GEOS), ROLES
    ):
        if (facets and fname not in facets) or (geos is not None and gi not in geos):
            continue
        qs.append((f"{fname}|{cname}", f"{SITE} {role} {geo} {facet} {cq} {EXCLUDE}"))
    return qs


def norm_url(link: str) -> str | None:
    m = re.search(r"linkedin\.com/in/([^/?#]+)", link)
    return f"https://www.linkedin.com/in/{m.group(1).lower()}" if m else None


async def run(limit: int, pages: int, out: Path, dry_run: bool, queries: list[tuple[str, str]], merge: bool, start_page: int = 1) -> None:
    print(f"{len(queries)} queries x up to {pages} pages (max {len(queries) * pages} Serper credits)")
    if dry_run:
        for tag, q in queries[:12]:
            print(f"  [{tag}] {q}")
        return

    found: dict[str, dict] = {}
    sem = asyncio.Semaphore(5)

    async with SerperClient() as client:

        async def one(tag: str, q: str) -> None:
            for page in range(start_page, start_page + pages):
                async with sem:
                    try:
                        res = await client.search(q, num=10, page=page)
                    except Exception as exc:  # noqa: BLE001
                        print(f"  [{tag}] failed: {str(exc)[:100]}")
                        return
                new = 0
                for r in res:
                    url = norm_url(r.link)
                    if not url:
                        continue
                    if url in found:
                        found[url]["queries"].add(tag)
                        continue
                    new += 1
                    found[url] = {"title": r.title or "", "snippet": r.snippet or "", "queries": {tag}}
                if new == 0 or len(res) < 10:
                    return

        await asyncio.gather(*(one(t, q) for t, q in queries))

    print(f"raw unique profiles: {len(found)}")

    verified, unverified = [], []
    stats = {"senior": 0, "non_eng": 0, "yoe_out_of_range": 0}
    for url, d in found.items():
        title = d["title"]
        parts = re.split(r"\s[-–|]\s", title)
        name = parts[0].strip()
        headline = " - ".join(parts[1:]).replace("LinkedIn", "").strip(" -")
        text = f"{title} {d['snippet']}"
        if TOO_SENIOR.search(headline):
            stats["senior"] += 1
            continue
        if NON_ENG.search(headline) or not SOFTWARE.search(text):
            stats["non_eng"] += 1
            continue
        yoe = est_yoe(text)
        if yoe is not None and not (2 <= yoe <= 8):  # 1y slack on the 2-7 band for grad-year rounding
            stats["yoe_out_of_range"] += 1
            continue

        low = text.lower()
        hits = [lbl for lbl, rx, _ in SIGNALS if re.search(rx, low)]
        score = sum(pts for lbl, rx, pts in SIGNALS if lbl in hits)
        score += 3 * (len(d["queries"]) - 1)  # surfaced by several independent queries
        row = {
            "name": name,
            "linkedin_url": url,
            "headline": headline,
            "college": college_of(text),
            "est_years_exp": yoe,
            "fit_score": score,
            "signals": ", ".join(hits),
            "found_by": ", ".join(sorted(d["queries"])),
            "snippet": d["snippet"],
        }
        (verified if row["college"] else unverified).append(row)

    pool_path = out.with_name(out.stem + "_pool.json")
    unv_path = out.with_name(out.stem + "_unverified.json")
    if merge:
        verified = _merge(verified, pool_path if pool_path.exists() else out.with_suffix(".json"))
        unverified = _merge(unverified, unv_path)
        unverified = [r for r in unverified if r["linkedin_url"] not in {v["linkedin_url"] for v in verified}]
    for rows in (verified, unverified):
        rows.sort(key=lambda r: -r["fit_score"])
    print(f"filtered: {stats} | tier-1 verified: {len(verified)} | college not visible: {len(unverified)}")

    out.parent.mkdir(parents=True, exist_ok=True)
    top = verified[:limit]
    out.with_suffix(".json").write_text(json.dumps(top, indent=2, ensure_ascii=False))
    pool_path.write_text(json.dumps(verified, indent=2, ensure_ascii=False))
    unv_path.write_text(json.dumps(unverified, indent=2, ensure_ascii=False))
    write_xlsx({"Tier-1 verified": top, "College not visible": unverified}, out.with_suffix(".xlsx"))
    print(f"saved {len(top)} -> {out.with_suffix('.xlsx')} (+ unverified sheet/json)")


def _merge(new_rows: list[dict], path: Path) -> list[dict]:
    """Union with a previous run's rows by URL; keep the higher score, union found_by."""
    if not path.exists():
        return new_rows
    by_url = {r["linkedin_url"]: r for r in json.loads(path.read_text())}
    for r in new_rows:
        old = by_url.get(r["linkedin_url"])
        if old:
            tags = set(filter(None, (old["found_by"] + ", " + r["found_by"]).split(", ")))
            r = r if r["fit_score"] >= old["fit_score"] else old
            r["found_by"] = ", ".join(sorted(tags))
        by_url[r["linkedin_url"]] = r
    return list(by_url.values())


def write_xlsx(sheets: dict[str, list[dict]], path: Path) -> None:
    from openpyxl import Workbook
    from openpyxl.styles import Font

    cols = ["name", "linkedin_url", "headline", "college", "est_years_exp", "fit_score", "signals", "found_by", "snippet"]
    widths = [26, 48, 55, 12, 10, 9, 45, 35, 90]
    wb = Workbook()
    wb.remove(wb.active)
    for title, rows in sheets.items():
        ws = wb.create_sheet(title)
        ws.append([c.replace("_", " ").title() for c in cols])
        for c in ws[1]:
            c.font = Font(bold=True)
        for r in rows:
            ws.append([r[c] for c in cols])
            ws.cell(row=ws.max_row, column=2).hyperlink = r["linkedin_url"]
        for i, w in enumerate(widths):
            ws.column_dimensions[chr(65 + i)].width = w
        ws.freeze_panes = "A2"
    wb.save(path)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=100)
    ap.add_argument("--pages", type=int, default=2)
    ap.add_argument("--output", default="candidates/handypanda_tier1.xlsx")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--facets", nargs="*", choices=list(FACETS), help="only these JD facets")
    ap.add_argument("--geos", nargs="*", type=int, help="geo indexes: 0=Gurgaon, 1=Delhi/NCR, 2=Bangalore, 3=Mumbai/Pune/Hyderabad")
    ap.add_argument("--no-seed", action="store_true")
    ap.add_argument("--start-page", type=int, default=1, help="first Google results page to fetch")
    ap.add_argument("--merge", action="store_true", help="merge into existing output files")
    a = ap.parse_args()
    qs = build_queries(a.facets, a.geos, not a.no_seed)
    asyncio.run(run(a.limit, a.pages, Path(a.output), a.dry_run, qs, a.merge, a.start_page))
