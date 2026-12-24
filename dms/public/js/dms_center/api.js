const PAGE_METHODS = "dms.dms.page.dms_center.dms_center.";
const CONTROLLER = "dms.dms.doctype.gmp_document.gmp_document.";

function call(method, args, type) {
    // frappe.call shows the server's message itself; callers only need to know
    // that it failed.
    return new Promise((resolve, reject) => {
        frappe.call({ method, args, type }).then((r) => resolve(r.message), reject);
    });
}

export const read = (method, args) => call(PAGE_METHODS + method, args, "GET");
export const write = (method, args) => call(PAGE_METHODS + method, args, "POST");
export const controller = (method, args) => call(CONTROLLER + method, args, "POST");

export function search_link(doctype, txt, filters) {
    return call(
        "frappe.desk.search.search_link",
        {
            doctype,
            txt: txt || "",
            filters: filters ? JSON.stringify(filters) : undefined,
            page_length: 10,
            reference_doctype: "GMP Document",
        },
        "GET"
    );
}

export function upload(file, on_progress) {
    return new Promise((resolve, reject) => {
        const data = new FormData();
        data.append("file", file, file.name);
        data.append("is_private", 1);
        const xhr = new XMLHttpRequest();
        xhr.open("POST", "/api/method/upload_file");
        xhr.setRequestHeader("Accept", "application/json");
        xhr.setRequestHeader("X-Frappe-CSRF-Token", frappe.csrf_token);
        xhr.upload.onprogress = (e) => {
            if (e.lengthComputable) on_progress(Math.round((e.loaded / e.total) * 100));
        };
        xhr.onerror = () => reject(new Error(__("The upload failed. Check your connection and try again.")));
        xhr.onload = () => {
            if (xhr.status === 200) return resolve(JSON.parse(xhr.responseText).message);
            reject(new Error(server_message(xhr.responseText, xhr.status)));
        };
        xhr.send(data);
    });
}

/** Fetched rather than opened, so that a refusal shows as a message. */
export async function download(method, args, fallback_name) {
    const url = method.startsWith("/")
        ? method
        : `/api/method/${CONTROLLER}${method}?${new URLSearchParams(args)}`;
    const response = await fetch(url, { credentials: "same-origin" });
    if (!response.ok) throw new Error(server_message(await response.text(), response.status));
    const header = response.headers.get("Content-Disposition") || "";
    const match = header.match(/filename\*?=(?:UTF-8'')?["']?([^"';\r\n]+)["']?/i);
    const link = document.createElement("a");
    link.href = URL.createObjectURL(await response.blob());
    link.download = match ? decodeURIComponent(match[1]) : fallback_name;
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(link.href), 10000);
}

function server_message(text, status) {
    try {
        const messages = JSON.parse(JSON.parse(text)._server_messages || "[]");
        const readable = messages.map((m) => frappe.utils.html2text(JSON.parse(m).message)).join("\n");
        if (readable) return readable;
    } catch (e) {
        // not a Frappe error body
    }
    return __("The server returned status {0}.", [status]);
}
