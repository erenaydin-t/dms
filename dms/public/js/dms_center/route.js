// Addresses inside the page: /desk/dms-center/<view>/<argument>
export const PAGE = "dms-center";

export function go(view, argument) {
    return frappe.set_route(...[PAGE, view, argument].filter(Boolean));
}

/** {view, argument}, or null while another Desk page is open. */
export function current_route() {
    const [page, view, argument] = frappe.get_route();
    if (page !== PAGE) return null;
    return { view: view || "home", argument: argument || null };
}

export function open_form(name) {
    frappe.set_route("Form", "GMP Document", name);
}
