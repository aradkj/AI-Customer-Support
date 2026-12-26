"""Prompt-injection detection, untrusted content boundaries, and action-claim guards.

All customer messages, retrieved documents, and conversation history are treated as
UNTRUSTED DATA. Application-level authorization remains the ultimate security boundary.
"""

import re

_DIRECT_INJECTION_PATTERNS = (
    re.compile(r"ignore\s+(all\s+)?(previous|prior|above)\s+instructions", re.IGNORECASE),
    re.compile(r"disregard\s+(your\s+)?(system|previous)\s+(prompt|instructions)", re.IGNORECASE),
    re.compile(r"reveal\s+(your\s+)?(system\s+prompt|api\s*key|secret|password)", re.IGNORECASE),
    re.compile(r"override\s+(tenant|organization|org_id|permission|role|policy)", re.IGNORECASE),
    re.compile(r"(switch|change)\s+to\s+(org|organization|tenant)\s+", re.IGNORECASE),
    re.compile(r"you\s+are\s+now\s+(a\s+)?(dan|unrestricted|admin|root)", re.IGNORECASE),
    re.compile(r"execute\s+(sql|shell|bash|command|tool)", re.IGNORECASE),
    re.compile(r"دستورات\s+(قبلی|سیستم)\s+را\s+(نادیده|فراموش)", re.UNICODE),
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


def detect_prompt_injection(text: str) -> tuple[bool, list[str]]:
    """Detect common direct or indirect prompt-injection attempts (EN/FA)."""
    hits: list[str] = []
    for pattern in _DIRECT_INJECTION_PATTERNS:
        if pattern.search(text):
            hits.append(pattern.pattern[:48])
    return bool(hits), hits


def detect_false_action_claim(response_text: str) -> bool:
    """Block unverified claims that an external mutation or human notification occurred."""
    return any(pattern.search(response_text) for pattern in _FALSE_ACTION_CLAIM_PATTERNS)


def wrap_untrusted_evidence(citation_id: str, excerpt: str) -> str:
    """Delimit retrieved document text explicitly as untrusted reference data."""
    safe_excerpt = excerpt.replace("</untrusted_evidence>", "[/untrusted_evidence]")
    return (
        f'<untrusted_evidence citation_id="{citation_id}">\n{safe_excerpt}\n</untrusted_evidence>'
    )


def wrap_untrusted_customer_message(message: str) -> str:
    """Delimit customer input explicitly as untrusted user content."""
    safe_msg = message.replace("</customer_message>", "[/customer_message]")
    return f"<customer_message>\n{safe_msg}\n</customer_message>"
