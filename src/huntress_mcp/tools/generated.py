"""Registrar for spec-generated tools (see generated_ops.py).

Every generated tool (reads included) is shipped switched off: it carries
_meta.requiresExplicitGrant=true and is listed and run only for requests that ask for it
(explicit.py). Without a check_grant callable none is registered at all.
A write is sent once and never repeated; its tool description says what it changes. Responses are trimmed.
"""
import inspect
import json
import re
from typing import Annotated, Any, Literal
from urllib.parse import quote, unquote

import httpx
from mcp.types import ToolAnnotations
from pydantic import Field

from . import explicit
from . import generated_notes
from .generated_ops import OPS
from . import generated_ops as _gops

# optional vendor-wide extra parameter on every tool, e.g. {"name": "organization_id", "kwarg": "organization_id", "desc": "..."};
# passed to client.request(<kwarg>=value) when set.
EXTRA_PARAM = getattr(_gops, "EXTRA_PARAM", None)
# optional: response keys never returned, and whether no live account has called these tools yet
DROP_FIELDS = frozenset(k.lower() for k in getattr(_gops, "DROP_FIELDS", ()))
UNTESTED = getattr(_gops, "UNTESTED", False)

# Classes that are registered at all. The header that opens gated tools can be set by any caller (explicit.py), so it is
# no protection for tools that change data or return secrets: those stay out until something stronger decides (T-725).
SERVED = ("read",)

UNKNOWN = "Result unknown: the vendor gave no clear answer. The change may already have been carried out. Check in the vendor's portal first; do not run it again before that."

MAX_CHARS = 24000
MAX_ITEMS = 50
MAX_STR = 600
_PY = {"string": str, "integer": int, "number": float, "boolean": bool, "object": dict[str, Any]}


def error_envelope(code: str, message: str, retryable: bool = False, status: int | None = None) -> str:
    err = {"code": code, "message": message[:400], "retryable": retryable}
    if status is not None:
        err["http_status"] = status
    return json.dumps({"error": err}, ensure_ascii=False)


def _withheld_name(name: Any) -> bool:
    n = (name.get("name") if isinstance(name, dict) else name)
    n = str(n).strip("`").lower()
    return n in DROP_FIELDS or n.rsplit(".", 1)[-1] in DROP_FIELDS


def _strip_columnar(o: dict) -> dict:
    """Columnar answers ({"columns": [...], "values": [[...]]}): remove withheld columns from columns and every row by position."""
    cols = o.get("columns")
    if not isinstance(cols, list):
        return o
    keep = [i for i, c in enumerate(cols) if not _withheld_name(c)]
    if len(keep) == len(cols):
        return o
    out = dict(o)
    out["columns"] = [cols[i] for i in keep]
    for k in ("values", "rows"):
        rows = o.get(k)
        if isinstance(rows, list):
            out[k] = [[r[i] for i in keep if i < len(r)] if isinstance(r, (list, tuple)) else r for r in rows]
    return out


def withheld_in_query(text: str) -> str | None:
    """Return the first DROP_FIELDS name that appears as a word in a free-form query, else None."""
    for f in sorted(DROP_FIELDS):
        if re.search(r"(?<![A-Za-z0-9_])" + re.escape(f) + r"(?![A-Za-z0-9_])", text, re.IGNORECASE):
            return f
    return None


_ESQL_KEYS = frozenset({"esql", "page_token", "range_start", "range_end"})


def _all_strings(o: Any):
    """Yield every string (keys and values) at any depth."""
    if isinstance(o, str):
        yield o
    elif isinstance(o, dict):
        for k, v in o.items():
            yield from _all_strings(k)
            yield from _all_strings(v)
    elif isinstance(o, (list, tuple)):
        for v in o:
            yield from _all_strings(v)


def slim(o: Any, depth: int = 0) -> Any:
    """Drop DROP_FIELDS and empty values, cap long strings and lists so responses stay small."""
    if isinstance(o, dict):
        o = _strip_columnar(o)
        out = {}
        for k, v in o.items():
            if _withheld_name(k):
                continue
            v = slim(v, depth + 1)
            if v is None or v == "" or v == [] or v == {}:
                continue
            out[k] = v
        return out
    if isinstance(o, list):
        items = [slim(v, depth + 1) for v in o[:MAX_ITEMS]]
        if len(o) > MAX_ITEMS:
            items.append({"_truncated": f"{len(o) - MAX_ITEMS} more items omitted"})
        return items
    if isinstance(o, str) and len(o) > MAX_STR:
        return o[:MAX_STR] + "…"
    return o


def _deep(prefix: str, v: Any, out: dict) -> None:
    """deepObject style: {"page": {"number": 2}} -> page[number]=2 (nested dicts recurse, lists repeat as key[]=...)."""
    if isinstance(v, dict):
        for k, x in v.items():
            if x is not None:
                _deep(f"{prefix}[{k}]", x, out)
    elif isinstance(v, bool):
        out[prefix] = "true" if v else "false"
    elif isinstance(v, (list, tuple)):
        out[prefix + "[]"] = [str(x) for x in v]
    else:
        out[prefix] = v


def _next_token(data: Any) -> str | None:
    paging = data.get("pagination") if isinstance(data, dict) else None
    token = paging.get("next_page_token") if isinstance(paging, dict) else None
    return token if isinstance(token, str) and token else None


def _more_items(data: Any) -> bool:
    return isinstance(data, dict) and any(isinstance(v, list) and len(v) > MAX_ITEMS for v in data.values())


def render(data: Any) -> str:
    slimmed = slim(data)
    text = json.dumps(slimmed, ensure_ascii=False, separators=(",", ":"))
    token = _next_token(data)
    cut = len(text) > MAX_CHARS
    items_cut = _more_items(data)
    if not (cut or token or items_cut):
        return text
    how = []
    if cut or items_cut:
        how.append(f"This answer was cut to {MAX_ITEMS} items / {MAX_CHARS} characters; repeat the call with a smaller limit to see every item of a page.")
    if token:
        how.append(f"More results exist: call again with the same arguments and page_token={token}.")
    if cut:
        return json.dumps({"truncated": True, "next_page_token": token, "how_to_continue": " ".join(how), "partial": text[:MAX_CHARS]}, ensure_ascii=False)
    if isinstance(slimmed, dict):
        return json.dumps({**slimmed, "how_to_continue": " ".join(how)}, ensure_ascii=False, separators=(",", ":"))
    return text


def _ann(op):
    cls, m = op["cls"], op["method"]
    if cls in ("read", "restricted_read"):
        return ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=True)
    return ToolAnnotations(
        readOnlyHint=False,
        destructiveHint=m in ("DELETE", "PUT", "PATCH") or cls == "high_risk",
        idempotentHint=m in ("PUT", "DELETE"),
        openWorldHint=True,
    )


def _ptype(p):
    t = p["type"]
    if t == "array":
        if p.get("enum"):
            return list[Literal[tuple(p["enum"])]]
        return list[_PY.get(p["item"] or "string", str)]
    if p.get("enum") and t == "string":
        return Literal[tuple(p["enum"])]
    if p.get("enum") and t == "integer":
        return Literal[tuple(p["enum"])]
    return _PY.get(t, str)


def _build_fn(op, client_factory, check_grant, guard=None):
    gated = True  # every generated tool is off by default (lead supplement 2026-12-22 11:45), reads included
    # a change is sent once; a read may use POST (a query with a JSON body)
    is_write = op["cls"] in ("write", "high_risk") or (op["method"] != "GET" and op["cls"] not in ("read", "restricted_read"))
    sig = []
    for p in op["params"]:
        desc = p["desc"] or p["wire"]
        if p.get("enum"):
            desc = f"{desc} (one of: {', '.join(map(str, p['enum']))})"
        ann = Annotated[_ptype(p), Field(description=f"[{p['loc']}] {desc}")]
        if p["req"]:
            sig.append(inspect.Parameter(p["py"], inspect.Parameter.KEYWORD_ONLY, annotation=ann))
        else:
            sig.append(inspect.Parameter(p["py"], inspect.Parameter.KEYWORD_ONLY, default=None, annotation=ann | None))
    if EXTRA_PARAM and EXTRA_PARAM["name"] not in {p["py"] for p in op["params"]}:
        sig.append(inspect.Parameter(
            EXTRA_PARAM["name"], inspect.Parameter.KEYWORD_ONLY, default=None,
            annotation=Annotated[str, Field(description=EXTRA_PARAM["desc"])] | None))
    b = op["body"]
    if b:
        bt = {"json": dict[str, Any] | list[Any], "form": dict[str, Any], "multipart": dict[str, Any], "text": str}[b["kind"]]
        ann = Annotated[bt, Field(description=b["desc"] or "Request body")]
        if b["req"]:
            sig.append(inspect.Parameter("body", inspect.Parameter.KEYWORD_ONLY, annotation=ann))
        else:
            sig.append(inspect.Parameter("body", inspect.Parameter.KEYWORD_ONLY, default=None, annotation=ann | None))
    sig.sort(key=lambda x: x.default is not inspect.Parameter.empty)

    async def fn(**kw):
        if gated and (check_grant is None or check_grant(op["name"]) is not True):
            return error_envelope("unauthorized", "Explicit grant required")
        q = kw.get("body")
        if op["name"] == "huntress_execute_esql_query":  # free-form query: it must not name a withheld field
            if not isinstance(q, dict) or not isinstance(q.get("esql"), str) or set(q) - _ESQL_KEYS:
                return error_envelope("invalid_argument", "Body must be an object with a string 'esql' and only the keys esql, page_token, range_start, range_end.")
            hit = next((h for t in _all_strings(q) if (h := withheld_in_query(t))), None)
            if hit:
                return error_envelope("invalid_argument", f"This query names '{hit}', which is withheld by this server. Remove it and use KEEP with other fields; withheld columns are also removed from every answer.")
        client = client_factory()
        if client is None:
            return error_envelope("not_configured", "No credentials configured for this vendor.")
        if guard is not None:  # vendor guardrails (allow-lists, protected targets) run BEFORE any vendor call
            denial = await guard(op, dict(kw), client)
            if denial is not None:
                return denial
        path, query, hdrs = op["path"], {}, {}
        for p in op["params"]:
            v = kw.get(p["py"])
            if v is None or p.get("local"):  # local params steer the client/guard and are never sent on the wire
                continue
            if isinstance(v, float) and v.is_integer():  # "number" params arrive as 5.0; send 5, not 5.0
                v = int(v)
            if p["loc"] == "path":
                s = str(v)
                if p.get("ns"):  # "ID or URL-encoded path": 'group/project' and pre-encoded 'group%2Fproject' are both sent encoded exactly once
                    s = unquote(s) if "%" in s else s
                    if any(seg in ("", ".", "..") for seg in s.split("/")):
                        return error_envelope("invalid_argument", f"Invalid value for {p['wire']}")
                    path = path.replace("{" + p["wire"] + "}", quote(s, safe=""))
                    continue
                if s in ("", ".", "..") or ("/" in s and not p.get("slash")) or (p.get("slash") and any(seg in (".", "..") for seg in s.split("/"))):
                    return error_envelope("invalid_argument", f"Invalid value for {p['wire']}")
                path = path.replace("{" + p["wire"] + "}", quote(s, safe="/" if p.get("slash") else ""))
            elif p["loc"] == "header":
                hdrs[p["wire"]] = str(v)
            else:
                if isinstance(v, bool):
                    v = "true" if v else "false"
                elif isinstance(v, list):
                    v = ["true" if x is True else "false" if x is False else x for x in v]  # array of boolean -> true/false, not True/False
                    if p.get("csv"):
                        v = ",".join(str(x) for x in v)
                if isinstance(v, dict):
                    _deep(p["wire"], v, query)
                    continue
                query[p["wire"]] = v
        body = kw.get("body")
        kwargs: dict[str, Any] = {"params": query or None}
        if hdrs:
            kwargs["headers"] = hdrs
        if EXTRA_PARAM and kw.get(EXTRA_PARAM["name"]) is not None and EXTRA_PARAM["name"] not in {p["py"] for p in op["params"]}:
            kwargs[EXTRA_PARAM["kwarg"]] = kw[EXTRA_PARAM["name"]]
        if op.get("scopes"):
            kwargs["scopes"] = op["scopes"]
        if is_write and op["method"] == "GET":  # GET-typed operation that changes state: client must not retry it
            kwargs["side_effect"] = True
        if not is_write and op["method"] != "GET":  # a read sent as POST: safe to retry like a GET
            kwargs["read_only"] = True
        if guard is not None and op.get("g"):
            kwargs["op"] = op
            kwargs["args"] = dict(kw)
        if b and body is not None:
            if b["kind"] == "json":
                kwargs["json_body"] = body
                if b.get("ct") and b["ct"] != "application/json" and not b["ct"].startswith("text/json"):
                    kwargs["headers"] = {**kwargs.get("headers", {}), "Content-Type": b["ct"]}  # e.g. application/json-patch+json
            elif b["kind"] == "form":
                kwargs["form_body"] = body
            elif b["kind"] == "multipart":
                kwargs["multipart_body"] = body
            else:
                kwargs.update(content=body, content_type=b["ct"])
        try:
            data = await client.request(op["method"], path, **kwargs)
        except httpx.HTTPError:
            return error_envelope("upstream_error", UNKNOWN if is_write else "Network error calling the vendor API.", not is_write)
        except Exception as exc:  # vendor client errors carry status_code
            st = getattr(exc, "status_code", None)
            if st is None:  # network error / timeout / any client failure without an HTTP status: envelope, never a bare ToolError
                return error_envelope("upstream_error", UNKNOWN if is_write else "Network error calling the vendor API.", not is_write)
            code = {400: "invalid_argument", 401: "unauthorized", 403: "unauthorized", 404: "not_found",
                    409: "conflict", 422: "invalid_argument", 429: "rate_limited"}.get(st, "upstream_error")
            if getattr(exc, "_code", None) and callable(getattr(exc, "to_envelope", None)):
                return exc.to_envelope()  # vendor error with an explicit, actionable code (e.g. delegation not configured)
            if is_write and getattr(exc, "write", False) and callable(getattr(exc, "to_envelope", None)):
                env = json.loads(exc.to_envelope())  # the client already worded it: refused (real reason), not sent, rate limited, or result unknown
                if st:
                    env["error"]["http_status"] = st
                return json.dumps(env, ensure_ascii=False)
            msg = str(exc)
            refused = 400 <= st < 500 and st != 408
            if is_write and not refused and st != 429:
                msg = UNKNOWN
            again = st == 429 or ((not is_write) and (st == 0 or st >= 500))
            if st == 429 and is_write:
                msg = "Rate limited (HTTP 429). The change was NOT carried out. Wait a little, then send it again."
            return error_envelope(code, msg, again, st)
        if data is None:
            return json.dumps({"ok": True}) if is_write else json.dumps({"empty": True, "note": "The vendor answered without any content."})
        return render(data)

    fn.__signature__ = inspect.Signature(sig, return_annotation=str)
    fn.__annotations__ = {q.name: q.annotation for q in sig} | {"return": str}  # fastmcp>=2 reads annotations, not __signature__
    fn.__name__ = op["name"]
    fn.__doc__ = op["summary"] or op["name"]
    return fn


def _add_tool(mcp, fn, **kw):
    """mcp<2 FastMCP.add_tool(fn, **kw); standalone fastmcp>=2 needs a Tool object."""
    if "name" in inspect.signature(mcp.add_tool).parameters:  # mcp.server.fastmcp; fastmcp 2.x also has _tool_manager but takes a Tool
        mcp.add_tool(fn, **kw)
    else:
        from fastmcp.tools import Tool
        mcp.add_tool(Tool.from_function(fn, **kw))


def register(mcp, client_factory, *, check_grant=None, existing=(), guard=None, served=SERVED):
    for op in OPS:
        if op["name"] in existing:
            continue
        if op["cls"] not in served:
            continue
        if check_grant is None:
            continue  # all generated tools (reads too) are only registered behind the grant gate
        if op.get("g") and guard is None:
            continue  # guarded ops are never exposed without their guardrail hook (fail closed)
        gated = True
        meta = {"category": "generated", "tags": ["generated", op["cls"]], "requiresExplicitGrant": gated}
        note = {"read": "", "restricted_read": " [sensitive data]", "write": " [changes data]",
                "high_risk": " [high risk: changes or removes data]"}[op["cls"]]
        if op["name"] in generated_notes.EFFECTS:
            note += " " + generated_notes.EFFECTS[op["name"]]
        if UNTESTED:
            note += " [not yet tested with a live account]"
        _add_tool(
            mcp,
            _build_fn(op, client_factory, check_grant, guard),
            name=op["name"],
            description=(op["summary"] or op["name"]) + f" ({op['method']} {op['path']})" + note,
            annotations=_ann(op),
            meta=meta,
        )
    if check_grant is not None:
        explicit.install(mcp, [op["name"] for op in OPS if op["name"] not in existing and op["cls"] in served])
