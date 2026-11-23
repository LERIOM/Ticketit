"""Executor HTTP API with a minimal business layer for the simulated lab."""

from __future__ import annotations

import json
import os
import secrets
import uuid
from pathlib import Path
from typing import Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Security
from fastapi.security import APIKeyHeader
from pydantic import BaseModel, Field, field_validator

from . import catalog
from .audit import append_audit, ensure_schema, find_audit, get_stored_response, list_audit, remember_response
from .executor_logic import run_tool_on_db, undo_tool_on_db
from .lab.seed import seed
from .lab.storage import connect
from .policy import evaluate

api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)


class HealthResponse(BaseModel):
    status: Literal["ok"] = "ok"
    version: Literal["1.0"] = "1.0"


class ExecuteRequest(BaseModel):
    request_id: str
    ticket_id: str | None = None
    tool: str
    params: dict[str, Any]
    confidence: float | None = None
    justification: str | None = None

    @field_validator("request_id")
    @classmethod
    def validate_request_id(cls, value: str) -> str:
        try:
            uuid.UUID(value)
        except ValueError as exc:
            raise ValueError("request_id must be a valid UUID") from exc
        return value


class ApprovalRequest(BaseModel):
    decision: Literal["approve", "reject"]
    approver: str = Field(min_length=1)


class ExecuteResponse(BaseModel):
    request_id: str
    status: Literal["executed", "refused", "pending_approval", "failed"]
    level: int = Field(ge=0, le=3)
    reason: str
    audit_id: str
    result: dict[str, Any] | None = None
    undo_available: bool = False


class ToolInfo(BaseModel):
    name: str
    level: int = Field(ge=0, le=3)
    description: str
    params_schema: dict[str, Any]
    reversible: bool


def _default_lab_path() -> str:
    return os.environ.get("EXECUTOR_LAB_PATH") or os.environ.get("EXECUTOR_DB_PATH") or "runtime/lab.sqlite3"


def _ensure_lab(path: str) -> None:
    lab_path = Path(path)
    lab_path.parent.mkdir(parents=True, exist_ok=True)
    if not lab_path.exists():
        seed(lab_path)
    ensure_schema(lab_path)


def create_app(lab_path: str | None = None, *, include_business_routes: bool | None = None) -> FastAPI:
    effective_business = include_business_routes if include_business_routes is not None else bool(lab_path)
    effective_lab_path = lab_path or _default_lab_path()
    if effective_business:
        _ensure_lab(effective_lab_path)

    expected_key = os.environ.get("EXECUTOR_API_KEY", "")

    def authenticate(key: str | None = Security(api_key_header)) -> None:
        if not expected_key or not key or not secrets.compare_digest(
            key.encode("utf-8"), expected_key.encode("utf-8")
        ):
            raise HTTPException(status_code=401, detail="Invalid or missing API key")

    app = FastAPI(
        title="executor",
        version="1.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        dependencies=[Depends(authenticate)],
    )

    @app.get("/v1/health", response_model=HealthResponse)
    def health() -> HealthResponse:
        return HealthResponse()

    if not effective_business:
        return app

    @app.get("/v1/tools", response_model=list[ToolInfo])
    def tools() -> list[dict[str, Any]]:
        return catalog.TOOLS

    @app.post("/v1/execute", response_model=ExecuteResponse)
    def execute(request: ExecuteRequest) -> dict[str, Any]:
        stored = get_stored_response(effective_lab_path, request.request_id)
        if stored is not None:
            return stored

        tool = catalog.get_tool(request.tool)
        if tool is None:
            info = append_audit(
                effective_lab_path,
                request_id=request.request_id,
                ticket_id=request.ticket_id,
                tool=request.tool,
                params=request.params or {},
                confidence=request.confidence,
                justification=request.justification,
                level=3,
                status="refused",
                reason=f"Unknown tool: {request.tool}",
                result=None,
            )
            response = {
                "request_id": request.request_id,
                "status": "refused",
                "level": 3,
                "reason": f"Unknown tool: {request.tool}",
                "audit_id": info["audit_id"],
                "result": None,
                "undo_available": False,
            }
            remember_response(effective_lab_path, request.request_id, response, info["audit_id"])
            return response

        validation_error = catalog.validate_params(tool, request.params)
        if validation_error is not None:
            info = append_audit(
                effective_lab_path,
                request_id=request.request_id,
                ticket_id=request.ticket_id,
                tool=request.tool,
                params=request.params,
                confidence=request.confidence,
                justification=request.justification,
                level=tool["level"],
                status="refused",
                reason=validation_error,
                result=None,
            )
            response = {
                "request_id": request.request_id,
                "status": "refused",
                "level": tool["level"],
                "reason": validation_error,
                "audit_id": info["audit_id"],
                "result": None,
                "undo_available": False,
            }
            remember_response(effective_lab_path, request.request_id, response, info["audit_id"])
            return response

        decision = evaluate(request.tool, request.params, request.confidence)
        if decision.status in {"pending_approval", "refused"}:
            info = append_audit(
                effective_lab_path,
                request_id=request.request_id,
                ticket_id=request.ticket_id,
                tool=request.tool,
                params=request.params,
                confidence=request.confidence,
                justification=request.justification,
                level=decision.level,
                status=decision.status,
                reason=decision.reason,
                result=None,
            )
            response = {
                "request_id": request.request_id,
                "status": decision.status,
                "level": decision.level,
                "reason": decision.reason,
                "audit_id": info["audit_id"],
                "result": None,
                "undo_available": False,
            }
            remember_response(effective_lab_path, request.request_id, response, info["audit_id"])
            return response

        with connect(effective_lab_path) as db:
            try:
                result = run_tool_on_db(db, request.tool, request.params)
            except Exception as exc:
                info = append_audit(
                    effective_lab_path,
                    request_id=request.request_id,
                    ticket_id=request.ticket_id,
                    tool=request.tool,
                    params=request.params,
                    confidence=request.confidence,
                    justification=request.justification,
                    level=decision.level,
                    status="failed",
                    reason=str(exc),
                    result=None,
                )
                response = {
                    "request_id": request.request_id,
                    "status": "failed",
                    "level": decision.level,
                    "reason": str(exc),
                    "audit_id": info["audit_id"],
                    "result": None,
                    "undo_available": False,
                }
                remember_response(effective_lab_path, request.request_id, response, info["audit_id"])
                return response

        info = append_audit(
            effective_lab_path,
            request_id=request.request_id,
            ticket_id=request.ticket_id,
            tool=request.tool,
            params=request.params,
            confidence=request.confidence,
            justification=request.justification,
            level=decision.level,
            status="executed",
            reason="Executed successfully",
            result=result,
        )
        response = {
            "request_id": request.request_id,
            "status": "executed",
            "level": decision.level,
            "reason": "Executed successfully",
            "audit_id": info["audit_id"],
            "result": result,
            "undo_available": bool(tool.get("reversible")),
        }
        remember_response(effective_lab_path, request.request_id, response, info["audit_id"])
        return response

    @app.post("/v1/approvals/{audit_id}")
    def approve(audit_id: str, body: ApprovalRequest) -> dict[str, Any]:
        audit = find_audit(effective_lab_path, audit_id)
        if audit is None:
            return {
                "request_id": str(uuid.uuid4()),
                "status": "refused",
                "level": 3,
                "reason": f"Audit id not found: {audit_id}",
                "audit_id": audit_id,
                "result": None,
                "undo_available": False,
            }

        if audit["status"] != "pending_approval":
            return {
                "request_id": audit["request_id"],
                "status": "refused",
                "level": audit["level"],
                "reason": "No pending approval for this audit entry",
                "audit_id": audit_id,
                "result": None,
                "undo_available": False,
            }

        if body.decision == "reject":
            info = append_audit(
                effective_lab_path,
                request_id=audit["request_id"],
                ticket_id=audit["ticket_id"],
                tool=audit["tool"],
                params=audit["params"],
                confidence=audit["confidence"],
                justification=audit["justification"],
                level=audit["level"],
                status="refused",
                reason=f"Rejected by {body.approver}",
                approver=body.approver,
                result=None,
            )
            return {
                "request_id": audit["request_id"],
                "status": "refused",
                "level": audit["level"],
                "reason": f"Rejected by {body.approver}",
                "audit_id": info["audit_id"],
                "result": None,
                "undo_available": False,
            }

        with connect(effective_lab_path) as db:
            result = run_tool_on_db(db, audit["tool"], audit["params"])
        info = append_audit(
            effective_lab_path,
            request_id=audit["request_id"],
            ticket_id=audit["ticket_id"],
            tool=audit["tool"],
            params=audit["params"],
            confidence=audit["confidence"],
            justification=audit["justification"],
            level=audit["level"],
            status="executed",
            reason=f"Approved by {body.approver}",
            result=result,
            approver=body.approver,
        )
        return {
            "request_id": audit["request_id"],
            "status": "executed",
            "level": audit["level"],
            "reason": f"Approved by {body.approver}",
            "audit_id": info["audit_id"],
            "result": result,
            "undo_available": bool(catalog.get_tool(audit["tool"]).get("reversible")),
        }

    @app.post("/v1/undo/{audit_id}")
    def undo(audit_id: str) -> dict[str, Any]:
        target = find_audit(effective_lab_path, audit_id)
        if target is None:
            return {
                "request_id": str(uuid.uuid4()),
                "status": "refused",
                "level": 3,
                "reason": f"Unknown audit id: {audit_id}",
                "audit_id": audit_id,
                "result": None,
                "undo_available": False,
            }
        tool = catalog.get_tool(target["tool"])
        if tool is None or not tool.get("reversible"):
            return {
                "request_id": target["request_id"],
                "status": "refused",
                "level": target["level"],
                "reason": f"Tool {target['tool']} is not reversible",
                "audit_id": audit_id,
                "result": None,
                "undo_available": False,
            }
        with connect(effective_lab_path) as db:
            undo_result = undo_tool_on_db(db, target)
        info = append_audit(
            effective_lab_path,
            request_id=target["request_id"],
            ticket_id=target["ticket_id"],
            tool=target["tool"],
            params=target["params"],
            confidence=target["confidence"],
            justification=target["justification"],
            level=target["level"],
            status="executed",
            reason="Undone",
            result=undo_result,
            undo_of=audit_id,
        )
        return {
            "request_id": target["request_id"],
            "status": "executed",
            "level": target["level"],
            "reason": "Undone",
            "audit_id": info["audit_id"],
            "result": undo_result,
            "undo_available": False,
        }

    @app.get("/v1/audit")
    def audit(ticket_id: str | None = Query(default=None)) -> list[dict[str, Any]]:
        rows = list_audit(effective_lab_path, ticket_id)
        return [
            {
                "audit_id": row["audit_id"],
                "timestamp": row["created_at"],
                "request_id": row["request_id"],
                "ticket_id": row["ticket_id"],
                "tool": row["tool"],
                "params": row["params"],
                "confidence": row["confidence"],
                "justification": row["justification"],
                "level": row["level"],
                "status": row["status"],
                "reason": row["reason"],
                "approver": row["approver"],
                "undo_of": row["undo_of"],
            }
            for row in rows
        ]

    return app


app = create_app()
