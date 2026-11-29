from __future__ import annotations

from unittest.mock import Mock

import pytest

from app.llm import openrouter
from app.llm.openrouter import (
    DEFAULT_OPENROUTER_BASE_URL,
    ModelConfigurationError,
    ModelVerificationError,
    OpenRouterSettings,
    create_chat_model,
    get_model_catalog_entry,
    verify_model_supports_function_calling,
)


def valid_env(**overrides: str) -> dict[str, str]:
    env = {"OPENROUTER_API_KEY": "test-secret-value", "OPENROUTER_MODEL": "provider/model-a"}
    env.update(overrides)
    return env


def test_reads_model_and_credentials_from_environment_without_repr_secret() -> None:
    settings = OpenRouterSettings.from_env(valid_env())
    assert settings.model == "provider/model-a"
    assert settings.base_url == DEFAULT_OPENROUTER_BASE_URL
    assert "test-secret-value" not in repr(settings)


@pytest.mark.parametrize(
    ("env", "missing_name"),
    [
        ({"OPENROUTER_MODEL": "provider/model-a"}, "OPENROUTER_API_KEY"),
        ({"OPENROUTER_API_KEY": "test-secret-value"}, "OPENROUTER_MODEL"),
    ],
)
def test_required_environment_values_are_validated_without_leaking_key(env, missing_name) -> None:
    with pytest.raises(ModelConfigurationError) as error:
        OpenRouterSettings.from_env(env)
    assert missing_name in str(error.value)
    assert "test-secret-value" not in str(error.value)


def test_model_base_url_and_optional_parameters_are_configurable() -> None:
    settings = OpenRouterSettings.from_env(
        valid_env(
            OPENROUTER_MODEL="vendor/selected-by-env",
            OPENROUTER_BASE_URL="https://router.example/v1/",
            OPENROUTER_TEMPERATURE="0.25",
            OPENROUTER_TIMEOUT_SECONDS="12.5",
            OPENROUTER_MAX_RETRIES="4",
        )
    )
    assert settings.model == "vendor/selected-by-env"
    assert settings.base_url == "https://router.example/v1"
    assert settings.temperature == 0.25
    assert settings.timeout_seconds == 12.5
    assert settings.max_retries == 4


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"OPENROUTER_BASE_URL": "file:///tmp/key"}, "URL HTTP o HTTPS"),
        ({"OPENROUTER_TEMPERATURE": "not-a-number"}, "debe ser numérico"),
        ({"OPENROUTER_TEMPERATURE": "NaN"}, "entre 0 y 2"),
        ({"OPENROUTER_TEMPERATURE": "2.1"}, "entre 0 y 2"),
        ({"OPENROUTER_TIMEOUT_SECONDS": "0"}, "mayor que cero"),
        ({"OPENROUTER_TIMEOUT_SECONDS": "NaN"}, "mayor que cero"),
        ({"OPENROUTER_MAX_RETRIES": "-1"}, "entero no negativo"),
        ({"OPENROUTER_MAX_RETRIES": "many"}, "entero no negativo"),
    ],
)
def test_invalid_settings_fail_without_echoing_secret(overrides, message) -> None:
    with pytest.raises(ModelConfigurationError, match=message) as error:
        OpenRouterSettings.from_env(valid_env(**overrides))
    assert "test-secret-value" not in str(error.value)


def test_factory_builds_langchain_model_with_configured_openrouter_values(monkeypatch) -> None:
    constructor = Mock(return_value=object())
    monkeypatch.setattr(openrouter, "ChatOpenAI", constructor)
    settings = OpenRouterSettings.from_env(
        valid_env(OPENROUTER_MODEL="vendor/model-b", OPENROUTER_TEMPERATURE="0.1")
    )

    model = create_chat_model(settings)

    assert model is constructor.return_value
    constructor.assert_called_once_with(
        model="vendor/model-b",
        api_key="test-secret-value",
        base_url=DEFAULT_OPENROUTER_BASE_URL,
        timeout=60.0,
        max_retries=2,
        temperature=0.1,
    )


def test_factory_uses_environment_when_settings_are_not_passed(monkeypatch) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-secret-value")
    monkeypatch.setenv("OPENROUTER_MODEL", "vendor/model-from-env")
    monkeypatch.setattr(openrouter, "load_dotenv", lambda **kwargs: None)
    constructor = Mock(return_value=object())
    monkeypatch.setattr(openrouter, "ChatOpenAI", constructor)

    create_chat_model()

    assert constructor.call_args.kwargs["model"] == "vendor/model-from-env"
    assert constructor.call_args.kwargs["base_url"] == DEFAULT_OPENROUTER_BASE_URL
    assert "temperature" not in constructor.call_args.kwargs


def test_runtime_configuration_loads_dotenv_without_overriding_environment(monkeypatch) -> None:
    load = Mock()
    monkeypatch.setattr(openrouter, "load_dotenv", load)
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-secret-value")
    monkeypatch.setenv("OPENROUTER_MODEL", "vendor/model-a")

    settings = OpenRouterSettings.from_env()

    load.assert_called_once_with(override=False)
    assert settings.model == "vendor/model-a"
    assert "test-secret-value" not in repr(settings)


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self):
        import json

        return json.dumps(self.payload).encode()


def test_model_verification_requires_exact_slug_and_tools(monkeypatch) -> None:
    settings = OpenRouterSettings.from_env(valid_env())
    response = FakeResponse(
        {"data": [{"id": "provider/model-a", "supported_parameters": ["tools", "temperature"]}]}
    )
    opener = Mock(return_value=response)
    monkeypatch.setattr(openrouter, "urlopen", opener)

    supported = verify_model_supports_function_calling(settings)

    assert supported == ("tools", "temperature")
    request = opener.call_args.args[0]
    assert request.full_url.endswith("/models?q=provider%2Fmodel-a")
    assert request.get_header("Authorization") == "Bearer test-secret-value"


def test_model_verification_can_require_structured_json_output(monkeypatch):
    settings = OpenRouterSettings.from_env(valid_env())
    monkeypatch.setattr(openrouter, "urlopen", Mock(return_value=FakeResponse({"data": [
        {"id": "provider/model-a", "supported_parameters": ["tools", "response_format"]}
    ]})))
    assert "response_format" in verify_model_supports_function_calling(
        settings, require_structured_output=True
    )


def test_model_catalog_entry_collects_safe_pricing_and_active_provider_metadata(monkeypatch):
    settings = OpenRouterSettings.from_env(valid_env())
    opener = Mock(side_effect=[
        FakeResponse({"data": [{
            "id": "provider/model-a", "name": "Model A", "context_length": 100000,
            "pricing": {"prompt": "0.000001", "completion": "0.000002"},
            "supported_parameters": ["tools", "response_format"],
        }]}),
        FakeResponse({"data": {"endpoints": [
            {"provider_name": "Provider One"}, {"provider_name": "Provider Two"},
        ]}}),
    ])
    monkeypatch.setattr(openrouter, "urlopen", opener)
    entry = get_model_catalog_entry(settings)
    assert entry["id"] == "provider/model-a"
    assert entry["pricing"] == {"prompt": "0.000001", "completion": "0.000002"}
    assert entry["available_providers"] == ("Provider One", "Provider Two")
    assert entry["availability_verified"] is True
    assert "test-secret-value" not in repr(entry)
    assert opener.call_count == 2


@pytest.mark.parametrize(
    ("model_rows", "message"),
    [
        ([{"id": "provider/other", "supported_parameters": ["tools"]}], "no aparece"),
        ([{"id": "provider/model-a", "supported_parameters": ["temperature"]}], "no anuncia soporte"),
    ],
)
def test_model_verification_rejects_missing_slug_or_tools(monkeypatch, model_rows, message) -> None:
    settings = OpenRouterSettings.from_env(valid_env())
    monkeypatch.setattr(openrouter, "urlopen", Mock(return_value=FakeResponse({"data": model_rows})))
    with pytest.raises(ModelVerificationError, match=message) as error:
        verify_model_supports_function_calling(settings)
    assert "test-secret-value" not in str(error.value)
