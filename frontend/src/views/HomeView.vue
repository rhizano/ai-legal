<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { useRouter, RouterLink } from "vue-router";
import InputText from "primevue/inputtext";
import { listContracts, type ContractListItem } from "@/lib/api";

const router = useRouter();
const query = ref("");
const documents = ref<ContractListItem[]>([]);
const loadFailed = ref(false);

onMounted(async () => {
  try {
    documents.value = await listContracts();
  } catch {
    // Search is a convenience; typing a full ID still opens the document.
    loadFailed.value = true;
  }
});

const needle = computed(() => query.value.trim().toLowerCase());

// Case-insensitive substring match on the file name; the ID also matches so a
// pasted UUID keeps working.
const matches = computed(() => {
  const q = needle.value;
  if (!q) return [];
  return documents.value.filter(
    (d) =>
      d.contract_name.toLowerCase().includes(q) ||
      d.contract_id.toLowerCase().includes(q),
  );
});

function open(id: string) {
  router.push(`/contracts/${encodeURIComponent(id)}`);
}

function openTyped() {
  const q = query.value.trim();
  if (!q) return;
  if (matches.value.length === 1) return open(matches.value[0].contract_id);
  // A full pasted ID opens directly even if the list could not be loaded.
  if (/^[0-9a-f-]{32,36}$/i.test(q)) open(q);
}
</script>

<template>
  <div class="page-header">
    <h1 class="page-title">Legal Document Review &amp; Compliance Checker</h1>
    <p class="page-subtitle">
      Asisten Human-in-the-Loop untuk review kepatuhan kontrak terhadap peraturan
      Indonesia. Hasil bersifat advisory, bukan keputusan hukum formal.
    </p>
  </div>

  <div class="quick-links">
    <RouterLink to="/upload" class="quick-card">
      <i class="pi pi-upload"></i>
      <div>
        <div class="quick-title">Upload Contract</div>
        <div class="muted">Unggah .docx / .pdf untuk dianalisis.</div>
      </div>
      <i class="pi pi-arrow-right quick-arrow"></i>
    </RouterLink>
    <RouterLink to="/dashboard" class="quick-card">
      <i class="pi pi-chart-bar"></i>
      <div>
        <div class="quick-title">KPI Dashboard</div>
        <div class="muted">Metrik review, risiko, dan turnaround.</div>
      </div>
      <i class="pi pi-arrow-right quick-arrow"></i>
    </RouterLink>
  </div>

  <div class="card">
    <h2 class="card-title">Open an existing document</h2>
    <p class="muted" style="margin-top: 0">
      Ketik sebagian nama file untuk mencari dokumen, lalu pilih dari daftar untuk
      membuka halaman detail (status, analisis, tinjauan, approval, ekspor).
    </p>
    <div class="form-row" style="margin-top: 0.75rem">
      <InputText
        v-model="query"
        placeholder="Cari nama dokumen, misalnya: Bolttech"
        aria-label="Cari dokumen"
        style="flex: 1"
        @keyup.enter="openTyped"
      />
    </div>
    <p v-if="loadFailed" class="muted" style="margin-bottom: 0">
      Daftar dokumen gagal dimuat. Tempel ID dokumen lengkap lalu tekan Enter.
    </p>
    <p v-else-if="needle && matches.length === 0" class="muted" style="margin-bottom: 0">
      Tidak ada dokumen yang namanya mengandung "{{ query.trim() }}".
    </p>
    <ul v-if="matches.length" class="doc-results" data-testid="home-doc-results">
      <li v-for="d in matches" :key="d.contract_id">
        <button type="button" class="doc-result" @click="open(d.contract_id)">
          <span class="doc-name">{{ d.contract_name }}</span>
          <span class="muted doc-status">{{ d.review_status }}</span>
        </button>
      </li>
    </ul>
  </div>

  <div class="card muted" style="font-size: 0.9rem">
    Tip: Pilih <strong>Role</strong> pada menu bagian atas (default: Legal Officer)
    sesuai hak akses yang diinginkan.
  </div>
</template>

<style scoped>
.doc-results {
  list-style: none;
  margin: 0.75rem 0 0;
  padding: 0;
  max-height: 320px;
  overflow-y: auto;
  border: 1px solid var(--surface-border);
  border-radius: 8px;
}
.doc-result {
  width: 100%;
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 1rem;
  padding: 0.6rem 0.9rem;
  background: transparent;
  border: 0;
  border-bottom: 1px solid var(--surface-border);
  color: var(--text-color);
  text-align: left;
  cursor: pointer;
  font: inherit;
}
.doc-results li:last-child .doc-result {
  border-bottom: 0;
}
.doc-result:hover {
  background: var(--surface-hover, rgba(16, 185, 129, 0.08));
}
.doc-name {
  overflow-wrap: anywhere;
}
.doc-status {
  white-space: nowrap;
  font-size: 0.85rem;
}
.quick-links {
  display: flex;
  gap: 1rem;
  flex-wrap: wrap;
  margin-bottom: 1.5rem;
}
.quick-card {
  flex: 1;
  min-width: 260px;
  display: flex;
  align-items: center;
  gap: 1rem;
  padding: 1.25rem;
  background: var(--surface-card);
  border: 1px solid var(--surface-border);
  border-radius: 12px;
  text-decoration: none;
  color: var(--text-color);
  transition: border-color 0.15s ease;
}
.quick-card:hover {
  border-color: var(--p-primary-color, #10b981);
}
.quick-card > i:first-child {
  font-size: 1.5rem;
  color: var(--p-primary-color, #10b981);
}
.quick-title {
  font-weight: 600;
}
.quick-arrow {
  margin-left: auto;
  color: var(--text-muted);
}
</style>
