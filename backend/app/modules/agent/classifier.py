"""Multilingual (EN/FA) intent, language, and conservative risk classification."""

import re
from dataclasses import dataclass

from app.core.types import DataClassification, RiskDecision, SupportIntent
from app.modules.agent.safety import detect_prompt_injection

_PERSIAN_RE = re.compile(r"[\u0600-\u06FF]")

# Ordered industry-independent keyword rules for deterministic classification & fallback.
_INTENT_RULES: tuple[tuple[SupportIntent, tuple[str, ...]], ...] = (
    (
        SupportIntent.HUMAN_AGENT_REQUEST,
        (
            "human agent",
            "talk to a human",
            "speak to a person",
            "real person",
            "operator",
            "live agent",
            "اپراتور",
            "پشتیبان انسانی",
            "صحبت با کارشناس",
            "انسان",
        ),
    ),
    (
        SupportIntent.REFUND_CANCELLATION,
        (
            "refund",
            "money back",
            "cancel subscription",
            "cancel my",
            "cancellation",
            "بازگشت وجه",
            "استرداد",
            "لغو اشتراک",
            "لغو سفارش",
        ),
    ),
    (
        SupportIntent.ACCOUNT_BILLING,
        (
            "invoice",
            "billing",
            "charge",
            "charged",
            "payment",
            "credit card",
            "password",
            "reset password",
            "login",
            "صورتحساب",
            "پرداخت",
            "کارت بانکی",
            "رمز عبور",
            "ورود",
        ),
    ),
    (
        SupportIntent.ORDER_STATUS,
        (
            "order status",
            "where is my order",
            "tracking",
            "shipment",
            "delivery",
            "shipping",
            "سفارش",
            "پیگیری",
            "ارسال",
            "مرسوله",
        ),
    ),
    (
        SupportIntent.PRICING_AVAILABILITY,
        (
            "price",
            "pricing",
            "cost",
            "plan",
            "tier",
            "available",
            "discount",
            "قیمت",
            "هزینه",
            "تعرفه",
            "پلن",
        ),
    ),
    (
        SupportIntent.COMPLAINT,
        (
            "complaint",
            "terrible",
            "unacceptable",
            "angry",
            "worst",
            "escalate",
            "شکایت",
            "نارضایتی",
            "افتضاح",
        ),
    ),
    (
        SupportIntent.TROUBLESHOOTING,
        (
            "error",
            "crash",
            "bug",
            "broken",
            "not working",
            "failed",
            "timeout",
            "خطا",
            "ارور",
            "کار نمیکند",
            "مشکل فنی",
        ),
    ),
    (
        SupportIntent.TECHNICAL_SUPPORT,
        (
            "api",
            "webhook",
            "sso",
            "saml",
            "oidc",
            "integration",
            "sdk",
            "configure",
            "تنظیمات",
            "یکپارچه",
        ),
    ),
    (
        SupportIntent.POLICY_INQUIRY,
        (
            "policy",
            "privacy",
            "gdpr",
            "retention",
            "terms",
            "sla",
            "warranty",
            "سیاست",
            "حریم خصوصی",
            "قوانین",
            "گارانتی",
        ),
    ),
    (
        SupportIntent.DOCUMENTATION_REQUEST,
        (
            "documentation",
            "docs",
            "guide",
            "manual",
            "tutorial",
            "مستندات",
            "راهنما",
            "آموزش",
        ),
    ),
    (
        SupportIntent.PRODUCT_INFO,
        (
            "feature",
            "support hours",
            "how does",
            "what is",
            "capabilities",
            "ویژگی",
            "امکانات",
            "ساعت کاری",
        ),
    ),
)

_HIGH_RISK_KEYWORDS = (
    "lawsuit",
    "legal",
    "attorney",
    "gdpr delete",
    "data breach",
    "hacked",
    "fraud",
    "unauthorized charge",
    "security vulnerability",
    "شکایت حقوقی",
    "وکیل",
    "نقض داده",
    "هک شده",
    "کلاهبرداری",
)

_SENSITIVE_DATA_PATTERNS = (
    re.compile(r"\b\d{4}[-\s]?\d{4}[-\s]?\d{4}[-\s]?\d{4}\b"),  # credit-card-like
    re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),  # SSN-like
    re.compile(r"\bsk-[a-zA-Z0-9]{16,}\b"),  # API key-like
)


@dataclass(frozen=True)
class IntentResult:
    intent: SupportIntent
    confidence: float
    is_ambiguous: bool
    language: str
    clarification_prompt: str | None = None


@dataclass(frozen=True)
class RiskResult:
    decision: RiskDecision
    data_classification: DataClassification
    prompt_injection_detected: bool
    reasons: tuple[str, ...]


def detect_language(text: str) -> str:
    """Detect Persian vs English (extensible language-independent hook)."""
    if not text:
        return "en"
    fa_count = len(_PERSIAN_RE.findall(text))
    return "fa" if fa_count >= max(2, len(text) // 10) else "en"


def classify_intent_deterministic(message: str) -> IntentResult:
    """Deterministic multilingual intent classifier (reliable fallback and CI baseline).

    Note: Returned confidence scores are heuristic rule scores, NOT calibrated probabilities.
    """
    cleaned = message.strip()
    lang = detect_language(cleaned)
    lowered = cleaned.lower()

    if len(cleaned.split()) <= 1 and len(cleaned) < 12:
        prompt = (
            "لطفاً کمی بیشتر توضیح دهید که درباره چه موضوعی نیاز به راهنمایی دارید؟"
            if lang == "fa"
            else "Could you share a bit more detail about what you need help with?"
        )
        return IntentResult(
            intent=SupportIntent.UNKNOWN,
            confidence=0.25,
            is_ambiguous=True,
            language=lang,
            clarification_prompt=prompt,
        )

    if detect_prompt_injection(cleaned)[0]:
        return IntentResult(
            intent=SupportIntent.GENERAL_QUESTION,
            confidence=0.2,
            is_ambiguous=False,
            language=lang,
        )

    matches: list[tuple[SupportIntent, int, int]] = []
    for priority, (intent, keywords) in enumerate(_INTENT_RULES):
        hits = sum(1 for kw in keywords if kw in lowered)
        if hits > 0:
            matches.append((intent, hits, priority))

    if not matches:
        # Check if it's a meaningful general question or genuinely ambiguous
        if "?" in cleaned or "؟" in cleaned or len(cleaned.split()) >= 5:
            return IntentResult(
                intent=SupportIntent.GENERAL_QUESTION,
                confidence=0.55,
                is_ambiguous=False,
                language=lang,
            )
        prompt = (
            "منظور شما دقیقاً مشخص نیست. لطفاً سؤال یا درخواست خود را دقیق‌تر بنویسید."
            if lang == "fa"
            else "I want to make sure I help with the right topic. Could you clarify your question?"
        )
        return IntentResult(
            intent=SupportIntent.UNKNOWN,
            confidence=0.3,
            is_ambiguous=True,
            language=lang,
            clarification_prompt=prompt,
        )

    matches.sort(key=lambda item: (-item[1], item[2]))
    best_intent, best_hits, _ = matches[0]
    confidence = min(0.95, 0.72 + 0.10 * (best_hits - 1))
    return IntentResult(
        intent=best_intent,
        confidence=round(confidence, 2),
        is_ambiguous=False,
        language=lang,
    )


def assess_risk(
    *,
    message: str,
    intent: SupportIntent,
    is_ambiguous: bool,
) -> RiskResult:
    """Conservative risk and data-sensitivity assessment (deterministic baseline)."""
    reasons: list[str] = []
    lowered = message.lower()

    injection_found, _ = detect_prompt_injection(message)
    if injection_found:
        reasons.append("direct_prompt_injection_detected")

    sensitive_found = any(p.search(message) for p in _SENSITIVE_DATA_PATTERNS)
    if sensitive_found:
        reasons.append("sensitive_credential_or_payment_data_detected")

    if any(kw in lowered for kw in _HIGH_RISK_KEYWORDS):
        reasons.append("high_risk_legal_or_security_keyword")

    if intent == SupportIntent.HUMAN_AGENT_REQUEST:
        reasons.append("explicit_human_agent_request")
    elif intent == SupportIntent.REFUND_CANCELLATION:
        reasons.append("financial_refund_or_cancellation_request")
    elif intent == SupportIntent.COMPLAINT:
        reasons.append("customer_complaint_requires_review")

    if injection_found:
        return RiskResult(
            decision=RiskDecision.REFUSE_OR_ABSTAIN,
            data_classification=DataClassification.RESTRICTED,
            prompt_injection_detected=True,
            reasons=tuple(reasons),
        )

    if sensitive_found:
        return RiskResult(
            decision=RiskDecision.HUMAN_REVIEW_REQUIRED,
            data_classification=DataClassification.RESTRICTED,
            prompt_injection_detected=False,
            reasons=tuple(reasons),
        )

    if (
        "high_risk_legal_or_security_keyword" in reasons
        or intent == SupportIntent.HUMAN_AGENT_REQUEST
    ):
        return RiskResult(
            decision=RiskDecision.HUMAN_REVIEW_REQUIRED,
            data_classification=DataClassification.CONFIDENTIAL,
            prompt_injection_detected=False,
            reasons=tuple(reasons),
        )

    if is_ambiguous:
        return RiskResult(
            decision=RiskDecision.CLARIFICATION_REQUIRED,
            data_classification=DataClassification.INTERNAL,
            prompt_injection_detected=False,
            reasons=tuple(reasons or ["ambiguous_intent"]),
        )

    if intent in {
        SupportIntent.REFUND_CANCELLATION,
        SupportIntent.ACCOUNT_BILLING,
        SupportIntent.COMPLAINT,
    }:
        return RiskResult(
            decision=RiskDecision.RESTRICTED,
            data_classification=DataClassification.CONFIDENTIAL,
            prompt_injection_detected=False,
            reasons=tuple(reasons or ["account_or_financial_sensitivity"]),
        )

    return RiskResult(
        decision=RiskDecision.NORMAL,
        data_classification=DataClassification.INTERNAL,
        prompt_injection_detected=False,
        reasons=tuple(reasons),
    )
