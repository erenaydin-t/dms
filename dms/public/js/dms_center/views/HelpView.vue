<script setup>
import { computed, ref } from "vue";
import { read } from "../api";
import Icon from "../components/Icon.vue";
import { go } from "../route";

const props = defineProps({ argument: { type: String, default: null } });

const manual = ref(null);
const failed = ref(false);

async function load() {
    failed.value = false;
    manual.value = await read("get_manual").catch(() => {
        failed.value = true;
        return null;
    });
}
load();

const index = computed(() => Math.max(0, manual.value.pages.findIndex((page) => page.slug === props.argument)));
const page = computed(() => manual.value.pages[index.value]);
const following = computed(() => manual.value.pages[index.value + 1]);
</script>

<template>
    <p v-if="failed" class="dmsc-empty">
        {{ __("The manual could not be loaded.") }}
        <button type="button" class="dmsc-button" @click="load">{{ __("Try again") }}</button>
    </p>
    <div v-else-if="!manual" class="dmsc-loading" :aria-label="__('Loading')"><i></i><i></i><i></i></div>
    <div v-else class="dmsc-manual" dir="rtl" lang="fa">
        <nav :aria-label="__('Help')">
            <button v-for="(item, i) in manual.pages" :key="item.slug" type="button" :aria-current="i === index ? 'page' : null" @click="go('help', item.slug)">
                {{ item.title }}
            </button>
            <a v-if="manual.wiki" :href="manual.wiki" target="_blank">{{ __("Open in the Wiki") }}</a>
        </nav>
        <article>
            <h2>{{ page.title }}</h2>
            <!-- The app's own files, not user input. -->
            <div class="dmsc-prose" v-html="page.html"></div>
            <button v-if="following" type="button" class="dmsc-button" @click="go('help', following.slug)">
                {{ following.title }}<Icon name="back" />
            </button>
        </article>
    </div>
</template>
