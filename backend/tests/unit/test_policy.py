"""Unit tests for organization data-transfer policy evaluation."""

import pytest

from app.core.types import DataCategory, DataTransferPolicy
from app.modules.organizations.policy import (
    DataTransferPolicyConfig,
    DataTransferPolicyEvaluator,
    parse_policy_config,
)


@pytest.mark.unit
def test_local_only_always_blocks_cloud() -> None:
    evaluator = DataTransferPolicyEvaluator()
    cfg = DataTransferPolicyConfig(policy=DataTransferPolicy.LOCAL_ONLY)
    decision = evaluator.evaluate(cfg, data_categories={DataCategory.GENERAL})
    assert decision.allow_cloud is False
    assert decision.requires_redaction is False


@pytest.mark.unit
def test_cloud_allowed_permits_cloud_unless_platform_blocks() -> None:
    evaluator = DataTransferPolicyEvaluator()
    cfg = DataTransferPolicyConfig(policy=DataTransferPolicy.CLOUD_ALLOWED)
    assert evaluator.evaluate(cfg, data_categories={DataCategory.PII}).allow_cloud is True

    capped = DataTransferPolicyConfig(
        policy=DataTransferPolicy.CLOUD_ALLOWED,
        platform_max_cloud_allowed=False,
    )
    decision = evaluator.evaluate(capped, data_categories={DataCategory.GENERAL})
    assert decision.allow_cloud is False
    assert "platform-level" in decision.reason


@pytest.mark.unit
def test_hybrid_with_data_restrictions() -> None:
    evaluator = DataTransferPolicyEvaluator()
    strict_cfg = DataTransferPolicyConfig(
        policy=DataTransferPolicy.HYBRID_WITH_DATA_RESTRICTIONS,
        restricted_categories=frozenset({DataCategory.PII, DataCategory.FINANCIAL}),
        allow_redacted_cloud_fallback=False,
    )
    assert (
        evaluator.evaluate(strict_cfg, data_categories={DataCategory.GENERAL}).allow_cloud is True
    )
    blocked = evaluator.evaluate(strict_cfg, data_categories={DataCategory.PII})
    assert blocked.allow_cloud is False
    assert blocked.blocked_categories == ("pii",)

    redacted_cfg = DataTransferPolicyConfig(
        policy=DataTransferPolicy.HYBRID_WITH_DATA_RESTRICTIONS,
        restricted_categories=frozenset({DataCategory.PII}),
        allow_redacted_cloud_fallback=True,
    )
    allowed_redacted = evaluator.evaluate(redacted_cfg, data_categories={DataCategory.PII})
    assert allowed_redacted.allow_cloud is True
    assert allowed_redacted.requires_redaction is True


@pytest.mark.unit
def test_missing_invalid_or_empty_hybrid_policy_fails_closed() -> None:
    evaluator = DataTransferPolicyEvaluator()
    assert evaluator.evaluate(None).allow_cloud is False
    assert parse_policy_config(None, {}) is None
    assert parse_policy_config("UNKNOWN_POLICY", {}) is None
    assert parse_policy_config("LOCAL_ONLY", {"restricted_data_categories": "not-a-list"}) is None
    assert parse_policy_config("LOCAL_ONLY", {"restricted_data_categories": ["invalid"]}) is None
    assert parse_policy_config("LOCAL_ONLY", {"allow_redacted_cloud_fallback": "yes"}) is None

    empty_hybrid = DataTransferPolicyConfig(
        policy=DataTransferPolicy.HYBRID_WITH_DATA_RESTRICTIONS,
        restricted_categories=frozenset(),
    )
    assert (
        evaluator.evaluate(empty_hybrid, data_categories={DataCategory.GENERAL}).allow_cloud
        is False
    )
