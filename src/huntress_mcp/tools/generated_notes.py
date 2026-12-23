"""What each generated write, delete and restricted-read tool changes or returns, and whether it can be undone.

Appended to the tool description by generated.py. Written against the vendor's public API documentation.
"""
import re
from typing import Any

from . import generated_ops as _ops

_ASYNC = "Carried out asynchronously by Huntress."
_ID = "The answer holds the record; keep its id."

EFFECTS = {
    # ---- reseller billing
    "huntress_create_reseller_subscription": "Changes: creates a new subscription (default terms and pricing only) for a managed account, which starts billing. Not undoable through this API; ask Huntress support. " + _ID,
    "huntress_update_reseller_subscription": "Changes: approved subscription -> billing_interval, purchase_order; active subscription -> auto_renew only (the minimum cannot change here). Undo: send the old values again.",
    "huntress_upgrade_reseller_subscription": "Changes: replaces the active subscription with a NEW one with a higher minimum or tier (now, or at renewal if on_renewal=true). Not undoable through this API; ask Huntress support.",
    # ---- accounts
    "huntress_create_account": "Changes: creates a new Huntress account under your reseller and invites its admin by email; trials may start. Account cannot be deleted here except with huntress_permanently_disable_an_account. " + _ID,
    "huntress_update_account": "Changes: name, subdomain, phone number, support type, billing and shipping address of one account (only the fields you send). Undo: send the old values.",
    "huntress_permanently_disable_an_account": "Changes: disables the account now and DELETES it after 10 days; all its agents are uninstalled. NOT recoverable through this API; only Huntress support can stop it, if asked quickly.",
    # ---- agents
    "huntress_update_agent": "Changes: replaces ALL tags of the agent with the list you send (not a merge) and/or switches EDR tamper protection on or off. Undo: send the old tags or setting. Needs a user-based API key.",
    "huntress_account_update_agent": "Changes: replaces ALL tags of the agent with the list you send (not a merge) and/or switches EDR tamper protection on or off. Undo: send the old tags or setting. Needs a user-based API key.",
    "huntress_uninstall_agent": "Changes: removes the agent from your account at once and tells the host to uninstall Huntress at its next check-in; the host is then unprotected. NOT recoverable: the agent must be installed again and gets a new id. " + _ASYNC,
    "huntress_account_uninstall_agent": "Changes: removes the agent from your account at once and tells the host to uninstall Huntress at its next check-in; the host is then unprotected. NOT recoverable: the agent must be installed again and gets a new id. " + _ASYNC,
    "huntress_isolate_agent": "Changes: cuts the host off from the network (Huntress stays reachable); users on it lose connectivity. Undo: huntress_release_agent_isolation. " + _ASYNC,
    "huntress_account_isolate_agent": "Changes: cuts the host off from the network (Huntress stays reachable); users on it lose connectivity. Undo: huntress_account_release_agent_isolation. " + _ASYNC,
    "huntress_release_agent_isolation": "Changes: ends the host's network isolation (this DELETE removes the isolation, not the agent). Undo: isolate the agent again. " + _ASYNC,
    "huntress_account_release_agent_isolation": "Changes: ends the host's network isolation (this DELETE removes the isolation, not the agent). Undo: isolate the agent again. " + _ASYNC,
    # ---- exclusions
    "huntress_create_an_exclusion": "Changes: switches a Huntress protection (e.g. active remediation, host isolation, tamper protection) OFF for an organization, agents or identities, lowering security there. Undo: huntress_delete_an_exclusion with the exclusion id. " + _ID,
    "huntress_account_create_an_exclusion": "Changes: switches a Huntress protection (e.g. active remediation, host isolation, tamper protection) OFF for an organization, agents or identities, lowering security there. Undo: huntress_account_delete_an_exclusion with the exclusion id. " + _ID,
    "huntress_delete_an_exclusion": "Deletes the exclusion, so the protection applies again. Recoverable only by creating a new exclusion (new id).",
    "huntress_account_delete_an_exclusion": "Deletes the exclusion, so the protection applies again. Recoverable only by creating a new exclusion (new id).",
    # ---- incidents
    "huntress_account_create_an_incident_report_resolution": "Changes: marks the incident report resolved (all remediations must be approved first); assisted remediations may still run. Not reversible through this API.",
    "huntress_account_create_an_incident_report_comment": "Changes: adds a comment visible to everyone who can see the report; emails the people who get incident notifications. The SOC is NOT told. A comment cannot be edited or deleted through this API.",
    "huntress_create_an_incident_report_comment": "Changes: adds a comment visible to everyone who can see the report; emails the people who get incident notifications. The SOC is NOT told. A comment cannot be edited or deleted through this API.",
    "huntress_account_set_remediation_completion": "Changes: records a MANUAL remediation as done (completed=true) or not done (false); does not approve it. Completing the last open one may resolve the report. Undo: send the opposite value.",
    "huntress_set_remediation_completion": "Changes: records a MANUAL remediation as done (completed=true) or not done (false); does not approve it. Completing the last open one may resolve the report. Undo: send the opposite value.",
    "huntress_account_bulk_approve_remediations": "Changes: approves ALL unapproved remediations of the report; assisted ones start running on the hosts at once. NOT undoable. manual_completion_remediation_ids lists the ones you will do yourself.",
    "huntress_account_bulk_reject_remediations": "Changes: rejects ALL unapproved remediations and sends the report back to the Huntress SOC with your comment and contact details. Not undoable through this API.",
    "huntress_create_an_escalation_resolution": "Changes: resolves the escalation; for unwanted-access escalations also creates access rules and, with revoke_and_disable_identities=true and determination=unauthorized, revokes sessions and disables the identities. Not undoable through this API.",
    # ---- memberships
    "huntress_account_create_a_membership": "Changes: invites a user (by email) into the account, or into one organization if organization_id is set, with the given permission level. Undo: huntress_account_delete_membership (the invited email may already have been sent). " + _ID,
    "huntress_account_update_a_users_membership": "Changes: sets the permission level of one membership (can raise it to Admin). Undo: send the old level.",
    "huntress_account_delete_membership": "Deletes the membership: the user loses access to this account or organization; the user record itself stays. Recoverable only by inviting the user again.",
    # ---- organizations
    "huntress_account_create_an_organization": "Changes: creates an organization; its key is what agents register with. Undo: huntress_account_delete_an_organization. " + _ID,
    "huntress_account_update_an_organization": "Changes: name, key and report recipients of one organization (only fields you send; report_recipients is replaced). Changing the key breaks deployments that use the old key. Undo: send the old values.",
    "huntress_account_delete_an_organization": "Deletes the organization and its configuration across Huntress, including Managed SAT. NOT recoverable through this API. revoke_key=true also revokes the key, so GPOs, scripts and RMM templates that use it stop registering agents. " + _ASYNC,
    # ---- unwanted access
    "huntress_create_an_unwanted_access_rule": "Changes: creates unwanted-access rules (one per value in a comma-separated list) for the account, an organization or an identity; an 'unauthorized' or catchall rule alerts on or blocks matching logins. Undo: huntress_delete_unwanted_access_rule with each rule id. " + _ID,
    "huntress_update_an_unwanted_access_rule": "Changes: starts_at, expires_at and notes of one rule only (category, value, scope and type cannot change). Empty string or null clears a field. Undo: send the old values.",
    "huntress_delete_unwanted_access_rule": "Deletes the rule; matching logins are no longer flagged. Recoverable only by creating a new rule (new id).",
    # ---- restricted reads: what makes them sensitive
    "huntress_execute_esql_query": "Reads SIEM log records (POST only so the query fits in the body; nothing is changed). Logs can hold usernames, hosts, IPs and command lines. The query must begin with FROM logs; at most 200 rows per page; pass next_page_token as page_token with the same range_start and range_end.",
    "huntress_list_identities": "Returns identity-provider users with names, emails and risk data (people's data).",
    "huntress_get_identity": "Returns one identity-provider user with name, email and risk data (people's data).",
    "huntress_account_list_memberships": "Returns portal users with names and emails (people's data).",
    "huntress_account_get_membership": "Returns one portal user with name and email (people's data).",
    "huntress_list_memberships": "Returns portal users with names and emails (people's data).",
    "huntress_account_list_incident_report_comments": "Returns comments (the author's name is withheld).",
    "huntress_list_incident_report_comments": "Returns comments (the author's name is withheld).",
    "huntress_account_list_pdf_reports": "Returns report records with download links for the PDF (links are not secrets but give access to the report).",
    "huntress_account_get_pdf_report": "Returns a report record with a download link for the PDF.",
    "huntress_list_pdf_reports": "Returns report records with download links for the PDF.",
    "huntress_get_pdf_report": "Returns a report record with a download link for the PDF.",
}

for _n in ("huntress_list_organizations", "huntress_account_list_organizations", "huntress_account_get_organization"):
    EFFECTS[_n] = "Returns organizations with report recipient emails and tags (people's data)."
for _n in ("huntress_list_summary_reports", "huntress_account_list_summary_reports", "huntress_account_get_summary_report"):
    EFFECTS[_n] = "Returns summary reports with the analyst's name and incident details (notes are withheld) about hosts and users."
for _n in ("huntress_list_signals", "huntress_account_list_signals", "huntress_account_get_signal"):
    EFFECTS[_n] = "Returns signals with free-form details about entities, hosts and users (may name people)."
for _n in ("huntress_list_reseller_invoices", "huntress_get_reseller_invoice", "huntress_list_account_usage_line_items",
           "huntress_list_organization_usage_line_items", "huntress_account_list_account_invoices",
           "huntress_account_get_account_invoice", "huntress_list_account_invoices"):
    EFFECTS[_n] = "Returns billing data (amounts, usage, receipt links)."
for _n in ("huntress_list_reseller_subscriptions", "huntress_get_reseller_subscription", "huntress_list_trials", "huntress_get_trial"):
    EFFECTS[_n] = "Returns subscription or trial terms (commitments, renewal dates)."


# ---- guard for the free-form SIEM query: it must not name a withheld field
_ESQL_KEYS = frozenset({"esql", "page_token", "range_start", "range_end"})
_DROP = frozenset(k.lower() for k in getattr(_ops, "DROP_FIELDS", ()))


def withheld_in_query(text: str) -> str | None:
    """Return the first withheld field name that appears as a word in a free-form query, else None."""
    for f in sorted(_DROP):
        if re.search(r"(?<![A-Za-z0-9_])" + re.escape(f) + r"(?![A-Za-z0-9_])", text, re.IGNORECASE):
            return f
    return None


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


async def esql_guard(op, kw, client):
    from .generated import error_envelope  # late: generated imports this module
    if op["name"] != "huntress_execute_esql_query":
        return None
    q = kw.get("body")
    if not isinstance(q, dict) or not isinstance(q.get("esql"), str) or set(q) - _ESQL_KEYS:
        return error_envelope("invalid_argument", "Body must be an object with a string 'esql' and only the keys esql, page_token, range_start, range_end.")
    hit = next((h for t in _all_strings(q) if (h := withheld_in_query(t))), None)
    if hit:
        return error_envelope("invalid_argument", f"This query names '{hit}', which is withheld by this server. Remove it and use KEEP with other fields; withheld columns are also removed from every answer.")
    return None


GUARD = esql_guard


# ---- paging: Huntress pages with an opaque page_token
def _next_token(data: Any) -> str | None:
    paging = data.get("pagination") if isinstance(data, dict) else None
    token = paging.get("next_page_token") if isinstance(paging, dict) else None
    return token if isinstance(token, str) and token else None


def shape(op, kw, data) -> str | None:
    import json
    from . import generated as g
    params = frozenset(p["py"] for p in op["params"])
    if op["name"] == "huntress_execute_esql_query":
        hint = "add LIMIT 50 to the query to see every row of a page"
    else:
        hint = "repeat the call with a smaller limit to see every item of a page" if "limit" in params else "narrow the query to see every item"
    text = json.dumps(g.slim(data, hint=hint), ensure_ascii=False, separators=(",", ":"))
    token = _next_token(data)
    cut = len(text) > g.MAX_CHARS
    items_cut = isinstance(data, dict) and any(isinstance(v, list) and len(v) > g.MAX_ITEMS for v in data.values())
    if not (cut or token or items_cut):
        return text
    how = []
    if cut or items_cut:
        how.append(f"This answer was cut to {g.MAX_ITEMS} items / {g.MAX_CHARS} characters; {hint}.")
    if token:
        skipped = " Rows cut from this answer are NOT in the next page; get them first with a smaller limit." if (cut or items_cut) else ""
        how.append(f"More results exist: call again with the same arguments and page_token={token}.{skipped}")
    if cut:
        return json.dumps({"truncated": True, "next_page_token": token, "how_to_continue": " ".join(how), "partial": text[:g.MAX_CHARS]}, ensure_ascii=False)
    slimmed = json.loads(text)
    if isinstance(slimmed, dict):
        return json.dumps({**slimmed, "how_to_continue": " ".join(how)}, ensure_ascii=False, separators=(",", ":"))
    return text


SHAPE = shape
