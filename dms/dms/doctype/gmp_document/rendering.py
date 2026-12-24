# Copyright (c) 2026, ErenAydin - GMP DMS Module
# License: MIT
"""Rendering an uploaded template into the clean deliverable and the signed base
PDF (RenderingMixin), and re-rendering it in the background when a status change
makes the stored stamp out of date."""

import hashlib
import os
import shutil
import signal
import subprocess
import tempfile

import frappe
from frappe import _
from frappe.utils import cint, cstr, today

from docx.shared import Mm
from docxtpl import DocxTemplate, InlineImage
from jinja2.sandbox import SandboxedEnvironment

from dms.dms import storage

from .downloads import _adopt_legacy_files
from .font_enforcement import enforce_docx_font, enforce_vsdx_font
from .signatures import _resolve_signature_path, _signature_path_from_url
from .states import ALLOWED_EXTENSIONS, _STAGE_STAMPS, _full_names, _is_pending_effective
from .watermark import _document_font_policy


SIGNATURE_WIDTH_MM = 40  # rendered signature width in PDF

# Visio cannot embed the QA stamp in-package reliably (libvisio does not
# rasterise ForeignData bitmaps on PDF export), so the stamp is overlaid on the
# converted PDF at these coordinates. Points, bottom-left origin, Letter page
# (612x792). Tune on the server once the real template layout is fixed.
VSDX_STAMP_PLACEMENT = {"page": 0, "x": 430, "y": 70, "width": 130}

# QA status stamps baked into the signed base PDF at the {{ qa_stamp }}
# placeholder (same InlineImage mechanism as signatures). The approved stamp is
# embedded when the document is active & QA-approved; the rejected stamp when it
# becomes obsolete (cancelled or auto-expired). Assets ship inside the app
# package so they resolve on any host.
STAMP_WIDTH_MM = 45  # rendered QA-stamp width in PDF
STAMP_APPROVED = "qaapproved.png"
STAMP_REJECTED = "qarejected.png"

# Single source of truth for the values a Word template may pull in. Each entry
# is (context_key, human_label). The context_key must exist in
# _build_template_context(); the label drives the mapping UI dropdown. The three
# *_signature keys resolve to an inline image in the signed-PDF render pass and
# to an empty string in the clean .docx (mirroring the native signature tags).
TEMPLATE_FIELDS = [
    ("docname", "Document ID"),
    ("document_name_fa", "Document Name (FA)"),
    ("document_name_en", "Document Name (EN)"),
    ("document_type", "Document Type (label)"),
    ("document_type_code", "Document Type (code)"),
    ("department", "Department (ID)"),
    ("department_name", "Department Name"),
    ("document_owner", "Document Owner (ID)"),
    ("document_owner_name", "Document Owner Name"),
    ("gmp_impact", "GMP Impact"),
    ("validity_period", "Validity Period"),
    ("effective_date", "Effective Date"),
    ("expiry_date", "Expiry Date"),
    ("next_revision_date", "Next Revision Date"),
    ("version_number", "Version Number"),
    ("is_active", "Is Active"),
    ("requires_training", "Requires Training"),
    ("reason_for_change", "Reason for Change"),
    ("prepared_by", "Prepared By (user)"),
    ("prepared_by_name", "Prepared By (name)"),
    ("supervisor", "Supervisor (user)"),
    ("supervisor_name", "Supervisor (name)"),
    ("reviewer", "Reviewer (user)"),
    ("reviewer_name", "Reviewer (name)"),
    ("qa_supervisor", "QA Supervisor (user)"),
    ("qa_supervisor_name", "QA Supervisor (name)"),
    ("regulatory_manager", "Regulatory Manager (user)"),
    ("regulatory_manager_name", "Regulatory Manager (name)"),
    ("qa_approver", "QA Approver (user)"),
    ("qa_approver_name", "QA Approver (name)"),
    ("ceo", "CEO (user)"),
    ("ceo_name", "CEO Name"),
    ("reviewed_by", "Reviewed By (user)"),
    ("reviewed_by_name", "Reviewed By (name)"),
    ("reviewed_on", "Reviewed On"),
    ("approved_by", "Approved By (user)"),
    ("approved_by_name", "Approved By (name)"),
    ("approved_on", "Approved On"),
    ("workflow_status", "Workflow Status"),
    # ----- approval timeline (one Date per stage) -----
    ("preparer_date", "Preparer Date"),
    ("supervisor_date", "Supervisor Date"),
    ("reviewer_date", "Reviewer Date"),
    ("qa_supervisor_date", "QA Supervisor Date"),
    ("regulatory_date", "Regulatory Date"),
    ("manager_date", "Manager Date"),
    ("qa_approver_date", "QA Approver Date"),
    ("ceo_date", "CEO Date"),
    ("publish_date", "Publish Date"),
    ("current_date", "Current Date (date of printing)"),
    # ----- delegated approvals ("on behalf of") -----
    ("supervisor_on_behalf_of_name", "Supervisor — On Behalf Of (name)"),
    ("reviewer_on_behalf_of_name", "Reviewer — On Behalf Of (name)"),
    ("qa_supervisor_on_behalf_of_name", "QA Supervisor — On Behalf Of (name)"),
    ("regulatory_on_behalf_of_name", "Regulatory — On Behalf Of (name)"),
    ("manager_on_behalf_of_name", "Manager — On Behalf Of (name)"),
    ("qa_approver_on_behalf_of_name", "QA Approver — On Behalf Of (name)"),
    # ----- images -----
    ("preparer_signature", "Preparer Signature (image)"),
    ("supervisor_signature", "Supervisor Signature (image)"),
    ("reviewer_signature", "Reviewer Signature (image)"),
    ("qa_signature", "QA Approver Signature (image)"),
    ("ceo_signature", "CEO Signature (image)"),
    ("qa_stamp", "QA Status Stamp (image)"),
]
TEMPLATE_FIELD_KEYS = frozenset(key for key, _label in TEMPLATE_FIELDS)

# User fields whose full names a template can print (_build_template_context).
_CONTEXT_USER_FIELDS = tuple(
    dict.fromkeys(
        fieldname
        for spec in _STAGE_STAMPS.values()
        for fieldname in (spec["actor"], spec["by"], spec["on_behalf"])
        if fieldname
    )
)


class RenderingMixin:
    def _controlled_ext(self):
        """Extension of this document's source template, derived from the current
        attachment. One of ALLOWED_EXTENSIONS; defaults to .docx. Stable across
        saves because attachment_file stays pointed at the immutable pristine
        template (which carries the same extension)."""
        src = (self.attachment_file or "").lower()
        for ext in ALLOWED_EXTENSIONS:
            if src.endswith(ext):
                return ext
        return ".docx"

    def _source_filename(self):
        """Filename of the immutable pristine template (the render source). This
        is what ``attachment_file`` points to; it is never overwritten by a
        render, so re-renders (cancel, expiry, regenerate) stay idempotent."""
        return f"{self.name}{self._controlled_ext()}"

    def _base_pdf_filename(self):
        """Filename of the signed base PDF that every download is watermarked
        from (download_watermarked_pdf)."""
        return f"{self.name}.pdf"

    def _deliverable_filename(self):
        """Filename of the CLEAN rendered deliverable (tags populated, no images)
        stored as a separate file so the pristine source survives. Downloaded by
        managers via download_word_document; regenerated on every render."""
        return f"{self.name}-controlled{self._controlled_ext()}"

    def _render_and_generate_pdf(self):
        """Render the controlled source file and the signed base PDF from the
        uploaded template, dispatching by file format.

        Every format produces the same two artefacts:

        1. A CLEAN deliverable in the native format (.docx/.xlsx/.vsdx) with all
           text tags populated but NO images embedded — what managers download.
        2. A signed base PDF that additionally carries the signature images and
           the QA status stamp.

        The render source is the user's uploaded attachment; the linked Word
        Template supplies only the custom-tag -> system-field mappings applied
        during the render.
        """
        source_path, field_mappings = self._resolve_render_source()

        ext = os.path.splitext(source_path)[1].lower()
        if ext not in ALLOWED_EXTENSIONS:
            frappe.throw(_("Render source must be a .docx, .xlsx, or .vsdx file."))

        soffice = self._soffice_binary()
        font = self._render_font_policy()

        with tempfile.TemporaryDirectory() as tmpdir:
            if ext == ".docx":
                clean_bytes, pdf_bytes = self._render_docx(source_path, field_mappings, soffice, tmpdir, font)
            elif ext == ".xlsx":
                clean_bytes, pdf_bytes = self._render_xlsx(source_path, field_mappings, soffice, tmpdir, font)
            else:  # .vsdx
                clean_bytes, pdf_bytes = self._render_vsdx(source_path, field_mappings, soffice, tmpdir, font)

        self._persist_render_artifacts(clean_bytes, pdf_bytes)

    def _pin_render_font(self):
        """Freeze on the document the font policy this version is approved in.

        An approved version is re-rendered later — on retirement, cancellation,
        expiry and regeneration of a missing file — and each re-render rewrites
        the deliverable, its SHA-256 and the base PDF. Reading DMS Settings at
        those points would re-set the approved content in whatever font is
        configured *then*, so the archived record would stop matching what QA
        approved. Settings are therefore read once, here, at approval;
        _render_font_policy() serves every render from the frozen values.

        A configured family that is not installed on this host is not pinned:
        LibreOffice would silently draw a substitute, so the document keeps its
        template's own fonts instead and the miss goes to the Error Log."""
        from dms.dms.doctype.dms_settings.dms_settings import is_font_installed

        policy = _document_font_policy()
        family = policy["family"] if policy else ""
        if family and not is_font_installed(family):
            frappe.log_error(
                f"Document font '{family}' is enforced in DMS Settings but is not "
                f"installed on this host, so {self.name} was approved in its "
                f"template's own fonts. Install the font in every container that "
                f"runs soffice (check with: fc-list : family).",
                "DMS: document font",
            )
            family = ""
        self.db_set(
            {
                "render_font_family": family,
                "render_preserve_symbol_fonts": 1 if family and policy["preserve_symbols"] else 0,
            },
            update_modified=False,
        )

    def _render_font_policy(self):
        """``{"family", "preserve_symbols"}`` for rendering THIS version — the
        values pinned at approval, never the live DMS Settings — or None for the
        template's own fonts (approved with enforcement off, or before 2.7.0;
        2.7.0 approvals are backfilled by patches/v2_7_1/pin_render_font.py).

        Logs, but does not block, when the pinned family is missing on this
        host: refusing would leave an expired document active or a retired one
        unstamped, which is worse than a PDF drawn in a substitute font."""
        family = (self.render_font_family or "").strip()
        if not family:
            return None

        from dms.dms.doctype.dms_settings.dms_settings import is_font_installed

        if not is_font_installed(family):
            frappe.log_error(
                f"{self.name} was approved in '{family}', which is not installed on "
                f"this host: its re-rendered PDF uses a substitute font. Install the "
                f"font in every container that runs soffice.",
                "DMS: document font",
            )
        return {"family": family, "preserve_symbols": bool(cint(self.render_preserve_symbol_fonts))}

    def _persist_render_artifacts(self, clean_bytes, pdf_bytes):
        """Common tail for every format: store the clean deliverable as its OWN
        file (leaving the pristine source template untouched) and replace the
        signed base PDF.

        Critically, this does NOT overwrite ``attachment_file`` / the source
        template — that immutability is what lets cancel, expiry and download-time
        regeneration re-render from a still-tagged template. The clean deliverable
        lives at ``_deliverable_filename()`` and is served by download_word_document.

        Both go to the DMS storage (not File rows), so neither can be fetched
        around the watermark or the managers-only Word download."""
        storage.put(self.name, self._deliverable_filename(), clean_bytes)

        # SHA-256 reflects the deliverable (clean) bytes, not the signed PDF.
        self.db_set(
            "file_integrity_hash",
            hashlib.sha256(clean_bytes).hexdigest(),
            update_modified=False,
        )

        storage.put(self.name, self._base_pdf_filename(), pdf_bytes)

    def _soffice_binary(self):
        soffice = shutil.which("soffice") or shutil.which("libreoffice")
        if not soffice:
            frappe.throw(_("LibreOffice (soffice) is not installed on the server. Cannot generate PDF."))
        return soffice

    def _convert_to_pdf(self, soffice, src_path, tmpdir):
        """Convert ``src_path`` to PDF via LibreOffice into ``tmpdir`` and return
        the PDF bytes. Shared by every format's render pipeline.

        Each run gets a private ``UserInstallation`` profile: concurrent soffice
        processes sharing the default profile exit 0 without producing output."""
        profile_dir = os.path.join(tmpdir, ".lo-profile")
        os.makedirs(profile_dir, exist_ok=True)
        # Its own process group: the soffice launcher forks soffice.bin, and a
        # timeout that killed only the launcher would leave a hung soffice.bin
        # behind on every stuck conversion.
        proc = subprocess.Popen(
            [
                soffice,
                "--headless",
                f"-env:UserInstallation=file://{profile_dir}",
                "--convert-to",
                "pdf",
                "--outdir",
                tmpdir,
                src_path,
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        try:
            stdout, stderr = proc.communicate(timeout=180)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.communicate()
            frappe.throw(_("PDF conversion timed out."))
        if proc.returncode != 0:
            frappe.log_error(
                title="GMP Document: PDF conversion failed",
                message=(stderr or b"").decode("utf-8", errors="ignore"),
            )
            frappe.throw(_("PDF conversion failed. Check Error Log for details."))

        stem = os.path.splitext(os.path.basename(src_path))[0]
        generated_pdf = os.path.join(tmpdir, f"{stem}.pdf")
        if not os.path.exists(generated_pdf):
            # soffice also exits 0 when it has no import/export filter for the
            # source format (e.g. libreoffice-calc/-draw not installed), so
            # capture its output — the real reason is only ever printed there.
            frappe.log_error(
                title="GMP Document: PDF conversion produced no output",
                message="\n".join(
                    part
                    for part in (
                        f"binary: {soffice}",
                        f"source: {os.path.basename(src_path)}",
                        (stdout or b"").decode("utf-8", errors="ignore"),
                        (stderr or b"").decode("utf-8", errors="ignore"),
                    )
                    if part
                ),
            )
            frappe.throw(_("PDF was not generated by LibreOffice. Check Error Log for details."))
        with open(generated_pdf, "rb") as fh:
            return fh.read()

    def _signature_paths(self):
        """``{template_tag: absolute_image_path}`` for every signature the
        current state resolves — the single source used by BOTH render paths
        (docxtpl's InlineImage pass and the xlsx/vsdx image overlay), so the
        two can never drift apart. Tags that resolve to nothing are omitted,
        which is what makes an unsigned stage render as empty space.

        Priority per stage:
          1. the person the stage was performed ON BEHALF OF — a delegated
             approval prints the assigned approver's signature block, with the
             delegation disclosed by the *_on_behalf_of_name tags beside it;
          2. the actual actor;
          3. the assigned role-holder — a step performed by someone else may
             leave the actor without a signature, and without this fallback
             nothing would render at all.
        Supervisor and CEO prefer the snapshot frozen on the document when the
        stage completed; their live lookup only serves documents approved
        before those fields existed."""
        paths = {
            "preparer_signature": _resolve_signature_path(self.prepared_by),
            "supervisor_signature": (
                _signature_path_from_url(self.supervisor_signature)
                or _resolve_signature_path(
                    self.supervisor_on_behalf_of or self.supervisor_approved_by or self.supervisor
                )
            ),
            "reviewer_signature": (
                _resolve_signature_path(self.reviewer_on_behalf_of)
                or _resolve_signature_path(self.reviewed_by)
                or _resolve_signature_path(self.reviewer)
            ),
            "qa_signature": (
                _resolve_signature_path(self.qa_approver_on_behalf_of)
                or _resolve_signature_path(self.approved_by)
                or _resolve_signature_path(self.qa_approver)
            ),
            "ceo_signature": (
                _signature_path_from_url(self.ceo_signature) or _resolve_signature_path(self.ceo)
            ),
        }
        return {tag: path for tag, path in paths.items() if path}

    def _resolve_render_images(self, field_mappings=None):
        """Map of ``{tag: absolute_png_path}`` for the image placeholders, from
        current state — the QA status stamp plus every resolved signature.
        User-defined aliases (custom_tag -> an image system_field) are
        propagated so an aliased image tag resolves in xlsx/vsdx too."""
        images = {}
        stamp = self._resolve_stamp_path()
        if stamp:
            images["qa_stamp"] = stamp
        images.update(self._signature_paths())
        for row in (field_mappings or []):
            alias = (row.custom_tag or "").strip()
            if alias and row.system_field in images:
                images[alias] = images[row.system_field]
        return images

    def _enforce_font_on(self, path, font):
        """Rewrite every font reference in a rendered .docx/.vsdx to the family
        pinned on this version (``font``, from _render_font_policy), so the
        output is standardised regardless of what the template author chose.

        Runs after the template render and before the PDF conversion, so both
        the distributed source file and the PDF come out in the same font.
        Never fatal: a font pass that fails leaves a document in the template's
        own font — the rewrite only replaces the file once it is complete — which
        is strictly better than blocking an approval."""
        if not font:
            return
        try:
            if path.lower().endswith(".docx"):
                enforce_docx_font(path, font["family"], font["preserve_symbols"])
            elif path.lower().endswith(".vsdx"):
                enforce_vsdx_font(path, path, font["family"], font["preserve_symbols"])
        except Exception:
            frappe.log_error(
                frappe.get_traceback(),
                f"GMP Document: font enforcement failed for {os.path.basename(path)}",
            )

    def _render_docx(self, source_path, field_mappings, soffice, tmpdir, font):
        """DOCX: two docxtpl passes (clean deliverable + with-images source)."""
        clean_path = os.path.join(tmpdir, f"{self.name}.docx")
        try:
            clean_template = DocxTemplate(source_path)
            _render_docx_template(
                clean_template, self._build_template_context(field_mappings=field_mappings)
            )
            clean_template.save(clean_path)
        except Exception:
            frappe.log_error(
                frappe.get_traceback(),
                "GMP Document: Word template render (clean) failed",
            )
            frappe.throw(_("Failed to render Word template. Check Error Log for details."))

        sig_path = os.path.join(tmpdir, f"{self.name}-with-signatures.docx")
        try:
            sig_template = DocxTemplate(source_path)
            sig_context = self._build_template_context(
                template_for_images=sig_template, field_mappings=field_mappings
            )
            _render_docx_template(sig_template, sig_context)
            sig_template.save(sig_path)
        except Exception:
            frappe.log_error(
                frappe.get_traceback(),
                "GMP Document: Word template render (with signatures) failed",
            )
            frappe.throw(_("Failed to render Word template with signatures. Check Error Log."))

        # Both files: the clean .docx is distributed to authors, so it must
        # carry the standard font too — not just the PDF people read.
        self._enforce_font_on(clean_path, font)
        self._enforce_font_on(sig_path, font)

        pdf_bytes = self._convert_to_pdf(soffice, sig_path, tmpdir)
        with open(clean_path, "rb") as fh:
            return fh.read(), pdf_bytes

    def _render_xlsx(self, source_path, field_mappings, soffice, tmpdir, font):
        """XLSX: openpyxl renders text tags per cell; images are anchored as real
        pictures in the PDF-source pass. Calc rasterises anchored images on PDF
        export, so the stamp/signatures need no post-overlay."""
        from .format_renderers import render_xlsx

        text_context = self._build_template_context(field_mappings=field_mappings)
        clean_path = os.path.join(tmpdir, f"{self.name}.xlsx")
        img_path = os.path.join(tmpdir, f"{self.name}-with-images.xlsx")
        try:
            render_xlsx(source_path, clean_path, text_context, images={}, font=font)
            render_xlsx(
                source_path, img_path, text_context,
                images=self._resolve_render_images(field_mappings),
                font=font,
            )
        except Exception:
            frappe.log_error(frappe.get_traceback(), "GMP Document: Excel render failed")
            frappe.throw(_("Failed to render Excel template. Check Error Log for details."))

        pdf_bytes = self._convert_to_pdf(soffice, img_path, tmpdir)
        with open(clean_path, "rb") as fh:
            return fh.read(), pdf_bytes

    def _render_vsdx(self, source_path, field_mappings, soffice, tmpdir, font):
        """VSDX: render text tags in the page XML (no in-package image embedding);
        the QA stamp is overlaid onto the converted PDF. The single text render
        is both the deliverable and the PDF source since no images are baked in."""
        from .format_renderers import render_vsdx, stamp_pdf

        text_context = self._build_template_context(field_mappings=field_mappings)
        clean_path = os.path.join(tmpdir, f"{self.name}.vsdx")
        try:
            render_vsdx(source_path, clean_path, text_context)
        except Exception:
            frappe.log_error(frappe.get_traceback(), "GMP Document: Visio render failed")
            frappe.throw(_("Failed to render Visio template. Check Error Log for details."))

        self._enforce_font_on(clean_path, font)

        pdf_bytes = self._convert_to_pdf(soffice, clean_path, tmpdir)

        stamp = self._resolve_stamp_path()
        if stamp:
            # Overlay failure must not sink the whole submit — log and ship the
            # unstamped PDF; the stamp can be regenerated on the server.
            try:
                pdf_bytes = stamp_pdf(pdf_bytes, [{**VSDX_STAMP_PLACEMENT, "image": stamp}])
            except Exception:
                frappe.log_error(
                    frappe.get_traceback(),
                    "GMP Document: Visio PDF stamp overlay failed",
                )

        with open(clean_path, "rb") as fh:
            return fh.read(), pdf_bytes

    def _resolve_render_source(self):
        """Return (source_template_path, field_mappings) for the render.

        The render source is the immutable pristine template that
        ``attachment_file`` points to (never overwritten by a render), so every
        re-render still sees the ``{{ tags }}`` needed to place text, signatures
        and the QA stamp. The linked Word Template contributes only its tag
        mappings (custom_tag -> system_field); it is mandatory, so mappings are
        always read from it."""
        template = frappe.get_doc("GMP Word Template", self.word_template)
        mappings = list(template.field_mappings or [])
        try:
            source_path = storage.local_path(self.name, self._source_filename())
        except storage.StoredFileMissing:
            if not _adopt_legacy_files(self):
                frappe.throw(
                    _("The source template of {0} is missing: upload it again.").format(self.name)
                )
            source_path = storage.local_path(self.name, self._source_filename())
        return source_path, mappings

    def _build_template_context(self, template_for_images=None, field_mappings=None):
        """Context dict consumed by docxtpl. Every editable GMP Document
        field is exposed as a Jinja variable so users can place any
        ``{{ field_name }}`` in the .docx template.

        Signature variables (preparer_signature, reviewer_signature,
        qa_signature) render as empty strings unless ``template_for_images``
        is supplied — in which case they become InlineImage objects sized
        to SIGNATURE_WIDTH_MM.

        ``field_mappings`` (GMP Template Field Mapping rows) add user-defined
        aliases: each row copies the value of its ``system_field`` to a
        ``custom_tag`` key, so a template authored with ``{{ my_title }}`` can
        be fed by the system ``document_name_en`` field. Aliases are additive —
        native ``{{ field_name }}`` tags keep working."""

        # Every user the context names, looked up in one query.
        names = _full_names(self.get(field) for field in _CONTEXT_USER_FIELDS)

        def user_full_name(user_id):
            return (names.get(user_id) or user_id) if user_id else ""

        def employee_full_name(emp_id):
            if not emp_id:
                return ""
            return frappe.db.get_value("Employee", emp_id, "employee_name") or emp_id

        def department_full_name(dept):
            if not dept:
                return ""
            return frappe.db.get_value("Department", dept, "department_name") or dept

        context = {
            # ----- identifiers -----
            "docname": self.name or "",
            "name": self.name or "",
            # ----- names -----
            "document_name_fa": self.document_name_fa or "",
            "document_name_en": self.document_name_en or "",
            # ----- classification -----
            "document_type": document_type_label(self.document_type),
            "document_type_code": self.document_type or "",
            "department": self.department or "",
            "department_name": department_full_name(self.department),
            "document_owner": self.document_owner or "",
            "document_owner_name": employee_full_name(self.document_owner),
            "gmp_impact": self.gmp_impact or "",
            "validity_period": self.validity_period or "",
            # ----- lifecycle -----
            "effective_date": cstr(self.effective_date) if self.effective_date else "",
            "expiry_date": cstr(self.expiry_date) if self.expiry_date else "",
            "next_revision_date": cstr(self.next_revision_date) if self.next_revision_date else "",
            # ----- versioning -----
            "version_number": cint(self.version_number),
            "is_active": int(bool(self.is_active)),
            "requires_training": int(bool(self.requires_training)),
            # ----- change control -----
            "reason_for_change": self.reason_for_change or "",
            # ----- workflow assignments -----
            "prepared_by": self.prepared_by or "",
            "prepared_by_name": user_full_name(self.prepared_by),
            "supervisor": self.supervisor or "",
            "supervisor_name": user_full_name(self.supervisor),
            "reviewer": self.reviewer or "",
            "reviewer_name": user_full_name(self.reviewer),
            "qa_supervisor": self.qa_supervisor or "",
            "qa_supervisor_name": user_full_name(self.qa_supervisor),
            "regulatory_manager": self.regulatory_manager or "",
            "regulatory_manager_name": user_full_name(self.regulatory_manager),
            "qa_approver": self.qa_approver or "",
            "qa_approver_name": user_full_name(self.qa_approver),
            "ceo": self.ceo or "",
            "ceo_name": self.ceo_name or "",
            # ----- workflow actuals -----
            "reviewed_by": self.reviewed_by or "",
            "reviewed_by_name": user_full_name(self.reviewed_by),
            "reviewed_on": cstr(self.reviewed_on) if self.reviewed_on else "",
            "approved_by": self.approved_by or "",
            "approved_by_name": user_full_name(self.approved_by),
            "approved_on": cstr(self.approved_on) if self.approved_on else "",
            "workflow_status": self.workflow_status or "",
            # ----- approval timeline -----
            # One Date per stage plus current_date, which is resolved at render
            # time rather than stored: it is the date the copy in the reader's
            # hand was produced, which is exactly what a "printed on" box means.
            "preparer_date": cstr(self.preparer_date) if self.preparer_date else "",
            "supervisor_date": cstr(self.supervisor_date) if self.supervisor_date else "",
            "reviewer_date": cstr(self.reviewer_date) if self.reviewer_date else "",
            "qa_supervisor_date": cstr(self.qa_supervisor_date) if self.qa_supervisor_date else "",
            "regulatory_date": cstr(self.regulatory_date) if self.regulatory_date else "",
            "manager_date": cstr(self.manager_date) if self.manager_date else "",
            "qa_approver_date": cstr(self.qa_approver_date) if self.qa_approver_date else "",
            "ceo_date": cstr(self.ceo_date) if self.ceo_date else "",
            "publish_date": cstr(self.publish_date) if self.publish_date else "",
            "current_date": today(),
            # ----- delegated approvals -----
            # Empty unless a proxy approver acted, so a template can print
            # "on behalf of {{ ..._on_behalf_of_name }}" under the signature and
            # simply collapse to nothing on a normally-approved document.
            "supervisor_on_behalf_of_name": user_full_name(self.supervisor_on_behalf_of),
            "reviewer_on_behalf_of_name": user_full_name(self.reviewer_on_behalf_of),
            "qa_supervisor_on_behalf_of_name": user_full_name(self.qa_supervisor_on_behalf_of),
            "regulatory_on_behalf_of_name": user_full_name(self.regulatory_on_behalf_of),
            "manager_on_behalf_of_name": user_full_name(self.manager_on_behalf_of),
            "qa_approver_on_behalf_of_name": user_full_name(self.qa_approver_on_behalf_of),
            # ----- signatures (default: empty for clean DOCX) -----
            "preparer_signature": "",
            "supervisor_signature": "",
            "reviewer_signature": "",
            "qa_signature": "",
            "ceo_signature": "",
            # ----- QA status stamp (default: empty for clean DOCX) -----
            "qa_stamp": "",
        }

        if template_for_images is not None:
            for key, path in self._signature_paths().items():
                context[key] = InlineImage(
                    template_for_images, path, width=Mm(SIGNATURE_WIDTH_MM)
                )

            # QA status stamp — approved while active, rejected once obsolete.
            stamp_path = self._resolve_stamp_path()
            if stamp_path:
                context["qa_stamp"] = InlineImage(
                    template_for_images, stamp_path, width=Mm(STAMP_WIDTH_MM)
                )

        # Apply user-defined aliases last so a custom tag can mirror any
        # resolved system value — text fields, the *_name lookups above, or a
        # *_signature InlineImage (so {{ my_sig }} can map to a signature).
        for row in (field_mappings or []):
            tag = (row.custom_tag or "").strip()
            if tag and row.system_field in context:
                context[tag] = context[row.system_field]

        return context

    def _resolve_stamp_path(self):
        """Absolute path to the QA status stamp for the current state, or None.

        - Obsolete (cancelled or auto-expired -> is_active == 0): rejected stamp.
        - Active & QA-approved (approved_by set): approved stamp.
        - Otherwise (draft, not yet approved): no stamp.

        Only ever consulted in the with-images render pass, so the clean
        deliverable .docx stays stamp-free — the stamp lives only in the signed
        base PDF, mirroring how signatures are handled."""
        if _is_pending_effective(self):
            # Future-dated but QA-approved: a re-render while pending must keep
            # the approved stamp, not the rejected one is_active=0 would imply.
            path = _stamp_asset_path(STAMP_APPROVED)
        elif not self.is_active:
            path = _stamp_asset_path(STAMP_REJECTED)
        elif self.approved_by:
            path = _stamp_asset_path(STAMP_APPROVED)
        else:
            return None
        if not os.path.exists(path):
            frappe.log_error(
                f"QA stamp asset missing: {path}",
                "GMP Document: stamp asset not found",
            )
            return None
        return path


def _stamp_asset_path(filename):
    """Absolute path to a packaged QA stamp image (dms/stamps/<filename>)."""
    return frappe.get_app_path("dms", "stamps", filename)


def document_type_label(code):
    """Human label for a GMP Document Type code (the link stores the code, which
    is the master's name). Falls back to the code itself if unresolved."""
    if not code:
        return ""
    return frappe.db.get_value("GMP Document Type", code, "type_name") or code


@frappe.whitelist()
def get_template_field_catalog():
    """Mappable system fields for the GMP Word Template mapping UI.

    Returns the catalog as [{"value": key, "label": label}] so the client can
    populate the `system_field` Select from a single Python source of truth,
    keeping it in lockstep with _build_template_context()."""
    return [{"value": key, "label": label} for key, label in TEMPLATE_FIELDS]


def _render_docx_template(template, context):
    """Render an uploaded .docx template.

    The file IS the Jinja template, and its author is the preparer. Sandboxed,
    so a tag hidden in it (white text, a field code) cannot reach Python
    internals — ``{{ cycler.__init__.__globals__.os... }}`` would otherwise run
    on the server at every approval and re-render. Autoescaped, so a value
    such as "Research & Development" or "pH < 7" lands as text instead of
    breaking the XML (silently dropped in the body, a failed approval in a
    header). docxtpl's InlineImage/RichText mark themselves safe."""
    template.render(context, jinja_env=SandboxedEnvironment(), autoescape=True)


def _queue_rerender(doc, what):
    """Re-render ``doc`` in a background job of its own, once the current
    transaction commits.

    Used where a status change makes the stored PDF's stamp out of date
    (superseded, cancelled, expired, activated). One job per document, so a
    daily sweep over many documents only changes statuses and cannot run into
    its own job timeout with some of them still in force past their expiry.

    Never raises: the status change must stand even if the queue is down. The
    re-render is then missing, but every download is watermarked from the live
    status, not from the stored stamp."""
    if not doc.attachment_file:
        return
    try:
        frappe.enqueue(
            "dms.dms.doctype.gmp_document.gmp_document.rerender_document",
            queue="long",
            enqueue_after_commit=True,
            now=bool(frappe.in_test),
            docname=doc.name,
            what=what,
        )
    except Exception:
        frappe.log_error(
            frappe.get_traceback(), f"GMP Document: {what} could not be queued for {doc.name}"
        )


def rerender_document(docname, what):
    """Background job: re-render one document from its current state. A failure
    is logged and its partial writes are discarded; the stored files stay as
    they were."""
    doc = frappe.get_doc("GMP Document", docname)
    if not doc.attachment_file:
        return
    frappe.db.savepoint("dms_rerender")
    try:
        doc._render_and_generate_pdf()
    except Exception:
        traceback = frappe.get_traceback()
        frappe.db.rollback(save_point="dms_rerender")
        frappe.log_error(traceback, f"GMP Document: {what} failed for {docname}")
