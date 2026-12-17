<script setup lang="ts">
import { onMounted, onUnmounted, ref, computed } from "vue";
import { useRoute, useRouter } from "vue-router";
import { useConfirm } from "primevue/useconfirm";
import Button from "primevue/button";
import ConfirmDialog from "primevue/confirmdialog";
import Message from "primevue/message";
import {
  analyzeContract,
  downloadContractFile,
  getAnalysisStatus,
  getReview,
  type AnalysisStatusResponse,
  type ReviewResponse,
} from "@/lib/api";
import { errMsg, downloadBlob } from "@/lib/errors";
import { formatUtcToDisplayDateTime } from "@/utils/timezone";

const route = useRoute();
const router = useRouter();
const confirm = useConfirm();
const id = computed(() => String(route.params.id ?? ""));

// Run Analysis scenarios (the backend decides the mode; this only mirrors it):
// - never analysed            -> run immediately ("Run Analysis")
// - some failed / not analysed -> retry only those, light confirmation ("Retry Failed Clauses")
// - all analysed successfully  -> destructive full re-run confirmation ("Re-run Analysis")
// - approved (Selesai)         -> button disabled
const hasPriorAnalysis = computed(
  () => (review.value?.clauses_analyzed ?? 0) + (review.value?.clauses_failed ?? 0) > 0,
);

// Clauses that failed or have no Finding yet (only meaningful after a prior run).
const pendingClauses = computed(() => {
  const r = review.value;
  if (!r || !hasPriorAnalysis.value) return 0;
  return Math.max(
    (r.clauses_failed ?? 0),
    r.clauses_total - r.clauses_analyzed,
  );
});

const hasFailedClauses = computed(() => pendingClauses.value > 0);

const allClausesAnalyzedSuccessfully = computed(
  () => hasPriorAnalysis.value && !hasFailedClauses.value && (review.value?.clauses_analyzed ?? 0) > 0,
);

const isApproved = computed(() => review.value?.review_status === "Selesai");
const APPROVED_MESSAGE = "Dokumen sudah disetujui; analisis ulang tidak diizinkan.";

const analyzeLabel = computed(() => {
  if (hasFailedClauses.value) return "Retry Failed Clauses";
  if (allClausesAnalyzedSuccessfully.value) return "Re-run Analysis";
  return "Run Analysis";
});
const review = ref<ReviewResponse | null>(null);
const loadError = ref<string | null>(null);
const busy = ref<string | null>(null);
// True while Run Analysis is in progress (started here or found running on load).
const analysisRunning = computed(() => busy.value === "analyze");
const notice = ref<string | null>(null);

async function load() {
  if (!id.value) return;
  loadError.value = null;
  try {
    review.value = await getReview(id.value);
  } catch (err) {
    review.value = null;
    loadError.value = errMsg(err);
  }
}

// The backend runs analysis in the background (POST returns 202 at once), so the
// page polls the run status until it ends, then reloads the review data.
const POLL_INTERVAL_MS = 3000;
let pollTimer: ReturnType<typeof setTimeout> | null = null;
let unmounted = false;

function describeRun(state: AnalysisStatusResponse, hadFailedBefore: boolean): string {
  if (state.last_error) return `Analisis gagal — ${state.last_error}`;
  const res = state.last_result;
  if (!res) return "Analisis selesai.";
  const failed = res.clauses_failed > 0 ? ` ${res.clauses_failed} klausul gagal.` : "";
  if (res.mode === "full_rerun") {
    return `Analisis ulang seluruh klausul selesai (data sebelumnya dibersihkan): ${res.clauses_total} klausul dianalisis.${failed}`;
  }
  if (hadFailedBefore) {
    return `Analisis ulang ${res.clauses_evaluated ?? res.clauses_total} klausul gagal selesai.${failed}`;
  }
  return `Analisis selesai: ${res.clauses_total} klausul.${failed}`;
}

function watchAnalysis(hadFailedBefore: boolean) {
  busy.value = "analyze";
  const tick = async () => {
    pollTimer = null;
    if (unmounted) return;
    try {
      const state = await getAnalysisStatus(id.value);
      if (unmounted) return;
      if (state.running) {
        pollTimer = setTimeout(tick, POLL_INTERVAL_MS);
        return;
      }
      notice.value = describeRun(state, hadFailedBefore);
      await load();
    } catch (err) {
      if (unmounted) return;
      notice.value = `Gagal memeriksa status analisis — ${errMsg(err)}`;
    }
    busy.value = null;
  };
  void tick();
}

async function doAnalyze() {
  if (!id.value) return;
  busy.value = "analyze";
  notice.value = "Analisis berjalan di background. Halaman ini akan diperbarui setelah selesai.";
  const hadFailedBefore = hasFailedClauses.value;
  try {
    await analyzeContract(id.value);
  } catch (err) {
    notice.value = `Analisis gagal — ${errMsg(err)}`;
    busy.value = null;
    return;
  }
  watchAnalysis(hadFailedBefore);
}

function runAnalyze() {
  if (!id.value || isApproved.value) return;

  // Some clauses failed / missing: only those are retried (light confirmation).
  if (hasFailedClauses.value) {
    confirm.require({
      group: "reanalyze",
      header: "Ulangi klausul yang gagal?",
      message:
        `Hanya ${pendingClauses.value} klausul yang gagal atau belum dianalisis yang akan diulang. ` +
        "Hasil klausul lain tidak berubah. Lanjutkan?",
      acceptLabel: "Retry",
      rejectLabel: "Cancel",
      acceptProps: { severity: "warning" },
      accept: () => {
        void doAnalyze();
      },
    });
    return;
  }

  // All clauses succeeded: destructive full re-run.
  if (allClausesAnalyzedSuccessfully.value) {
    confirm.require({
      group: "reanalyze",
      header: "Analisis ulang seluruh dokumen?",
      message:
        "SEMUA hasil analisis sebelumnya akan dihapus, termasuk validasi (accepted/rejected), " +
        "feedback, dan keputusan redline. Dokumen dipecah ulang menjadi klausul dari file asli, lalu " +
        "seluruh klausul dianalisis ulang dari awal dan " +
        "memanggil kembali MCP/LLM sehingga memakai kredit lagi. Lanjutkan?",
      acceptLabel: "Re-analyze",
      rejectLabel: "Cancel",
      acceptProps: { severity: "danger" },
      accept: () => {
        void doAnalyze();
      },
    });
    return;
  }

  // First-time analysis: no confirmation needed
  void doAnalyze();
}
function openReview() {
  if (!id.value || analysisRunning.value) return;
  // Check if Run Analysis has been performed at least once
  if (!hasPriorAnalysis.value) {
    confirm.require({
      group: "no-analysis",
      header: "Analisis belum dilakukan",
      message:
        "Silakan jalankan 'Run Analysis' terlebih dahulu sebelum membuka review. " +
        "Analisis diperlukan untuk mengidentifikasi klausa dan temuan risiko dalam dokumen.",
      acceptLabel: "Jalankan Analisis",
      rejectLabel: "Batal",
      accept: () => {
        runAnalyze();
      },
    });
    return;
  }
  // Analysis has been done, proceed to review page
  router.push(`/contracts/${encodeURIComponent(id.value)}/review`);
}

function openApprovalSummary() {
  if (!id.value || analysisRunning.value) return;
  // Check if Run Analysis has been performed at least once
  if (!hasPriorAnalysis.value) {
    confirm.require({
      group: "no-analysis",
      header: "Analisis belum dilakukan",
      message:
        "Silakan jalankan 'Run Analysis' terlebih dahulu sebelum membuka approval summary. " +
        "Analisis diperlukan untuk mengidentifikasi klausa dan temuan risiko dalam dokumen.",
      acceptLabel: "Jalankan Analisis",
      rejectLabel: "Batal",
      accept: () => {
        runAnalyze();
      },
    });
    return;
  }
  // Analysis has been done, proceed to approval page
  router.push(`/contracts/${encodeURIComponent(id.value)}/approval`);
}

async function downloadOriginal() {
  if (!id.value || !review.value) return;
  busy.value = "download";
  notice.value = null;
  try {
    const blob = await downloadContractFile(id.value);
    downloadBlob(blob, review.value.nama_file || `contract-${id.value}`);
  } catch (err) {
    notice.value = `Gagal mengunduh file asli — ${errMsg(err)}`;
  } finally {
    busy.value = null;
  }
}

// NOTE: runExport (audit-report PDF/DOCX export) is temporarily removed from
// this view because its buttons are hidden until the export flow is verified.
// The exportAuditReport API in @/lib/api is unchanged; re-add a handler here
// and restore the buttons when the export is tested.

onMounted(async () => {
  await load();
  // A run started earlier (or before a page reload) keeps the button busy until it ends.
  const state = await getAnalysisStatus(id.value).catch(() => null);
  if (state?.running) watchAnalysis(hasFailedClauses.value);
});

onUnmounted(() => {
  unmounted = true;
  if (pollTimer !== null) clearTimeout(pollTimer);
});
</script>

<template>
  <div class="page-header">
    <h1 class="page-title" style="margin-bottom: 0.25rem">Contract_Document</h1>
    <p class="muted" style="margin: 0"><code>{{ id }}</code></p>
  </div>

  <Message
    v-if="loadError"
    severity="error"
    :closable="false"
    data-testid="detail-error"
    style="margin-bottom: 1rem"
  >
    Gagal memuat: {{ loadError }}
  </Message>

  <div v-if="review" class="card" data-testid="detail-summary">
    <table class="detail-table">
      <tbody>
        <tr>
          <td class="k">File name</td>
          <td class="v">
            <a
              href="#"
              class="file-download-link"
              :title="`Download original file: ${review.nama_file}`"
              :aria-busy="busy === 'download'"
              @click.prevent="downloadOriginal"
            >
              <i class="pi pi-download" style="font-size: 0.8rem; margin-right: 0.35rem" />
              {{ review.nama_file }}
            </a>
          </td>
        </tr>
        <tr><td class="k">Review status</td><td class="v">{{ review.review_status }}</td></tr>
        <tr><td class="k">Analysis status</td><td class="v">{{ review.analysis_state }}</td></tr>
        <tr>
          <td class="k">Analysed At</td>
          <td class="v">
            {{ formatUtcToDisplayDateTime(review.analyzed_at) }}
          </td>
        </tr>
        <tr>
          <td class="k">Clauses analyzed</td>
          <td class="v">{{ review.clauses_analyzed }}/{{ review.clauses_total }}</td>
        </tr>
        <tr v-if="(review.clauses_failed ?? 0) > 0">
          <td class="k">Clauses failed</td>
          <td class="v">{{ review.clauses_failed }}</td>
        </tr>
        <tr><td class="k">Final</td><td class="v">{{ review.is_final ? "yes" : "not yet" }}</td></tr>
      </tbody>
    </table>
  </div>

  <div class="form-row" style="margin-bottom: 1rem">
    <!-- Wrapper span: a disabled button does not fire hover events for the tooltip. -->
    <span v-tooltip.top="isApproved ? APPROVED_MESSAGE : null" style="display: inline-block">
      <Button
        :label="busy === 'analyze' ? 'Analyzing...' : analyzeLabel"
        icon="pi pi-cog"
        :disabled="busy !== null || isApproved"
        :loading="busy === 'analyze'"
        @click="runAnalyze"
      />
    </span>
    <Button
      label="Open Review"
      icon="pi pi-eye"
      outlined
      :disabled="analysisRunning"
      @click="openReview"
    />
    <Button
      label="Approval Summary"
      icon="pi pi-check-square"
      outlined
      :disabled="analysisRunning"
      @click="openApprovalSummary"
    />
    <!--
      Export PDF / Export DOCX are hidden for now: the audit-report export has
      not been checked and tested yet. The runExport handler and the
      exportAuditReport API remain intact, so the buttons can be restored here
      once the export flow is verified.
    -->
  </div>

  <Message v-if="notice" severity="info" :closable="false" data-testid="detail-notice">
    {{ notice }}
  </Message>

  <!-- Scoped re-analysis confirmation: custom footer so Re-analyze comes before
       Cancel and each button has a distinct colour (the app-wide ConfirmDialog
       keeps its default Cancel-first order). -->
  <ConfirmDialog group="reanalyze" :style="{ width: '32rem' }">
    <template #container="{ message, acceptCallback, rejectCallback }">
      <div class="confirm-reanalyze">
        <div class="confirm-reanalyze-head">
          <i class="pi pi-exclamation-triangle" />
          <span class="confirm-reanalyze-title">{{ message.header }}</span>
        </div>
        <p class="confirm-reanalyze-message">{{ message.message }}</p>
        <div class="confirm-reanalyze-actions">
          <Button
            :label="message.acceptLabel || 'Re-analyze'"
            icon="pi pi-refresh"
            :severity="message.acceptProps?.severity ?? 'warning'"
            @click="acceptCallback"
          />
          <Button
            :label="message.rejectLabel || 'Cancel'"
            severity="secondary"
            outlined
            @click="rejectCallback"
          />
        </div>
      </div>
    </template>
  </ConfirmDialog>

  <!-- No prior analysis confirmation: informasi bahwa Run Analysis harus dilakukan dulu -->
  <ConfirmDialog group="no-analysis" :style="{ width: '32rem' }">
    <template #container="{ message, acceptCallback, rejectCallback }">
      <div class="confirm-no-analysis">
        <div class="confirm-no-analysis-head">
          <i class="pi pi-info-circle" />
          <span class="confirm-no-analysis-title">{{ message.header }}</span>
        </div>
        <p class="confirm-no-analysis-message">{{ message.message }}</p>
        <div class="confirm-no-analysis-actions">
          <Button
            :label="message.acceptLabel || 'Jalankan Analisis'"
            icon="pi pi-play"
            severity="success"
            @click="acceptCallback"
          />
          <Button
            :label="message.rejectLabel || 'Batal'"
            severity="secondary"
            outlined
            @click="rejectCallback"
          />
        </div>
      </div>
    </template>
  </ConfirmDialog>
</template>

<style scoped>
.detail-table {
  border-collapse: collapse;
}
.detail-table .k {
  padding: 0.25rem 1.5rem 0.25rem 0;
  color: var(--text-muted);
}
.detail-table .v {
  padding: 0.25rem 0;
  font-weight: 600;
}
.file-download-link {
  color: var(--p-primary-color, #1b5e3b);
  text-decoration: none;
  cursor: pointer;
  display: inline-flex;
  align-items: center;
}
.file-download-link:hover {
  text-decoration: underline;
}
.file-download-link[aria-busy="true"] {
  opacity: 0.6;
  pointer-events: none;
}

.confirm-reanalyze {
  display: flex;
  flex-direction: column;
  gap: 0.75rem;
  padding: 1.5rem;
  background: var(--surface-card);
  border-radius: var(--border-radius);
}
.confirm-reanalyze-head {
  display: flex;
  align-items: center;
  gap: 0.6rem;
}
.confirm-reanalyze-head .pi {
  font-size: 1.4rem;
  color: var(--p-amber-500, #f59e0b);
}
.confirm-reanalyze-title {
  font-size: 1.1rem;
  font-weight: 600;
  color: var(--text-primary);
}
.confirm-reanalyze-message {
  margin: 0;
  color: var(--text-muted);
  line-height: 1.5;
}
.confirm-reanalyze-actions {
  display: flex;
  justify-content: flex-end;
  gap: 0.5rem;
  margin-top: 0.5rem;
}

.confirm-no-analysis {
  display: flex;
  flex-direction: column;
  gap: 0.75rem;
  padding: 1.5rem;
  background: var(--surface-card);
  border-radius: var(--border-radius);
}
.confirm-no-analysis-head {
  display: flex;
  align-items: center;
  gap: 0.6rem;
}
.confirm-no-analysis-head .pi {
  font-size: 1.4rem;
  color: var(--p-blue-500, #3b82f6);
}
.confirm-no-analysis-title {
  font-size: 1.1rem;
  font-weight: 600;
  color: var(--text-primary);
}
.confirm-no-analysis-message {
  margin: 0;
  color: var(--text-muted);
  line-height: 1.5;
}
.confirm-no-analysis-actions {
  display: flex;
  justify-content: flex-end;
  gap: 0.5rem;
  margin-top: 0.5rem;
}
</style>
