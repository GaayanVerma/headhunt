"""Tier-1-college full-stack / product engineer X-ray sweep (Serper), 2-4 YOE.

Fans out many narrow queries (role x college x geography), keeps only profiles
whose headline/snippet/slug shows a tier-1 college, drops senior and
frontend-only profiles, estimates experience from graduation-year hints, and
exports the top N to Excel/JSON.
"""

from __future__ import annotations

import argparse
import asyncio
import itertools
import json
import re
from pathlib import Path

from linkedin_scraper.sourcing.serp_client import SerperClient

ROLES = [
    '"Product Engineer"',
    '"Full Stack" OR "Fullstack" OR "Full-Stack"',
    '"Software Engineer" "full stack"',
    '"Software Development Engineer" OR "SDE" "full stack"',
    '"Founding Engineer" OR "Product Engineer" startup',
]
COLLEGE_QUERY = {
    "IIT": '"IIT Delhi" OR "IIT Bombay" OR "IIT Roorkee" OR "IIT Ahmedabad" OR "IIT Hyderabad" OR "Indian Institute of Technology Delhi" OR "Indian Institute of Technology Bombay" OR "Indian Institute of Technology Roorkee" OR "Indian Institute of Technology Ahmedabad" OR "Indian Institute of Technology Hyderabad"',
    "NIT": '"NIT" OR "National Institute of Technology"',
    "IIIT": '"IIIT" OR "Indian Institute of Information Technology"',
    "BITS": '"BITS" OR "Birla Institute of Technology and Science"',
    "DTU": '"DTU" OR "Delhi Technological University" OR "DCE"',
    "NSIT": '"NSIT" OR "NSUT" OR "Netaji Subhas"',
    "IISc": '"IISc" OR "Indian Institute of Science"',
}
GEOS = ["India", "Bangalore OR Bengaluru", "Delhi OR Gurgaon OR Noida", "Mumbai OR Pune OR Hyderabad OR Chennai"]
EXCLUDE = '-Senior -Sr -Lead -Staff -Principal -Manager -Director -Head -Architect -intern -Intern -recruiter -Student -Founder -CEO -CTO'

# (case-sensitive abbreviation regex, case-insensitive long-name regex)
COLLEGE_PATTERNS = {
    "IIT": (r"\bIIT[\s,\-\(\.]*(?:Delhi|Bombay|Mumbai|Roorkee|Roorkie|Ahmedabad|Hyderabad)\b", r"indian institute of technology[\s,\-\(\.]*(delhi|bombay|mumbai|roorkee|ahmedabad|hyderabad)"),
    "NIT": (r"\bNIT\b(?:[\s\-][A-Z][a-z]+|\s?[A-Z]{2,})?", r"national institute of technology"),
    "IIIT": (r"\bIIIT\b", r"indian institute of information technology"),
    "BITS": (r"\bBITS\b", r"birla institute of technology (and|&) science"),
    "DTU": (r"\bDTU\b|\bDCE\b", r"delhi technological|delhi college of engineering"),
    "NSIT": (r"\bNSIT\b|\bNSUT\b", r"netaji subhas"),
    "IISc": (r"\bIISc\b", r"indian institute of science"),
}

SENIOR = re.compile(
    r"\b(senior|sr\.?|lead|staff|principal|manager|director|head|architect|vp|founder|co-founder|ceo|cto|intern|student|trainee)\b",
    re.I,
)
FRONTEND = re.compile(r"front[\s\-]?end|\bui\b|\bux\b|react developer|angular developer|web designer", re.I)
BACKEND_OR_FS = re.compile(
    r"full[\s\-]?stack|back[\s\-]?end|product engineer|node|python|java\b|golang|\bgo\b|django|spring|rails|"
    r"sde|software (development )?engineer|software developer|mern|mean",
    re.I,
)
SOFTWARE = re.compile(
    r"full[\s\-]?stack|back[\s\-]?end|software|developer|\bsde\b|node|react|python|java\b|golang|mern|\bweb\b|typescript|django|spring",
    re.I,
)
HARDWARE = re.compile(r"fpga|mems|power integrity|vlsi|asic|embedded|mechanical|civil|chemical|rtl|silicon|semiconductor|ph\.?d", re.I)
YEAR_TAG = re.compile(r"['’]\s?(\d{2})\b|\b(20\d{2})\b")


def college_of(text: str) -> str | None:
    for name, (abbr, long_) in COLLEGE_PATTERNS.items():
        if re.search(abbr, text) or re.search(long_, text, re.I):
            return name
    return None


def grad_year(text: str) -> int | None:
    for m in YEAR_TAG.finditer(text):
        y = int(m.group(1)) + 2000 if m.group(1) else int(m.group(2))
        if 2016 <= y <= 2027:
            return y
    return None


def clean_name(title: str) -> str:
    return re.split(r"\s[-–|]\s", title)[0].strip()


async def run(limit: int, pages: int, out_path: str) -> None:
    queries = []
    for role, (cname, cq), geo in itertools.product(ROLES, COLLEGE_QUERY.items(), GEOS):
        queries.append(
            (cname, f"site:linkedin.com/in/ ({role}) ({cq}) ({geo}) {EXCLUDE}")
        )
    print(f"{len(queries)} queries x up to {pages} pages")

    found: dict[str, dict] = {}
    sem = asyncio.Semaphore(4)

    async with SerperClient() as client:

        async def one(cname: str, q: str) -> None:
            for page in range(1, pages + 1):
                async with sem:
                    try:
                        res = await client.search(q, num=10, page=page)
                    except Exception as exc:  # noqa: BLE001
                        print("  query failed:", str(exc)[:80])
                        return
                new = 0
                for r in res:
                    if "linkedin.com/in/" not in r.link:
                        continue
                    slug = r.link.rstrip("/").split("/")[-1]
                    url = "https://www.linkedin.com/in/" + slug
                    if url in found:
                        continue
                    new += 1
                    found[url] = {
                        "title": r.title or "",
                        "snippet": r.snippet or "",
                        "url": url,
                        "query_college": cname,
                    }
                if new == 0:
                    return

        await asyncio.gather(*(one(c, q) for c, q in queries))

    print(f"raw unique profiles: {len(found)}")

    rows = []
    stats = {"no_college": 0, "senior": 0, "frontend_only": 0, "too_old": 0}
    for url, d in found.items():
        title = d["title"]
        headline = title.split(" - ", 1)[1] if " - " in title else title
        text = f"{title} {d['snippet']}"
        college = college_of(text)
        if not college:
            stats["no_college"] += 1
            continue
        if SENIOR.search(headline):
            stats["senior"] += 1
            continue
        if FRONTEND.search(headline) and not re.search(r"full[\s\-]?stack|back[\s\-]?end|product engineer", headline, re.I):
            stats["frontend_only"] += 1
            continue
        if not SOFTWARE.search(f"{title} {d['snippet']}") or HARDWARE.search(headline):
            stats["no_software"] = stats.get("no_software", 0) + 1
            continue
        if not BACKEND_OR_FS.search(text):
            stats["frontend_only"] += 1
            continue
        gy = grad_year(headline)
        est_yoe = (2026 - gy) if gy else None
        if est_yoe is not None and not (1 <= est_yoe <= 5):
            stats["too_old"] += 1
            continue
        score = 0
        t = text.lower()
        if "product engineer" in t:
            score += 20
        if re.search(r"full[\s\-]?stack|fullstack", t):
            score += 20
        if re.search(r"back[\s\-]?end", t):
            score += 8
        if est_yoe is not None and 2 <= est_yoe <= 4:
            score += 15
        for kw, pts in (("cred", 15), ("zerodha", 15), ("glean", 15), ("emergent", 15), ("startup", 6),
                        ("0 to 1", 8), ("0-1", 8), ("consumer", 6), ("electron", 8), ("desktop", 6),
                        ("typescript", 4), ("react", 4), ("node", 4), ("founding", 8)):
            if kw in t:
                score += pts
        rows.append(
            {
                "name": clean_name(title),
                "linkedin_url": url,
                "headline": headline,
                "college": college,
                "est_years_exp": est_yoe,
                "fit_score": score,
                "snippet": d["snippet"],
            }
        )

    rows.sort(key=lambda r: -r["fit_score"])
    print("filtered out:", stats, "| kept:", len(rows))
    top = rows[:limit]
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    Path(out_path).with_name("cardboard_tier1_pool.json").write_text(json.dumps(rows, indent=2))

    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    Path(out_path).with_suffix(".json").write_text(json.dumps(top, indent=2))
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.append(["Name", "LinkedIn", "Headline", "College", "Est. YOE", "Fit score", "Snippet"])
    for r in top:
        ws.append([r["name"], r["linkedin_url"], r["headline"], r["college"], r["est_years_exp"], r["fit_score"], r["snippet"]])
    wb.save(out_path)
    print(f"saved {len(top)} -> {out_path}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=100)
    ap.add_argument("--pages", type=int, default=2)
    ap.add_argument("--output", default="candidates/cardboard_tier1.xlsx")
    a = ap.parse_args()
    asyncio.run(run(a.limit, a.pages, a.output))
