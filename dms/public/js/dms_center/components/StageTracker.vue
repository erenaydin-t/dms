<script setup>
import { ago, date, date_time } from "../words";
import Icon from "./Icon.vue";

const props = defineProps({ progress: { type: Object, required: true } });

const who = (step) =>
    step.on_behalf_of
        ? __("{0} for {1}", [step.user_name || step.user, step.on_behalf_of_name || step.on_behalf_of])
        : step.user_name || step.user || __("Set when sent");

function when(step) {
    if (step.status === "done") return date_time(step.at);
    if (step.status === "skipped") return __("Not reached");
    if (step.status === "current" && props.progress.pending) return __("Handed over {0}", [ago(props.progress.pending.since)]);
    return "";
}

const QUEUE_LABEL = {
    Approved: __("approved"),
    "Awaiting Review": __("reviewing now"),
    Queued: __("next in line"),
    Skipped: __("skipped"),
    "Return Requested": __("returned it"),
};
</script>

<template>
    <div>
        <ol class="dmsc-stages">
            <li v-for="step in progress.steps" :key="step.stage" :class="step.status" :aria-current="step.status === 'current' ? 'step' : null">
                <span class="dmsc-stage-dot"><Icon v-if="step.status === 'done'" name="check" /></span>
                <span class="dmsc-stage-text">
                    <strong>{{ step.label }}</strong>
                    <span dir="auto">{{ who(step) }}</span>
                    <small>{{ when(step) }}</small>
                </span>
            </li>
        </ol>
        <p v-if="progress.qa_queue.length" class="dmsc-queue">
            {{ __("QA reviewers, in order:") }}
            <span v-for="row in progress.qa_queue" :key="row.user + row.status" dir="auto"
                >{{ row.user_name || row.user }} ({{ QUEUE_LABEL[row.status] || __(row.status)
                }}<template v-if="row.at">, {{ date(row.at) }}</template
                >)<template v-if="row.comments">: {{ row.comments }}</template></span
            >
        </p>
    </div>
</template>
