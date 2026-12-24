<script setup>
import { computed, ref } from "vue";
import { read } from "../api";
import DocRow from "../components/DocRow.vue";
import Icon from "../components/Icon.vue";
import { go } from "../route";

const data = ref(null);
const failed = ref(false);

async function load() {
    failed.value = false;
    data.value = await read("get_home").catch(() => {
        failed.value = true;
        return null;
    });
}
load();

const FIGURES = [
    { key: "effective", label: __("In force") },
    { key: "in_review", label: __("In approval") },
    { key: "draft", label: __("Drafts") },
    { key: "scheduled", label: __("Not yet in force") },
    { key: "due", label: __("Review due in 60 days") },
];
const nothing_yet = computed(
    () => data.value && !Object.values(data.value.counts).some(Boolean) && data.value.can_create
);
</script>

<template>
    <p v-if="failed" class="dmsc-empty">
        {{ __("Your documents could not be loaded.") }}
        <button type="button" class="dmsc-button" @click="load">{{ __("Try again") }}</button>
    </p>
    <div v-else-if="!data" class="dmsc-loading" :aria-label="__('Loading')"><i></i><i></i><i></i></div>

    <section v-else-if="nothing_yet" class="dmsc-start">
        <h2>{{ __("Create your first controlled document") }}</h2>
        <ol>
            <li><strong>{{ __("Describe it") }}</strong><span>{{ __("Type, department and title. The ID is assigned for you.") }}</span></li>
            <li><strong>{{ __("Add the file") }}</strong><span>{{ __("Upload the Word, Excel or Visio source.") }}</span></li>
            <li><strong>{{ __("Send it") }}</strong><span>{{ __("The approvers are asked in turn, and you can follow where it is.") }}</span></li>
        </ol>
        <button type="button" class="dmsc-button primary" @click="go('new')"><Icon name="plus" />{{ __("New document") }}</button>
    </section>

    <template v-else>
        <div class="dmsc-head">
            <h2>
                {{ data.counts.waiting ? __("Waiting for you ({0})", [data.counts.waiting]) : __("Nothing is waiting for you") }}
            </h2>
            <button v-if="data.can_create" type="button" class="dmsc-button primary" @click="go('new')">
                <Icon name="plus" />{{ __("New document") }}
            </button>
        </div>
        <div v-if="data.waiting.length" class="dmsc-list tasks">
            <DocRow v-for="doc in data.waiting" :key="doc.name" :doc="doc" show="task" />
        </div>
        <p v-else class="dmsc-muted">{{ __("Documents that need your approval or changes appear here, longest waiting first.") }}</p>

        <ul class="dmsc-figures">
            <li v-for="figure in FIGURES" :key="figure.key">
                <button type="button" @click="go('documents', figure.key)">
                    <strong>{{ data.counts[figure.key] }}</strong><span>{{ figure.label }}</span>
                </button>
            </li>
        </ul>

        <div class="dmsc-columns">
            <section v-if="data.in_progress.length">
                <h3>{{ __("Your documents in approval") }}</h3>
                <div class="dmsc-list"><DocRow v-for="doc in data.in_progress" :key="doc.name" :doc="doc" /></div>
            </section>
            <section v-if="data.due.length">
                <h3>{{ __("Review due soon") }}</h3>
                <div class="dmsc-list"><DocRow v-for="doc in data.due" :key="doc.name" :doc="doc" show="due" /></div>
            </section>
        </div>
    </template>
</template>
