<script setup>
// Sits below Frappe's own message dialogs, so a server error shows on top of it.
import { onBeforeUnmount, onMounted, ref } from "vue";

const props = defineProps({ title: { type: String, required: true }, busy: Boolean });
const emit = defineEmits(["close"]);
const panel = ref(null);
const before = document.activeElement;

const focusable = () =>
    [...panel.value.querySelectorAll("button, input, textarea, select")].filter((el) => !el.disabled);

function on_key(e) {
    if (e.key === "Escape" && !props.busy) return emit("close");
    if (e.key !== "Tab") return;
    const items = focusable();
    const edge = e.shiftKey ? items[0] : items[items.length - 1];
    if (document.activeElement === edge) {
        e.preventDefault();
        (e.shiftKey ? items[items.length - 1] : items[0]).focus();
    }
}

onMounted(() => (panel.value.querySelector("textarea, input") || focusable().at(-1))?.focus());
onBeforeUnmount(() => before?.focus?.());
</script>

<template>
    <Teleport to="body">
        <div class="dmsc dmsc-overlay" @mousedown.self="!busy && emit('close')">
            <div ref="panel" class="dmsc-modal" role="dialog" aria-modal="true" :aria-label="title" @keydown="on_key">
                <h2>{{ title }}</h2>
                <slot />
                <footer><slot name="footer" /></footer>
            </div>
        </div>
    </Teleport>
</template>
