<script setup lang="ts">
import { onMounted, ref } from "vue";
import { useRouter } from "vue-router";
import Button from "primevue/button";
import Message from "primevue/message";
import DataTable from "primevue/datatable";
import Column from "primevue/column";
import { errMsg, downloadBlob } from "@/lib/errors";
import { listContracts, exportAuditReport, downloadFinalDocument, ApiError } from "@/lib/api";

interface ApprovedDocument {
  contract_id: string;
  contract_name: string;
  review_status: string;
  approval_decision?: string | null;
}

const router = useRouter();
const documents = ref<ApprovedDocument[]>([]);
const error = ref<string | null>(null);
const busy = ref<string | null>(null);
const notice = ref<string | null>(null);

async function load() {
  busy.value = "loading";
  error.value = null;
  try {
    documents.value = await listContracts("Selesai");
  } catch (err) {
    documents.value = [];
    error.value = errMsg(err);
  } finally {
    busy.value = null;
  }
}

// Status shows the approver's decision, not the internal review status.
function decisionLabel(decision: string | null | undefined): string {
  if (decision === "ditolak") return "Rejected";
  if (decision === "disetujui") return "Approved";
  return "-";
}

async function downloadDocument(contractId: string) {
  busy.value = `download-${contractId}`;
  error.value = null;
  try {
    const blob = await exportAuditReport(contractId, "pdf");
    downloadBlob(blob, `audit-report-${contractId}.pdf`);
  } catch (err) {
    if (err instanceof ApiError && err.status === 409) {
      error.value = "Dokumen tidak dapat di-export: masih ada item yang belum selesai divalidasi.";
    } else {
      error.value = errMsg(err);
    }
  } finally {
    busy.value = null;
  }
}

async function downloadFinal(doc: ApprovedDocument) {
  busy.value = `final-${doc.contract_id}`;
  error.value = null;
  notice.value = null;
  try {
    const { blob, filename, formattingPreserved } = await downloadFinalDocument(doc.contract_id);
    downloadBlob(blob, filename);
    if (!formattingPreserved) {
      notice.value =
        `"${doc.contract_name}": file asli tidak tersedia, dokumen final disusun ulang dari teks klausul tanpa format asli.`;
    }
  } catch (err) {
    error.value = errMsg(err);
  } finally {
    busy.value = null;
  }
}

onMounted(load);
</script>

<template>
  <div class="page-header">
    <h1 class="page-title">Approved Documents</h1>
    <p class="page-subtitle">
      Dokumen yang telah selesai direview dan dianalisis. Download dokumen final (hanya amandemen yang diterima, tanpa track changes) atau audit report.
    </p>
  </div>

  <div class="form-row" style="margin-bottom: 1rem">
    <Button
      :label="busy === 'loading' ? 'Loading...' : 'Refresh'"
      icon="pi pi-refresh"
      :loading="busy === 'loading'"
      :disabled="busy !== null"
      @click="load"
    />
  </div>

  <Message
    v-if="error"
    severity="error"
    :closable="false"
    data-testid="approved-docs-error"
    style="margin-bottom: 1rem"
  >
    Gagal memuat: {{ error }}
  </Message>

  <Message
    v-if="notice"
    severity="warn"
    :closable="false"
    data-testid="approved-docs-notice"
    style="margin-bottom: 1rem"
  >
    {{ notice }}
  </Message>

  <div v-if="!documents || documents.length === 0" class="card muted" data-testid="approved-docs-empty">
    Tidak ada dokumen yang telah selesai direview.
  </div>

  <DataTable
    v-if="documents && documents.length > 0"
    :value="documents"
    data-key="contract_id"
    class="card"
    striped-rows
    responsive-layout="scroll"
  >
    <Column field="contract_name" header="Document Name" style="min-width: 200px" />
    <Column field="contract_id" header="ID" style="min-width: 150px">
      <template #body="{ data }">
        <code style="font-size: 0.85rem">{{ data.contract_id }}</code>
      </template>
    </Column>
    <Column field="approval_decision" header="Status" style="min-width: 120px">
      <template #body="{ data }">
        <span class="decision-tag" :class="`is-${data.approval_decision ?? 'none'}`">
          {{ decisionLabel(data.approval_decision) }}
        </span>
      </template>
    </Column>
    <Column style="width: 150px" body-style="text-align: right">
      <template #header>Actions</template>
      <template #body="{ data }">
        <div style="display: flex; gap: 0.4rem; flex-wrap: nowrap; justify-content: flex-end">
          <Button
            v-if="data.approval_decision !== 'ditolak'"
            v-tooltip.top="'Download final document'"
            icon="pi pi-file-word"
            size="small"
            rounded
            class="word-button"
            aria-label="Download final document"
            :loading="busy === `final-${data.contract_id}`"
            :disabled="busy !== null"
            @click="downloadFinal(data)"
          />
          <Button
            v-tooltip.top="'Download audit report'"
            icon="pi pi-download"
            size="small"
            rounded
            aria-label="Download audit report"
            :loading="busy === `download-${data.contract_id}`"
            :disabled="busy !== null"
            @click="downloadDocument(data.contract_id)"
          />
          <Button
            v-tooltip.top="'View'"
            icon="pi pi-eye"
            size="small"
            rounded
            outlined
            aria-label="View"
            @click="router.push(`/contracts/${encodeURIComponent(data.contract_id)}/approval`)"
          />
        </div>
      </template>
    </Column>
  </DataTable>
</template>

<style scoped>
/* Microsoft Word blue, for the final-document download. */
.word-button,
.word-button:enabled:hover,
.word-button:enabled:active {
  background: #2b579a;
  border-color: #2b579a;
  color: #ffffff;
}
.word-button:enabled:hover {
  background: #1e3f73;
  border-color: #1e3f73;
}
.decision-tag {
  display: inline-block;
  padding: 0.1rem 0.6rem;
  border-radius: 999px;
  font-size: 0.85rem;
  font-weight: 600;
  background: #eef0f2;
  color: #4a4f55;
}
.decision-tag.is-disetujui {
  background: #e3f4e3;
  color: #2d6a2d;
}
.decision-tag.is-ditolak {
  background: #fde7d6;
  color: #9a4a12;
}
.page-header {
  margin-bottom: 1.5rem;
}

.page-title {
  font-size: 1.5rem;
  font-weight: 600;
  margin: 0 0 0.5rem 0;
  color: var(--text-primary);
}

.page-subtitle {
  margin: 0;
  color: var(--text-muted);
  font-size: 0.95rem;
}

.form-row {
  display: flex;
  gap: 0.5rem;
  flex-wrap: wrap;
}

.muted {
  color: var(--text-muted);
  font-style: italic;
}

.card {
  background: var(--surface-card);
  border-radius: var(--border-radius);
  border: 1px solid var(--surface-border);
  padding: 1rem;
}
</style>
