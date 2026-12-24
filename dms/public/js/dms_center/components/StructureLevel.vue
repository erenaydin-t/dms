<script setup>
// One level of the parent/child structure; opens the next one on demand.
import { reactive, ref } from "vue";
import { read } from "../api";
import DocRow from "./DocRow.vue";
import Icon from "./Icon.vue";

const props = defineProps({
    first: { type: Object, required: true },
    parent: { type: String, default: null },
});

const rows = ref(props.first.rows);
const has_more = ref(props.first.has_more);
const busy = ref("");
const opened = reactive({});
const loaded = reactive({});

async function toggle(doc) {
    if (opened[doc.name]) return (opened[doc.name] = false);
    if (!loaded[doc.name]) {
        busy.value = doc.name;
        const level = await read("get_structure", { parent: doc.name }).catch(() => null);
        busy.value = "";
        if (!level) return;
        loaded[doc.name] = level;
    }
    opened[doc.name] = true;
}

async function more() {
    busy.value = "more";
    const level = await read("get_structure", { parent: props.parent || "", start: rows.value.length }).catch(() => null);
    busy.value = "";
    if (!level) return;
    rows.value = rows.value.concat(level.rows);
    has_more.value = level.has_more;
}
</script>

<template>
    <ul class="dmsc-tree">
        <li v-for="doc in rows" :key="doc.name">
            <div class="dmsc-node">
                <button
                    v-if="doc.child_count"
                    type="button"
                    class="dmsc-icon-button"
                    :class="{ opened: opened[doc.name] }"
                    :aria-expanded="Boolean(opened[doc.name])"
                    :aria-label="__('Documents under {0}', [doc.name])"
                    :disabled="busy === doc.name"
                    @click="toggle(doc)"
                >
                    <Icon name="next" />
                </button>
                <span v-else class="dmsc-node-gap"></span>
                <DocRow :doc="doc" :note="doc.child_count ? __('{0} under it', [doc.child_count]) : ''" />
            </div>
            <StructureLevel v-if="opened[doc.name]" :first="loaded[doc.name]" :parent="doc.name" />
        </li>
        <li v-if="has_more">
            <button type="button" class="dmsc-button dmsc-more" :disabled="busy === 'more'" @click="more">{{ __("Show more") }}</button>
        </li>
    </ul>
</template>
