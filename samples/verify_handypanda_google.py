#!/usr/bin/env python3
"""Verify HandyPanda candidates via Google (Serper) instead of a LinkedIn session.

One query per candidate: site:linkedin.com/in/<slug> "Education" (...). Google's result
carries a `subtitle` ("Location · Title · Company") and an education-focused snippet
("Indian Institute of Technology, Kanpur. BTech ... 2020 - 2024"). From those we get
location, current role, college and graduation year -> estimated YOE, then re-rank.

Resumable: raw results go to candidates/handypanda_google_verify.jsonl.
Usage:
    python samples/verify_handypanda_google.py --top 100
    python samples/verify_handypanda_google.py --rank-only
"""
import argparse
import asyncio
import json
import re
import sys
from datetime import date
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).parent))
from rank_handypanda import NCR, ROLE_BAD, ROLE_OK, SIGNALS  # noqa: E402
from rank_tier1_enriched import PRODUCT_LED, SERVICES  # noqa: E402
from search_handypanda_google import college_of  # noqa: E402

from linkedin_scraper.core.auth import load_serper_key_from_env  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "candidates/handypanda_google_verify.jsonl"
NOW_Y = date.today().year + (date.today().month - 6) / 12  # e.g. Nov 2026 -> 2026.9 (grads finish ~June)
EDU_Q = '"Education" (B.Tech OR BTech OR Bachelor OR B.E. OR "Indian Institute" OR Institute OR University)'
NON_UG = re.compile(r"\b(M\.?Tech|MTech|MBA|PGDM|MCA|M\.?S\.?|Master|Ph\.?D|MS\b)", re.I)


def slug(url: str) -> str:
    return re.search(r"/in/([^/?#]+)", url).group(1)


async def lookup(client: httpx.AsyncClient, key: str, s: str) -> dict:
    for q in (f"site:linkedin.com/in/{s} {EDU_Q}", f"site:linkedin.com/in/{s}"):
        r = await client.post("https://google.serper.dev/search", headers={"X-API-KEY": key}, json={"q": q, "num": 10})
        if r.status_code >= 400:
            raise RuntimeError(f"{r.status_code}: {r.text[:120]}")
        hits = [o for o in r.json().get("organic", []) if f"/in/{s.lower()}" in o.get("link", "").lower()]
        if hits:
            return {"query": q, "hit": hits[0]}
    return {"query": q, "hit": None}


def verified_count() -> int:
    if not RAW.exists():
        return 0
    seen, n = set(), 0
    for d in map(json.loads, filter(str.strip, RAW.read_text().splitlines())):
        if d["url"] not in seen:
            seen.add(d["url"]); n += analyze(d)["status"] == "verified"
    return n


async def fetch(top: int, pool_file: str = "candidates/handypanda_tier1_pool.json", until: int = 0) -> bool:
    """Returns False if credits ran out."""
    pool = sorted(json.loads((ROOT / pool_file).read_text()), key=lambda r: -r["fit_score"])[:top]
    done = set()
    if RAW.exists():
        done = {d["url"] for d in map(json.loads, filter(str.strip, RAW.read_text().splitlines())) if "error" not in d}
    todo = [r for r in pool if r["linkedin_url"] not in done]
    print(f"{pool_file}: top {top}; already looked up: {len(done)}; querying: {len(todo)}")
    if until:
        for i in range(0, len(todo), 40):
            if verified_count() >= until:
                break
            if not await _fetch(todo[i:i + 40]):
                return False
            print(f"  verified so far: {verified_count()}")
        return True
    return await _fetch(todo)


async def _fetch(todo: list) -> bool:
    key = load_serper_key_from_env()
    sem = asyncio.Semaphore(4)
    stop = asyncio.Event()
    async with httpx.AsyncClient(timeout=20) as client:

        async def one(r: dict) -> None:
            if stop.is_set():
                return
            async with sem:
                try:
                    res = await lookup(client, key, slug(r["linkedin_url"]))
                except Exception as exc:  # noqa: BLE001
                    if "credits" in str(exc).lower():
                        stop.set()
                    print(f"  {r['name']}: ERR {exc}")
                    return
            with RAW.open("a") as f:
                f.write(json.dumps({"url": r["linkedin_url"], "search": r, **res}, ensure_ascii=False) + "\n")

        await asyncio.gather(*(one(r) for r in todo))
    if stop.is_set():
        print("Serper credits ran out - re-run after topping up; finished rows are kept.")
    return not stop.is_set()


def analyze(d: dict) -> dict:
    s, hit = d["search"], d.get("hit") or {}
    sub = hit.get("subtitle") or ""
    parts = [p.strip() for p in sub.split("·")]
    loc = parts[0] if parts and re.search(r"india|,|gurgaon|gurugram|delhi|noida|bengaluru|bangalore|mumbai|pune|hyderabad|chennai|kolkata", parts[0], re.I) else ""
    title = parts[1] if len(parts) > 1 else s["headline"]
    company = parts[2] if len(parts) > 2 else ""
    snip = hit.get("snippet") or ""
    edu = ""
    m = re.search(r"Education\.?\s*(.{0,220})", snip)
    if m:
        edu = m.group(1)
    college = college_of(edu) if edu else None
    years = [int(y) for y in re.findall(r"\b(20[0-2]\d)\b", edu)]
    ug_end = max(years) if years and not NON_UG.search(edu) else None
    yoe = round(NOW_Y - ug_end, 1) if ug_end else s.get("est_years_exp")

    status, reasons = "verified", []
    if not hit:
        status, reasons = "not found", ["Google returned no result for this profile"]
    else:
        if edu and not college:
            status = "reject"; reasons.append(f"education not tier-1: {edu[:60]}")
        elif not edu:
            status = "partial"; reasons.append("education not in Google snippet (search-time college only)")
        if yoe is not None and not (1.5 <= yoe <= 7.5):
            status = "reject"; reasons.append(f"~{yoe} yrs since graduation")
        elif yoe is None:
            reasons.append("YOE unknown")
        if status == "verified" and (not ROLE_OK.search(title) or ROLE_BAD.search(title) or re.search(r"contributor|associate$", title, re.I)):
            status = "partial"; reasons.append(f"current title not clearly engineering: {title}")
        if ug_end and NON_UG.search(edu):
            reasons.append("postgrad education shown; YOE from snippet")

    text = f"{s['headline']} {s['snippet']} {title} {company} {snip}".lower()
    hits = [lbl for lbl, rx, _ in SIGNALS if re.search(rx, text)]
    score = 40 + sum(p for lbl, _, p in SIGNALS if lbl in hits)
    if re.search(r"gurgaon|gurugram", loc, re.I):
        score += 20
    elif NCR.search(loc):
        score += 12
    elif loc:
        reasons.append("outside NCR - would need to relocate")
    if yoe and 3 <= yoe <= 6:
        score += 6
    if PRODUCT_LED.search(company):
        score += 8
    if SERVICES.search(company):
        score -= 15
    return {
        "status": status, "score": score, "name": s["name"], "linkedin": d["url"],
        "location": loc, "current_title": title, "current_company": company,
        "college": college or (s["college"] + " (search)" if s.get("college") else ""),
        "education": edu, "grad_year": ug_end, "est_yoe": yoe, "signals": ", ".join(hits),
        "notes": "; ".join(reasons), "snippet": s["snippet"],
    }


def rank() -> None:
    seen, rows = set(), []
    for d in map(json.loads, filter(str.strip, RAW.read_text().splitlines())):
        if d["url"] not in seen:
            seen.add(d["url"]); rows.append(analyze(d))
    order = {"verified": 0, "partial": 1, "not found": 2, "reject": 3}
    rows.sort(key=lambda r: (order[r["status"]], -r["score"]))
    from collections import Counter
    print("status:", dict(Counter(r["status"] for r in rows)),
          "| in Gurgaon:", sum(bool(re.search("gurgaon|gurugram", r["location"], re.I)) for r in rows),
          "| in NCR:", sum(bool(NCR.search(r["location"])) for r in rows))
    out = ROOT / "candidates/handypanda_verified.xlsx"
    out.with_suffix(".json").write_text(json.dumps(rows, indent=2, ensure_ascii=False))
    from openpyxl import Workbook
    from openpyxl.styles import Font

    cols = ["status", "score", "name", "linkedin", "location", "current_title", "current_company", "college",
            "grad_year", "est_yoe", "signals", "notes", "education", "snippet"]
    wb = Workbook(); ws = wb.active; ws.title = "Shortlist"
    ws.append([c.replace("_", " ").title() for c in cols])
    for c in ws[1]:
        c.font = Font(bold=True)
    for r in rows:
        ws.append([r[c] for c in cols]); ws.cell(row=ws.max_row, column=4).hyperlink = r["linkedin"]
    for col, w in zip("ABCDEFGHIJKLMN", [10, 7, 24, 42, 28, 32, 22, 30, 9, 8, 40, 45, 60, 80]):
        ws.column_dimensions[col].width = w
    ws.freeze_panes = "D2"; ws.auto_filter.ref = ws.dimensions
    wb.save(out)
    print(f"wrote {out}")
    for i, r in enumerate([r for r in rows if r["status"] in ("verified", "partial")][:20], 1):
        print(f"{i:2} {r['score']:3} {r['status'][:4]} {r['est_yoe']} | {r['name']} | {r['current_title'][:35]} @ {r['current_company'][:20]} | {r['location'][:25]} | {r['college'][:30]}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--top", type=int, default=100)
    ap.add_argument("--rank-only", action="store_true")
    ap.add_argument("--pool", default="candidates/handypanda_tier1_pool.json")
    ap.add_argument("--until", type=int, default=0, help="stop once this many are verified")
    a = ap.parse_args()
    if not a.rank_only:
        asyncio.run(fetch(a.top, a.pool, a.until))
    rank()
