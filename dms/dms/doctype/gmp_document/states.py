# Copyright (c) 2026, ErenAydin - GMP DMS Module
# License: MIT
"""The GMP Document state machine as data: workflow states, approval stages,
the fields each stage stamps, the roles, and the small questions asked of them.

Imports nothing from its sibling modules, so every one of them can import it."""

import frappe
from frappe.utils import cint, getdate, today


# Delegated-approval role: may perform any stage's workflow action on behalf of
# the assigned role-holder (install.py ships a proxy twin of every actor-gated
# transition). It is the named, auditable alternative to sharing the
# Administrator account when an approver is unavailable — every action it takes
# is recorded on the document as "<actor> on behalf of <role-holder>" via the
# `*_on_behalf_of` fields.
PROXY_ROLE = "DMS Proxy Approver"

# Roles that read and operate on every GMP Document regardless of department or
# creator. "DMS Manager" is the module-owner/admin role (full CRUD + cancel);
# "QA Manager" drives the review/approval workflow; "System Manager" is the
# Frappe super-admin; the proxy approver must reach every document to be able
# to stand in for any actor. Everyone else (a plain "Employee") is a read-only
# consumer scoped to their own department's approved, active documents — see
# get_permission_query_conditions() / has_permission().
UNRESTRICTED_ROLES = frozenset({"System Manager", "QA Manager", "DMS Manager", PROXY_ROLE})
ALLOWED_EXTENSIONS = (".docx", ".xlsx", ".vsdx")

# python-docx/InlineImage embeds these raster formats reliably. PNG is
# preferred (transparency); JPG/JPEG accepted because HR uploads vary.
ALLOWED_SIGNATURE_EXTENSIONS = (".png", ".jpg", ".jpeg")
WF_DRAFT = "Draft"
WF_PENDING_SUPERVISOR = "Pending Supervisor Approval"
WF_UNDER_REVIEW = "Under Review"
WF_PENDING_QA_SUPERVISOR = "Pending QA Supervisor"
WF_QA_IN_PROGRESS = "QA Review In Progress"
WF_PENDING_MANAGER = "Pending Manager Approval"
WF_PENDING_REGULATORY = "Pending Regulatory Validation"
WF_PENDING_FINAL_QA = "Pending Final QA Approval"
WF_APPROVED = "Approved"
WF_REVISION = "Revision Requested"
WF_REVISION_CANCELLED = "Revision Cancelled"
WF_OBSOLETE = "Obsolete"

WF_ALL = (
    WF_DRAFT,
    WF_PENDING_SUPERVISOR,
    WF_UNDER_REVIEW,
    WF_PENDING_QA_SUPERVISOR,
    WF_QA_IN_PROGRESS,
    WF_PENDING_MANAGER,
    WF_PENDING_REGULATORY,
    WF_PENDING_FINAL_QA,
    WF_APPROVED,
    WF_REVISION,
    WF_REVISION_CANCELLED,
    WF_OBSOLETE,
)

# Sequential QA-queue row statuses (GMP QA Review child table).
QA_QUEUED = "Queued"
QA_AWAITING = "Awaiting Review"
QA_APPROVED = "Approved"
QA_RETURNED = "Return Requested"
QA_SKIPPED = "Skipped"
QA_SUPERSEDED = "Superseded"
QA_OPEN_STATUSES = (QA_QUEUED, QA_AWAITING)

# Reverse-path edges: (from_state, to_state) → (actor field whose ToDo closes,
# actor field who receives the task, untranslated ToDo message with {0} = doc
# name). Every return stamps last_revision_by/on + the reason comment via
# _stamp_revision_request, so the whole reverse path is logged and visible.
_RETURN_EDGES = {
    (WF_PENDING_SUPERVISOR, WF_REVISION):          ("supervisor",         "prepared_by",        "Address revision request — {0}"),
    (WF_UNDER_REVIEW, WF_PENDING_SUPERVISOR):      ("reviewer",           "supervisor",         "Re-approve — reviewer returned {0}"),
    (WF_UNDER_REVIEW, WF_REVISION):                ("reviewer",           "prepared_by",        "Address revision request — {0}"),
    (WF_PENDING_QA_SUPERVISOR, WF_UNDER_REVIEW):   ("qa_supervisor",      "reviewer",           "Re-review — QA Supervisor returned {0}"),
    (WF_PENDING_QA_SUPERVISOR, WF_REVISION):       ("qa_supervisor",      "prepared_by",        "Address revision request — {0}"),
    (WF_PENDING_REGULATORY, WF_PENDING_QA_SUPERVISOR): ("regulatory_manager", "qa_supervisor",  "Re-assess — Regulatory returned {0} to QA"),
    (WF_PENDING_MANAGER, WF_PENDING_REGULATORY):   ("reviewer",           "regulatory_manager", "Re-validate — Manager returned {0}"),
    (WF_PENDING_FINAL_QA, WF_PENDING_MANAGER):     ("qa_approver",        "reviewer",           "Re-approve — Final QA returned {0}"),
}

# Per-stage audit wiring — the single source of truth for the approval
# timeline. For each stage of the chain:
#   actor     — field naming the user the stage is assigned to
#   by        — field recording who ACTUALLY performed it (None for the
#               preparer, whose assignment field already is that record)
#   on        — precise timestamp
#   date      — report-friendly Date mirror of `on`, so turnaround between
#               stages can be filtered and grouped without datetime maths
#   on_behalf — filled only when a delegated approver acted for `actor`
#   signature — optional field snapshotting the signature image applied here
_STAGE_STAMPS = {
    "preparer": {
        "actor": "prepared_by",
        "by": None,
        "on": "submitted_on",
        "date": "preparer_date",
        "on_behalf": None,
        "signature": None,
        "label": "Preparer",
    },
    "supervisor": {
        "actor": "supervisor",
        "by": "supervisor_approved_by",
        "on": "supervisor_approved_on",
        "date": "supervisor_date",
        "on_behalf": "supervisor_on_behalf_of",
        "signature": "supervisor_signature",
        "label": "Supervisor",
    },
    "reviewer": {
        "actor": "reviewer",
        "by": "reviewed_by",
        "on": "reviewed_on",
        "date": "reviewer_date",
        "on_behalf": "reviewer_on_behalf_of",
        "signature": None,
        "label": "Reviewer",
    },
    "qa_supervisor": {
        "actor": "qa_supervisor",
        "by": "qa_supervisor_approved_by",
        "on": "qa_supervisor_approved_on",
        "date": "qa_supervisor_date",
        "on_behalf": "qa_supervisor_on_behalf_of",
        "signature": None,
        "label": "QA Supervisor",
    },
    "regulatory": {
        "actor": "regulatory_manager",
        "by": "regulatory_validated_by",
        "on": "regulatory_validated_on",
        "date": "regulatory_date",
        "on_behalf": "regulatory_on_behalf_of",
        "signature": None,
        "label": "Regulatory Manager",
    },
    # The Manager step is performed by the same user who reviewed earlier —
    # hence actor "reviewer" — but it is a distinct stage with its own stamps.
    "manager": {
        "actor": "reviewer",
        "by": "manager_approved_by",
        "on": "manager_approved_on",
        "date": "manager_date",
        "on_behalf": "manager_on_behalf_of",
        "signature": None,
        "label": "Manager",
    },
    "qa_approver": {
        "actor": "qa_approver",
        "by": "approved_by",
        "on": "approved_on",
        "date": "qa_approver_date",
        "on_behalf": "qa_approver_on_behalf_of",
        "signature": None,
        "label": "QA Approver",
    },
}

# What an approval cycle writes: the per-stage stamps, timeline, delegations
# and signature snapshots, plus the CEO block, the publication date and the
# return bookkeeping. Written only by the controller, never by a form save.
_APPROVAL_RECORD_FIELDS = tuple(
    dict.fromkeys(
        [
            fieldname
            for spec in _STAGE_STAMPS.values()
            for fieldname in (spec["by"], spec["on"], spec["date"], spec["on_behalf"], spec["signature"])
            if fieldname
        ]
        + [
            "reviewed_by",
            "reviewed_on",
            "approved_by",
            "approved_on",
            "qa_review_complete",
            "last_revision_request",
            "last_revision_by",
            "last_revision_on",
            "publish_date",
            "ceo",
            "ceo_name",
            "ceo_date",
            "ceo_signature",
        ]
    )
)

# Fields only the controller writes on a saved draft. Frappe enforces
# read_only in the form, not on the server, so validate() puts back the stored
# value of each whenever a save (form or REST) carries a different one:
# - the approval record — a forged CEO block, signature or "on behalf of"
#   would print on the approved PDF;
# - revision_of — pointing a draft at another document would retire THAT
#   document on approval; clearing it would leave two effective versions;
# - the integrity hash and the pinned render font.
# The controller writes all of them with db_set (or, for a new attachment,
# in before_save, which runs after this check), so its own updates are kept.
_SYSTEM_OWNED_FIELDS = _APPROVAL_RECORD_FIELDS + (
    "revision_of",
    "file_integrity_hash",
    "render_font_family",
    "render_preserve_symbol_fonts",
    "pending_with",
    "pending_with_name",
    "pending_since",
)

# The approval chain in display order: each stage and the workflow states in
# which the document waits on it. Drives both "who is it waiting on" (the
# stage's actor, from _STAGE_STAMPS) and the progress bar on the form. The
# delegated QA review sits inside the QA Supervisor stage, whose queue is
# shown as sub-steps.
_PROGRESS_STAGES = (
    ("preparer", (WF_DRAFT, WF_REVISION)),
    ("supervisor", (WF_PENDING_SUPERVISOR,)),
    ("reviewer", (WF_UNDER_REVIEW,)),
    ("qa_supervisor", (WF_PENDING_QA_SUPERVISOR, WF_QA_IN_PROGRESS)),
    ("regulatory", (WF_PENDING_REGULATORY,)),
    ("manager", (WF_PENDING_MANAGER,)),
    ("qa_approver", (WF_PENDING_FINAL_QA,)),
)
_STAGE_OF_STATE = {state: stage for stage, states in _PROGRESS_STAGES for state in states}


def _full_names(users):
    """``{user: full name}`` for the given users, in one query."""
    users = list({u for u in users if u})
    if not users:
        return {}
    return {
        row.name: row.full_name or row.name
        for row in frappe.get_all("User", filters={"name": ["in", users]}, fields=["name", "full_name"])
    }


# Fields naming a workflow participant on the document. Any user in one of
# them (or in the QA review queue) may read the document throughout its
# lifecycle — restricted access during the pipeline, but participants are
# never locked out.
_PARTICIPANT_FIELDS = (
    "prepared_by",
    "supervisor",
    "reviewer",
    "qa_supervisor",
    "regulatory_manager",
    "qa_approver",
)

# Which participant may WRITE while the document sits in each state: the
# preparer while authoring, otherwise the actor the state is waiting on
# (apply_workflow saves as the acting user, so the current actor needs write).
_STATE_WRITE_ACTOR = {
    WF_DRAFT: "prepared_by",
    WF_REVISION: "prepared_by",
    WF_PENDING_SUPERVISOR: "supervisor",
    WF_UNDER_REVIEW: "reviewer",
    WF_PENDING_QA_SUPERVISOR: "qa_supervisor",
    WF_QA_IN_PROGRESS: "qa_supervisor",
    WF_PENDING_MANAGER: "reviewer",
    WF_PENDING_REGULATORY: "regulatory_manager",
    WF_PENDING_FINAL_QA: "qa_approver",
}

# The Attach Image fields that hold a stage's frozen signature (see
# GMPDocument._snapshot_signature).
_SIGNATURE_SNAPSHOT_FIELDS = tuple(
    spec["signature"] for spec in _STAGE_STAMPS.values() if spec["signature"]
) + ("ceo_signature",)


def _is_pending_effective_date(effective_date):
    """True when the date lies in the future (document scheduled, not yet
    effective)."""
    return bool(effective_date) and getdate(effective_date) > getdate(today())


def _is_pending_effective(doc):
    """True for a QA-approved document that is not yet the effective version:
    submitted and still workflow-Approved, but deliberately kept inactive so
    the predecessor (if any) stays effective. Deliberately NOT date-gated —
    between the effective date arriving and the daily activation sweep
    running, the document is still pending, not obsolete. Obsoleted documents
    also carry is_active == 0 but their workflow_status is Obsolete, never
    Approved."""
    return (
        doc.docstatus == 1
        and doc.workflow_status == WF_APPROVED
        and not cint(doc.is_active)
    )
