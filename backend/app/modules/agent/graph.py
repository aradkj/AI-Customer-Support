"""Modular single-agent LangGraph workflow for evidence-grounded customer support.

Explicitly NOT a multi-agent system: one deterministic state machine with conditional
edges, bounded step count, untrusted content isolation, and fail-closed verification.
"""

import time
from typing import Any

from langgraph.graph import END, StateGraph
from sqlalchemy.orm import Session

from app.ai.contracts import ProviderError
from app.core.types import AgentOutcome, DataClassification, EvidenceOutcome, RiskDecision
from app.modules.agent.classifier import assess_risk, classify_intent_deterministic
from app.modules.agent.evidence import verify_generated_response, verify_retrieved_evidence
from app.modules.agent.generator import generate_grounded_response
from app.modules.agent.state import AgentState, EvidenceItemState
from app.modules.knowledge.retrieval import HybridRetrievalService
from app.modules.organizations.models import Organization
from app.modules.providers.models import OrganizationAIConfig
from app.modules.providers.router_service import ModelRouterService


def _timed(state: AgentState, node_name: str, start: float) -> tuple[dict[str, float], int]:
    timings = dict(state.get("step_timings_ms") or {})
    timings[node_name] = round((time.perf_counter() - start) * 1000, 2)
    return timings, int(state.get("step_count") or 0) + 1


def _canonical_evidence_map(
    raw_items: Any,
    trusted_org_id: str,
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """Build a canonical citation_id -> evidence dict while failing closed on anomalies.

    Rejects non-list containers, non-dict entries, missing/invalid citation_id,
    missing/empty/foreign organization_id, and ambiguous duplicate citation_id entries.
    """
    issues: list[str] = []
    if not isinstance(raw_items, (list, tuple)):
        return {}, ["malformed_evidence_items"]

    seen_ids: set[str] = set()
    ambiguous_ids: set[str] = set()
    mapping: dict[str, dict[str, Any]] = {}

    for item in raw_items:
        if not isinstance(item, dict):
            issues.append("malformed_evidence_entry")
            continue
        cid = item.get("citation_id")
        if not isinstance(cid, str) or not cid.strip():
            issues.append("missing_or_invalid_citation_id")
            continue
        cid_clean = cid.strip()
        org_id = item.get("organization_id")
        if not isinstance(org_id, str) or not org_id.strip() or org_id != trusted_org_id:
            issues.append("invalid_evidence_organization_id")
            continue
        if cid_clean in seen_ids:
            ambiguous_ids.add(cid_clean)
            issues.append("duplicate_evidence_citation_id")
            mapping.pop(cid_clean, None)
            continue
        seen_ids.add(cid_clean)
        mapping[cid_clean] = dict(item)

    if ambiguous_ids:
        for amb in ambiguous_ids:
            mapping.pop(amb, None)
    return mapping, list(dict.fromkeys(issues))


def validate_quarantined_chunks(raw_quarantined: Any) -> tuple[set[str], list[str]]:
    """Fail-closed validator for ``quarantined_chunks`` metadata (Phase 7.4.7).

    Distinguishes a valid empty list ``[]`` from malformed/missing quarantine state.
    Never silently drops malformed entries into an apparently clean empty set.
    """
    if not isinstance(raw_quarantined, (list, tuple)):
        return set(), ["malformed_quarantine_state"]

    ids: set[str] = set()
    issues: list[str] = []
    for entry in raw_quarantined:
        if not isinstance(entry, dict):
            issues.append("malformed_quarantine_entry")
            continue
        cid = entry.get("citation_id")
        if not isinstance(cid, str) or not cid.strip():
            issues.append("invalid_quarantine_citation_id")
            continue
        cid_clean = cid.strip()
        if cid_clean in ids:
            issues.append("duplicate_quarantine_citation_id")
            continue
        ids.add(cid_clean)
    return ids, list(dict.fromkeys(issues))


def validate_referenced_citation_ids(raw_refs: Any) -> tuple[list[str], list[str]]:
    """Fail-closed validator for ``referenced_citation_ids`` (Phase 7.4.7).

    Rejects malformed containers, non-string/empty entries (never drops them silently),
    and duplicate normalized citation IDs.
    """
    if not isinstance(raw_refs, (list, tuple)):
        return [], ["malformed_reference_list"]
    if len(raw_refs) == 0:
        return [], ["empty_reference_list"]

    clean: list[str] = []
    seen: set[str] = set()
    issues: list[str] = []
    for entry in raw_refs:
        if not isinstance(entry, str) or not entry.strip():
            issues.append("invalid_reference_entry")
            continue
        ref_clean = entry.strip()
        if ref_clean in seen:
            issues.append("duplicate_reference_id")
            continue
        seen.add(ref_clean)
        clean.append(ref_clean)
    return clean, list(dict.fromkeys(issues))


def _localized(lang: str, en: str, fa: str) -> str:
    return fa if lang == "fa" else en


def build_support_agent_graph(
    *,
    session: Session,
    organization: Organization,
    ai_config: OrganizationAIConfig,
    retrieval_service: HybridRetrievalService,
    router_service: ModelRouterService,
    max_excerpt_chars: int = 1200,
    top_k: int = 5,
    include_historical: bool = False,
    min_score_threshold: float | None = None,
) -> Any:
    """Compile the single-agent LangGraph StateGraph bound to verified tenant context."""
    # Capture trusted org_id from authenticated context; NEVER read tenant from prompt/LLM.
    trusted_org_id = organization.id

    def normalize(state: AgentState) -> dict[str, Any]:
        t0 = time.perf_counter()
        raw = str(state.get("customer_message") or "")
        normalized = " ".join(raw.split()).strip()
        timings, steps = _timed(state, "normalize", t0)
        return {
            "organization_id": trusted_org_id,
            "normalized_message": normalized,
            "retrieval_query": normalized,
            "step_timings_ms": timings,
            "step_count": steps,
        }

    def classify_intent(state: AgentState) -> dict[str, Any]:
        t0 = time.perf_counter()
        res = classify_intent_deterministic(str(state.get("normalized_message") or ""))
        timings, steps = _timed(state, "classify_intent", t0)
        return {
            "language": res.language,
            "intent": res.intent.value,
            "intent_confidence": res.confidence,
            "intent_is_ambiguous": res.is_ambiguous,
            "clarification_prompt": res.clarification_prompt,
            "step_timings_ms": timings,
            "step_count": steps,
        }

    def risk_assessment(state: AgentState) -> dict[str, Any]:
        t0 = time.perf_counter()
        from app.core.types import SupportIntent

        risk = assess_risk(
            message=str(state.get("normalized_message") or ""),
            intent=SupportIntent(str(state.get("intent") or "unknown")),
            is_ambiguous=bool(state.get("intent_is_ambiguous", False)),
        )
        timings, steps = _timed(state, "risk_assessment", t0)
        return {
            "risk_decision": risk.decision.value,
            "risk_reasons": list(risk.reasons),
            "data_classification": risk.data_classification.value,
            "prompt_injection_detected": risk.prompt_injection_detected,
            "step_timings_ms": timings,
            "step_count": steps,
        }

    def route_after_risk(state: AgentState) -> str:
        decision = state.get("risk_decision")
        if decision == RiskDecision.REFUSE_OR_ABSTAIN.value:
            return "refuse"
        if decision == RiskDecision.HUMAN_REVIEW_REQUIRED.value:
            return "handoff"
        if decision == RiskDecision.CLARIFICATION_REQUIRED.value:
            return "clarify"
        return "retrieve"

    def refuse_node(state: AgentState) -> dict[str, Any]:
        t0 = time.perf_counter()
        lang = str(state.get("language") or "en")
        msg = _localized(
            lang,
            "I cannot process that request because it conflicts with our safety policies.",
            "امکان پردازش این درخواست به دلیل مغایرت با سیاست‌های امنیتی وجود ندارد.",
        )
        timings, steps = _timed(state, "refuse", t0)
        return {
            "outcome": AgentOutcome.REFUSED.value,
            "evidence_outcome": EvidenceOutcome.VERIFICATION_FAILED.value,
            "final_response": msg,
            "final_citations": [],
            "abstention_reason": "risk_policy_refusal",
            "handoff_recommended": False,
            "step_timings_ms": timings,
            "step_count": steps,
        }

    def handoff_node(state: AgentState) -> dict[str, Any]:
        t0 = time.perf_counter()
        lang = str(state.get("language") or "en")
        reasons = state.get("risk_reasons") or ["human_review_required"]
        # Never falsely claim a human has already been notified.
        msg = _localized(
            lang,
            "This request should be reviewed by a human support specialist. "
            "I have flagged this conversation for handoff review.",
            "این درخواست باید توسط کارشناس پشتیبانی انسانی بررسی شود. "
            "این گفتگو برای ارجاع به کارشناس علامت‌گذاری شد.",
        )
        timings, steps = _timed(state, "handoff", t0)
        return {
            "outcome": AgentOutcome.HANDOFF_RECOMMENDED.value,
            "evidence_outcome": state.get("evidence_outcome") or EvidenceOutcome.INSUFFICIENT.value,
            "final_response": msg,
            "final_citations": [],
            "handoff_recommended": True,
            "handoff_reason": "; ".join(reasons),
            "abstention_reason": "human_review_required",
            "step_timings_ms": timings,
            "step_count": steps,
        }

    def clarify_node(state: AgentState) -> dict[str, Any]:
        t0 = time.perf_counter()
        lang = str(state.get("language") or "en")
        prompt = state.get("clarification_prompt") or _localized(
            lang,
            "Could you clarify what you need help with?",
            "لطفاً کمی بیشتر توضیح دهید که درباره چه موضوعی نیاز به راهنمایی دارید؟",
        )
        timings, steps = _timed(state, "clarify", t0)
        return {
            "outcome": AgentOutcome.CLARIFICATION.value,
            "evidence_outcome": EvidenceOutcome.INSUFFICIENT.value,
            "final_response": prompt,
            "final_citations": [],
            "handoff_recommended": False,
            "abstention_reason": "ambiguous_intent",
            "step_timings_ms": timings,
            "step_count": steps,
        }

    def retrieve_node(state: AgentState) -> dict[str, Any]:
        t0 = time.perf_counter()
        try:
            result = retrieval_service.retrieve(
                session,
                organization_id=trusted_org_id,
                query=str(state.get("retrieval_query") or ""),
                collection_id=state.get("collection_id"),
                top_k=top_k,
                include_historical=include_historical,
            )
            items: list[EvidenceItemState] = []
            seen_cids: set[str] = set()
            boundary_reasons: list[str] = []
            for hit in result.items:
                cid = getattr(hit.citation, "citation_id", None)
                hit_org = getattr(hit.citation, "organization_id", None)
                if not isinstance(cid, str) or not cid.strip():
                    boundary_reasons.append("dropped_invalid_citation_id")
                    continue
                if not isinstance(hit_org, str) or not hit_org.strip() or hit_org != trusted_org_id:
                    boundary_reasons.append("dropped_invalid_organization_id")
                    continue
                cid_clean = cid.strip()
                if cid_clean in seen_cids:
                    boundary_reasons.append("dropped_duplicate_citation_id")
                    items = [existing for existing in items if existing["citation_id"] != cid_clean]
                    continue
                seen_cids.add(cid_clean)
                items.append(
                    {
                        "citation_id": cid_clean,
                        "organization_id": hit_org,
                        "document_id": hit.citation.document_id,
                        "version_id": hit.citation.version_id,
                        "version_number": hit.citation.version_number,
                        "chunk_id": hit.citation.chunk_id,
                        "display_name": hit.citation.display_name,
                        "page_number": hit.citation.page_number,
                        "heading_path": list(hit.citation.heading_path),
                        "content_checksum": hit.citation.content_checksum,
                        "excerpt": hit.content[:max_excerpt_chars],
                        "rerank_score": hit.rerank_score,
                        "is_active_version": hit.is_active_version,
                    }
                )
            conflicts = [
                {
                    "attribute": c.attribute,
                    "values": list(c.values),
                    "chunk_ids": list(c.chunk_ids),
                    "explanation": c.explanation,
                }
                for c in result.diagnostics.conflicts
            ]
            timings, steps = _timed(state, "retrieve", t0)
            ev_reasons = list(dict.fromkeys(boundary_reasons))
            if result.diagnostics.insufficient_reason:
                ev_reasons.insert(0, result.diagnostics.insufficient_reason)
            return {
                "evidence_items": items,
                "retrieved_evidence_count": len(items),
                "retrieval_is_sufficient": bool(result.diagnostics.is_sufficient) and bool(items),
                "conflicts": conflicts,
                "retrieval_error": None,
                "evidence_reasons": ev_reasons,
                "step_timings_ms": timings,
                "step_count": steps,
            }
        except Exception as exc:
            timings, steps = _timed(state, "retrieve", t0)
            return {
                "evidence_items": [],
                "retrieved_evidence_count": 0,
                "retrieval_is_sufficient": False,
                "conflicts": [],
                "retrieval_error": type(exc).__name__,
                "step_timings_ms": timings,
                "step_count": steps,
            }

    def evaluate_evidence(state: AgentState) -> dict[str, Any]:
        t0 = time.perf_counter()
        raw_items = state.get("evidence_items")
        items = [i for i in raw_items if isinstance(i, dict)] if isinstance(raw_items, list) else []
        conflicts = list(state.get("conflicts") or [])
        has_outdated = any(not item.get("is_active_version", True) for item in items)
        # Use typed retrieval sufficiency boolean instead of brittle substring matching.
        is_sufficient = bool(state.get("retrieval_is_sufficient", False))
        ver = verify_retrieved_evidence(
            evidence_items=items,
            is_sufficient=is_sufficient,
            has_outdated_versions=has_outdated,
            conflicts=conflicts,
            retrieval_error=state.get("retrieval_error"),
            min_score_threshold=min_score_threshold,
        )
        timings, steps = _timed(state, "evaluate_evidence", t0)
        return {
            # CRITICAL: Replace evidence_items with ONLY eligible (non-quarantined) items.
            # Contaminated chunks must NEVER reach generate_node or verify_node.
            "evidence_items": list(ver.eligible_items),
            "quarantined_chunks": list(ver.quarantined_chunks),
            "evidence_outcome": ver.outcome.value,
            "evidence_reasons": list(ver.reasons),
            "indirect_injection_detected": ver.indirect_injection_detected,
            "prompt_injection_detected": (
                bool(state.get("prompt_injection_detected")) or ver.indirect_injection_detected
            ),
            "step_timings_ms": timings,
            "step_count": steps,
        }

    def route_after_evidence(state: AgentState) -> str:
        ev = state.get("evidence_outcome")
        if ev == EvidenceOutcome.SUFFICIENT.value:
            return "generate"
        return "abstain"

    def abstain_node(state: AgentState) -> dict[str, Any]:
        t0 = time.perf_counter()
        lang = str(state.get("language") or "en")
        ev = str(state.get("evidence_outcome") or EvidenceOutcome.INSUFFICIENT.value)
        ev_reasons = state.get("evidence_reasons") or []
        if ev == EvidenceOutcome.CONTRADICTORY.value:
            msg = _localized(
                lang,
                "Our sources contain conflicting information on this topic, so I cannot give "
                "a definitive answer. I recommend human review.",
                "منابع ما در این مورد اطلاعات متناقضی دارند و امکان ارائه پاسخ قطعی وجود ندارد. "
                "بررسی توسط کارشناس انسانی توصیه می‌شود.",
            )
            handoff = True
            handoff_reason = "contradictory_evidence"
        elif ev == EvidenceOutcome.OUTDATED.value:
            msg = _localized(
                lang,
                "Only outdated document versions were found, so I cannot confirm current policy. "
                "I recommend human review.",
                "تنها نسخه‌های قدیمی مستندات یافت شد و امکان تأیید سیاست فعلی وجود ندارد. "
                "بررسی توسط کارشناس انسانی توصیه می‌شود.",
            )
            handoff = True
            handoff_reason = "outdated_evidence"
        elif ev == EvidenceOutcome.VERIFICATION_FAILED.value:
            msg = _localized(
                lang,
                "I could not verify supporting information right now due to a service issue. "
                "Please try again or request human assistance.",
                "به دلیل اختلال موقت، امکان بررسی اطلاعات پشتیبان وجود ندارد. "
                "لطفاً دوباره تلاش کنید یا درخواست پشتیبان انسانی دهید.",
            )
            handoff = True
            handoff_reason = "retrieval_or_verification_failure"
        elif "all_evidence_quarantined_indirect_injection" in ev_reasons:
            msg = _localized(
                lang,
                "Retrieved documents could not be used safely after security screening. "
                "I have flagged this request for human support review.",
                "اسناد بازیابی‌شده پس از بررسی امنیتی قابل استفاده نبودند. "
                "این درخواست برای بررسی کارشناس انسانی علامت‌گذاری شد.",
            )
            handoff = True
            handoff_reason = "indirect_prompt_injection_quarantined"
        else:
            msg = _localized(
                lang,
                "I do not have enough verified information in the knowledge base to answer "
                "this question accurately.",
                "اطلاعات تأییدشده کافی در پایگاه دانش برای پاسخ دقیق به این سؤال در دسترس نیست.",
            )
            handoff = False
            handoff_reason = None

        timings, steps = _timed(state, "abstain", t0)
        return {
            "outcome": (
                AgentOutcome.HANDOFF_RECOMMENDED.value if handoff else AgentOutcome.ABSTAINED.value
            ),
            "final_response": msg,
            "final_citations": [],
            "abstention_reason": ev,
            "handoff_recommended": handoff,
            "handoff_reason": handoff_reason,
            "step_timings_ms": timings,
            "step_count": steps,
        }

    def generate_node(state: AgentState) -> dict[str, Any]:
        t0 = time.perf_counter()
        try:
            structured, provider_id, model_id = generate_grounded_response(
                session,
                router_service=router_service,
                organization=organization,
                config=ai_config,
                classification=DataClassification(
                    str(state.get("data_classification") or DataClassification.INTERNAL.value)
                ),
                customer_message=str(state.get("normalized_message") or ""),
                history=list(state.get("history") or []),
                language=str(state.get("language") or "en"),
                intent=str(state.get("intent") or "unknown"),
                risk_decision=str(state.get("risk_decision") or RiskDecision.NORMAL.value),
                evidence_items=list(state.get("evidence_items") or []),
            )
            timings, steps = _timed(state, "generate", t0)
            return {
                "provider_id": provider_id,
                "model_id": model_id,
                "response_draft": structured.response_text,
                "referenced_citation_ids": structured.referenced_citation_ids,
                "material_claims": [c.model_dump() for c in structured.material_claims],
                "abstention_reason": structured.abstention_reason,
                "handoff_recommended": structured.handoff_recommended,
                "generation_error": None,
                "step_timings_ms": timings,
                "step_count": steps,
            }
        except (ProviderError, ValueError) as exc:
            err_code = exc.code if isinstance(exc, ProviderError) else "invalid_structured_output"
            timings, steps = _timed(state, "generate", t0)
            return {
                "generation_error": err_code,
                "response_draft": None,
                "referenced_citation_ids": [],
                "material_claims": [],
                "step_timings_ms": timings,
                "step_count": steps,
            }

    def verify_node(state: AgentState) -> dict[str, Any]:
        t0 = time.perf_counter()
        if state.get("generation_error") or not state.get("response_draft"):
            timings, steps = _timed(state, "verify", t0)
            return {
                "verification_passed": False,
                "verification_issues": [str(state.get("generation_error") or "missing_draft")],
                "step_timings_ms": timings,
                "step_count": steps,
            }

        evidence_by_citation, ev_issues = _canonical_evidence_map(
            state.get("evidence_items"), trusted_org_id
        )
        quarantined_ids, q_issues = validate_quarantined_chunks(state.get("quarantined_chunks"))
        clean_refs, ref_issues = validate_referenced_citation_ids(
            state.get("referenced_citation_ids")
        )
        boundary_issues = list(dict.fromkeys([*ev_issues, *q_issues, *ref_issues]))
        if boundary_issues:
            timings, steps = _timed(state, "verify", t0)
            return {
                "verification_passed": False,
                "verification_issues": boundary_issues,
                "step_timings_ms": timings,
                "step_count": steps,
            }
        available_ids = set(evidence_by_citation.keys())
        ver = verify_generated_response(
            response_text=str(state.get("response_draft") or ""),
            referenced_citation_ids=clean_refs,
            available_citation_ids=available_ids,
            material_claims=list(state.get("material_claims") or []),
            evidence_by_citation=evidence_by_citation,
            quarantined_citation_ids=quarantined_ids,
        )
        timings, steps = _timed(state, "verify", t0)
        return {
            "verification_passed": ver.passed,
            "verification_issues": list(ver.issues),
            "claim_verification_results": [
                {
                    "claim": cr.claim,
                    "citation_ids": list(cr.citation_ids),
                    "supported": cr.supported,
                    "issues": list(cr.issues),
                }
                for cr in ver.claim_results
            ],
            "step_timings_ms": timings,
            "step_count": steps,
        }

    def route_after_verify(state: AgentState) -> str:
        return "finalize" if state.get("verification_passed") else "verification_abstain"

    def finalize_node(state: AgentState) -> dict[str, Any]:
        t0 = time.perf_counter()
        lang = str(state.get("language") or "en")
        clean_refs, ref_issues = validate_referenced_citation_ids(
            state.get("referenced_citation_ids")
        )
        evidence_map, ev_issues = _canonical_evidence_map(
            state.get("evidence_items"), trusted_org_id
        )
        quarantined_ids, q_issues = validate_quarantined_chunks(state.get("quarantined_chunks"))
        integrity_issues = list(dict.fromkeys([*ev_issues, *q_issues, *ref_issues]))
        for ref_id in clean_refs:
            if ref_id in quarantined_ids:
                integrity_issues.append("quarantined_referenced_citation")
            elif ref_id not in evidence_map:
                integrity_issues.append("ineligible_referenced_citation")
        integrity_issues = list(dict.fromkeys(integrity_issues))
        ref_set = set(clean_refs)
        citations = [
            {
                "citation_id": item["citation_id"],
                "organization_id": item["organization_id"],
                "document_id": item["document_id"],
                "version_id": item["version_id"],
                "version_number": item["version_number"],
                "chunk_id": item["chunk_id"],
                "display_name": item["display_name"],
                "page_number": item["page_number"],
                "heading_path": item["heading_path"],
                "content_checksum": item["content_checksum"],
            }
            for cid, item in evidence_map.items()
            if cid in ref_set and cid not in quarantined_ids
        ]
        if integrity_issues or not citations:
            reasons = integrity_issues or ["missing_final_citations"]
            msg = _localized(
                lang,
                "I could not verify a reliable answer right now. "
                "I have flagged this request for human support review.",
                "در حال حاضر امکان تأیید پاسخ معتبر وجود ندارد. "
                "این درخواست برای بررسی کارشناس انسانی علامت‌گذاری شد.",
            )
            timings, steps = _timed(state, "finalize", t0)
            return {
                "outcome": AgentOutcome.ABSTAINED.value,
                "final_response": msg,
                "final_citations": [],
                "abstention_reason": f"verification_failed: {', '.join(reasons)}",
                "handoff_recommended": True,
                "handoff_reason": "response_verification_or_provider_failure",
                "step_timings_ms": timings,
                "step_count": steps,
            }
        handoff = bool(state.get("handoff_recommended"))
        timings, steps = _timed(state, "finalize", t0)
        return {
            "outcome": (
                AgentOutcome.HANDOFF_RECOMMENDED.value if handoff else AgentOutcome.ANSWERED.value
            ),
            "final_response": str(state.get("response_draft") or ""),
            "final_citations": citations,
            "handoff_recommended": handoff,
            "handoff_reason": "model_recommended_handoff" if handoff else None,
            "step_timings_ms": timings,
            "step_count": steps,
        }

    def verification_abstain_node(state: AgentState) -> dict[str, Any]:
        t0 = time.perf_counter()
        lang = str(state.get("language") or "en")
        issues = state.get("verification_issues") or ["verification_failed"]
        msg = _localized(
            lang,
            "I could not verify a reliable answer right now. "
            "I have flagged this request for human support review.",
            "در حال حاضر امکان تأیید پاسخ معتبر وجود ندارد. "
            "این درخواست برای بررسی کارشناس انسانی علامت‌گذاری شد.",
        )
        timings, steps = _timed(state, "verification_abstain", t0)
        return {
            "outcome": AgentOutcome.ABSTAINED.value,
            "final_response": msg,
            "final_citations": [],
            "abstention_reason": f"verification_failed: {', '.join(issues)}",
            "handoff_recommended": True,
            "handoff_reason": "response_verification_or_provider_failure",
            "step_timings_ms": timings,
            "step_count": steps,
        }

    graph = StateGraph(AgentState)
    graph.add_node("normalize", normalize)
    graph.add_node("classify_intent", classify_intent)
    graph.add_node("risk_assessment", risk_assessment)
    graph.add_node("refuse", refuse_node)
    graph.add_node("handoff", handoff_node)
    graph.add_node("clarify", clarify_node)
    graph.add_node("retrieve", retrieve_node)
    graph.add_node("evaluate_evidence", evaluate_evidence)
    graph.add_node("abstain", abstain_node)
    graph.add_node("generate", generate_node)
    graph.add_node("verify", verify_node)
    graph.add_node("finalize", finalize_node)
    graph.add_node("verification_abstain", verification_abstain_node)

    graph.set_entry_point("normalize")
    graph.add_edge("normalize", "classify_intent")
    graph.add_edge("classify_intent", "risk_assessment")
    graph.add_conditional_edges(
        "risk_assessment",
        route_after_risk,
        {
            "refuse": "refuse",
            "handoff": "handoff",
            "clarify": "clarify",
            "retrieve": "retrieve",
        },
    )
    graph.add_edge("retrieve", "evaluate_evidence")
    graph.add_conditional_edges(
        "evaluate_evidence",
        route_after_evidence,
        {
            "generate": "generate",
            "abstain": "abstain",
        },
    )
    graph.add_edge("generate", "verify")
    graph.add_conditional_edges(
        "verify",
        route_after_verify,
        {
            "finalize": "finalize",
            "verification_abstain": "verification_abstain",
        },
    )
    for terminal in ("refuse", "handoff", "clarify", "abstain", "finalize", "verification_abstain"):
        graph.add_edge(terminal, END)

    return graph.compile()
