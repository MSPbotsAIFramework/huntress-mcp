# Copyright 2026 MSPbots.ai
# SPDX-License-Identifier: Apache-2.0
"""Generated tools are shipped switched off: listed and run only for requests that carry the explicit header.

Everything is served over HTTP in-process; httpx.AsyncClient.send is patched so nothing reaches Huntress.
"""
import json

import httpx
import pytest
from starlette.testclient import TestClient

from huntress_mcp.__main__ import build_http_app
from huntress_mcp.server import create_mcp_server
from huntress_mcp.tools import explicit
from huntress_mcp.tools.generated_ops import OPS

OPEN = {explicit.HEADER: "1"}
CREDS = {"X-Huntress-Api-Key": "k", "X-Huntress-Api-Secret": "s"}
NEW_READS = {op["name"] for op in OPS}


@pytest.fixture
def rpc(monkeypatch):
    sent = []

    async def send(client, request, **kw):
        sent.append(request)
        return httpx.Response(200, json={"organizations": [], "pagination": {}}, request=request)

    monkeypatch.setattr(httpx.AsyncClient, "send", send)

    def make(check_grant):
        app = build_http_app(create_mcp_server(check_grant=check_grant))
        client = TestClient(app)

        def call(method, params=None, headers=None):
            r = client.post(
                "/mcp",
                json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
                headers={"Accept": "application/json, text/event-stream", **CREDS, **(headers or {})},
            )
            assert r.status_code == 200, r.text
            if r.headers["content-type"].startswith("text/event-stream"):
                data = next(line[5:] for line in r.text.splitlines() if line.startswith("data:"))
                return json.loads(data)["result"]
            return r.json()["result"]

        call.sent = sent
        call.client = client
        return call

    client_call = make(explicit.opened)
    with client_call.client:
        client_call.original = make(None)  # the server as it was before generated tools: no check_grant
        with client_call.original.client:
            yield client_call


def tools(result):
    return {t["name"]: t for t in result["tools"]}


def test_list_without_the_header_is_unchanged(rpc):
    before = tools(rpc.original("tools/list"))
    assert not NEW_READS & set(before)
    assert tools(rpc("tools/list")) == before


def test_list_with_the_header_adds_marked_reads(rpc):
    before = tools(rpc("tools/list"))
    after = tools(rpc("tools/list", headers=OPEN))
    new = set(after) - set(before)
    assert new == NEW_READS and new
    assert all(after[n]["_meta"][explicit.MARK] is True for n in new)
    assert {n: after[n] for n in before} == before
    assert set(tools(rpc("tools/list"))) == set(before)


def test_a_new_tool_is_refused_without_the_header(rpc):
    name = "huntress_list_agents"
    assert name in NEW_READS
    refused = rpc("tools/call", {"name": name, "arguments": {}})
    assert refused["isError"] and "Unknown tool" in refused["content"][0]["text"]
    assert not rpc.sent
    ok = rpc("tools/call", {"name": name, "arguments": {}}, OPEN)
    assert not ok.get("isError")
    assert len(rpc.sent) == 1


@pytest.mark.parametrize("cls", ["read", "write", "high_risk", "restricted_read"])
def test_every_class_needs_the_header(rpc, cls):
    names = [op["name"] for op in OPS if op["cls"] == cls]
    assert names
    assert not set(names) & set(tools(rpc("tools/list")))
    assert set(names) <= set(tools(rpc("tools/list", headers=OPEN)))
    for name in names:
        refused = rpc("tools/call", {"name": name, "arguments": {}})
        assert refused["isError"] and "Unknown tool" in refused["content"][0]["text"]
    assert not rpc.sent
