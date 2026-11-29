"""API HTTP del laboratorio; las decisiones comerciales permanecen en el motor."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
import re
import os
from time import perf_counter
from typing import Callable, Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.domain.catalog import Catalog
from app.domain.engine import OrderDataError
from app.domain.models import OrderResponse
from app.llm.extractor import (
    ExtractionInputError,
    ExtractionError,
    InvalidStructuredOutputError,
    ModelInvocationError,
)
from app.llm.react_extractor import start_react_runtime, stop_react_runtime
from app.observability import MLflowObservability, observability as default_observability
from app.services.order_service import OrderService, create_order_service


_RECEIVED_AT = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$")


class OrderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cliente_id: str = Field(min_length=1)
    fecha_hora: str
    mensajes: list[str] = Field(min_length=1)

    @field_validator("cliente_id")
    @classmethod
    def validate_customer_id(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("debe ser texto no vacío")
        return value

    @field_validator("fecha_hora")
    @classmethod
    def validate_received_at(cls, value: str) -> str:
        if not _RECEIVED_AT.fullmatch(value):
            raise ValueError("debe usar YYYY-MM-DDTHH:MM en hora de Guatemala")
        try:
            datetime.strptime(value, "%Y-%m-%dT%H:%M")
        except ValueError:
            raise ValueError("fecha u hora inválida") from None
        return value

    @field_validator("mensajes")
    @classmethod
    def validate_messages(cls, value: list[str]) -> list[str]:
        if any(not message.strip() for message in value):
            raise ValueError("cada mensaje debe ser texto no vacío")
        return value


class HealthResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    estado: Literal["ok", "degradado"]
    motivo: str | None = None


DependencyCheck = Callable[[], bool]


def create_app(
    *,
    catalog: Catalog | None = None,
    service: OrderService | None = None,
    data_dir: Path = Path("datos"),
    dependency_checks: dict[str, DependencyCheck] | None = None,
    mlflow_observability: MLflowObservability | None = None,
    model_name: str | None = None,
) -> FastAPI:
    """Construye la aplicación; `dependency_checks` permite añadir MLflow después."""
    checks = dict(dependency_checks or {})
    telemetry = mlflow_observability or default_observability

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        try:
            telemetry.configure()
        except Exception:
            # Observabilidad es best-effort y nunca debe bloquear la API.
            pass
        application.state.service = service
        application.state.startup_issue = None
        selected_catalog = catalog
        try:
            if application.state.service is None:
                if selected_catalog is None:
                    selected_catalog = Catalog.from_parquet(data_dir)
                application.state.service = create_order_service(selected_catalog)
            if getattr(application.state.service, "architecture", "chain") == "react":
                start_react_runtime()
        except Exception:
            # No incluir rutas, configuración, mensajes de proveedor ni secretos en HTTP.
            application.state.service = None
            application.state.startup_issue = "servicio_no_disponible"
        try:
            yield
        finally:
            if getattr(service or application.state.service, "architecture", "chain") == "react":
                stop_react_runtime()

    application = FastAPI(
        title="NovaDistribuidora API",
        version="1.0.0",
        lifespan=lifespan,
    )

    @application.exception_handler(RequestValidationError)
    async def request_validation_handler(_: Request, exc: RequestValidationError):
        # No reflejar valores enviados por el cliente en el detalle de error.
        fields = [".".join(str(part) for part in error.get("loc", ()) if part != "body")
                  for error in exc.errors()]
        return JSONResponse(
            status_code=422,
            content={"detail": "Solicitud inválida" + (f": {', '.join(fields)}" if fields else "")},
        )

    @application.get("/health", response_model=HealthResponse, response_model_exclude_none=True)
    async def health() -> HealthResponse:
        if application.state.service is None:
            return HealthResponse(estado="degradado", motivo=application.state.startup_issue or "servicio_no_disponible")
        if "mlflow" in checks:
            try:
                mlflow_available = checks["mlflow"]()
            except Exception:
                mlflow_available = False
            if not mlflow_available:
                return HealthResponse(estado="degradado", motivo="dependencia_no_disponible:mlflow")
        else:
            try:
                mlflow_available, mlflow_reason = telemetry.health()
            except Exception:
                mlflow_available, mlflow_reason = False, "mlflow_no_disponible"
            if not mlflow_available:
                return HealthResponse(estado="degradado", motivo=mlflow_reason or "mlflow_no_disponible")
        for name, check in checks.items():
            if name == "mlflow":
                continue
            try:
                available = check()
            except Exception:
                available = False
            if not available:
                # `name` es configuración local del servidor; no se refleja excepción alguna.
                return HealthResponse(estado="degradado", motivo=f"dependencia_no_disponible:{name}")
        return HealthResponse(estado="ok")

    @application.post("/v1/pedidos/interpretar", response_model=OrderResponse)
    def interpret_order(payload: OrderRequest, request: Request) -> OrderResponse:
        order_service: OrderService | None = request.app.state.service
        if order_service is None:
            raise HTTPException(status_code=503, detail="Servicio de pedidos no disponible")
        if payload.cliente_id not in order_service.catalog.customers:
            raise HTTPException(status_code=404, detail="Cliente inexistente")
        architecture = getattr(order_service, "architecture", "chain")
        selected_model_name = model_name or os.environ.get("OPENROUTER_MODEL") or None
        request_started = perf_counter()
        try:
            with telemetry.request_span(architecture=architecture, model=selected_model_name) as trace:
                try:
                    result = order_service.process_with_usage(
                        payload.mensajes,
                        payload.cliente_id,
                        datetime.strptime(payload.fecha_hora, "%Y-%m-%dT%H:%M"),
                    )
                except Exception as exc:
                    trace.record_error(exc)
                    trace.set_attributes({"request.latency_ms": round((perf_counter() - request_started) * 1000, 3)})
                    _record_partial_metrics(trace, exc)
                    raise
                trace.set_attributes({
                    "request.outcome": "success",
                    "request.latency_ms": round((perf_counter() - request_started) * 1000, 3),
                    "order.status": result.order.estado.value,
                    "order.lines_count": len(result.order.lineas),
                })
            order = result.order
        except ExtractionInputError:
            raise HTTPException(status_code=422, detail="Solicitud de extracción inválida") from None
        except InvalidStructuredOutputError:
            raise HTTPException(status_code=502, detail="Respuesta estructurada inválida") from None
        except ModelInvocationError:
            raise HTTPException(status_code=503, detail="Servicio de interpretación no disponible") from None
        except ExtractionError:
            raise HTTPException(status_code=503, detail="Servicio de interpretación no disponible") from None
        except OrderDataError:
            # Casos excepcionales sin resultado definido por política: no inventar estado ni motivo.
            raise HTTPException(
                status_code=422,
                detail="No se puede resolver la solicitud con las reglas documentadas",
            ) from None
        except Exception:
            raise HTTPException(status_code=500, detail="Error interno al procesar el pedido") from None
        return order

    return application


app = create_app()


def _record_partial_metrics(trace, error: BaseException) -> None:
    """Conserva uso agregado disponible sin inspeccionar mensajes de excepción."""
    metrics = getattr(error, "metrics", None)
    usage = getattr(error, "usage", None)
    values = {}
    if metrics is not None:
        values["model.calls"] = getattr(metrics, "model_calls", None)
        values["model.tools_used"] = getattr(metrics, "tools_used", ())
    if usage is not None:
        values["tokens.accounting_scope"] = "request_aggregate"
        values["tokens.input_total"] = getattr(usage, "input_tokens", None)
        values["tokens.output_total"] = getattr(usage, "output_tokens", None)
        values["cost.usd_total"] = getattr(usage, "cost", None)
        values["model.provider_effective"] = getattr(usage, "effective_provider", None)
        values["model.effective"] = getattr(usage, "effective_model", None)
    trace.set_attributes(values)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.main:app", host="0.0.0.0", port=8000)
