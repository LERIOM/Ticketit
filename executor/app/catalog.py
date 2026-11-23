"""Catalog and parameter validation for executor tools."""

from __future__ import annotations

import ipaddress
from typing import Any

L1_THRESHOLD = 0.8
PROTECTED_ACCOUNTS = {"admin", "svc-backup"}
PROTECTED_HOSTS = {"DC-01"}
PROTECTED_IPS = {"203.0.113.250"}

_USERNAME = {"type": "string", "minLength": 1, "maxLength": 64}
_HOSTNAME = {"type": "string", "minLength": 1, "maxLength": 64}

TOOLS: list[dict[str, Any]] = [
    {
        "name": "logs_search",
        "level": 0,
        "reversible": False,
        "description": "Searches the lab logs for a query and time range.",
        "params_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "minLength": 1, "maxLength": 256},
                "since_minutes": {"type": "integer", "minimum": 1, "maximum": 1440},
            },
            "required": ["query", "since_minutes"],
        },
    },
    {
        "name": "account_info",
        "level": 0,
        "reversible": False,
        "description": "Reads the state of a user account.",
        "params_schema": {
            "type": "object",
            "properties": {"username": _USERNAME},
            "required": ["username"],
        },
    },
    {
        "name": "block_ip",
        "level": 1,
        "reversible": True,
        "description": "Blocks a public IP for a short duration.",
        "params_schema": {
            "type": "object",
            "properties": {
                "ip": {"type": "string"},
                "duration_hours": {"type": "integer", "minimum": 1, "maximum": 24},
            },
            "required": ["ip", "duration_hours"],
        },
    },
    {
        "name": "force_password_reset",
        "level": 1,
        "reversible": True,
        "description": "Forces the next password change for a user.",
        "params_schema": {
            "type": "object",
            "properties": {"username": _USERNAME},
            "required": ["username"],
        },
    },
    {
        "name": "isolate_host",
        "level": 2,
        "reversible": True,
        "description": "Isolates a host from the network.",
        "params_schema": {
            "type": "object",
            "properties": {"hostname": _HOSTNAME},
            "required": ["hostname"],
        },
    },
    {
        "name": "disable_account",
        "level": 2,
        "reversible": True,
        "description": "Disables a user account.",
        "params_schema": {
            "type": "object",
            "properties": {"username": _USERNAME},
            "required": ["username"],
        },
    },
]
TOOLS_BY_NAME = {item["name"]: item for item in TOOLS}

_PY_TYPES = {"string": str, "integer": int}


def get_tool(name: str) -> dict[str, Any] | None:
    return TOOLS_BY_NAME.get(name)


def validate_params(tool: dict[str, Any], params: dict[str, Any]) -> str | None:
    schema = tool["params_schema"]
    props = schema["properties"]
    missing = [key for key in schema["required"] if key not in params]
    if missing:
        return f"missing parameters: {', '.join(missing)}"
    extra = sorted(set(params) - set(props))
    if extra:
        return f"unexpected parameters: {', '.join(extra)}"
    for key, rule in props.items():
        value = params[key]
        expected = _PY_TYPES.get(rule["type"])
        if not isinstance(value, expected) or isinstance(value, bool):
            return f"{key} must be of type {rule['type']}"
        if "minimum" in rule and value < rule["minimum"]:
            return f"{key} below minimum {rule['minimum']}"
        if "maximum" in rule and value > rule["maximum"]:
            return f"{key} above maximum {rule['maximum']}"
        if "minLength" in rule and len(value) < rule["minLength"]:
            return f"{key} is too short"
        if "maxLength" in rule and len(value) > rule["maxLength"]:
            return f"{key} is too long"
    if "ip" in params:
        try:
            ipaddress.ip_address(params["ip"])
        except ValueError:
            return f"invalid ip address: {params['ip']!r}"
    for key in ("username", "hostname"):
        if key in params and not params[key].replace("-", "").replace(".", "").replace("_", "").isalnum():
            return f"{key} contains forbidden characters"
    return None


def ip_auto_blockable(ip: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if any(
        addr in network
        for network in (
            ipaddress.ip_network("10.0.0.0/8"),
            ipaddress.ip_network("172.16.0.0/12"),
            ipaddress.ip_network("192.168.0.0/16"),
            ipaddress.ip_network("127.0.0.0/8"),
            ipaddress.ip_network("169.254.0.0/16"),
            ipaddress.ip_network("0.0.0.0/8"),
            ipaddress.ip_network("::1/128"),
            ipaddress.ip_network("fc00::/7"),
            ipaddress.ip_network("fe80::/10"),
        )
    ):
        return False
    if addr.version == 4 and addr.is_private:
        return False
    return ip not in PROTECTED_IPS
