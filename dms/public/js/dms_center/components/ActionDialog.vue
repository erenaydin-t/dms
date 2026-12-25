<script setup>
// Confirms a workflow step in plain words, asks for a reason where one is
// recorded, and runs it.
import { computed, ref } from "vue";
import { controller, write } from "../api";
import { date, person } from "../words";
import Icon from "./Icon.vue";
import LinkField from "./LinkField.vue";
import Modal from "./Modal.vue";

const props = defineProps({
    action: { type: Object, required: true },
    label: { type: String, required: true },
    doc: { type: Object, required: true },
    progress: { type: Object, required: true },
});
const emit = defineEmits(["close", "done"]);

const reason = ref("");
const reviewers = ref([""]);
const busy = ref(false);
const kind = computed(() => props.action.kind);
const publishes = computed(() => props.action.next_state === "Approved");
const stand_in = computed(() => {
    const pending = props.progress.pending;
    if (!["approve", "return", "qa_approve", "qa_return"].includes(kind.value)) return "";
    return pending && pending.user !== frappe.session.user ? person(pending.user_name || pending.user) : "";
});

const title = computed(() => (kind.value === "revise" ? __("Start a new version of {0}", [props.doc.name]) : props.label));
const explanation = computed(
    () =>
        ({
            send: __("The approvers are asked one after the other. You cannot edit the document while it is in approval, unless it is returned to you."),
            approve: publishes.value
                ? __("This is the final approval. The PDF is created and signed, which can take up to a minute.")
                : __("Your name and the time are recorded, and the next approver is asked."),
            return: __("The document goes back a step, and the person who has to change it sees your reason."),
            recall: __("The QA review stops and the document returns to the QA supervisor."),
            cancel: __("The draft is closed and kept as a record. The version in force does not change. This cannot be undone."),
            delegate: __("The reviewers are asked one after the other, in this order."),
            qa_approve: __("Your name and the time are recorded, and the next reviewer is asked."),
            qa_return: __("The document goes back to the QA supervisor with your reason."),
            qa_skip: __("The next reviewer in line is asked instead. Your reason is recorded."),
            revise: __("You get a draft to work on. {0} stays in force until the new version is approved.", [props.doc.name]),
        }[kind.value])
);
const consequence = computed(() => {
    if (!publishes.value) return "";
    const later = props.doc.effective_date && props.doc.effective_date > frappe.datetime.get_today();
    const from = later ? __("It comes into force on {0}.", [date(props.doc.effective_date)]) : __("It comes into force today.");
    return props.doc.revision_of ? `${from} ${__("{0} then becomes obsolete.", [props.doc.revision_of])}` : from;
});

const asks_reason = computed(() => ["return", "qa_return", "qa_skip", "revise", "qa_approve"].includes(kind.value));
const reason_optional = computed(() => kind.value === "qa_approve");
const reason_label = computed(() =>
    kind.value === "revise" ? __("What changes, and why?") : reason_optional.value ? __("Comment (optional)") : __("Reason")
);
const chosen_reviewers = computed(() => reviewers.value.filter(Boolean));
const ready = computed(() => {
    if (kind.value === "delegate") return chosen_reviewers.value.length > 0;
    return !asks_reason.value || reason_optional.value || reason.value.trim().length > 0;
});

function run() {
    const docname = props.doc.name;
    const text = reason.value.trim();
    switch (kind.value) {
        case "revise":
            return controller("create_revision", { docname, reason_for_change: text }).then((revision) => ({ revision }));
        case "delegate":
            return controller("delegate_qa_review", { docname, reviewers: JSON.stringify(chosen_reviewers.value) });
        case "qa_approve":
            return controller("complete_qa_review", { docname, decision: "Approve", comments: text });
        case "qa_return":
            return controller("complete_qa_review", { docname, decision: "Return", comments: text });
        case "qa_skip":
            return controller("skip_qa_reviewer", { docname, reason: text });
        default:
            return write("run_action", { name: docname, action: props.action.action, modified: props.doc.modified, reason: text });
    }
}

async function submit() {
    if (!ready.value || busy.value) return;
    busy.value = true;
    try {
        const result = await run();
        frappe.show_alert({ message: __("{0}: done", [props.label]), indicator: "green" });
        emit("done", result);
    } catch (e) {
        busy.value = false; // the server's message is already on screen
    }
}
</script>

<template>
    <Modal :title="title" :busy="busy" @close="emit('close')">
        <p>{{ explanation }}</p>
        <p v-if="consequence">{{ consequence }}</p>
        <p v-if="stand_in" class="dmsc-notice">{{ __("You are acting for {0}. This is recorded on the document.", [stand_in]) }}</p>

        <label v-if="asks_reason" class="dmsc-field">
            <span>{{ reason_label }}</span>
            <textarea v-model="reason" class="dmsc-input" rows="3" dir="auto"></textarea>
        </label>

        <template v-if="kind === 'delegate'">
            <div v-for="(user, index) in reviewers" :key="index" class="dmsc-field">
                <span>{{ __("Reviewer {0}", [index + 1]) }}</span>
                <LinkField v-model="reviewers[index]" doctype="User" />
            </div>
            <button type="button" class="dmsc-text-button" :disabled="!reviewers[reviewers.length - 1]" @click="reviewers.push('')">
                <Icon name="plus" />{{ __("Add another reviewer") }}
            </button>
        </template>

        <div v-if="busy" class="dmsc-working" role="status">
            <div><span></span></div>
            <p>{{ publishes ? __("Creating and signing the PDF. Keep this page open.") : __("Recording your step…") }}</p>
        </div>

        <template #footer>
            <button type="button" class="dmsc-button" :disabled="busy" @click="emit('close')">{{ __("Back") }}</button>
            <button type="button" class="dmsc-button" :class="kind === 'cancel' ? 'danger' : 'primary'" :disabled="busy || !ready" @click="submit">
                {{ busy ? __("Working…") : kind === "revise" ? __("Create the draft") : label }}
            </button>
        </template>
    </Modal>
</template>
