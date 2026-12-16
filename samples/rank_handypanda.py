#!/usr/bin/env python3
"""Verify + rank enriched HandyPanda candidates (candidates/handypanda_enriched.jsonl).

Hard filters (from scraped profile data, not search snippets):
  - an education entry at a tier-1 college (same list as search_handypanda_google.py)
  - 2-7.5 yrs full-time experience (earliest non-internship start -> now)
  - current role is an engineering role (not frontend-only/QA/data/non-eng/management)
  - based in India
Scoring = JD fit: Gurgaon/NCR, founding/0->1, backend depth, TS stack, AWS, LLM, consumer.
"""
import argparse
import json
import re
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from rank_tier1_enriched import PRODUCT_LED, SERVICES, parse_start  # noqa: E402
from search_handypanda_google import college_of  # noqa: E402

NOW = date.today()
ROOT = Path(__file__).resolve().parent.parent

ROLE_OK = re.compile(r"engineer|developer|\bsde\b|\bswe\b|\bmts\b|member of technical staff|full[\s\-]?stack|back[\s\-]?end|founding|tech lead|cto|co-?founder", re.I)
ROLE_BAD = re.compile(
    r"front[\s\-]?end|\bui\b|\bux\b|\bqa\b|quality|\btest|sdet|data (scientist|analyst)|analyst|research|support|consultant|"
    r"embedded|hardware|vlsi|salesforce|sap\b|manager|director|\bvp\b|vice president|head of|principal|intern|trainee|"
    r"teacher|professor|recruit|sales|marketing", re.I)
NCR = re.compile(r"gurgaon|gurugram|delhi|noida|ncr|faridabad|ghaziabad", re.I)

SIGNALS = [  # (label, regex, points) applied to the whole profile text
    ("founding", r"founding (engineer|team|member)|first (engineer|hire)|early (engineer|employee)|employee #?\d\b", 15),
    ("0to1", r"0\s?(to|->|-)\s?1|zero to one|from scratch|greenfield|built .{0,30}ground up", 10),
    ("ex_founder", r"\b(co-?founder|founder)\b", 6),
    ("backend", r"back[\s\-]?end|distributed|microservice|scalab|system design|high[\s\-]throughput|latency", 8),
    ("typescript", r"typescript", 8),
    ("node", r"node\.?js|nestjs|express", 4),
    ("next_react", r"next\.?js|\breact\b", 4),
    ("react_native", r"react native|\bexpo\b", 6),
    ("trpc_prisma", r"\btrpc\b|prisma", 10),
    ("postgres", r"postgres|neon\b", 5),
    ("aws", r"\baws\b|amazon web services|\bec2\b|\becs\b|\beks\b|lambda|terraform|kubernetes|cloudformation", 8),
    ("migration", r"migrat(ed|ion|ing).{0,40}(aws|cloud|gcp|azure|infra|kubernetes|serverless)|(aws|cloud|infra).{0,30}migrat", 12),
    ("llm", r"\bllm|generative ai|genai|openai|\bgpt|ai agents?|langchain|rag\b", 6),
    ("whatsapp", r"whatsapp", 6),
    ("consumer", r"consumer|\bb2c\b|marketplace|d2c|home services|million users|\d+\s?m\+? users|lakh users", 10),
    ("ai_tools", r"cursor|copilot|claude code|ai[\s\-]assisted", 3),
]


def analyze(d: dict):
    tier = deg = None
    for e in d.get("educations", []):
        inst = e.get("institution_name") or ""
        if college_of(inst):
            tier, deg = inst, e.get("degree") or ""
            break
    if not tier:
        return None, "not tier-1 (education)"
    exps = d.get("experiences", [])
    ft = [e for e in exps if not re.search(r"intern|trainee|apprentice|teaching assistant",
                                           f"{e.get('position_title') or ''} {e.get('employment_type') or ''}", re.I)]
    starts = [s for s in (parse_start(e.get("from_date")) for e in ft) if s]
    if not starts:
        return None, "no dated full-time experience"
    yoe = round((NOW - min(starts)).days / 365.25, 1)
    if not (2.0 <= yoe <= 7.5):
        return None, "yoe out of 2-7"
    cur = ft[0]
    title = cur.get("position_title") or ""
    if not title or ROLE_BAD.search(title) or not ROLE_OK.search(title):
        return None, "role not eng"
    loc = d.get("location") or ""
    if loc and "india" not in loc.lower() and not NCR.search(loc) and not re.search(r"bengaluru|bangalore|mumbai|pune|hyderabad|chennai", loc, re.I):
        return None, "non-India"

    company = cur.get("institution_name") or ""
    text = " ".join(f"{e.get('institution_name') or ''} {e.get('position_title') or ''} {e.get('description') or ''}" for e in exps)
    text = f"{text} {d.get('about') or ''} {d['search'].get('headline', '')}".lower()
    hits = [lbl for lbl, rx, _ in SIGNALS if re.search(rx, text)]
    score = 40 + sum(p for lbl, _, p in SIGNALS if lbl in hits)
    if re.search(r"gurgaon|gurugram", loc, re.I):
        score += 20
    elif NCR.search(loc):
        score += 12
    if 3 <= yoe <= 6:
        score += 6
    if PRODUCT_LED.search(company):
        score += 8
    if SERVICES.search(company):
        score -= 15
    return {
        "name": d.get("name"),
        "linkedin": d["url"],
        "current_title": title,
        "current_company": company,
        "location": loc,
        "college": tier,
        "degree": deg,
        "yoe": yoe,
        "score": score,
        "signals": ", ".join(hits),
        "history": " > ".join(f"{e.get('position_title')} @ {e.get('institution_name')}" for e in ft[:4]),
    }, None


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", default="candidates/handypanda_enriched.jsonl")
    ap.add_argument("--output", default="candidates/handypanda_verified.xlsx")
    a = ap.parse_args()
    rows, drops, seen = [], {}, set()
    for line in (ROOT / a.input).read_text().splitlines():
        d = json.loads(line)
        if d["url"] in seen:
            continue
        seen.add(d["url"])
        if "error" in d:
            drops["scrape error"] = drops.get("scrape error", 0) + 1
            continue
        r, why = analyze(d)
        if r:
            rows.append(r)
        else:
            drops[why] = drops.get(why, 0) + 1
    rows.sort(key=lambda r: -r["score"])
    print(f"verified: {len(rows)} | dropped: {drops}")

    out = ROOT / a.output
    out.with_suffix(".json").write_text(json.dumps(rows, indent=2, ensure_ascii=False))
    from openpyxl import Workbook
    from openpyxl.styles import Font

    cols = ["name", "linkedin", "current_title", "current_company", "location", "college", "degree", "yoe", "score", "signals", "history"]
    wb = Workbook()
    ws = wb.active
    ws.title = "Verified"
    ws.append([c.replace("_", " ").title() for c in cols])
    for c in ws[1]:
        c.font = Font(bold=True)
    for r in rows:
        ws.append([r[c] for c in cols])
        ws.cell(row=ws.max_row, column=2).hyperlink = r["linkedin"]
    for col, w in zip("ABCDEFGHIJK", [24, 45, 35, 25, 25, 40, 25, 6, 7, 45, 90]):
        ws.column_dimensions[col].width = w
    ws.freeze_panes = "A2"
    wb.save(out)
    for i, r in enumerate(rows[:25], 1):
        print(i, r["score"], r["yoe"], r["name"], "|", r["current_title"], "@", r["current_company"], "|", r["location"], "|", r["college"])


if __name__ == "__main__":
    main()
