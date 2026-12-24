<script setup>
// A search box for a linked record. Uses the same search as the form's Link
// fields, so it offers exactly the records the user may pick there.
import { computed, onBeforeUnmount, ref } from "vue";
import { search_link } from "../api";
import Icon from "./Icon.vue";

const props = defineProps({
    modelValue: { type: String, default: "" },
    doctype: { type: String, default: "" },
    filters: { type: Object, default: null },
    // Replaces the standard search: async (text) => [{ value, label, description }]
    source: { type: Function, default: null },
    title: { type: String, default: "" },
    placeholder: { type: String, default: "" },
    inputId: { type: String, default: "" },
    invalid: Boolean,
});
const emit = defineEmits(["update:modelValue", "picked"]);

const text = ref("");
const options = ref([]);
const open = ref(false);
const active = ref(-1);
const picked_title = ref("");
const root = ref(null);
const list_id = `dmsc-list-${frappe.utils.get_random(6)}`;
let timer = null;
let request = 0;

const shown_title = computed(() => picked_title.value || props.title || "");

function search() {
    clearTimeout(timer);
    timer = setTimeout(async () => {
        const mine = ++request;
        const found = await (
            props.source ? props.source(text.value) : search_link(props.doctype, text.value, props.filters)
        ).catch(() => []);
        if (mine !== request) return;
        options.value = found || [];
        active.value = options.value.length ? 0 : -1;
        open.value = true;
    }, 180);
}

function pick(option) {
    picked_title.value = (option.label !== option.value && option.label) || option.description || "";
    text.value = "";
    open.value = false;
    emit("update:modelValue", option.value);
    emit("picked", option);
}

function clear() {
    picked_title.value = "";
    emit("update:modelValue", "");
}

function on_key(e) {
    if (e.key === "Escape" && open.value) {
        open.value = false;
        e.stopPropagation();
    } else if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        if (!open.value) return search();
        const count = options.value.length;
        if (count) active.value = (active.value + (e.key === "ArrowDown" ? 1 : -1) + count) % count;
    } else if (e.key === "Enter" && open.value && options.value[active.value]) {
        e.preventDefault();
        pick(options.value[active.value]);
    }
}

function on_blur(e) {
    if (!root.value?.contains(e.relatedTarget)) open.value = false;
}
onBeforeUnmount(() => clearTimeout(timer));
</script>

<template>
    <div ref="root" class="dmsc-link" @focusout="on_blur">
        <div v-if="modelValue" class="dmsc-picked">
            <span class="dmsc-picked-text">
                <bdi>{{ modelValue }}</bdi>
                <small v-if="shown_title && shown_title !== modelValue" dir="auto">{{ frappe.utils.html2text(shown_title) }}</small>
            </span>
            <button type="button" class="dmsc-icon-button" :aria-label="__('Clear')" @click="clear"><Icon name="close" /></button>
        </div>
        <template v-else>
            <input
                :id="inputId"
                v-model="text"
                type="text"
                class="dmsc-input"
                :class="{ invalid }"
                role="combobox"
                autocomplete="off"
                :aria-expanded="open"
                :aria-controls="list_id"
                :aria-activedescendant="open && active >= 0 ? `${list_id}-${active}` : null"
                :placeholder="placeholder || __('Type to search')"
                @focus="search"
                @input="search"
                @keydown="on_key"
            />
            <ul v-if="open" :id="list_id" class="dmsc-options" role="listbox">
                <li
                    v-for="(option, index) in options"
                    :id="`${list_id}-${index}`"
                    :key="option.value"
                    role="option"
                    :aria-selected="index === active"
                    @mousedown.prevent="pick(option)"
                    @mousemove="active = index"
                >
                    <bdi>{{ option.label || option.value }}</bdi>
                    <small v-if="option.description" dir="auto">{{ frappe.utils.html2text(option.description) }}</small>
                </li>
                <li v-if="!options.length" class="dmsc-no-option">{{ __("Nothing found") }}</li>
            </ul>
        </template>
    </div>
</template>
