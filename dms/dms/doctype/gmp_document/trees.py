# Copyright (c) 2026, ErenAydin - GMP DMS Module
# License: MIT
"""Read-only trees: Department -> Type -> document, and the reference graph."""

import frappe
from frappe import _
from frappe.query_builder.functions import Count
from frappe.utils import cint

from .permissions import _visibility_scope
from .states import _is_pending_effective


# Upper bound on get_document_reference_tree recursion, so a hand-crafted depth
# argument over the whitelisted endpoint can't drive runaway traversal of a
# large/dense reference graph. Per-path cycle detection prevents loops; this
# caps how deep any single path is expanded.
MAX_REFERENCE_TREE_DEPTH = 10


@frappe.whitelist()
def get_dms_tree_children(parent=None):
    """Hierarchical data for the GMP Document Tree page.

    Levels:
        Root       -> Department (with submitted document count)
        Department -> Document Type (with submitted document count)
        Doc Type   -> latest submitted version per document family

    Honours the same department scope as the list view (see _visibility_scope):
    restricted members only see their department's approved, active documents;
    unrestricted roles see everything submitted."""
    # The endpoint is whitelisted; gate it on the GMP Document read role so a
    # user who happens to be linked to an Employee/department but has no GMP
    # read permission can't enumerate document names/counts via the tree.
    frappe.has_permission("GMP Document", "read", throw=True)

    parent = (parent or "").strip()
    allowed_depts, active_only = _visibility_scope()

    def base_filters(extra=None):
        f = {"docstatus": 1}
        if active_only:
            f["is_active"] = 1
        if extra:
            f.update(extra)
        return f

    def dept_allowed(dept):
        return allowed_depts is None or dept in allowed_depts

    def counts_by(fieldname, extra=None):
        """``[(value, number of documents)]`` in one grouped query, sorted."""
        table = frappe.qb.DocType("GMP Document")
        query = frappe.qb.from_(table).select(table[fieldname], Count(table.name)).groupby(table[fieldname])
        for field, value in base_filters(extra).items():
            query = query.where(table[field] == value)
        return sorted((value, count) for value, count in query.run() if value)

    if not parent:
        return [
            {"value": f"Dept::{dept}", "title": f"{dept} ({count})", "expandable": 1}
            for dept, count in counts_by("department")
            if dept_allowed(dept)
        ]

    if parent.startswith("Dept::"):
        dept = parent[len("Dept::"):]
        if not dept_allowed(dept):
            return []
        types = counts_by("document_type", {"department": dept})
        labels = {
            row.name: row.type_name
            for row in frappe.get_all(
                "GMP Document Type",
                filters={"name": ["in", [dtype for dtype, _count in types]]},
                fields=["name", "type_name"],
            )
        } if types else {}
        return [
            {
                "value": f"Type::{dept}::{dtype}",
                "title": f"{labels.get(dtype) or dtype} ({count})",
                "expandable": 1,
            }
            for dtype, count in types
        ]

    if parent.startswith("Type::"):
        rest = parent[len("Type::"):]
        if "::" not in rest:
            return []
        dept, dtype = rest.split("::", 1)
        if not dept_allowed(dept):
            return []

        docs = frappe.get_all(
            "GMP Document",
            filters=base_filters({"department": dept, "document_type": dtype}),
            fields=["name", "version_number", "document_name_en", "is_active", "docstatus", "workflow_status"],
        )

        def rank(d):
            # The version in force wins; failing that, the newest. Picking the
            # highest version alone would show an approved revision that waits
            # for its effective date — and hide the version actually in force.
            return (cint(d.is_active), int(d.version_number or 0))

        latest = {}
        for d in docs:
            # Logical base = the ID without the trailing version segment
            # ([Dept]-[Type]-[Number]), so every version collapses to one node.
            base = d.name.rsplit("-", 1)[0]
            if base not in latest or rank(d) > rank(latest[base]):
                latest[base] = d

        nodes = []
        for d in sorted(latest.values(), key=lambda x: x.name):
            title = d.name
            if d.document_name_en:
                title += f"  —  {d.document_name_en}"
            if d.is_active:
                indicator, color = "ACTIVE", "green"
            elif _is_pending_effective(d):
                indicator, color = "NOT YET EFFECTIVE", "orange"
            else:
                indicator, color = "OBSOLETE", "red"
            nodes.append({
                "value": d.name,
                "title": title,
                "expandable": 0,
                "indicator": indicator,
                "indicator_color": color,
            })
        return nodes

    return []


@frappe.whitelist()
def get_document_reference_tree(docname, depth=3):
    """Return a nested dict representing the reference tree for a GMP Document.

    Each node: {"name": str, "label": str, "reference_type": str, "children": [...]}
    depth limits recursion depth to avoid runaway queries on large graphs.

    Department-scoped: the root must be readable by the caller, and any
    referenced document the caller cannot read (e.g. another department's, for a
    plain member) is omitted from the tree so names/status don't leak across the
    permission boundary.
    """
    # depth arrives from a whitelisted call (string over HTTP). Coerce safely
    # and clamp so a bad or huge value can't crash or drive runaway recursion.
    try:
        depth = int(depth)
    except (TypeError, ValueError):
        depth = 3
    depth = max(0, min(depth, MAX_REFERENCE_TREE_DEPTH))

    if not frappe.db.exists("GMP Document", docname):
        frappe.throw(_("GMP Document {0} not found.").format(docname), frappe.DoesNotExistError)

    root = frappe.get_doc("GMP Document", docname)
    if not frappe.has_permission("GMP Document", "read", doc=root):
        frappe.throw(
            _("You do not have permission to read {0}.").format(docname),
            frappe.PermissionError,
        )

    # Load the graph level by level — one query for the references, one for the
    # documents they name — instead of one full document per node. get_list
    # applies the caller's read permission, so a document they cannot read is
    # left out, as is one that no longer exists.
    titles = {root.name: root.document_name_en}
    references = {}
    frontier = {root.name}
    for _level in range(depth):
        for row in _reference_rows(frontier):
            references.setdefault(row.parent, []).append(row)
        targets = {
            row.referenced_document for name in frontier for row in references.get(name, ())
        } - titles.keys() - {None, ""}
        if not targets:
            break
        readable = frappe.get_list(
            "GMP Document",
            filters={"name": ["in", list(targets)]},
            fields=["name", "document_name_en"],
            limit_page_length=0,
        )
        titles.update({row.name: row.document_name_en for row in readable})
        frontier = {row.name for row in readable}

    def _build(name, current_depth, path):
        title = titles[name]
        node = {
            "name": name,
            "label": f"{name} — {title}" if title else name,
            "reference_type": "",
            "children": [],
        }
        if current_depth <= 0 or name in path:
            return node
        for row in references.get(name, ()):
            if row.referenced_document not in titles:
                continue  # deleted, or not readable by the caller
            child = _build(row.referenced_document, current_depth - 1, path | {name})
            child["reference_type"] = row.reference_type or ""
            node["children"].append(child)
        return node

    return _build(root.name, depth, frozenset())


def _reference_rows(parents):
    """The reference rows of the given GMP Documents, in form order."""
    return frappe.get_all(
        "GMP Document Reference",
        filters={"parenttype": "GMP Document", "parent": ["in", list(parents)]},
        fields=["parent", "referenced_document", "reference_type"],
        order_by="parent asc, idx asc",
    )
