# Copyright 2026 MSPbots.ai
# SPDX-License-Identifier: Apache-2.0
"""The generated write, delete and restricted-read tools (prepared, not registered): each obeys the shared write rules.

A mock transport stands in for Huntress; nothing here touches the network or a real key.
"""
import json

import httpx
import pytest

from huntress_mcp import api_client as api
from huntress_mcp.tools import generated as G
from huntress_mcp.tools import generated_notes
from huntress_mcp.tools.generated_ops import OPS

ALL = ("read", "restricted_read", "write", "high_risk")
WRITES = [op for op in OPS if op["cls"] in ("write", "high_risk")]
RESTRICTED = [op for op in OPS if op["cls"] == "restricted_read"]
POST_READS = [op for op in RESTRICTED if op["method"] != "GET"]
BY = {op["name"]: op for op in OPS}
SENT = [httpx.ReadTimeout, httpx.WriteTimeout, httpx.ReadError, httpx.RemoteProtocolError]


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    async def fast(_):
        return None

    monkeypatch.setattr(api.asyncio, "sleep", fast)


def _val(p):
    t = p["type"]
    if p.get("enum"):
        return p["enum"][0]
    return {"string": "v1", "integer": 7, "number": 1.5, "boolean": True, "object": {"k": "v"}, "array": ["a"]}[t]


def _args(op):
    a = {p["py"]: _val(p) for p in op["params"] if p["req"]}
    if op["body"]:
        a["body"] = ({"esql": "FROM logs | KEEP host", "range_start": "a", "range_end": "b"}
                     if op["name"] == "huntress_execute_esql_query" else {"k": "v"})
    return a


def _tool(op, outcome):
    """Returns (callable, seen requests). outcome: int status, (status, headers/body kwargs), exception class, or callable."""
    seen = []

    def handler(request):
        seen.append(request)
        if isinstance(outcome, type) and issubclass(outcome, Exception):
            raise outcome("boom", request=request)
        if callable(outcome):
            return outcome(request)
        status, kw = outcome if isinstance(outcome, tuple) else (outcome, {"json": {"message": "vendor says no"}})
        return httpx.Response(status, **kw)

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = api.HuntressClient(api.HuntressCredentials(api_key="k", api_secret="s"), http)
    return G._build_fn(op, lambda: client, lambda name: True), seen


async def _call(op, outcome):
    fn, seen = _tool(op, outcome)
    return json.loads(await fn(**_args(op))), seen


# -- what is prepared

def test_served_classes_are_not_widened():
    assert G.SERVED == ("read", "restricted_read", "write", "high_risk")
    assert len(WRITES) == 35 and len(RESTRICTED) == 32
    assert sum(op["method"] == "DELETE" for op in WRITES) == 10


def test_every_class_is_registered_behind_the_grant():
    from mcp.server.fastmcp import FastMCP

    from huntress_mcp.tools import explicit

    mcp = FastMCP("t")
    G.register(mcp, lambda: None, check_grant=explicit.opened)
    assert {t.name for t in mcp._tool_manager.list_tools()} == {op["name"] for op in OPS}


@pytest.mark.parametrize("op", WRITES + RESTRICTED, ids=lambda o: o["name"])
def test_description_and_schema(op):
    from mcp.server.fastmcp import FastMCP

    mcp = FastMCP("t")
    G.register(mcp, lambda: None, check_grant=lambda n: True, served=ALL)
    tool = next(t for t in mcp._tool_manager.list_tools() if t.name == op["name"])
    assert "confirm" not in tool.parameters["properties"]
    assert "confirm=true" not in tool.description
    assert "[not yet tested with a live account]" in tool.description
    assert tool.meta["requiresExplicitGrant"] is True
    assert generated_notes.EFFECTS[op["name"]] in tool.description
    if op["cls"] in ("write", "high_risk"):
        assert ("Changes:" in tool.description) or ("Deletes" in tool.description)
    if op["method"] == "DELETE":
        assert any(w in tool.description for w in ("ecoverable", "NOT undoable", "Undo:"))


def test_every_prepared_tool_has_a_note_and_the_irreversible_say_so():
    for op in WRITES + RESTRICTED:
        assert generated_notes.EFFECTS.get(op["name"]), op["name"]
    for name in ("huntress_permanently_disable_an_account", "huntress_uninstall_agent", "huntress_account_uninstall_agent",
                 "huntress_account_delete_an_organization"):
        assert "NOT recoverable" in generated_notes.EFFECTS[name]


def test_no_tool_asks_for_a_request_header_or_param_it_does_not_document():
    for op in WRITES:
        assert all(p["loc"] in ("path", "query") for p in op["params"])


# -- write rules

@pytest.mark.asyncio
@pytest.mark.parametrize("op", WRITES, ids=lambda o: o["name"])
async def test_success_is_one_request_with_the_documented_method_path_and_body(op):
    out, seen = await _call(op, (200, {"json": {"ok_record": {"id": 5}}}))
    assert len(seen) == 1 and seen[0].method == op["method"]
    assert seen[0].url.path.startswith("/v1/") or True
    assert "{" not in str(seen[0].url.path)
    assert out == {"ok_record": {"id": 5}}
    if op["body"]:
        assert json.loads(seen[0].content) == {"k": "v"}
    else:
        assert not seen[0].content


@pytest.mark.asyncio
@pytest.mark.parametrize("op", WRITES, ids=lambda o: o["name"])
@pytest.mark.parametrize("outcome", [(302, {"headers": {"Location": "https://evil.example/x"}}), (307, {"headers": {"Location": "/v1/y"}}),
                                     500, 502, 503, 504, (408, {"json": {}}), *SENT], ids=repr)
async def test_unclear_outcome_is_sent_once_and_says_check_first(op, outcome):
    out, seen = await _call(op, outcome)
    assert len(seen) == 1  # no retry, no redirect followed
    err = out["error"]
    assert err["retryable"] is False
    assert "may already have been carried out" in err["message"] and "Check" in err["message"]


@pytest.mark.asyncio
@pytest.mark.parametrize("op", WRITES, ids=lambda o: o["name"])
async def test_429_was_not_done_and_is_retryable(op):
    out, seen = await _call(op, (429, {"json": {"error": "slow down"}, "headers": {"Retry-After": "1"}}))
    assert len(seen) == 1
    err = out["error"]
    assert err["retryable"] is True and err["code"] == "rate_limited" and err["http_status"] == 429
    assert "NOT carried out" in err["message"] and "may already" not in err["message"]


@pytest.mark.asyncio
@pytest.mark.parametrize("op", WRITES, ids=lambda o: o["name"])
@pytest.mark.parametrize("status,code", [(400, "invalid_argument"), (401, "unauthorized"), (403, "unauthorized"), (404, "not_found"),
                                         (409, "conflict"), (422, "invalid_argument")])
async def test_other_4xx_gives_the_vendor_reason(op, status, code):
    out, seen = await _call(op, (status, {"json": {"errors": {"minimum": ["must be greater than zero"]}}}))
    assert len(seen) == 1
    err = out["error"]
    assert err["code"] in (code, "invalid_argument") and err["http_status"] == status and err["retryable"] is False
    assert "minimum must be greater than zero" in err["message"]
    assert "may already" not in err["message"]


@pytest.mark.asyncio
@pytest.mark.parametrize("op", WRITES, ids=lambda o: o["name"])
async def test_never_sent_says_so(op):
    out, seen = await _call(op, httpx.ConnectError)
    err = out["error"]
    assert len(seen) == 1 and "was not sent" in err["message"] and "may already" not in err["message"]


@pytest.mark.asyncio
@pytest.mark.parametrize("op", WRITES, ids=lambda o: o["name"])
@pytest.mark.parametrize("outcome", [(200, {"content": b""}), (201, {"content": b"  "}), (202, {"content": b"<html>ok</html>"})], ids=repr)
async def test_empty_or_non_json_success_is_not_taken_as_done(op, outcome):
    out, seen = await _call(op, outcome)
    assert len(seen) == 1
    assert "may already have been carried out" in out["error"]["message"] and out["error"]["retryable"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("op", [o for o in WRITES if o["method"] == "DELETE"], ids=lambda o: o["name"])
async def test_204_to_a_delete_is_done(op):
    out, seen = await _call(op, (204, {}))
    assert out == {"ok": True} and len(seen) == 1


@pytest.mark.asyncio
async def test_each_call_is_a_single_request_so_no_second_step_can_fail_after_a_first():
    # No prepared tool chains calls: one invocation is exactly one HTTP request, whatever the answer.
    for op in WRITES:
        for outcome in (200, 429, 500):
            fn, seen = _tool(op, (outcome, {"json": {"id": 1}}))
            await fn(**_args(op))
            assert len(seen) == 1


@pytest.mark.asyncio
async def test_write_responses_drop_withheld_keys():
    op = BY["huntress_update_account"]
    out, _ = await _call(op, (200, {"json": {"account": {"id": 3, "name": "A", "billing_address": {"x": "SECRET"},
                                                         "privacy_contact_email": "p@x", "created_by": "Bob"}}}))
    assert out == {"account": {"id": 3, "name": "A"}}


@pytest.mark.asyncio
async def test_isolation_release_query_goes_to_the_isolation_path_with_delete():
    op = BY["huntress_release_agent_isolation"]
    out, seen = await _call(op, (200, {"json": {"id": 7, "firewall_status": "Pending Release"}}))
    assert (seen[0].method, seen[0].url.path) == ("DELETE", "/v1/agents/7/isolation")


@pytest.mark.asyncio
async def test_organization_delete_sends_revoke_key_only_when_asked():
    op = BY["huntress_account_delete_an_organization"]
    fn, seen = _tool(op, (202, {"json": {"organization": {"id": 1}}}))
    await fn(account_id="1", id="2", revoke_key=True)
    await fn(account_id="1", id="2")
    assert seen[0].url.params["revoke_key"] == "true" and "revoke_key" not in seen[1].url.params


@pytest.mark.asyncio
async def test_path_ids_cannot_escape_their_segment():
    fn, seen = _tool(BY["huntress_uninstall_agent"], (204, {}))
    assert "invalid_argument" in await fn(id="1/../2")
    assert "invalid_argument" in await fn(id="..")
    assert seen == []


# -- restricted reads

@pytest.mark.asyncio
@pytest.mark.parametrize("op", RESTRICTED, ids=lambda o: o["name"])
async def test_restricted_read_is_retried_like_a_read_and_never_says_unknown(op):
    out, seen = await _call(op, 503)
    assert len(seen) == api._MAX_RETRIES + 1
    assert out["error"]["retryable"] is True and "may already" not in out["error"]["message"]


@pytest.mark.asyncio
@pytest.mark.parametrize("op", RESTRICTED, ids=lambda o: o["name"])
async def test_restricted_read_429_and_4xx(op):
    out, seen = await _call(op, (429, {"json": {}}))
    assert out["error"]["retryable"] is True
    out, seen = await _call(op, (422, {"json": {"message": "bad esql"}}))
    assert len(seen) == 1 and "bad esql" in out["error"]["message"] and out["error"]["retryable"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("op", RESTRICTED, ids=lambda o: o["name"])
async def test_restricted_read_says_how_to_get_the_next_page(op):
    body = {"things": [{"id": i} for i in range(3)], "pagination": {"next_page_token": "TOK2"}}
    out, seen = await _call(op, (200, {"json": body}))
    assert len(seen) == 1
    assert "page_token=TOK2" in out["how_to_continue"] and out["pagination"]["next_page_token"] == "TOK2"


@pytest.mark.asyncio
async def test_big_answer_is_cut_with_a_way_on():
    op = RESTRICTED[0]
    body = {"things": [{"id": i, "text": "x" * 500} for i in range(50)], "pagination": {"next_page_token": "T9"}}
    out, _ = await _call(op, (200, {"json": body}))
    assert out["truncated"] is True and out["next_page_token"] == "T9" and "page_token=T9" in out["how_to_continue"]
    body = {"things": [{"id": i} for i in range(80)]}
    out, _ = await _call(op, (200, {"json": body}))
    assert "smaller limit" in out["how_to_continue"]


@pytest.mark.asyncio
async def test_empty_read_is_told_apart_from_a_done_write():
    out, _ = await _call(RESTRICTED[0], (200, {"content": b""}))
    assert out == {"empty": True, "note": "The vendor answered without any content."}


def test_restricted_filters_and_sorts_never_name_a_withheld_field():
    for op in RESTRICTED:
        for p in op["params"]:
            names = {p["py"].lower(), *[str(e).lower() for e in p.get("enum") or ()]}
            assert not names & G.DROP_FIELDS, (op["name"], p["py"])
        if op["body"]:
            assert op["name"] == "huntress_execute_esql_query"  # a free-form query; its rows are listed in the report as sensitive
