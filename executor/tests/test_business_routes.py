import json
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.lab.seed import seed
from app.main import create_app


@pytest.fixture()
def client(tmp_path, monkeypatch):
    db_path = tmp_path / "lab.sqlite3"
    seed(db_path)
    monkeypatch.setenv("EXECUTOR_LAB_PATH", str(db_path))
    monkeypatch.setenv("EXECUTOR_API_KEY", "test-only-executor-key")
    app = create_app(str(db_path))
    return TestClient(app, headers={"X-API-Key": "test-only-executor-key"})


def test_tools_catalog(client):
    tools = client.get("/v1/tools").json()
    names = {tool["name"] for tool in tools}
    assert names == {
        "logs_search",
        "account_info",
        "block_ip",
        "force_password_reset",
        "isolate_host",
        "disable_account",
    }


def test_execute_returns_ok_for_account_info(client):
    response = client.post(
        "/v1/execute",
        json={
            "request_id": "123e4567-e89b-42d3-a456-426614174000",
            "ticket_id": "T-123",
            "tool": "account_info",
            "params": {"username": "j.martin"},
            "confidence": 0.9,
            "justification": "Need account state",
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "executed"
    assert body["result"]["username"] == "j.martin"


def test_execute_rejects_invalid_tool_params(client):
    response = client.post(
        "/v1/execute",
        json={
            "request_id": "123e4567-e89b-42d3-a456-426614174001",
            "ticket_id": "T-124",
            "tool": "block_ip",
            "params": {"ip": "not-an-ip", "duration_hours": 1},
            "confidence": 0.9,
            "justification": "bad input",
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "refused"


def test_execute_is_idempotent(client):
    payload = {
        "request_id": "123e4567-e89b-42d3-a456-426614174002",
        "ticket_id": "T-125",
        "tool": "block_ip",
        "params": {"ip": "203.0.113.5", "duration_hours": 3},
        "confidence": 0.99,
        "justification": "block repeat offender",
    }
    first = client.post("/v1/execute", json=payload).json()
    second = client.post("/v1/execute", json=payload).json()
    assert first == second


def test_approval_and_undo(client):
    pending = client.post(
        "/v1/execute",
        json={
            "request_id": "123e4567-e89b-42d3-a456-426614174003",
            "ticket_id": "T-126",
            "tool": "disable_account",
            "params": {"username": "j.martin"},
            "confidence": 0.99,
            "justification": "Disable risky account",
        },
    ).json()
    assert pending["status"] == "pending_approval"
    approved = client.post(f"/v1/approvals/{pending['audit_id']}", json={"decision": "approve", "approver": "analyst"}).json()
    assert approved["status"] == "executed"
    undone = client.post(f"/v1/undo/{approved['audit_id']}").json()
    assert undone["status"] == "executed"


def test_audit_listing(client):
    client.post(
        "/v1/execute",
        json={
            "request_id": "123e4567-e89b-42d3-a456-426614174004",
            "ticket_id": "T-127",
            "tool": "logs_search",
            "params": {"query": "203.0.113.5", "since_minutes": 60},
            "confidence": 0.9,
            "justification": "inspect logs",
        },
    )
    entries = client.get("/v1/audit", params={"ticket_id": "T-127"}).json()
    assert len(entries) >= 1
    assert entries[0]["tool"] == "logs_search"
