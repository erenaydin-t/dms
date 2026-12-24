# Copyright (c) 2026, ErenAydin - GMP DMS Module
# License: MIT
"""The parent/child tree of GMP Documents (HierarchyMixin).

A parent document groups the documents that belong under it: a policy its SOPs,
an SOP its forms. The tree position (lft/rgt) is Frappe's nested set, which makes
"descendants of" filters and get_descendants_of() work.

What a plain NestedSet does not cover here:

- documents are saved all day long from forms opened earlier, so a save must never
  write a stale tree position back over the current one;
- every document may become a parent: `is_group` follows from having children
  instead of having to be ticked first on a document that may already be approved;
- a parent gets revised: when the new version comes into force the children move to
  it, exactly as references do."""

import frappe
from frappe import _
from frappe.utils import cint
from frappe.utils.nestedset import NestedSet, update_nsm

from .states import WF_OBSOLETE, WF_REVISION_CANCELLED

RETIRED_STATES = (WF_OBSOLETE, WF_REVISION_CANCELLED)


def document_family(name):
    """The ID without its version segment, shared by all versions of a document."""
    return name.rpartition("-")[0] or name


class HierarchyMixin:
    def _keep_tree_position(self):
        """Take the tree position from the database, never from the client."""
        stored = None
        if not self.is_new():
            stored = frappe.db.get_value(
                self.doctype, self.name, ["lft", "rgt", "old_parent"], as_dict=True, for_update=True
            )
        stored = stored or frappe._dict()
        self.lft, self.rgt = cint(stored.lft), cint(stored.rgt)
        self.old_parent = stored.old_parent
        if not cint(self.is_group) and not self.is_new() and self._has_children():
            self.is_group = 1

    def _has_children(self):
        return bool(frappe.db.exists(self.doctype, {self.nsm_parent_field: self.name}))

    def _validate_parent(self):
        parent = self.parent_gmp_document
        if not parent:
            return
        before = self.get_doc_before_save()
        successor = bool(self.revision_of or self.amended_from)
        changed = not before or before.parent_gmp_document != parent
        # A new version takes over its predecessor's parent whatever became of it.
        # Its place is checked on every save: it decides whether approval can move
        # the children over.
        if changed or successor:
            self._check_parent(parent, chosen=changed and not (successor and not before))
        if not cint(frappe.db.get_value(self.doctype, parent, "is_group")):
            frappe.db.set_value(self.doctype, parent, "is_group", 1, update_modified=False)

    def _check_parent(self, parent, chosen):
        if parent == self.name:
            frappe.throw(_("A document cannot be its own parent."))

        state = frappe.db.get_value(self.doctype, parent, "workflow_status")
        if chosen and state in RETIRED_STATES:
            frappe.throw(
                _("{0} is no longer in force ({1}). Choose the current version as the parent.").format(
                    frappe.bold(parent), _(state)
                )
            )

        # Climb by the parent links, not by lft/rgt: this must hold even while
        # the tree has not been rebuilt yet. Any version of this document above
        # itself is a loop, because approval moves its children to the new version.
        family = document_family(self.name)
        seen = set()
        ancestor = parent
        while ancestor and ancestor not in seen:
            if document_family(ancestor) == family:
                frappe.throw(
                    _("{0} cannot be the parent: it is, or belongs under, a version of {1} itself.").format(
                        frappe.bold(parent), frappe.bold(self.name)
                    )
                )
            seen.add(ancestor)
            ancestor = frappe.db.get_value(self.doctype, ancestor, self.nsm_parent_field)

    def _update_tree(self):
        """Place a new document in the tree, or move it after its parent changed."""
        if self.lft and self.rgt and (self.old_parent or None) == (self.parent_gmp_document or None):
            return
        NestedSet.on_update(self)

    def _adopt_children_of_predecessor(self):
        """Move the children of the superseded version to this one. Retired
        children stay: they are a record of what they belonged to while in force."""
        predecessor = self.revision_of or self.amended_from
        if not predecessor:
            return
        children = frappe.get_all(
            self.doctype,
            filters={
                self.nsm_parent_field: predecessor,
                "docstatus": ["!=", 2],
                "workflow_status": ["not in", RETIRED_STATES],
                "name": ["!=", self.name],
            },
            pluck="name",
            order_by="name asc",
        )
        if not children:
            return

        frappe.db.set_value(self.doctype, self.name, "is_group", 1, update_modified=False)
        self.is_group = 1
        for name in children:
            child = frappe.get_doc(self.doctype, name, for_update=True)
            child.db_set(self.nsm_parent_field, self.name, update_modified=False)
            update_nsm(child)
            child.add_comment(
                "Info", _("Parent {0} automatically superseded by {1}.").format(predecessor, self.name)
            )


def rebuild_hierarchy():
    """Give every existing document its place in the tree (patch v3_0_0).

    Until 3.0.0 the position was never stored. A parent link that no longer leads
    to a root — a loop, or a parent that is gone — cannot be placed, so it is cut
    and noted on the document. Returns the documents whose link was cut."""
    from frappe.utils.nestedset import rebuild_tree

    doctype = "GMP Document"
    parents = {
        row.name: row.parent_gmp_document or None
        for row in frappe.get_all(doctype, fields=["name", "parent_gmp_document"], order_by="name asc")
    }

    cut = []
    placed = set()
    for name in parents:
        path = []
        node = name
        while node and node not in placed and node not in path:
            path.append(node)
            if parents[node] and parents[node] not in parents:
                cut.append((node, parents[node]))
                parents[node] = None
            node = parents[node]
        if node and node in path:
            cut.append((node, parents[node]))
            parents[node] = None
        placed.update(path)

    for name, old in cut:
        frappe.db.set_value(doctype, name, "parent_gmp_document", None, update_modified=False)
        frappe.get_doc(doctype, name).add_comment(
            "Info",
            _("Parent {0} removed while rebuilding the document tree: it led back to this document or no longer exists.").format(old),
        )

    table = frappe.qb.DocType(doctype)
    groups = {parent for parent in parents.values() if parent}
    if groups:
        frappe.qb.update(table).set(table.is_group, 1).where(table.name.isin(list(groups))).run()
    frappe.qb.update(table).set(table.old_parent, table.parent_gmp_document).run()
    rebuild_tree(doctype)
    return [name for name, _old in cut]
