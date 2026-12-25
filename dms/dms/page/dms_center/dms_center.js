// Copyright (c) 2026, ErenAydin - GMP DMS Module
// License: MIT
//
// Loads the Document Center (dms/public/js/dms_center, built by `bench build --app dms`).

frappe.pages["dms-center"].on_page_load = function (wrapper) {
    $(wrapper).addClass("dmsc-page"); // full width, see dms_center.bundle.css
    const page = frappe.ui.make_app_page({
        parent: wrapper,
        title: __("Document Center"),
        single_column: true,
    });
    frappe.require(["dms_center.bundle.css", "dms_center.bundle.js"], () => {
        new frappe.ui.DMSCenter({ page });
    });
};
