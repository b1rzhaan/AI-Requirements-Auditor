from datetime import datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict


class Schema(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)


class Classification(StrEnum):
    PUBLIC = "public"
    SYNTHETIC = "synthetic"
    CONFIDENTIAL = "confidential"
    UNKNOWN = "unknown"


class SourceBlock(Schema):
    id: str
    kind: Literal["heading", "paragraph", "list", "table_header", "table_row", "code"]
    section: list[str]
    text: str
    line_start: int | None = None
    line_end: int | None = None
    page: int | None = None
    bbox: tuple[float, float, float, float] | None = None
    table_id: str | None = None
    table_row: int | None = None
    table_column: int | None = None


class Document(Schema):
    name: str
    sha256: str
    format: Literal["md", "pdf"]
    parser: str
    blocks: list[SourceBlock]
    page_count: int | None = None
    unreadable_pages: list[int] = []


class QuoteRef(Schema):
    block_id: str
    quote: str


class Evidence(Schema):
    document_sha256: str
    block_id: str
    quote: str
    start: int
    end: int
    section: list[str]
    line_start: int | None = None
    line_end: int | None = None
    page: int | None = None
    bbox: tuple[float, float, float, float] | None = None


class RequirementKind(StrEnum):
    FUNCTIONAL = "functional"
    NON_FUNCTIONAL = "non_functional"
    INTEGRATION = "integration"
    DATA = "data"
    TECHNICAL = "technical"
    BUSINESS = "business"
    OTHER = "other"


class RequirementDraft(Schema):
    source_id: str | None
    summary: str
    kind: RequirementKind
    evidence: list[QuoteRef]


class Extraction(Schema):
    requirements: list[RequirementDraft]
    uncertain_block_ids: list[str]


class Requirement(Schema):
    id: str
    source_id: str | None
    summary: str
    kind: RequirementKind
    evidence: list[Evidence]


class Criterion(StrEnum):
    CLARITY = "clarity"
    VERIFIABILITY = "verifiability"
    COMPLETENESS = "completeness"
    ATOMICITY = "atomicity"
    FEASIBILITY = "feasibility"
    NECESSITY = "necessity"
    CONSTRAINTS = "constraints"
    CONSISTENCY = "consistency"
    COVERAGE = "coverage"
    API_ALIGNMENT = "api_alignment"


ITEM_CRITERIA = (
    Criterion.CLARITY,
    Criterion.VERIFIABILITY,
    Criterion.COMPLETENESS,
    Criterion.ATOMICITY,
    Criterion.FEASIBILITY,
    Criterion.NECESSITY,
    Criterion.CONSTRAINTS,
)
SET_CRITERIA = (Criterion.CONSISTENCY, Criterion.COVERAGE, Criterion.API_ALIGNMENT)


class CriterionStatus(StrEnum):
    PASS = "pass"
    FAIL = "fail"
    UNCERTAIN = "uncertain"
    NOT_APPLICABLE = "not_applicable"
    NOT_CHECKED = "not_checked"


class Assessment(Schema):
    criterion: Criterion
    status: CriterionStatus
    explanation: str


class ItemAssessment(Schema):
    requirement_id: str
    criteria: list[Assessment]


class FindingKind(StrEnum):
    AMBIGUITY = "ambiguity"
    CONTRADICTION = "contradiction"
    UNVERIFIABLE = "unverifiable"
    INCOMPLETE = "incomplete"
    MISSING_BUSINESS_RULE = "missing_business_rule"
    UNNECESSARY_CONSTRAINT = "unnecessary_constraint"
    API_INCONSISTENCY = "api_inconsistency"
    COMPOUND_REQUIREMENT = "compound_requirement"
    INFEASIBLE = "infeasible"
    UNNECESSARY_REQUIREMENT = "unnecessary_requirement"


class Severity(StrEnum):
    CRITICAL = "critical"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class Activity(StrEnum):
    DEVELOPMENT = "development"
    TESTING = "testing"


class FindingDraft(Schema):
    kind: FindingKind
    severity: Severity
    requirement_ids: list[str]
    evidence: list[QuoteRef]
    verdict: Literal["supported", "potential"]
    explanation: str
    recommendation: str
    conflict_condition: str
    blocked_activities: list[Activity]


class QuestionDraft(Schema):
    requirement_ids: list[str]
    evidence: list[QuoteRef]
    question: str
    impact: str


class ItemReview(Schema):
    assessments: list[ItemAssessment]
    findings: list[FindingDraft]


class SetReview(Schema):
    assessments: list[Assessment]
    findings: list[FindingDraft]
    questions: list[QuestionDraft]


class FindingContribution(Schema):
    finding_id: str
    kind: FindingKind
    status: Literal["confirmed", "review_required"]
    detected_by: list[str]
    requirement_ids: list[str]
    explanation: str
    verification_note: str


class FindingConsolidation(Schema):
    reason: str
    contributions: list[FindingContribution]


class Finding(Schema):
    id: str
    scopes: list[Literal["item", "set"]]
    status: Literal["confirmed", "review_required"]
    kind: FindingKind
    severity: Severity
    requirement_ids: list[str]
    evidence: list[Evidence]
    explanation: str
    recommendation: str
    conflict_condition: str
    blocked_activities: list[Activity]
    verification_note: str
    detected_by: list[str] = []
    consolidation: FindingConsolidation | None = None


class Question(Schema):
    requirement_ids: list[str]
    evidence: list[Evidence]
    question: str
    impact: str


class Readiness(Schema):
    activity: Activity
    status: Literal["ready", "blocked", "insufficient_evidence"]
    finding_ids: list[str]
    explanation: str


class ModelCall(Schema):
    stage: str
    model: str
    provider: Literal["openai", "gemini", "groq", "claude"] | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    attempts: int = 1
    duration_seconds: float | None = None


class Coverage(Schema):
    block_count: int
    submitted_blocks: int
    uncertain_block_ids: list[str]
    requirement_count: int
    assessed_requirements: int
    set_review_complete: bool
    unreadable_pages: list[int]
    discarded_requirements: int
    discarded_findings: int
    discarded_questions: int


class AgentResult(Schema):
    id: str
    name: str
    status: Literal["completed", "partial", "failed", "not_checked"]
    detail: str
    findings: list[str] = []


class VerificationDecision(Schema):
    finding_id: str
    round: int
    status: Literal["supported", "refuted", "insufficient"]
    reason: str
    provider: str
    source_finding_id: str | None = None


class Verification(Schema):
    status: Literal["completed", "partial", "not_checked"]
    provider: str | None = None
    model: str | None = None
    rounds: int = 0
    duration_seconds: float | None = None
    failure_reason: str | None = None
    primary_confirmed_ids: list[str] = []
    decisions: list[VerificationDecision] = []
    review_queue: list[str] = []


class AuditReport(Schema):
    schema_version: Literal["1.0"] = "1.0"
    criteria_version: str = "core-ru-v1"
    run_id: str
    profile: Literal["core", "multi"] = "core"
    status: Literal["completed", "partial"]
    started_at: datetime
    agent_version: str
    configured_model: str
    model_calls: list[ModelCall]
    duration_seconds: float
    classification: Classification
    document_name: str
    document_sha256: str
    document_format: Literal["md", "pdf"]
    parser: str
    requirements: list[Requirement]
    item_assessments: list[ItemAssessment]
    set_assessments: list[Assessment]
    findings: list[Finding]
    questions: list[Question]
    readiness: list[Readiness]
    coverage: Coverage
    limitations: list[str]
    agents: list[AgentResult] = []
    verification: Verification | None = None
    graph: dict = {}
    scenarios: list[dict] = []
    knowledge: dict = {}
    comparison: dict = {}
