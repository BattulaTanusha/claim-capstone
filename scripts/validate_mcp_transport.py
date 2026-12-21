"""Smoke-test the live claims-mcp Streamable HTTP endpoint and read-token refusal."""
import asyncio, os
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

async def main() -> None:
    url = os.getenv("MCP_URL", "http://localhost:8001/mcp")
    token = os.getenv("MCP_READ_TOKEN", "")
    if not token:
        raise SystemExit("Set MCP_READ_TOKEN before running this transport check")
    async with streamablehttp_client(url, headers={"Authorization": f"Bearer {token}"}) as (read_stream, write_stream, _):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            tools = await session.list_tools()
            names = {tool.name for tool in tools.tools}
            required = {"list_open_claims_tool", "get_claim_tool", "get_policy_tool", "get_claim_history_tool", "request_documents_tool", "refer_to_siu_tool", "record_decision_tool", "issue_payout_tool"}
            missing = required - names
            if missing:
                raise SystemExit(f"MCP tool registration incomplete: {sorted(missing)}")
            refused = await session.call_tool("request_documents_tool", {"claim_id":"__scope_probe__", "documents":[], "idempotency_key":"__scope_probe__"})
            if not refused.isError:
                raise SystemExit("SECURITY FAILURE: read token was allowed to invoke a write tool")
            print(f"MCP Streamable HTTP transport OK; {len(names)} tools registered; read-token write refusal OK")

if __name__ == "__main__":
    asyncio.run(main())
