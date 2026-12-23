# Copyright 2026 MSPbots.ai
# SPDX-License-Identifier: Apache-2.0
"""What the review of the generated reads decided: how many are served, which response keys never leave, what is marked untested."""
import json

from huntress_mcp.tools import explicit, generated
from huntress_mcp.tools.generated_ops import OPS

READS = list(OPS)


def test_number_of_generated_tools():
    assert len(READS) == 100


def test_dropped_keys_never_leave_at_any_depth(monkeypatch):
    monkeypatch.setattr(generated, "DROP_FIELDS", generated.DROP_FIELDS | {"weblink"})
    for key in sorted(generated.DROP_FIELDS):
        for name in (key, key.upper()):
            out = generated.render({"rows": [{"id": 1, name: "SECRET", "in": {name: {"x": "SECRET"}}}], name: "SECRET"})
            assert json.loads(out) == {"rows": [{"id": 1}]}


def test_untested_tools_say_so():
    from mcp.server.fastmcp import FastMCP

    mcp = FastMCP("t")
    generated.register(mcp, lambda: None, check_grant=explicit.opened)
    tools = mcp._tool_manager.list_tools()
    assert len(tools) == len(READS)
    assert all(("not yet tested with a live account" in t.description) is generated.UNTESTED for t in tools)


def test_billing_contacts_and_people_are_dropped():
    assert {"billing_address", "shipping_address", "privacy_contact_email", "billing_status", "approved_by", "created_by", "username", "note"} <= generated.DROP_FIELDS


def test_organization_key_is_never_returned_by_a_generated_tool():
    body = {"organizations": [{"id": 1, "name": "o", "key": "SECRETKEY", "organization_key": "SECRETKEY"}], "x": {"`key`": "SECRETKEY"}}
    assert "SECRETKEY" not in generated.render(body)
