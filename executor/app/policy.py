"""Simple authorization policy for executor tools."""

from __future__ import annotations

from dataclasses import dataclass

from . import catalog


@dataclass(frozen=True)
class PolicyDecision:
    status: str
    level: int
    reason: str


def evaluate(tool_name: str, params: dict, confidence: float | None = None) -> PolicyDecision:
    tool = catalog.get_tool(tool_name)
    if tool is None:
        return PolicyDecision(status="refused", level=3, reason=f"Unknown tool: {tool_name}")
    if tool["level"] == 0:
        return PolicyDecision(status="executed", level=0, reason="Level 0 tool executed")
    if tool["level"] == 2:
        return PolicyDecision(status="pending_approval", level=2, reason="Level 2 tool requires human approval")
    if tool_name == "block_ip":
        ip = params.get("ip")
        if not catalog.ip_auto_blockable(str(ip)):
            return PolicyDecision(
                status="pending_approval",
                level=1,
                reason="IP is private, loopback, documentation or otherwise protected; approval required",
            )
    if tool_name in {"force_password_reset", "disable_account"} and "username" in params:
        if params["username"] in catalog.PROTECTED_ACCOUNTS:
            return PolicyDecision(
                status="pending_approval",
                level=1,
                reason=f"Target account {params['username']} is protected; approval required",
            )
    if confidence is None:
        confidence = 1.0
    if confidence < catalog.L1_THRESHOLD:
        return PolicyDecision(
            status="pending_approval",
            level=1,
            reason=f"Confidence {confidence} below threshold {catalog.L1_THRESHOLD}",
        )
    return PolicyDecision(status="executed", level=tool["level"], reason="Action authorized")
