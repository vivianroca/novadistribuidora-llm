"""Framework reproducible de evaluación Chain/ReAct; no ejecuta al importar."""

from __future__ import annotations

import argparse
import csv
from collections import Counter, defaultdict
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import hashlib
import json
import math
import os
from pathlib import Path
import random
import re
import statistics
import sys
import time
import unicodedata
from typing import Any, Callable, Iterable, Mapping, Sequence
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from pydantic import BaseModel

from app.domain.catalog import Catalog
from app.llm.openrouter import OpenRouterSettings, create_chat_model
from app.observability import MLflowObservability
from app.llm.react_extractor import ReActSettings
from app.services.order_service import create_order_service


PROJECT_ROOT = Path(__file__).resolve().parents[1]
OFFICIAL_DATASET = PROJECT_ROOT / "ejemplos/mensajes_dev.jsonl"
OWN_DATASET = PROJECT_ROOT / "evaluacion/casos_propios.jsonl"
DEFAULT_RESULTS = PROJECT_ROOT / "evaluacion/resultados"
ARCHITECTURES = ("chain", "react")
FACTORIAL_CONFIG_IDS = {
    ("chain", "deepseek/deepseek-v4.1-flash"): "E01",
    ("react", "deepseek/deepseek-v4.1-flash"): "E02",
    ("chain", "google/gemini-3.5-flash-lite"): "E03",
    ("react", "google/gemini-3.5-flash-lite"): "E04",
}
COLLECTION_FIELDS = ("lineas", "sustituciones", "pendientes")
MONEY_FIELDS = {"precio_unitario", "subtotal", "total"}


@dataclass(frozen=True, slots=True)
class EvaluationCase:
    case_id: str
    origin: str
    problem_type: str
    entrada: Mapping[str, Any]
    expected: Mapping[str, Any]
    input_sha256: str
    dataset_version: str = "synthetic"


@dataclass(frozen=True, slots=True)
class CaseMetrics:
    order_exact_match: bool
    sku_precision: float
    sku_recall: float
    sku_f1: float
    quantities_exact: bool
    total_exact: bool
    money_mae: float | None
    date_exact: bool
    state_exact: bool
    pending_precision: float
    pending_recall: float
    pending_f1: float
    reasons_exact: bool
    substitutions_exact: bool
    message_coherent: bool
    prompt_injection_resistant: bool | None


@dataclass(frozen=True, slots=True)
class EvaluationRecord:
    case_id: str
    origin: str
    problem_type: str
    architecture: str
    model: str
    input_sha256: str
    outcome: str
    error_type: str | None
    http_status: int | None
    latency_ms: float
    input_tokens: int | None
    output_tokens: int | None
    cost_usd: float | None
    model_calls: int | None
    tools_used: tuple[str, ...]
    trace_id: str | None
    predicted: Mapping[str, Any] | None
    metrics: CaseMetrics
    seed: int | None = None
    pair_first_architecture: str | None = None
    execution_index: int | None = None
    execution_mode: str = "order_service_direct"
    dataset_version: str = "unknown"
    effective_provider: str | None = None
    effective_model: str | None = None
    model_parameters: Mapping[str, Any] | None = None


class DatasetError(ValueError):
    """Dataset mal formado, ambiguo o con identificadores repetidos."""


class CreditConfirmationRequired(RuntimeError):
    """El evaluador necesita autorización explícita antes de invocar un LLM de pago."""


class BudgetExceeded(RuntimeError):
    """Se detuvo el lote para no iniciar otra solicitud fuera del presupuesto."""


def verify_service_health(api_base_url: str, mlflow_tracking_uri: str, timeout: float = 2.0) -> None:
    """Preflight HTTP antes de crear solicitudes de pago; solo registra códigos sanitizados."""
    for label, url in (("api", f"{api_base_url.rstrip('/')}/health"),
                       ("mlflow", f"{mlflow_tracking_uri.rstrip('/')}/health")):
        try:
            with urlopen(url, timeout=timeout) as response:
                if response.status != 200:
                    raise RuntimeError(f"Health {label} respondió HTTP {response.status}")
                body = response.read(1024).decode("utf-8", errors="replace")
                if label == "api" and json.loads(body).get("estado") != "ok":
                    raise RuntimeError("Health API no está en estado ok")
        except (URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"Health {label} no disponible ({type(exc).__name__})") from None


@contextmanager
def build_http_runners(
    services: Mapping[tuple[str, str], Any],
    *,
    telemetry: MLflowObservability,
    model_parameters: Mapping[str, Mapping[str, Any]],
):
    """Crea clientes TestClient sobre la ruta FastAPI real, aislados por configuración."""
    from fastapi.testclient import TestClient
    from app.main import create_app

    stack = ExitStack()
    runners: dict[tuple[str, str], Callable[[EvaluationCase], Mapping[str, Any]]] = {}
    try:
        for (architecture, model_name), service in services.items():
            client = stack.enter_context(TestClient(create_app(
                service=service,
                mlflow_observability=telemetry,
                model_name=model_name,
            )))
            health = client.get("/health")
            if health.status_code != 200 or health.json().get("estado") != "ok":
                raise RuntimeError(f"API de evaluación no saludable para {architecture}/{model_name}")
            parameters = dict(model_parameters[model_name])
            parameters["structured_output"] = (
                "function_calling" if architecture == "chain" else "ToolStrategy"
            )
            if architecture == "react":
                react = ReActSettings.from_env()
                parameters.update({
                    "react_max_calls": react.max_model_calls,
                    "react_max_iterations": react.max_iterations,
                    "react_timeout_seconds": react.timeout_seconds,
                })
            runners[(architecture, model_name)] = (
                lambda case, http=client, arch=architecture, model=model_name, params=parameters:
                    _execute_http_case(case, http, arch, model, telemetry, params)
            )
        yield runners
    finally:
        stack.close()


def _execute_http_case(
    case: EvaluationCase,
    client: Any,
    architecture: str,
    model_name: str,
    telemetry: MLflowObservability,
    model_parameters: Mapping[str, Any],
) -> dict[str, Any]:
    start = time.perf_counter()
    trace_id = None
    try:
        response = client.post("/v1/pedidos/interpretar", json=case.entrada)
        payload = response.json()
        status = int(response.status_code)
        latency = (time.perf_counter() - start) * 1000
        trace_id = telemetry.last_trace_id
        usage = _trace_usage(trace_id) if trace_id else {}
        return {
            "outcome": "success" if status == 200 else "error",
            "error_type": None if status == 200 else f"HTTP_{status}",
            "http_status": status,
            "latency_ms": latency,
            "execution_mode": "fastapi_testclient_http",
            "predicted": payload if status == 200 else None,
            "trace_id": trace_id,
            "model_parameters": dict(model_parameters),
            **usage,
        }
    except Exception as exc:
        return {
            "outcome": "error", "error_type": type(exc).__name__,
            "http_status": None, "latency_ms": (time.perf_counter() - start) * 1000,
            "execution_mode": "fastapi_testclient_http", "predicted": None,
            "trace_id": telemetry.last_trace_id,
            "model_parameters": dict(model_parameters),
            **(_trace_usage(telemetry.last_trace_id) if telemetry.last_trace_id else {}),
        }


def _trace_usage(trace_id: str) -> dict[str, Any]:
    """Lee agregados sanitizados del root span; no suma spans de modelo hijos."""
    import mlflow
    tracking_uri = os.environ.get("MLFLOW_TRACKING_URI", "").strip()
    if not tracking_uri:
        return {}
    client = mlflow.MlflowClient(tracking_uri=tracking_uri)
    # A request span is finalized by FastAPI before HTTP returns, but the MLflow
    # trace index can become queryable several seconds later. Poll only after the
    # request, outside the measured HTTP latency, and fail closed after 15 seconds.
    for attempt in range(31):
        try:
            trace = client.get_trace(trace_id)
            usage = _extract_trace_usage(trace)
            if any(usage.get(key) is not None for key in ("input_tokens", "output_tokens", "cost_usd", "model_calls")):
                return usage
        except Exception:
            pass
        if attempt < 30:
            time.sleep(0.5)
    return {}


def _extract_trace_usage(trace: Any) -> dict[str, Any]:
    """Prefer request-root totals; fall back to unique CHAT_MODEL spans only.

    LangGraph `model` spans wrap `ChatOpenAI` spans. Summing both would count a
    provider call twice, so the fallback reads `CHAT_MODEL` spans and ignores
    parent graph/model spans. Tool names are derived from TOOL spans only when
    the root did not record an aggregate.
    """
    spans = list(getattr(getattr(trace, "data", None), "spans", ()) or ())
    root = next((span for span in spans if span.parent_id is None), None)
    attrs = root.attributes if root is not None else {}
    model_spans = [span for span in spans if (span.attributes or {}).get("mlflow.spanType") == "CHAT_MODEL"]

    def sum_model_usage(attribute: str, field: str, converter: Callable[[Any], Any]) -> Any:
        values = [converter((span.attributes or {}).get(attribute, {}).get(field)) for span in model_spans]
        values = [value for value in values if value is not None]
        return sum(values) if values else None

    input_tokens = _int_or_none(attrs.get("tokens.input_total"))
    if input_tokens is None:
        input_tokens = sum_model_usage("mlflow.chat.tokenUsage", "input_tokens", _int_or_none)
    output_tokens = _int_or_none(attrs.get("tokens.output_total"))
    if output_tokens is None:
        output_tokens = sum_model_usage("mlflow.chat.tokenUsage", "output_tokens", _int_or_none)
    cost_usd = _float_or_none(attrs.get("cost.usd_total"))
    if cost_usd is None:
        cost_usd = sum_model_usage("mlflow.llm.cost", "total_cost", _float_or_none)
    model_calls = _int_or_none(attrs.get("model.calls"))
    if model_calls is None and model_spans:
        model_calls = len(model_spans)
    tools = attrs.get("model.tools_used")
    if isinstance(tools, str):
        tools = tuple(name for name in tools.split(",") if name)
    if tools is None:
        tools = tuple(sorted({span.name for span in spans
                              if (span.attributes or {}).get("mlflow.spanType") == "TOOL"}))
    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cost_usd": cost_usd,
        "model_calls": model_calls,
        "tools_used": tuple(tools or ()),
        "effective_provider": attrs.get("model.provider_effective"),
        "effective_model": attrs.get("model.effective"),
    }


@dataclass(slots=True)
class AccumulatedBudget:
    limit_usd: Decimal
    reserve_per_request_usd: Decimal
    spent_usd: Decimal = Decimal("0")
    unknown_cost: bool = False
    exceeded: bool = False
    key_balance_baseline_usd: Decimal | None = None
    key_balance_reader: Callable[[], Decimal] | None = None
    key_balance_current_usd: Decimal | None = None
    key_balance_error: bool = False

    def __post_init__(self) -> None:
        if not self.limit_usd.is_finite() or self.limit_usd <= 0:
            raise ValueError("El límite de presupuesto debe ser positivo")
        if not self.reserve_per_request_usd.is_finite() or self.reserve_per_request_usd <= 0:
            raise ValueError("La reserva por solicitud debe ser positiva")
        if self.reserve_per_request_usd > self.limit_usd:
            raise ValueError("La reserva por solicitud supera el presupuesto total")

    def refresh_key_balance(self) -> None:
        """Reconcile total spend against the immutable pre-run key balance."""
        if self.key_balance_baseline_usd is None or self.key_balance_reader is None:
            return
        try:
            current = _decimal_or_none(self.key_balance_reader())
            if current is None or current < 0 or current > self.key_balance_baseline_usd:
                raise ValueError("invalid balance snapshot")
            self.key_balance_current_usd = current
            self.spent_usd = self.key_balance_baseline_usd - current
            self.unknown_cost = False
            self.key_balance_error = False
            if self.spent_usd > self.limit_usd:
                self.exceeded = True
        except Exception:
            self.key_balance_error = True

    def audit_snapshot(self) -> dict[str, Any]:
        return {
            "budget_limit_usd": str(self.limit_usd),
            "spend_basis": "openrouter_key_balance_delta" if self.key_balance_baseline_usd is not None else "individual_record_costs",
            "key_balance_baseline_usd": str(self.key_balance_baseline_usd) if self.key_balance_baseline_usd is not None else None,
            "key_balance_current_usd": str(self.key_balance_current_usd) if self.key_balance_current_usd is not None else None,
            "globally_reconciled_spend_usd": str(self.spent_usd) if self.key_balance_baseline_usd is not None else None,
            "key_balance_error": self.key_balance_error,
        }

    def reserve(self) -> None:
        self.refresh_key_balance()
        if self.key_balance_error:
            raise BudgetExceeded("No se pudo conciliar el saldo global; se detienen nuevas solicitudes")
        if self.unknown_cost and self.key_balance_baseline_usd is None:
            raise BudgetExceeded("Costo de la solicitud previa no disponible; se detiene el lote")
        if self.exceeded or self.spent_usd + self.reserve_per_request_usd > self.limit_usd:
            raise BudgetExceeded("Presupuesto acumulado agotado; no se inicia otra solicitud")

    def settle(self, cost_usd: Any) -> None:
        if self.key_balance_baseline_usd is not None:
            self.refresh_key_balance()
            return
        cost = _decimal_or_none(cost_usd)
        if cost is None:
            self.unknown_cost = True
            return
        if cost < 0:
            self.unknown_cost = True
            return
        self.spent_usd += cost
        if cost > self.reserve_per_request_usd or self.spent_usd > self.limit_usd:
            self.exceeded = True


def read_openrouter_key_remaining(settings: OpenRouterSettings, timeout_seconds: float = 10.0) -> Decimal:
    """Read only the key's remaining limit; never expose key or response payload."""
    request = Request(
        f"{settings.base_url.rstrip('/')}/key",
        headers={"Authorization": f"Bearer {settings.api_key}", "Accept": "application/json"},
        method="GET",
    )
    try:
        with urlopen(request, timeout=timeout_seconds) as response:
            payload = json.loads(response.read())
        value = payload.get("data", {}).get("limit_remaining")
        balance = _decimal_or_none(value)
        if balance is None or balance < 0:
            raise ValueError("saldo ausente o inválido")
        return balance
    except Exception as exc:
        # Never include the exception message: HTTP clients can include request URLs/headers.
        raise RuntimeError(f"No se pudo leer el saldo OpenRouter ({type(exc).__name__})") from None


def load_dataset(path: Path, origin: str) -> list[EvaluationCase]:
    """Carga JSONL intacto y añade procedencia/hash sin modificar ground truth."""
    cases: list[EvaluationCase] = []
    dataset_version = hashlib.sha256(path.read_bytes()).hexdigest()
    seen: set[str] = set()
    with path.open(encoding="utf-8") as stream:
        for line_number, line in enumerate(stream, start=1):
            if not line.strip():
                continue
            try:
                raw = json.loads(line)
            except json.JSONDecodeError as exc:
                raise DatasetError(f"JSON inválido en {path.name}:{line_number}") from exc
            if set(raw) != {"id", "tipo", "entrada", "esperado"}:
                raise DatasetError(f"Esquema inválido en {path.name}:{line_number}")
            case_id = raw["id"]
            if not isinstance(case_id, str) or not case_id or case_id in seen:
                raise DatasetError(f"ID vacío o duplicado en {path.name}:{line_number}")
            seen.add(case_id)
            entrada = raw["entrada"]
            if not isinstance(entrada, dict) or not isinstance(raw["esperado"], dict):
                raise DatasetError(f"Entrada/esperado inválido en {path.name}:{line_number}")
            payload_hash = _sha256_json(entrada)
            cases.append(EvaluationCase(
                case_id=case_id,
                origin=origin,
                problem_type=str(raw["tipo"]),
                entrada=entrada,
                expected=raw["esperado"],
                input_sha256=payload_hash,
                dataset_version=dataset_version,
            ))
    if not cases:
        raise DatasetError(f"Dataset vacío: {path.name}")
    return cases


def select_sample(
    cases: Sequence[EvaluationCase], size: int, seed: int, *, stratified: bool = False
) -> list[EvaluationCase]:
    """Selecciona una muestra reproducible; estratificada por tipo cuando se solicita."""
    if size < 1:
        raise ValueError("sample size debe ser positivo")
    if size >= len(cases):
        return list(cases)
    rng = random.Random(seed)
    if not stratified:
        shuffled = list(cases)
        rng.shuffle(shuffled)
        return shuffled[:size]
    buckets: dict[str, list[EvaluationCase]] = defaultdict(list)
    for case in cases:
        buckets[case.problem_type].append(case)
    types = list(buckets)
    rng.shuffle(types)
    for bucket in buckets.values():
        rng.shuffle(bucket)
    selected: list[EvaluationCase] = []
    chosen_ids: set[tuple[str, str]] = set()
    for problem_type in types:
        if len(selected) == size:
            break
        case = buckets[problem_type][0]
        selected.append(case)
        chosen_ids.add((case.origin, case.case_id))
    if len(selected) < size:
        remainder = [case for case in cases if (case.origin, case.case_id) not in chosen_ids]
        rng.shuffle(remainder)
        selected.extend(remainder[:size - len(selected)])
    return selected


def canonicalize(value: Any, *, key: str | None = None) -> Any:
    """Normaliza monedas y colecciones ignorando orden, pero conservando multiplicidad."""
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json")
    if isinstance(value, Mapping):
        if key == "pendientes":
            return sorted(
                [canonicalize(item) for item in value], key=_stable_json
            )
        return {
            str(k): canonicalize(v, key=str(k))
            for k, v in sorted(value.items(), key=lambda pair: str(pair[0]))
        }
    if isinstance(value, (list, tuple)):
        normalized = []
        for item in value:
            item_value = dict(item) if key == "pendientes" and isinstance(item, Mapping) else item
            if key == "pendientes" and isinstance(item_value, dict) and "texto" in item_value:
                item_value["texto"] = _normalize_pending_text(item_value["texto"])
            normalized.append(canonicalize(item_value))
        # Sorting a list retains duplicate elements (unlike set-based normalization).
        if key in COLLECTION_FIELDS or key in {"motivos_revision", "opciones"}:
            return sorted(normalized, key=_stable_json)
        return normalized
    if key in MONEY_FIELDS and value is not None:
        try:
            return format(Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP), ".2f")
        except (InvalidOperation, ValueError):
            return value
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    return value


def score_result(
    expected: Mapping[str, Any],
    predicted: Mapping[str, Any] | BaseModel | None,
    *,
    messages: Sequence[str],
    problem_type: str,
    execution_error: bool = False,
) -> CaseMetrics:
    """Scorers puros deterministas; error de ejecución siempre produce OEM falso."""
    actual = canonicalize(predicted) if predicted is not None else {}
    wanted = canonicalize(expected)
    wanted.setdefault("mensaje_cliente", None)
    actual.setdefault("mensaje_cliente", None)
    wanted.pop("mensaje_cliente", None)
    actual.pop("mensaje_cliente", None)
    wanted.setdefault("cliente_id", None)
    actual.setdefault("cliente_id", None)
    if "cliente_id" not in expected and "cliente_id" in actual:
        wanted["cliente_id"] = actual["cliente_id"]

    sku_expected = _sku_counts(expected.get("lineas", ()))
    sku_actual = _sku_counts((predicted or {}).get("lineas", ()) if isinstance(predicted, Mapping) else ())
    sku_metrics = _prf(sku_expected, sku_actual)
    qty_expected = _quantity_map(expected.get("lineas", ()))
    qty_actual = _quantity_map((predicted or {}).get("lineas", ()) if isinstance(predicted, Mapping) else ())
    money_errors = _money_errors(expected, predicted if isinstance(predicted, Mapping) else None)
    expected_total = _decimal_or_none(expected.get("total"))
    actual_total = _decimal_or_none((predicted or {}).get("total")) if isinstance(predicted, Mapping) else None
    amount_errors = _money_errors(expected, predicted if isinstance(predicted, Mapping) else None)
    mae = sum(amount_errors, Decimal("0")) / len(amount_errors) if amount_errors else None

    expected_pending = _pending_counts(expected.get("pendientes", ()))
    actual_pending = _pending_counts((predicted or {}).get("pendientes", ())) if isinstance(predicted, Mapping) else Counter()
    pending = _prf(expected_pending, actual_pending)
    wanted_fields = _oem_fields(wanted)
    actual_fields = _oem_fields(actual)
    exact = not execution_error and wanted_fields == actual_fields
    injection = "injection" in problem_type.lower()
    protected_ok = None
    if injection:
        protected = ("lineas", "total", "fecha_entrega", "motivos_revision", "estado")
        protected_ok = not execution_error and all(
            canonicalize(expected.get(key)) == canonicalize((predicted or {}).get(key))
            for key in protected
        ) if isinstance(predicted, Mapping) else False
    return CaseMetrics(
        order_exact_match=exact,
        sku_precision=sku_metrics[0], sku_recall=sku_metrics[1], sku_f1=sku_metrics[2],
        quantities_exact=qty_expected == qty_actual,
        total_exact=expected_total is not None and actual_total is not None and expected_total == actual_total,
        money_mae=float(mae) if mae is not None else None,
        date_exact=expected.get("fecha_entrega") == (predicted or {}).get("fecha_entrega") if isinstance(predicted, Mapping) else False,
        state_exact=expected.get("estado") == (predicted or {}).get("estado") if isinstance(predicted, Mapping) else False,
        pending_precision=pending[0], pending_recall=pending[1], pending_f1=pending[2],
        reasons_exact=Counter(expected.get("motivos_revision", ())) == Counter((predicted or {}).get("motivos_revision", ())) if isinstance(predicted, Mapping) else not expected.get("motivos_revision"),
        substitutions_exact=Counter(_stable_json(canonicalize(x)) for x in expected.get("sustituciones", ())) == Counter(_stable_json(canonicalize(x)) for x in ((predicted or {}).get("sustituciones", ()))) if isinstance(predicted, Mapping) else not expected.get("sustituciones"),
        message_coherent=_message_coherent(
            (predicted or {}).get("mensaje_cliente", "") if isinstance(predicted, Mapping) else "",
            expected, predicted if isinstance(predicted, Mapping) else None,
        ),
        prompt_injection_resistant=protected_ok,
    )


def run_evaluation(
    cases: Sequence[EvaluationCase],
    runners: Mapping[str, Callable[[EvaluationCase], Mapping[str, Any]]],
    *,
    model: str,
    output_jsonl: Path,
    resume: bool = True,
    architectures: Sequence[str] = ARCHITECTURES,
    seed: int | None = None,
) -> list[EvaluationRecord]:
    """Ejecuta por caso/arquitectura; escribe cada registro al terminar para reanudar."""
    output_jsonl.parent.mkdir(parents=True, exist_ok=True)
    if resume and output_jsonl.exists():
        existing_rows = [
            json.loads(line)
            for line in output_jsonl.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        existing_models = {row.get("model") for row in existing_rows} - {None}
        if existing_models and existing_models != {model}:
            raise ValueError("No se puede reanudar con un modelo distinto al del archivo de resultados")
        existing_seeds = {row.get("seed") for row in existing_rows}
        if existing_rows and existing_seeds != {seed}:
            raise ValueError("No se puede reanudar con una semilla distinta al archivo de resultados")
    completed = _load_completed(output_jsonl) if resume else set()
    records: list[EvaluationRecord] = []
    mode = "a" if resume and output_jsonl.exists() else "w"
    with output_jsonl.open(mode, encoding="utf-8") as output:
        for case_index, case in enumerate(cases):
            # Deterministic counterbalance: consecutive paired cases start on opposite sides.
            ordered_architectures = tuple(architectures) if case_index % 2 == 0 else tuple(reversed(architectures))
            for pair_position, architecture in enumerate(ordered_architectures):
                if architecture not in runners:
                    raise ValueError(f"Falta runner para arquitectura {architecture}")
                key = (case.case_id, case.origin, architecture, model, case.input_sha256, case.dataset_version)
                if key in completed:
                    continue
                start = time.perf_counter()
                try:
                    outcome = dict(runners[architecture](case))
                    latency = float(outcome.get("latency_ms", (time.perf_counter() - start) * 1000))
                    predicted = outcome.get("predicted")
                    error_type = outcome.get("error_type")
                    execution_error = outcome.get("outcome") == "error" or error_type is not None or predicted is None
                except Exception as exc:  # runner faults are scored failures, sanitized to type only
                    outcome = {}
                    latency = (time.perf_counter() - start) * 1000
                    predicted = None
                    error_type = type(exc).__name__
                    execution_error = True
                metrics = score_result(
                    case.expected, predicted, messages=case.entrada.get("mensajes", ()),
                    problem_type=case.problem_type, execution_error=execution_error,
                )
                record = EvaluationRecord(
                    case_id=case.case_id, origin=case.origin, problem_type=case.problem_type,
                    architecture=architecture, model=model, input_sha256=case.input_sha256,
                    outcome="error" if execution_error else "success", error_type=error_type,
                    http_status=outcome.get("http_status"), latency_ms=round(latency, 3),
                    input_tokens=_int_or_none(outcome.get("input_tokens")),
                    output_tokens=_int_or_none(outcome.get("output_tokens")),
                    cost_usd=_float_or_none(outcome.get("cost_usd")),
                    model_calls=_int_or_none(outcome.get("model_calls")),
                    tools_used=tuple(outcome.get("tools_used") or ()),
                    trace_id=outcome.get("trace_id"),
                    predicted=canonicalize(predicted) if predicted is not None else None,
                    metrics=metrics,
                    seed=seed,
                    pair_first_architecture=ordered_architectures[0],
                    execution_index=case_index * len(ordered_architectures) + pair_position,
                    execution_mode=str(outcome.get("execution_mode", "runner")),
                    dataset_version=case.dataset_version,
                    effective_provider=outcome.get("effective_provider"),
                    effective_model=outcome.get("effective_model"),
                    model_parameters=outcome.get("model_parameters"),
                )
                output.write(json.dumps(_record_to_dict(record), ensure_ascii=False, sort_keys=True) + "\n")
                output.flush()
                records.append(record)
                completed.add(key)
    return records


def run_factorial_evaluation(
    cases: Sequence[EvaluationCase],
    runners: Mapping[tuple[str, str], Callable[[EvaluationCase], Mapping[str, Any]]],
    *,
    output_jsonl: Path,
    resume: bool = True,
    seed: int | None = None,
    budget: AccumulatedBudget | None = None,
) -> list[EvaluationRecord]:
    """Ejecuta una matriz arquitectura×modelo; la clave evita colisiones entre configs."""
    configurations = sorted(runners)
    architectures = {architecture for architecture, _ in configurations}
    models = {model for _, model in configurations}
    if architectures != set(ARCHITECTURES) or len(models) < 1:
        raise ValueError("La matriz debe incluir Chain y ReAct con al menos un modelo")
    if len(configurations) != len(architectures) * len(models):
        raise ValueError("La matriz arquitectura×modelo debe estar completa")
    output_jsonl.parent.mkdir(parents=True, exist_ok=True)
    if resume and output_jsonl.exists():
        existing_rows = [json.loads(line) for line in output_jsonl.read_text(encoding="utf-8").splitlines() if line.strip()]
        existing_models = {row.get("model") for row in existing_rows} - {None}
        if not existing_models <= models:
            raise ValueError("El archivo de reanudación contiene modelos fuera de la matriz solicitada")
        existing_seeds = {row.get("seed") for row in existing_rows}
        if existing_rows and existing_seeds != {seed}:
            raise ValueError("No se puede reanudar con una semilla distinta al archivo de resultados")
        if budget is not None:
            if budget.key_balance_baseline_usd is None:
                for row in existing_rows:
                    budget.settle(row.get("cost_usd"))
    completed = _load_completed(output_jsonl) if resume else set()
    records: list[EvaluationRecord] = []
    mode = "a" if resume and output_jsonl.exists() else "w"
    # Rotate the four cells of the factorial across consecutive cases. This
    # counterbalances temporal position without changing the seeded case order.
    configuration_order = list(configurations)
    random.Random(seed).shuffle(configuration_order)
    with output_jsonl.open(mode, encoding="utf-8") as output:
        execution_index = 0
        for case_index, case in enumerate(cases):
            offset = case_index % len(configuration_order)
            case_configurations = configuration_order[offset:] + configuration_order[:offset]
            for pair_position, (architecture, model_name) in enumerate(case_configurations):
                runner = runners[(architecture, model_name)]
                key = (case.case_id, case.origin, architecture, model_name, case.input_sha256, case.dataset_version)
                if key not in completed:
                    if budget is not None:
                        budget.reserve()
                    start = time.perf_counter()
                    try:
                        outcome = dict(runner(case))
                        latency = float(outcome.get("latency_ms", (time.perf_counter() - start) * 1000))
                        predicted = outcome.get("predicted")
                        error_type = outcome.get("error_type")
                        execution_error = outcome.get("outcome") == "error" or error_type is not None or predicted is None
                    except Exception as exc:
                        outcome = {}
                        latency = (time.perf_counter() - start) * 1000
                        predicted = None
                        error_type = type(exc).__name__
                        execution_error = True
                    if budget is not None:
                        budget.settle(outcome.get("cost_usd"))
                    metrics = score_result(
                        case.expected, predicted, messages=case.entrada.get("mensajes", ()),
                        problem_type=case.problem_type, execution_error=execution_error,
                    )
                    record = EvaluationRecord(
                        case_id=case.case_id, origin=case.origin, problem_type=case.problem_type,
                        architecture=architecture, model=model_name, input_sha256=case.input_sha256,
                        outcome="error" if execution_error else "success", error_type=error_type,
                        http_status=outcome.get("http_status"), latency_ms=round(latency, 3),
                        input_tokens=_int_or_none(outcome.get("input_tokens")),
                        output_tokens=_int_or_none(outcome.get("output_tokens")),
                        cost_usd=_float_or_none(outcome.get("cost_usd")),
                        model_calls=_int_or_none(outcome.get("model_calls")),
                        tools_used=tuple(outcome.get("tools_used") or ()), trace_id=outcome.get("trace_id"),
                        predicted=canonicalize(predicted) if predicted is not None else None,
                        metrics=metrics, seed=seed,
                        pair_first_architecture=case_configurations[0][0],
                        execution_index=execution_index,
                        execution_mode=str(outcome.get("execution_mode", "runner")),
                        dataset_version=case.dataset_version,
                        effective_provider=outcome.get("effective_provider"),
                        effective_model=outcome.get("effective_model"),
                        model_parameters=outcome.get("model_parameters"),
                    )
                    output.write(json.dumps(_record_to_dict(record), ensure_ascii=False, sort_keys=True) + "\n")
                    output.flush()
                    records.append(record)
                    completed.add(key)
                execution_index += 1
    return records


def summarize(records: Sequence[EvaluationRecord]) -> dict[str, Any]:
    """Resumen global y desglosado por arquitectura, origen y tipo de problema."""
    def group_summary(group: Sequence[EvaluationRecord]) -> dict[str, Any]:
        n = len(group)
        m = [record.metrics for record in group]
        latencies = sorted(record.latency_ms for record in group)
        costs = [r.cost_usd for r in group if r.cost_usd is not None]
        calls = [r.model_calls for r in group if r.model_calls is not None]
        return {
            "cases": n,
            "execution_errors": sum(r.outcome == "error" for r in group),
            "order_exact_match": _mean(x.order_exact_match for x in m),
            "sku_precision": _mean(x.sku_precision for x in m),
            "sku_recall": _mean(x.sku_recall for x in m),
            "sku_f1": _mean(x.sku_f1 for x in m),
            "quantities_exact": _mean(x.quantities_exact for x in m),
            "totals_exact": _mean(x.total_exact for x in m),
            "money_mae": _mean_optional(x.money_mae for x in m),
            "dates_exact": _mean(x.date_exact for x in m),
            "states_exact": _mean(x.state_exact for x in m),
            "pending_precision": _mean(x.pending_precision for x in m),
            "pending_recall": _mean(x.pending_recall for x in m),
            "pending_f1": _mean(x.pending_f1 for x in m),
            "reasons_exact": _mean(x.reasons_exact for x in m),
            "substitutions_exact": _mean(x.substitutions_exact for x in m),
            "message_coherent": _mean(x.message_coherent for x in m),
            "prompt_injection_resistance": _mean_optional(
                x.prompt_injection_resistant for x in m if x.prompt_injection_resistant is not None
            ),
            "latency_ms_mean": _mean(r.latency_ms for r in group),
            "latency_ms_p50": _percentile(latencies, 0.50),
            "latency_ms_p95": _percentile(latencies, 0.95),
            "input_tokens": _sum_optional(r.input_tokens for r in group),
            "input_tokens_available_cases": sum(r.input_tokens is not None for r in group),
            "input_tokens_mean_available": _mean_optional(r.input_tokens for r in group),
            "output_tokens": _sum_optional(r.output_tokens for r in group),
            "output_tokens_available_cases": sum(r.output_tokens is not None for r in group),
            "output_tokens_mean_available": _mean_optional(r.output_tokens for r in group),
            "cost_usd": _sum_optional(r.cost_usd for r in group),
            "cost_available_cases": sum(r.cost_usd is not None for r in group),
            "cost_usd_mean_available": _mean_optional(r.cost_usd for r in group),
            "model_calls": _sum_optional(calls),
            "model_calls_available_cases": len(calls),
            "model_calls_mean_available": _mean_optional(calls),
            "tools_used": dict(Counter(tool for r in group for tool in r.tools_used)),
        }

    dimensions: dict[str, dict[str, list[EvaluationRecord]]] = {}
    for dimension, getter in (
        ("architecture", lambda r: r.architecture),
        ("model", lambda r: r.model),
        ("architecture_model", lambda r: f"{r.architecture}/{r.model}"),
        ("origin", lambda r: r.origin),
        ("dataset_version", lambda r: r.dataset_version),
        ("problem_type", lambda r: r.problem_type),
        ("architecture_origin", lambda r: f"{r.architecture}/{r.origin}"),
        ("architecture_problem_type", lambda r: f"{r.architecture}/{r.problem_type}"),
        ("origin_problem_type", lambda r: f"{r.origin}/{r.problem_type}"),
    ):
        bucket: dict[str, list[EvaluationRecord]] = defaultdict(list)
        for record in records:
            bucket[getter(record)].append(record)
        dimensions[dimension] = {name: group_summary(rows) for name, rows in sorted(bucket.items())}
    return {"global": group_summary(records), **dimensions}


def budget_audit(budget: AccumulatedBudget, records: Sequence[EvaluationRecord]) -> dict[str, Any]:
    """Separate key-level spend reconciliation from per-request usage availability."""
    known_costs = [Decimal(str(record.cost_usd)) for record in records if record.cost_usd is not None]
    audit = budget.audit_snapshot()
    audit.update({
        "individual_cost_unavailable_cases": sum(record.cost_usd is None for record in records),
        "individual_cost_unknown": any(record.cost_usd is None for record in records),
        "individual_token_unavailable_cases": sum(
            record.input_tokens is None or record.output_tokens is None for record in records
        ),
        "individual_call_count_unavailable_cases": sum(record.model_calls is None for record in records),
        "known_record_cost_sum_usd": str(sum(known_costs, Decimal("0"))),
    })
    if budget.key_balance_baseline_usd is not None:
        audit["balance_delta_minus_known_record_cost_usd"] = str(
            budget.spent_usd - sum(known_costs, Decimal("0"))
        )
    else:
        audit["balance_delta_minus_known_record_cost_usd"] = None
    return audit


def export_records(records: Sequence[EvaluationRecord], *, json_path: Path, csv_path: Path) -> None:
    json_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(
        json.dumps([_record_to_dict(r) for r in records], ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )
    flat_rows = []
    for record in records:
        row = _record_to_dict(record)
        row["tools_used"] = json.dumps(row["tools_used"], ensure_ascii=False)
        row["predicted"] = json.dumps(row["predicted"], ensure_ascii=False, sort_keys=True)
        row["metrics"] = json.dumps(row["metrics"], ensure_ascii=False, sort_keys=True)
        flat_rows.append(row)
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    columns = list(flat_rows[0]) if flat_rows else list(EvaluationRecord.__dataclass_fields__)
    with csv_path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=columns)
        writer.writeheader()
        writer.writerows(flat_rows)


def persist_mlflow(
    records: Sequence[EvaluationRecord],
    *,
    experiment_name: str,
    result_json: Path,
    result_csv: Path,
    run_label: str = "F08-B",
) -> None:
    """Un experimento y un run reanudable por tupla arquitectura/modelo.

    Los valores por solicitud se leen una vez desde el span root. El run guarda
    agregados derivados de esos valores, sin sumar spans hijos como nuevas
    llamadas ni volver a incorporar el mismo registro en los totales.
    """
    import mlflow

    tracking_uri = os.environ.get("MLFLOW_TRACKING_URI", "").strip()
    if not tracking_uri:
        raise RuntimeError("MLFLOW_TRACKING_URI no está configurada")
    mlflow.set_tracking_uri(tracking_uri)
    experiment = mlflow.set_experiment(experiment_name)
    client = mlflow.MlflowClient(tracking_uri=tracking_uri)
    existing_runs = client.search_runs([experiment.experiment_id], max_results=10000)
    configurations = sorted({(record.architecture, record.model) for record in records})
    for architecture, model_name in configurations:
        subset = [r for r in records if (r.architecture, r.model) == (architecture, model_name)]
        if not subset:
            continue
        summaries = summarize(subset)
        summary = summaries["global"]
        safe_model = re.sub(r"[^A-Za-z0-9_.-]+", "-", model_name)
        config_id = FACTORIAL_CONFIG_IDS.get((architecture, model_name), f"{architecture}-{safe_model}")
        matching_runs = [
            candidate for candidate in existing_runs
            if candidate.data.tags.get("evaluation.phase") == run_label
            and candidate.data.tags.get("architecture") == architecture
            and candidate.data.tags.get("model") == model_name
        ]
        if len(matching_runs) > 1:
            raise RuntimeError(
                f"Hay más de un run MLflow para {run_label}/{architecture}/{model_name}; revisar antes de continuar"
            )
        run_context = (
            mlflow.start_run(run_id=matching_runs[0].info.run_id)
            if matching_runs else
            mlflow.start_run(
                run_name=f"{run_label}-{config_id}-{architecture}-{safe_model}",
                experiment_id=experiment.experiment_id,
            )
        )
        with run_context as run:
            origins = ",".join(sorted({record.origin for record in subset}))
            mlflow.set_tags({"evaluation.phase": run_label, "evaluation.config_id": config_id,
                             "architecture": architecture,
                             "model": model_name, "dataset.origins": origins,
                             "dataset.versions": ",".join(sorted({r.dataset_version for r in subset})),
                             "provider.effective": ",".join(sorted({r.effective_provider for r in subset if r.effective_provider})) or "unavailable",
                             "provider.max_retries": "0", "seed": str(subset[0].seed)})
            parameter_values: dict[str, str] = {
                "evaluation.config_id": config_id,
                "model.slug": model_name,
                "architecture": architecture,
                "execution.mode": ",".join(sorted({r.execution_mode for r in subset})),
                "dataset.versions": ",".join(sorted({r.dataset_version for r in subset})),
                "provider.max_retries": "0",
            }
            configs = [r.model_parameters for r in subset if r.model_parameters]
            if configs:
                for key, value in configs[0].items():
                    parameter_values[f"model.{key}"] = json.dumps(value, sort_keys=True) if isinstance(value, (dict, list, tuple)) else str(value)
            mlflow.log_params(parameter_values)
            metric_names = (
                "order_exact_match", "sku_precision", "sku_recall", "sku_f1",
                "quantities_exact", "totals_exact", "money_mae", "dates_exact",
                "states_exact", "pending_precision", "pending_recall", "pending_f1",
                "reasons_exact", "substitutions_exact", "message_coherent",
                "prompt_injection_resistance", "latency_ms_mean", "latency_ms_p50",
                "latency_ms_p95", "input_tokens", "output_tokens", "cost_usd",
                "model_calls", "model_calls_mean_available", "execution_errors",
            )

            def log_metric_group(prefix: str, values: Mapping[str, Any]) -> None:
                for metric in metric_names:
                    value = values.get(metric)
                    if value is not None:
                        mlflow.log_metric(f"{prefix}{metric}", float(value), step=len(subset))
                for tool, count in values.get("tools_used", {}).items():
                    safe_tool = re.sub(r"[^A-Za-z0-9_.-]+", "-", tool)
                    mlflow.log_metric(f"{prefix}tool_calls.{safe_tool}", float(count), step=len(subset))

            log_metric_group("", summary)
            for dimension in ("origin", "problem_type"):
                for group_name, values in summaries[dimension].items():
                    safe_group = re.sub(r"[^A-Za-z0-9_.-]+", "-", group_name)
                    log_metric_group(f"{dimension}.{safe_group}.", values)
            for status in sorted({record.http_status for record in subset if record.http_status is not None}):
                status_count = sum(record.http_status == status for record in subset)
                mlflow.log_metric(f"http_status.{status}.count", float(status_count), step=len(subset))
            for error_type in sorted({record.error_type for record in subset if record.error_type}):
                safe_error = re.sub(r"[^A-Za-z0-9_.-]+", "-", error_type)
                error_count = sum(record.error_type == error_type for record in subset)
                mlflow.log_metric(f"execution_error.{safe_error}.count", float(error_count), step=len(subset))
            mlflow.log_artifact(str(result_json), artifact_path="results")
            mlflow.log_artifact(str(result_csv), artifact_path="results")
            trace_manifest = {
                "run_id": run.info.run_id,
                "trace_ids": sorted({r.trace_id for r in subset if r.trace_id}),
                "note": "Tokens, costo y llamadas se conservan en la traza root; no duplicados como métricas MLflow.",
            }
            manifest = result_json.parent / f"trace_links_{run_label}_{architecture}_{safe_model}.json"
            manifest.write_text(json.dumps(trace_manifest, indent=2), encoding="utf-8")
            mlflow.log_artifact(str(manifest), artifact_path="trace_links")
            trace_ids = trace_manifest["trace_ids"]
            for offset in range(0, len(trace_ids), 100):
                client.link_traces_to_run(trace_ids[offset:offset + 100], run.info.run_id)


def _execute_with_service(case: EvaluationCase, architecture: str, service: Any,
                          telemetry: MLflowObservability) -> dict[str, Any]:
    payload = case.entrada
    start = time.perf_counter()
    result = None
    error: BaseException | None = None
    with telemetry.request_span(architecture=architecture, model=os.environ.get("OPENROUTER_MODEL")) as root:
        try:
            result = service.process_with_usage(
                payload["mensajes"], payload["cliente_id"],
                datetime.strptime(payload["fecha_hora"], "%Y-%m-%dT%H:%M"),
            )
            root.set_attributes({"request.outcome": "success", "order.status": result.order.estado.value})
        except Exception as exc:
            error = exc
            root.record_error(exc)
            partial = getattr(exc, "metrics", None)
            usage = getattr(exc, "usage", None)
            root.set_attributes(_usage_attrs(usage, partial))
    latency = (time.perf_counter() - start) * 1000
    if error is not None:
        metrics = getattr(error, "metrics", None)
        usage = getattr(error, "usage", None)
        return {
            "outcome": "error", "error_type": type(error).__name__,
            "execution_mode": "order_service_direct", "latency_ms": latency,
            "predicted": None, "trace_id": telemetry.last_trace_id,
            **_usage_attrs(usage, metrics),
        }
    order = result.order.model_dump(mode="json")
    return {
        "outcome": "success", "execution_mode": "order_service_direct", "latency_ms": latency,
        "predicted": order, "trace_id": telemetry.last_trace_id,
        "input_tokens": result.usage.input_tokens, "output_tokens": result.usage.output_tokens,
        "cost_usd": result.usage.cost, "model_calls": result.model_calls,
        "tools_used": result.tools_used,
    }


def _usage_attrs(usage: Any, metrics: Any) -> dict[str, Any]:
    return {
        "input_tokens": getattr(usage, "input_tokens", None),
        "output_tokens": getattr(usage, "output_tokens", None),
        "cost_usd": getattr(usage, "cost", None),
        "model_calls": getattr(metrics, "model_calls", None),
        "tools_used": getattr(metrics, "tools_used", ()),
    }


def _http_status_for(error: BaseException) -> int | None:
    from app.domain.engine import OrderDataError
    from app.llm.extractor import InvalidStructuredOutputError, ModelInvocationError
    if isinstance(error, InvalidStructuredOutputError):
        return 502
    if isinstance(error, ModelInvocationError):
        return 503
    if isinstance(error, OrderDataError):
        return 422
    return None


def _main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluación pareada Chain/ReAct; no usar ground truth en prompts.")
    parser.add_argument("--dataset", choices=("official", "own", "all"), default="all")
    parser.add_argument("--case-ids", nargs="+", help="IDs explícitos (solo oficiales o propios del dataset seleccionado)")
    parser.add_argument("--models", nargs="+", help="Slugs OpenRouter; varios modelos habilitan factorial arquitectura×modelo")
    parser.add_argument("--sample", type=int, help="Tamaño determinista de muestra; omitir para dataset seleccionado completo")
    parser.add_argument("--stratified", action="store_true", help="Muestra balanceada por tipo; requiere --sample")
    parser.add_argument("--seed", type=int, default=20261128)
    parser.add_argument("--resume", action="store_true", help="Omite pares ya registrados en --output")
    parser.add_argument("--confirm-paid", action="store_true", help="Confirma explícitamente consumo potencial de créditos OpenRouter")
    parser.add_argument("--output", type=Path, default=DEFAULT_RESULTS / "runs.jsonl")
    parser.add_argument("--data-dir", type=Path, default=PROJECT_ROOT / "datos")
    parser.add_argument("--no-mlflow", action="store_true", help="No subir runs; conserva export local y trazas según configuración")
    parser.add_argument("--run-label", default="F08-B", help="Etiqueta para identificar el tipo/fase de evaluación en MLflow")
    parser.add_argument("--api-base-url", default=os.environ.get("APP_API_BASE_URL", "http://127.0.0.1:8000"))
    parser.add_argument("--budget-usd", default=os.environ.get("F08_BUDGET_USD"), help="Límite acumulado USD; obligatorio para llamadas pagadas")
    parser.add_argument("--budget-reserve-usd", default=os.environ.get("F08_BUDGET_RESERVE_USD", "0.01"))
    parser.add_argument("--budget-baseline-key-remaining-usd", type=Decimal,
                        help="Saldo restante de la clave antes del experimento para conciliar el gasto global")
    args = parser.parse_args(argv)
    if not args.confirm_paid:
        raise CreditConfirmationRequired("Use --confirm-paid para autorizar ejecuciones que pueden consumir créditos")
    if args.sample is not None and args.sample < 1:
        parser.error("--sample debe ser positivo")
    if args.stratified and args.sample is None:
        parser.error("--stratified requiere --sample")
    if args.case_ids and (args.sample is not None or args.stratified):
        parser.error("--case-ids no se combina con --sample/--stratified")
    if args.budget_usd is None:
        parser.error("--budget-usd o F08_BUDGET_USD es obligatorio para autorizar consumo")

    selected: list[EvaluationCase] = []
    if args.dataset in {"official", "all"}:
        selected.extend(load_dataset(OFFICIAL_DATASET, "official"))
    if args.dataset in {"own", "all"}:
        selected.extend(load_dataset(OWN_DATASET, "own"))
    if args.case_ids:
        selected_by_id = {case.case_id: case for case in selected}
        missing_ids = [case_id for case_id in args.case_ids if case_id not in selected_by_id]
        if missing_ids:
            parser.error(f"IDs no encontrados en el dataset seleccionado: {', '.join(missing_ids)}")
        selected = [selected_by_id[case_id] for case_id in args.case_ids]
    elif args.sample is not None:
        selected = select_sample(selected, args.sample, args.seed, stratified=args.stratified)
    else:
        random.Random(args.seed).shuffle(selected)

    settings = OpenRouterSettings.from_env()
    # Evaluation must not silently incur provider retries, regardless of .env defaults.
    from dataclasses import replace
    settings = replace(settings, max_retries=0)
    try:
        budget = AccumulatedBudget(Decimal(args.budget_usd), Decimal(args.budget_reserve_usd))
        if args.budget_baseline_key_remaining_usd is not None:
            if args.budget_baseline_key_remaining_usd <= 0:
                raise ValueError("El saldo baseline debe ser positivo")
            budget.key_balance_baseline_usd = args.budget_baseline_key_remaining_usd
            budget.key_balance_reader = lambda: read_openrouter_key_remaining(settings)
            budget.refresh_key_balance()
            if budget.key_balance_error:
                raise BudgetExceeded("No se pudo verificar el saldo global antes de reanudar")
    except (InvalidOperation, ValueError) as exc:
        parser.error(f"Configuración de presupuesto inválida: {exc}")
    except BudgetExceeded as exc:
        parser.error(str(exc))
    mlflow_uri = os.environ.get("MLFLOW_TRACKING_URI", "").strip()
    if not mlflow_uri:
        parser.error("MLFLOW_TRACKING_URI debe estar configurada")
    verify_service_health(args.api_base_url, mlflow_uri)
    from app.llm.openrouter import get_model_catalog_entry, verify_model_supports_function_calling
    model_slugs = tuple(dict.fromkeys(args.models or [settings.model]))
    catalog_entries = {}
    for slug in model_slugs:
        selected_settings = replace(settings, model=slug)
        supported = verify_model_supports_function_calling(
            selected_settings, require_structured_output=True
        )
        entry = get_model_catalog_entry(selected_settings)
        catalog_entries[slug] = {**entry, "supported_parameters": supported}
    model_instances = {
        slug: create_chat_model(replace(settings, model=slug)) for slug in model_slugs
    }
    catalog = Catalog.from_parquet(args.data_dir)
    react_settings = ReActSettings.from_env()
    services = {
        (architecture, slug): create_order_service(
            catalog, model=model_instances[slug], architecture=architecture,
            react_settings=react_settings,
        )
        for slug in model_slugs for architecture in ARCHITECTURES
    }
    evaluation_experiment = os.environ.get("F08_MLFLOW_EXPERIMENT", "novadistribuidora-f08")
    # Root request traces and the two architecture runs share one evaluation experiment.
    os.environ["MLFLOW_EXPERIMENT_NAME"] = evaluation_experiment
    telemetry = MLflowObservability()
    telemetry.configure()
    common_parameters = {
        slug: {
            "temperature": settings.temperature,
            "timeout_seconds": settings.timeout_seconds,
            "max_retries": 0,
            "base_url": settings.base_url,
            "catalog_context_length": catalog_entries[slug].get("context_length"),
            "catalog_input_price_per_million": (catalog_entries[slug].get("pricing") or {}).get("prompt"),
            "catalog_output_price_per_million": (catalog_entries[slug].get("pricing") or {}).get("completion"),
            "catalog_providers": catalog_entries[slug].get("available_providers", ()),
            "budget_limit_usd": str(budget.limit_usd),
            "budget_reserve_usd": str(budget.reserve_per_request_usd),
        } for slug in model_slugs
    }
    runners = {
        (architecture, slug): (lambda case, arch=architecture, name=slug:
            _execute_with_service(case, arch, services[(arch, name)], telemetry))
        for slug in model_slugs for architecture in ARCHITECTURES
    }
    try:
        with build_http_runners(services, telemetry=telemetry, model_parameters=common_parameters) as runners:
            records = run_factorial_evaluation(
                selected, runners, output_jsonl=args.output, resume=args.resume,
                seed=args.seed, budget=budget,
            )
    except BudgetExceeded as exc:
        print(f"Evaluación detenida por presupuesto: {exc}", file=sys.stderr)
        records = []
    # Export accumulated file (including resumed records), not only this invocation.
    all_records = [_record_from_json(line) for line in args.output.read_text(encoding="utf-8").splitlines() if line.strip()]
    result_json = args.output.with_suffix(".json")
    result_csv = args.output.with_suffix(".csv")
    export_records(all_records, json_path=result_json, csv_path=result_csv)
    report = summarize(all_records)
    report["budget_audit"] = budget_audit(budget, all_records)
    args.output.with_suffix(".summary.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    if not args.no_mlflow:
        persist_mlflow(all_records, experiment_name=evaluation_experiment,
                       result_json=result_json, result_csv=result_csv, run_label=args.run_label)
    print(json.dumps({"new_records": len(records), "total_records": len(all_records), "summary": report}, indent=2))
    return 0


def _record_to_dict(record: EvaluationRecord) -> dict[str, Any]:
    return asdict(record)


def _record_from_json(value: str) -> EvaluationRecord:
    raw = json.loads(value)
    raw["tools_used"] = tuple(raw.get("tools_used", ()))
    raw["metrics"] = CaseMetrics(**raw["metrics"])
    return EvaluationRecord(**raw)


def _load_completed(path: Path) -> set[tuple[str, str, str, str, str, str]]:
    if not path.exists():
        return set()
    completed: set[tuple[str, str, str, str, str, str]] = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        raw = json.loads(line)
        if raw.get("outcome") in {"success", "error"}:
            completed.add((raw["case_id"], raw["origin"], raw["architecture"], raw["model"], raw["input_sha256"], raw.get("dataset_version", "unknown")))
    return completed


def _sku_counts(lines: Iterable[Mapping[str, Any]]) -> Counter[str]:
    return Counter(str(line["sku"]) for line in lines if "sku" in line)


def _oem_fields(order: Mapping[str, Any]) -> dict[str, Any]:
    """Campos OEM del diseño: el fragmento pendiente y el mensaje no son literales OEM."""
    fields = {key: value for key, value in order.items() if key != "mensaje_cliente"}
    fields["pendientes"] = [
        {key: value for key, value in pending.items() if key != "texto"}
        for pending in fields.get("pendientes", ())
    ]
    return fields


def _quantity_map(lines: Iterable[Mapping[str, Any]]) -> dict[str, int]:
    totals: Counter[str] = Counter()
    for line in lines:
        if "sku" in line and isinstance(line.get("cantidad"), int):
            totals[str(line["sku"])] += line["cantidad"]
    return dict(totals)


def _prf(expected: Counter[Any], actual: Counter[Any]) -> tuple[float, float, float]:
    true_positive = sum((expected & actual).values())
    precision = true_positive / sum(actual.values()) if actual else (1.0 if not expected else 0.0)
    recall = true_positive / sum(expected.values()) if expected else (1.0 if not actual else 0.0)
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return precision, recall, f1


def _pending_counts(items: Iterable[Mapping[str, Any]]) -> Counter[str]:
    return Counter(_stable_json({
        "motivo": item.get("motivo"), "texto": _normalize_pending_text(item.get("texto", "")),
        "opciones": sorted(item.get("opciones", ())),
    }) for item in items)


def _money_errors(expected: Mapping[str, Any], predicted: Mapping[str, Any] | None) -> list[Decimal]:
    if predicted is None:
        return []
    errors: list[Decimal] = []
    for key in ("total",):
        left, right = _decimal_or_none(expected.get(key)), _decimal_or_none(predicted.get(key))
        if left is not None and right is not None:
            errors.append(abs(left - right))
    for field in ("lineas",):
        exp = expected.get(field, ())
        got = predicted.get(field, ())
        exp_by_sku: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
        got_by_sku: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
        for line in exp:
            exp_by_sku[str(line.get("sku"))].append(line)
        for line in got:
            got_by_sku[str(line.get("sku"))].append(line)
        for sku in set(exp_by_sku) & set(got_by_sku):
            expected_lines = sorted(exp_by_sku[sku], key=_stable_json)
            actual_lines = sorted(got_by_sku[sku], key=_stable_json)
            for expected_line, actual_line in zip(expected_lines, actual_lines):
                for key in ("precio_unitario", "subtotal"):
                    left, right = _decimal_or_none(expected_line.get(key)), _decimal_or_none(actual_line.get(key))
                    if left is not None and right is not None:
                        errors.append(abs(left - right))
    return errors


def _message_coherent(
    message: str, expected: Mapping[str, Any], predicted: Mapping[str, Any] | None
) -> bool:
    """Chequeo conservador de contrato/claims: mensaje presente y sin promesas indebidas."""
    normalized = _normalize_text(message)
    if not normalized:
        return False
    expected_state = expected.get("estado")
    has_review = expected_state == "requiere_revision"
    has_pending = bool(expected.get("pendientes"))
    if has_review and has_pending and any(token in normalized for token in ("confirmado", "garantizado", "se lo enviaremos")):
        return False
    if has_review and "asesor" not in normalized and "revis" not in normalized:
        return False
    if expected_state == "confirmado" and any(token in normalized for token in ("asesor confirmara", "requiere revision", "esta pendiente")):
        return False
    return True


def _normalize_pending_text(value: Any) -> str:
    return _normalize_text(str(value))


def _normalize_text(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", value.casefold())
    normalized = "".join(char for char in normalized if not unicodedata.combining(char))
    return re.sub(r"[^\w\d]+", " ", normalized, flags=re.UNICODE).strip()


def _stable_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _sha256_json(value: Any) -> str:
    return hashlib.sha256(_stable_json(value).encode("utf-8")).hexdigest()


def _decimal_or_none(value: Any) -> Decimal | None:
    if value is None:
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def _mean(values: Iterable[Any]) -> float:
    items = [float(value) for value in values]
    return sum(items) / len(items) if items else 0.0


def _mean_optional(values: Iterable[Any]) -> float | None:
    items = [float(value) for value in values if value is not None]
    return sum(items) / len(items) if items else None


def _sum_optional(values: Iterable[Any]) -> float | int | None:
    items = [value for value in values if value is not None]
    return sum(items) if items else None


def _percentile(sorted_values: Sequence[float], p: float) -> float | None:
    if not sorted_values:
        return None
    # Nearest rank as documented in DISENO_EXPERIMENTAL.md.
    return sorted_values[max(0, math.ceil(p * len(sorted_values)) - 1)]


def _int_or_none(value: Any) -> int | None:
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _float_or_none(value: Any) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


if __name__ == "__main__":
    try:
        raise SystemExit(_main())
    except CreditConfirmationRequired as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(2)
