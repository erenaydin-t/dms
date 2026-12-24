<script setup>
// Finds a GMP Document by ID or title and shows it by its title.
import { read } from "../api";
import { status_label, title_of } from "../words";
import LinkField from "./LinkField.vue";

const props = defineProps({
    modelValue: { type: String, default: "" },
    // Shared by the pickers of one form: {name: title}.
    titles: { type: Object, required: true },
    exclude: { type: String, default: "" },
    inputId: { type: String, default: "" },
});
const emit = defineEmits(["update:modelValue"]);

async function find(text) {
    const page = await read("search_documents", { text, status: "in_use" });
    return page.rows
        .filter((doc) => doc.name !== props.exclude)
        .slice(0, 10)
        .map((doc) => ({ value: doc.name, label: title_of(doc), description: `${doc.name} · ${status_label(doc.status)}` }));
}

function picked(option) {
    props.titles[option.value] = option.label;
}
</script>

<template>
    <LinkField
        :model-value="modelValue"
        :source="find"
        :title="titles[modelValue] || ''"
        :input-id="inputId"
        :placeholder="__('Search by ID or title')"
        @update:model-value="emit('update:modelValue', $event)"
        @picked="picked"
    />
</template>
