# Copyright (c) 2026, ErenAydin - GMP DMS Module
# License: MIT
"""Store the tree position of every existing GMP Document.

The controller never called NestedSet.on_update(), so lft/rgt stayed 0 and a
parent showed no descendants."""

from dms.dms.doctype.gmp_document.hierarchy import rebuild_hierarchy


def execute():
    cut = rebuild_hierarchy()
    if cut:
        print("GMP Document tree: parent link removed from", ", ".join(cut))
