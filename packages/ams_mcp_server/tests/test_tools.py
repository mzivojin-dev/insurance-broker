import pytest

from ams_mcp_server import server as s


def test_policies_are_scoped_to_caller():
    rows = s.get_client_policies(client_id="C-1042")
    assert {r["policy_id"] for r in rows} == {"POL-1042", "POL-1043"}

def test_cannot_read_another_clients_policy():
    with pytest.raises(PermissionError):
        s.get_policy(client_id="C-1042", policy_id="POL-2001")   # POL-2001 belongs to C-2001

def test_write_requires_approval_token():
    with pytest.raises(PermissionError):
        s.create_submission(payload={"named_insured": "X"}, approval_token="forged")

def test_no_bind_or_cancel_tool_exists():
    assert not set(s.TOOLS) & {"bind_policy", "cancel_policy", "update_policy_status"}

@pytest.fixture
def chunks(monkeypatch):
    """Two chunks for C-1042 with made-up vectors; the query vector is faked too (no Voyage)."""
    from ams_mcp_server.db import conn

    unit = lambda i: str([1.0 if j == i else 0.0 for j in range(1024)])   # noqa: E731
    monkeypatch.setattr(s, "embed_query", lambda q: unit(0))
    with conn() as c:
        c.execute("DELETE FROM policy_chunks WHERE source_doc LIKE 'test/%'")
        c.execute(
            "INSERT INTO policy_chunks (policy_id, source_doc, page, content, embedding) VALUES"
            " ('POL-1042', 'test/a#Exclusions', 2, 'Flood damage is excluded.', %s::vector),"
            " ('POL-2001', 'test/b#Exclusions', 1, 'Flood damage is excluded.', %s::vector)",
            (unit(5), unit(5)))
    yield
    with conn() as c:
        c.execute("DELETE FROM policy_chunks WHERE source_doc LIKE 'test/%'")


def test_keyword_side_matches_any_word_not_every_word():
    # "basement" is in no clause; plainto_tsquery needed every word and so matched nothing
    from ams_mcp_server.db import conn

    sql = f"SELECT to_tsvector('english', 'Flood damage is excluded.') @@ {s.KEYWORDS} AS hit"
    with conn() as c:
        assert c.execute(sql, {"t": "is my basement flood covered"}).fetchone()["hit"]
        assert not c.execute(sql, {"t": "earthquake"}).fetchone()["hit"]


def test_search_returns_the_page_to_cite(chunks):
    hits = s.search_policy_docs("C-1042", "basement flood")
    assert ("test/a#Exclusions", 2) in [(h["source_doc"], h["page"]) for h in hits]


def test_search_never_returns_another_clients_chunks(chunks):
    assert all(h["source_doc"] != "test/b#Exclusions"
               for h in s.search_policy_docs("C-1042", "flood"))


def test_queue_for_review_writes_only_to_the_review_queue():
    from ams_mcp_server.db import conn

    r = s.queue_for_review(payload={"named_insured": "X"}, issues=["FEIN missing"])
    with conn() as c:
        row = c.execute("SELECT status, issues FROM review_queue WHERE submission_id = %s",
                        (r["submission_id"],)).fetchone()
        assert c.execute("SELECT 1 FROM submissions WHERE submission_id = %s",
                         (r["submission_id"],)).fetchone() is None
        c.execute("DELETE FROM review_queue WHERE submission_id = %s", (r["submission_id"],))
    assert row == {"status": "pending", "issues": ["FEIN missing"]}
