"""FastAPI HTTP service exposing the 3 demo-token-protected P2P endpoints."""

from __future__ import annotations

import hmac
from contextlib import asynccontextmanager
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field

from p2p.config import get_settings
from p2p.schemas import DecisionType, RunResponse, TriggerType
from p2p.supervisor import P2POrchestrator


class StartRunRequest(BaseModel):
    """Request body for POST /runs."""

    model_config = ConfigDict(extra="forbid")

    trigger_type: TriggerType
    input: str = Field(min_length=1)
    run_id: str | None = None
    case_id: str | None = None


class ApprovalDecisionRequest(BaseModel):
    """Request body for POST /runs/{run_id}/decision."""

    model_config = ConfigDict(extra="forbid")

    decision: DecisionType
    approver_name: str
    notes: str = ""


def create_app(
    orchestrator: P2POrchestrator | None = None,
    demo_token: str | None = None,
) -> FastAPI:
    """Create the FastAPI app with optional injected orchestrator/token for testing."""
    owns_orchestrator = orchestrator is None
    state_holder: dict[str, Any] = {"orchestrator": orchestrator}

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if state_holder["orchestrator"] is None:
            settings = get_settings()
            state_holder["orchestrator"] = P2POrchestrator(
                auto_create_llm=bool(settings.gemini_api_key),
            )
        try:
            yield
        finally:
            if owns_orchestrator and state_holder["orchestrator"] is not None:
                state_holder["orchestrator"].close()
                state_holder["orchestrator"] = None

    app = FastAPI(
        title="Qamh Foods Procure-to-Pay Multi-Agent API",
        version="1.0.0",
        lifespan=lifespan,
    )

    def _require_token(x_demo_token: str | None = Header(default=None)) -> None:
        expected = demo_token if demo_token is not None else get_settings().demo_token
        if not expected:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Server DEMO_TOKEN is not configured.",
            )
        if not x_demo_token or not hmac.compare_digest(x_demo_token, expected):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or missing X-Demo-Token header.",
            )

    def _get_orch() -> P2POrchestrator:
        orch = state_holder.get("orchestrator")
        if orch is None:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Orchestrator not initialized.",
            )
        return orch

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/runs", response_model=RunResponse, dependencies=[Depends(_require_token)])
    def start_run(body: StartRunRequest) -> dict[str, Any]:
        orch = _get_orch()
        try:
            return orch.start_run(
                trigger_type=body.trigger_type,
                input_value=body.input,
                run_id=body.run_id,
                case_id=body.case_id,
            )
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=f"Run failed: {exc}",
            ) from exc

    @app.get(
        "/runs/{run_id}",
        response_model=RunResponse,
        dependencies=[Depends(_require_token)],
    )
    def get_run(run_id: str) -> dict[str, Any]:
        orch = _get_orch()
        result = orch.get_run(run_id)
        if result is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Run '{run_id}' not found.",
            )
        return result

    @app.post(
        "/runs/{run_id}/decision",
        response_model=RunResponse,
        dependencies=[Depends(_require_token)],
    )
    def submit_decision(
        run_id: str,
        body: ApprovalDecisionRequest,
    ) -> dict[str, Any]:
        orch = _get_orch()
        try:
            return orch.resume_run(
                run_id=run_id,
                decision=body.decision,
                approver_name=body.approver_name,
                notes=body.notes,
            )
        except KeyError as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=str(exc),
            ) from exc
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(exc),
            ) from exc
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=f"Approval resume failed: {exc}",
            ) from exc

    return app


app = create_app()
