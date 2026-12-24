# Copyright (c) 2026, ErenAydin - GMP DMS Module
# License: MIT
"""GMP Document controller.

Implements 21 CFR Part 11 / GMP-aware lifecycle for controlled documents:
deterministic naming, SHA-256 file integrity, Jinja-rendered .docx templates,
versioned amendments, and a persisted base-PDF that is dynamically watermarked
on download according to the document's current status.

The class keeps the document's own rules — naming, validation, submit, cancel,
delete. The rest lives beside it: states, workflow, rendering, signatures,
watermark, hierarchy, permissions, lifecycle, downloads, trees.
"""

import hashlib

import frappe
from frappe import _
from frappe.utils import add_months, add_years, cint, cstr, getdate, today
from frappe.utils.nestedset import NestedSet

from dms.dms import storage

from .hierarchy import HierarchyMixin
from .rendering import _queue_rerender, RenderingMixin
from .signatures import _signature_issue
from .states import (
    ALLOWED_EXTENSIONS,
    _APPROVAL_RECORD_FIELDS,
    _SYSTEM_OWNED_FIELDS,
    WF_APPROVED,
    WF_DRAFT,
    WF_OBSOLETE,
    WF_REVISION_CANCELLED,
    _is_pending_effective_date,
)
from .trees import _reference_rows
from .workflow import WorkflowMixin

# Every endpoint keeps the address it has always had — it is in the links stored on
# documents (document_file), in Scheduled Job Types, in released patches and in
# integrations — so these names must stay importable from here.
from .downloads import (  # noqa: F401
    _adopt_legacy_files,
    document_file,
    download_watermarked_pdf,
    download_word_document,
)
from .lifecycle import (  # noqa: F401
    activate_effective_documents,
    create_revision,
    expire_gmp_documents,
)
from .permissions import (  # noqa: F401
    get_permission_query_conditions,
    has_permission,
)
from .rendering import (  # noqa: F401
    get_template_field_catalog,
    rerender_document,
    TEMPLATE_FIELD_KEYS,
)
from .signatures import (  # noqa: F401
    check_signature,
)
from .states import (  # noqa: F401
    _full_names,
)
from .trees import (  # noqa: F401
    get_dms_tree_children,
    get_document_reference_tree,
)
from .workflow import (  # noqa: F401
    complete_qa_review,
    delegate_qa_review,
    get_approval_progress,
    get_my_pending_count,
    set_return_reason,
    skip_qa_reviewer,
)


VALIDITY_YEARS_MAP = {"2 Years": 2, "3 Years": 3, "5 Years": 5}

# Reference types that name one particular version on purpose; approving a
# new version must not move them (see _repoint_references_to_self).
_VERSION_PINNED_REFERENCE_TYPES = ("Supersedes", "Derived From")


def _compute_sha256(path):
    sha = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(8192), b""):
            sha.update(chunk)
    return sha.hexdigest()


class GMPDocument(WorkflowMixin, RenderingMixin, HierarchyMixin, NestedSet):
    nsm_parent_field = "parent_gmp_document"

    def autoname(self):
        if not self.document_type or not self.department:
            frappe.throw(_("Document Type and Department are required for naming."))

        if not frappe.db.has_column("Department", "custom_abbr"):
            frappe.throw(
                _(
                    "The 'custom_abbr' Custom Field is missing on the Department DocType. "
                    "Run 'bench --site <site> migrate' to apply the DMS bootstrap, then retry."
                )
            )

        dept_abbr = frappe.db.get_value("Department", self.department, "custom_abbr")
        if not dept_abbr:
            frappe.throw(
                _("Department {0} must have 'custom_abbr' set before naming a GMP Document.").format(
                    self.department
                )
            )
        # The abbreviation is free text on Department. A dash would add a fifth
        # name segment, "_" and "%" are LIKE wildcards in the number lookup,
        # and a slash or space breaks the file names derived from the ID.
        if any(ch in dept_abbr for ch in r' -_%/\:*?"<>|'):
            frappe.throw(
                _(
                    "The abbreviation {0} of department {1} cannot be used in a document ID: "
                    "remove spaces, dashes, underscores, % and path characters."
                ).format(frappe.bold(dept_abbr), self.department)
            )

        # Strict ID structure: [Dept Abbr]-[Form Type]-[Number(4)]-[Version]
        #   e.g. PR-FRM-0001-1
        # No prefixes, suffixes, spaces or extra characters — exactly four
        # dash-separated segments. The trailing version segment reflects the
        # document's POSITION in its revision chain (first issue == 1), NOT the
        # version_number field — which is human revision content and may be
        # 0-based. Deriving it from the chain keeps names collision-free and
        # always starting at 1 regardless of how version_number is numbered.
        #
        # Both successor mechanisms share the same chain: `revision_of` (the
        # non-destructive revise flow) and `amended_from` (legacy cancel+amend).
        # The next segment is MAX(existing segments in the chain) + 1 — not
        # predecessor's segment + 1 — because a cancelled revision is retained
        # in the database and keeps its name, leaving an occupied segment that
        # a naive +1 would collide with.
        predecessor_name = self.revision_of or self.amended_from
        if predecessor_name:
            self.name = self._next_chain_name(predecessor_name)
            return

        # document_type links to GMP Document Type, whose record name *is* the
        # short form-type code (e.g. "FRM"), so it is already name-safe.
        type_code = self.document_type
        prefix = f"{dept_abbr}-{type_code}-"
        existing = frappe.get_all(
            "GMP Document",
            filters=[["name", "like", f"{prefix}%"]],
            pluck="name",
        )

        # The document number is the segment immediately after the prefix.
        # Amended versions share their predecessor's number (only the version
        # segment differs), so they never inflate the counter.
        max_increment = 0
        for existing_name in existing:
            try:
                rest = existing_name[len(prefix):]
                inc = int(rest.split("-")[0])
                if inc > max_increment:
                    max_increment = inc
            except (ValueError, IndexError):
                continue

        next_inc = str(max_increment + 1).zfill(4)
        # A brand-new document is the first version of its chain: segment 1.
        self.name = f"{dept_abbr}-{type_code}-{next_inc}-1"

    @staticmethod
    def _next_chain_name(predecessor_name):
        """Next collision-free name in a revision chain.

        Chain members share the logical base ``[dept]-[type]-[number]`` and
        differ only in the trailing integer segment. Scans every existing
        member (including retained cancelled revisions) and returns
        ``base-(max_segment + 1)``."""
        base_name, _sep, prev_seg = predecessor_name.rpartition("-")
        try:
            max_seg = int(prev_seg)
        except ValueError:
            # Malformed predecessor name: no chain to scan — degrade to
            # suffixing it, which at least stays unique per rpartition base.
            base_name = predecessor_name
            max_seg = 0

        for existing_name in frappe.get_all(
            "GMP Document",
            filters=[["name", "like", f"{base_name}-%"]],
            pluck="name",
        ):
            rest = existing_name[len(base_name) + 1:]
            try:
                seg = int(rest)
            except ValueError:
                continue  # different chain sharing the prefix (never 4-segment)
            if seg > max_seg:
                max_seg = seg

        return f"{base_name}-{max_seg + 1}"

    def before_insert(self):
        if not self.prepared_by:
            self.prepared_by = frappe.session.user
        if not self.workflow_status:
            self.workflow_status = WF_DRAFT

        # A new record starts with no approval history, whatever the caller
        # sent: the form never shows these fields as editable, but an API
        # insert could pre-fill a CEO block, a signature or a delegation.
        self._reset_approval_record()

        predecessor_name = self.revision_of or self.amended_from
        if not predecessor_name:
            # version_number is the human *revision* number rendered into the
            # document body — it is content, not identity. The name's trailing
            # segment (see autoname) is what always starts at 1; version_number
            # merely defaults to 1 for a brand-new document, while a 0-based
            # revision scheme may set it explicitly (e.g. first issue == rev 0).
            if self.version_number is None:
                self.version_number = 1
            return

        if self.revision_of and self.amended_from:
            frappe.throw(
                _("A GMP Document cannot be both a revision (revision_of) and an amendment (amended_from) at once.")
            )

        self._guard_successor_creation(predecessor_name)

        predecessor = frappe.db.get_value(
            "GMP Document",
            predecessor_name,
            ["version_number"],
            as_dict=True,
        ) or frappe._dict()
        # Successors increment from the predecessor; since the chain starts at 1,
        # the first revision is version 2, the next 3, and so on. For the
        # non-destructive revise flow this is the *candidate* number only: the
        # predecessor keeps its version_number and stays the effective version
        # until this draft is QA-approved, so the official version increases
        # only at approval — and not at all if the revision is cancelled.
        self.version_number = (cint(predecessor.version_number) or 0) + 1
        # Change control: a revised document must re-acquire its own controlled
        # file, so clear an attachment that was carried over from the
        # predecessor by the amend/copy — but never one the user uploaded for
        # this revision. The distinction is made by File *ownership*, not URL
        # string: Frappe deduplicates uploads by content hash, so a freshly
        # uploaded .docx can be handed the predecessor's file_url while being a
        # distinct File row (still unattached at before_insert). A plain
        # url/exists check wrongly treated that as inherited and nulled it, so
        # the mandatory check then failed with "Value missing for Attachment
        # (.docx)".
        #
        # A genuine re-upload always creates its OWN File row (unattached here,
        # or attached to this new doc), whereas amend/copy creates none — the
        # only File(s) carrying the url stay attached to the predecessor. So the
        # attachment is inherited iff a File with this url exists AND every File
        # with it is attached to the predecessor. The predecessor's own file is
        # therefore never reused, let alone replaced, by a revision.
        #
        # Since 2.8.0 the predecessor's source is a stored file, whose URL no
        # upload ever produces — so that URL is always inherited.
        inherited_attachment = bool(storage.parse_file_url(self.attachment_file))
        if self.attachment_file and not inherited_attachment:
            files = frappe.get_all(
                "File",
                filters={"file_url": self.attachment_file},
                fields=["attached_to_doctype", "attached_to_name"],
            )
            inherited_attachment = bool(files) and all(
                f.attached_to_doctype == self.doctype
                and f.attached_to_name == predecessor_name
                for f in files
            )
        if not self.attachment_file or inherited_attachment:
            self.attachment_file = None
            self.file_integrity_hash = None
        self.effective_date = None
        self.set_effective_date = 0  # each revision decides its own scheduling
        self.expiry_date = None
        self.next_revision_date = None
        # The successor draft starts a fresh review cycle. is_active=1 marks it
        # as the live candidate of its chain (for an amend, the predecessor was
        # cancelled, so re-assert active rather than inherit 0); the *effective*
        # version is still whichever chain member has docstatus == 1.
        self.is_active = 1
        self.workflow_status = WF_DRAFT
        # Routing actors are re-resolved when this successor is submitted for
        # approval — the org chart or DMS Settings may have changed since the
        # predecessor's cycle — and every stage stamp starts blank.
        # The stage stamps were already blanked by _reset_approval_record().
        self.supervisor = None
        self.reviewer = None
        self.qa_supervisor = None
        self.regulatory_manager = None
        self.qa_approver = None

    def _reset_approval_record(self):
        """Blank everything an approval cycle records: the stage stamps and
        timeline, the delegation record, the signature snapshots, the CEO
        block, the QA queue and the return bookkeeping. A revision earns its
        own; a brand-new document has none."""
        self.qa_reviews = []
        for fieldname in _APPROVAL_RECORD_FIELDS:
            self.set(fieldname, 0 if fieldname == "qa_review_complete" else None)

    def _guard_successor_creation(self, predecessor_name):
        """Integrity guards for creating a successor (revision or amendment).

        - The revise flow requires an Approved, active, submitted predecessor —
          the record that stays effective while the revision is drafted.
        - A chain may have at most ONE open successor at a time; retained
          cancelled revisions don't count.
        - A predecessor that was already superseded by an approved successor
          can never grow a second, parallel successor."""
        if self.revision_of:
            pred = frappe.db.get_value(
                "GMP Document",
                self.revision_of,
                ["docstatus", "workflow_status", "is_active"],
                as_dict=True,
            )
            if not pred:
                frappe.throw(_("Document {0} does not exist.").format(self.revision_of))
            if pred.docstatus != 1 or pred.workflow_status != WF_APPROVED or not cint(pred.is_active):
                frappe.throw(
                    _(
                        "Only the current effective version can be revised: {0} must be "
                        "Approved and active (it is {1})."
                    ).format(self.revision_of, _(pred.workflow_status or "Draft"))
                )

        # Superseded already? (An approved successor exists.)
        for link_field in ("revision_of", "amended_from"):
            approved_successor = frappe.db.get_value(
                "GMP Document", {link_field: predecessor_name, "docstatus": 1}, "name"
            )
            if approved_successor:
                frappe.throw(
                    _(
                        "{0} has already been superseded by {1}. Revise the current "
                        "effective version instead."
                    ).format(predecessor_name, approved_successor)
                )

        # One open successor at a time. Cancelled revisions are retained
        # records (workflow_status == Revision Cancelled) and don't block.
        for link_field in ("revision_of", "amended_from"):
            open_successor = frappe.db.get_value(
                "GMP Document",
                {
                    link_field: predecessor_name,
                    "docstatus": 0,
                    "workflow_status": ["!=", WF_REVISION_CANCELLED],
                    "name": ["!=", self.name or ""],
                },
                "name",
            )
            if open_successor:
                frappe.throw(
                    _(
                        "A revision of {0} is already in progress: {1}. Complete or "
                        "cancel it before starting another."
                    ).format(predecessor_name, frappe.bold(open_successor))
                )

    def validate(self):
        # Cancelling a revision must succeed from ANY pre-approval state —
        # including a bare draft that has no attachment yet (create_revision
        # deliberately strips the predecessor's file). The workflow save into
        # the terminal state must not trip the mandatory attachment check.
        if self.docstatus == 0 and self.workflow_status == WF_REVISION_CANCELLED and self.revision_of:
            self.flags.ignore_mandatory = True

        self._restore_system_owned_fields()
        self._keep_tree_position()

        if (self.amended_from or self.revision_of) and not (
            self.reason_for_change and self.reason_for_change.strip()
        ):
            frappe.throw(_("Reason for Change is mandatory when revising a GMP Document."))
        self._enforce_effective_date_policy()
        self._check_circular_references()
        self._validate_parent()
        self._resolve_workflow_actors_on_submit_for_approval()
        self._resolve_stage_actor_if_missing()
        self._validate_signatures()

    def _restore_system_owned_fields(self):
        """Put back the stored value of every field only the controller may
        write (see _SYSTEM_OWNED_FIELDS). Silent, like the effective-date
        normalisation: a form opened before an approver's stamp landed carries
        the old, empty values, and saving it must neither fail nor wipe the
        stamp."""
        if self.is_new() or self.docstatus != 0:
            return
        before = self.get_doc_before_save()
        if not before:
            return
        for fieldname in _SYSTEM_OWNED_FIELDS:
            if self.get(fieldname) != before.get(fieldname):
                self.set(fieldname, before.get(fieldname))

    def _enforce_effective_date_policy(self):
        """ERPNext posting-date semantics for ``effective_date``.

        Mirrors the `set_posting_time` pattern: with the 'Edit Effective Date'
        checkbox OFF the field is system-controlled — any manual value on a
        draft is silently normalized away (exactly like ERPNext overwriting
        posting_date when set_posting_time is unchecked) and the system stamps
        the QA-approval date at submit. With the checkbox ON, a QA/DMS manager
        may schedule a future date or backdate; a future date keeps the
        document pending (not effective) until the daily sweep activates it."""
        if self.docstatus != 0:
            return  # post-submit edits are governed by Frappe's submitted-doc rules

        previous = self.get_doc_before_save()
        if not cint(self.set_effective_date):
            # A draft never holds a system date — the system stamps it only at
            # submit — so the only value to keep is one saved while the box
            # was already off. A date saved under a ticked box is a manual one
            # and must go when the box is unticked, or it would survive to
            # submit and schedule (or backdate) the document after all.
            system_value = (
                previous.effective_date
                if previous and not cint(previous.set_effective_date)
                else None
            )
            if cstr(self.effective_date) != cstr(system_value):
                self.effective_date = system_value
                self.expiry_date = self.next_revision_date = None
                self._calculate_lifecycle_dates()
            return

        # Only a change needs the privilege. Every workflow action saves the
        # whole document, so checking the mere presence of a ticked box would
        # block each approver after the manager who set the date.
        if (
            previous
            and cint(previous.set_effective_date)
            and cstr(previous.effective_date) == cstr(self.effective_date)
        ):
            return

        allowed = {"QA Manager", "DMS Manager", "System Manager"}
        if frappe.session.user != "Administrator" and not (allowed & set(frappe.get_roles())):
            frappe.throw(
                _("Only a QA Manager or DMS Manager may edit the Effective Date."),
                frappe.PermissionError,
            )

    def _validate_signatures(self):
        """Block save/submit unless the assigned Reviewer and QA Approver each
        have a usable signature image, so an approved document can never be
        rendered with a missing reviewer/QA signature. Resolution mirrors
        _resolve_signature_path (Employee.user_id -> custom_signature_image ->
        a PNG/JPG/JPEG File on disk)."""
        for fieldname, label in (("reviewer", _("Reviewer")), ("qa_approver", _("QA Approver"))):
            user = self.get(fieldname)
            if not user:
                continue
            issue = _signature_issue(user)
            if issue:
                full_name = frappe.db.get_value("User", user, "full_name") or user
                frappe.throw(
                    _(
                        "{0} {1} cannot be used until a signature is configured: {2}. "
                        "Upload a PNG/JPG/JPEG signature image on their Employee record "
                        "(Employee → Signature) before saving."
                    ).format(label, frappe.bold(full_name), issue),
                    title=_("Missing Signature"),
                )

    def _check_circular_references(self):
        """Prevent this document's references from leading back to itself
        (A → B → A).

        Only a loop through THIS document is an error. Loops elsewhere in the
        graph are not this save's doing and can arise legitimately: approving
        a revision repoints its dependents' references onto it, so an SOP and
        a form that cite each other end up in a loop. Throwing on those would
        make both documents impossible to revise."""
        if not self.references:
            return

        frontier = {row.referenced_document for row in self.references if row.referenced_document}
        if self.name in frontier:
            frappe.throw(_("A document cannot reference itself."))

        # Level by level, one query each: this runs on every save.
        seen = set()
        while frontier:
            seen |= frontier
            rows = _reference_rows(frontier)
            for row in rows:
                if row.referenced_document == self.name:
                    frappe.throw(
                        _("Circular reference detected: {0} already leads back to {1}.").format(
                            frappe.bold(row.parent), frappe.bold(self.name)
                        )
                    )
            frontier = {row.referenced_document for row in rows if row.referenced_document} - seen

    def before_update_after_submit(self):
        self._keep_tree_position()

    def before_save(self):
        self._calculate_lifecycle_dates()
        self._handle_attachment_changes()

    def before_submit(self):
        # Hard guard: submit must arrive via the native "Approve as QA"
        # workflow transition, whose target state (Approved) has doc_status=1
        # and therefore auto-submits — by which point workflow_status is
        # already Approved. Without this, any user with the DocType-level
        # 'submit' permission (QA Manager, System Manager) could click
        # Frappe's standard Submit button and bypass the Reviewer + QA
        # Approver actors entirely.
        if self.workflow_status != WF_APPROVED:
            frappe.throw(
                _(
                    "This document cannot be submitted directly. It must pass "
                    "through the Reviewer and QA Approver workflow — use the "
                    "actions in the workflow 'Actions' menu."
                ),
                frappe.PermissionError,
            )

        # Manual effective-date mode must resolve to an actual date by
        # approval time: either the scheduler date was entered, or the box is
        # unticked and the system stamps today in on_submit.
        if cint(self.set_effective_date) and not self.effective_date:
            frappe.throw(
                _(
                    "'Edit Effective Date' is enabled but no Effective Date is set. "
                    "Enter the date or untick the option to let the system stamp "
                    "the approval date."
                )
            )

    def on_update(self):
        # Workflow transitions arrive via Frappe's native apply_workflow(),
        # which save()s the doc — so audit stamping and ToDo housekeeping that
        # used to live in the (now removed) custom transition endpoints is
        # driven here by detecting a change in workflow_status.
        self._apply_workflow_side_effects()
        before = self.get_doc_before_save()
        self._refresh_pending(moved=not before or before.workflow_status != self.workflow_status)
        # Last, because placing a document in the tree reloads it.
        self._update_tree()

    def on_submit(self):
        if not self.word_template:
            frappe.throw(_("A Word Template must be selected before submitting."))
        if not self.attachment_file:
            frappe.throw(_("A .docx, .xlsx, or .vsdx attachment is required before submitting."))

        # Stamp the approver *before* the PDF render so the approver's signature
        # is resolved and embedded. on_submit fires only on the QA-approval
        # transition (before_submit enforces workflow_status == Approved), so the
        # submitting session user is the QA approver. Doing it here — rather than
        # relying solely on the on_update workflow side-effect, which runs in the
        # same save and can be skipped — guarantees approved_by is populated when
        # _render_and_generate_pdf() builds the signature context.
        self._stamp_approver()
        # Before the render, so the CEO's signature is resolved and embedded in
        # the same pass as the other actors' signatures.
        self._stamp_ceo_authorization()

        values = {}
        if not self.effective_date:
            self.effective_date = today()
            self._calculate_lifecycle_dates()
            values.update(
                effective_date=self.effective_date,
                expiry_date=self.expiry_date,
                next_revision_date=self.next_revision_date,
            )

        # Publication date = the day the document actually enters force in the
        # system. A future-dated document is approved but NOT yet published, so
        # it is left blank here and stamped by activate_effective_documents()
        # on the day it goes live; a backdated one still publishes today, since
        # that is when it became the version people are handed.
        if not _is_pending_effective_date(self.effective_date):
            values["publish_date"] = today()

        # Approval makes this the live version (a future-dated one is switched
        # off again below, after the render). Never keep an is_active a draft
        # happened to carry: an unticked box would publish a document nobody
        # can see, rendered with the rejected stamp.
        if not cint(self.is_active):
            values["is_active"] = 1
        if values:
            self.db_set(values, update_modified=False)

        # The only point where DMS Settings decides the font: every later
        # re-render of this version reuses what is frozen here.
        self._pin_render_font()
        self._render_and_generate_pdf()

        # A future-dated document is QA-approved but PENDING: it must not
        # become the effective version — nor displace its predecessor — until
        # the effective date arrives (activate_effective_documents sweep).
        # The render above ran while is_active was still 1, so the base PDF
        # carries the approved stamp, as it should for an approved document.
        if _is_pending_effective_date(self.effective_date):
            self.db_set("is_active", 0, update_modified=False)
            self.add_comment(
                "Info",
                _(
                    "QA-approved with a future Effective Date ({0}); the document "
                    "becomes the effective version on that date."
                ).format(self.effective_date),
            )
            return

        # Effective immediately: only after the render has succeeded (a throw
        # above aborts the submit and leaves the predecessor untouched) does
        # the predecessor stop being the effective version.
        self._obsolete_superseded_version()
        # Now that this revision is officially approved, swing any dependent
        # references off the superseded version and onto this one.
        self._repoint_references_to_self()
        self._adopt_children_of_predecessor()

    def _obsolete_superseded_version(self):
        """Retire the document this approved revision supersedes.

        The non-destructive revise flow (revision_of) keeps the predecessor
        Approved and effective throughout drafting and review; the moment the
        revision is QA-approved, the predecessor transitions to Obsolete —
        automatically, not via cancel. It keeps docstatus 1 (same pattern as
        the expiry sweep): the record stays a submitted, immutable audit
        artifact, and crucially Frappe never offers 'Amend' on it, which a
        cancel would — inviting a parallel chain."""
        if not self.revision_of:
            return

        pred = frappe.get_doc("GMP Document", self.revision_of)
        if pred.docstatus != 1 or not cint(pred.is_active):
            return  # already retired (e.g. expired or manually cancelled meanwhile)

        pred.db_set({"is_active": 0, "workflow_status": WF_OBSOLETE}, update_modified=False)
        pred.add_comment(
            "Info",
            _("Superseded by approved revision {0} — status set to Obsolete.").format(self.name),
        )
        self.add_comment(
            "Info",
            _("Approval of this revision obsoleted predecessor {0}.").format(pred.name),
        )

        # Re-stamp the predecessor's persisted base PDF with the rejected/
        # obsolete stamp (is_active is now 0, so _resolve_stamp_path() selects
        # it). In the background: the approver should not wait for a second
        # LibreOffice run, nor should its failure touch the approval. Downloads
        # are protected meanwhile, because the dynamic watermark already
        # resolves to OBSOLETE.
        _queue_rerender(pred, "obsolete re-stamp of superseded version")

    def before_cancel(self):
        # A controlled document is routinely listed in the `references` child
        # table of other GMP Documents. Without this exemption Frappe's
        # check_no_back_links_exist() blocks cancellation (and therefore the
        # cancel-and-amend revision flow) whenever the document is referenced
        # by a submitted peer. Revision is a first-class GMP lifecycle event,
        # so we opt GMP Document references out of the cancel-time link guard;
        # the new version then repoints dependents in
        # _repoint_references_to_self(). It must be an *instance* attribute —
        # the guard reads it via doc.get(), which ignores class attributes —
        # and set here, before check_no_back_links_exist() runs post-cancel.
        self.ignore_linked_doctypes = ("GMP Document",)

    def on_cancel(self):
        # A cancelled controlled document is, by definition, obsolete. Reflect
        # that in both the active flag and the lifecycle status field so the
        # native workflow badge stops reading "Approved".
        self.db_set({"is_active": 0, "workflow_status": WF_OBSOLETE}, update_modified=False)

        # Re-stamp the persisted base PDF with the QA-rejected stamp. is_active is
        # now 0, so _resolve_stamp_path() selects the rejected asset (the stamp
        # itself is embedded only in the PDF pass, never the clean .docx). The
        # re-render also refreshes the deliverable .docx to reflect the now-
        # obsolete status text, updating file_integrity_hash accordingly.
        # In the background: a cancellation must complete even if LibreOffice is
        # unavailable, and downloads are watermarked OBSOLETE either way.
        _queue_rerender(self, "QA-rejected re-stamp on cancel")

    def on_trash(self, *args, **kwargs):
        # 21 CFR Part 11 retention: a cancelled revision is a controlled audit
        # record — it documents that a change was attempted and abandoned — and
        # must stay in the database with its Revision Cancelled status.
        if self.workflow_status == WF_REVISION_CANCELLED:
            frappe.throw(
                _(
                    "Cancelled revisions are retained for audit traceability and "
                    "cannot be deleted."
                )
            )
        super().on_trash(*args, **kwargs)
        # Its stored files go with it (removed once the deletion commits).
        storage.delete_document_files(self.name)

    def copy_attachments_from_amended_from(self):
        # GMP change control: a revised document must re-acquire its own
        # controlled file — before_insert() deliberately clears attachment_file
        # so nothing is inherited. We therefore override Frappe's default amend
        # behaviour, which would (a) carry the predecessor's File forward
        # against policy, and (b) raise FileNotFoundError when the predecessor's
        # physical .docx is no longer on disk, crashing the whole amendment.
        return

    def _calculate_lifecycle_dates(self):
        if not (self.effective_date and self.validity_period):
            return

        years = VALIDITY_YEARS_MAP.get(self.validity_period)
        if not years:
            return

        self.expiry_date = add_years(getdate(self.effective_date), years)
        self.next_revision_date = add_months(getdate(self.expiry_date), -1)

    def _handle_attachment_changes(self):
        if not self.attachment_file:
            return

        previous_url = None
        if not self.is_new():
            previous = self.get_doc_before_save()
            if previous:
                if previous.attachment_file == self.attachment_file:
                    return
                previous_url = previous.attachment_file

        if not self.attachment_file.lower().endswith(ALLOWED_EXTENSIONS):
            frappe.throw(_("Only .docx, .xlsx, or .vsdx files are allowed for GMP Documents."))

        if self.attachment_file == storage.file_url(self.name, self._source_filename()):
            # Already this document's own stored source (e.g. a re-save with no
            # new upload) — just keep the integrity hash current.
            row = storage.get_row(self.name, self._source_filename())
            if not row:
                frappe.throw(_("Attached file is missing: {0}").format(self._source_filename()))
            self.file_integrity_hash = row.sha256
            return

        if storage.parse_file_url(self.attachment_file):
            # A file stored for another document. A revision never inherits one
            # (before_insert clears it), so this can only be an attempt to copy a
            # file the user may not be allowed to download — upload it instead.
            frappe.throw(
                _("Upload the file itself: a file stored for another GMP Document cannot be attached.")
            )

        src = self._get_file_doc(self.attachment_file)
        try:
            content = storage.read_frappe_file(src)
        except FileNotFoundError:
            frappe.throw(_("Attached file is missing on disk: {0}").format(self.attachment_file))

        # Promote the upload to this document's OWN pristine template, kept in
        # the DMS storage rather than as a File row: an attachment can be
        # downloaded by everyone who can read the document, the stored source
        # only under document_file()'s rules. Copying also decouples the
        # document from Frappe's upload deduplication, which can point several
        # uploads at one physical file. The stored source is IMMUTABLE — the
        # render writes its clean deliverable to a separate file so the
        # pristine tagged template always remains available as the render
        # source.
        self.attachment_file = storage.put(self.name, self._source_filename(), content)
        self.file_integrity_hash = hashlib.sha256(content).hexdigest()
        for ext in ALLOWED_EXTENSIONS:  # a re-upload in another format
            if f"{self.name}{ext}" != self._source_filename():
                storage.delete(self.name, f"{self.name}{ext}")

        # The upload itself is spent. A file that also belongs elsewhere (picked
        # from the file library, or attached to another record) is only copied.
        own_upload = not src.attached_to_name and src.owner == frappe.session.user
        self._purge_superseded_attachments(
            previous_url=previous_url, also_remove=[src.name] if own_upload else None
        )
        frappe.clear_document_cache(self.doctype, self.name)

    def _purge_superseded_attachments(self, previous_url, also_remove=None):
        """Delete File rows left behind by an attachment change — the original
        upload, a previous controlled file of a release before 2.8.0, and any
        other source-format file (.docx/.xlsx/.vsdx) attached to this document.
        The promoted source lives in the DMS storage, not in a File row, so
        nothing here is still needed. Other attachments (a scanned PDF) are
        left alone. Frappe guards the physical delete when another File row
        references the same path, so a shared (deduplicated) upload never
        removes another document's bytes."""
        stale = set(also_remove or [])
        if previous_url:
            stale.update(
                row.name
                for row in frappe.get_all(
                    "File",
                    filters={"file_url": previous_url},
                    fields=["name", "attached_to_doctype", "attached_to_name"],
                )
                if not row.attached_to_name
                or (row.attached_to_doctype, row.attached_to_name) == (self.doctype, self.name)
            )
        attached = frappe.get_all(
            "File",
            filters={"attached_to_doctype": self.doctype, "attached_to_name": self.name},
            fields=["name", "file_name"],
        )
        stale.update(
            row.name
            for row in attached
            if (row.file_name or "").lower().endswith(ALLOWED_EXTENSIONS)
        )
        for name in stale:
            # force bypasses link checks; ignore_permissions because this runs
            # inside the controlled save, not as the end user.
            frappe.delete_doc("File", name, force=True, ignore_permissions=True)

    def _repoint_references_to_self(self):
        """Swing dependents' reference rows from the superseded version to this
        newly-approved one, so cross-references always resolve to the current
        controlled version (Issue #4).

        Only live references move. A "Supersedes" or "Derived From" row names
        one particular version on purpose, and a retired document (obsolete,
        cancelled, an abandoned revision) is a record of what it cited when it
        was in force — rewriting either would falsify history."""
        predecessor_name = self.revision_of or self.amended_from
        if not predecessor_name:
            return

        rows = [
            r
            for r in frappe.get_all(
                "GMP Document Reference",
                filters={"referenced_document": predecessor_name},
                fields=["name", "parent", "parenttype", "reference_type"],
            )
            if r.reference_type not in _VERSION_PINNED_REFERENCE_TYPES
        ]
        retired = set(
            frappe.get_all(
                "GMP Document",
                filters={
                    "name": ["in", list({r.parent for r in rows if r.parenttype == "GMP Document"}) or [""]],
                },
                or_filters={
                    "docstatus": 2,
                    "workflow_status": ["in", (WF_OBSOLETE, WF_REVISION_CANCELLED)],
                },
                pluck="name",
            )
        )
        repointed_parents = set()
        for row in rows:
            if row.parent == self.name:
                continue  # never repoint this revision's own reference rows
            if row.parent in retired:
                continue
            frappe.db.set_value(
                "GMP Document Reference",
                row.name,
                "referenced_document",
                self.name,
                update_modified=False,
            )
            if row.parenttype == "GMP Document":
                repointed_parents.add(row.parent)

        for parent_name in repointed_parents:
            try:
                frappe.get_doc("GMP Document", parent_name).add_comment(
                    "Info",
                    _("Reference {0} automatically superseded by {1}.").format(
                        predecessor_name, self.name
                    ),
                )
            except Exception:
                frappe.log_error(
                    frappe.get_traceback(),
                    "GMP Document: reference repoint comment failed",
                )

    def _get_file_doc(self, file_url):
        """The File row behind an attachment URL, which the caller must be allowed
        to read: the URL is plain text in the request, and the document's own copy
        can be downloaded by everyone named on it. Uploads with equal content share
        one URL, so any readable row will do; the caller's own comes first."""
        rows = frappe.get_all("File", filters={"file_url": file_url}, fields=["name", "owner"])
        if not rows:
            frappe.throw(_("File record not found for URL: {0}").format(file_url))
        rows.sort(key=lambda row: row.owner != frappe.session.user)
        for row in rows:
            file_doc = frappe.get_doc("File", row.name)
            if self.flags.ignore_permissions or file_doc.has_permission("read"):
                return file_doc
        frappe.throw(
            _("You are not permitted to use this file. Upload your own copy."), frappe.PermissionError
        )
