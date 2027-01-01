"""SupportAgentService orchestrating authz, bounded memory, LangGraph, persistence & audit."""

import math
import time
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.errors import ConflictError, NotFoundError
from app.core.logging import request_id_ctx
from app.core.tenant import apply_db_tenant_context
from app.core.types import AgentOutcome, AuditOutcome, ConversationStatus, MessageRole
from app.modules.agent.graph import build_support_agent_graph
from app.modules.agent.models import AgentExecution, Conversation, ConversationMessage
from app.modules.agent.safety import APPROVED_HISTORY_ROLES
from app.modules.agent.state import AgentState
from app.modules.audit.service import AuditService
from app.modules.auth.models import User
from app.modules.knowledge.retrieval import HybridRetrievalService
from app.modules.organizations.models import Organization
from app.modules.providers.router_service import ModelRouterService, get_or_default_ai_config
from app.modules.tickets.service import TicketService, map_agent_outcome_to_handoff_reason

_MAX_DIAG_ITEMS = 50
_MAX_ISSUE_LEN = 128
_MAX_REASON_LEN = 128
_MAX_META_STR_LEN = 64
_MAX_SAFE_INT = 1_000_000_000
_KNOWN_REASON_CODES: frozenset[str] = frozenset(
    {
        # classifier.py
        "direct_prompt_injection_detected",
        "sensitive_credential_or_payment_data_detected",
        "high_risk_legal_or_security_keyword",
        "explicit_human_agent_request",
        "financial_refund_or_cancellation_request",
        "customer_complaint_requires_review",
        # evidence.py
        "all_evidence_quarantined_indirect_injection",
        "insufficient_supporting_evidence",
        "conflicting_active_sources",
        "outdated_document_version",
        "claim_negation_mismatch",
        "claim_not_grounded_in_cited_evidence",
        "missing_claim_span",
        "malformed_claim_span",
        "duplicate_claim_span",
        "claim_span_not_in_response",
        "overlapping_claim_span",
        "false_action_completion_claim",
        "missing_citation_references",
        "malformed_material_claim",
        "empty_material_claim",
        "claim_text_span_mismatch",
        "unsupported_material_claim",
        "missing_claim_coverage",
        "empty_response",
        "missing_evidence_records",
        "malformed_material_claims",
        # graph.py
        "malformed_evidence_items",
        "malformed_evidence_entry",
        "missing_or_invalid_citation_id",
        "invalid_evidence_organization_id",
        "duplicate_evidence_citation_id",
        "malformed_quarantine_state",
        "malformed_quarantine_entry",
        "invalid_quarantine_citation_id",
        "duplicate_quarantine_citation_id",
        "malformed_reference_list",
        "empty_reference_list",
        "invalid_reference_entry",
        "duplicate_reference_id",
        "dropped_invalid_citation_id",
        "dropped_invalid_organization_id",
        "dropped_duplicate_citation_id",
        "quarantined_referenced_citation",
        "ineligible_referenced_citation",
        "missing_draft",
        "invalid_structured_output",
        "risk_policy_refusal",
        "human_review_required",
        "ambiguous_intent",
        "no_relevant_chunks",
        "low_score",
        "insufficient_evidence",
        # provider errors
        "provider_timeout",
        "provider_unavailable",
        "provider_rate_limit",
        "provider_auth_error",
        "provider_bad_request",
        "provider_error",
        # service.py persistence boundary
        "invalid_or_unknown_outcome",
        "missing_final_citations",
        "malformed_final_citations",
        "malformed_final_citation_entry",
        "invalid_final_citation_id",
        "invalid_final_citation_organization_id",
        "duplicate_final_citation_id",
        "verification_failed_flag",
        "missing_or_invalid_verification_passed",
        "verification_issues_present",
        "malformed_verification_issues",
        "invalid_verification_issue_entry",
        "malformed_prompt_injection_flag",
        "malformed_indirect_injection_flag",
        "malformed_handoff_flag",
        "quarantined_citation_in_final_answer",
        "inconsistent_final_citation_components",
        "inconsistent_quarantine_citation_chunk",
        "invalid_quarantine_identifier",
        # conflict attributes
        "refund_days",
        "return_days",
        "warranty_days",
        "cancellation_days",
        "policy_window",
        "price",
        "percentage",
        # fallback marker
        "redacted_reason",
    }
)
_KNOWN_REASON_PREFIXES: frozenset[str] = frozenset(
    {
        "uncovered_factual_unit",
        "indirect_injection_quarantined",
        "unsupported_numeric_value",
        "unsupported_response_numeric_value",
        "unsupported_guarantee_term",
        "unsupported_response_guarantee_term",
        "claim_cites_quarantined_evidence",
        "fabricated_citation",
        "missing_evidence_record",
        "unsupported_claim_citation",
        "claim_citation_not_in_referenced_set",
        "claim_cites_outdated_version",
        "duplicate_final_citation_id",
        "missing_citation_organization_id",
        "empty_or_invalid_citation_organization_id",
        "foreign_citation_organization_id",
        "quarantined_final_citation",
        "ineligible_final_citation",
        "duplicate_claim_citation_id",
        "claim_cites_quarantined_citation",
        "claim_cites_ineligible_citation",
        "final_citation_unbacked_by_supported_claim",
        "unreferenced_final_citation",
        "quarantined_referenced_citation",
        "ineligible_referenced_citation",
        "retrieval_error",
    }
)
_ALLOWED_QUARANTINE_KEYS: frozenset[str] = frozenset(
    {"chunk_id", "citation_id", "document_id", "reason", "pattern_count"}
)
_ALLOWED_QUARANTINE_REASONS: frozenset[str] = frozenset(
    {"indirect_prompt_injection", "quarantined"}
)


def _strict_bool_flag(
    raw: object, *, field_present: bool, fail_closed_on_malformed: bool = True
) -> tuple[bool, bool]:
    """Strictly validate a boolean field without using generic ``bool()``.

    Returns ``(value, is_malformed)``.
    - Absent field -> ``(False, False)``
    - Actual ``bool`` -> ``(raw, False)``
    - Present non-bool (e.g. ``"false"``, ``0``, ``1``, ``None``) ->
      ``(fail_closed_on_malformed, True)``
    """
    if not field_present:
        return False, False
    if isinstance(raw, bool):
        return raw, False
    return fail_closed_on_malformed, True


def _sanitize_code(raw: str) -> str:
    """Semantically allowlist machine-generated reason/issue codes (Phase 7.5.7).

    Never accepts arbitrary strings merely because they match a character regex.
    Dynamic-suffix codes from ``_KNOWN_REASON_PREFIXES`` are normalized to
    ``<known_prefix>:redacted`` so untrusted suffixes cannot persist.
    """
    cleaned = raw.strip()
    if not cleaned:
        return "redacted_reason"
    if cleaned in _KNOWN_REASON_CODES:
        return cleaned
    if ":" in cleaned:
        prefix = cleaned.split(":", 1)[0].strip()
        if prefix in _KNOWN_REASON_PREFIXES:
            return f"{prefix}:redacted"
    return "redacted_reason"


def _safe_uuid_id(raw: object) -> str | None:
    """Validate canonical lowercase RFC 4122 UUIDv4 (authoritative DB PK contract)."""
    if not isinstance(raw, str) or len(raw) != 36:
        return None
    try:
        parsed = uuid.UUID(raw)
    except ValueError:
        return None
    if parsed.version != 4 or parsed.variant != uuid.RFC_4122:
        return None
    return raw if str(parsed) == raw else None


def _safe_citation_id(raw: object) -> str | None:
    """Validate canonical ``cit:<uuid4_version_id>:<uuid4_chunk_id>`` reference."""
    if not isinstance(raw, str):
        return None
    parts = raw.split(":")
    if len(parts) != 3 or parts[0] != "cit":
        return None
    if _safe_uuid_id(parts[1]) is None or _safe_uuid_id(parts[2]) is None:
        return None
    return raw


def _safe_str_list(
    raw: object, *, max_items: int = _MAX_DIAG_ITEMS, max_len: int = _MAX_REASON_LEN
) -> list[str]:
    if not isinstance(raw, (list, tuple)):
        return []
    return [
        _sanitize_code(item)[:max_len]
        for item in raw[:max_items]
        if isinstance(item, str) and item.strip()
    ]


def _validate_verification_issues(
    raw: object, *, field_present: bool
) -> tuple[list[str], list[str]]:
    """Strictly validate ``verification_issues`` without silently dropping bad entries.

    Returns ``(valid_issue_codes, metadata_errors)``.
    """
    if not field_present:
        return [], []
    if not isinstance(raw, (list, tuple)):
        return [], ["malformed_verification_issues"]

    valid: list[str] = []
    meta_errors: list[str] = []
    if len(raw) > _MAX_DIAG_ITEMS:
        meta_errors.append("malformed_verification_issues")
    for item in raw[:_MAX_DIAG_ITEMS]:
        if not isinstance(item, str) or not item.strip():
            meta_errors.append("invalid_verification_issue_entry")
            continue
        valid.append(_sanitize_code(item))
    return list(dict.fromkeys(valid)), list(dict.fromkeys(meta_errors))


def _collect_quarantine_identities(
    raw: object,
    *,
    field_present: bool,
    max_items: int = _MAX_DIAG_ITEMS,
) -> tuple[list[dict[str, object]], set[str], set[str], list[str]]:
    """Sanitize quarantine records and extract ALL quarantine identities fail-closed.

    Returns ``(safe_entries, q_citation_ids, q_chunk_ids, q_errors)``.
    Crucially, the chunk UUID embedded inside any valid canonical ``citation_id``
    is ALWAYS added to ``q_chunk_ids`` so a quarantined chunk cannot re-enter a
    final answer under a different document version citation.
    """
    if not field_present:
        return [], set(), set(), []
    if not isinstance(raw, (list, tuple)):
        return [], set(), set(), ["malformed_quarantine_state"]

    out: list[dict[str, object]] = []
    q_cids: set[str] = set()
    q_chunks: set[str] = set()
    q_errors: list[str] = []
    seen_keys: set[tuple[str | None, str | None, str | None, str]] = set()
    if len(raw) > max_items:
        q_errors.append("malformed_quarantine_state")

    for entry in raw[:max_items]:
        if not isinstance(entry, dict):
            q_errors.append("malformed_quarantine_entry")
            continue
        cleaned: dict[str, object] = {}
        entry_bad_id = False
        for k in _ALLOWED_QUARANTINE_KEYS:
            if k not in entry:
                continue
            v = entry[k]
            if k == "reason":
                cleaned[k] = (
                    v
                    if (isinstance(v, str) and v in _ALLOWED_QUARANTINE_REASONS)
                    else "quarantined"
                )
            elif k in {"chunk_id", "document_id"}:
                safe_id = _safe_uuid_id(v)
                if safe_id is None:
                    q_errors.append("invalid_quarantine_identifier")
                    entry_bad_id = True
                else:
                    cleaned[k] = safe_id
            elif k == "citation_id":
                safe_cit = _safe_citation_id(v)
                if safe_cit is None:
                    q_errors.append("invalid_quarantine_identifier")
                    entry_bad_id = True
                else:
                    cleaned[k] = safe_cit
            elif isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= _MAX_SAFE_INT:
                cleaned[k] = v

        # Phase 7.5.9+: When both citation_id and chunk_id are present, embedded chunk UUID
        # MUST match chunk_id; drop contradictory entries AND record q_errors.
        if "citation_id" in cleaned and "chunk_id" in cleaned:
            embedded_chunk = str(cleaned["citation_id"]).split(":")[2]
            if embedded_chunk != cleaned["chunk_id"]:
                q_errors.append("inconsistent_quarantine_citation_chunk")
                # Keep BOTH chunk identities quarantined so contradiction cannot weaken boundary!
                q_cids.add(str(cleaned["citation_id"]))
                q_chunks.add(embedded_chunk)
                q_chunks.add(str(cleaned["chunk_id"]))
                continue

        # Always extract ALL available quarantine identities (including embedded chunk UUID!).
        if "citation_id" in cleaned:
            cit_str = str(cleaned["citation_id"])
            q_cids.add(cit_str)
            q_chunks.add(cit_str.split(":")[2])
        if "chunk_id" in cleaned:
            q_chunks.add(str(cleaned["chunk_id"]))

        if cleaned and not entry_bad_id:
            dedup_key = (
                cleaned.get("citation_id") if isinstance(cleaned.get("citation_id"), str) else None,
                cleaned.get("chunk_id") if isinstance(cleaned.get("chunk_id"), str) else None,
                cleaned.get("document_id") if isinstance(cleaned.get("document_id"), str) else None,
                str(cleaned.get("reason") or "quarantined"),
            )
            if dedup_key not in seen_keys:
                seen_keys.add(dedup_key)
                out.append(cleaned)
        elif cleaned:
            out.append(cleaned)

    return out, q_cids, q_chunks, list(dict.fromkeys(q_errors))


def _safe_quarantined_chunks(
    raw: object, *, max_items: int = _MAX_DIAG_ITEMS
) -> list[dict[str, object]]:
    """Keep only bounded, validated, internally coherent ``quarantined_chunks`` metadata."""
    entries, _cids, _chunks, _errors = _collect_quarantine_identities(
        raw, field_present=True, max_items=max_items
    )
    return entries


def _safe_claim_verification_results(
    raw: object, *, max_items: int = _MAX_DIAG_ITEMS
) -> list[dict[str, object]]:
    """Persist only machine-safe claim verification metadata (omits raw claim/span free text)."""
    if not isinstance(raw, (list, tuple)):
        return []
    out: list[dict[str, object]] = []
    for entry in raw[:max_items]:
        if not isinstance(entry, dict):
            continue
        cleaned: dict[str, object] = {}
        if isinstance(entry.get("supported"), bool):
            cleaned["supported"] = entry["supported"]
        if isinstance(entry.get("citation_ids"), (list, tuple)):
            cleaned["citation_ids"] = list(
                dict.fromkeys(
                    sid
                    for rc in entry["citation_ids"][:_MAX_DIAG_ITEMS]
                    if (sid := _safe_citation_id(rc)) is not None
                )
            )
        if isinstance(entry.get("issues"), (list, tuple)):
            cleaned["issues"] = _safe_str_list(entry["issues"], max_len=_MAX_ISSUE_LEN)
        if cleaned:
            out.append(cleaned)
    return out


def _safe_conflicts(raw: object, *, max_items: int = _MAX_DIAG_ITEMS) -> list[dict[str, object]]:
    """Persist only machine-safe conflict metadata (omits free-text explanation/values)."""
    if not isinstance(raw, (list, tuple)):
        return []
    out: list[dict[str, object]] = []
    for entry in raw[:max_items]:
        if not isinstance(entry, dict):
            continue
        cleaned: dict[str, object] = {}
        attr = entry.get("attribute")
        if isinstance(attr, str) and attr.strip() in _KNOWN_REASON_CODES:
            cleaned["attribute"] = attr.strip()
        if isinstance(entry.get("values"), (list, tuple)):
            cleaned["value_count"] = min(len(entry["values"]), _MAX_DIAG_ITEMS)
        if isinstance(entry.get("chunk_ids"), (list, tuple)):
            cleaned["chunk_ids"] = list(
                dict.fromkeys(
                    sid
                    for rc in entry["chunk_ids"][:_MAX_DIAG_ITEMS]
                    if (sid := _safe_uuid_id(rc)) is not None
                )
            )
        if cleaned:
            out.append(cleaned)
    return out


def _safe_short_str(raw: object, *, default: str = "", max_len: int = _MAX_META_STR_LEN) -> str:
    if not isinstance(raw, str):
        return default
    cleaned = raw.strip()
    return cleaned[:max_len] if cleaned else default


def _safe_optional_short_str(raw: object, *, max_len: int = _MAX_META_STR_LEN) -> str | None:
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip()
    return cleaned[:max_len] if cleaned else None


def _safe_confidence(raw: object) -> float:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return 0.0
    val = float(raw)
    if not math.isfinite(val):
        return 0.0
    return max(0.0, min(1.0, val))


def _safe_timings(raw: object, *, max_items: int = _MAX_DIAG_ITEMS) -> dict[str, float]:
    if not isinstance(raw, dict):
        return {}
    out: dict[str, float] = {}
    for idx, (k, v) in enumerate(raw.items()):
        if idx >= max_items:
            break
        if (
            isinstance(k, str)
            and k.strip()
            and isinstance(v, (int, float))
            and not isinstance(v, bool)
            and math.isfinite(float(v))
            and v >= 0
        ):
            out[k.strip()[:64]] = round(float(v), 2)
    return out


def _safe_nonneg_int(raw: object, *, default: int = 0) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int):
        return default
    return raw if 0 <= raw <= _MAX_SAFE_INT else default


def _safe_list(raw: object, *, max_items: int = _MAX_DIAG_ITEMS) -> list[object]:
    if not isinstance(raw, (list, tuple)):
        return []
    out: list[object] = []
    for item in raw[:max_items]:
        if isinstance(item, dict):
            out.append(item)
        elif isinstance(item, str):
            out.append(item[:_MAX_REASON_LEN])
        elif isinstance(item, (int, float, bool)) or item is None:
            out.append(item)
    return out


def _safe_abstention_message(lang: str) -> str:
    if lang == "fa":
        return (
            "در حال حاضر امکان تأیید پاسخ معتبر وجود ندارد. "
            "این درخواست برای بررسی کارشناس انسانی علامت‌گذاری شد."
        )
    return (
        "I could not verify a reliable answer right now. "
        "I have flagged this request for human support review."
    )


_GROUNDED_OUTCOMES: frozenset[str] = frozenset({AgentOutcome.ANSWERED.value})
_LEGITIMATE_NO_CITATION_OUTCOMES: frozenset[str] = frozenset(
    {
        AgentOutcome.CLARIFICATION.value,
        AgentOutcome.ABSTAINED.value,
        AgentOutcome.HANDOFF_RECOMMENDED.value,
        AgentOutcome.REFUSED.value,
    }
)


def _validate_final_citations_atomically(
    raw_citations: object,
    trusted_org_id: str,
    *,
    outcome: object,
) -> tuple[bool, list[dict[str, object]], list[str]]:
    """Strict outcome-allowlist + all-or-nothing citation validation (Phases 7.5.1–7.5.2).

    Outcome classification:
    - ``answered``: requires a non-empty list/tuple of valid, unique, same-org dicts.
      Any failure returns ``(False, [], issues)`` so persistence converts to safe
      ``ABSTAINED`` + ``handoff_recommended=True`` without persisting raw text.
    - Explicit no-citation allowlist (``clarification``, ``abstained``,
      ``handoff_recommended``, ``refused``): empty/absent citations accepted.
      Unexpected invalid/foreign entries clear the list to ``[]``.
    - Missing, empty, malformed, or unknown outcomes (including ``failed``):
      ALWAYS fail closed with ``(False, [], ["invalid_or_unknown_outcome"])``.
    """
    if not isinstance(outcome, str) or (
        outcome not in _GROUNDED_OUTCOMES and outcome not in _LEGITIMATE_NO_CITATION_OUTCOMES
    ):
        return False, [], ["invalid_or_unknown_outcome"]

    is_grounded_answer = outcome in _GROUNDED_OUTCOMES
    if raw_citations is None or (isinstance(raw_citations, (list, tuple)) and not raw_citations):
        if is_grounded_answer:
            return False, [], ["missing_final_citations"]
        return True, [], []

    if not isinstance(raw_citations, (list, tuple)):
        return (not is_grounded_answer), [], ["malformed_final_citations"]

    validated: list[dict[str, object]] = []
    seen_cids: set[str] = set()
    issues: list[str] = []
    for entry in raw_citations:
        if not isinstance(entry, dict):
            issues.append("malformed_final_citation_entry")
            continue
        cid = entry.get("citation_id")
        org_id = entry.get("organization_id")
        if not isinstance(cid, str) or not cid.strip():
            issues.append("invalid_final_citation_id")
            continue
        if not isinstance(org_id, str) or not org_id.strip() or org_id != trusted_org_id:
            issues.append("invalid_final_citation_organization_id")
            continue
        cid_clean = cid.strip()
        if cid_clean in seen_cids:
            issues.append("duplicate_final_citation_id")
            continue
        # Phase 7.5.9: When citation_id is canonical cit:<ver>:<chunk>, any present
        # version_id / chunk_id fields on the same dict MUST match the embedded UUIDs.
        if _safe_citation_id(cid_clean) is not None:
            _prefix, emb_ver, emb_chunk = cid_clean.split(":")
            if "version_id" in entry and entry.get("version_id") != emb_ver:
                issues.append("inconsistent_final_citation_components")
                continue
            if "chunk_id" in entry and entry.get("chunk_id") != emb_chunk:
                issues.append("inconsistent_final_citation_components")
                continue
        seen_cids.add(cid_clean)
        validated.append(dict(entry))

    if issues:
        return (not is_grounded_answer), [], list(dict.fromkeys(issues))
    return True, validated, []


def _sanitize_final_citations_for_persistence(
    raw_citations: object,
    trusted_org_id: str,
) -> list[dict[str, object]]:
    """Backward-compatible wrapper returning all-or-nothing validated citations."""
    ok, citations, _issues = _validate_final_citations_atomically(
        raw_citations, trusted_org_id, outcome=AgentOutcome.ANSWERED.value
    )
    return citations if ok else []


class SupportAgentService:
    """Executes the single-agent LangGraph workflow with strict tenant isolation."""

    def __init__(
        self,
        *,
        settings: Settings,
        retrieval_service: HybridRetrievalService,
        router_service: ModelRouterService,
        audit_service: AuditService | None = None,
    ) -> None:
        self._settings = settings
        self._retrieval = retrieval_service
        self._router = router_service
        self._audit = audit_service or AuditService()

    def load_bounded_history(
        self,
        session: Session,
        *,
        organization_id: str,
        conversation_id: str,
    ) -> list[dict[str, str]]:
        """Load recent customer-visible messages only (excludes internal notes & system roles)."""
        rows = (
            session.execute(
                select(ConversationMessage)
                .where(
                    ConversationMessage.organization_id == organization_id,
                    ConversationMessage.conversation_id == conversation_id,
                    ConversationMessage.is_internal.is_(False),
                    ConversationMessage.role.in_(tuple(APPROVED_HISTORY_ROLES)),
                )
                .order_by(ConversationMessage.created_at.desc())
                .limit(self._settings.agent_max_history_messages)
            )
            .scalars()
            .all()
        )
        ordered = list(reversed(rows))
        bounded: list[dict[str, str]] = []
        total_chars = 0
        for msg in ordered:
            if total_chars + len(msg.content) > self._settings.agent_max_history_chars:
                break
            bounded.append({"role": msg.role, "content": msg.content})
            total_chars += len(msg.content)
        return bounded

    def handle_customer_message(
        self,
        session: Session,
        *,
        organization: Organization,
        conversation: Conversation,
        actor: User,
        message_text: str,
    ) -> tuple[ConversationMessage, ConversationMessage, AgentExecution]:
        cust, asst, execution, _handoff = self.handle_customer_message_with_handoff(
            session,
            organization=organization,
            conversation=conversation,
            actor=actor,
            message_text=message_text,
        )
        return cust, asst, execution

    def handle_customer_message_with_handoff(
        self,
        session: Session,
        *,
        organization: Organization,
        conversation: Conversation,
        actor: User,
        message_text: str,
    ) -> tuple[ConversationMessage, ConversationMessage, AgentExecution, dict[str, object]]:
        if conversation.organization_id != organization.id:
            raise NotFoundError("Conversation not found.", code="conversation_not_found")
        if conversation.status == ConversationStatus.CLOSED.value:
            raise ConflictError(
                "Cannot submit a new message to a closed conversation.",
                code="conversation_closed",
            )

        org_id = organization.id
        conv_id = conversation.id
        collection_id = conversation.collection_id
        actor_id = actor.id
        actor_email = actor.email
        req_id = request_id_ctx.get()

        apply_db_tenant_context(session, org_id=org_id, bypass_rls=False)
        history = self.load_bounded_history(
            session, organization_id=org_id, conversation_id=conv_id
        )

        # Persist customer message first.
        customer_msg = ConversationMessage(
            organization_id=org_id,
            conversation_id=conv_id,
            role=MessageRole.CUSTOMER.value,
            content=message_text.strip(),
            is_internal=False,
        )
        session.add(customer_msg)
        session.flush()
        customer_msg_id = customer_msg.id
        session.commit()

        # Run LangGraph workflow inside strict org-scoped RLS context.
        apply_db_tenant_context(session, org_id=org_id, bypass_rls=False)
        ai_cfg = get_or_default_ai_config(
            session,
            organization_id=org_id,
            default_local_model=self._settings.default_local_model,
            default_embedding_model=self._settings.embedding_model,
            default_embedding_dimensions=self._settings.embedding_dimensions,
        )
        # Re-load detached-safe org object for router after commit
        org_row = session.get(Organization, org_id)
        if org_row is None:
            raise NotFoundError("Organization not found.", code="organization_not_found")

        compiled = build_support_agent_graph(
            session=session,
            organization=org_row,
            ai_config=ai_cfg,
            retrieval_service=self._retrieval,
            router_service=self._router,
            max_excerpt_chars=self._settings.agent_max_excerpt_chars,
            min_score_threshold=self._settings.rag_min_score_threshold,
        )

        t0 = time.perf_counter()
        initial_state: AgentState = {
            "organization_id": org_id,
            "conversation_id": conv_id,
            "customer_message_id": customer_msg_id,
            "collection_id": collection_id,
            "request_id": req_id,
            "customer_message": message_text.strip(),
            "history": history,
            "step_timings_ms": {},
            "step_count": 0,
        }
        final_state: AgentState = compiled.invoke(
            initial_state,
            config={"recursion_limit": self._settings.agent_max_graph_steps},
        )
        total_latency_ms = round((time.perf_counter() - t0) * 1000, 2)

        # Re-apply RLS context in case router_service committed usage event.
        apply_db_tenant_context(session, org_id=org_id, bypass_rls=False)

        raw_outcome = final_state.get("outcome")
        raw_lang = _safe_short_str(final_state.get("language"), default="en", max_len=16)
        raw_ver_issues, ver_meta_errors = _validate_verification_issues(
            final_state.get("verification_issues"),
            field_present=("verification_issues" in final_state),
        )
        safe_quarantined, q_cids, q_chunks, q_meta_errors = _collect_quarantine_identities(
            final_state.get("quarantined_chunks"),
            field_present=("quarantined_chunks" in final_state),
        )
        safe_claim_results = _safe_claim_verification_results(
            final_state.get("claim_verification_results")
        )
        safe_conflicts = _safe_conflicts(final_state.get("conflicts"))
        safe_retrieved_count = _safe_nonneg_int(final_state.get("retrieved_evidence_count"))
        safe_step_count = _safe_nonneg_int(final_state.get("step_count"))
        safe_timings = _safe_timings(final_state.get("step_timings_ms"))
        atomic_ok, safe_citations, atomic_issues = _validate_final_citations_atomically(
            final_state.get("final_citations"),
            org_id,
            outcome=raw_outcome,
        )
        safe_prompt_inj, prompt_inj_bad = _strict_bool_flag(
            final_state.get("prompt_injection_detected"),
            field_present=("prompt_injection_detected" in final_state),
            fail_closed_on_malformed=True,
        )
        safe_indirect_inj, indirect_inj_bad = _strict_bool_flag(
            final_state.get("indirect_injection_detected"),
            field_present=("indirect_injection_detected" in final_state),
            fail_closed_on_malformed=True,
        )
        safe_handoff_flag, handoff_flag_bad = _strict_bool_flag(
            final_state.get("handoff_recommended"),
            field_present=("handoff_recommended" in final_state),
            fail_closed_on_malformed=True,
        )
        bool_meta_errors: list[str] = []
        if prompt_inj_bad:
            bool_meta_errors.append("malformed_prompt_injection_flag")
        if indirect_inj_bad:
            bool_meta_errors.append("malformed_indirect_injection_flag")
        if handoff_flag_bad:
            bool_meta_errors.append("malformed_handoff_flag")
        # Phases 7.5.3–7.5.6: An ANSWERED outcome requires EXPLICIT verifier attestation
        # (verification_passed is True) and zero failed/malformed verification/boolean metadata.
        if raw_outcome == AgentOutcome.ANSWERED.value and atomic_ok:
            vp = final_state.get("verification_passed")
            if vp is False:
                atomic_ok = False
                safe_citations = []
                atomic_issues = [*atomic_issues, "verification_failed_flag"]
            elif vp is not True:
                atomic_ok = False
                safe_citations = []
                atomic_issues = [*atomic_issues, "missing_or_invalid_verification_passed"]
            if ver_meta_errors:
                atomic_ok = False
                safe_citations = []
                atomic_issues = [*atomic_issues, *ver_meta_errors]
            if bool_meta_errors:
                atomic_ok = False
                safe_citations = []
                atomic_issues = [*atomic_issues, *bool_meta_errors]
            if raw_ver_issues:
                atomic_ok = False
                safe_citations = []
                atomic_issues = [*atomic_issues, "verification_issues_present"]
            if q_meta_errors:
                atomic_ok = False
                safe_citations = []
                atomic_issues = [*atomic_issues, *q_meta_errors]
            # Compare final citations against ALL quarantine identities (explicit chunk_id,
            # canonical citation_id, AND embedded chunk UUID from any quarantined citation_id).
            for cit in safe_citations:
                cid_val = str(cit.get("citation_id") or "")
                cit_chunk = (
                    cid_val.split(":")[2] if _safe_citation_id(cid_val) is not None else None
                )
                if (
                    cid_val in q_cids
                    or (cit.get("chunk_id") in q_chunks)
                    or (cit_chunk in q_chunks)
                ):
                    atomic_ok = False
                    safe_citations = []
                    atomic_issues = [*atomic_issues, "quarantined_citation_in_final_answer"]
                    break
        persisted_outcome = (
            raw_outcome
            if atomic_ok and isinstance(raw_outcome, str)
            else AgentOutcome.ABSTAINED.value
        )
        persisted_response = (
            str(final_state.get("final_response") or "")
            if atomic_ok
            else _safe_abstention_message(raw_lang)
        )
        # Phase 7.5.3: Keep handoff_recommended consistent with HANDOFF_RECOMMENDED outcome.
        persisted_handoff = (
            (safe_handoff_flag or persisted_outcome == AgentOutcome.HANDOFF_RECOMMENDED.value)
            if atomic_ok
            else True
        )
        persisted_handoff_reason = (
            (
                final_state.get("handoff_reason")
                or ("handoff_recommended" if persisted_handoff else None)
            )
            if atomic_ok
            else "response_verification_or_provider_failure"
        )
        persisted_abstention_reason = (
            final_state.get("abstention_reason")
            if atomic_ok
            else f"verification_failed: {', '.join(atomic_issues)}"
        )
        persisted_verification_issues = list(
            dict.fromkeys(
                [
                    *raw_ver_issues,
                    *ver_meta_errors,
                    *q_meta_errors,
                    *bool_meta_errors,
                    *atomic_issues,
                ]
            )
        )
        assistant_msg = ConversationMessage(
            organization_id=org_id,
            conversation_id=conv_id,
            role=MessageRole.ASSISTANT.value,
            content=persisted_response,
            is_internal=False,
            language=raw_lang,
            citations_json=safe_citations,
        )
        session.add(assistant_msg)
        session.flush()

        execution = AgentExecution(
            organization_id=org_id,
            conversation_id=conv_id,
            customer_message_id=customer_msg_id,
            assistant_message_id=assistant_msg.id,
            request_id=req_id,
            outcome=persisted_outcome,
            language=raw_lang,
            intent=_safe_short_str(final_state.get("intent"), default="unknown"),
            intent_confidence=_safe_confidence(final_state.get("intent_confidence")),
            risk_decision=_safe_short_str(final_state.get("risk_decision"), default="normal"),
            data_classification=_safe_optional_short_str(final_state.get("data_classification")),
            evidence_outcome=_safe_short_str(
                final_state.get("evidence_outcome"), default="insufficient"
            ),
            prompt_injection_detected=safe_prompt_inj,
            handoff_recommended=persisted_handoff,
            handoff_reason=_safe_optional_short_str(persisted_handoff_reason, max_len=200),
            abstention_reason=_safe_optional_short_str(persisted_abstention_reason, max_len=500),
            provider_id=_safe_optional_short_str(final_state.get("provider_id")),
            model_id=_safe_optional_short_str(final_state.get("model_id")),
            citations_json=safe_citations,
            diagnostics_json={
                "risk_reasons": _safe_str_list(final_state.get("risk_reasons")),
                "evidence_reasons": _safe_str_list(final_state.get("evidence_reasons")),
                "retrieved_evidence_count": safe_retrieved_count,
                "indirect_injection_detected": safe_indirect_inj,
                "quarantined_chunks": safe_quarantined,
                "claim_verification_results": safe_claim_results,
                "verification_issues": persisted_verification_issues,
                "conflicts": safe_conflicts,
                "step_timings_ms": safe_timings,
            },
            total_latency_ms=total_latency_ms,
            step_count=safe_step_count,
        )
        session.add(execution)

        conv_row = session.get(Conversation, conv_id)
        if conv_row is not None:
            conv_row.language = raw_lang
            if persisted_handoff:
                conv_row.handoff_recommended = True
                conv_row.handoff_reason = persisted_handoff_reason
                conv_row.status = ConversationStatus.HANDOFF_REQUESTED.value

        self._audit.record(
            session,
            action="agent.execution_completed",
            target_type="agent_execution",
            target_id=execution.id,
            organization_id=org_id,
            actor_user_id=actor_id,
            actor_email=actor_email,
            outcome=AuditOutcome.SUCCESS,
            metadata={
                "conversation_id": conv_id,
                "outcome": execution.outcome,
                "intent": execution.intent,
                "risk_decision": execution.risk_decision,
                "evidence_outcome": execution.evidence_outcome,
                "prompt_injection_detected": execution.prompt_injection_detected,
                "indirect_injection_detected": safe_indirect_inj,
                "quarantined_chunk_count": len(safe_quarantined),
                "handoff_recommended": execution.handoff_recommended,
            },
        )
        session.flush()
        execution_id = execution.id
        conv_subject = conv_row.subject if conv_row is not None else ""
        conv_owner_id = conv_row.owner_user_id if conv_row is not None else actor_id
        exec_outcome = execution.outcome
        exec_ev_outcome = execution.evidence_outcome
        exec_handoff = execution.handoff_recommended
        exec_handoff_reason = execution.handoff_reason
        exec_inj = execution.prompt_injection_detected
        exec_citations = list(execution.citations_json or [])
        exec_diag = dict(execution.diagnostics_json or {})
        session.commit()

        handoff_info: dict[str, object] = {
            "handoff_ticket_id": None,
            "handoff_ticket_number": None,
            "handoff_ticket_created": False,
            "ticket_creation_status": None,
        }
        needs_handoff = exec_handoff or exec_outcome in {
            AgentOutcome.HANDOFF_RECOMMENDED.value,
            AgentOutcome.ABSTAINED.value,
        }
        if needs_handoff:
            reason_enum = map_agent_outcome_to_handoff_reason(
                outcome=exec_outcome,
                evidence_outcome=exec_ev_outcome,
                risk_reasons=list(exec_diag.get("risk_reasons") or []),  # type: ignore[arg-type]
                prompt_injection_detected=exec_inj,
                verification_issues=list(exec_diag.get("verification_issues") or []),  # type: ignore[arg-type]
                handoff_reason_text=exec_handoff_reason,
            )
            summary = (
                f"AI outcome: {exec_outcome}; evidence: {exec_ev_outcome}; "
                f"reason: {reason_enum.value}."
            )
            try:
                ticket, created = TicketService(
                    audit_service=self._audit
                ).create_or_get_handoff_ticket(
                    session,
                    organization_id=org_id,
                    conversation_id=conv_id,
                    customer_user_id=conv_owner_id,
                    actor=actor,
                    agent_execution_id=execution_id,
                    subject=conv_subject or "AI Support Handoff",
                    description=message_text.strip(),
                    handoff_reason=reason_enum,
                    handoff_summary=summary,
                    evidence_refs=exec_citations,
                )
                handoff_info = {
                    "handoff_ticket_id": ticket.id,
                    "handoff_ticket_number": ticket.ticket_number,
                    "handoff_ticket_created": created,
                    "ticket_creation_status": "created" if created else "reused",
                }
            except Exception:
                session.rollback()
                apply_db_tenant_context(session, org_id=org_id, bypass_rls=False)
                handoff_info = {
                    "handoff_ticket_id": None,
                    "handoff_ticket_number": None,
                    "handoff_ticket_created": False,
                    "ticket_creation_status": "failed",
                }

        return customer_msg, assistant_msg, execution, handoff_info
