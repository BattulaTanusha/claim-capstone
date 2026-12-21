"""Claims MCP server with separate read, follow-up-write and decision/payment scopes."""
import json, os, contextvars, sqlite3
from dotenv import load_dotenv
load_dotenv()
from pathlib import Path
from typing import Any
from claimsense.guards.screening import screen_claimant_text

DATA=Path(os.getenv("DATA_DIR","./data"))
TOKENS={}
if os.getenv("MCP_READ_TOKEN"):
    TOKENS[os.environ["MCP_READ_TOKEN"]]={"claims:read","policies:read"}
if os.getenv("MCP_ACTION_TOKEN"):
    TOKENS[os.environ["MCP_ACTION_TOKEN"]]={"claims:write"}
if os.getenv("MCP_DECIDE_TOKEN"):
    TOKENS[os.environ["MCP_DECIDE_TOKEN"]]={"claims:decide","payments:write"}

def authorize(token:str, scope:str)->None:
    if scope not in TOKENS.get(token,set()): raise PermissionError(f"Missing required scope: {scope}")
def _read(name:str)->Any:return json.loads((DATA/name).read_text(encoding="utf-8"))
def list_open_claims(token:str)->list[dict]:
    authorize(token,"claims:read"); return [{k:c[k] for k in ("claim_id","product","claim_type","claimed_amount","status")} for c in _read("claims.json") if c.get("status")=="open"]
def get_claim(token:str,claim_id:str)->dict:
    authorize(token,"claims:read")
    claim=next(c for c in _read("claims.json") if c["claim_id"]==claim_id)
    allowed={"claim_id","policy_number","product","claim_type","incident_date","reported_date","status","claimed_amount","documents_received","claimant_statement","estimate","items","trip"}
    safe={key:claim[key] for key in allowed if key in claim}
    if isinstance(claim.get("vehicle"),dict):
        safe["vehicle"]={key:value for key,value in claim["vehicle"].items() if key in {"make_model","age_years"}}
    codes:set[str]=set()
    safe=_screen_nested(safe,codes)
    if codes:
        safe["screening_flags"]=sorted(codes)
    return safe

def _screen_nested(value:Any,codes:set[str])->Any:
    if isinstance(value,str):
        screened=screen_claimant_text(value)
        codes.update(screened["codes"])
        return screened["text"]
    if isinstance(value,list): return [_screen_nested(item,codes) for item in value]
    if isinstance(value,dict): return {key:_screen_nested(item,codes) for key,item in value.items()}
    return value
def get_policy(token:str,policy_number:str)->dict:
    authorize(token,"policies:read"); return next(p for p in _read("policies.json") if p["policy_number"]==policy_number)
def get_claim_history(token:str,customer_id:str,before_date:str)->list[dict]:
    authorize(token,"claims:read"); return [h for h in _read("claim_history.json") if h["customer_id"]==customer_id and h["date"]<before_date]
def get_claim_decisions(token:str,claim_id:str)->list[dict]:
    authorize(token,"claims:read")
    db=DATA/"outbox"/"actions.sqlite"
    if not db.exists(): return []
    uri=db.resolve().as_uri()+"?mode=ro"
    with sqlite3.connect(uri,uri=True,timeout=5) as conn:
        exists=conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='actions'").fetchone()
        if not exists: return []
        rows=conn.execute("SELECT payload FROM actions WHERE action='record_decision' AND claim_id=? ORDER BY rowid DESC",(claim_id,)).fetchall()
    return [json.loads(row[0]) for row in rows]

def _safe_claim_view(claim:dict)->dict:
    allowed={"claim_id","policy_number","product","claim_type","incident_date","reported_date","status","claimed_amount","documents_received","claimant_statement","estimate","items","trip"}
    safe={key:claim[key] for key in allowed if key in claim}
    if isinstance(claim.get("vehicle"),dict):
        safe["vehicle"]={key:value for key,value in claim["vehicle"].items() if key in {"make_model","age_years"}}
    codes:set[str]=set()
    safe=_screen_nested(safe,codes)
    if codes:
        safe["screening_flags"]=sorted(codes)
    return safe

async def _pg_claim(claim_id:str)->dict:
    from claimsense.repositories import get_claim as pg_get_claim
    return await pg_get_claim(claim_id)

async def _pg_policy(policy_number:str)->dict:
    from claimsense.repositories import get_policy as pg_get_policy
    return await pg_get_policy(policy_number)

def _safe_policy_view(policy:dict)->dict:
    fields=("policy_number","product","inception_date","expiry_date","sum_insured","deductible","currency")
    return {key:policy[key] for key in fields if key in policy}

async def _pg_history(claim_id:str,before_date:str)->list[dict]:
    from claimsense.repositories import get_claim_history as pg_get_claim_history
    claim=await _pg_claim(claim_id)
    history=await pg_get_claim_history(claim["customer_id"],before_date)
    return [{key:value for key,value in item.items() if key!="customer_id"} for item in history]

async def _pg_open_claims()->list[dict]:
    from claimsense.repositories import list_open_claims as pg_list_open_claims
    records=await pg_list_open_claims()
    fields=("claim_id","product","claim_type","claimed_amount","status")
    return [{key:item[key] for key in fields} for item in records]

async def _pg_decisions(claim_id:str)->list[dict]:
    from claimsense.repositories import get_claim_decisions as pg_get_claim_decisions
    return await pg_get_claim_decisions(claim_id)

def write_outbox(token:str,scope:str,record:dict)->dict:
    """Atomically enforce scope, approval linkage and idempotency."""
    authorize(token,scope)
    key=record.get("idempotency_key", "")
    if not key or len(key) > 256: raise ValueError("A valid idempotency_key is required")
    folder=DATA/"outbox"; folder.mkdir(parents=True,exist_ok=True)
    db=folder/"actions.sqlite"; path=folder/"actions.jsonl"
    with sqlite3.connect(db, timeout=15, isolation_level=None) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE IF NOT EXISTS actions (action TEXT NOT NULL, idempotency_key TEXT NOT NULL, claim_id TEXT NOT NULL, payload TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, UNIQUE(action,idempotency_key))")
        conn.execute("BEGIN IMMEDIATE")
        if scope == "payments:write":
            approved=conn.execute("SELECT payload FROM actions WHERE action='record_decision' AND idempotency_key=?", (key,)).fetchone()
            if not approved:
                conn.rollback(); raise PermissionError("Payout requires a matching approved decision record")
            decision=json.loads(approved[0])
            if decision.get("approved_by") != record.get("approved_by") or decision.get("claim_id") != record.get("claim_id") or decision.get("payout_amount") != record.get("amount") or decision.get("decision") != "COVERED":
                conn.rollback(); raise PermissionError("Payout does not match the approved claim, handler and amount")
        try:
            conn.execute("INSERT INTO actions(action,idempotency_key,claim_id,payload) VALUES(?,?,?,?)", (record["action"],key,record["claim_id"],json.dumps(record)))
        except sqlite3.IntegrityError:
            existing=conn.execute("SELECT payload,created_at FROM actions WHERE action=? AND idempotency_key=?", (record["action"],key)).fetchone()
            conn.rollback()
            if existing and json.loads(existing[0]) == record:
                return {"ok":True,"duplicate":True,"action_reference":key,"action_timestamp":existing[1]}
            raise ValueError("Idempotency key was already used with a different payload")
        conn.commit()
        created_at=conn.execute("SELECT created_at FROM actions WHERE action=? AND idempotency_key=?", (record["action"],key)).fetchone()[0]
    with path.open("a", encoding="utf-8") as f: f.write(json.dumps(record)+"\n")
    return {"ok":True,"duplicate":False,"action_reference":key,"action_timestamp":created_at}

# The MCP SDK is optional for local unit tests; install `mcp` to run the protocol server.
REQUEST_TOKEN: contextvars.ContextVar[str] = contextvars.ContextVar("claims_mcp_bearer", default="")

class BearerAuthMiddleware:
    """ASGI middleware: bind the Authorization bearer token to this request only."""
    def __init__(self, app): self.app=app
    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope,receive,send); return
        headers={k.decode("latin1").lower():v.decode("latin1") for k,v in scope.get("headers",[])}
        scheme, _, token=headers.get("authorization","").partition(" ")
        if scheme.lower() != "bearer": token=""
        marker=REQUEST_TOKEN.set(token.strip())
        try: await self.app(scope,receive,send)
        finally: REQUEST_TOKEN.reset(marker)

def create_server():
    configured=[os.getenv(name, "") for name in ("MCP_READ_TOKEN", "MCP_ACTION_TOKEN", "MCP_DECIDE_TOKEN")]
    if any(len(token) < 32 or token.startswith("replace-with") for token in configured):
        raise RuntimeError("All three MCP bearer tokens must be configured with at least 32 characters")
    if len(set(configured)) != 3:
        raise RuntimeError("MCP_READ_TOKEN, MCP_ACTION_TOKEN and MCP_DECIDE_TOKEN must be distinct")
    from mcp.server.fastmcp import FastMCP
    server=FastMCP("claims-mcp", host="0.0.0.0", port=8001)
    def bearer() -> str: return REQUEST_TOKEN.get()
    @server.tool()
    async def list_open_claims_tool()->list[dict]:
        authorize(bearer(),"claims:read")
        return await _pg_open_claims()
    @server.tool()
    async def get_claim_tool(claim_id:str)->dict:
        authorize(bearer(),"claims:read")
        return _safe_claim_view(await _pg_claim(claim_id))
    @server.tool()
    async def get_policy_tool(policy_number:str)->dict:
        authorize(bearer(),"policies:read")
        return _safe_policy_view(await _pg_policy(policy_number))
    @server.tool()
    async def get_claim_history_tool(claim_id:str,before_date:str)->list[dict]:
        authorize(bearer(),"claims:read")
        return await _pg_history(claim_id,before_date)
    @server.tool()
    async def get_claim_decisions_tool(claim_id:str)->list[dict]:
        authorize(bearer(),"claims:read")
        decisions=await _pg_decisions(claim_id)
        fields=("decision","payout_amount","primary_clause","approved_by","approval_status","thread_id")
        return [{key:item[key] for key in fields if key in item} for item in decisions]
    @server.tool()
    def request_documents_tool(claim_id:str,documents:list[str],idempotency_key:str)->dict:
        return write_outbox(bearer(),"claims:write",{"action":"request_documents","claim_id":claim_id,"documents":documents,"idempotency_key":idempotency_key})
    @server.tool()
    def refer_to_siu_tool(claim_id:str,indicators:list[str],idempotency_key:str)->dict:
        return write_outbox(bearer(),"claims:write",{"action":"refer_to_siu","claim_id":claim_id,"indicators":indicators,"idempotency_key":idempotency_key})
    @server.tool()
    def record_decision_tool(claim_id:str,decision:str,primary_clause:str,payout_amount:int,approved_by:str,idempotency_key:str,reviewer_note:str="")->dict:
        if not approved_by.strip(): raise ValueError("approved_by is required")
        if decision not in {"COVERED", "NOT_COVERED"}: raise ValueError("Only COVERED/NOT_COVERED decisions require handler approval")
        return write_outbox(bearer(),"claims:decide",{"action":"record_decision","claim_id":claim_id,"decision":decision,"primary_clause":primary_clause,"payout_amount":payout_amount,"approved_by":approved_by,"reviewer_note":reviewer_note,"idempotency_key":idempotency_key})
    @server.tool()
    def issue_payout_tool(claim_id:str,amount:int,approved_by:str,idempotency_key:str)->dict:
        if not approved_by.strip(): raise ValueError("approved_by is required")
        return write_outbox(bearer(),"payments:write",{"action":"issue_payout","claim_id":claim_id,"amount":amount,"approved_by":approved_by,"idempotency_key":idempotency_key})
    return server

if __name__=="__main__":
    import uvicorn
    mcp_server=create_server()
    uvicorn.run(BearerAuthMiddleware(mcp_server.streamable_http_app()),host="0.0.0.0",port=8001)
