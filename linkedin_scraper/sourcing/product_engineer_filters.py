"""Pure (no network) filters for the tier-1 Product Engineer sourcing run.

Used by samples/search_product_engineer_tier1.py. Kept separate from the
script so the matching rules - which have real pitfalls (NIIT vs NIT, BIT
Mesra vs BITS, IISER vs IISc, IIT Madras' online BS, upGrad/IIIT-B diplomas) -
are unit-testable.

Input shape is the raw text LinkedIn renders, not the structured Experience
model: grouped company cards on the main profile page only expose the latest
role, so experience is parsed from the details/experience page's per-item
text lines, which list every role with its own dates and employment type.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

# ---------------------------------------------------------------------------
# Colleges
# ---------------------------------------------------------------------------

# (group label, patterns). Abbreviation patterns are case-sensitive on
# purpose ("bits" / "nit" as ordinary words must not match); full names are
# case-insensitive.
_COLLEGE_PATTERNS: List[Tuple[str, List[re.Pattern]]] = [
    (
        "IIIT",
        [
            re.compile(r"\bIIIT"),
            re.compile(
                r"\b(Indian|International|Indraprastha) Institute of Information Technology",
                re.I,
            ),
        ],
    ),
    (
        "IIT",
        [
            re.compile(r"\bIIT\b"),
            re.compile(r"\bIIT(B|D|M|K|KGP|R|G|H|BHU)\b"),
            re.compile(r"\bIndian Institute of Technology\b", re.I),
        ],
    ),
    (
        "NIT",
        [
            re.compile(r"\bNITK?\b"),
            re.compile(r"\bNational Institute of Technology\b", re.I),
        ],
    ),
    (
        "DTU",
        [
            re.compile(r"\bDTU\b"),
            re.compile(r"\bDelhi Technological University\b", re.I),
            re.compile(r"\bDelhi College of Engineering\b", re.I),
        ],
    ),
    (
        "NSIT/NSUT",
        [
            re.compile(r"\bNS[IU]T\b"),
            re.compile(r"\bNetaji Subhas (Institute|University) of Technology\b", re.I),
        ],
    ),
    (
        "BITS",
        [
            re.compile(r"\bBITS\b"),
            re.compile(r"\bBirla Institute of Technology\s*(and|&)\s*Science\b", re.I),
        ],
    ),
    (
        "IISc",
        [
            re.compile(r"\bIISc\b", re.I),
            re.compile(r"\bIndian Institute of Science\b(?!\s+Education)", re.I),
        ],
    ),
]

# Non-degree programmes that carry a tier-1 brand (online degrees,
# certificates, ed-tech partnered diplomas). These are not tier-1 admissions.
_NON_DEGREE_RE = re.compile(
    r"\b(online|certificat\w*|diploma|pg program\w*|post graduate program\w*|"
    r"executive|upgrad|great learning|simplilearn|coursera|nptel|e&ict|"
    r"talentsprint|imarticus|emeritus|jaro|foundation level|"
    r"bs in data science|bsc in programming|data science and applications|"
    r"course|bootcamp|summer school|workshop|winter school)\b",
    re.I,
)


@dataclass
class CollegeMatch:
    group: str
    institution: str
    degree: Optional[str]
    end_year: Optional[int]


def match_college(institution: Optional[str], degree: Optional[str] = None) -> Optional[str]:
    """Return the tier-1 group label for an education entry, or None."""
    if not institution:
        return None
    if _NON_DEGREE_RE.search(institution) or (degree and _NON_DEGREE_RE.search(degree)):
        return None
    for label, patterns in _COLLEGE_PATTERNS:
        if any(p.search(institution) for p in patterns):
            return label
    return None


_YEAR_RE = re.compile(r"\b(19|20)\d{2}\b")


def _last_year(text: Optional[str]) -> Optional[int]:
    if not text:
        return None
    years = [int(m.group(0)) for m in _YEAR_RE.finditer(text)]
    return max(years) if years else None


def find_tier1_education(educations: Iterable[Dict]) -> List[CollegeMatch]:
    matches = []
    for edu in educations:
        group = match_college(edu.get("institution_name"), edu.get("degree"))
        if group:
            matches.append(
                CollegeMatch(
                    group=group,
                    institution=edu.get("institution_name") or "",
                    degree=edu.get("degree"),
                    end_year=_last_year(edu.get("to_date")) or _last_year(edu.get("from_date")),
                )
            )
    return matches


def graduation_year(educations: Iterable[Dict]) -> Optional[int]:
    """Earliest education end year (≈ first degree), used to drop college-era jobs."""
    years = [
        y
        for edu in educations
        if (y := _last_year(edu.get("to_date")) or None) is not None
    ]
    return min(years) if years else None


# ---------------------------------------------------------------------------
# Experience parsing (details/experience item lines)
# ---------------------------------------------------------------------------

_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], start=1
)}
_DATE_TOKEN = r"(?:[A-Za-z]{3,9}\.?\s+\d{4}|\d{4})"
_DATE_RANGE_RE = re.compile(
    rf"^\s*({_DATE_TOKEN})\s*[-–—]\s*({_DATE_TOKEN}|Present)\b", re.I
)
EMPLOYMENT_TYPES = {
    "full-time", "part-time", "contract", "freelance", "internship", "seasonal",
    "self-employed", "apprenticeship", "trainee",
}
_NON_FULLTIME_TYPES = {"part-time", "freelance", "internship", "seasonal", "self-employed", "apprenticeship", "trainee"}
_INTERN_TITLE_RE = re.compile(r"\b(intern|internship|trainee|apprentice)\b", re.I)
TITLE_RE = re.compile(r"\bproduct\s+(engineer|developer)\b", re.I)


@dataclass
class Role:
    title: str
    company: str
    employment_type: Optional[str]
    start: Tuple[int, int]
    end: Tuple[int, int]
    date_text: str

    @property
    def is_full_time(self) -> bool:
        if self.employment_type and self.employment_type.lower() in _NON_FULLTIME_TYPES:
            return False
        return not _INTERN_TITLE_RE.search(self.title)

    @property
    def is_current(self) -> bool:
        return "present" in self.date_text.lower()


def _parse_date(token: str, is_end: bool, today: date) -> Optional[Tuple[int, int]]:
    token = token.strip().rstrip(".")
    if token.lower() == "present":
        return (today.year, today.month)
    parts = token.split()
    if len(parts) == 1 and parts[0].isdigit():
        return (int(parts[0]), 12 if is_end else 1)
    if len(parts) == 2 and parts[1].isdigit():
        month = _MONTHS.get(parts[0][:3].lower())
        if month:
            return (int(parts[1]), month)
    return None


def _dedupe_lines(lines: Sequence[str]) -> List[str]:
    out: List[str] = []
    for line in lines:
        line = line.strip()
        if line and (not out or out[-1] != line):
            out.append(line)
    return out


def _employment_type_of(line: str) -> Optional[str]:
    first = line.split("·")[0].strip().lower()
    return first if first in EMPLOYMENT_TYPES else None


def _is_meta_line(line: str) -> bool:
    """Employment-type / duration lines that sit between a title and its dates."""
    if _employment_type_of(line):
        return True
    return bool(re.fullmatch(r"(\d+\s*(yrs?|mos?)\s*)+", line.strip(), re.I))


def parse_experience_item(lines: Sequence[str], today: Optional[date] = None) -> List[Role]:
    """Parse one details/experience card (single role or grouped company) into roles."""
    today = today or date.today()
    lines = _dedupe_lines(lines)
    date_idx = [i for i, l in enumerate(lines) if _DATE_RANGE_RE.match(l)]
    if not date_idx:
        return []

    roles: List[Role] = []
    grouped = date_idx[0] > 2 or (
        len(lines) > 1 and _is_meta_line(lines[1]) and date_idx[0] != 1
    )
    if not grouped:
        title = lines[0]
        company_line = lines[1] if date_idx[0] >= 2 else ""
        company = company_line.split("·")[0].strip()
        emp = None
        if "·" in company_line:
            emp = _employment_type_of(company_line.split("·", 1)[1])
        per_role = [(title, company, emp, date_idx[0])]
    else:
        company = lines[0]
        group_emp = _employment_type_of(lines[1]) if len(lines) > 1 else None
        per_role = []
        prev_end = 1
        for i in date_idx:
            title, emp = "", None
            for j in range(i - 1, prev_end, -1):
                if _employment_type_of(lines[j]) and emp is None:
                    emp = _employment_type_of(lines[j])
                if not _is_meta_line(lines[j]) and not _DATE_RANGE_RE.match(lines[j]):
                    title = lines[j]
                    break
            per_role.append((title, company, emp or group_emp, i))
            prev_end = i

    for title, comp, emp, i in per_role:
        m = _DATE_RANGE_RE.match(lines[i])
        start = _parse_date(m.group(1), False, today)
        end = _parse_date(m.group(2), True, today)
        if not start or not end:
            continue
        if end > (today.year, today.month):
            end = (today.year, today.month)
        roles.append(Role(title=title, company=comp, employment_type=emp, start=start, end=end, date_text=lines[i]))
    return roles


def parse_experience_items(items: Iterable[Sequence[str]], today: Optional[date] = None) -> List[Role]:
    roles: List[Role] = []
    for item in items:
        roles.extend(parse_experience_item(item, today))
    return roles


def _month_index(ym: Tuple[int, int]) -> int:
    return ym[0] * 12 + (ym[1] - 1)


def full_time_months(roles: Iterable[Role], grad_year: Optional[int] = None) -> int:
    """Total full-time months, overlaps merged, college-era work clipped to after June of grad year."""
    cutoff = _month_index((grad_year, 6)) if grad_year else None
    intervals = []
    for role in roles:
        if not role.is_full_time:
            continue
        s, e = _month_index(role.start), _month_index(role.end)
        if cutoff is not None:
            s = max(s, cutoff)
        if e >= s:
            intervals.append((s, e))
    intervals.sort()
    total, cur_s, cur_e = 0, None, None
    for s, e in intervals:
        if cur_e is None or s > cur_e + 1:
            if cur_e is not None:
                total += cur_e - cur_s + 1
            cur_s, cur_e = s, e
        else:
            cur_e = max(cur_e, e)
    if cur_e is not None:
        total += cur_e - cur_s + 1
    return total


def title_roles(roles: Iterable[Role]) -> List[Role]:
    """Full-time (non-intern) roles whose title is a Product Engineer/Developer variant."""
    return [r for r in roles if TITLE_RE.search(r.title) and r.is_full_time]


# ---------------------------------------------------------------------------
# Location + ranking signals
# ---------------------------------------------------------------------------

_BLR_RE = re.compile(r"\b(bengaluru|bangalore)\b", re.I)


def is_bangalore(*texts: Optional[str]) -> bool:
    return any(t and _BLR_RE.search(t) for t in texts)


_GSOC_RE = re.compile(r"\b(google summer of code|gsoc)\b", re.I)
_OSS_RE = re.compile(
    r"\b(open[\s-]?source|maintainer|hacktoberfest|lfx|linux foundation|"
    r"mlh fellow\w*|outreachy|summer of bitcoin|apache software foundation|"
    r"cncf|contributor to)\b",
    re.I,
)


@dataclass
class Signals:
    gsoc: bool = False
    open_source: bool = False
    evidence: List[str] = field(default_factory=list)


def oss_signals(texts: Iterable[Optional[str]]) -> Signals:
    sig = Signals()
    for text in texts:
        if not text:
            continue
        for regex, attr in ((_GSOC_RE, "gsoc"), (_OSS_RE, "open_source")):
            m = regex.search(text)
            if m:
                setattr(sig, attr, True)
                start = max(0, m.start() - 40)
                snippet = " ".join(text[start : m.end() + 40].split())
                if snippet not in sig.evidence:
                    sig.evidence.append(snippet)
    return sig


# ---------------------------------------------------------------------------
# Startup heuristic fallback (used when the LLM classification fails)
# ---------------------------------------------------------------------------

LARGE_COMPANY_BLOCKLIST = {
    "google", "microsoft", "amazon", "aws", "meta", "facebook", "apple", "netflix",
    "oracle", "ibm", "intel", "cisco", "adobe", "salesforce", "sap", "vmware",
    "tcs", "tata consultancy services", "infosys", "wipro", "hcl", "hcltech",
    "tech mahindra", "accenture", "capgemini", "cognizant", "deloitte", "ey",
    "kpmg", "pwc", "goldman sachs", "jpmorgan", "jp morgan", "morgan stanley",
    "walmart", "walmart global tech", "flipkart", "uber", "linkedin", "qualcomm",
    "samsung", "nvidia", "texas instruments", "american express", "visa",
    "mastercard", "paypal", "intuit", "atlassian", "thoughtworks", "ltimindtree",
    "mindtree", "l&t", "larsen & toubro", "reliance", "jio", "tata",
}

_STARTUP_HINT_RE = re.compile(
    r"\b(startup|start-up|seed|series [a-e]|pre-series|y ?combinator|yc [ws]\d|"
    r"tracxn|crunchbase|venture[- ]backed|raised \$|funding round)\b",
    re.I,
)


def normalize_company(name: str) -> str:
    name = re.sub(r"\(.*?\)", "", name or "").strip().lower()
    name = re.sub(r"[,.]?\s+(pvt\.?|private|ltd\.?|limited|inc\.?|llc|technologies|labs)\b.*$", "", name)
    return " ".join(name.split())


def heuristic_is_startup(company: str, snippets: Iterable[str]) -> Tuple[bool, str]:
    norm = normalize_company(company)
    if norm in LARGE_COMPANY_BLOCKLIST:
        return False, "on large-company blocklist"
    if "stealth" in norm:
        return True, "stealth-mode company"
    hits = sum(1 for s in snippets if s and _STARTUP_HINT_RE.search(s))
    if hits >= 2:
        return True, f"{hits} search snippets mention startup/funding terms"
    return False, "insufficient startup evidence in search snippets"


def roles_from_experiences(experiences: Iterable[Dict], today: Optional[date] = None) -> List[Role]:
    """Adapt PersonScraper's Experience dicts (Person.model_dump()["experiences"]) into Roles.

    PersonScraper splits dates on " - " only, so an en-dash range can arrive
    whole in from_date with an empty to_date - re-split those here.
    """
    today = today or date.today()
    roles: List[Role] = []
    for exp in experiences:
        start_text = (exp.get("from_date") or "").strip()
        end_text = (exp.get("to_date") or "").strip()
        m = _DATE_RANGE_RE.match(start_text)
        if m and not end_text:
            start_text, end_text = m.group(1), m.group(2)
        start = _parse_date(start_text, False, today) if start_text else None
        end = _parse_date(end_text, True, today) if end_text else None
        if not start or not end:
            continue
        if end > (today.year, today.month):
            end = (today.year, today.month)
        emp = (exp.get("employment_type") or "").strip().lower() or None
        roles.append(
            Role(
                title=exp.get("position_title") or "",
                company=exp.get("institution_name") or "",
                employment_type=emp,
                start=start,
                end=end,
                date_text=f"{start_text} - {end_text}",
            )
        )
    return roles
