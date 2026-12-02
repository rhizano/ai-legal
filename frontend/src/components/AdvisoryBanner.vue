<script setup lang="ts">
/**
 * Persistent Human-in-the-Loop advisory notice (Kebutuhan 23.1, 23.2).
 * No dismiss control by design: while results are shown the notice stays visible.
 */
const ADVISORY_MESSAGE =
  "Hasil bersifat advisory dan bukan keputusan hukum formal.";
</script>

<template>
  <div class="advisory-banner" role="alert" aria-live="polite" data-testid="advisory-banner">
    {{ ADVISORY_MESSAGE }}
  </div>
</template>
