"""Trazas MLflow opcionales y tolerantes a fallos para solicitudes de pedidos."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass
import logging
import os
from time import perf_counter
from typing import Any, Iterator, MutableMapping
from urllib.error import URLError
from urllib.request import urlopen

from dotenv import load_dotenv

# MLflow's defaults (120 s and 7 retries) are appropriate for durable tracking jobs,
# but can hold application requests open when the optional tracing server is offline.
# Load the app environment first because MLflow snapshots these settings on import.
load_dotenv(override=False)


def _set_fast_fail_transport(environ: MutableMapping[str, str]) -> None:
    """Bound optional telemetry network operations before MLflow snapshots env."""
    try:
        timeout = max(1, min(int(environ.get("APP_MLFLOW_HTTP_TIMEOUT_SECONDS", "2")), 5))
    except (TypeError, ValueError):
        timeout = 2
    environ["MLFLOW_HTTP_REQUEST_TIMEOUT"] = str(timeout)
    # Tracing is best-effort: retrying a failed export must never delay request work.
    environ["MLFLOW_HTTP_REQUEST_MAX_RETRIES"] = "0"


_set_fast_fail_transport(os.environ)

import mlflow
from mlflow.entities import SpanType


logger = logging.getLogger(__name__)
_PAYLOAD_REDACTION = {"redacted": "payload_omitted_by_privacy_policy"}
_ACTIVE_OBSERVABILITY: ContextVar[Any] = ContextVar(
    "active_order_observability", default=None
)
_ACTIVE_REQUEST_RECORDER: ContextVar[Any] = ContextVar(
    "active_order_request_recorder", default=None
)


def _omit_payloads(span: Any) -> None:
    """Evita exportar mensajes, prompts, respuestas o argumentos de herramientas."""
    try:
        if span.inputs is not None:
            span.set_inputs(_PAYLOAD_REDACTION)
        if span.outputs is not None:
            span.set_outputs(_PAYLOAD_REDACTION)
    except Exception as exc:
        # No registrar la excepción: algunos backends incluyen URL o valores de configuración.
        logger.warning("MLflow payload processor failed (%s)", type(exc).__name__)


@dataclass(slots=True)
class SpanRecorder:
    """Escribe solo atributos de telemetría sanitizados en un span activo."""

    _span: Any | None = None

    def set_attributes(self, values: dict[str, Any]) -> None:
        if self._span is None:
            return
        for key, value in values.items():
            if value is None or isinstance(value, (str, int, float, bool)):
                safe_value = value
            elif isinstance(value, (tuple, list, set)):
                safe_value = ",".join(str(item) for item in value)
            else:
                safe_value = str(value)
            try:
                self._span.set_attribute(key, safe_value)
            except Exception as exc:
                logger.warning("MLflow attribute write failed (%s)", type(exc).__name__)

    def record_error(self, error: BaseException) -> None:
        self.set_attributes({"request.outcome": "error", "error.type": type(error).__name__})


class MLflowObservability:
    """Configura LangChain autolog y spans explícitos sin ser requisito del servicio."""

    def __init__(self) -> None:
        self._tracking_uri: str | None = None
        self._experiment_name = "novadistribuidora-llm"
        self._configured = False
        self._experiment_ready = False
        self._disabled_reason: str | None = None
        self.last_trace_id: str | None = None

    def configure(self) -> None:
        """Lee configuración no secreta, registra autolog y nunca falla el arranque."""
        try:
            load_dotenv(override=False)
        except Exception as exc:
            self._disable()
            self._disabled_reason = "mlflow_configuracion_fallida"
            logger.warning("MLflow environment load failed (%s)", type(exc).__name__)
            return
        if os.environ.get("MLFLOW_OBSERVABILITY_ENABLED", "true").strip().lower() in {
            "0", "false", "no", "off"
        }:
            self._disable()
            self._disabled_reason = "observabilidad_desactivada"
            return
        tracking_uri = os.environ.get("MLFLOW_TRACKING_URI", "").strip()
        if not tracking_uri:
            self._disable()
            self._disabled_reason = "mlflow_tracking_uri_no_configurada"
            return

        if self._configured and self._tracking_uri == tracking_uri.rstrip("/"):
            return
        self._tracking_uri = tracking_uri.rstrip("/")
        self._experiment_ready = False
        self._experiment_name = os.environ.get(
            "MLFLOW_EXPERIMENT_NAME", "novadistribuidora-llm"
        ).strip() or "novadistribuidora-llm"
        try:
            mlflow.set_tracking_uri(self._tracking_uri)
            # El trace autolog de LangChain/LangGraph se anida en el span raíz de la API.
            mlflow.langchain.autolog(
                log_traces=True,
                run_tracer_inline=True,
                silent=True,
            )
            mlflow.tracing.configure(span_processors=[_omit_payloads])
            self._configured = True
            self._disabled_reason = None
        except Exception as exc:
            self._disable()
            self._disabled_reason = "mlflow_configuracion_fallida"
            logger.warning("MLflow configuration failed (%s)", type(exc).__name__)

    def _disable(self) -> None:
        """Apaga el callback global cuando este proceso no tiene destino explícito."""
        self._configured = False
        self._experiment_ready = False
        self._tracking_uri = None
        try:
            mlflow.langchain.autolog(disable=True, silent=True)
        except Exception as exc:
            logger.warning("MLflow autolog disable failed (%s)", type(exc).__name__)

    def health(self) -> tuple[bool, str | None]:
        """Comprueba disponibilidad HTTP de MLflow sin exponer URI ni detalle remoto."""
        if not self._configured or not self._tracking_uri:
            return False, self._disabled_reason or "mlflow_no_configurado"
        if not self._tracking_uri.startswith(("http://", "https://")):
            return False, "mlflow_tracking_uri_no_http"
        try:
            with urlopen(f"{self._tracking_uri}/health", timeout=0.75) as response:
                if response.status == 200:
                    return True, None
        except (OSError, URLError, TimeoutError):
            return False, "mlflow_no_disponible"
        except Exception as exc:
            logger.warning("MLflow health check failed (%s)", type(exc).__name__)
            return False, "mlflow_no_disponible"
        return False, "mlflow_no_disponible"

    def _ensure_experiment(self) -> bool:
        if not self._configured:
            return False
        if self._experiment_ready:
            return True
        try:
            available, _ = self.health()
        except Exception as exc:
            logger.warning("MLflow availability probe failed (%s)", type(exc).__name__)
            return False
        if not available:
            return False
        try:
            mlflow.set_experiment(experiment_name=self._experiment_name)
            self._experiment_ready = True
            return True
        except Exception as exc:
            self._disabled_reason = "mlflow_experimento_no_disponible"
            logger.warning("MLflow experiment selection failed (%s)", type(exc).__name__)
            return False

    @contextmanager
    def request_span(
        self,
        *,
        architecture: str,
        model: str | None,
    ) -> Iterator[SpanRecorder]:
        """Abre un único span raíz por solicitud; no incluye mensajes ni IDs de cliente."""
        self.last_trace_id = None
        attributes: dict[str, Any] = {"architecture": architecture}
        if model:
            attributes["model"] = model
        with self._span("order_interpretation_request", SpanType.CHAIN, attributes, root=True) as recorder:
            yield recorder

    @contextmanager
    def child_span(self, name: str, span_type: str = SpanType.CHAIN) -> Iterator[SpanRecorder]:
        """Span explícito reservado al motor, que no queda cubierto por autolog."""
        with self._span(name, span_type, {}, root=False) as recorder:
            yield recorder

    @contextmanager
    def _span(
        self,
        name: str,
        span_type: str,
        attributes: dict[str, Any],
        *,
        root: bool,
    ) -> Iterator[SpanRecorder]:
        if root:
            ready = self._ensure_experiment()
        else:
            try:
                ready = self._configured and mlflow.get_current_active_span() is not None
            except Exception as exc:
                logger.warning("MLflow active span lookup failed (%s)", type(exc).__name__)
                ready = False
        if not ready:
            yield SpanRecorder()
            return

        mlflow_context = None
        active_span = None
        try:
            mlflow_context = mlflow.start_span(name=name, span_type=span_type)
            active_span = mlflow_context.__enter__()
            if root:
                self.last_trace_id = getattr(active_span, "trace_id", None)
            recorder = SpanRecorder(active_span)
            recorder.set_attributes(attributes)
            if root:
                # No contenido del cliente, fecha, precio, prompt ni respuesta libre.
                active_span.set_inputs({"request": "order_interpretation"})
        except Exception as exc:
            logger.warning("MLflow span start failed (%s)", type(exc).__name__)
            if mlflow_context is not None:
                try:
                    mlflow_context.__exit__(None, None, None)
                except Exception:
                    pass
            yield SpanRecorder()
            return

        recorder = SpanRecorder(active_span)
        observability_token: Token | None = None
        recorder_token: Token | None = None
        if root:
            observability_token = _ACTIVE_OBSERVABILITY.set(self)
            recorder_token = _ACTIVE_REQUEST_RECORDER.set(recorder)
        try:
            yield recorder
        except BaseException as application_error:
            recorder.record_error(application_error)
            # Never pass exception messages to MLflow; the API maps a sanitized error itself.
            try:
                mlflow_context.__exit__(None, None, None)
            except Exception as exc:
                logger.warning("MLflow span finish failed (%s)", type(exc).__name__)
            raise
        else:
            try:
                mlflow_context.__exit__(None, None, None)
            except Exception as exc:
                logger.warning("MLflow span finish failed (%s)", type(exc).__name__)
        finally:
            if recorder_token is not None:
                _ACTIVE_REQUEST_RECORDER.reset(recorder_token)
            if observability_token is not None:
                _ACTIVE_OBSERVABILITY.reset(observability_token)


observability = MLflowObservability()


def get_active_observability() -> MLflowObservability | None:
    """Retorna el colector de la solicitud actual, incluso dentro del servicio."""
    return _ACTIVE_OBSERVABILITY.get()


def record_request_attributes(values: dict[str, Any]) -> None:
    """Adjunta métricas parciales/al resultado al span raíz activo."""
    recorder = _ACTIVE_REQUEST_RECORDER.get()
    if recorder is not None:
        recorder.set_attributes(values)
