<script setup>
import { onBeforeUnmount, reactive, ref, watch } from "vue";
import { read } from "../api";
import DocRow from "../components/DocRow.vue";
import LinkField from "../components/LinkField.vue";

const props = defineProps({ argument: { type: String, default: null } });

const STATUSES = [
    { key: "", label: __("All") },
    { key: "waiting", label: __("Waiting for me") },
    { key: "effective", label: __("In force") },
    { key: "in_review", label: __("In approval") },
    { key: "draft", label: __("Drafts") },
    { key: "scheduled", label: __("Not yet in force") },
    { key: "due", label: __("Review due") },
    { key: "retired", label: __("Obsolete") },
];

const filters = reactive({
    text: "",
    status: STATUSES.some((s) => s.key === props.argument) ? props.argument : "",
    document_type: "",
    department: "",
});
const rows = ref([]);
const has_more = ref(false);
const loading = ref(false);
const failed = ref(false);
let request = 0;
let timer = null;

async function load(more = false) {
    const mine = ++request;
    loading.value = true;
    failed.value = false;
    try {
        const page = await read("search_documents", { ...filters, start: more ? rows.value.length : 0 });
        if (mine !== request) return; // a newer search is already running
        rows.value = more ? rows.value.concat(page.rows) : page.rows;
        has_more.value = page.has_more;
    } catch (e) {
        if (mine === request) failed.value = true;
    } finally {
        if (mine === request) loading.value = false;
    }
}

watch(
    () => filters.text,
    () => {
        clearTimeout(timer);
        timer = setTimeout(load, 250);
    }
);
watch(() => [filters.status, filters.document_type, filters.department], () => load());
onBeforeUnmount(() => clearTimeout(timer));
load();
</script>

<template>
    <div class="dmsc-filters">
        <input v-model="filters.text" type="search" class="dmsc-input" :placeholder="__('Search by ID or title')" :aria-label="__('Search by ID or title')" />
        <LinkField v-model="filters.document_type" doctype="GMP Document Type" :placeholder="__('Any type')" />
        <LinkField v-model="filters.department" doctype="Department" :placeholder="__('Any department')" />
    </div>
    <div class="dmsc-chips" role="group" :aria-label="__('Status')">
        <button v-for="status in STATUSES" :key="status.key" type="button" :aria-pressed="filters.status === status.key" @click="filters.status = status.key">
            {{ status.label }}
        </button>
    </div>

    <p v-if="failed" class="dmsc-empty">
        {{ __("The documents could not be loaded.") }}
        <button type="button" class="dmsc-button" @click="load()">{{ __("Try again") }}</button>
    </p>
    <div v-else-if="loading && !rows.length" class="dmsc-loading" :aria-label="__('Loading')"><i></i><i></i><i></i></div>
    <p v-else-if="!rows.length" class="dmsc-empty">{{ __("No documents match. Try another word or remove a filter.") }}</p>
    <template v-else>
        <div class="dmsc-list" :aria-busy="loading"><DocRow v-for="doc in rows" :key="doc.name" :doc="doc" /></div>
        <button v-if="has_more" type="button" class="dmsc-button dmsc-more" :disabled="loading" @click="load(true)">{{ __("Show more") }}</button>
    </template>
</template>
