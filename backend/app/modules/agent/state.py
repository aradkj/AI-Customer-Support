"""Serializable typed state contract for the single-agent LangGraph workflow.

Contains NO credentials, API keys, or unrestricted customer secrets.
Stores bounded excerpts and stable citation references rather than full documents.
"""

from typing import Any, NotRequired, TypedDict


class EvidenceItemState(TypedDict):
    citation_id: str
    organization_id: NotRequired[str]
    document_id: str
    version_id: str
    version_number: int
    chunk_id: str
    display_name: str
    page_number: int | None
    heading_path: list[str]
    content_checksum: str
    excerpt: str
    rerank_score: float
    is_active_version: bool


class AgentState(TypedDict, total=False):
    # Trusted authenticated context (never writable by LLM or user prompt)
    organization_id: str
    conversation_id: str
    customer_message_id: str
    collection_id: str | None
    request_id: str

    # Bounded input & conversation memory
    customer_message: str
    normalized_message: str
    history: list[dict[str, str]]
    language: str

    # Classification & safety
    intent: str
    intent_confidence: float
    intent_is_ambiguous: bool
    risk_decision: str
    risk_reasons: list[str]
    data_classification: str
    prompt_injection_detected: bool
    indirect_injection_detected: bool
    clarification_prompt: str | None

    # Retrieval & evidence verification
    retrieval_query: str
    retrieval_error: str | None
    retrieval_is_sufficient: bool
    retrieved_evidence_count: int
    evidence_items: list[EvidenceItemState]
    quarantined_chunks: list[dict[str, Any]]
    evidence_outcome: str
    evidence_reasons: list[str]
    conflicts: list[dict[str, Any]]

    # Generation & verification
    provider_id: str | None
    model_id: str | None
    response_draft: str | None
    referenced_citation_ids: list[str]
    material_claims: list[dict[str, Any]]
    claim_verification_results: list[dict[str, Any]]
    verification_passed: bool
    verification_issues: list[str]
    generation_error: str | None

    # Final typed outcome
    outcome: str
    final_response: str
    final_citations: list[dict[str, Any]]
    abstention_reason: str | None
    handoff_recommended: bool
    handoff_reason: str | None

    # Observability
    step_timings_ms: dict[str, float]
    step_count: int
