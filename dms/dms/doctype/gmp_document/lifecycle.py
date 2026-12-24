# Copyright (c) 2026, ErenAydin - GMP DMS Module
# License: MIT
"""Starting a revision, and the daily sweeps that activate and expire documents."""

import frappe
from frappe import _
from frappe.utils import today

from .permissions import _can_author
from .rendering import _queue_rerender
from .states import WF_APPROVED, WF_OBSOLETE


def activate_effective_documents():
    """Daily sweep: make every QA-approved, future-dated GMP Document whose
    ``effective_date`` has arrived the effective version of its chain.

    Pending documents are the only rows carrying (docstatus 1, workflow
    Approved, is_active 0) — every other inactive submitted document has
    workflow_status Obsolete — so the filter cannot touch retired records.
    Activation performs the hand-over on_submit deferred: flip is_active,
    retire the superseded predecessor, repoint dependents' references. Each
    document commits independently so one failure cannot block the sweep.

    Runs before expire_gmp_documents (hooks order) so a document that becomes
    effective today is active before the expiry filter evaluates."""
    due = frappe.get_all(
        "GMP Document",
        filters={
            "docstatus": 1,
            "is_active": 0,
            "workflow_status": WF_APPROVED,
            "effective_date": ["<=", today()],
        },
        pluck="name",
    )
    for name in due:
        try:
            doc = frappe.get_doc("GMP Document", name)
            # on_submit left publish_date blank for a future-dated document
            # precisely so it could be stamped here: today is the day it
            # actually entered force.
            doc.db_set({"is_active": 1, "publish_date": today()}, update_modified=False)
            doc.add_comment(
                "Info",
                _("Effective Date {0} reached — this document is now the effective version.").format(
                    doc.effective_date
                ),
            )
            doc._obsolete_superseded_version()
            doc._repoint_references_to_self()
            doc._adopt_children_of_predecessor()
            frappe.db.commit()
        except Exception:
            frappe.db.rollback()
            frappe.log_error(
                frappe.get_traceback(),
                f"GMP Document: effective-date activation failed for {name}",
            )
            continue
        # The approval render ran before publish_date existed; re-render so a
        # template's {{ publish_date }} is filled in the copy that is now in
        # force. After the commit, so a render failure cannot undo activation.
        _queue_rerender(doc, "effective-date activation re-render")
        frappe.db.commit()


def expire_gmp_documents():
    """Daily sweep: obsolete every active, QA-approved GMP Document whose
    ``expiry_date`` has passed, and re-stamp its base PDF with the QA-rejected
    stamp.

    Expiry is NOT cancellation — docstatus stays 1 (the record remains an
    official, submitted revision); only ``is_active`` flips to 0 and the
    lifecycle status becomes Obsolete, which makes _resolve_stamp_path() select
    the rejected asset on re-render. Each document is committed independently so
    one failure (e.g. a stray missing attachment) cannot block the rest of the
    sweep. Rows with a NULL expiry_date never match the ``<=`` filter, so
    documents without a set expiry are left untouched."""
    due = frappe.get_all(
        "GMP Document",
        filters={
            "docstatus": 1,
            "is_active": 1,
            "expiry_date": ["<=", today()],
        },
        pluck="name",
    )
    for name in due:
        try:
            doc = frappe.get_doc("GMP Document", name)
            doc.db_set({"is_active": 0, "workflow_status": WF_OBSOLETE}, update_modified=False)
            frappe.db.commit()
        except Exception:
            frappe.db.rollback()
            frappe.log_error(
                frappe.get_traceback(),
                f"GMP Document: auto-expire failed for {name}",
            )
            continue
        # Separately from the expiry itself: a render failure (LibreOffice
        # down, source file gone) must not roll the document back to active
        # and keep it in circulation. Downloads are OBSOLETE-watermarked from
        # the status regardless; only the base PDF's stamp waits for a re-run.
        _queue_rerender(doc, "auto-expire re-stamp")
        frappe.db.commit()


@frappe.whitelist()
def create_revision(docname, reason_for_change):
    """Start a non-destructive revision of an approved document.

    Unlike Frappe's cancel+amend, the source document is NOT cancelled: it
    stays Approved, active and effective while the new draft revision moves
    through the review workflow. The draft is a separate record linked back
    via ``revision_of``; only when it is QA-approved does on_submit retire the
    predecessor to Obsolete (and only then does the official version number
    advance). Abandoning the draft (workflow action 'Cancel Revision') leaves
    the predecessor untouched and retains the draft as a Revision Cancelled
    audit record.

    Guards (enforced server-side in before_insert):
    - source must be Approved, submitted and active;
    - at most one open revision per document."""
    source = frappe.get_doc("GMP Document", docname)
    source.check_permission("read")

    reason = (reason_for_change or "").strip()
    if not reason:
        frappe.throw(_("Reason for Change is required to start a revision."))

    # The caller becomes the draft's preparer, so they must be able to take
    # it forward: a revision started by someone the workflow does not let
    # submit a draft would sit unsubmittable — and, as the one open revision,
    # block every other revision of the document.
    if not _can_author(frappe.session.user):
        frappe.throw(
            _(
                "You would be the preparer of this revision, but your roles cannot "
                "submit a draft in the GMP Document workflow (usually the DMS "
                "Initiator role). Ask a document author to start the revision."
            ),
            frappe.PermissionError,
        )

    revision = frappe.copy_doc(source)  # no_copy fields (revision_of, amended_from) reset by copy
    revision.docstatus = 0  # copy_doc may carry the source's submitted docstatus
    revision.revision_of = source.name
    revision.amended_from = None
    revision.reason_for_change = reason
    revision.prepared_by = frappe.session.user
    # before_insert() derives the rest — chain-based name segment, candidate
    # version_number, cleared attachment/dates/audit stamps, workflow Draft —
    # and enforces the Approved+active predecessor and single-open-revision
    # guards. insert() runs with the caller's permissions, so the DocType
    # create permission (QA Manager) is enforced by Frappe itself.
    #
    # ignore_mandatory: change control deliberately strips the predecessor's
    # controlled file, so the freshly created draft starts WITHOUT the
    # mandatory attachment_file — the preparer uploads the revised file next.
    # The gap is closed by the first workflow save (mandatory validation runs
    # on Submit for Review) and again by on_submit.
    revision.flags.ignore_mandatory = True
    revision.insert()

    source.add_comment(
        "Info",
        _("Revision {0} started by {1}; this version remains effective until the revision is approved.").format(
            revision.name, frappe.session.user
        ),
    )
    return revision.name
