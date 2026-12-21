import asyncio
import pytest
from claimsense.mcp_client import call_mcp, MCPUnavailable, _unwrap_structured_content

def test_mcp_client_unwraps_sdk_result_envelope():
    claims = [{"claim_id": "CLM-1"}]
    assert _unwrap_structured_content({"result": claims}) == claims
    assert _unwrap_structured_content({"claim_id": "CLM-1"}) == {"claim_id": "CLM-1"}

def test_mcp_client_enforces_tool_allowlist_before_transport():
    with pytest.raises(MCPUnavailable, match="allow-list"):
        asyncio.run(call_mcp("delete_all_customers", {}, write=True))

def test_mcp_client_requires_scope_specific_credentials(monkeypatch):
    monkeypatch.delenv("MCP_READ_TOKEN", raising=False)
    with pytest.raises(MCPUnavailable, match="credentials"):
        asyncio.run(call_mcp("get_claim_tool", {}))
