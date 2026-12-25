# Copyright (c) 2026, ErenAydin - GMP DMS Module
# License: MIT
"""Data for the Document Center page (dms/public/js/dms_center).

The page adds no rules of its own. Lists go through frappe.get_list, so they show
what the GMP Document list would show the same user; saving goes through the
controller with the caller's permissions; approvals go through Frappe's Workflow
engine and the same endpoints the form uses."""

import frappe
from frappe import _
from frappe.model.workflow import apply_workflow, get_transitions, get_workflow_name
from frappe.utils import add_days, cint, cstr, get_datetime, today

from dms import manual
from dms.dms import storage
from dms.dms.doctype.gmp_document.hierarchy import RETIRED_STATES, document_family
from dms.dms.doctype.gmp_document.permissions import (
    _can_author,
    _in_qa_queue,
    _is_unrestricted,
    _participants,
)
from dms.dms.doctype.gmp_document.signatures import _signature_issue
from dms.dms.doctype.gmp_document.states import (
    WF_APPROVED,
    WF_DRAFT,
    WF_OBSOLETE,
    WF_PENDING_QA_SUPERVISOR,
    WF_PENDING_SUPERVISOR,
    WF_QA_IN_PROGRESS,
    WF_REVISION,
    WF_REVISION_CANCELLED,
    _full_names,
)
from dms.dms.doctype.gmp_document.workflow import resolve_approval_route, set_return_reason

DOCTYPE = "GMP Document"
PAGE_LENGTH = 20
TREE_PAGE_LENGTH = 50
REVIEW_NOTICE_DAYS = 60

ROW_FIELDS = [
    "name",
    "document_name_en",
    "document_name_fa",
    "document_type",
    "department",
    "docstatus",
    "is_active",
    "workflow_status",
    "version_number",
    "effective_date",
    "expiry_date",
    "next_revision_date",
    "pending_with",
    "pending_with_name",
    "pending_since",
    "parent_gmp_document",
    "revision_of",
    "modified",
]

# What the wizard may write. Everything else belongs to the controller or to the
# full form.
EDITABLE_FIELDS = (
    "document_name_en",
    "document_name_fa",
    "document_owner",
    "gmp_impact",
    "validity_period",
    "requires_training",
    "set_effective_date",
    "effective_date",
    "word_template",
    "attachment_file",
    "parent_gmp_document",
    "reason_for_change",
)
# Part of the document ID, so fixed once the document exists.
IDENTITY_FIELDS = ("document_type", "department")

STATUS_FILTERS = {
    "effective": {"docstatus": 1, "is_active": 1},
    "in_review": {
        "docstatus": 0,
        "workflow_status": ["not in", (WF_DRAFT, WF_REVISION, WF_REVISION_CANCELLED)],
    },
    "draft": {"docstatus": 0, "workflow_status": ["in", (WF_DRAFT, WF_REVISION)]},
    "scheduled": {"docstatus": 1, "is_active": 0, "workflow_status": WF_APPROVED},
    "retired": {"workflow_status": ["in", RETIRED_STATES]},
    # What another document may still be linked to.
    "in_use": {"docstatus": ["!=", 2], "workflow_status": ["not in", RETIRED_STATES]},
}


def _status(row):
    """One word for where a document is in its life."""
    if cint(row.docstatus) == 2 or row.workflow_status == WF_OBSOLETE:
        return "obsolete"
    if row.workflow_status == WF_REVISION_CANCELLED:
        return "cancelled"
    if cint(row.docstatus) == 1:
        return "effective" if cint(row.is_active) else "scheduled"
    if row.workflow_status == WF_REVISION:
        return "returned"
    return "draft" if row.workflow_status == WF_DRAFT else "in_review"


def _rows(filters=None, **kwargs):
    kwargs.setdefault("limit_page_length", PAGE_LENGTH)
    rows = frappe.get_list(DOCTYPE, filters=filters, fields=ROW_FIELDS, **kwargs)
    for row in rows:
        row.status = _status(row)
    return rows


def _require_read():
    frappe.has_permission(DOCTYPE, "read", throw=True)


def _can_create():
    return bool(frappe.has_permission(DOCTYPE, "create")) and _can_author(frappe.session.user)


# ---------------------------------------------------------------------- #
#  Reading                                                               #
# ---------------------------------------------------------------------- #


@frappe.whitelist()
def get_home():
    """What waits for the user, what they have under way, what is due for review."""
    _require_read()
    user = frappe.session.user
    soon = add_days(today(), REVIEW_NOTICE_DAYS)
    due = {"docstatus": 1, "is_active": 1, "next_revision_date": ["<=", soon]}

    statuses = frappe.get_list(
        DOCTYPE,
        fields=["docstatus", "is_active", "workflow_status", "pending_with", "next_revision_date"],
        limit_page_length=0,
    )
    counts = dict.fromkeys(("waiting", "effective", "in_review", "draft", "scheduled", "due"), 0)
    limit = get_datetime(soon).date()
    for row in statuses:
        status = _status(row)
        status = "draft" if status == "returned" else status
        if status in counts:
            counts[status] += 1
        if not cint(row.docstatus) and row.pending_with == user:
            counts["waiting"] += 1
        if status == "effective" and row.next_revision_date and row.next_revision_date <= limit:
            counts["due"] += 1

    return {
        "can_create": _can_create(),
        "counts": counts,
        "waiting": _rows(
            {"docstatus": 0, "pending_with": user}, order_by="pending_since asc", limit_page_length=50
        ),
        "in_progress": _rows(
            {
                "docstatus": 0,
                "prepared_by": user,
                "pending_with": ["!=", user],
                "workflow_status": ["!=", WF_REVISION_CANCELLED],
            },
            order_by="modified desc",
        ),
        "due": _rows(due, order_by="next_revision_date asc", limit_page_length=8),
    }


@frappe.whitelist()
def search_documents(text=None, status=None, document_type=None, department=None, start=0):
    _require_read()
    filters = {}
    if status == "waiting":
        filters.update({"docstatus": 0, "pending_with": frappe.session.user})
    elif status == "due":
        filters.update(STATUS_FILTERS["effective"])
        filters["next_revision_date"] = ["<=", add_days(today(), REVIEW_NOTICE_DAYS)]
    elif status:
        if status not in STATUS_FILTERS:
            frappe.throw(_("Unknown status filter: {0}").format(status))
        filters.update(STATUS_FILTERS[status])
    if document_type:
        filters["document_type"] = document_type
    if department:
        filters["department"] = department

    or_filters = None
    text = cstr(text).strip()
    if text:
        pattern = "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        or_filters = {
            field: ["like", pattern] for field in ("name", "document_name_en", "document_name_fa")
        }

    rows = _rows(
        filters,
        or_filters=or_filters,
        order_by="modified desc",
        limit_start=max(cint(start), 0),
        limit_page_length=PAGE_LENGTH + 1,
    )
    return {"rows": rows[:PAGE_LENGTH], "has_more": len(rows) > PAGE_LENGTH}


@frappe.whitelist()
def get_manual():
    """The illustrated user manual, for the Help tab."""
    return {
        "pages": [
            {"slug": page.slug, "title": page.title, "html": frappe.utils.md_to_html(page.content)}
            for page in manual.get_pages()
        ],
        "wiki": manual.get_wiki_url(),
    }


@frappe.whitelist()
def get_structure(parent=None, start=0):
    """One level of the parent/child structure of the documents in use.

    A document whose parent the user may not see, or that is no longer in use,
    is shown at the top level rather than hidden."""
    _require_read()
    live = frappe.get_list(
        DOCTYPE,
        filters=STATUS_FILTERS["in_use"],
        fields=["name", "parent_gmp_document"],
        order_by="name asc",
        limit_page_length=0,
    )
    visible = {row.name for row in live}
    children = {}
    for row in live:
        key = row.parent_gmp_document if row.parent_gmp_document in visible else None
        children.setdefault(key, []).append(row.name)

    level = children.get(parent or None, [])
    # Documents that group others first; sorted() keeps the order by name.
    level = sorted(level, key=lambda name: name not in children)
    start = max(cint(start), 0)
    names = level[start : start + TREE_PAGE_LENGTH]
    details = {row.name: row for row in _rows({"name": ["in", names]}, limit_page_length=0)} if names else {}
    rows = [details[name] for name in names if name in details]
    for row in rows:
        row.child_count = len(children.get(row.name, ()))
    return {"rows": rows, "has_more": len(level) > start + TREE_PAGE_LENGTH, "total": len(live)}


@frappe.whitelist()
def get_document(name):
    """Everything the document view shows, and what this user may do with it."""
    doc = frappe.get_doc(DOCTYPE, name)
    doc.check_permission("read")
    user = frappe.session.user
    unrestricted = _is_unrestricted(user)

    data = {field: doc.get(field) for field in (*ROW_FIELDS, *EDITABLE_FIELDS, "prepared_by", "publish_date")}
    data["status"] = _status(doc)
    data["type_name"] = frappe.db.get_value("GMP Document Type", doc.document_type, "type_name")
    data["prepared_by_name"] = _full_names([doc.prepared_by]).get(doc.prepared_by)
    data["document_owner_name"] = (
        frappe.db.get_value("Employee", doc.document_owner, "employee_name") if doc.document_owner else None
    )
    stored = storage.parse_file_url(doc.attachment_file)
    data["file_name"] = stored[1] if stored else cstr(doc.attachment_file).rsplit("/", 1)[-1]
    # Offered only to those document_file() will serve.
    can_download_source = bool(stored) and (
        unrestricted or user in _participants(doc) or _in_qa_queue(doc, user)
    )
    data["attachment_file"] = doc.attachment_file if can_download_source else None

    family = document_family(doc.name)
    versions = [
        row
        for row in _rows(
            {"name": ["like", f"{family}-%"]}, order_by="creation desc", limit_page_length=0
        )
        if document_family(row.name) == family
    ]
    successor = _successor(doc.name) if doc.docstatus == 1 else None

    return {
        "doc": data,
        "progress": doc._approval_progress(),
        "actions": _actions(doc, user),
        "can_edit": _can_edit(doc),
        "can_revise": bool(
            doc.docstatus == 1
            and cint(doc.is_active)
            and doc.workflow_status == WF_APPROVED
            and not successor
            and _can_create()
        ),
        "successor": successor,
        "downloads": {
            "pdf": doc.docstatus != 0,
            "word": doc.docstatus != 0 and unrestricted,
            "source": can_download_source,
        },
        "ancestors": _ancestors(doc),
        "children": _rows(
            {"parent_gmp_document": doc.name, **STATUS_FILTERS["in_use"]},
            order_by="name asc",
            limit_page_length=0,
        ),
        "references": _references(doc),
        "referenced_by": _referenced_by(doc.name),
        "versions": versions,
    }


def _successor(name):
    """The next version, being prepared or already approved. It rules out starting
    another one, so it is reported even to a user who may not open it."""
    for field in ("revision_of", "amended_from"):
        found = frappe.db.get_value(
            DOCTYPE,
            {field: name, "docstatus": ["!=", 2], "workflow_status": ["!=", WF_REVISION_CANCELLED]},
            ["name", "docstatus"],
            as_dict=True,
        )
        if found:
            return {"name": found.name, "approved": found.docstatus == 1}


def _can_edit(doc):
    return bool(
        doc.docstatus == 0
        and doc.workflow_status in (WF_DRAFT, WF_REVISION)
        and doc.has_permission("write")
    )


def _ancestors(doc):
    """The chain of parents, topmost first, up to the first one out of view."""
    chain, seen = [], {doc.name}
    parent = doc.parent_gmp_document
    while parent and parent not in seen:
        seen.add(parent)
        rows = _rows({"name": parent})
        if not rows:
            break
        chain.append(rows[0])
        parent = rows[0].parent_gmp_document
    return chain[::-1]


def _with_details(names):
    names = {name for name in names if name}
    if not names:
        return {}
    return {row.name: row for row in _rows({"name": ["in", list(names)]}, limit_page_length=0)}


def _references(doc):
    rows = doc.get("references") or []
    details = _with_details(row.referenced_document for row in rows)
    return [
        {**details[row.referenced_document], "reference_type": row.reference_type, "note": row.note}
        for row in rows
        if row.referenced_document in details
    ]


def _referenced_by(name):
    rows = frappe.get_all(
        "GMP Document Reference",
        filters={"parenttype": DOCTYPE, "referenced_document": name},
        fields=["parent", "reference_type"],
        order_by="parent asc",
    )
    details = _with_details(row.parent for row in rows)
    return [
        {**details[row.parent], "reference_type": row.reference_type} for row in rows if row.parent in details
    ]


def _actions(doc, user):
    """The buttons: transitions the Workflow engine offers this user, plus the
    steps of the QA review queue. ``kind`` says how the page presents them."""
    if doc.docstatus != 0 or not get_workflow_name(DOCTYPE):
        return []

    actions = []
    for transition in get_transitions(doc):
        name = transition["action"]
        if any(action["action"] == name for action in actions):
            continue
        if transition["next_state"] == WF_REVISION_CANCELLED:
            kind = "cancel"
        elif name.startswith("Return") or transition["next_state"] == WF_REVISION:
            kind = "return"
        elif doc.workflow_status in (WF_DRAFT, WF_REVISION):
            kind = "send"
        elif doc.workflow_status == WF_QA_IN_PROGRESS:
            kind = "recall"
        else:
            kind = "approve"
        actions.append({"action": name, "kind": kind, "next_state": transition["next_state"]})

    # The same people _require_qa_supervisor() accepts.
    leads_qa = (
        user in (doc.qa_supervisor, "Administrator")
        or {"DMS Manager", "System Manager"} & set(frappe.get_roles(user))
    )
    if doc.workflow_status == WF_PENDING_QA_SUPERVISOR and leads_qa:
        actions.append({"action": "delegate", "kind": "delegate"})
    if doc.workflow_status == WF_QA_IN_PROGRESS:
        head = doc._qa_queue_head()
        if head and user in (head.reviewer, "Administrator"):
            actions.insert(0, {"action": "qa_approve", "kind": "qa_approve"})
            actions.append({"action": "qa_return", "kind": "qa_return"})
        if head and leads_qa:
            actions.append({"action": "qa_skip", "kind": "qa_skip"})
    return actions


# ---------------------------------------------------------------------- #
#  The wizard                                                            #
# ---------------------------------------------------------------------- #


@frappe.whitelist()
def get_wizard(name=None):
    """What the wizard needs to start: the choices, and the draft being edited."""
    if not name:
        if not _can_create():
            frappe.throw(_("You do not have permission to create a GMP Document."), frappe.PermissionError)
        doc = None
    else:
        doc = frappe.get_doc(DOCTYPE, name)
        doc.check_permission("read")
        if not _can_edit(doc):
            frappe.throw(
                _("{0} cannot be edited now: it is {1}.").format(name, _(doc.workflow_status)),
                frappe.PermissionError,
            )

    meta = frappe.get_meta(DOCTYPE)
    options = {
        field: [option for option in (meta.get_options(field) or "").split("\n") if option]
        for field in ("gmp_impact", "validity_period")
    }
    reference_meta = frappe.get_meta("GMP Document Reference")
    employee = frappe.db.get_value(
        "Employee",
        {"user_id": frappe.session.user, "status": "Active"},
        ["name", "employee_name", "department"],
        as_dict=True,
    )
    data = {
        "types": frappe.get_all("GMP Document Type", fields=["name", "type_name"], order_by="type_name asc"),
        "options": {
            **options,
            "reference_type": [o for o in (reference_meta.get_options("reference_type") or "").split("\n") if o],
        },
        "templates": frappe.get_all("GMP Word Template", pluck="name", order_by="name asc", limit_page_length=50),
        "employee": employee,
        "can_set_effective_date": frappe.session.user == "Administrator"
        or bool({"QA Manager", "DMS Manager", "System Manager"} & set(frappe.get_roles())),
        "doc": None,
    }
    if doc:
        values = {field: doc.get(field) for field in (*IDENTITY_FIELDS, *EDITABLE_FIELDS)}
        values.update(
            name=doc.name,
            modified=cstr(doc.modified),
            status=_status(doc),
            revision_of=doc.revision_of or doc.amended_from,
            file_name=doc._source_filename() if doc.attachment_file else None,
            returned=doc._approval_progress()["returned"],
            references=[
                {
                    "referenced_document": row.referenced_document,
                    "reference_type": row.reference_type,
                    "note": row.note,
                }
                for row in doc.references
            ],
        )
        linked = _with_details([doc.parent_gmp_document, *(row.referenced_document for row in doc.references)])
        values["titles"] = {
            name: (frappe.local.lang == "fa" and row.document_name_fa) or row.document_name_en or name
            for name, row in linked.items()
        }
        data["doc"] = values
    return data


@frappe.whitelist()
def check_identity(document_type=None, department=None):
    """The ID a new document would get, or why it cannot get one."""
    if not _can_create():
        frappe.throw(_("Not permitted"), frappe.PermissionError)
    probe = frappe.new_doc(DOCTYPE)
    probe.update({"document_type": document_type, "department": department})
    return _attempt(lambda: probe.autoname() or probe.name)


@frappe.whitelist()
def get_approval_route(department, name=None):
    """Who will be asked to approve, before the document is sent."""
    prepared_by = frappe.session.user
    if name:
        doc = frappe.get_doc(DOCTYPE, name)
        doc.check_permission("read")
        prepared_by = doc.prepared_by
    elif not _can_create():
        frappe.throw(_("Not permitted"), frappe.PermissionError)

    result = _attempt(lambda: resolve_approval_route(prepared_by, department))
    if result["error"]:
        return result
    route = result["value"]
    names = _full_names(list(route.values()))
    steps = [
        (_("Supervisor"), "supervisor"),
        (_("Reviewer"), "reviewer"),
        (_("QA Supervisor"), "qa_supervisor"),
        (_("Regulatory Manager"), "regulatory_manager"),
        (_("Manager"), "reviewer"),
        (_("QA Approver"), "qa_approver"),
    ]
    # The save refuses these two without a signature (_validate_signatures).
    issues = []
    for field in dict.fromkeys(("reviewer", "qa_approver")):
        issue = _signature_issue(route[field])
        if issue:
            issues.append(_("{0} cannot sign yet: {1}.").format(names.get(route[field]) or route[field], issue))
    return {
        "value": [
            {"label": label, "user": route[field], "user_name": names.get(route[field])} for label, field in steps
        ],
        "error": " ".join(issues) or None,
    }


def _attempt(fn):
    """Run a check that reports by throwing; return its message as data."""
    count = len(frappe.local.message_log)
    try:
        return {"value": fn(), "error": None}
    except frappe.ValidationError as e:
        del frappe.local.message_log[count:]
        return {"value": None, "error": frappe.utils.strip_html(cstr(e))}


@frappe.whitelist(methods=["POST"])
def save_document(values, name=None, modified=None, send=0):
    """Create or update a draft from the wizard, and with ``send`` hand it to the
    first approver. One request: if sending fails, nothing is saved."""
    values = frappe._dict(frappe.parse_json(values) or {})
    if name:
        doc = frappe.get_doc(DOCTYPE, name)
        _check_unchanged(doc, modified)
        if not _can_edit(doc):
            frappe.throw(
                _("{0} cannot be edited now: it is {1}.").format(name, _(doc.workflow_status)),
                frappe.PermissionError,
            )
        fields = EDITABLE_FIELDS
    else:
        doc = frappe.new_doc(DOCTYPE)
        fields = IDENTITY_FIELDS + EDITABLE_FIELDS

    doc.update({field: values.get(field) for field in fields if field in values})
    if "references" in values:
        doc.set(
            "references",
            [
                {
                    "referenced_document": row.get("referenced_document"),
                    "reference_type": row.get("reference_type"),
                    "note": row.get("note"),
                }
                for row in values.references or []
            ],
        )
    doc.save()

    if cint(send):
        action = next(
            (a["action"] for a in _actions(doc, frappe.session.user) if a["next_state"] == WF_PENDING_SUPERVISOR),
            None,
        )
        if not action:
            frappe.throw(_("You cannot send this document for approval."), frappe.PermissionError)
        doc = apply_workflow(doc, action)

    return {"name": doc.name, "pending_with_name": doc.pending_with_name}


@frappe.whitelist(methods=["POST"])
def run_action(name, action, modified, reason=None):
    """Apply a workflow action to the document as the user saw it."""
    doc = frappe.get_doc(DOCTYPE, name)
    doc.check_permission("read")
    _check_unchanged(doc, modified)

    offered = next((a for a in _actions(doc, frappe.session.user) if a["action"] == action), None)
    if not offered or "next_state" not in offered:
        frappe.throw(_("This action is no longer available. Reload the document."))
    if offered["kind"] == "return":
        set_return_reason(name, reason)
    apply_workflow(doc, action)


def _check_unchanged(doc, modified):
    """An approval must apply to what was on the approver's screen."""
    if not modified or get_datetime(modified) != get_datetime(doc.modified):
        frappe.throw(
            _("{0} was changed after you opened it. Reload it and check the changes first.").format(doc.name),
            frappe.TimestampMismatchError,
        )
