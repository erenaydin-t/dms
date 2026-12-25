<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { current_route, go, PAGE } from "./route";
import DocumentsView from "./views/DocumentsView.vue";
import DocumentView from "./views/DocumentView.vue";
import HelpView from "./views/HelpView.vue";
import HomeView from "./views/HomeView.vue";
import StructureView from "./views/StructureView.vue";
import WizardView from "./views/WizardView.vue";

const VIEWS = {
    home: HomeView,
    documents: DocumentsView,
    structure: StructureView,
    help: HelpView,
    document: DocumentView,
    new: WizardView,
    edit: WizardView,
};
const TABS = [
    { view: "home", label: __("My work") },
    { view: "documents", label: __("All documents") },
    { view: "structure", label: __("Structure") },
    { view: "help", label: __("Help") },
];

const route = ref(current_route() || { view: "home", argument: null });
// Goes up on every visit, so a view shown again reloads what may have changed.
const visit = ref(0);
const unsaved = ref(false);

// Frappe drops the page's name from the breadcrumb once the address goes deeper.
function set_breadcrumb() {
    frappe.breadcrumbs.add({ type: "Custom", label: __("Document Center"), route: frappe.router.make_url([PAGE]) });
}
const component = computed(() => VIEWS[route.value.view] || HomeView);
const is_wizard = (r) => r.view === "new" || r.view === "edit";
const view_key = computed(() =>
    is_wizard(route.value) ? `${route.value.view}/${route.value.argument}` : `${route.value.view}/${route.value.argument}/${visit.value}`
);

function show(next) {
    unsaved.value = false;
    visit.value += 1;
    route.value = next;
}

function on_route_change() {
    const next = current_route();
    if (!next) return; // another Desk page; this one keeps its state
    set_breadcrumb();
    const now = route.value;
    const same = next.view === now.view && next.argument === now.argument;
    if (is_wizard(now) && same) return;
    if (is_wizard(now) && unsaved.value) {
        frappe.confirm(
            __("Your entries are not saved yet. Leave without saving?"),
            () => show(next),
            () => go(now.view, now.argument)
        );
        return;
    }
    show(next);
}

function on_unload(e) {
    if (unsaved.value) e.preventDefault();
}

onMounted(() => {
    set_breadcrumb();
    frappe.router.on("change", on_route_change);
    window.addEventListener("beforeunload", on_unload);
});
onBeforeUnmount(() => {
    frappe.router.off("change", on_route_change);
    window.removeEventListener("beforeunload", on_unload);
});
</script>

<template>
    <nav v-if="!is_wizard(route)" class="dmsc-tabs" :aria-label="__('Document Center')">
        <button
            v-for="tab in TABS"
            :key="tab.view"
            type="button"
            :aria-current="route.view === tab.view ? 'page' : null"
            @click="go(tab.view)"
        >
            {{ tab.label }}
        </button>
    </nav>
    <component :is="component" :key="view_key" :argument="route.argument" @unsaved="unsaved = $event" />
</template>
