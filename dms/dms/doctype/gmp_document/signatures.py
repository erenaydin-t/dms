# Copyright (c) 2026, ErenAydin - GMP DMS Module
# License: MIT
"""Finding a user's signature image: User -> Employee -> File."""

import os

import frappe
from frappe import _

from dms.dms import storage

from .states import ALLOWED_SIGNATURE_EXTENSIONS


@frappe.whitelist()
def check_signature(user):
    """Client-side pre-check for the Reviewer / QA Approver fields: report
    whether ``user`` has a usable signature image. Returns
    {"ok": bool, "message": str}. The authoritative enforcement is
    GMPDocument._validate_signatures() on save/submit."""
    if not user:
        return {"ok": True, "message": ""}
    issue = _signature_issue(user)
    if not issue:
        return {"ok": True, "message": ""}
    full_name = frappe.db.get_value("User", user, "full_name") or user
    return {"ok": False, "message": _("{0} has no usable signature: {1}.").format(full_name, issue)}


def _signature_issue(user_email):
    """Return a short, human-readable reason ``user_email`` has no usable
    signature image, or None if the user has a valid one.

    Mirrors _resolve_signature_path's resolution (Employee.user_id ->
    custom_signature_image -> a PNG/JPG/JPEG File, on disk or in the S3 bucket)
    but returns a message instead of logging, so it can drive save-time
    validation and the client-side pre-check. Used by
    GMPDocument._validate_signatures and check_signature."""
    if not user_email:
        return _("no user is selected")

    employees = frappe.get_all(
        "Employee",
        filters={"user_id": user_email},
        fields=["name", "status", "custom_signature_image"],
        order_by="modified desc",
    )
    if not employees:
        return _("no Employee record is linked to this user")

    def _rank(emp):
        has_sig = 1 if (emp.custom_signature_image or "").strip() else 0
        is_active = 1 if (emp.status or "") == "Active" else 0
        return (has_sig, is_active)

    employees.sort(key=_rank, reverse=True)
    sig_url = (employees[0].custom_signature_image or "").strip()
    if not sig_url:
        return _("the linked Employee has no signature image uploaded")

    file_name = frappe.db.get_value("File", {"file_url": sig_url}, "name")
    if not file_name:
        return _("the signature file record is missing")

    file_doc = frappe.get_doc("File", file_name)
    if not (file_doc.file_name or file_doc.file_url or "").lower().endswith(
        ALLOWED_SIGNATURE_EXTENSIONS
    ):
        return _("the signature must be a PNG, JPG or JPEG image")
    # A file in the bucket is not fetched on every save; a local one is checked.
    if not storage.is_s3_file(file_doc) and not os.path.exists(file_doc.get_full_path()):
        return _("the signature image is missing on disk")
    return None


def _resolve_signature_path(user_email):
    """A local path holding a user's signature image, or None.

    Thin wrapper over _resolve_signature_file for the render paths, which only
    ever need a path: the file itself, or a cached copy of one in the bucket."""
    signature = _resolve_signature_file(user_email)
    if not signature:
        return None
    try:
        return storage.frappe_file_path(signature.file)
    except Exception:
        frappe.log_error(
            f"Could not read signature {signature.url} for {user_email}\n{frappe.get_traceback()}",
            "GMP Document signature lookup",
        )
        return None


def _signature_path_from_url(file_url):
    """The on-disk path behind a stored signature URL, or None.

    Used for the snapshotted `*_signature` fields: they hold the URL of the
    image that was in force when a stage was completed, and the render needs
    the file it points at. Returns None (rather than throwing) when the File
    row or the image itself has since gone, so the render degrades the same way
    a never-uploaded signature does. A snapshot whose bytes no longer match
    their checksum is refused (StoredFileIntegrityError), never rendered."""
    stored = storage.parse_file_url(file_url)
    if not stored or not stored[1].lower().endswith(ALLOWED_SIGNATURE_EXTENSIONS):
        return None
    try:
        return storage.local_path(*stored)
    except storage.StoredFileMissing:
        return None


def _resolve_signature_file(user_email):
    """Return frappe._dict(url=..., file=<File>) for a user's signature, or
    None.

    Resolution chain:
        User (user_email) -> Employee.user_id -> Employee.custom_signature_image
        -> File.file_url -> the File (on the local disk or in the S3 bucket)

    A user can be linked to more than one Employee (rehire, a prior Left/
    Inactive record, or a duplicate). A bare get_value() returns an arbitrary
    row with no ordering guarantee, which is why a signature can appear in one
    render and vanish in the next. We resolve deterministically instead:
    prefer an Employee that actually has a signature, then an Active one, with
    a stable most-recently-modified tiebreak.

    Each failure branch writes to the Error Log so a missing signature on a
    rendered PDF is diagnosable without silent data loss.
    """
    if not user_email:
        return None

    log_title = "GMP Document signature lookup"

    employees = frappe.get_all(
        "Employee",
        filters={"user_id": user_email},
        fields=["name", "status", "custom_signature_image"],
        order_by="modified desc",
    )
    if not employees:
        frappe.log_error(
            title=log_title,
            message=(
                f"No Employee record is linked to user '{user_email}'. "
                f"Set Employee.user_id to that user to enable a signature on rendered PDFs."
            ),
        )
        return None

    # Stable sort keeps the modified-desc order within ties; key ranks an
    # Employee with a signature above one without, and Active above the rest.
    def _rank(emp):
        has_sig = 1 if (emp.custom_signature_image or "").strip() else 0
        is_active = 1 if (emp.status or "") == "Active" else 0
        return (has_sig, is_active)

    employees.sort(key=_rank, reverse=True)
    emp = employees[0]
    employee_name = emp.name
    sig_url = (emp.custom_signature_image or "").strip()
    if not sig_url:
        frappe.log_error(
            title=log_title,
            message=(
                f"User '{user_email}' has {len(employees)} linked Employee record(s) "
                f"but none has a 'custom_signature_image' uploaded."
            ),
        )
        return None

    file_name = frappe.db.get_value("File", {"file_url": sig_url}, "name")
    if not file_name:
        frappe.log_error(
            title=log_title,
            message=(
                f"No File record matches Employee {employee_name}'s "
                f"signature URL '{sig_url}'."
            ),
        )
        return None

    file_doc = frappe.get_doc("File", file_name)
    if not (file_doc.file_name or file_doc.file_url or "").lower().endswith(
        ALLOWED_SIGNATURE_EXTENSIONS
    ):
        frappe.log_error(
            title=log_title,
            message=(
                f"Employee {employee_name} signature must be one of "
                f"{', '.join(ALLOWED_SIGNATURE_EXTENSIONS)} — got '{file_doc.file_name}'."
            ),
        )
        return None

    if not storage.is_s3_file(file_doc) and not os.path.exists(file_doc.get_full_path()):
        frappe.log_error(
            title=log_title,
            message=(
                f"Employee {employee_name} signature missing on disk: {file_doc.get_full_path()}"
            ),
        )
        return None

    return frappe._dict(url=sig_url, file=file_doc)
