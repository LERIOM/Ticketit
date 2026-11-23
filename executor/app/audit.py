"""Audit and idempotence persistence for executor actions."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from .lab.storage import connect


def ensure_schema(path: str | Path) -> None:
    with connect(path) as db:
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS executor_audit (
                audit_id TEXT PRIMARY KEY,
                request_id TEXT NOT NULL,
                ticket_id TEXT,
                tool TEXT NOT NULL,
                params_json TEXT NOT NULL,
                confidence REAL,
                justification TEXT,
                level INTEGER NOT NULL,
                status TEXT NOT NULL,
                reason TEXT NOT NULL,
                approver TEXT,
                undo_of TEXT,
                created_at TEXT NOT NULL,
                result_json TEXT
            )
            """
        )
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS executor_idempotence (
                request_id TEXT PRIMARY KEY,
                response_json TEXT NOT NULL,
                audit_id TEXT NOT NULL
            )
            """
        )


def append_audit(
    path: str | Path,
    *,
    request_id: str,
    ticket_id: str | None,
    tool: str,
    params: dict,
    confidence: float | None,
    justification: str | None,
    level: int,
    status: str,
    reason: str,
    approver: str | None = None,
    undo_of: str | None = None,
    result: dict | None = None,
) -> dict:
    import uuid
    from datetime import datetime, timezone

    audit_id = f"A-{uuid.uuid4().hex[:12]}"
    timestamp = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    with connect(path) as db:
        db.execute(
            """
            INSERT INTO executor_audit (
                audit_id, request_id, ticket_id, tool, params_json, confidence,
                justification, level, status, reason, approver, undo_of, created_at, result_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                audit_id,
                request_id,
                ticket_id,
                tool,
                json.dumps(params, sort_keys=True),
                confidence,
                justification,
                level,
                status,
                reason,
                approver,
                undo_of,
                timestamp,
                json.dumps(result, sort_keys=True) if result is not None else None,
            ),
        )
    return {
        "audit_id": audit_id,
        "request_id": request_id,
        "ticket_id": ticket_id,
        "tool": tool,
        "params": params,
        "confidence": confidence,
        "justification": justification,
        "level": level,
        "status": status,
        "reason": reason,
        "approver": approver,
        "undo_of": undo_of,
        "timestamp": timestamp,
        "result": result,
    }


def find_audit(path: str | Path, audit_id: str) -> dict | None:
    with connect(path) as db:
        row = db.execute(
            "SELECT * FROM executor_audit WHERE audit_id = ? ORDER BY created_at DESC",
            (audit_id,),
        ).fetchone()
    if row is None:
        return None
    result = dict(row)
    result["params"] = json.loads(result["params_json"])
    if result["result_json"] is not None:
        result["result"] = json.loads(result["result_json"])
    else:
        result["result"] = None
    return result


def list_audit(path: str | Path, ticket_id: str | None = None) -> list[dict]:
    with connect(path) as db:
        if ticket_id is None:
            rows = db.execute(
                "SELECT * FROM executor_audit ORDER BY created_at DESC"
            ).fetchall()
        else:
            rows = db.execute(
                "SELECT * FROM executor_audit WHERE ticket_id = ? ORDER BY created_at DESC",
                (ticket_id,),
            ).fetchall()
    out = []
    for row in rows:
        item = dict(row)
        item["params"] = json.loads(item["params_json"])
        item["result"] = json.loads(item["result_json"]) if item["result_json"] is not None else None
        out.append(item)
    return out


def remember_response(path: str | Path, request_id: str, response: dict, audit_id: str) -> None:
    with connect(path) as db:
        db.execute(
            "INSERT OR REPLACE INTO executor_idempotence (request_id, response_json, audit_id) VALUES (?, ?, ?)",
            (request_id, json.dumps(response, sort_keys=True), audit_id),
        )


def get_stored_response(path: str | Path, request_id: str) -> dict | None:
    with connect(path) as db:
        row = db.execute(
            "SELECT response_json FROM executor_idempotence WHERE request_id = ?",
            (request_id,),
        ).fetchone()
    if row is None:
        return None
    return json.loads(row[0])
