<script setup>
import { ref } from "vue";
import { read } from "../api";
import StructureLevel from "../components/StructureLevel.vue";

const top = ref(null);
const failed = ref(false);

async function load() {
    failed.value = false;
    top.value = await read("get_structure").catch(() => {
        failed.value = true;
        return null;
    });
}
load();
</script>

<template>
    <div class="dmsc-head">
        <div>
            <h2>{{ __("How the documents belong together") }}</h2>
            <p class="dmsc-muted">{{ __("Open a document to see what belongs under it. You set a document's parent in step 4 when you create or revise it.") }}</p>
        </div>
    </div>
    <p v-if="failed" class="dmsc-empty">
        {{ __("The structure could not be loaded.") }}
        <button type="button" class="dmsc-button" @click="load">{{ __("Try again") }}</button>
    </p>
    <div v-else-if="!top" class="dmsc-loading" :aria-label="__('Loading')"><i></i><i></i><i></i></div>
    <p v-else-if="!top.rows.length" class="dmsc-empty">{{ __("There are no documents in use yet.") }}</p>
    <div v-else class="dmsc-list"><StructureLevel :first="top" :parent="null" /></div>
</template>
