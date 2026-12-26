"""Typed organization-level data-transfer policy evaluation service.

Designed to be consumed directly by Phase 3 hybrid AI provider routing without coupling
routers or agents to organization SQLAlchemy models.
"""

from dataclasses import dataclass
from typing import Any

from app.core.types import DataCategory, DataTransferPolicy


@dataclass(frozen=True)
class DataTransferPolicyConfig:
    """Normalized organization data-transfer policy configuration."""

    policy: DataTransferPolicy
    restricted_categories: frozenset[DataCategory] = frozenset()
    allow_redacted_cloud_fallback: bool = False
    platform_max_cloud_allowed: bool = True


@dataclass(frozen=True)
class DataTransferDecision:
    """Result of evaluating whether a request may be sent to an external cloud provider."""

    allow_cloud: bool
    requires_redaction: bool
    policy: DataTransferPolicy | None
    reason: str
    blocked_categories: tuple[str, ...] = ()


def parse_policy_config(
    raw_policy: str | None,
    raw_settings: dict[str, Any] | None,
    *,
    platform_max_cloud_allowed: bool = True,
) -> DataTransferPolicyConfig | None:
    """Parse stored policy and restriction settings. Returns None on invalid/missing config."""
    if not raw_policy:
        return None
    try:
        policy = DataTransferPolicy(raw_policy)
    except ValueError:
        return None

    settings = raw_settings or {}
    raw_categories = settings.get("restricted_data_categories", [])
    if not isinstance(raw_categories, list):
        return None

    restricted: set[DataCategory] = set()
    for item in raw_categories:
        if not isinstance(item, str):
            return None
        try:
            restricted.add(DataCategory(item.lower().strip()))
        except ValueError:
            return None

    allow_redacted = settings.get("allow_redacted_cloud_fallback", False)
    if not isinstance(allow_redacted, bool):
        return None

    return DataTransferPolicyConfig(
        policy=policy,
        restricted_categories=frozenset(restricted),
        allow_redacted_cloud_fallback=allow_redacted,
        platform_max_cloud_allowed=platform_max_cloud_allowed,
    )


class DataTransferPolicyEvaluator:
    """Fail-closed evaluator for organization data-transfer policies."""

    def evaluate(
        self,
        config: DataTransferPolicyConfig | None,
        *,
        data_categories: set[DataCategory] | frozenset[DataCategory] | None = None,
    ) -> DataTransferDecision:
        """Decide whether a payload with ``data_categories`` may use a cloud provider."""
        if config is None:
            return DataTransferDecision(
                allow_cloud=False,
                requires_redaction=False,
                policy=None,
                reason="Missing or invalid data-transfer policy configuration; failing closed.",
            )

        if not config.platform_max_cloud_allowed:
            return DataTransferDecision(
                allow_cloud=False,
                requires_redaction=False,
                policy=config.policy,
                reason="Cloud transmission prohibited by platform-level security constraint.",
            )

        categories = frozenset(data_categories or ())

        if config.policy == DataTransferPolicy.LOCAL_ONLY:
            return DataTransferDecision(
                allow_cloud=False,
                requires_redaction=False,
                policy=config.policy,
                reason="Organization policy LOCAL_ONLY prohibits external cloud transmission.",
            )

        if config.policy == DataTransferPolicy.CLOUD_ALLOWED:
            return DataTransferDecision(
                allow_cloud=True,
                requires_redaction=False,
                policy=config.policy,
                reason="Organization policy CLOUD_ALLOWED permits external cloud transmission.",
            )

        if config.policy == DataTransferPolicy.HYBRID_WITH_DATA_RESTRICTIONS:
            if not config.restricted_categories:
                return DataTransferDecision(
                    allow_cloud=False,
                    requires_redaction=False,
                    policy=config.policy,
                    reason=(
                        "HYBRID_WITH_DATA_RESTRICTIONS requires explicit restricted categories; "
                        "failing closed."
                    ),
                )
            matched = tuple(
                sorted(cat.value for cat in categories.intersection(config.restricted_categories))
            )
            if not matched:
                return DataTransferDecision(
                    allow_cloud=True,
                    requires_redaction=False,
                    policy=config.policy,
                    reason="No restricted data categories present; cloud transmission permitted.",
                )
            if config.allow_redacted_cloud_fallback:
                return DataTransferDecision(
                    allow_cloud=True,
                    requires_redaction=True,
                    policy=config.policy,
                    reason=(
                        "Restricted categories present; cloud transmission allowed only after "
                        "redaction."
                    ),
                    blocked_categories=matched,
                )
            return DataTransferDecision(
                allow_cloud=False,
                requires_redaction=False,
                policy=config.policy,
                reason="Restricted data categories prohibit external cloud transmission.",
                blocked_categories=matched,
            )

        return DataTransferDecision(
            allow_cloud=False,
            requires_redaction=False,
            policy=None,
            reason="Unsupported data-transfer policy; failing closed.",
        )
