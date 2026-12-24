# Copyright (c) 2026, ErenAydin - GMP DMS Module
# License: MIT
"""The only ways a stored file leaves the DMS, each under its own rule, and the
adoption of files kept as attachments by releases before 2.8.0."""

import hashlib
import os
import re

import frappe
from frappe import _
from frappe.utils import cstr

from dms.dms import storage

from .permissions import _in_qa_queue, _is_unrestricted, _participants
from .states import (
    ALLOWED_EXTENSIONS,
    ALLOWED_SIGNATURE_EXTENSIONS,
    _SIGNATURE_SNAPSHOT_FIELDS,
    _is_pending_effective,
)
from .watermark import _apply_watermark, _jalali_now_stamp, _resolve_watermark_text


PDF_VARIANTS = ("controlled", "uncontrolled", "plain")


@frappe.whitelist()
def download_watermarked_pdf(docname, variant=None):
    """Stream the base PDF with a page-spanning watermark.

    ``variant`` selects the copy type (unknown values are rejected):

    - ``None`` / ``"controlled"`` (default): the watermark is resolved from the
      live document status (CONTROLLED COPY / OBSOLETE / DRAFT), so a status
      change is reflected immediately without re-rendering the PDF.
    - ``"uncontrolled"``: every page carries an ``UNCONTROLLED COPY`` watermark,
      plus a footer stamped with the Persian (Jalali) date and time of
      generation. No extra page is added — the existing pages are reused
      verbatim (Issue: uncontrolled reference prints).
    - ``"plain"``: no watermark; only the Jalali print-timestamp footer.

    An obsolete document (is_active == 0) is ALWAYS stamped OBSOLETE, whatever
    variant was requested — a retired document must never leave the system
    looking like a normal approved copy (GMP/data-integrity rule).

    The base PDF path is resolved dynamically and regenerated on demand if the
    File record or the on-disk file has gone missing (Issue #1)."""
    doc = frappe.get_doc("GMP Document", docname)
    doc.check_permission("read")

    variant = (cstr(variant).strip().lower()) or "controlled"
    if variant not in PDF_VARIANTS:
        frappe.throw(
            _("Unknown PDF variant {0}. Valid variants: {1}.").format(
                frappe.bold(variant), ", ".join(PDF_VARIANTS)
            )
        )

    # A cancelled document (docstatus 2) stays downloadable — always stamped
    # OBSOLETE below — so its retired copy can still be produced for audit.
    if doc.docstatus == 0:
        frappe.throw(
            _("A PDF is only available after {0} has been QA-approved (submitted).").format(
                docname
            )
        )

    base_pdf_path = _resolve_base_pdf_path(doc)

    if variant == "uncontrolled":
        watermark_text = "UNCONTROLLED COPY"
    elif variant == "plain":
        watermark_text = None
    else:
        watermark_text = _resolve_watermark_text(doc)

    # Status always wins: no variant may hide that a document is retired —
    # or not yet effective. A pending (future-dated, QA-approved) document is
    # not obsolete, but it must not circulate looking like a normal copy.
    if _is_pending_effective(doc):
        watermark_text = "NOT YET EFFECTIVE"
    elif not doc.is_active or doc.docstatus == 2:
        watermark_text = "OBSOLETE"

    # 21 CFR Part 11: a reference print outside change control is only
    # meaningful with a print timestamp. GMP sites in Iran expect the Jalali
    # calendar.
    #
    # Left untranslated by default. It is no longer *impossible* to translate —
    # with a font configured in DMS Settings the overlay embeds a real TTF and
    # shape_rtl() supplies the joining and bidi reportlab lacks, so a Persian
    # footer renders correctly. But with no font configured the overlay is still
    # built-in Helvetica (WinAnsi-only), where a Persian string would draw as
    # boxes. Translate these via Translation records once the font is in place
    # and verified on a real download.
    footer_text = None
    if variant == "uncontrolled":
        footer_text = f"Uncontrolled copy - printed {_jalali_now_stamp()} (Jalali) - not subject to change control"
    elif variant == "plain":
        footer_text = f"Printed {_jalali_now_stamp()} (Jalali)"

    watermarked = _apply_watermark(base_pdf_path, watermark_text, footer_text=footer_text)

    safe_label = (watermark_text or "PLAIN").replace(" ", "_")
    frappe.local.response.filename = f"{docname}-{safe_label}.pdf"
    frappe.local.response.filecontent = watermarked
    frappe.local.response.type = "download"


def _resolve_base_pdf_path(doc):
    """Return a local path holding the document's verified base PDF,
    regenerating it if it is missing. Regeneration requires the source
    template to still be present."""
    return _stored_output_path(
        doc,
        doc._base_pdf_filename(),
        unavailable=_(
            "The controlled PDF for {0} is temporarily unavailable. "
            "Please ask a DMS/QA manager to regenerate it."
        ),
        no_source=_(
            "Base PDF for {0} is unavailable and cannot be regenerated: "
            "the controlled .docx attachment is missing."
        ),
        failed=_("Base PDF for {0} could not be generated."),
    )


def _keep_regeneration():
    """Downloads arrive as GET, and Frappe rolls back every GET request. A
    regeneration's stored files and integrity hash would be discarded, and the
    next download would regenerate all over again."""
    frappe.local.flags.commit = True


def _resolve_deliverable_path(doc):
    """Return a local path holding the clean rendered deliverable (the
    downloadable Word/Excel/Visio file), regenerating it from the pristine
    template if it is missing."""
    return _stored_output_path(
        doc,
        doc._deliverable_filename(),
        unavailable=_(
            "The controlled document file for {0} is temporarily unavailable. "
            "Please ask a DMS/QA manager to regenerate it."
        ),
        no_source=_(
            "The deliverable for {0} is unavailable and cannot be regenerated: "
            "the source template is missing."
        ),
        failed=_("The deliverable for {0} could not be generated."),
    )


def _stored_output_path(doc, file_name, unavailable, no_source, failed):
    """A render output's local path; adopts files of a release before 2.8.0,
    then regenerates a missing output from the source template.

    Regeneration mutates the document (db_set of the integrity hash) and
    rewrites stored files, so it must not be reachable by a read-only member
    downloading a controlled copy: it is restricted to the manager/admin
    roles. A file that fails its integrity check is never regenerated over —
    the mismatch is the evidence, and is reported instead."""
    try:
        return storage.local_path(doc.name, file_name)
    except storage.StoredFileMissing:
        pass

    if _adopt_legacy_files(doc):
        _keep_regeneration()
        try:
            return storage.local_path(doc.name, file_name)
        except storage.StoredFileMissing:
            pass

    if not _is_unrestricted(frappe.session.user):
        frappe.throw(unavailable.format(doc.name))
    if not doc.attachment_file:
        frappe.throw(no_source.format(doc.name))
    doc._render_and_generate_pdf()
    _keep_regeneration()

    try:
        return storage.local_path(doc.name, file_name)
    except storage.StoredFileMissing:
        frappe.throw(failed.format(doc.name))


@frappe.whitelist()
def download_word_document(docname):
    """Stream the clean rendered deliverable (text fields rendered, no signatures
    or QA stamp) in its native format (.docx/.xlsx/.vsdx).

    This is the CLEAN deliverable file, kept separate from the immutable pristine
    template at ``attachment_file`` — so it never exposes the raw ``{{ tags }}``.
    The signed PDF lives at /api/method/...download_watermarked_pdf; this endpoint
    serves the editable counterpart that GMP audits can store without exposing
    actor signatures."""
    doc = frappe.get_doc("GMP Document", docname)
    doc.check_permission("read")

    # The clean deliverable is a manager-only control-distribution artifact;
    # department members are limited to the watermarked controlled-copy PDF.
    if not _is_unrestricted(frappe.session.user):
        frappe.throw(
            _("Only DMS/QA managers may download the source document file. Use 'Download PDF (Controlled Copy)' instead."),
            frappe.PermissionError,
        )

    if not doc.attachment_file:
        frappe.throw(_("No template is attached to {0}.").format(docname))

    physical_path = _resolve_deliverable_path(doc)
    with open(physical_path, "rb") as fh:
        content = fh.read()

    frappe.local.response.filename = f"{docname}{doc._controlled_ext()}"
    frappe.local.response.filecontent = content
    frappe.local.response.type = "download"


@frappe.whitelist()
def document_file(docname, file):
    """Serve a file the DMS stores for a GMP Document — the URL its source and
    signature fields hold — under the DMS rules, not Frappe's attachment rule
    (which lets everyone who can read a document download all its files):

    - a signature image: anyone who can read the document (the form shows it);
    - the source template: managers, and the people named on the document,
      who work on it — not every department reader;
    - the clean deliverable: managers, as download_word_document;
    - the signed base PDF: nobody — it leaves only through
      download_watermarked_pdf, with its watermark."""
    doc = frappe.get_doc("GMP Document", docname)
    doc.check_permission("read")

    user = frappe.session.user
    unrestricted = _is_unrestricted(user)
    signatures = {
        f"{docname}-{field}{ext}"
        for field in _SIGNATURE_SNAPSHOT_FIELDS
        for ext in ALLOWED_SIGNATURE_EXTENSIONS
    }
    if file == doc._base_pdf_filename():
        allowed = False
    elif file in {f"{docname}-controlled{ext}" for ext in ALLOWED_EXTENSIONS}:
        allowed = unrestricted
    elif file in {f"{docname}{ext}" for ext in ALLOWED_EXTENSIONS}:
        allowed = unrestricted or user in _participants(doc) or _in_qa_queue(doc, user)
    elif file in signatures:
        allowed = True
    else:
        allowed = unrestricted
    if not allowed:
        frappe.throw(
            _("You are not permitted to download this file of {0}.").format(docname),
            frappe.PermissionError,
        )

    try:
        content = storage.read(docname, file)
    except storage.StoredFileMissing:
        frappe.throw(_("{0} is not available.").format(file), frappe.DoesNotExistError)

    frappe.local.response.filename = file
    frappe.local.response.filecontent = content
    frappe.local.response.type = "download"
    if file in signatures:
        frappe.local.response.display_content_as = "inline"


def _adopt_legacy_files(doc):
    """Move the files a GMP Document owned as File rows (releases before
    2.8.0) into the DMS storage, repoint its fields and remove the File rows.

    Runs for every document in patch v2_8_0, and again whenever a stored file
    is missing, so a document the patch could not finish is picked up later.
    Idempotent; returns True when something was adopted.

    Nothing is removed before its copy is stored. The File rows go in the
    same transaction as the new registry rows, and their bytes are deleted
    only after the commit — and only for files the document owned: a
    signature URL that pointed at the Employee's own File (as 2.6.0 wrote it)
    is copied, never deleted. A file that cannot be read is left as it is and
    logged."""
    name = doc.name
    attached = frappe.get_all(
        "File",
        filters={"attached_to_doctype": doc.doctype, "attached_to_name": name, "is_folder": 0},
        fields=["name", "file_name", "file_url", "attached_to_doctype", "attached_to_name"],
        order_by="creation desc",
    )
    by_file_name = {}
    for row in attached:
        by_file_name.setdefault(row.file_name, row)

    adopted = {}  # File name -> File row, removed once copied
    fields = {}

    def _copy(row, file_name, owned):
        file_doc = frappe.get_doc("File", row.name)
        try:
            content = storage.read_frappe_file(file_doc)
        except Exception:
            frappe.log_error(
                frappe.get_traceback(),
                f"GMP Document: {row.file_url} of {name} could not be moved to the DMS storage",
            )
            return None
        url = storage.put(name, file_name, content)
        if owned:
            adopted[row.name] = row
        return url

    def _row_for(url):
        rows = frappe.get_all(
            "File",
            filters={"file_url": url, "is_folder": 0},
            fields=["name", "file_name", "file_url", "attached_to_doctype", "attached_to_name"],
        )
        mine = [r for r in rows if r.attached_to_doctype == doc.doctype and r.attached_to_name == name]
        return (mine or rows or [None])[0]

    def _is_mine(row):
        return row.attached_to_doctype == doc.doctype and row.attached_to_name == name

    url = doc.attachment_file
    if url and not storage.parse_file_url(url) and url.lower().endswith(ALLOWED_EXTENSIONS):
        row = _row_for(url)
        if row:
            ext = os.path.splitext(url)[1].lower()
            new_url = _copy(row, f"{name}{ext}", owned=_is_mine(row))
            if new_url:
                fields["attachment_file"] = new_url

    # A copy of the source under its controlled name that the field did not
    # point at: dropped when it duplicates the stored source, adopted when no
    # source is stored, and otherwise left alone — it differs, so it is kept.
    for ext in ALLOWED_EXTENSIONS:
        row = by_file_name.get(f"{name}{ext}")
        if not row or row.name in adopted:
            continue
        stored = storage.get_row(name, f"{name}{ext}")
        if not stored:
            new_url = _copy(row, f"{name}{ext}", owned=True)
            if new_url and not storage.parse_file_url(fields.get("attachment_file") or doc.attachment_file):
                fields["attachment_file"] = new_url
            continue
        try:
            content = storage.read_frappe_file(frappe.get_doc("File", row.name))
        except Exception:
            continue
        if hashlib.sha256(content).hexdigest() == stored.sha256:
            adopted[row.name] = row

    for ext in ALLOWED_EXTENSIONS:
        file_name = f"{name}-controlled{ext}"
        row = by_file_name.get(file_name)
        if row and not storage.exists(name, file_name):
            _copy(row, file_name, owned=True)

    # Releases before 2.7.2 could store it with save_file()'s six-character
    # hash suffix; any other PDF attached here (a scan) is not the base PDF.
    suffixed = re.compile(re.escape(name) + r"[0-9a-f]{6}\.pdf")
    base = by_file_name.get(f"{name}.pdf") or next(
        (r for r in attached if suffixed.fullmatch(r.file_name or "")), None
    )
    if base and not storage.exists(name, f"{name}.pdf"):
        _copy(base, f"{name}.pdf", owned=True)

    for field in _SIGNATURE_SNAPSHOT_FIELDS:
        url = doc.get(field)
        if not url or storage.parse_file_url(url):
            continue
        row = _row_for(url)
        if not row:
            continue
        ext = os.path.splitext(row.file_name or url)[1].lower() or ".png"
        owned = _is_mine(row) and (row.file_name or "").startswith(f"{name}-{field}")
        new_url = _copy(row, f"{name}-{field}{ext}", owned=owned)
        if new_url:
            fields[field] = new_url

    if fields:
        frappe.db.set_value(doc.doctype, name, fields, update_modified=False)
        doc.update(fields)
    for row in adopted.values():
        _forget_legacy_file(row)
    return bool(fields or adopted)


def _forget_legacy_file(row):
    """Remove a File row whose bytes now live in the DMS storage; its bytes
    go after the commit, unless another File row still uses them."""
    file_doc = frappe.get_doc("File", row.name)
    s3_key = storage.s3_module().get_s3_key(file_doc) if storage.is_s3_file(file_doc) else None
    path = None if s3_key else file_doc.get_full_path()
    file_url = row.file_url
    frappe.db.delete("File", {"name": row.name})

    def _remove_bytes():
        try:
            if frappe.db.exists("File", {"file_url": file_url}):
                return
            if s3_key:
                # Honours "Delete file from cloud", like any File deletion.
                frappe.get_attr("frappe_s3_attachment.controller.S3Operations")().delete_from_s3(s3_key)
            elif path and os.path.exists(path):
                os.remove(path)
        except Exception:
            frappe.log_error(frappe.get_traceback(), f"GMP Document: could not remove {file_url}")

    frappe.db.after_commit.add(_remove_bytes)
