<script setup>
import { computed } from "vue";
import { ago, date, date_time, person } from "../words";
import Icon from "./Icon.vue";

const props = defineProps({ progress: { type: Object, required: true } });

const who = (step) =>
    step.on_behalf_of
        ? __("{0} for {1}", [person(step.user_name || step.user), person(step.on_behalf_of_name || step.on_behalf_of)])
        : step.user_name || step.user || __("Set when sent");

const reviewed = computed(() => props.progress.qa_queue.filter((row) => ["Approved", "Skipped"].includes(row.status)).length);
const tone = computed(() => ({ obsolete: "bad", cancelled: "bad" }[props.progress.end] || (props.progress.returned ? "warn" : "good")));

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
        <div class="dmsc-meter" :data-tone="tone">
            <div role="progressbar" :aria-label="__('Approval')" aria-valuemin="0" aria-valuemax="100" :aria-valuenow="progress.percent">
                <span :style="{ width: `${progress.percent}%` }"></span>
            </div>
            <strong>{{ __("{0} of {1} steps done", [progress.done_count, progress.steps.length]) }}</strong>
        </div>
        <ol class="dmsc-stages">
            <li v-for="step in progress.steps" :key="step.stage" :class="step.status" :aria-current="step.status === 'current' ? 'step' : null">
                <span class="dmsc-stage-dot"><Icon v-if="step.status === 'done'" name="check" /></span>
                <span class="dmsc-stage-text">
                    <strong>{{ step.label }}</strong>
                    <span dir="auto">{{ who(step) }}</span>
                    <small>{{ when(step) }}</small>
                    <small v-if="progress.state === 'QA Review In Progress' && step.status === 'current'">{{ __("{0} of {1} reviewers done", [reviewed, progress.qa_queue.length]) }}</small>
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
