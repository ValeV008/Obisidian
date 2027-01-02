"""Shared data contracts. LLM response models require all keys, including nullable keys."""

from datetime import UTC, date, datetime
from enum import StrEnum
from hashlib import sha256
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)


def now() -> datetime:
    return datetime.now(UTC)


def digest(value: str) -> str:
    return sha256(value.encode("utf-8")).hexdigest()


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Mode(StrEnum):
    PRODUCTION = "production"
    DEMO = "demo"


class Kind(StrEnum):
    FACT = "scientific_fact"
    CAUSAL = "causal_claim"
    CORRELATION = "correlational_claim"
    SOLUTION = "proposed_solution"
    HEALTH = "health_intervention"
    HYPOTHESIS = "hypothesis"
    EXPERIENCE = "personal_experience"
    OPINION = "opinion"
    ASSERTION = "unsupported_assertion"
    QUESTION = "question"
    PROBLEM = "problem"


class Verdict(StrEnum):
    SUPPORTED = "SUPPORTED"
    PARTIAL = "PARTIALLY_SUPPORTED"
    INCONCLUSIVE = "INCONCLUSIVE"
    CONTRADICTED = "CONTRADICTED"
    UNVERIFIED = "UNVERIFIED"
    NONEMPIRICAL = "NOT_EMPIRICALLY_VERIFIABLE"


class Certainty(StrEnum):
    HIGH = "HIGH"
    MODERATE = "MODERATE"
    LOW = "LOW"
    VERY_LOW = "VERY_LOW"
    NOT_ASSESSED = "NOT_ASSESSED"


class Stance(StrEnum):
    SUPPORTS = "supports"
    PARTIAL = "partially_supports"
    CONTRADICTS = "contradicts"
    MIXED = "mixed"
    UNCLEAR = "unclear"


class Design(StrEnum):
    SYSTEMATIC_REVIEW = "systematic_review"
    META_ANALYSIS = "meta_analysis"
    RCT = "randomized_controlled_trial"
    OBSERVATIONAL = "observational"
    COHORT = "cohort"
    CASE_CONTROL = "case_control"
    CASE_REPORT = "case_report"
    ANIMAL = "animal"
    IN_VITRO = "in_vitro"
    EXPERT_OPINION = "expert_opinion"
    GUIDELINE = "clinical_guideline"
    OTHER = "other"
    UNKNOWN = "unknown"


class SpeakerDisclosure(Contract):
    speaker: str
    disclosure: str
    source_url: str | None
    timestamp: str | None

    @model_validator(mode="after")
    def require_provenance(self) -> "SpeakerDisclosure":
        if not self.speaker.strip() or not self.disclosure.strip():
            raise ValueError("Speaker and disclosure text are required")
        if not self.source_url and not self.timestamp:
            raise ValueError("Speaker disclosure requires a source URL or timestamp")
        return self


class Source(Contract):
    id: str
    locator: str
    title: str
    canonical_id: str | None = None
    url: str | None = None
    author: str | None = None
    published: date | None = None
    transcript_origin: str | None = None
    speaker_disclosures: list[SpeakerDisclosure] = Field(default_factory=list)
    transcript: str
    ingested_at: datetime


class CueSpan(Contract):
    analysis_start: int
    analysis_end: int
    source_start: int
    source_end: int
    timestamp: str | None
    end_timestamp: str | None
    speaker: str | None
    owned: bool = True


class Segment(Contract):
    index: int
    start_offset: int
    text: str
    timestamp: str | None
    end_timestamp: str | None
    speaker: str | None
    source_map: list[CueSpan] = Field(default_factory=list)


class ClaimDraft(Contract):
    original: str
    excerpt: str
    statement: str
    kind: Kind
    empirical: bool
    topics: list[str]
    problems: list[str]
    population: str | None
    conditions: str | None
    intervention: str | None
    dosage: str | None
    outcome: str | None
    comparator: str | None = None
    time_horizon: str | None = None

    @model_validator(mode="after")
    def check_claim(self) -> "ClaimDraft":
        if not all(value.strip() for value in (self.original, self.excerpt, self.statement)):
            raise ValueError("Claim original, excerpt and statement must be nonempty")
        if self.original not in self.excerpt:
            raise ValueError("Claim original must be a literal substring of the excerpt")
        return self

    @property
    def researchable(self) -> bool:
        return self.empirical and self.kind not in {
            Kind.EXPERIENCE,
            Kind.OPINION,
            Kind.QUESTION,
            Kind.PROBLEM,
        }


class Extraction(Contract):
    claims: list[ClaimDraft]


class Query(Contract):
    intent: Literal["neutral", "supporting", "contradicting"]
    text: str

    @field_validator("text")
    @classmethod
    def reasonable_query(cls, value: str) -> str:
        value = value.strip()
        if not 1 <= len(value) <= 300 or any(ord(char) < 32 for char in value):
            raise ValueError("Query must be one line of 1–300 characters")
        return value


class Plan(Contract):
    question: str
    queries: list[Query]

    @model_validator(mode="after")
    def check_coverage(self) -> "Plan":
        intents = {query.intent for query in self.queries}
        texts = {query.text.casefold() for query in self.queries}
        if (
            not self.question.strip()
            or len(self.queries) != 3
            or len(texts) != 3
            or intents != {"neutral", "supporting", "contradicting"}
        ):
            raise ValueError("Expected a research question and three distinct query intents")
        return self


PMID = Annotated[str, StringConstraints(pattern=r"^[1-9][0-9]{0,11}$")]
DOI = Annotated[str, StringConstraints(pattern=r"^10\.[0-9]{4,9}/[^\s]+$", max_length=512)]
FixtureID = Annotated[str, StringConstraints(pattern=r"^synthetic-[a-z0-9-]{1,60}$")]


class Publication(Contract):
    pmid: PMID | None
    fixture_id: FixtureID | None
    doi: DOI | None
    title: str
    authors: str | None
    journal: str | None
    year: int | None = Field(ge=1000, le=9999)
    abstract: str | None
    retracted: bool = False

    @model_validator(mode="after")
    def check_origin(self) -> "Publication":
        if bool(self.pmid) == bool(self.fixture_id) or (self.fixture_id and self.doi):
            raise ValueError("Expected a real PMID or an isolated synthetic fixture identifier")
        if not self.title.strip():
            raise ValueError("Publication title is required")
        return self

    @property
    def id(self) -> str:
        return f"pmid-{self.pmid}" if self.pmid else str(self.fixture_id)


class Appraisal(Contract):
    relevant: bool
    stance: Stance
    quote: str | None
    study_design: Design
    sample_size: int | None
    population: str | None
    methodology: str | None
    intervention: str | None
    comparator: str | None
    outcomes: str | None
    effect_size: str | None
    uncertainty: str | None
    risk_of_bias: str | None
    conflicts_of_interest: str | None
    limitations: list[str]
    time_horizon: str | None = None

    @field_validator("sample_size")
    @classmethod
    def positive_sample(cls, value: int | None) -> int | None:
        if value is not None and value < 1:
            raise ValueError("Sample size must be positive")
        return value


class Synthesis(Contract):
    verdict: Verdict
    certainty: Certainty
    conclusion: str
    limitations: list[str]
    conditions: list[str]
    uncertainties: list[str]

    @field_validator("conclusion")
    @classmethod
    def nonempty_conclusion(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Conclusion must be nonempty")
        return value


class Evaluation(Synthesis):
    claim_id: str
    version: int
    decision_policy: str = "legacy-presence-0"
    assessed_at: datetime
    supporting: list[str]
    contradicting: list[str]
    assessed_publications: list[str]
    human_review_required: bool
