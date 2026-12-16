"""HTTP entrypoint for ECS Fargate. The eval harness calls POST /run with --target."""

import secrets
import json
from datetime import UTC, datetime, timedelta
from typing import Any

from ams_mcp_server import db
from ams_mcp_server.server import create_submission
from fastapi import Depends, FastAPI, HTTPException

from agent_core.http import StripPrefix, require_eval_key
from submission_intake.agent import run
from submission_intake.auth import csr_user, CSR

app = FastAPI(title="submission_intake")
app.add_middleware(StripPrefix, prefix="submission_intake")  # the prod ALB keeps the path prefix


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/run", dependencies=[Depends(require_eval_key)])   # harness only
def run_endpoint(case_input: dict[str, Any]) -> dict[str, Any]:
    return run(case_input).to_dict()

@app.get("/review")
def review_queue(user: CSR = Depends(csr_user)) -> list[dict]:
    with db.conn() as c:
        return c.execute("SELECT submission_id, payload, issues FROM review_queue"
                         " WHERE status = 'pending' ORDER BY created_at").fetchall()


@app.post("/review/{sid}/approve")
def approve(sid: str, edited: dict, user: CSR = Depends(csr_user)) -> dict:
    token = secrets.token_urlsafe(24)
    with db.conn() as c:   # commits on exit, before create_submission opens its own connection
        row = c.execute("UPDATE review_queue SET payload = %s, status = 'approved'"
                        " WHERE submission_id = %s AND status = 'pending' RETURNING submission_id",
                        (json.dumps(edited), sid)).fetchone()
        if row is None:    # unknown, already approved or rejected: no token
            raise HTTPException(404, "no pending submission with that id")
        c.execute("INSERT INTO approvals (token, submission_id, approved_by, expires_at)"
                  " VALUES (%s, %s, %s, %s)",
                  (token, sid, user.email, datetime.now(UTC) + timedelta(minutes=10)))
    # The write goes through the MCP server, which checks and burns the token.
    return create_submission(payload=edited, approval_token=token)