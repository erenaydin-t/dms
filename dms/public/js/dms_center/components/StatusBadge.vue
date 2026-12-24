<script setup>
import { status_label } from "../words";
defineProps({ status: { type: String, required: true } });
</script>

<template>
    <span class="dmsc-badge" :data-status="status">{{ status_label(status) }}</span>
</template>
