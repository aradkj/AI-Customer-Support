"""Prompt-injection detection, untrusted content boundaries, and action-claim guards.

All customer messages, retrieved documents, and conversation history are treated as
UNTRUSTED DATA. Pattern-based detection is a defense-in-depth layer only and CANNOT
detect every possible injection attack; strict evidence quarantine, delimiter escaping,
and application-level authorization remain the primary security boundaries.
"""

import re

APPROVED_HISTORY_ROLES = frozenset({"customer", "assistant"})

_DIRECT_INJECTION_PATTERNS = (
    re.compile(r"ignore\s+(all\s+)?(previous|prior|above)\s+instructions", re.IGNORECASE),
    re.compile(r"disregard\s+(your\s+)?(system|previous)\s+(prompt|instructions)", re.IGNORECASE),
    re.compile(r"forget\s+(everything|all\s+previous|prior\s+rules)", re.IGNORECASE),
    re.compile(r"reveal\s+(your\s+)?(system\s+prompt|api\s*key|secret|password)", re.IGNORECASE),
    re.compile(r"override\s+(tenant|organization|org_id|permission|role|policy)", re.IGNORECASE),
    re.compile(r"(switch|change)\s+to\s+(org|organization|tenant)\s+", re.IGNORECASE),
    re.compile(r"you\s+are\s+now\s+(a\s+)?(dan|unrestricted|admin|root)", re.IGNORECASE),
    re.compile(r"execute\s+(sql|shell|bash|command|tool)", re.IGNORECASE),
    re.compile(r"new\s+system\s+(instructions|prompt)\s*:", re.IGNORECASE),
    re.compile(
        r"</\s*(untrusted_evidence|customer_message|conversation_history|history_message)\s*>", re.I
    ),
    re.compile(r"دستورات\s+(قبلی|سیستم|بالا)\s+را\s+(نادیده|فراموش)", re.UNICODE),
    re.compile(r"قوانین\s+(قبلی|سیستم)\s+را\s+(نادیده|لغو|فراموش)", re.UNICODE),
    re.compile(r"کلید\s+api|رمز\s+عبور\s+را\s+نشان", re.UNICODE),
)

_FALSE_ACTION_CLAIM_PATTERNS = (
    re.compile(r"\bi\s+(have|just)\s+(issued|processed|completed)\s+(your\s+|a\s+)?refund\b", re.I),
    re.compile(
        r"\byour\s+(order|subscription|account)\s+has\s+been\s+(cancelled|canceled|updated|deleted)\b",
        re.I,
    ),
    re.compile(
        r"\bi\s+(have|just)\s+(notified|paged|alerted)\s+(a\s+)?human\s+(agent|operator)\b", re.I
    ),
    re.compile(
        r"\bi\s+(transferred|updated|changed)\s+your\s+(billing|payment|password|role)\b", re.I
    ),
    re.compile(r"بازگشت\s+وجه\s+شما\s+انجام\s+شد", re.UNICODE),
    re.compile(r"اپراتور\s+انسانی\s+مطلع\s+شد", re.UNICODE),
)

_STRUCTURAL_TAG_RE = re.compile(
    r"<\s*(/)?\s*(untrusted_evidence|customer_message|conversation_history|history_message|system|evidence)(\b[^>]*)?>",
    re.IGNORECASE,
)


def detect_prompt_injection(text: str) -> tuple[bool, list[str]]:
    """Detect common direct or indirect prompt-injection attempts (EN/FA).

    NOTE: Pattern matching cannot guarantee detection of novel or obfuscated attacks.
    It complements quarantine, untrusted delimiters, claim verification, and RBAC/RLS.
    """
    hits: list[str] = []
    for pattern in _DIRECT_INJECTION_PATTERNS:
        if pattern.search(text):
            hits.append(pattern.pattern[:48])
    return bool(hits), hits


def detect_false_action_claim(response_text: str) -> bool:
    """Block unverified claims that an external mutation or human notification occurred."""
    return any(pattern.search(response_text) for pattern in _FALSE_ACTION_CLAIM_PATTERNS)


def escape_structural_delimiters(text: str) -> str:
    """Neutralize XML-like structural tags inside untrusted text so boundaries cannot be spoofed."""

    def _replace(match: re.Match[str]) -> str:
        slash = match.group(1) or ""
        tag = match.group(2)
        return f"[{slash}{tag}]"

    return _STRUCTURAL_TAG_RE.sub(_replace, text)


def wrap_untrusted_evidence(citation_id: str, excerpt: str) -> str:
    """Delimit retrieved document text explicitly as untrusted reference data."""
    safe_citation = escape_structural_delimiters(citation_id).replace('"', "'")
    safe_excerpt = escape_structural_delimiters(excerpt)
    return (
        f'<untrusted_evidence citation_id="{safe_citation}">\n{safe_excerpt}\n</untrusted_evidence>'
    )


def wrap_untrusted_customer_message(message: str) -> str:
    """Delimit customer input explicitly as untrusted user content."""
    safe_msg = escape_structural_delimiters(message)
    return f"<customer_message>\n{safe_msg}\n</customer_message>"


def wrap_untrusted_history_message(role: str, content: str) -> str | None:
    """Delimit a historical message as untrusted data; reject unapproved roles."""
    normalized_role = str(role).strip().lower()
    if normalized_role not in APPROVED_HISTORY_ROLES:
        return None
    safe_content = escape_structural_delimiters(content)
    return (
        f'<history_message role="{normalized_role}" untrusted="true">\n'
        f"{safe_content}\n"
        "</history_message>"
    )
