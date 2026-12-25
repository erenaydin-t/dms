import { onBeforeUnmount, onMounted } from "vue";

const DOCTYPE = "GMP Document";

/** Runs `reload` when the document `name` (without a name: any document) was
 *  changed by someone else, and when the user comes back to this tab — which
 *  also covers sites without a running websocket server. */
export function stay_current(reload, name = null) {
    let timer = null;
    let last = Date.now();
    const soon = () => {
        clearTimeout(timer);
        timer = setTimeout(() => {
            last = Date.now();
            reload();
        }, 300);
    };
    const on_update = (data) => {
        if (data && data.doctype === DOCTYPE && (!name || data.name === name)) soon();
    };
    const on_return = () => {
        if (document.visibilityState === "visible" && Date.now() - last > 5000) soon();
    };
    const event = name ? "doc_update" : "list_update";
    onMounted(() => {
        // Sent directly: doc_subscribe() drops a second call within a second.
        if (name) frappe.realtime.emit("doc_subscribe", DOCTYPE, name);
        else frappe.realtime.emit("doctype_subscribe", DOCTYPE);
        frappe.realtime.on(event, on_update);
        document.addEventListener("visibilitychange", on_return);
        window.addEventListener("focus", on_return);
    });
    onBeforeUnmount(() => {
        // The subscription stays: a form of the same document may rely on it.
        clearTimeout(timer);
        frappe.realtime.off(event, on_update);
        document.removeEventListener("visibilitychange", on_return);
        window.removeEventListener("focus", on_return);
    });
}
