"""Logic for executing executor tools against the lab database."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from .catalog import get_tool, validate_params
from .lab.actions import TargetNotFound, disable_account, force_password_reset, isolate_host
from .lab.directory import read_account
from .lab.firewall import block_ip
from .lab.storage import connect


def _normalize_result(payload):
    if isinstance(payload, (str, int, float, bool)) or payload is None:
        return payload
    if isinstance(payload, dict):
        return {str(k): _normalize_result(v) for k, v in payload.items()}
    if isinstance(payload, list):
        return [_normalize_result(item) for item in payload]
    return str(payload)


def run_tool_on_db(db, tool_name: str, params: dict) -> dict | None:
    tool = get_tool(tool_name)
    if tool is None:
        return None
    error = validate_params(tool, params)
    if error is not None:
        raise ValueError(error)
    now = datetime.now(timezone.utc)
    if tool_name == "logs_search":
        since = now - timedelta(minutes=int(params["since_minutes"]))
        q = str(params["query"]).lower()
        rows = db.execute("SELECT payload FROM lab_logs ORDER BY timestamp").fetchall()
        hits = []
        for row in rows:
            payload = json.loads(row["payload"])
            ts = datetime.fromisoformat(payload["timestamp"].replace("Z", "+00:00"))
            if ts >= since and q in json.dumps(payload, ensure_ascii=False).lower():
                hits.append(payload)
        return {"count": len(hits), "hits": hits[:50]}
    if tool_name == "account_info":
        record = read_account(db, str(params["username"]))
        return {
            "username": record.username,
            "active": record.active,
            "must_change_password": record.must_change_password,
        }
    if tool_name == "block_ip":
        change = block_ip(db, str(params["ip"]), int(params["duration_hours"]), now=now)
        return {"ip": change.ip, "before": change.before, "after": change.after}
    if tool_name == "force_password_reset":
        change = force_password_reset(db, str(params["username"]))
        return {"username": change.target, "before": change.before, "after": change.after}
    if tool_name == "isolate_host":
        change = isolate_host(db, str(params["hostname"]))
        return {"hostname": change.target, "before": change.before, "after": change.after}
    if tool_name == "disable_account":
        change = disable_account(db, str(params["username"]))
        return {"username": change.target, "before": change.before, "after": change.after}
    raise ValueError(f"Unsupported tool: {tool_name}")


def undo_tool_on_db(db, audit_entry: dict) -> dict | None:
    tool_name = audit_entry["tool"]
    params = audit_entry["params"]
    if tool_name == "block_ip":
        db.execute("DELETE FROM lab_blocks WHERE ip = ?", (str(params["ip"]),))
        return {"ip": str(params["ip"]), "blocked_until": None}
    if tool_name == "force_password_reset":
        db.execute(
            "UPDATE lab_accounts SET must_change_password = 0 WHERE username = ?",
            (str(params["username"]),),
        )
        return {"username": str(params["username"]), "must_change_password": False}
    if tool_name == "isolate_host":
        db.execute("UPDATE lab_hosts SET isolated = 0 WHERE hostname = ?", (str(params["hostname"]),))
        return {"hostname": str(params["hostname"]), "isolated": False}
    if tool_name == "disable_account":
        db.execute("UPDATE lab_accounts SET active = 1 WHERE username = ?", (str(params["username"]),))
        return {"username": str(params["username"]), "active": True}
    return None
