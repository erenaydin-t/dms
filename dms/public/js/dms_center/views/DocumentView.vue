<script setup>
import { computed, ref } from "vue";
import { download, read } from "../api";
import ActionDialog from "../components/ActionDialog.vue";
import DocRow from "../components/DocRow.vue";
import Icon from "../components/Icon.vue";
import StageTracker from "../components/StageTracker.vue";
import StatusBadge from "../components/StatusBadge.vue";
import { stay_current } from "../live";
import { go, open_form } from "../route";
import { ago, date, date_time, days_until, person, task_label, title_of } from "../words";

const props = defineProps({ argument: { type: String, required: true } });

const data = ref(null);
const failed = ref(false);
const chosen = ref(null);
const downloading = ref("");
const doc = computed(() => data.value.doc);

async function load() {
    failed.value = false;
    const fresh = await read("get_document", { name: props.argument }).catch(() => null);
    if (fresh) data.value = fresh;
    else if (!data.value) failed.value = true; // a failed refresh keeps what is shown
}
load();
// Not under an open dialog: its answer is about what is on screen.
stay_current(() => chosen.value || load(), props.argument);

const LABELS = {
    delegate: __("Delegate the QA review"),
    qa_approve: __("Approve my QA review"),
    qa_return: __("Return to QA supervisor"),
    qa_skip: __("Skip current reviewer"),
};
const label_of = (action) => LABELS[action.kind] || __(action.action);
const FORWARD = ["approve", "send", "qa_approve"];
const forward = computed(() => data.value.actions.filter((a) => FORWARD.includes(a.kind)));
const other = computed(() => data.value.actions.filter((a) => !FORWARD.includes(a.kind)));
const mine = computed(() => data.value.progress.pending?.user === frappe.session.user);

/** The return that brought the document here, by an approver or by a delegated
 *  QA reviewer. A QA return is answered once the reviewer approves again. */
function latest_return() {
    const { returned, qa_queue, steps } = data.value.progress;
    if (doc.value.workflow_status !== "Pending QA Supervisor") return returned;
    const reviewed = steps.find((step) => step.stage === "reviewer")?.at || "";
    const row = qa_queue.find((r) => r.status === "Return Requested" && r.at > reviewed);
    if (!row || (returned && returned.at > row.at)) return returned;
    return { ...row, reason: row.comments };
}

/** One sentence each: where the document is, and what happens next. */
const now = computed(() => {
    const d = doc.value;
    const pending = data.value.progress.pending;
    const returned = latest_return();
    if (d.status === "effective") {
        const days = d.expiry_date ? days_until(d.expiry_date) : null;
        return {
            tone: days !== null && days <= 60 ? "warn" : "good",
            title: __("This version is in force"),
            text: d.expiry_date
                ? __("Next review by {0}. It expires on {1}.", [date(d.next_revision_date), date(d.expiry_date)])
                : "",
        };
    }
    if (d.status === "scheduled")
        return {
            tone: "info",
            title: __("Approved, in force from {0}", [date(d.effective_date)]),
            text: d.revision_of ? __("Until then {0} stays in force.", [d.revision_of]) : __("Until then it must not be used."),
        };
    if (d.status === "obsolete")
        return { tone: "bad", title: __("This version is obsolete"), text: __("It is kept as a record and must not be used.") };
    if (d.status === "cancelled")
        return {
            tone: "bad",
            title: __("This revision was cancelled"),
            text: __("It is kept as a record. {0} was not changed by it.", [d.revision_of]),
        };
    if (mine.value)
        return {
            tone: d.status === "returned" ? "warn" : "you",
            title: task_label(d.workflow_status),
            text:
                returned && returned.reason
                    ? __("{0} returned it: {1}", [person(returned.user_name || returned.user), returned.reason])
                    : __("It has been waiting for you since {0}.", [date_time(pending.since)]),
        };
    return {
        tone: "info",
        title: pending ? __("Waiting on {0}", [person(pending.user_name || pending.user)]) : __("Not assigned yet"),
        text: returned
            ? __("{0} returned it: {1}", [person(returned.user_name || returned.user), returned.reason])
            : pending
            ? __("Handed over {0}.", [ago(pending.since)])
            : "",
    };
});

const facts = computed(() => {
    const d = doc.value;
    return [
        [__("Type"), d.type_name || d.document_type],
        [__("Department"), d.department],
        [__("Version"), d.version_number],
        [__("Prepared by"), d.prepared_by_name],
        [__("Document owner"), d.document_owner_name],
        [__("GMP impact"), d.gmp_impact && __(d.gmp_impact)],
        [__("Valid for"), d.validity_period && __(d.validity_period)],
        [__("Training required"), window.cint(d.requires_training) ? __("Yes") : __("No")],
        [__("Effective date"), date(d.effective_date)],
        [__("Expiry date"), date(d.expiry_date)],
        [__("Reason for change"), d.reason_for_change],
    ].filter(([, value]) => value !== null && value !== undefined && value !== "");
});

const other_versions = computed(() => data.value.versions.filter((v) => v.name !== doc.value.name));

async function get(kind, method, args, fallback) {
    downloading.value = kind;
    try {
        await download(method, args, fallback);
    } catch (e) {
        frappe.msgprint({ title: __("Download failed"), message: frappe.utils.escape_html(e.message), indicator: "red" });
    } finally {
        downloading.value = "";
    }
}
const pdf = (variant) => get(variant, "download_watermarked_pdf", { docname: doc.value.name, variant }, `${doc.value.name}.pdf`);

function done(result) {
    chosen.value = null;
    if (result?.revision) return go("edit", result.revision);
    load();
}
</script>

<template>
    <p v-if="failed" class="dmsc-empty">
        {{ __("{0} could not be opened.", [argument]) }}
        <button type="button" class="dmsc-button" @click="load">{{ __("Try again") }}</button>
    </p>
    <div v-else-if="!data" class="dmsc-loading" :aria-label="__('Loading')"><i></i><i></i><i></i></div>
    <article v-else>
        <ol v-if="data.ancestors.length" class="dmsc-path" :aria-label="__('Belongs under')">
            <li v-for="parent in data.ancestors" :key="parent.name">
                <button type="button" @click="go('document', parent.name)">{{ title_of(parent) }}</button>
            </li>
        </ol>
        <header class="dmsc-title">
            <div>
                <h2 dir="auto">{{ title_of(doc) }}</h2>
                <p dir="auto">{{ title_of(doc) === doc.document_name_fa ? doc.document_name_en : doc.document_name_fa }}</p>
            </div>
            <span><bdi class="dmsc-id">{{ doc.name }}</bdi><StatusBadge :status="doc.status" /></span>
        </header>

        <section class="dmsc-now" :data-tone="now.tone">
            <div>
                <h3 dir="auto">{{ now.title }}</h3>
                <p v-if="now.text" dir="auto">{{ now.text }}</p>
                <p v-if="data.successor">
                    {{ !data.successor.approved ? __("A new version is being prepared:") : doc.status === "obsolete" ? __("It was replaced by") : __("The next version is already approved:") }}
                    <button type="button" class="dmsc-text-button" @click="go('document', data.successor.name)"><bdi>{{ data.successor.name }}</bdi></button>
                </p>
            </div>
            <div class="dmsc-actions">
                <button v-if="data.can_edit" type="button" class="dmsc-button" :class="{ primary: doc.status === 'returned' || !doc.file_name }" @click="go('edit', doc.name)">
                    <Icon name="edit" />{{ doc.status === "returned" ? __("Make the changes") : __("Continue editing") }}
                </button>
                <button
                    v-for="action in forward"
                    :key="action.action"
                    type="button"
                    class="dmsc-button"
                    :class="{ primary: !(data.can_edit && (doc.status === 'returned' || !doc.file_name)) }"
                    @click="chosen = action"
                >
                    {{ label_of(action) }}
                </button>
                <button v-for="action in other" :key="action.action" type="button" class="dmsc-button" :class="{ danger: action.kind === 'cancel' }" @click="chosen = action">
                    {{ label_of(action) }}
                </button>
                <button v-if="data.can_revise" type="button" class="dmsc-button" @click="chosen = { kind: 'revise', action: 'revise' }">
                    <Icon name="copy" />{{ __("Start a new version") }}
                </button>
            </div>
        </section>

        <section class="dmsc-card">
            <h3>{{ __("Approval") }}</h3>
            <StageTracker :progress="data.progress" />
        </section>

        <div class="dmsc-flow">
            <section class="dmsc-card">
                <h3>{{ __("Files") }}</h3>
                <div class="dmsc-files">
                    <template v-if="data.downloads.pdf">
                        <button type="button" class="dmsc-button" :disabled="Boolean(downloading)" @click="pdf('uncontrolled')">
                            <Icon name="download" />{{ downloading === "uncontrolled" ? __("Preparing…") : __("PDF, uncontrolled copy") }}
                        </button>
                        <button type="button" class="dmsc-button" :disabled="Boolean(downloading)" @click="pdf('plain')">
                            <Icon name="download" />{{ downloading === "plain" ? __("Preparing…") : __("PDF, plain") }}
                        </button>
                    </template>
                    <button v-if="data.downloads.word" type="button" class="dmsc-button" :disabled="Boolean(downloading)" @click="get('word', 'download_word_document', { docname: doc.name }, doc.name)">
                        <Icon name="download" />{{ __("Clean source file") }}
                    </button>
                    <button v-if="data.downloads.source" type="button" class="dmsc-button" :disabled="Boolean(downloading)" @click="get('source', doc.attachment_file, {}, doc.file_name)">
                        <Icon name="download" />{{ __("Uploaded template") }}
                    </button>
                </div>
                <p v-if="!data.downloads.pdf" class="dmsc-muted">{{ __("The PDF is created when the document is published.") }}</p>
            </section>
            <section class="dmsc-card">
                <h3>{{ __("Details") }}</h3>
                <dl class="dmsc-facts">
                    <template v-for="[label, value] in facts" :key="label"><dt>{{ label }}</dt><dd dir="auto">{{ value }}</dd></template>
                </dl>
            </section>

            <section v-if="data.children.length" class="dmsc-card">
                <h3>{{ __("Belongs under this document ({0})", [data.children.length]) }}</h3>
                <div class="dmsc-list flat"><DocRow v-for="child in data.children" :key="child.name" :doc="child" /></div>
            </section>
            <section v-if="data.references.length" class="dmsc-card">
                <h3>{{ __("Refers to") }}</h3>
                <div class="dmsc-list flat"><DocRow v-for="(row, i) in data.references" :key="i" :doc="row" :note="__(row.reference_type)" /></div>
            </section>
            <section v-if="data.referenced_by.length" class="dmsc-card">
                <h3>{{ __("Referred to by") }}</h3>
                <div class="dmsc-list flat"><DocRow v-for="(row, i) in data.referenced_by" :key="i" :doc="row" :note="__(row.reference_type)" /></div>
            </section>
            <section v-if="other_versions.length" class="dmsc-card">
                <h3>{{ __("Other versions") }}</h3>
                <div class="dmsc-list flat"><DocRow v-for="row in other_versions" :key="row.name" :doc="row" :note="__('Version {0}', [row.version_number])" /></div>
            </section>
        </div>

        <p class="dmsc-muted">
            <button type="button" class="dmsc-text-button" @click="open_form(doc.name)">{{ __("Open the full form") }}</button>
            {{ __("for comments, the change log and every field.") }}
        </p>

        <ActionDialog v-if="chosen" :action="chosen" :label="label_of(chosen)" :doc="doc" :progress="data.progress" @close="chosen = null" @done="done" />
    </article>
</template>
