<script setup lang="ts">
/**
 * CitationLink — renders a Citation with optional file_ref as either an
 * external link (http/https URL), a download button (local file), or plain text
 * (no file_ref). Follows the pattern from KnowledgeView's File Ref rendering.
 */
import { computed } from "vue";
import Button from "primevue/button";
import { errMsg, downloadBlob } from "@/lib/errors";
import { downloadRegulationFile, downloadArticleFile } from "@/lib/api";
import type { CitationView } from "@/lib/api";

const props = defineProps<{
  citation: CitationView;
  /**
   * For local file downloads, need to know the source type ("regulation" | "article")
   * This is inferred from context but can be overridden.
   */
  sourceType?: "regulation" | "article";
}>();

const emit = defineEmits<{
  error: [message: string];
}>();

/**
 * Determine if file_ref is an external URL (http:// or https://).
 */
const isExternalUrl = computed(() => {
  if (!props.citation.file_ref) return false;
  return (
    props.citation.file_ref.startsWith("http://") ||
    props.citation.file_ref.startsWith("https://")
  );
});

/**
 * Determine if file_ref is a local file reference.
 */
const isLocalFile = computed(() => {
  return !!(props.citation.file_ref && !isExternalUrl.value);
});

/**
 * Download a local file. Extract the file ID from the file_ref if possible.
 * For simplicity, assume the file_ref is the ID itself (as set by the backend).
 */
async function downloadFile() {
  try {
    if (typeof props.citation.file_ref !== "string" || !props.citation.file_ref) {
      return;
    }
    const type = props.sourceType || "regulation";
    const { blob, filename } =
      type === "regulation"
        ? await downloadRegulationFile(props.citation.file_ref)
        : await downloadArticleFile(props.citation.file_ref);
    downloadBlob(blob, filename);
  } catch (err) {
    emit("error", errMsg(err));
  }
}

/**
 * Format the citation text for display (same as formatCitation in SideBySideReview).
 */
function formatCitationText(): string {
  const basePart = `${props.citation.jenis_peraturan} No. ${props.citation.nomor} Tahun ${props.citation.tahun} ${props.citation.pasal}`;
  const withAyat = props.citation.ayat ? `${basePart} ${props.citation.ayat}` : basePart;
  return props.citation.status_flag ? `${withAyat} [${props.citation.status_flag}]` : withAyat;
}
</script>

<template>
  <template v-if="isExternalUrl">
    <!-- External link: render as <a> with external-link icon -->
    <a
      :href="(citation.file_ref as string)"
      target="_blank"
      rel="noopener noreferrer"
      :title="(citation.file_ref as string)"
      class="citation-link"
      :aria-label="`External link to ${formatCitationText()}`"
    >
      {{ formatCitationText() }}
      <i class="pi pi-external-link" style="margin-left: 0.3rem; font-size: 0.9em"></i>
    </a>
  </template>
  <template v-else-if="isLocalFile">
    <!-- Local file: render as download button -->
    <span class="citation-link-wrapper">
      <span class="citation-text">{{ formatCitationText() }}</span>
      <Button
        icon="pi pi-download"
        text
        rounded
        size="small"
        :title="`Download: ${(citation.file_ref as string)}`"
        :aria-label="`Download file for ${formatCitationText()}`"
        @click="downloadFile"
        style="padding: 0.2rem 0.4rem; margin-left: 0.3rem"
      />
    </span>
  </template>
  <template v-else>
    <!-- No file_ref: render as plain text -->
    <span class="citation-text">{{ formatCitationText() }}</span>
  </template>
</template>

<style scoped>
.citation-link {
  color: #0066cc;
  text-decoration: none;
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  transition: opacity 0.2s ease;
}

.citation-link:hover {
  opacity: 0.8;
  text-decoration: underline;
}

.citation-link:focus-visible {
  outline: 2px solid #0066cc;
  outline-offset: 2px;
  border-radius: 2px;
}

.citation-link-wrapper {
  display: inline-flex;
  align-items: center;
  gap: 0;
}

.citation-text {
  color: inherit;
}

/* Ensure the download button is vertically centered */
:deep(.p-button) {
  vertical-align: middle;
}
</style>
