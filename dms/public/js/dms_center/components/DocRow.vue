<script setup>
import { computed } from "vue";
import { go } from "../route";
import { ago, date, person, task_label, title_of } from "../words";
import StatusBadge from "./StatusBadge.vue";

const props = defineProps({
    doc: { type: Object, required: true },
    // "task": what this user has to do. "due": when the review is due.
    show: { type: String, default: "state" },
    note: { type: String, default: "" },
});

const detail = computed(() => {
    const doc = props.doc;
    if (props.note) return props.note;
    if (props.show === "task") return task_label(doc.workflow_status);
    if (props.show === "due") return __("Next review {0}", [date(doc.next_revision_date)]);
    if (doc.pending_with_name && ["in_review", "returned"].includes(doc.status))
        return __("Waiting on {0}, {1}", [person(doc.pending_with_name), ago(doc.pending_since)]);
    if (doc.status === "effective") return __("In force since {0}", [date(doc.effective_date)]);
    if (doc.status === "scheduled") return __("In force from {0}", [date(doc.effective_date)]);
    return doc.department;
});
</script>

<template>
    <button type="button" class="dmsc-row" @click="go('document', doc.name)">
        <span class="dmsc-row-main">
            <span class="dmsc-row-title" dir="auto">{{ title_of(doc) }}</span>
            <span class="dmsc-row-sub"
                ><bdi class="dmsc-id">{{ doc.name }}</bdi
                ><span dir="auto">{{ detail }}</span></span
            >
        </span>
        <span class="dmsc-row-extra" dir="auto"><bdi>{{ doc.document_type }}</bdi> · <bdi>{{ doc.department }}</bdi></span>
        <span v-if="show === 'task'" class="dmsc-row-when">{{ ago(doc.pending_since) }}</span>
        <StatusBadge :status="doc.status" />
    </button>
</template>
