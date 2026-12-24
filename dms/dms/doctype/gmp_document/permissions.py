# Copyright (c) 2026, ErenAydin - GMP DMS Module
# License: MIT
"""Who may see and edit a GMP Document (wired in hooks.py).

Members read the approved, active documents of their own department(s) and any
document that names them; the unrestricted roles see everything.
get_permission_query_conditions() filters lists, reports and search;
has_permission() gates a single document and the download endpoints. Queries that
bypass both (frappe.get_all) must apply _visibility_scope() themselves."""

import frappe
from frappe.utils import cint

from .states import _PARTICIPANT_FIELDS, _STATE_WRITE_ACTOR, UNRESTRICTED_ROLES, WF_DRAFT


def _can_author(user):
    """True when the workflow lets ``user`` act on a draft (a transition out
    of Draft is given to one of their roles). Read from the site's workflow —
    which the site owns — rather than from a fixed role name."""
    if user == "Administrator":
        return True
    from frappe.model.workflow import get_workflow_name

    workflow = get_workflow_name("GMP Document")
    if not workflow:
        return True  # no workflow: role permissions alone decide
    return bool(
        frappe.get_all(
            "Workflow Transition",
            filters={
                "parent": workflow,
                "state": WF_DRAFT,
                "allowed": ["in", frappe.get_roles(user)],
            },
            limit=1,
        )
    )


def _user_departments(user):
    """Departments the user belongs to, resolved via their Employee record(s)
    (Employee.user_id == user). A user with no Employee link has none. Only
    Active records count: after a transfer or rehire the old record (Left) may
    still carry the user id, and must not keep the old department's documents
    visible.

    Memoised per request (frappe.flags is request-local) because has_permission
    can fire several times per document per request — without this each call
    would issue a fresh Employee query."""
    if not user or user == "Guest":
        return []
    memo = frappe.flags.setdefault("dms_user_departments", {})
    if user not in memo:
        memo[user] = [
            d
            for d in frappe.get_all(
                "Employee", filters={"user_id": user, "status": "Active"}, pluck="department"
            )
            if d
        ]
    return memo[user]


def _is_unrestricted(user):
    """True for the module-owner / workflow / super-admin roles that see and
    operate on every document regardless of department or creator."""
    return user == "Administrator" or bool(
        UNRESTRICTED_ROLES & set(frappe.get_roles(user))
    )


def _visibility_scope(user=None):
    """Return (allowed_departments, active_only) for the calling user.

    allowed_departments is None for unrestricted users (no department filter);
    otherwise the set of departments they may see. active_only is True for
    restricted users, who only ever see approved, active documents."""
    user = user or frappe.session.user
    if _is_unrestricted(user):
        return None, False
    return set(_user_departments(user)), True


def get_permission_query_conditions(user=None):
    """SQL visibility filter for GMP Document lists, reports and search.

    Empty string = no restriction (unrestricted roles). Restricted users get
    their department's approved/active documents OR any document naming them
    as a workflow participant (including the delegated QA review queue)."""
    user = user or frappe.session.user
    if _is_unrestricted(user):
        return ""

    conditions = []
    depts = _user_departments(user)
    if depts:
        dept_in = ", ".join(frappe.db.escape(d) for d in depts)
        conditions.append(
            "(`tabGMP Document`.department in ({0}) "
            "and `tabGMP Document`.is_active = 1 "
            "and `tabGMP Document`.docstatus = 1)".format(dept_in)
        )

    u = frappe.db.escape(user)
    for fieldname in _PARTICIPANT_FIELDS:
        conditions.append("`tabGMP Document`.{0} = {1}".format(fieldname, u))
    conditions.append(
        "exists (select 1 from `tabGMP QA Review` qr "
        "where qr.parenttype = 'GMP Document' "
        "and qr.parent = `tabGMP Document`.name "
        "and qr.reviewer = {0})".format(u)
    )

    return "(" + " or ".join(conditions) + ")"


def _may_write(doc, user):
    """Write gate for a named participant of a saved draft.

    Judged on the STORED row, never the in-memory document: apply_workflow
    sets the next state before it saves, and Frappe checks write permission
    inside that save — so the in-memory state names the NEXT stage's actor,
    and a plain REST save carries whatever actor fields the client sent.

    A save that changes the state is a workflow transition; whether this user
    may make it is decided by the Workflow engine (validate_workflow checks
    the transition's role and condition), so it is allowed here. That keeps
    actions offered to someone other than the waiting actor — the preparer's
    Cancel Revision, or a transition a site adds to its own workflow —
    working. Any other save is an edit, and only the waiting actor may edit."""
    stored = frappe.db.get_value(
        doc.doctype, doc.name, ["workflow_status", *_PARTICIPANT_FIELDS], as_dict=True
    )
    if not stored:
        return False
    if doc.get("workflow_status") != stored.workflow_status:
        return user in tuple(stored.get(f) for f in _PARTICIPANT_FIELDS)
    actor_field = _STATE_WRITE_ACTOR.get(stored.workflow_status)
    return bool(actor_field and stored.get(actor_field) == user)


def _in_qa_queue(doc, user):
    if doc.get("qa_reviews") is not None:
        return any(r.reviewer == user for r in doc.qa_reviews)
    return bool(
        doc.get("name")
        and frappe.db.exists(
            "GMP QA Review",
            {"parenttype": "GMP Document", "parent": doc.get("name"), "reviewer": user},
        )
    )


def has_permission(doc, ptype="read", user=None):
    """Per-document gate mirroring get_permission_query_conditions().

    Returning False denies; True/None defers to the role permission.
    Unrestricted roles always pass. A workflow participant may always read
    (and print) the document; on a draft, write is granted to the participant
    the stored state is waiting on, and to a participant making a workflow
    transition (see _may_write). A plain member may read an approved, active
    document of their department.
    Everything else is denied here (role perms already withhold
    create/delete/etc. — this is defence in depth)."""
    if doc is None:
        return None  # doctype-level check; leave to role perms + query conditions

    user = user or frappe.session.user
    if _is_unrestricted(user):
        return True

    if getattr(doc, "is_new", None) and doc.is_new():
        # Creation is governed by role perms (DMS Initiator). True, not None:
        # Frappe reads any falsy hook result as a denial, and a hook can only
        # deny — it never grants a permission the role does not have.
        return True

    read_like = ptype in ("read", "print")
    named = user in tuple(doc.get(f) for f in _PARTICIPANT_FIELDS)
    if named:
        if read_like:
            return True
        if ptype != "write" or cint(doc.get("docstatus")) != 0:
            return False
        return _may_write(doc, user)

    if _in_qa_queue(doc, user):
        return read_like

    in_scope = (
        cint(doc.get("is_active"))
        and cint(doc.get("docstatus")) == 1
        and doc.get("department") in _user_departments(user)
    )
    return bool(read_like and in_scope)


def _participants(doc):
    return {doc.get(f) for f in _PARTICIPANT_FIELDS if doc.get(f)}
