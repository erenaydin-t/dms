<script setup>
import { ref } from "vue";
import { upload } from "../api";
import Icon from "./Icon.vue";

const props = defineProps({
    fileName: { type: String, default: "" },
    invalid: Boolean,
});
const emit = defineEmits(["uploaded", "uploading"]);

const ALLOWED = [".docx", ".xlsx", ".vsdx"];
const input = ref(null);
const over = ref(false);
const progress = ref(null);
const error = ref("");

async function take(files) {
    over.value = false;
    const file = files && files[0];
    if (!file || progress.value !== null) return;
    error.value = "";
    if (!ALLOWED.some((extension) => file.name.toLowerCase().endsWith(extension))) {
        error.value = __("{0} is not a Word, Excel or Visio file (.docx, .xlsx, .vsdx).", [file.name]);
        return;
    }
    const limit = frappe.boot.max_file_size;
    if (limit && file.size > limit) {
        error.value = __("{0} is larger than the {1} MB this site accepts.", [file.name, Math.floor(limit / 1048576)]);
        return;
    }
    progress.value = 0;
    emit("uploading", true);
    try {
        const saved = await upload(file, (percent) => (progress.value = percent));
        emit("uploaded", { url: saved.file_url, name: file.name });
    } catch (e) {
        error.value = e.message;
    } finally {
        progress.value = null;
        emit("uploading", false);
        input.value.value = "";
    }
}
</script>

<template>
    <div>
        <div
            class="dmsc-drop"
            :class="{ over, invalid, filled: props.fileName }"
            @dragover.prevent="over = true"
            @dragleave="over = false"
            @drop.prevent="take($event.dataTransfer.files)"
        >
            <template v-if="progress !== null">
                <strong>{{ __("Uploading") }} {{ progress }}%</strong>
                <progress :value="progress" max="100"></progress>
            </template>
            <template v-else>
                <Icon :name="props.fileName ? 'file' : 'upload'" />
                <strong v-if="props.fileName"
                    ><bdi>{{ props.fileName }}</bdi></strong
                >
                <strong v-else>{{ __("Drop your file here") }}</strong>
                <button type="button" class="dmsc-button" @click="input.click()">
                    {{ props.fileName ? __("Replace file") : __("Choose file") }}
                </button>
                <small>{{ __("Word, Excel or Visio: .docx, .xlsx, .vsdx") }}</small>
            </template>
        </div>
        <input ref="input" type="file" hidden :accept="ALLOWED.join(',')" @change="take($event.target.files)" />
        <p v-if="error" class="dmsc-error" role="alert">{{ error }}</p>
    </div>
</template>
