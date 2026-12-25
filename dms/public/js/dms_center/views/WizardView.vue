<script setup>
import { computed, nextTick, reactive, ref, watch } from "vue";
import { read, write } from "../api";
import DocumentPicker from "../components/DocumentPicker.vue";
import FileDrop from "../components/FileDrop.vue";
import Icon from "../components/Icon.vue";
import LinkField from "../components/LinkField.vue";
import { go } from "../route";
import { date } from "../words";

const props = defineProps({ argument: { type: String, default: null } });
const emit = defineEmits(["unsaved"]);

const STEPS = [
    { key: "about", label: __("What is it?") },
    { key: "rules", label: __("Validity and impact") },
    { key: "file", label: __("File") },
    { key: "links", label: __("Related documents") },
    { key: "send", label: __("Check and send") },
];
const IMPACT_HELP = {
    Critical: __("Directly affects product quality or patient safety"),
    Major: __("Affects a GMP process or record"),
    Minor: __("Little or no effect on quality"),
};

const setup = ref(null);
const failed = ref(false);
const step = ref(0);
const reached = ref(0);
const tried = reactive({});
const saving = ref("");
const uploading = ref(false);
const heading = ref(null);
const identity = ref({ value: null, error: null });
const route = ref(null);
const file_name = ref("");
const titles = reactive({});
const values = reactive({
    document_type: "",
    department: "",
    document_name_en: "",
    document_name_fa: "",
    reason_for_change: "",
    gmp_impact: "",
    validity_period: "",
    requires_training: 0,
    document_owner: "",
    set_effective_date: 0,
    effective_date: "",
    word_template: "",
    attachment_file: "",
    parent_gmp_document: "",
    references: [],
});
const draft = computed(() => setup.value?.doc);

async function load() {
    failed.value = false;
    const data = await read("get_wizard", props.argument ? { name: props.argument } : {}).catch(() => null);
    if (!data) return (failed.value = true);
    if (data.doc) {
        for (const field of Object.keys(values)) values[field] = data.doc[field] ?? values[field];
        file_name.value = data.doc.file_name || "";
        Object.assign(titles, data.doc.titles);
        reached.value = STEPS.length - 1;
    } else {
        values.department = data.employee?.department || "";
        values.document_owner = data.employee?.name || "";
        if (data.templates.length === 1) values.word_template = data.templates[0];
    }
    setup.value = data;
    await nextTick();
    watch(values, () => emit("unsaved", true), { deep: true });
    if (!data.doc) watch(() => [values.document_type, values.department], check_identity, { immediate: true });
}
load();

let identity_request = 0;
async function check_identity() {
    const mine = ++identity_request;
    identity.value = { value: null, error: null };
    if (!values.document_type || !values.department) return;
    const { document_type, department } = values;
    const result = await read("check_identity", { document_type, department }).catch(() => null);
    if (mine === identity_request && result) identity.value = result;
}

const problems = computed(() => {
    const required = __("Required");
    const blank = (field) => (String(values[field] || "").trim() ? {} : { [field]: required });
    return {
        about: {
            ...blank("document_type"),
            ...blank("department"),
            ...(identity.value.error ? { department: identity.value.error } : {}),
            ...blank("document_name_en"),
            ...blank("document_name_fa"),
            ...(draft.value?.revision_of ? blank("reason_for_change") : {}),
        },
        rules: {
            ...blank("validity_period"),
            ...(values.set_effective_date ? blank("effective_date") : {}),
        },
        file: {
            ...blank("word_template"),
            ...(uploading.value ? { attachment_file: __("The upload is still running") } : blank("attachment_file")),
        },
        links: values.references.some((row) => !row.referenced_document || !row.reference_type)
            ? { references: __("Choose a document and a relation in every row, or remove the row.") }
            : {},
        send: {},
    };
});
const complete = (key) => Object.keys(problems.value[key]).length === 0;
const incomplete = computed(() => STEPS.filter((s) => !complete(s.key)));
const problem = (field) => {
    const key = STEPS[step.value].key;
    return tried[key] ? problems.value[key][field] : "";
};

async function move(index) {
    step.value = index;
    reached.value = Math.max(reached.value, index);
    if (STEPS[index].key === "send") load_route();
    await nextTick();
    heading.value?.focus();
    heading.value?.scrollIntoView({ block: "nearest" });
}

async function next() {
    const key = STEPS[step.value].key;
    tried[key] = true;
    if (complete(key)) return move(step.value + 1);
    await nextTick();
    document.querySelector(".dmsc-wizard .invalid")?.focus();
}

function jump(index) {
    if (index <= reached.value) move(index);
}

function fix(key) {
    tried[key] = true;
    move(STEPS.findIndex((s) => s.key === key));
}

async function load_route() {
    route.value = null;
    if (!values.department) return;
    route.value = await read("get_approval_route", {
        department: values.department,
        ...(draft.value ? { name: draft.value.name } : {}),
    }).catch(() => ({ value: null, error: __("The approvers could not be checked.") }));
}

async function save(send) {
    if (saving.value || incomplete.value.length) return;
    saving.value = send ? "send" : "draft";
    try {
        const saved = await write("save_document", {
            values: JSON.stringify(values),
            name: draft.value?.name,
            modified: draft.value?.modified,
            send: send ? 1 : 0,
        });
        emit("unsaved", false);
        await nextTick();
        frappe.show_alert(
            {
                message: send
                    ? __("{0} was sent to {1}", [saved.name, saved.pending_with_name])
                    : __("{0} is saved as a draft", [saved.name]),
                indicator: "green",
            },
            7
        );
        go("document", saved.name);
    } catch (e) {
        // The server's message is on screen; everything entered is kept.
    } finally {
        saving.value = "";
    }
}

function leave() {
    if (draft.value) go("document", draft.value.name);
    else go("home");
}

const named = (name) => (name && titles[name] ? `${titles[name]} (${name})` : name);
const type_label = computed(
    () => setup.value.types.find((t) => t.name === values.document_type)?.type_name || values.document_type
);
const summary = computed(() => [
    {
        key: "about",
        rows: [
            [__("Type"), type_label.value],
            [__("Department"), values.department],
            [__("English title"), values.document_name_en],
            [__("Persian title"), values.document_name_fa],
            [__("Reason for change"), draft.value?.revision_of && values.reason_for_change],
        ],
    },
    {
        key: "rules",
        rows: [
            [__("GMP impact"), values.gmp_impact && __(values.gmp_impact)],
            [__("Valid for"), values.validity_period && __(values.validity_period)],
            [__("Training required"), values.requires_training ? __("Yes") : __("No")],
            [__("In force from"), values.set_effective_date ? date(values.effective_date) : __("the day it is approved")],
        ],
    },
    {
        key: "file",
        rows: [
            [__("File"), file_name.value],
            [__("Template"), values.word_template],
        ],
    },
    {
        key: "links",
        rows: [
            [__("Belongs under"), named(values.parent_gmp_document) || __("Nothing")],
            [__("Refers to"), values.references.map((r) => named(r.referenced_document)).filter(Boolean).join(", ") || __("Nothing")],
        ],
    },
]);
</script>

<template>
    <p v-if="failed" class="dmsc-empty">
        {{ argument ? __("This document cannot be edited here.") : __("You do not have permission to create a GMP Document.") }}
        <button type="button" class="dmsc-button" @click="go('home')">{{ __("Back to my work") }}</button>
    </p>
    <div v-else-if="!setup" class="dmsc-loading" :aria-label="__('Loading')"><i></i><i></i><i></i></div>

    <div v-else class="dmsc-wizard">
        <aside>
            <button type="button" class="dmsc-text-button" @click="leave"><Icon name="back" />{{ __("Close") }}</button>
            <ol class="dmsc-steps">
                <li
                    v-for="(item, index) in STEPS"
                    :key="item.key"
                    :class="{ current: index === step, done: index !== step && index <= reached && complete(item.key), open: index !== step && index <= reached && !complete(item.key) }"
                >
                    <button type="button" :disabled="index > reached" :aria-current="index === step ? 'step' : null" @click="jump(index)">
                        <span class="dmsc-step-number">
                            <Icon v-if="index !== step && index <= reached && complete(item.key)" name="check" />
                            <template v-else>{{ index + 1 }}</template>
                        </span>
                        <span>{{ item.label }}</span>
                    </button>
                </li>
            </ol>
        </aside>

        <form class="dmsc-form" novalidate @submit.prevent="step < STEPS.length - 1 && next()">
            <p class="dmsc-muted">
                {{ draft ? draft.name : __("New document") }} · {{ __("Step {0} of {1}", [step + 1, STEPS.length]) }}
            </p>
            <h2 ref="heading" tabindex="-1">{{ STEPS[step].label }}</h2>

            <p v-if="draft?.revision_of && step === 0" class="dmsc-notice">
                {{ __("This is a new version of {0}, which stays in force until this one is approved. Upload the changed file in step 3.", [draft.revision_of]) }}
            </p>
            <p v-if="draft?.returned" class="dmsc-notice warn" dir="auto">
                {{ __("{0} asked for changes: {1}", [draft.returned.user_name || draft.returned.user, draft.returned.reason]) }}
            </p>

            <!-- 1 -->
            <template v-if="STEPS[step].key === 'about'">
                <fieldset class="dmsc-field" :disabled="Boolean(draft)">
                    <legend>{{ __("Type of document") }}</legend>
                    <div v-if="setup.types.length && setup.types.length <= 8" class="dmsc-choices">
                        <label v-for="type in setup.types" :key="type.name">
                            <input v-model="values.document_type" type="radio" name="dmsc-type" :value="type.name" :class="{ invalid: problem('document_type') }" />
                            <span dir="auto">{{ type.type_name }}</span><small>{{ type.name }}</small>
                        </label>
                    </div>
                    <select v-else-if="setup.types.length" v-model="values.document_type" class="dmsc-input" :class="{ invalid: problem('document_type') }">
                        <option value="" disabled>{{ __("Choose a type") }}</option>
                        <option v-for="type in setup.types" :key="type.name" :value="type.name">{{ type.type_name }} ({{ type.name }})</option>
                    </select>
                    <p v-else class="dmsc-error">{{ __("No document types exist yet. Ask a DMS Manager to add them under GMP Document Type.") }}</p>
                    <p v-if="problem('document_type')" class="dmsc-error">{{ problem("document_type") }}</p>
                </fieldset>

                <div class="dmsc-field">
                    <label for="dmsc-department">{{ __("Department") }}</label>
                    <input v-if="draft" class="dmsc-input" :value="values.department" disabled />
                    <LinkField v-else v-model="values.department" doctype="Department" input-id="dmsc-department" :invalid="Boolean(problem('department'))" />
                    <p v-if="identity.error || problem('department')" class="dmsc-error">{{ identity.error || problem("department") }}</p>
                    <p v-else-if="identity.value" class="dmsc-help">{{ __("The document ID will be") }} <bdi class="dmsc-id">{{ identity.value }}</bdi></p>
                    <p v-else-if="draft" class="dmsc-help">{{ __("Type and department are part of the ID and cannot change.") }}</p>
                </div>

                <div class="dmsc-field half">
                    <label for="dmsc-en">{{ __("English title") }}</label>
                    <input id="dmsc-en" v-model="values.document_name_en" class="dmsc-input" :class="{ invalid: problem('document_name_en') }" dir="ltr" maxlength="140" />
                    <p v-if="problem('document_name_en')" class="dmsc-error">{{ problem("document_name_en") }}</p>
                </div>
                <div class="dmsc-field half">
                    <label for="dmsc-fa">{{ __("Persian title") }}</label>
                    <input id="dmsc-fa" v-model="values.document_name_fa" class="dmsc-input" :class="{ invalid: problem('document_name_fa') }" dir="rtl" lang="fa" maxlength="140" />
                    <p v-if="problem('document_name_fa')" class="dmsc-error">{{ problem("document_name_fa") }}</p>
                </div>
                <div v-if="draft?.revision_of" class="dmsc-field">
                    <label for="dmsc-reason">{{ __("Reason for change") }}</label>
                    <textarea id="dmsc-reason" v-model="values.reason_for_change" class="dmsc-input" :class="{ invalid: problem('reason_for_change') }" rows="3" dir="auto"></textarea>
                    <p v-if="problem('reason_for_change')" class="dmsc-error">{{ problem("reason_for_change") }}</p>
                </div>
            </template>

            <!-- 2 -->
            <template v-else-if="STEPS[step].key === 'rules'">
                <fieldset class="dmsc-field">
                    <legend>{{ __("Valid for") }}</legend>
                    <div class="dmsc-choices">
                        <label v-for="option in setup.options.validity_period" :key="option">
                            <input v-model="values.validity_period" type="radio" name="dmsc-validity" :value="option" :class="{ invalid: problem('validity_period') }" />
                            <span>{{ __(option) }}</span>
                        </label>
                    </div>
                    <p v-if="problem('validity_period')" class="dmsc-error">{{ problem("validity_period") }}</p>
                    <p v-else class="dmsc-help">{{ __("Counted from the effective date. The next review is due one month before it ends.") }}</p>
                </fieldset>
                <fieldset class="dmsc-field">
                    <legend>{{ __("GMP impact") }}</legend>
                    <div class="dmsc-choices tall">
                        <label v-for="option in setup.options.gmp_impact" :key="option">
                            <input v-model="values.gmp_impact" type="radio" name="dmsc-impact" :value="option" />
                            <span>{{ __(option) }}</span><small>{{ IMPACT_HELP[option] }}</small>
                        </label>
                    </div>
                </fieldset>
                <div class="dmsc-field">
                    <label for="dmsc-owner">{{ __("Document owner") }}</label>
                    <LinkField v-model="values.document_owner" doctype="Employee" input-id="dmsc-owner" :title="values.document_owner === setup.employee?.name ? setup.employee.employee_name : ''" />
                </div>
                <label class="dmsc-check">
                    <input v-model="values.requires_training" type="checkbox" :true-value="1" :false-value="0" />
                    <span>{{ __("Staff must be trained on this document") }}</span>
                </label>
                <template v-if="setup.can_set_effective_date">
                    <label class="dmsc-check">
                        <input v-model="values.set_effective_date" type="checkbox" :true-value="1" :false-value="0" @change="values.set_effective_date || (values.effective_date = '')" />
                        <span>{{ __("Set the effective date myself, instead of the day it is approved") }}</span>
                    </label>
                    <div v-if="values.set_effective_date" class="dmsc-field">
                        <label for="dmsc-date">{{ __("Effective date") }}</label>
                        <input id="dmsc-date" v-model="values.effective_date" type="date" class="dmsc-input" :class="{ invalid: problem('effective_date') }" />
                        <p v-if="problem('effective_date')" class="dmsc-error">{{ problem("effective_date") }}</p>
                    </div>
                </template>
            </template>

            <!-- 3 -->
            <template v-else-if="STEPS[step].key === 'file'">
                <div class="dmsc-field">
                    <span class="dmsc-label">{{ __("Source file") }}</span>
                    <FileDrop
                        :file-name="file_name"
                        :invalid="Boolean(problem('attachment_file'))"
                        @uploading="uploading = $event"
                        @uploaded="(values.attachment_file = $event.url), (file_name = $event.name)"
                    />
                    <p v-if="problem('attachment_file')" class="dmsc-error">{{ problem("attachment_file") }}</p>
                    <p v-else class="dmsc-help" v-text="__('Tags such as {{ docname }} in the file are filled in when the document is published.')"></p>
                </div>
                <div class="dmsc-field">
                    <label for="dmsc-template">{{ __("Template") }}</label>
                    <LinkField v-model="values.word_template" doctype="GMP Word Template" input-id="dmsc-template" :invalid="Boolean(problem('word_template'))" />
                    <p v-if="problem('word_template')" class="dmsc-error">{{ problem("word_template") }}</p>
                    <p v-else class="dmsc-help">{{ __("Decides which document details your tags are filled with.") }}</p>
                </div>
            </template>

            <!-- 4 -->
            <template v-else-if="STEPS[step].key === 'links'">
                <p class="dmsc-muted">{{ __("Both are optional. Continue if this document stands on its own.") }}</p>
                <div class="dmsc-field">
                    <label for="dmsc-parent">{{ __("Belongs under") }}</label>
                    <DocumentPicker v-model="values.parent_gmp_document" :titles="titles" :exclude="draft?.name" input-id="dmsc-parent" />
                    <p class="dmsc-help">{{ __("The parent document, for example the SOP a form is used with.") }}</p>
                </div>
                <div class="dmsc-field">
                    <span class="dmsc-label">{{ __("Refers to") }}</span>
                    <div v-for="(row, index) in values.references" :key="index" class="dmsc-reference">
                        <DocumentPicker v-model="row.referenced_document" :titles="titles" :exclude="draft?.name" />
                        <select v-model="row.reference_type" class="dmsc-input" :aria-label="__('Relation')">
                            <option value="" disabled>{{ __("Relation") }}</option>
                            <option v-for="option in setup.options.reference_type" :key="option" :value="option">{{ __(option) }}</option>
                        </select>
                        <button type="button" class="dmsc-icon-button" :aria-label="__('Remove row')" @click="values.references.splice(index, 1)"><Icon name="close" /></button>
                    </div>
                    <p v-if="problem('references')" class="dmsc-error">{{ problem("references") }}</p>
                    <button type="button" class="dmsc-text-button" @click="values.references.push({ referenced_document: '', reference_type: setup.options.reference_type[0] || '', note: '' })">
                        <Icon name="plus" />{{ __("Add a document") }}
                    </button>
                </div>
            </template>

            <!-- 5 -->
            <template v-else>
                <div v-for="group in summary" :key="group.key" class="dmsc-summary">
                    <header>
                        <h3>{{ STEPS.find((s) => s.key === group.key).label }}</h3>
                        <button type="button" class="dmsc-text-button" @click="fix(group.key)">{{ __("Change") }}</button>
                    </header>
                    <dl class="dmsc-facts">
                        <template v-for="[label, value] in group.rows" :key="label"><template v-if="value"><dt>{{ label }}</dt><dd dir="auto">{{ value }}</dd></template></template>
                    </dl>
                    <p v-if="!complete(group.key)" class="dmsc-error">{{ __("Something is missing here.") }}</p>
                </div>
                <div class="dmsc-summary">
                    <header><h3>{{ __("Who will approve") }}</h3></header>
                    <p v-if="!route" class="dmsc-muted">{{ __("Checking…") }}</p>
                    <template v-else>
                        <ol v-if="route.value" class="dmsc-route">
                            <li v-for="person in route.value" :key="person.label"><strong dir="auto">{{ person.user_name || person.user }}</strong><small>{{ person.label }}</small></li>
                        </ol>
                        <p v-if="route.error" class="dmsc-notice warn" dir="auto">{{ route.error }} {{ __("You can save the draft and send it once this is fixed.") }}</p>
                    </template>
                </div>
            </template>

            <footer>
                <button v-if="step > 0" type="button" class="dmsc-button" @click="move(step - 1)">{{ __("Back") }}</button>
                <span class="dmsc-spacer"></span>
                <button v-if="draft && step < STEPS.length - 1 && !incomplete.length" type="button" class="dmsc-button" :disabled="Boolean(saving)" @click="save(false)">
                    {{ saving ? __("Saving…") : __("Save") }}
                </button>
                <button v-if="step < STEPS.length - 1" type="submit" class="dmsc-button primary">{{ __("Next step") }}</button>
                <template v-else>
                    <button type="button" class="dmsc-button" :disabled="Boolean(saving) || incomplete.length > 0" @click="save(false)">
                        {{ saving === "draft" ? __("Saving…") : __("Save as draft") }}
                    </button>
                    <button type="button" class="dmsc-button primary" :disabled="Boolean(saving) || incomplete.length > 0 || !route || Boolean(route.error)" @click="save(true)">
                        {{ saving === "send" ? __("Sending…") : __("Send for approval") }}
                    </button>
                </template>
            </footer>
        </form>

        <!-- Beside the form on a wide screen: what has been entered so far. -->
        <aside v-if="STEPS[step].key !== 'send'" class="dmsc-preview" :aria-label="__('So far')">
            <h3>{{ __("So far") }}</h3>
            <dl class="dmsc-facts">
                <template v-for="[label, value] in summary.slice(0, step + 1).flatMap((group) => group.rows)" :key="label">
                    <template v-if="value"><dt>{{ label }}</dt><dd dir="auto">{{ value }}</dd></template>
                </template>
            </dl>
        </aside>
    </div>
</template>
