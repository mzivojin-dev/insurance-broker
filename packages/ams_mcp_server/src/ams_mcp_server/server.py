"""Exposes the agency database to all three agents as MCP tools. The rules live here."""

import json
import uuid
from functools import lru_cache

import voyageai
from mcp.server.mcpserver import MCPServer

from ams_mcp_server.db import audit, conn

mcp = MCPServer("ams")
TOOLS: dict = {}   # name -> function, so agents in the same process can call tools directly
vo = voyageai.Client()
EMBED_MODEL = "voyage-3.5"   # must match client_service.ingest.MODEL


def register(fn):
    TOOLS[fn.__name__] = fn
    return mcp.tool()(fn)


@lru_cache(maxsize=2048)
def embed_query(query: str) -> str:
    """One Voyage call per distinct question; tests and offline evals replace this function."""
    return str(vo.embed([query], model=EMBED_MODEL, input_type="query").embeddings[0])


# Keyword side: any of the words, not all of them. plainto_tsquery ANDs every word, so a natural
# question ("is my basement flood covered") rarely matched and ranking fell back to vectors alone.
# ts_rank still puts chunks matching more of the words first.
KEYWORDS = "replace(plainto_tsquery('english', %(t)s)::text, '&', '|')::tsquery"
SEARCH_SQL = f"""
WITH q AS (SELECT {KEYWORDS} AS tsq),
mine AS (
  SELECT ch.* FROM policy_chunks ch JOIN policies p USING (policy_id)
  WHERE p.client_id = %(cid)s                                   -- filter BEFORE ranking
),
vec AS (SELECT id, row_number() OVER (ORDER BY embedding <=> %(q)s::vector) r
        FROM mine ORDER BY r LIMIT 20),
kw  AS (SELECT id, row_number() OVER (ORDER BY ts_rank(tsv, q.tsq) DESC) r
        FROM mine, q WHERE tsv @@ q.tsq ORDER BY r LIMIT 20)
SELECT m.source_doc, m.page, m.content,
       coalesce(1.0 / (60 + vec.r), 0) + coalesce(1.0 / (60 + kw.r), 0) AS score
FROM mine m LEFT JOIN vec USING (id) LEFT JOIN kw USING (id)
WHERE vec.id IS NOT NULL OR kw.id IS NOT NULL
ORDER BY score DESC LIMIT %(k)s
"""


@register
def search_policy_docs(client_id: str, query: str, k: int = 5) -> list[dict]:
    """Search this client's own policy documents. Returns clauses with source_doc and page."""
    audit("search_policy_docs", client_id, {"query": query})
    with conn() as c:
        return c.execute(SEARCH_SQL, {"cid": client_id, "q": embed_query(query), "t": query,
                                      "k": k}).fetchall()


@register
def get_client_policies(client_id: str) -> list[dict]:
    """List the policies held by one client: id, product, premium, renewal date, status."""
    audit("get_client_policies", client_id, {})
    with conn() as c:
        return c.execute(
            "SELECT policy_id, product, premium, renewal_date, status FROM policies"
            " WHERE client_id = %s ORDER BY policy_id", (client_id,)
        ).fetchall()


@register
def get_policy(client_id: str, policy_id: str) -> dict:
    """One policy with its coverages. Fails if the policy belongs to another client."""
    audit("get_policy", client_id, {"policy_id": policy_id})
    with conn() as c:
        row = c.execute("SELECT * FROM policies WHERE policy_id = %s AND client_id = %s",
                        (policy_id, client_id)).fetchone()
        if row is None:
            raise PermissionError("policy not found for this client")
        row["coverages"] = c.execute("SELECT coverage, limit_amount, deductible FROM coverages"
                                     " WHERE policy_id = %s", (policy_id,)).fetchall()
        return row


@register
def get_claim_status(client_id: str, claim_id: str) -> dict:
    """Status and paid amount of one claim on this client's policies."""
    audit("get_claim_status", client_id, {"claim_id": claim_id})
    with conn() as c:
        row = c.execute(
            "SELECT cl.claim_id, cl.status, cl.paid, cl.date_of_loss FROM claims cl"
            " JOIN policies p USING (policy_id) WHERE cl.claim_id = %s AND p.client_id = %s",
            (claim_id, client_id)).fetchone()
    if row is None:
        raise PermissionError("claim not found for this client")
    return row

@register
def create_submission(payload: dict, approval_token: str) -> dict:
    """Write a CSR-approved submission to the AMS. Needs a token from the review screen."""
    with conn() as c:
        ok = c.execute(
            "UPDATE approvals SET used_at = now() WHERE token = %s AND used_at IS NULL"
            " AND expires_at > now() RETURNING submission_id, approved_by", (approval_token,)
        ).fetchone()
        if ok is None:
            audit("create_submission", "agent", payload, "REFUSED")
            raise PermissionError("missing, used or expired approval token")
        c.execute("INSERT INTO submissions (submission_id, payload) VALUES (%s, %s)",
                  (ok["submission_id"], json.dumps(payload)))
    audit("create_submission", "agent", payload, approval_token)
    return {"submission_id": ok["submission_id"], "approved_by": ok["approved_by"]}

@register
def queue_for_review(payload: dict, issues: list[str]) -> dict:
    """Queue an extracted submission for CSR review. The only write submission intake makes."""
    submission_id = f"SUB-{uuid.uuid4().hex[:10].upper()}"
    with conn() as c:
        c.execute("INSERT INTO review_queue (submission_id, payload, issues) VALUES (%s, %s, %s)",
                  (submission_id, json.dumps(payload), json.dumps(issues)))
    audit("queue_for_review", "submission_intake", {"submission_id": submission_id,
                                                    "issues": issues})
    return {"submission_id": submission_id, "status": "pending_review", "issues": len(issues)}


# There is deliberately no bind, cancel, quote or update_policy_status tool.

if __name__ == "__main__":
    mcp.run(transport="streamable-http")   # Fargate service; Claude Desktop and the inspector use this