<script setup>
defineProps({ name: { type: String, required: true } });

const PATHS = {
    plus: "M12 5v14M5 12h14",
    check: "M5 12.5l4.5 4.5L19 7.5",
    close: "M6 6l12 12M18 6L6 18",
    search: "M11 4a7 7 0 1 0 0 14 7 7 0 0 0 0-14zM20 20l-4-4",
    file: "M6 3h8l4 4v14H6zM14 3v4h4",
    upload: "M12 16V5M7.5 9.5L12 5l4.5 4.5M5 19h14",
    download: "M12 5v11M7.5 11.5L12 16l4.5-4.5M5 19h14",
    next: "M9 6l6 6-6 6",
    back: "M20 12H5M11 6l-6 6 6 6",
    clock: "M12 4a8 8 0 1 0 0 16 8 8 0 0 0 0-16zM12 8v4l3 2",
    alert: "M12 4l9 16H3zM12 10v4M12 17v.01",
    edit: "M5 19l1-4L16 5l3 3L9 18zM14 7l3 3",
    copy: "M9 9h10v11H9zM5 15V4h10",
};
</script>

<template>
    <svg class="dmsc-icon" :class="{ flips: name === 'next' || name === 'back' }" viewBox="0 0 24 24" aria-hidden="true">
        <path :d="PATHS[name]" />
    </svg>
</template>
