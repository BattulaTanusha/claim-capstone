"""Typed client for the claims-mcp Streamable HTTP server."""
from __future__ import annotations

import json
import os
from typing import Any

from langsmith import traceable

from claimsense.observability import langsmith_tracing_enabled


class MCPUnavailable(RuntimeError):
    pass

READ_TOOLS = {"list_open_claims_tool", "get_claim_tool", "get_policy_tool", "get_claim_history_tool", "get_claim_decisions_tool"}
ACTION_TOOLS = {"request_documents_tool", "refer_to_siu_tool"}
DECISION_TOOLS = {"record_decision_tool", "issue_payout_tool"}

def _unwrap_structured_content(structured: Any) -> Any:
    if isinstance(structured, dict) and set(structured) == {"result"}:
        return structured["result"]
    return structured

def _trace_tool_inputs(inputs: dict) -> dict:
    arguments = inputs.get("arguments", {})
    return {
        "tool_name": inputs.get("tool_name", "unknown"),
        "write": bool(inputs.get("write", False)),
        "argument_names": sorted(arguments) if isinstance(arguments, dict) else [],
    }


def _trace_tool_outputs(output: Any) -> dict:
    if isinstance(output, dict):
        return {"result_type": "object", "result_field_count": len(output)}
    if isinstance(output, list):
        return {"result_type": "list", "result_item_count": len(output)}
    return {"result_type": type(output).__name__}


async def _call_mcp(tool_name: str, arguments: dict[str, Any], *, write: bool = False) -> Any:
    url = os.getenv("MCP_URL", "http://localhost:8001/mcp")
    allowed = ACTION_TOOLS | DECISION_TOOLS if write else READ_TOOLS
    if tool_name not in allowed:
        raise MCPUnavailable(f"Tool {tool_name} is not on the agent allow-list")
    if write and tool_name not in ACTION_TOOLS | DECISION_TOOLS:
        raise MCPUnavailable(f"Tool {tool_name} is not permitted for writes")
    token_name = ("MCP_ACTION_TOKEN" if tool_name in ACTION_TOOLS else "MCP_DECIDE_TOKEN") if write else "MCP_READ_TOKEN"
    token = os.getenv(token_name, "")
    if not token:
        raise MCPUnavailable("MCP credentials are not configured")
    try:
        from mcp import ClientSession
        from mcp.client.streamable_http import streamablehttp_client
        async with streamablehttp_client(url, headers={"Authorization": f"Bearer {token}"}) as (read_stream, write_stream, _):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                result = await session.call_tool(tool_name, arguments)
                if result.isError:
                    raise MCPUnavailable(f"MCP tool {tool_name} returned an error")
                structured = getattr(result, "structuredContent", None)
                if structured is not None:
                    return _unwrap_structured_content(structured)
                values = []
                for item in result.content:
                    if getattr(item, "text", None):
                        try: values.append(json.loads(item.text))
                        except json.JSONDecodeError: values.append(item.text)
                return values[0] if len(values) == 1 else values
    except MCPUnavailable:
        raise
    except Exception as exc:
        raise MCPUnavailable(f"MCP request failed for {tool_name}: {type(exc).__name__}") from exc


@traceable(
    name="mcp_tool_call",
    run_type="tool",
    process_inputs=_trace_tool_inputs,
    process_outputs=_trace_tool_outputs,
)
async def _traced_call_mcp(
    tool_name: str, arguments: dict[str, Any], *, write: bool = False
) -> Any:
    return await _call_mcp(tool_name, arguments, write=write)


async def call_mcp(tool_name: str, arguments: dict[str, Any], *, write: bool = False) -> Any:
    if langsmith_tracing_enabled():
        return await _traced_call_mcp(tool_name, arguments, write=write)
    return await _call_mcp(tool_name, arguments, write=write)
