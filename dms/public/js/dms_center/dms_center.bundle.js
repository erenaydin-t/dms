// Copyright (c) 2026, ErenAydin - GMP DMS Module
// License: MIT

import { createApp } from "vue";
import DocumentCenter from "./DocumentCenter.vue";

frappe.provide("frappe.ui");

frappe.ui.DMSCenter = class DMSCenter {
    constructor({ page }) {
        const root = document.createElement("div");
        root.className = "dmsc";
        page.main.get(0).append(root);
        const app = createApp(DocumentCenter);
        SetVueGlobals(app);
        this.app = app.mount(root);
    }
};
