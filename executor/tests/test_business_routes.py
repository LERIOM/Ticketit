import os
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from fastapi.testclient import TestClient

from app.lab.seed import seed
from app.lab.storage import connect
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


@pytest.fixture()
def reset_request():
    return {
        "request_id": "123e4567-e89b-42d3-a456-426614174005",
        "ticket_id": "T-128",
        "tool": "force_password_reset",
        "params": {"username": "j.martin"},
        "confidence": 0.99,
        "justification": "Require a password change",
    }


def test_concurrent_retries_execute_once(client, reset_request):
    start = Barrier(6, timeout=5)

    def execute():
        start.wait()
        response = client.post("/v1/execute", json=reset_request)
        assert response.status_code == 200
        return response.json()

    with ThreadPoolExecutor(max_workers=6) as pool:
        responses = [pool.submit(execute) for _ in range(6)]
        bodies = [response.result() for response in responses]

    assert bodies[0]["status"] == "executed"
    assert all(body == bodies[0] for body in bodies)
    entries = client.get("/v1/audit", params={"ticket_id": reset_request["ticket_id"]}).json()
    assert [entry["audit_id"] for entry in entries] == [bodies[0]["audit_id"]]


def test_idempotence_write_failure_rolls_back_action_and_audit(client, reset_request):
    db_path = os.environ["EXECUTOR_LAB_PATH"]
    with connect(db_path) as db:
        db.execute("""
            CREATE TRIGGER reject_response BEFORE INSERT ON executor_idempotence
            BEGIN SELECT RAISE(ABORT, 'storage failure'); END
        """)

    with pytest.raises(sqlite3.IntegrityError, match="storage failure"):
        client.post("/v1/execute", json=reset_request)

    with connect(db_path) as db:
        row = db.execute(
            "SELECT must_change_password FROM lab_accounts WHERE username = ?", ("j.martin",)
        ).fetchone()
        assert row[0] == 0
        db.execute("DROP TRIGGER reject_response")
    assert client.get("/v1/audit", params={"ticket_id": reset_request["ticket_id"]}).json() == []
    assert client.post("/v1/execute", json=reset_request).json()["status"] == "executed"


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
