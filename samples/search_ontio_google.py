#!/usr/bin/env python3
"""Ontio AI — Senior AI Engineer (Applied AI) — Google X-ray sweep (via Serper), tier-1 colleges only.

Replicates search_handypanda_google.py. JD: Pune (hybrid), ~6 YOE with 2+ yrs hands-on AI,
agentic systems beyond chatbots, knowledge graphs / graph-based retrieval (Neo4j), open-weight
model fine-tuning (nice to have), customer-first product builder, mentors juniors.

Queries use the user's notation: "a" OR "b" AND "c" OR "d" ... -excludes site:in.linkedin.com/in/

Usage:
    venv/bin/python samples/search_ontio_google.py --dry-run
    venv/bin/python samples/search_ontio_google.py --limit 500 --pages 3
    venv/bin/python samples/search_ontio_google.py --geos 0 --merge   # Pune only, merge into previous run
"""

from __future__ import annotations

import argparse
import asyncio
import itertools
import json
import re
from pathlib import Path

import sys

sys.path.insert(0, str(Path(__file__).parent))
from rank_tier1_enriched import PRODUCT_LED, SERVICES  # noqa: E402

from linkedin_scraper.sourcing.serp_client import SerperClient  # noqa: E402

SITE = "site:in.linkedin.com/in/"
EXCLUDE = '-intitle:"profiles" -inurl:"dir/" -intern -student -recruiter'

# The user's seed query, run first and verbatim (stray space in "dir/ " removed).
SEED = (
    '"AI Engineer" "Pune" AND "agentic ai" OR "ai agents" '
    'AND "knowledge graphs" OR "graph-based retrieval" -intitle:"profiles" -inurl:"dir/" ' + SITE
)

# Recruiter-style title variants for the JD (searched instead of fanning out over cities).
ROLES = [
    '"AI Engineer" OR "Applied AI Engineer" OR "Senior AI Engineer"',
    '"GenAI Engineer" OR "Generative AI Engineer"',
    '"LLM Engineer" OR "Agentic AI Engineer" OR "AI Agent Developer"',
    '"Machine Learning Engineer" OR "ML Engineer" OR "AI/ML Engineer"',
    '"NLP Engineer" OR "Applied Scientist" OR "Research Engineer"',
    '"Data Scientist"',
    '"Founding Engineer" OR "Founding AI Engineer" OR "AI Software Engineer"',
]

# Pune (the office) first, then the same titles India-wide (no city) for relocation candidates.
GEOS = ['"Pune" AND', "AND"]

# JD broken into fields; one theme per query keeps queries narrow so Google returns different people.
FACETS = {
    "agentic": '"agentic ai" OR "ai agents" OR "multi-agent"',
    "knowledge_graph": '"knowledge graph" OR "neo4j" OR "graphrag"',
    "llm": '"llm" OR "rag" OR "fine-tuning"',
}

# Tier-1 set used for this search. Query strings stay short (Google caps ~32 words).
COLLEGE_QUERY = {
    "IIT": '"IIT Bombay" OR "IIT Delhi" OR "IIT Madras" OR "IIT Kanpur" OR "IIT Kharagpur"',
    "IIT_long": '"Indian Institute of Technology"',
    "BITS": '"BITS Pilani" OR "Birla Institute of Technology and Science"',
    "IIIT": '"IIIT Hyderabad" OR "IIIT Delhi" OR "IIIT Bangalore"',
    "NIT": '"NIT Trichy" OR "NIT Warangal" OR "NIT Surathkal" OR "VNIT"',
    "DTU_NSUT": '"Delhi Technological University" OR "DTU" OR "NSUT"',
    "IISc": '"IISc" OR "Indian Institute of Science"',
}

IIT_CAMPUS = r"(delhi|bombay|mumbai|kanpur|madras|chennai|kharagpur|kgp|roorkee|guwahati|bhu|varanasi|hyderabad|indore|\(?ism\)?|dhanbad|ropar|gandhinagar|mandi|patna|bhubaneswar|jodhpur)"
COLLEGE_PATTERNS = {
    # (case-sensitive abbreviation regex, case-insensitive long-form regex)
    "IIT": (rf"\bIIT[\s,\-\(]*(?i:{IIT_CAMPUS})\b|\bIIT[\s-]?(KGP|BHU|ISM)\b", rf"indian institute of technology[\s,\-\(]*{IIT_CAMPUS}"),
    "BITS Pilani": (r"\bBITS[\s,\-]*(Pilani|Goa|Hyderabad)\b", r"birla institute of technology (and|&) science"),
    "IIIT": (r"\bIIIT[\s\-]?(H|D|B|Hyderabad|Delhi|Bangalore|Bengaluru)\b|\bIIITD\b|\bIIITB\b", r"international institute of information technology|indraprastha institute of information technology"),
    "NIT": (r"\bNIT[\s,\-]*(Trichy|Tiruchirappalli|Warangal|Surathkal|Karnataka|Calicut|Kurukshetra|Rourkela|Allahabad|MNNIT|Nagpur)\b|\bMNNIT\b|\bNITK\b|\bVNIT\b", r"national institute of technology[\s,\-]*(tiruchirappalli|trichy|warangal|karnataka|surathkal|calicut|kurukshetra|rourkela|nagpur)|visvesvaraya national institute"),
    "DTU": (r"\bDTU\b|\bDCE\b", r"delhi technological university|delhi college of engineering"),
    "NSUT": (r"\bNSIT\b|\bNSUT\b", r"netaji subhas"),
    "IISc": (r"\bIISc\b", r"indian institute of science\b(?! education)"),
}

TOO_SENIOR = re.compile(r"\b(vp|vice president|director|head of|chief|cto|ceo|engineering manager)\b", re.I)
NON_ENG = re.compile(r"\b(recruiter|talent|hr\b|sales|marketing|designer|product manager|data analyst|qa\b|tester|intern|student)\b", re.I)
SOFTWARE = re.compile(r"engineer|developer|scientist|\bsde\b|founding|software|research", re.I)
AI_TEXT = re.compile(r"\bai\b|\bml\b|machine learning|\bllm|genai|generative|agent|\brag\b|nlp|deep learning|langchain|langgraph|neo4j|knowledge graph", re.I)
YEAR_TAG = re.compile(r"(?:class of|batch of|['’])\s?(\d{2}|20\d{2})\b|\b(20[12]\d)\s*[-–]\s*(20[12]\d)\b")

SIGNALS = [
    # (label, regex, points)
    ("pune", r"\bpune\b", 15),
    ("mumbai", r"mumbai|thane", 4),
    ("agentic", r"agentic|ai agents?|multi[\s\-]?agent|autonomous agent", 15),
    ("agent_frameworks", r"langgraph|crewai|autogen|tool[\s\-]calling|function calling|\bmcp\b|langchain|llamaindex", 8),
    ("knowledge_graph", r"knowledge graph|graph[\s\-]?rag|graph-based retrieval|neo4j|ontolog|cypher|graph database", 15),
    ("rag", r"\brag\b|retrieval|vector (db|database|search)|embeddings?|pinecone|weaviate|qdrant", 6),
    ("fine_tuning", r"fine[\s\-]?tun|\blora\b|qlora|peft|rlhf|\bdpo\b|post[\s\-]?training|open[\s\-]?weight|llama|mistral|qwen|vllm|hugging ?face", 12),
    ("applied_ai", r"applied ai|ai engineer|genai|generative ai|\bllms?\b", 8),
    ("hitl", r"human[\s\-]in[\s\-]the[\s\-]loop|guardrails|evals?\b|soc ?2", 4),
    ("product_0to1", r"founding|0\s?(to|->|-)\s?1|from scratch|startup|end[\s\-]to[\s\-]end|shipped", 6),
    ("customer", r"customer|user[\s\-]facing|product", 3),
    ("builder", r"open[\s\-]?source|hackathon|research|publication|paper|kaggle", 6),
    ("mentoring", r"mentor|led a team|team lead", 3),
    ("enterprise_data", r"decision intelligence|enterprise|data platform|analytics|pharma|insurance|fleet", 3),
]


# A college name next to these words is a course/event, not a degree ("IIT Kanpur hackathon").
NOT_DEGREE = re.compile(r"hackathon|certificat|course|program|programme|cohort|bootcamp|workshop|e&ict|\bcce\b|"
                        r"summit|challenge|competition|fellowship|online degree|\bbs\b|diploma|nptel|incubat|certified|executive|wilp|work integrated|post graduate programme", re.I)


def college_of(text: str) -> str | None:
    for name, (abbr, long_) in COLLEGE_PATTERNS.items():
        for m in [*re.finditer(abbr, text), *re.finditer(long_, text, re.I)]:
            if not NOT_DEGREE.search(text[max(0, m.start() - 45): m.end() + 45]):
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
    for gi, geo in enumerate(GEOS):
        if geos is not None and gi not in geos:
            continue
        for ri, role in enumerate(ROLES):
            for fname, facet in FACETS.items():
                if (facets and fname not in facets) or (gi == 1 and fname == "llm"):  # India-wide: strongest themes only
                    continue
                for cname, cq in COLLEGE_QUERY.items():
                    qs.append((f"r{ri}|{fname}|{cname}|{'Pune' if gi == 0 else 'India'}",
                               f"{role} {geo} {facet} AND {cq} {EXCLUDE} {SITE}"))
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

    rank_and_save(found, limit, out, merge)


def load_browser_export(path: Path) -> dict[str, dict]:
    """Profiles collected by running the same queries in the user's own Chrome (Claude in Chrome).

    Export shape: {"profiles": {slug: {"title", "text", "tags": [...]}}, ...}; `text` is the whole
    Google result block (title, "Location · Title · Company" subtitle, snippet).
    """
    data = json.loads(path.read_text())
    found = {}
    for slug, p in data["profiles"].items():
        name = re.split(r"\s[-–|]\s", p["title"])[0].strip()
        snippet = p["text"].replace("Web results", " ").replace(p["title"], " ", 1)
        snippet = re.sub(rf"(?:{re.escape(name)})?\s*[\d.,]+K?\+? (?:followers|connections)", " ", snippet)
        snippet = re.sub(rf"LinkedIn\s*·\s*{re.escape(name)}", " ", snippet)
        snippet = re.sub(r"^(\s*LinkedIn\s*·)+", " ", re.sub(r"\s+", " ", snippet)).strip(" ·")
        loc = company = cur_title = ""
        parts = [x.strip() for x in snippet.split("·")]
        if len(parts) >= 3 and re.search(r"india|area|maharashtra|karnataka|telangana|haryana|delhi|pune|mumbai|bengaluru|hyderabad", parts[0], re.I):
            loc, cur_title = parts[0], parts[1]
            rest = "·".join(parts[2:])
            headline = re.split(r"\s[-–|]\s", p["title"], maxsplit=1)[-1][:12]
            cut = rest.find(headline) if headline and p["title"] != name else -1
            company = (rest[:cut] if cut > 0 else rest[:40]).strip()
        found[f"https://www.linkedin.com/in/{slug}"] = {"title": p["title"], "snippet": snippet, "queries": set(p["tags"]),
                                                        "location": loc, "company": company, "current_title": cur_title}
    return found


def rank_and_save(found: dict[str, dict], limit: int, out: Path, merge: bool) -> None:
    print(f"raw unique profiles: {len(found)}")

    verified, unverified = [], []
    stats = {"senior": 0, "non_eng": 0, "yoe_out_of_range": 0}
    for url, d in found.items():
        title = d["title"]
        parts = re.split(r"\s[-–|]\s", title)
        name = parts[0].strip()
        headline = " - ".join(parts[1:]).replace("LinkedIn", "").strip(" -")
        text = f"{title} {d['snippet']}"
        if TOO_SENIOR.search(f"{headline} | {d.get('current_title', '')}"):
            stats["senior"] += 1
            continue
        if NON_ENG.search(headline) or not SOFTWARE.search(text):
            stats["non_eng"] += 1
            continue
        if not AI_TEXT.search(text):
            stats["not_ai"] = stats.get("not_ai", 0) + 1
            continue
        yoe = est_yoe(text)
        if yoe is not None and not (4 <= yoe <= 10):  # JD asks ~6 YOE; slack for grad-year rounding
            stats["yoe_out_of_range"] += 1
            continue

        low = text.lower()
        hits = [lbl for lbl, rx, _ in SIGNALS if re.search(rx, low)]
        score = sum(pts for lbl, rx, pts in SIGNALS if lbl in hits)
        score += 3 * (len(d["queries"]) - 1)  # surfaced by several independent queries
        company = d.get("company", "")
        if SERVICES.search(company or headline):
            score -= 12
        elif PRODUCT_LED.search(company or headline):
            score += 6
        row = {
            "name": name,
            "linkedin_url": url,
            "headline": headline,
            "location": d.get("location", ""),
            "company": d.get("company", ""),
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

    cols = ["name", "linkedin_url", "headline", "location", "company", "college", "est_years_exp", "fit_score", "signals",
            "found_by", "snippet"]
    widths = [26, 48, 55, 28, 24, 12, 10, 9, 45, 35, 90]
    wb = Workbook()
    wb.remove(wb.active)
    for title, rows in sheets.items():
        ws = wb.create_sheet(title)
        ws.append([c.replace("_", " ").title() for c in cols])
        for c in ws[1]:
            c.font = Font(bold=True)
        for r in rows:
            ws.append([r.get(c, "") for c in cols])
            ws.cell(row=ws.max_row, column=2).hyperlink = r["linkedin_url"]
        for i, w in enumerate(widths):
            ws.column_dimensions[chr(65 + i)].width = w
        ws.freeze_panes = "A2"
    wb.save(path)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=500)
    ap.add_argument("--pages", type=int, default=2)
    ap.add_argument("--output", default="candidates/ontio_tier1.xlsx")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--facets", nargs="*", choices=list(FACETS), help="only these JD facets")
    ap.add_argument("--geos", nargs="*", type=int, help="geo indexes: 0=Pune, 1=India-wide (no city)")
    ap.add_argument("--no-seed", action="store_true")
    ap.add_argument("--start-page", type=int, default=1, help="first Google results page to fetch")
    ap.add_argument("--merge", action="store_true", help="merge into existing output files")
    ap.add_argument("--from-browser", help="rank a JSON export of the same queries run in the user's Chrome instead of Serper")
    a = ap.parse_args()
    if a.from_browser:
        rank_and_save(load_browser_export(Path(a.from_browser)), a.limit, Path(a.output), a.merge)
        raise SystemExit
    qs = build_queries(a.facets, a.geos, not a.no_seed)
    asyncio.run(run(a.limit, a.pages, Path(a.output), a.dry_run, qs, a.merge, a.start_page))
