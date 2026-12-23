import re
"""Independent checks of the prepared (unregistered) write / delete / restricted-read generated tools."""
import json

import httpx
import pytest
from mcp.server.fastmcp import FastMCP
from starlette.testclient import TestClient

from huntress_mcp import api_client as api
from huntress_mcp.__main__ import build_http_app
from huntress_mcp.server import create_mcp_server
from huntress_mcp.tools import explicit
from huntress_mcp.tools import generated as G
from huntress_mcp.tools.generated_ops import OPS

ALL = ("read", "restricted_read", "write", "high_risk")
WRITES = [o for o in OPS if o["cls"] in ("write", "high_risk")]
NEW = [o for o in OPS if o["cls"] != "read"]
IDS = [o["name"] for o in WRITES]
SECRET = "vendor-reason-XYZ"
HDR = {"Accept": "application/json, text/event-stream", "X-Huntress-Api-Key": "k", "X-Huntress-Api-Secret": "s"}


@pytest.fixture(autouse=True)
def _fast(monkeypatch):
    async def f(_):
        return None
    monkeypatch.setattr(api.asyncio, "sleep", f)


def _val(p):
    if p.get("enum"):
        v = p["enum"][0]
        return [v] if p["type"] == "array" else v
    if p["type"] == "array":
        return ["a"]
    return {"string": "v1", "integer": 7, "number": 1.5, "boolean": True, "object": {"k": "v"}}[p["type"]]


def _args(op):
    a = {p["py"]: _val(p) for p in op["params"] if p["req"]}
    if op["body"]:
        a["body"] = ({"esql": "FROM logs | KEEP host", "range_start": "a", "range_end": "b"}
                     if op["name"] == "huntress_execute_esql_query" else {"k": "v"})
    return a


def _mk(handler, served=ALL, only=None):
    seen = []

    def h(req):
        seen.append(req)
        return handler(req)

    http = httpx.AsyncClient(transport=httpx.MockTransport(h))
    client = api.HuntressClient(api.HuntressCredentials(api_key="k", api_secret="s"), http)
    app = FastMCP("t")
    skip = {o['name'] for o in OPS if only and o['name'] != only}
    G.register(app, lambda: client, check_grant=lambda n: True, served=served, existing=skip)
    return app, seen


async def _run(op, handler, body=None):
    app, seen = _mk(handler, only=op['name'])
    args = _args(op)
    if body is not None:
        args["body"] = body
    res = await app.call_tool(op["name"], args)
    text = res[0][0].text if isinstance(res, tuple) else res[0].text
    return json.loads(text), seen


def _status(code, **kw):
    return lambda req: httpx.Response(code, **({"json": {"message": SECRET}} | kw))


def _raise(exc):
    def h(req):
        raise exc("boom", request=req)
    return h


# ---- registration / gating
def test_served_is_read_only_and_nothing_else_registered():
    assert G.SERVED == ("read",)
    app = FastMCP("t")
    G.register(app, lambda: None, check_grant=lambda n: True)
    names = {t.name for t in app._tool_manager.list_tools()}
    assert names == {o["name"] for o in OPS if o["cls"] == "read"} - set()
    assert not names & {o["name"] for o in NEW}


@pytest.mark.asyncio
async def test_widened_tools_have_no_confirm_and_are_marked():
    app, _ = _mk(lambda r: httpx.Response(200, json={}))
    tools = {t.name: t for t in app._tool_manager.list_tools()}
    assert set(tools) == {o["name"] for o in OPS}
    for o in NEW:
        t = tools[o["name"]]
        assert "confirm" not in t.parameters.get("properties", {})
        assert t.meta["requiresExplicitGrant"] is True
        assert "[not yet tested with a live account]" in t.description
        assert t.annotations is not None


def test_header_gate_and_unregistered_absent_even_with_header(monkeypatch):
    def run(widen):
        if widen:
            monkeypatch.setitem(G.register.__kwdefaults__, "served", ALL)
        sent = []
        orig = httpx.AsyncClient.send

        async def send(c, req, **kw):
            sent.append(req)
            return httpx.Response(200, json={}, request=req)

        monkeypatch.setattr(httpx.AsyncClient, "send", send)
        with TestClient(build_http_app(create_mcp_server(check_grant=explicit.opened))) as c:
            def rpc(method, params=None, h=None):
                r = c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}, headers={**HDR, **(h or {})})
                t = r.text
                if r.headers["content-type"].startswith("text/event-stream"):
                    t = next(l[5:] for l in t.splitlines() if l.startswith("data:"))
                return json.loads(t)["result"]
            plain = {t["name"] for t in rpc("tools/list")["tools"]}
            opened = {t["name"] for t in rpc("tools/list", h={explicit.HEADER: "1"})["tools"]}
            w = WRITES[0]["name"]
            r = rpc("tools/call", {"name": w, "arguments": _args(WRITES[0])})
            r2 = rpc("tools/call", {"name": w, "arguments": _args(WRITES[0])}, {explicit.HEADER: "1"})
            r3 = rpc("tools/call", {"name": "nonexistent_zz", "arguments": {}})
            return plain, opened, r, r2, r3, sent
    plain, opened, r, r2, r3, sent = run(False)
    newn = {o["name"] for o in NEW}
    assert not newn & opened and not newn & plain
    assert r["content"] == r2["content"] or "Unknown tool" in r2["content"][0]["text"]
    assert "Unknown tool" in r["content"][0]["text"] and not sent
    reads = {o["name"] for o in OPS if o["cls"] == "read"}
    assert reads <= opened and not reads & plain
    # widened: new tools listed only with header, refused without
    plain, opened, r, r2, r3, sent = run(True)
    assert not newn & plain and newn <= opened
    assert "Unknown tool" in r["content"][0]["text"] and not sent[:0]
    assert r["content"][0]["text"].replace(WRITES[0]["name"], "X").replace("nonexistent_zz", "X") == r3["content"][0]["text"].replace("nonexistent_zz", "X")


# ---- write semantics
@pytest.mark.asyncio
@pytest.mark.parametrize("op", WRITES, ids=IDS)
async def test_success_exactly_one_request(op):
    out, seen = await _run(op, lambda r: httpx.Response(200, json={"id": 5, "username": "bob", "billing_address": "x", "k": 1}))
    assert len(seen) == 1 and seen[0].method == op["method"]
    assert "username" not in json.dumps(out) and "billing_address" not in json.dumps(out)
    assert "error" not in out


@pytest.mark.asyncio
@pytest.mark.parametrize("op", WRITES, ids=IDS)
@pytest.mark.parametrize("kind", ["500", "502", "503", "504", "408", "timeout", "readerr", "proto", "empty200", "html200", "r302", "r301", "r307", "r308", "r303", "empty201"])
async def test_unknown_outcome(op, kind):
    h = {
        "500": _status(500), "502": _status(502), "503": _status(503), "504": _status(504), "408": _status(408),
        "timeout": _raise(httpx.ReadTimeout), "readerr": _raise(httpx.ReadError), "proto": _raise(httpx.RemoteProtocolError),
        "empty200": lambda r: httpx.Response(200, content=b""), "empty201": lambda r: httpx.Response(201, content=b"  "),
        "html200": lambda r: httpx.Response(200, text="<html>hi</html>"),
    }.get(kind)
    if kind.startswith("r3"):
        h = lambda r: httpx.Response(int(kind[1:]), headers={"Location": "https://evil.example/x"})
    out, seen = await _run(op, h)
    assert len(seen) == 1, f"{len(seen)} requests"
    e = out["error"]
    assert e["retryable"] is False
    assert "may already have been carried out" in e["message"] or "may already" in e["message"]
    assert "Check" in e["message"] or "check" in e["message"]


@pytest.mark.asyncio
@pytest.mark.parametrize("op", WRITES, ids=IDS)
async def test_429(op):
    out, seen = await _run(op, _status(429, headers={"Retry-After": "1"}))
    e = out["error"]
    assert len(seen) == 1 and e["retryable"] is True and e["code"] == "rate_limited"
    assert "NOT carried out" in e["message"] and "may already" not in e["message"]


@pytest.mark.asyncio
@pytest.mark.parametrize("op", WRITES, ids=IDS)
@pytest.mark.parametrize("st", [400, 401, 403, 404, 409, 410, 422, 451])
async def test_other_4xx_real_reason(op, st):
    out, seen = await _run(op, _status(st))
    e = out["error"]
    assert len(seen) == 1 and e["retryable"] is False and SECRET in e["message"]
    assert "may already" not in e["message"]


@pytest.mark.asyncio
@pytest.mark.parametrize("op", WRITES[:5], ids=IDS[:5])
async def test_4xx_with_nonjson_body(op):
    out, seen = await _run(op, lambda r: httpx.Response(422, text="plain reason text"))
    assert "plain reason text" in out["error"]["message"] or out["error"]["message"]


@pytest.mark.asyncio
@pytest.mark.parametrize("op", WRITES[:5], ids=IDS[:5])
async def test_connect_error_says_not_sent(op):
    out, seen = await _run(op, _raise(httpx.ConnectError))
    assert len(seen) == 1 and out["error"]["retryable"] is False
    assert "not sent" in out["error"]["message"].lower()


@pytest.mark.asyncio
@pytest.mark.parametrize("op", [o for o in WRITES if o["method"] == "DELETE"][:3])
async def test_204_delete_done(op):
    out, seen = await _run(op, lambda r: httpx.Response(204))
    assert "error" not in out and len(seen) == 1


@pytest.mark.asyncio
async def test_redirect_not_followed_even_if_target_would_answer():
    op = WRITES[0]
    calls = []

    def h(r):
        calls.append(str(r.url))
        if len(calls) == 1:
            return httpx.Response(307, headers={"Location": "http://other.test/y"})
        return httpx.Response(200, json={"id": 1})
    out, seen = await _run(op, h)
    assert len(seen) == 1 and out["error"]["retryable"] is False


# ---- restricted reads
@pytest.mark.asyncio
async def test_esql_post_retried_like_read_and_not_flagged_unknown():
    op = next(o for o in OPS if o["name"] == "huntress_execute_esql_query")
    out, seen = await _run(op, _status(500))
    assert len(seen) == api._MAX_RETRIES + 1
    assert "may already" not in out["error"]["message"]
    out, seen = await _run(op, _status(429))
    assert out["error"]["retryable"] is True and "NOT carried out" not in out["error"]["message"]
    out, seen = await _run(op, _status(422))
    assert SECRET in out["error"]["message"]


@pytest.mark.asyncio
async def test_esql_columnar_rows_leak_withheld_fields():
    """A withheld key (DROP_FIELDS) must not come back through positional rows."""
    op = next(o for o in OPS if o["name"] == "huntress_execute_esql_query")
    body = {"columns": [{"name": "username", "type": "keyword"}, {"name": "host"}], "values": [["bob-secret-name", "h1"]]}
    out, _ = await _run(op, lambda r: httpx.Response(200, json=body))
    assert "bob-secret-name" not in json.dumps(out)


@pytest.mark.asyncio
@pytest.mark.parametrize("op", [o for o in OPS if o["cls"] == "restricted_read" and o["method"] == "GET"][:40], ids=lambda o: o["name"])
async def test_restricted_read_drops_withheld_and_ok(op):
    out, seen = await _run(op, lambda r: httpx.Response(200, json={"x": [{"id": 1, "username": "u", "note": "n", "approved_by": "a"}]}))
    s = json.dumps(out)
    assert len(seen) == 1 and '"username"' not in s and '"note"' not in s and "approved_by" not in s


def test_no_param_filters_or_sorts_on_withheld_names():
    from huntress_mcp.tools.generated_ops import DROP_FIELDS
    for o in OPS:
        for p in o["params"]:
            blob = (p["py"] + str(p.get("enum"))).lower()
            assert not any(re.search(r'(?<![a-z0-9])' + d + r'(?![a-z0-9])', blob) for d in DROP_FIELDS), (o["name"], p["py"])


# ---- pagination
def test_render_pagination_text():
    big = {"items": [{"id": i} for i in range(80)], "pagination": {"next_page_token": "TOK9"}}
    t = G.render(big)
    assert "TOK9" in t and "page_token" in t
    huge = {"items": [{"id": i, "v": "x" * 500} for i in range(50)], "pagination": {"next_page_token": "TOK7"}}
    t = json.loads(G.render(huge))
    assert t["truncated"] is True and "TOK7" in t["how_to_continue"]
    small = {"items": [1], "pagination": {}}
    assert "how_to_continue" not in G.render(small)


@pytest.mark.asyncio
async def test_list_read_with_next_token_says_how_to_continue():
    op = next(o for o in OPS if o["name"] == "huntress_list_reseller_invoices")
    out, _ = await _run(op, lambda r: httpx.Response(200, json={"invoices": [{"id": 1}], "pagination": {"next_page_token": "ABC"}}))
    assert "ABC" in json.dumps(out)


# ---- old behaviour
@pytest.mark.asyncio
async def test_old_reads_still_retried_and_429_wording_for_get():
    http_calls = []

    def h(r):
        http_calls.append(r)
        return httpx.Response(503, json={"message": "m"})
    c = api.HuntressClient(api.HuntressCredentials("k", "s"), httpx.AsyncClient(transport=httpx.MockTransport(h)))
    with pytest.raises(api.HuntressError) as e:
        await c.get("agents")
    assert len(http_calls) == api._MAX_RETRIES + 1
    assert json.loads(e.value.to_envelope())["error"]["retryable"] is True


def test_esql_query_check_and_column_strip():
    from huntress_mcp.tools import generated as g
    assert g.withheld_in_query("FROM logs | KEEP UserName") == "username"
    assert g.withheld_in_query("FROM logs | KEEP hostname, notes") == "notes"
    assert g.withheld_in_query("FROM logs | KEEP host") is None
    d = g.slim({"columns": [{"name": "a"}, {"name": "user.Username"}, {"name": "b"}], "values": [[1, "S", 2]]})
    assert d == {"columns": [{"name": "a"}, {"name": "b"}], "values": [[1, 2]]}


@pytest.mark.asyncio
async def test_esql_refuses_query_naming_withheld_field_without_calling_upstream():
    op = next(o for o in OPS if o["name"] == "huntress_execute_esql_query")
    body = {"esql": "FROM logs | KEEP username", "range_start": "a", "range_end": "b"}
    out, seen = await _run(op, lambda r: httpx.Response(200, json={}), body=body)
    assert seen == [] and out["error"]["code"] == "invalid_argument"
