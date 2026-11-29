"""Fábrica configurable de modelos de chat LangChain sobre OpenRouter."""

from __future__ import annotations

import math
import json
import os
from dataclasses import dataclass, field
from typing import Mapping
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlparse
from urllib.request import Request, urlopen

from dotenv import load_dotenv

from langchain_openai import ChatOpenAI


DEFAULT_OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"


class ModelConfigurationError(ValueError):
    """Configuración ausente o inválida, sin incluir secretos en el error."""


class ModelVerificationError(ValueError):
    """Modelo no listado o incompatible con function calling."""


@dataclass(frozen=True, slots=True)
class OpenRouterSettings:
    """Configuración leída del entorno; la clave se excluye de su representación."""

    api_key: str = field(repr=False)
    model: str
    base_url: str = DEFAULT_OPENROUTER_BASE_URL
    temperature: float | None = None
    timeout_seconds: float = 60.0
    max_retries: int = 2

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> OpenRouterSettings:
        if environ is None:
            load_dotenv(override=False)
            env = os.environ
        else:
            env = environ
        api_key = env.get("OPENROUTER_API_KEY", "").strip()
        model = env.get("OPENROUTER_MODEL", "").strip()
        if not api_key:
            raise ModelConfigurationError("Falta configurar OPENROUTER_API_KEY")
        if not model:
            raise ModelConfigurationError("Falta configurar OPENROUTER_MODEL")

        base_url = env.get("OPENROUTER_BASE_URL", DEFAULT_OPENROUTER_BASE_URL).strip().rstrip("/")
        parsed_url = urlparse(base_url)
        if parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
            raise ModelConfigurationError("OPENROUTER_BASE_URL debe ser una URL HTTP o HTTPS válida")

        temperature = _optional_float(env.get("OPENROUTER_TEMPERATURE"), "OPENROUTER_TEMPERATURE")
        if temperature is not None and (not math.isfinite(temperature) or not 0 <= temperature <= 2):
            raise ModelConfigurationError("OPENROUTER_TEMPERATURE debe estar entre 0 y 2")

        timeout = _optional_float(env.get("OPENROUTER_TIMEOUT_SECONDS"), "OPENROUTER_TIMEOUT_SECONDS")
        timeout_seconds = 60.0 if timeout is None else timeout
        if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
            raise ModelConfigurationError("OPENROUTER_TIMEOUT_SECONDS debe ser mayor que cero")

        retries_text = env.get("OPENROUTER_MAX_RETRIES", "2").strip()
        try:
            retries = int(retries_text)
        except ValueError as exc:
            raise ModelConfigurationError("OPENROUTER_MAX_RETRIES debe ser un entero no negativo") from exc
        if retries < 0:
            raise ModelConfigurationError("OPENROUTER_MAX_RETRIES debe ser un entero no negativo")

        return cls(
            api_key=api_key,
            model=model,
            base_url=base_url,
            temperature=temperature,
            timeout_seconds=timeout_seconds,
            max_retries=retries,
        )


def _optional_float(value: str | None, setting_name: str) -> float | None:
    if value is None or not value.strip():
        return None
    try:
        return float(value)
    except ValueError as exc:
        raise ModelConfigurationError(f"{setting_name} debe ser numérico") from exc


def create_chat_model(settings: OpenRouterSettings | None = None) -> ChatOpenAI:
    """Construye ChatOpenAI apuntando a OpenRouter; no realiza llamadas de red."""
    config = settings or OpenRouterSettings.from_env()
    options: dict[str, object] = {
        "model": config.model,
        "api_key": config.api_key,
        "base_url": config.base_url,
        "timeout": config.timeout_seconds,
        "max_retries": config.max_retries,
    }
    if config.temperature is not None:
        options["temperature"] = config.temperature
    return ChatOpenAI(**options)


def verify_model_supports_function_calling(
    settings: OpenRouterSettings,
    *,
    timeout_seconds: float = 15.0,
    require_structured_output: bool = False,
) -> tuple[str, ...]:
    """Confirma slug exacto, tools y opcionalmente JSON Schema; no revela credenciales."""
    query = urlencode({"q": settings.model})
    request = Request(
        f"{settings.base_url}/models?{query}",
        headers={
            "Accept": "application/json",
            "Authorization": f"Bearer {settings.api_key}",
        },
        method="GET",
    )
    try:
        with urlopen(request, timeout=timeout_seconds) as response:
            payload = response.read()
    except HTTPError as exc:
        raise ModelVerificationError(
            f"No se pudo verificar el modelo en OpenRouter (HTTP {exc.code})"
        ) from None
    except (URLError, TimeoutError, OSError):
        raise ModelVerificationError("No se pudo consultar el catálogo de modelos de OpenRouter") from None

    try:
        model_rows = json.loads(payload)["data"]
    except (json.JSONDecodeError, UnicodeDecodeError, KeyError, TypeError):
        raise ModelVerificationError("OpenRouter devolvió un catálogo de modelos inválido") from None
    selected = next(
        (row for row in model_rows if isinstance(row, dict) and row.get("id") == settings.model),
        None,
    )
    if selected is None:
        raise ModelVerificationError(f"El modelo {settings.model!r} no aparece en el catálogo de OpenRouter")
    supported = tuple(selected.get("supported_parameters") or ())
    if "tools" not in supported:
        raise ModelVerificationError(
            f"El modelo {settings.model!r} no anuncia soporte para tools/function_calling"
        )
    if require_structured_output and not ({"response_format", "structured_outputs"} & set(supported)):
        raise ModelVerificationError(
            f"El modelo {settings.model!r} no anuncia soporte para salida estructurada JSON"
        )
    return supported


def get_model_catalog_entry(
    settings: OpenRouterSettings, *, timeout_seconds: float = 15.0
) -> dict[str, object]:
    """Obtiene solo metadatos públicos y proveedores activos para el slug exacto.

    No devuelve headers, clave, prompts ni contenido de solicitudes.
    """
    query = urlencode({"q": settings.model})
    request = Request(
        f"{settings.base_url}/models?{query}",
        headers={"Accept": "application/json", "Authorization": f"Bearer {settings.api_key}"},
        method="GET",
    )
    try:
        with urlopen(request, timeout=timeout_seconds) as response:
            payload = response.read()
        rows = json.loads(payload)["data"]
    except HTTPError as exc:
        raise ModelVerificationError(f"No se pudo consultar el catálogo (HTTP {exc.code})") from None
    except (URLError, TimeoutError, OSError, json.JSONDecodeError, KeyError, TypeError):
        raise ModelVerificationError("No se pudo consultar el catálogo de modelos") from None
    selected = next((row for row in rows if isinstance(row, dict) and row.get("id") == settings.model), None)
    if selected is None:
        raise ModelVerificationError(f"El modelo {settings.model!r} no aparece en el catálogo")

    endpoint_path = quote(settings.model, safe="/")
    endpoint_request = Request(
        f"{settings.base_url}/models/{endpoint_path}/endpoints",
        headers={"Accept": "application/json", "Authorization": f"Bearer {settings.api_key}"},
        method="GET",
    )
    providers: list[str] = []
    try:
        with urlopen(endpoint_request, timeout=timeout_seconds) as response:
            endpoint_payload = json.loads(response.read())
        endpoint_rows = endpoint_payload.get("data", {}).get("endpoints", ())
        providers = sorted({
            str(item.get("provider_name")) for item in endpoint_rows
            if isinstance(item, dict) and item.get("provider_name")
        })
    except (HTTPError, URLError, TimeoutError, OSError, json.JSONDecodeError, AttributeError, TypeError):
        # Model listing is still useful; availability will be recorded as unverified.
        providers = []
    return {
        "id": selected.get("id"),
        "name": selected.get("name"),
        "context_length": selected.get("context_length"),
        "pricing": selected.get("pricing"),
        "supported_parameters": tuple(selected.get("supported_parameters") or ()),
        "available_providers": tuple(providers),
        "availability_verified": bool(providers),
    }
