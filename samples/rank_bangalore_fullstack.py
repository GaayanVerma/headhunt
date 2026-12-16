#!/usr/bin/env python3
"""Verify + rank Bangalore candidates from candidates/bangalore_enriched.jsonl.

Hard filters (from scraped profile data):
  - education at IIT Delhi/Bombay/Roorkee/Ahmedabad/Hyderabad, any BITS, DTU/DCE, NSIT/NSUT
  - 2-4.5 yrs full-time experience
  - location Bangalore/Bengaluru
  - backend / full-stack / product / generic software engineer role
Score: backend weight, 0-to-1 / ownership / system-design cues, product-led DNA.
"""
import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from rank_tier1_enriched import (  # noqa: E402
    NOW, PRODUCT_LED, ROLE_BAD, ROLE_OK, SERVICES, parse_start,
)

ALLOWED = re.compile(
    r"\b(?:IIT|indian institute of technology)\b[\s,\-\(\.]*(?:delhi|bombay|mumbai|roorkee|roorkie|ahmedabad|hyderabad)|"
    r"\bBITS\b|birla institute of technology (and|&) science|"
    r"\bDTU\b|delhi technological|delhi college of engineering|\bDCE\b|\bNSIT\b|\bNSUT\b|"
    r"netaji subhas (institute|university) of technology",
    re.I,
)
BANGALORE = re.compile(r"bengaluru|bangalore", re.I)
TOP_PRODUCT = re.compile(r"glean|\bcred\b|zerodha|emergent", re.I)
CONSUMER = re.compile(r"consumer|b2c|millions of users|users|mobile app|e-?commerce|fintech|payments|trading", re.I)


def analyze(d):
    tier = deg = None
    for e in d.get("educations", []):
        inst = e.get("institution_name") or ""
        if ALLOWED.search(inst):
            tier, deg = inst, e.get("degree") or ""
            break
    if not tier:
        return None, "college"
    if not BANGALORE.search(d.get("location") or ""):
        return None, "location"
    exps = d.get("experiences", [])
    ft = [e for e in exps if not re.search(r"intern|trainee|apprentice", f"{e.get('position_title') or ''} {e.get('employment_type') or ''}", re.I)]
    starts = [s for s in (parse_start(e.get("from_date")) for e in ft) if s]
    if not starts:
        return None, "no_experience"
    yoe = round((NOW - min(starts)).days / 365.25, 1)
    if not (2.0 <= yoe <= 4.5):
        return None, "yoe"
    cur = ft[0]
    title = cur.get("position_title") or ""
    if not title or ROLE_BAD.search(title) or not ROLE_OK.search(title):
        return None, "role"
    company = cur.get("institution_name") or ""
    all_text = " ".join(f"{e.get('institution_name') or ''} {e.get('position_title') or ''} {e.get('description') or ''}" for e in exps) + " " + (d.get("about") or "")
    low = all_text.lower()
    t = f"{title} {d.get('search_headline', '')}".lower()
    score = 50
    if re.search(r"back[\s\-]?end", t):
        score += 12
    if re.search(r"full[\s\-]?stack", t):
        score += 10
    if "product engineer" in t or "founding" in t:
        score += 10
    if 2.5 <= yoe <= 4:
        score += 8
    if TOP_PRODUCT.search(company):
        score += 25
    elif TOP_PRODUCT.search(all_text):
        score += 12
    if PRODUCT_LED.search(company):
        score += 12
    elif PRODUCT_LED.search(all_text):
        score += 5
    if SERVICES.search(company):
        score -= 15
    for pat, pts in (
        (r"0\s?(to|-|→)\s?1|from scratch|zero to one|ground up|founding|end[\s\-]to[\s\-]end", 6),
        (r"system design|architect|scalab|distributed|microservice|high[\s\-]throughput|low[\s\-]latency", 5),
        (r"\bowned?\b|\bled\b|\bowner", 3),
        (r"kafka|postgres|redis|golang|\bgo\b|java|node|python|django|spring|aws|kubernetes", 2),
    ):
        if re.search(pat, low):
            score += pts
    if CONSUMER.search(low):
        score += 4
    return {
        "name": d.get("name"),
        "linkedin": d["url"],
        "current_title": title,
        "current_company": company,
        "college": tier,
        "degree": deg,
        "yoe": yoe,
        "location": d.get("location"),
        "score": score,
        "history": " > ".join(f"{e.get('position_title')} @ {e.get('institution_name')}" for e in ft[:4]),
    }, None


def main():
    root = Path(__file__).resolve().parent.parent
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=100)
    a = ap.parse_args()
    rows, drops = [], {}
    for line in (root / "candidates/bangalore_enriched.jsonl").read_text().splitlines():
        if not line.strip():
            continue
        d = json.loads(line)
        if "error" in d:
            drops["scrape_error"] = drops.get("scrape_error", 0) + 1
            continue
        r, why = analyze(d)
        if r:
            rows.append(r)
        else:
            drops[why] = drops.get(why, 0) + 1
    rows.sort(key=lambda r: -r["score"])
    print(f"verified: {len(rows)} | dropped: {drops}")
    top = rows[: a.limit]
    if len(top) < a.limit:
        print(f"SHORTFALL: only {len(top)} of {a.limit} pass the strict filters")
    (root / "candidates/bangalore_fullstack_top100.json").write_text(json.dumps(top, indent=2))
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    cols = ["name", "linkedin", "current_title", "current_company", "college", "degree", "yoe", "location", "score", "history"]
    ws.append([c.replace("_", " ").title() for c in cols])
    for r in top:
        ws.append([r[c] for c in cols])
    wb.save(root / "candidates/bangalore_fullstack_top100.xlsx")
    for i, r in enumerate(top, 1):
        print(i, r["score"], r["yoe"], r["name"], "|", r["current_title"], "@", r["current_company"], "|", r["college"])


if __name__ == "__main__":
    main()
