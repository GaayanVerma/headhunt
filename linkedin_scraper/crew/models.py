"""Structured outputs for the sourcing crew's authority review stage."""

from typing import List, Literal, Optional

from typing import Any

from pydantic import BaseModel, Field, field_validator


class CandidateVerdict(BaseModel):
    """Authority agent's judgment on a single candidate from either searcher."""

    name: str
    linkedin_url: str
    headline: Optional[str] = None
    location: Optional[str] = None
    sources: List[Literal["linkedin", "google"]] = Field(default_factory=list)
    fit_score: int = 0
    decision: Literal["shortlist", "maybe", "reject"] = "maybe"
    rationale: str = ""

    @field_validator("sources", mode="before")
    @classmethod
    def _coerce_sources(cls, value: Any) -> Any:
        """LLMs often emit "both" / "linkedin" / "linkedin,google" instead of a list."""
        if value is None:
            return []
        if isinstance(value, str):
            value = [v.strip().lower() for v in value.replace("+", ",").split(",") if v.strip()]
        if isinstance(value, (list, tuple)):
            out = []
            for v in value:
                v = str(v).strip().lower()
                if v == "both":
                    out.extend(["linkedin", "google"])
                elif v in ("linkedin", "google"):
                    out.append(v)
            return list(dict.fromkeys(out))
        return value


class AuthorityReview(BaseModel):
    """Final reviewed shortlist produced by the high-authority agent."""

    shortlist: List[CandidateVerdict] = Field(default_factory=list)
    maybe: List[CandidateVerdict] = Field(default_factory=list)
    rejected_count: int = 0
    linkedin_count: int = 0
    google_count: int = 0
    overlap_count: int = 0
    summary: str = ""
