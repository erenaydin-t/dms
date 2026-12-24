# Copyright (c) 2026, ErenAydin - GMP DMS Module
# License: MIT
"""The watermark and footer drawn onto every downloaded PDF, and the font and
Jalali date they need."""

import hashlib
import os
from io import BytesIO

import frappe
from frappe.utils import now_datetime

from .font_enforcement import font_covers, shape_rtl
from .states import _is_pending_effective


def _document_font_policy():
    """The enforced-font policy, or None when enforcement is off/unconfigured.

    Isolated here so every render path asks the same question, and so a broken
    or missing DMS Settings can never take the render down with it — an
    unresolvable policy simply means "leave the template's own fonts alone"."""
    try:
        from dms.dms.doctype.dms_settings.dms_settings import resolve_document_font

        policy = resolve_document_font()
    except Exception:
        frappe.log_error(frappe.get_traceback(), "GMP Document: font policy lookup failed")
        return None
    return policy if policy.get("enforce") else None


def _resolve_watermark_text(doc):
    if doc.docstatus == 1 and doc.is_active:
        return "CONTROLLED COPY"
    if _is_pending_effective(doc):
        # Approved but future-dated: not obsolete, but must not read as a
        # controlled effective copy either.
        return "NOT YET EFFECTIVE"
    if not doc.is_active:
        return "OBSOLETE"
    return "DRAFT - NOT FOR USE"


def _gregorian_to_jalali(gy, gm, gd):
    """Convert a Gregorian date to the Jalali (Solar Hijri) calendar.

    Pure-python implementation of the standard `jdf` algorithm — avoids adding a
    third-party calendar dependency for a single stamp. Returns (jy, jm, jd)."""
    g_days_in_month = [0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334]
    gy2 = gy + 1 if gm > 2 else gy
    days = (
        355666
        + (365 * gy)
        + ((gy2 + 3) // 4)
        - ((gy2 + 99) // 100)
        + ((gy2 + 399) // 400)
        + gd
        + g_days_in_month[gm - 1]
    )
    jy = -1595 + (33 * (days // 12053))
    days %= 12053
    jy += 4 * (days // 1461)
    days %= 1461
    if days > 365:
        jy += (days - 1) // 365
        days = (days - 1) % 365
    if days < 186:
        jm = 1 + (days // 31)
        jd = 1 + (days % 31)
    else:
        jm = 7 + ((days - 186) // 30)
        jd = 1 + ((days - 186) % 30)
    return jy, jm, jd


def _jalali_now_stamp():
    """Current site-time as a Jalali `YYYY/MM/DD HH:MM:SS` stamp."""
    now = now_datetime()
    jy, jm, jd = _gregorian_to_jalali(now.year, now.month, now.day)
    return f"{jy:04d}/{jm:02d}/{jd:02d} {now.hour:02d}:{now.minute:02d}:{now.second:02d}"


def _register_overlay_font():
    """Register the configured font with reportlab and return (bold, regular)
    font names, falling back to ``("Helvetica-Bold", "Helvetica")``.

    Why this matters: reportlab's built-in fonts are WinAnsi-encoded and cannot
    encode Persian at all, so without a registered TTF the watermark and footer
    are limited to Latin. Registering the site's font is what allows them to be
    Persian — combined with shape_rtl(), which supplies the joining and bidi
    reportlab itself does not do.

    Registration is per-process and idempotent. reportlab's registry lives as
    long as the worker, so the font is registered under a name derived from the
    FILE (path, size, mtime), not just the family: keyed on the family alone, a
    corrected .ttf attached in DMS Settings would never replace the first file
    a worker registered. Any failure degrades to Helvetica rather than breaking
    the download."""
    policy = _document_font_policy()
    if not policy:
        return "Helvetica-Bold", "Helvetica"

    family = policy["family"]
    try:
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont

        from dms.dms.doctype.dms_settings.dms_settings import resolve_font_file

        path = resolve_font_file(family)
        if not path:
            return "Helvetica-Bold", "Helvetica"
        stat = os.stat(path)
        file_id = hashlib.sha1(f"{path}|{stat.st_size}|{stat.st_mtime_ns}".encode()).hexdigest()[:12]
        name = f"DMS {family} {file_id}"
        if name not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(TTFont(name, path))
        # One TTF, used for both weights: synthesising a bold face is not worth
        # a second font file, and the watermark is sized for impact anyway.
        return name, name
    except Exception:
        frappe.log_error(
            frappe.get_traceback(), "GMP Document: overlay font registration failed"
        )
        return "Helvetica-Bold", "Helvetica"


def _apply_watermark(pdf_path, watermark_text, footer_text=None):
    """Merge a diagonal watermark and/or a footer line onto every page.

    ``watermark_text=None`` skips the diagonal stamp (plain variant).

    Text is drawn in the font configured in DMS Settings when one is registered,
    which is what lets these strings be Persian; with no configured font they
    fall back to reportlab's built-in Helvetica and must stay WinAnsi-encodable.
    Either way the strings run through shape_rtl(), which applies the Arabic
    joining and bidi reordering reportlab does not do — without it Persian draws
    as disconnected, mirrored letterforms. A configured font that lacks a glyph
    the string needs (a Persian-only build has no Latin at all) is skipped for
    that string in favour of Helvetica: the status words must stay legible.

    The stamp size adapts to the text and page: the font is scaled so the
    string spans ~60% of the page diagonal, capped at 60pt — a long text like
    "UNCONTROLLED COPY" shrinks to fit instead of overrunning the page edges,
    while short texts ("OBSOLETE") don't balloon. Opacity is kept light so the
    document stays readable under the stamp."""
    import math

    from pypdf import PdfReader, PdfWriter
    from reportlab.lib.colors import Color
    from reportlab.pdfbase.pdfmetrics import stringWidth
    from reportlab.pdfgen import canvas

    bold_font, regular_font = _register_overlay_font()
    watermark_text = shape_rtl(watermark_text) if watermark_text else watermark_text
    footer_text = shape_rtl(footer_text) if footer_text else footer_text
    # reportlab draws a missing glyph as a blank box without complaint, so a
    # font with no Latin glyphs would print an OBSOLETE copy with no readable
    # OBSOLETE on it. Checked on the shaped text, which is what gets drawn.
    if watermark_text and not font_covers(bold_font, watermark_text):
        bold_font = "Helvetica-Bold"
    if footer_text and not font_covers(regular_font, footer_text):
        regular_font = "Helvetica"

    def draw_overlay(width, height):
        overlay_buffer = BytesIO()
        c = canvas.Canvas(overlay_buffer, pagesize=(width, height))
        if watermark_text:
            font_size = 60.0
            max_span = math.hypot(width, height) * 0.60
            text_span = stringWidth(watermark_text, bold_font, font_size)
            if text_span > max_span:
                font_size *= max_span / text_span
            c.saveState()
            c.translate(width / 2, height / 2)
            c.rotate(math.degrees(math.atan2(height, width)))
            c.setFillColor(Color(0.85, 0.10, 0.10, alpha=0.15))
            c.setFont(bold_font, font_size)
            c.drawCentredString(0, -font_size / 3, watermark_text)
            c.restoreState()

        if footer_text:
            c.saveState()
            c.setFillColor(Color(0.20, 0.20, 0.20, alpha=0.85))
            c.setFont(regular_font, 8)
            c.drawCentredString(width / 2, 18, footer_text)
            c.restoreState()

        c.save()
        overlay_buffer.seek(0)
        return PdfReader(overlay_buffer).pages[0]

    # Drawn once per page size, not per page: with an embedded font every
    # overlay would carry its own font subset.
    overlays = {}
    merged = PdfWriter()
    for source_page in PdfReader(pdf_path).pages:
        # Merged on the writer's page: pypdf 7 refuses to modify a reader's.
        page = merged.add_page(source_page)
        size = (float(page.mediabox.width), float(page.mediabox.height))
        if size not in overlays:
            overlays[size] = draw_overlay(*size)
        page.merge_page(overlays[size])
        page.compress_content_streams()  # a merge leaves them uncompressed

    # Copied page by page into a new writer, which takes along only what the
    # pages use: pypdf before 6.21 keeps every pre-merge content stream too.
    writer = PdfWriter()
    for page in merged.pages:
        writer.add_page(page)

    output = BytesIO()
    writer.write(output)
    return output.getvalue()
