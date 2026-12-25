# Copyright (c) 2026, ErenAydin - GMP DMS Module
# License: MIT
"""The illustrated user manual (dms/manual/<language>/*.md, pictures in
dms/public/manual).

It is shown in the Document Center under Help, and when the Frappe Wiki app is
on the site it is published there as well: on install, on migrate, and when
Wiki is installed later. The wiki copy belongs to the site: a page that was
edited there is never overwritten, one that was deleted is not created again."""

import hashlib
import json
import os
import re

import frappe
from frappe.utils import cint

LANGUAGE = "fa"
WIKI_ROUTE = "dms-help"
WIKI_SPACE = "راهنمای سامانه مدیریت اسناد"
# {slug: hash of the text this app last wrote to the wiki}
_PUBLISHED = "dms_manual_in_wiki"


def get_pages():
    """The pages in order: slug, title and Markdown without the title line."""
    folder = frappe.get_app_path("dms", "manual", LANGUAGE)
    pages = []
    for filename in sorted(os.listdir(folder)):
        if not filename.endswith(".md"):
            continue
        with open(os.path.join(folder, filename), encoding="utf-8") as f:
            title, content = f.read().split("\n", 1)
        # Relative in the source, so that the pictures also show on GitHub.
        content = content.replace("../../public/manual/", "/assets/dms/manual/")
        pages.append(
            frappe._dict(
                slug=re.sub(r"^\d+-", "", filename[:-3]),
                title=title.lstrip("# ").strip(),
                content=content.strip() + "\n",
            )
        )
    return pages


def get_wiki_url():
    """Address of the wiki copy, or None when there is none."""
    if not _has_wiki():
        return None
    published = frappe.db.get_value("Wiki Space", {"route": WIKI_ROUTE}, "is_published")
    return f"/{WIKI_ROUTE}/{get_pages()[0].slug}" if cint(published) else None


def after_app_install(app_name):
    if app_name == "wiki":
        publish_to_wiki()


def publish_to_wiki():
    """Never stops an install or migrate: the manual is also in the app."""
    if not _has_wiki():
        return
    frappe.db.savepoint("dms_manual")
    try:
        _publish()
    except Exception:
        frappe.db.rollback(save_point="dms_manual")
        frappe.log_error(title="DMS: the user manual could not be published to the Wiki")


def _has_wiki():
    # "Wiki Document" is the page doctype since Wiki 3.
    return bool(frappe.db.exists("DocType", "Wiki Document"))


def _publish():
    published = json.loads(frappe.db.get_global(_PUBLISHED) or "{}")
    root = frappe.db.get_value("Wiki Space", {"route": WIKI_ROUTE}, "root_group")
    if not root:
        if published:
            return  # the site removed the manual
        space = frappe.new_doc("Wiki Space")
        space.update({"space_name": WIKI_SPACE, "route": WIKI_ROUTE, "is_published": 1})
        root = space.insert(ignore_permissions=True).root_group

    for index, page in enumerate(get_pages(), start=1):
        name = frappe.db.get_value("Wiki Document", {"route": f"{WIKI_ROUTE}/{page.slug}", "is_group": 0})
        if name:
            doc = frappe.get_doc("Wiki Document", name)
            if published.get(page.slug) != _hash(doc.content):
                continue  # edited on the site, or not ours
            if (doc.title, _hash(doc.content)) == (page.title, _hash(page.content)):
                continue
        elif page.slug in published:
            continue  # deleted on the site
        else:
            doc = frappe.new_doc("Wiki Document")
            doc.update(
                {
                    "parent_wiki_document": root,
                    "slug": page.slug,
                    "route": f"{WIKI_ROUTE}/{page.slug}",
                    "sort_order": index,
                    "is_published": 1,
                    # Wiki 3.0; later versions show a space without roles to
                    # logged-in users only.
                    "is_private": 1,
                }
            )
        doc.update({"title": page.title, "content": page.content})
        doc.save(ignore_permissions=True)
        published[page.slug] = _hash(doc.content)
    frappe.db.set_global(_PUBLISHED, json.dumps(published))


def _hash(text):
    return hashlib.sha256((text or "").strip().encode()).hexdigest()
