<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { useRouter } from "vue-router";
import { useConfirm } from "primevue/useconfirm";
import { useToast } from "primevue/usetoast";
import Button from "primevue/button";
import Message from "primevue/message";
import DataTable from "primevue/datatable";
import Column from "primevue/column";
import ConfirmDialog from "primevue/confirmdialog";
import { deleteContract, listContracts } from "@/lib/api";
import { errMsg } from "@/lib/errors";
import { formatUtcToDisplayDateTime } from "@/utils/timezone";

interface ReviewDocument {
  contract_id: string;
  contract_name: string;
  review_status: string;
  analyzed_at?: string | null;
}

const router = useRouter();
const confirm = useConfirm();
const toast = useToast();
const documents = ref<ReviewDocument[]>([]);
const error = ref<string | null>(null);
const busy = ref(false);
// contract_id currently being deleted (disables its row button).
const deletingId = ref<string | null>(null);

// Sorting is done here, not by the table, because a document that was never
// analysed (analyzed_at null) must stay at the top in both directions. The
// default is Analysed At descending: never-analysed first, then latest first.
const sortField = ref<string>("analyzed_at");
const sortOrder = ref<number>(-1);

function compareValues(a: unknown, b: unknown, field: string): number {
  if (field === "analyzed_at") {
    return new Date(String(a)).getTime() - new Date(String(b)).getTime();
  }
  return String(a).localeCompare(String(b), undefined, { sensitivity: "base" });
}

const sortedDocuments = computed(() => {
  const field = sortField.value as keyof ReviewDocument;
  const order = sortOrder.value === 1 ? 1 : -1;
  return [...documents.value].sort((x, y) => {
    const a = x[field];
    const b = y[field];
    const aNull = a === null || a === undefined || a === "";
    const bNull = b === null || b === undefined || b === "";
    if (aNull && bNull) return 0;
    if (aNull) return -1; // null first, whatever the direction
    if (bNull) return 1;
    return order * compareValues(a, b, String(field));
  });
});

// The Status column only carries information when it varies; hide it while
// every listed document is "Sedang Berjalan".
const IN_PROGRESS_STATUS = "Sedang Berjalan";
const showStatus = computed(() =>
  documents.value.some((d) => d.review_status !== IN_PROGRESS_STATUS),
);

// Documents shown here are the ones not yet finalized: "Belum Dimulai" (uploaded,
// not analyzed) and "Sedang Berjalan" (under review). "Selesai" lives on the
// Approved page. Listing "Belum Dimulai" too means freshly uploaded documents
// are monitored here and can be opened to run analysis — or deleted.
const COMPLETED_STATUS = "Selesai";

async function load() {
  busy.value = true;
  error.value = null;
  try {
    // Fetch all contracts, then keep everything that is not yet completed. Goes
    // through the shared API client so it uses VITE_API_BASE_URL and the token of
    // the role picked in the top bar.
    const all = (await listContracts()) as ReviewDocument[];
    documents.value = all.filter((d) => d.review_status !== COMPLETED_STATUS);
  } catch (err) {
    documents.value = [];
    error.value = errMsg(err);
  } finally {
    busy.value = false;
  }
}

function openDetail(contractId: string) {
  router.push(`/contracts/${encodeURIComponent(contractId)}`);
}

async function doDelete(doc: ReviewDocument) {
  deletingId.value = doc.contract_id;
  try {
    await deleteContract(doc.contract_id);
    documents.value = documents.value.filter(
      (d) => d.contract_id !== doc.contract_id,
    );
    toast.add({
      severity: "success",
      summary: "Dokumen dihapus",
      detail: `"${doc.contract_name}" beserta seluruh data analisisnya telah dihapus.`,
      life: 4000,
    });
  } catch (err) {
    toast.add({
      severity: "error",
      summary: "Gagal menghapus",
      detail: errMsg(err),
      life: 6000,
    });
  } finally {
    deletingId.value = null;
  }
}

function confirmDelete(doc: ReviewDocument) {
  // Deleting a contract is destructive and removes all derived analysis data
  // (clauses, findings, citations, redlines) — require explicit confirmation.
  confirm.require({
    group: "delete-contract",
    header: "Hapus dokumen?",
    message:
      `Yakin ingin menghapus "${doc.contract_name}"? Tindakan ini permanen dan ` +
      "akan menghapus dokumen beserta seluruh hasil analisis terkait " +
      "(klausa, temuan, sitasi, dan redline). Tindakan ini tidak dapat dibatalkan.",
    icon: "pi pi-exclamation-triangle",
    acceptLabel: "Delete",
    rejectLabel: "Cancel",
    acceptProps: { severity: "danger" },
    accept: () => {
      void doDelete(doc);
    },
  });
}

onMounted(load);
</script>

<template>
  <div class="page-header">
    <h1 class="page-title">Review Documents</h1>
    <p class="page-subtitle">
      Dokumen yang belum selesai direview: baru diunggah (belum dimulai) maupun sedang dalam proses analisis. Buka Detail untuk menjalankan analisis, atau hapus dokumen yang tidak diperlukan.
    </p>
  </div>

  <div class="form-row" style="margin-bottom: 1rem">
    <Button
      :label="busy ? 'Loading...' : 'Refresh'"
      icon="pi pi-refresh"
      :loading="busy"
      :disabled="busy"
      @click="load"
    />
  </div>

  <Message
    v-if="error"
    severity="error"
    :closable="false"
    data-testid="review-docs-error"
    style="margin-bottom: 1rem"
  >
    Gagal memuat: {{ error }}
  </Message>

  <div v-if="!documents || documents.length === 0" class="card muted" data-testid="review-docs-empty">
    Tidak ada dokumen dalam proses review atau belum dimulai.
  </div>

  <DataTable
    v-if="documents && documents.length > 0"
    :value="sortedDocuments"
    data-key="contract_id"
    class="card"
    striped-rows
    lazy
    v-model:sort-field="sortField"
    v-model:sort-order="sortOrder"
    responsive-layout="scroll"
  >
    <Column field="contract_name" header="Document Name" sortable style="min-width: 200px" />
    <Column field="contract_id" header="ID" style="min-width: 150px">
      <template #body="{ data }">
        <code style="font-size: 0.85rem">{{ data.contract_id }}</code>
      </template>
    </Column>
    <Column v-if="showStatus" field="review_status" header="Status" style="min-width: 120px" />
    <Column field="analyzed_at" header="Analysed At" sortable style="min-width: 190px">
      <template #body="{ data }">{{ formatUtcToDisplayDateTime(data.analyzed_at) }}</template>
    </Column>
    <Column style="width: 110px" body-style="text-align: right">
      <template #header>Actions</template>
      <template #body="{ data }">
        <div style="display: flex; gap: 0.4rem; flex-wrap: nowrap; justify-content: flex-end">
          <Button
            v-tooltip.top="'Detail'"
            icon="pi pi-eye"
            size="small"
            rounded
            aria-label="Detail"
            @click="openDetail(data.contract_id)"
          />
          <Button
            v-tooltip.top="'Delete'"
            icon="pi pi-trash"
            size="small"
            severity="danger"
            outlined
            rounded
            aria-label="Delete"
            :loading="deletingId === data.contract_id"
            :disabled="deletingId !== null"
            @click="confirmDelete(data)"
          />
        </div>
      </template>
    </Column>
  </DataTable>

  <!-- Scoped delete confirmation: custom footer so Delete comes before Cancel
       (the app-wide ConfirmDialog keeps its default Cancel-first order). -->
  <ConfirmDialog group="delete-contract" :style="{ width: '30rem' }">
    <template #container="{ message, acceptCallback, rejectCallback }">
      <div class="confirm-delete">
        <div class="confirm-delete-head">
          <i class="pi pi-exclamation-triangle" />
          <span class="confirm-delete-title">{{ message.header }}</span>
        </div>
        <p class="confirm-delete-message">{{ message.message }}</p>
        <div class="confirm-delete-actions">
          <Button
            :label="message.acceptLabel || 'Delete'"
            icon="pi pi-trash"
            severity="danger"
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
</template>

<style scoped>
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

.confirm-delete {
  display: flex;
  flex-direction: column;
  gap: 0.75rem;
  padding: 1.5rem;
  background: var(--surface-card);
  border-radius: var(--border-radius);
}
.confirm-delete-head {
  display: flex;
  align-items: center;
  gap: 0.6rem;
}
.confirm-delete-head .pi {
  font-size: 1.4rem;
  color: var(--p-red-500, #e24c4c);
}
.confirm-delete-title {
  font-size: 1.1rem;
  font-weight: 600;
  color: var(--text-primary);
}
.confirm-delete-message {
  margin: 0;
  color: var(--text-muted);
  line-height: 1.5;
}
.confirm-delete-actions {
  display: flex;
  justify-content: flex-end;
  gap: 0.5rem;
  margin-top: 0.5rem;
}
</style>
