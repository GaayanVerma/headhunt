#!/usr/bin/env python3
"""Verify + rank enriched tier-1 candidates (reads candidates/cardboard_enriched.jsonl).

Hard filters (from scraped profile data, not search snippets):
  - an education entry at IIT/NIT/IIIT/DTU/NSIT/BITS/IISc
  - 2-4.5 yrs of full-time experience (earliest non-internship start -> now)
  - current/latest role is backend / full-stack / product / generic software engineer
    (frontend-only, mobile/app, data/ML, QA, devops-only, non-eng roles dropped)
"""
import argparse
import json
import re
from datetime import date
from pathlib import Path

NOW = date(2026, 10, 18)

TIER1 = re.compile(
    r"\b(?:IIT|indian institute of technology)\b[\s,\-\(\.]*(?:delhi|bombay|mumbai|roorkee|roorkie|ahmedabad|hyderabad)|"
    r"\bNIT\b|national institute of technology|"
    r"\bIIIT|indian institute of information technology|\bBITS\b|birla institute of technology (and|&) science|"
    r"\bDTU\b|delhi technological|delhi college of engineering|\bDCE\b|\bNSIT\b|\bNSUT\b|netaji subhas (institute|university of technology)|"
    r"\bIISc\b|indian institute of science",
    re.I,
)
# false positives for TIER1
NOT_TIER1 = re.compile(r"iiit[\s\-]*(?:.*)?\b(?:kota|bhopal|vadodara|una)\b.*(?:mca)|netaji subhas university\b(?!.* of technology)|iiser|pgdm|xlri", re.I)

ROLE_OK = re.compile(
    r"software|sde|swe\b|full[\s\-]?stack|back[\s\-]?end|product engineer|founding engineer|member of technical staff|mts\b|"
    r"developer|engineer", re.I)
ROLE_BAD = re.compile(
    r"front[\s\-]?end|\bui\b|android|\bios\b|mobile|flutter|react native|app developer|application developer|"
    r"data (scientist|analyst|engineer)|\bml\b|machine learning|ai engineer|research|qa\b|quality|test|sdet|"
    r"devops|sre\b|site reliability|support|analyst|consultant|embedded|hardware|network|security|salesforce|sap\b|mulesoft|"
    r"mechanical|civil|electrical|game|unity|manager|lead|senior|sr\.|principal|staff|architect|intern|trainee|"
    r"founder|cto|ceo|teacher|professor|associate$|business", re.I)
SERVICES = re.compile(
    r"tata consultancy|\btcs\b|infosys|wipro|cognizant|accenture|capgemini|hcl|tech mahindra|ltimindtree|mindtree|"
    r"deloitte|\bey\b|kpmg|pwc|genpact|mphasis|persistent|ibm|virtusa|hexaware|coforge|zensar|datamatics|cybage|nagarro|epam", re.I)
PRODUCT_LED = re.compile(
    r"glean|cred\b|zerodha|emergent|razorpay|groww|zepto|swiggy|zomato|meesho|phonepe|cult\.fit|cure\.fit|slice|jar\b|"
    r"notion|figma|postman|browserstack|atlassian|uber|google|microsoft|amazon|adobe|linkedin|flipkart|dream11|"
    r"sharechat|dunzo|urban company|urbanclap|ola\b|paytm|juspay|chargebee|freshworks|zoho|clevertap|moengage|hasura|"
    r"supabase|vercel|stripe|coinbase|atlan|rippling|databricks|snowflake|cohere|openai|anthropic|cursor|replit|"
    r"lenskart|nykaa|myntra|cars24|spinny|upgrad|unacademy|physicswallah|duolingo|spotify|airbnb|meta\b|apple|"
    r"navi\b|fi\.money|jupiter|smallcase|polygon|zeta|appsmith|toplyne|scaler|hotstar|jio|sprinklr|thoughtspot|"
    r"observe\.ai|gupshup|exotel|yellow\.ai|leena|simplismart|cardboard|rocketlane|hevo|chronicle|razorpay", re.I)

MONTHS = {m: i + 1 for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"])}


def parse_start(s):
    if not s:
        return None
    m = re.search(r"([A-Za-z]{3})[a-z]*\.?\s+(\d{4})", s)
    if m and m.group(1).lower() in MONTHS:
        return date(int(m.group(2)), MONTHS[m.group(1).lower()], 1)
    m = re.search(r"(\d{4})", s)
    return date(int(m.group(1)), 1, 1) if m else None


def analyze(d):
    edus = [e for e in d.get("educations", []) if e.get("institution_name")]
    tier = None
    for e in edus:
        inst = e["institution_name"]
        if TIER1.search(inst) and not NOT_TIER1.search(inst):
            tier = inst
            deg = (e.get("degree") or "")
            tier_deg = deg
            break
    if not tier:
        return None, "not tier-1 (education)"
    # postgrad-only (MCA/MTech) at tier-1 with no BTech elsewhere is fine; just require work exp
    exps = d.get("experiences", [])
    ft = [e for e in exps if not re.search(r"intern|trainee|apprentice", f"{e.get('position_title') or ''} {e.get('employment_type') or ''}", re.I)]
    starts = [parse_start(e.get("from_date")) for e in ft]
    starts = [s for s in starts if s]
    if not starts:
        return None, "no dated full-time experience"
    yoe = round((NOW - min(starts)).days / 365.25, 1)
    if not (2.0 <= yoe <= 4.5):
        return None, f"yoe {yoe}"
    cur = ft[0]
    title = cur.get("position_title") or ""
    if not title or ROLE_BAD.search(title) or not ROLE_OK.search(title):
        return None, f"role '{title}'"
    company = cur.get("institution_name") or ""
    all_text = " ".join(f"{e.get('institution_name') or ''} {e.get('position_title') or ''} {e.get('description') or ''}" for e in exps) + " " + (d.get("about") or "")
    score = 50
    t = f"{title} {d.get('search_headline','')}".lower()
    if "product engineer" in t or "founding" in t:
        score += 15
    if re.search(r"full[\s\-]?stack", t):
        score += 12
    elif re.search(r"back[\s\-]?end", t):
        score += 6
    if 2.5 <= yoe <= 4:
        score += 8
    if PRODUCT_LED.search(company):
        score += 15
    elif PRODUCT_LED.search(all_text):
        score += 6
    if SERVICES.search(company):
        score -= 15
    for kw, pts in (("0 to 1", 5), ("0-1", 5), ("consumer", 4), ("electron", 6), ("desktop", 4), ("typescript", 3), ("react", 3), ("node", 3), ("startup", 3), ("ai", 0)):
        if kw in all_text.lower():
            score += pts
    loc = d.get("location") or ""
    return {
        "name": d.get("name"),
        "linkedin": d["url"],
        "current_title": title,
        "current_company": company,
        "college": tier,
        "degree": tier_deg,
        "yoe": yoe,
        "location": loc,
        "score": score,
        "history": " > ".join(f"{e.get('position_title')} @ {e.get('institution_name')}" for e in ft[:4]),
    }, None


def main():
    root = Path(__file__).resolve().parent.parent
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=100)
    a = ap.parse_args()
    rows, drops = [], {}
    for line in (root / "candidates/cardboard_enriched.jsonl").read_text().splitlines():
        d = json.loads(line)
        if "error" in d:
            drops["scrape error"] = drops.get("scrape error", 0) + 1
            continue
        r, why = analyze(d)
        if r:
            if "india" not in r["location"].lower() and r["location"]:
                drops["non-India"] = drops.get("non-India", 0) + 1
                continue
            rows.append(r)
        else:
            k = why.split(" ")[0] + " " + (why.split(" ")[1] if why.startswith(("not", "no")) else "")
            drops[k.strip()] = drops.get(k.strip(), 0) + 1
    rows.sort(key=lambda r: -r["score"])
    print("verified:", len(rows), "| dropped:", drops)
    top = rows[: a.limit]
    (root / "candidates/cardboard_verified.json").write_text(json.dumps(top, indent=2))
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    cols = ["name", "linkedin", "current_title", "current_company", "college", "degree", "yoe", "location", "score", "history"]
    ws.append([c.replace("_", " ").title() for c in cols])
    for r in top:
        ws.append([r[c] for c in cols])
    wb.save(root / "candidates/cardboard_verified.xlsx")
    for i, r in enumerate(top, 1):
        print(i, r["score"], r["yoe"], r["name"], "|", r["current_title"], "@", r["current_company"], "|", r["college"])


if __name__ == "__main__":
    main()
