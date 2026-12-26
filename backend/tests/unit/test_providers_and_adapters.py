"""Unit tests for provider contracts, SSRF validation, Ollama & OpenAI adapters, and registry."""

from unittest.mock import MagicMock, patch

import httpx
import pytest

from app.ai.adapters.ollama import OllamaProvider
from app.ai.adapters.openai_compatible import OpenAICompatibleProvider
from app.ai.contracts import (
    ChatMessage,
    ChatRequest,
    ModelDescriptor,
    ProviderError,
    validate_provider_base_url,
)
from app.core.errors import ValidationAppError
from app.core.types import AICapability, ProviderErrorKind, ProviderHealthState, ProviderLocality
from app.modules.providers.registry import ProviderRegistry


@pytest.mark.unit
def test_provider_base_url_blocks_ssrf_targets_for_cloud() -> None:
    assert validate_provider_base_url("https://api.openai.com/") == "https://api.openai.com"
    assert (
        validate_provider_base_url("http://localhost:11434", allow_private_host=True)
        == "http://localhost:11434"
    )
    for bad in (
        "http://localhost:8000",
        "http://127.0.0.1:8000",
        "http://169.254.169.254/latest/meta-data",
        "http://10.0.0.5",
        "ftp://api.openai.com",
        "https://user:pass@api.openai.com",
    ):
        with pytest.raises(ValidationAppError):
            validate_provider_base_url(bad, allow_private_host=False)


@pytest.mark.unit
def test_ollama_provider_chat_discovery_and_error_normalization() -> None:
    provider = OllamaProvider(
        base_url="http://localhost:11434",
        default_chat_model="qwen2.5:7b-instruct",
        default_embedding_model="nomic-embed-text",
        default_embedding_dimensions=768,
    )

    mock_chat_resp = MagicMock(status_code=200)
    mock_chat_resp.json.return_value = {
        "model": "qwen2.5:7b-instruct",
        "message": {"content": "Hello from Ollama"},
        "done_reason": "stop",
        "prompt_eval_count": 12,
        "eval_count": 5,
    }
    mock_client = MagicMock()
    mock_client.__enter__.return_value.post.return_value = mock_chat_resp

    with patch("app.ai.adapters.ollama.httpx.Client", return_value=mock_client):
        resp = provider.chat(
            ChatRequest(
                model="qwen2.5:7b-instruct",
                messages=(ChatMessage(role="user", content="Hi"),),
            )
        )
    assert resp.content == "Hello from Ollama"
    assert resp.usage.total_tokens == 17

    # 404 maps to non-retryable MODEL_NOT_FOUND
    mock_404 = MagicMock(status_code=404)
    mock_client.__enter__.return_value.post.return_value = mock_404
    with (
        patch("app.ai.adapters.ollama.httpx.Client", return_value=mock_client),
        pytest.raises(ProviderError) as exc_info,
    ):
        provider.chat(
            ChatRequest(
                model="missing-model",
                messages=(ChatMessage(role="user", content="Hi"),),
            )
        )
    assert exc_info.value.kind == ProviderErrorKind.MODEL_NOT_FOUND
    assert exc_info.value.retryable is False

    # Timeout maps to retryable TIMEOUT
    mock_client.__enter__.return_value.post.side_effect = httpx.TimeoutException("timeout")
    with (
        patch("app.ai.adapters.ollama.httpx.Client", return_value=mock_client),
        pytest.raises(ProviderError) as t_exc,
    ):
        provider.chat(
            ChatRequest(
                model="qwen2.5:7b-instruct",
                messages=(ChatMessage(role="user", content="Hi"),),
            )
        )
    assert t_exc.value.kind == ProviderErrorKind.TIMEOUT
    assert t_exc.value.retryable is True


@pytest.mark.unit
def test_openai_compatible_adapter_disabled_without_key_and_parses_chat() -> None:
    disabled = OpenAICompatibleProvider(api_key="")
    assert disabled.configured is False
    health = disabled.health_check()
    assert health.state == ProviderHealthState.UNHEALTHY
    assert health.last_error_kind == ProviderErrorKind.AUTH_FAILURE

    enabled = OpenAICompatibleProvider(api_key="sk-test-placeholder")
    assert enabled.configured is True

    mock_resp = MagicMock(status_code=200)
    mock_resp.json.return_value = {
        "model": "gpt-4o-mini",
        "choices": [{"message": {"content": "Cloud reply"}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 4, "total_tokens": 14},
    }
    mock_client = MagicMock()
    mock_client.__enter__.return_value.post.return_value = mock_resp

    with patch("app.ai.adapters.openai_compatible.httpx.Client", return_value=mock_client):
        out = enabled.chat(
            ChatRequest(model="gpt-4o-mini", messages=(ChatMessage(role="user", content="Hi"),))
        )
    assert out.content == "Cloud reply"
    assert out.usage.total_tokens == 14


@pytest.mark.unit
def test_registry_capability_lookup_and_health_tracking() -> None:
    registry = ProviderRegistry(health_ttl_seconds=60)
    local = OllamaProvider(
        base_url="http://localhost:11434",
        default_chat_model="qwen2.5:7b-instruct",
        default_embedding_model="nomic-embed-text",
        default_embedding_dimensions=768,
    )
    registry.register(
        local,
        enabled=True,
        configured_models=[
            ModelDescriptor(
                provider_id="ollama",
                model_id="qwen2.5:7b-instruct",
                display_name="Qwen 2.5 7B",
                locality=ProviderLocality.LOCAL,
                capabilities=frozenset({AICapability.CHAT}),
            )
        ],
    )
    assert len(registry.list_models(capability=AICapability.CHAT)) == 1
    assert len(registry.list_models(capability=AICapability.EMBEDDING)) == 0
    registry.record_success("ollama", latency_ms=42.5)
    assert registry.get_health("ollama").state == ProviderHealthState.HEALTHY
    registry.record_failure("ollama", error_kind=ProviderErrorKind.RATE_LIMIT)
    assert registry.get_health("ollama").state == ProviderHealthState.DEGRADED
    registry.record_failure("ollama", error_kind=ProviderErrorKind.UNAVAILABLE)
    assert registry.get_health("ollama").state == ProviderHealthState.UNHEALTHY
