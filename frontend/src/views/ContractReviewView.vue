<script setup lang="ts">
import { computed, nextTick, onMounted, ref, watch } from "vue";
import { useRoute, RouterLink } from "vue-router";
import Message from "primevue/message";
import Button from "primevue/button";
import ToggleSwitch from "primevue/toggleswitch";
import SideBySideReview, {
  type ReviewActions,
} from "@/components/SideBySideReview.vue";
import {
  getReview,
  validateFinding,
  submitFeedback,
  decideRedline,
  downloadRevisedDocument,
  getMe,
  type ReviewResponse,
} from "@/lib/api";
import { errMsg, downloadBlob } from "@/lib/errors";

const route = useRoute();
const contractId = computed(() => String(route.params.id ?? ""));

type LoadState =
  | { status: "loading" }
  | { status: "error"; message: string }
  | { status: "ready"; review: ReviewResponse };

const state = ref<LoadState>({ status: "loading" });

// An approved document's review is locked: its validation and redline
// decisions can no longer be changed (review_status becomes "Selesai" when the
// approver records "disetujui" — Kebutuhan 17.5).
const isApproved = computed(
  () =>
    state.value.status === "ready" &&
    state.value.review.review_status === "Selesai",
);
const actionMsg = ref<string | null>(null);
// Hide clauses whose finding has already been validated (resolved).
const hideResolved = ref(false);
const downloadingRevised = ref(false);
// clause_id to scroll to / highlight, from a ?clause= deep link (Dashboard).
const highlightClauseId = ref<string | null>(null);

async function scrollToHighlightedClause() {
  const clauseId = highlightClauseId.value;
  if (!clauseId) return;
  // Wait for the rows to render, then scroll the target clause into view.
  await nextTick();
  const el = document.getElementById(`clause-${clauseId}`);
  if (el) {
    el.scrollIntoView({ behavior: "smooth", block: "start" });
  }
  // Clear the highlight after its flash animation so it does not re-trigger
  // on later re-renders (e.g. after validating a finding).
  window.setTimeout(() => {
    highlightClauseId.value = null;
  }, 2600);
}

async function downloadRevised() {
  if (!contractId.value) return;
  downloadingRevised.value = true;
  actionMsg.value = null;
  try {
    const { blob, filename, formattingPreserved } =
      await downloadRevisedDocument(contractId.value);
    downloadBlob(blob, filename);
    actionMsg.value = formattingPreserved
      ? "Dokumen revisi berhasil diunduh. Perubahan tampil sebagai Track Changes beserta komentar di Word."
      : "Dokumen revisi diunduh dengan Track Changes dan komentar, tetapi format dokumen asli tidak dapat dipertahankan (sumber bukan .docx).";
  } catch (err) {
    actionMsg.value = `Gagal mengunduh dokumen revisi - ${errMsg(err)}`;
  } finally {
    downloadingRevised.value = false;
  }
}

async function load() {
  if (!contractId.value) {
    state.value = { status: "error", message: "Contract id tidak ada di URL." };
    return;
  }
  state.value = { status: "loading" };
  // Pick up a ?clause= deep link (e.g. from the Dashboard compliance issues).
  const clauseParam = route.query.clause;
  highlightClauseId.value = Array.isArray(clauseParam)
    ? (clauseParam[0] ?? null)
    : (clauseParam ?? null);
  try {
    const review = await getReview(contractId.value);
    state.value = { status: "ready", review };
    void scrollToHighlightedClause();
  } catch (err) {
    state.value = { status: "error", message: errMsg(err) };
  }
}

const actions: ReviewActions = {
  validateFinding: async (findingId, status, reason) => {
    try {
      await validateFinding(findingId, { status, reason });
      const reasonText = reason ? ` (${reason})` : "";
      actionMsg.value = `Temuan ${findingId.slice(0, 8)} → ${status}${reasonText}`;
      // Refresh data without scroll
      if (state.value.status === "ready") {
        const review = await getReview(contractId.value);
        state.value = { status: "ready", review };
      }
      window.setTimeout(() => {
        actionMsg.value = null;
      }, 3000);
    } catch (err) {
      actionMsg.value = `Validasi gagal - ${errMsg(err)}`;
    }
  },
  submitFeedback: async (findingId, text) => {
    try {
      await submitFeedback(findingId, text);
      actionMsg.value = "Feedback tersimpan";
      window.setTimeout(() => {
        actionMsg.value = null;
      }, 3000);
    } catch (err) {
      actionMsg.value = `Feedback gagal - ${errMsg(err)}`;
    }
  },
  decideRedline: async (redlineId, decision) => {
    try {
      await decideRedline(redlineId, decision);
      actionMsg.value = `Redline ${redlineId.slice(0, 8)} → ${decision}`;
      // Refresh data without scroll
      if (state.value.status === "ready") {
        const review = await getReview(contractId.value);
        state.value = { status: "ready", review };
      }
      window.setTimeout(() => {
        actionMsg.value = null;
      }, 3000);
    } catch (err) {
      actionMsg.value = `Keputusan redline gagal - ${errMsg(err)}`;
    }
  },
};

// Clause domains the current role may validate (null until known; the backend
// enforces the rule either way).
const allowedDomains = ref<string[] | null>(null);
async function loadMe() {
  try {
    allowedDomains.value = (await getMe()).validation_domains;
  } catch {
    allowedDomains.value = null;
  }
}

watch(contractId, load);
onMounted(() => {
  void loadMe();
  void load();
});
</script>

<template>
  <div class="page-header">
    <RouterLink :to="`/contracts/${encodeURIComponent(contractId)}`" class="back-link">
      &larr; Document detail
    </RouterLink>
  </div>

  <Message
    v-if="actionMsg"
    severity="info"
    :closable="true"
    data-testid="review-action-msg"
    class="action-toast"
  >
    {{ actionMsg }}
  </Message>

  <p v-if="state.status === 'loading'" data-testid="review-loading">
    Memuat tinjauan untuk <code>{{ contractId }}</code>&hellip;
  </p>

  <div v-else-if="state.status === 'error'" class="card" data-testid="review-error">
    <p style="color: #b91c1c; font-weight: 600">Gagal memuat tinjauan.</p>
    <p class="muted">{{ state.message }}</p>
    <p class="muted" style="font-size: 0.9rem">
      Pastikan backend berjalan, token terisi, ID kontrak benar, dan dokumen sudah
      diunggah (HTTP 404 berarti Contract_Document tidak ditemukan).
    </p>
  </div>

  <template v-else-if="state.status === 'ready'">
    <div class="review-toolbar" data-testid="review-toolbar">
      <label class="hide-resolved-toggle">
        <ToggleSwitch v-model="hideResolved" />
        <span>Hide resolved</span>
      </label>
      <Button
        label="Download revised document"
        icon="pi pi-file-export"
        size="small"
        outlined
        :loading="downloadingRevised"
        :disabled="downloadingRevised"
        @click="downloadRevised"
      />
    </div>

    <SideBySideReview
      :review="state.review"
      :actions="actions"
      :hide-resolved="hideResolved"
      :highlight-clause-id="highlightClauseId"
      :readonly="isApproved"
      :allowed-domains="allowedDomains"
    />
  </template>
</template>

<style scoped>
.back-link {
  color: var(--p-primary-color, #10b981);
  text-decoration: none;
  font-weight: 500;
}
.review-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 1rem;
  flex-wrap: wrap;
  margin-bottom: 1rem;
}
.hide-resolved-toggle {
  display: inline-flex;
  align-items: center;
  gap: 0.5rem;
  font-size: 0.9rem;
  color: var(--text-muted);
  cursor: pointer;
}
.action-toast {
  position: fixed;
  top: 1rem;
  right: 1rem;
  z-index: 1000;
  max-width: 400px;
  box-shadow: 0 4px 12px rgba(0, 0, 0, 0.15);
}
</style>
