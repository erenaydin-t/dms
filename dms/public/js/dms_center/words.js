import { shallowRef } from "vue";

// Every word the page derives from a document's state, in one place.

export const status_label = (status) =>
    ({
        effective: __("In force"),
        scheduled: __("Not yet in force"),
        in_review: __("In approval"),
        returned: __("Returned"),
        draft: __("Draft"),
        obsolete: __("Obsolete"),
        cancelled: __("Cancelled revision"),
    }[status] || status);

/** What the person a document waits on has to do. */
export const task_label = (state) =>
    ({
        Draft: __("Finish the draft and send it for approval"),
        "Revision Requested": __("Make the requested changes and send it again"),
        "Pending Supervisor Approval": __("Approve as supervisor"),
        "Under Review": __("Review the content"),
        "Pending QA Supervisor": __("QA check: approve or delegate"),
        "QA Review In Progress": __("Your turn in the QA review"),
        "Pending Regulatory Validation": __("Validate regulatory compliance"),
        "Pending Manager Approval": __("Approve as manager"),
        "Pending Final QA Approval": __("Final QA check, then publish"),
    }[state] || __(state));

/** Every document has a Persian and an English title; show the reader's own. */
export const title_of = (doc) =>
    (frappe.boot.lang === "fa" && doc.document_name_fa) || doc.document_name_en || doc.document_name_fa || doc.name;

// The Persian Calendar app replaces this function a moment after the page has
// loaded. Reading it through a ref redraws the dates already on screen.
const formatter = shallowRef(frappe.datetime.str_to_user);
const watching = setInterval(() => (formatter.value = frappe.datetime.str_to_user), 250);
setTimeout(() => clearInterval(watching), 15000);
const shown_date = (value) => String(formatter.value.call(frappe.datetime, value));

export const date = (value) => (value ? shown_date(String(value).slice(0, 10)) : "");
export const date_time = (value) => {
    if (!value) return "";
    const shown = shown_date(value).replace(/(\d{1,2}:\d{2}):\d{2}(\.\d+)?/, "$1");
    // The Persian Calendar app returns the day alone.
    return shown.includes(":") ? shown : `${shown} ${frappe.datetime.convert_to_user_tz(value).slice(11, 16)}`;
};
/** Keeps a name in its own direction inside a sentence of the other one. */
export const person = (value) => (value ? `\u2068${value}\u2069` : "");
export const ago = (value) => (value ? frappe.datetime.prettyDate(value) : "");

export const days_until = (value) => frappe.datetime.get_day_diff(value, frappe.datetime.get_today());
