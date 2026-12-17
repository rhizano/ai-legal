<script setup lang="ts">
import { ref, computed, onMounted } from "vue";
import InputText from "primevue/inputtext";
import Textarea from "primevue/textarea";
import Button from "primevue/button";
import Message from "primevue/message";
import DataTable from "primevue/datatable";
import Column from "primevue/column";
import {
  searchKnowledge,
  createStandardClause,
  type KnowledgeSearchResponse,
  listRegulations,
  listArticles,
  deleteRegulation,
  deleteArticle,
  downloadRegulationFile,
  downloadArticleFile,
} from "@/lib/api";
import { errMsg, downloadBlob } from "@/lib/errors";
import {
  describeParsed,
  hasStructure,
  matchArticle,
  matchRegulation,
  parseQuery,
} from "@/utils/documentSearch";

interface RegulationItem {
  regulation_id: string;
  jenis_peraturan: string;
  nomor: string;
  tahun: number;
  pasal: string | null;
  judul: string;
  status: string;
  tanggal_berlaku: string | null;
  source: string;
  file_ref: string;
  metadata_incomplete: boolean;
  missing_fields: string[];
}

interface ArticleItem {
  article_id: string;
  judul: string;
  sumber: string;
  tahun: number | null;
  status: string | null;
  source: string;
  file_ref: string;
  metadata_incomplete: boolean;
  missing_fields: string[];
}

// --- Monitoring section ---
const regulations = ref<RegulationItem[]>([]);
const articles = ref<ArticleItem[]>([]);
const monitoringError = ref<string | null>(null);
const loadingDocuments = ref(false);
const searchDocuments = ref("");
// "perda no 1 tahun 2026 pasal 24" is read as jenis/nomor/tahun/pasal + keywords.
const parsedSearch = computed(() => parseQuery(searchDocuments.value));
const searchReading = computed(() =>
  hasStructure(parsedSearch.value) ? describeParsed(parsedSearch.value) : "",
);
const filteredRegulations = computed(() =>
  regulations.value.filter((r) => matchRegulation(r, parsedSearch.value)),
);
const filteredArticles = computed(() =>
  articles.value.filter((a) => matchArticle(a, parsedSearch.value)),
);
const regulationRows = ref(10);
const articleRows = ref(10);
const rowsPerPageOptions = [10, 25, 50, 100];

async function loadDocuments() {
  loadingDocuments.value = true;
  monitoringError.value = null;
  try {
    regulations.value = await listRegulations();
    articles.value = await listArticles();
  } catch (err) {
    monitoringError.value = errMsg(err);
  } finally {
    loadingDocuments.value = false;
  }
}

async function deleteDoc(type: "regulation" | "article", id: string) {
  if (!confirm("Yakin ingin menghapus dokumen ini?")) return;
  
  try {
    if (type === "regulation") {
      await deleteRegulation(id);
      regulations.value = regulations.value.filter(r => r.regulation_id !== id);
    } else {
      await deleteArticle(id);
      articles.value = articles.value.filter(a => a.article_id !== id);
    }
  } catch (err) {
    monitoringError.value = errMsg(err);
  }
}

async function downloadFile(type: "regulation" | "article", id: string) {
  try {
    const { blob, filename } =
      type === "regulation"
        ? await downloadRegulationFile(id)
        : await downloadArticleFile(id);
    downloadBlob(blob, filename);
  } catch (err) {
    monitoringError.value = errMsg(err);
  }
}

// Load documents on mount
onMounted(() => {
  loadDocuments();
});
const q = ref("");
const jenis = ref("");
const tahun = ref("");
const res = ref<KnowledgeSearchResponse | null>(null);
const searchError = ref<string | null>(null);
const searching = ref(false);

async function runSearch(targetPage: number) {
  searching.value = true;
  searchError.value = null;
  try {
    res.value = await searchKnowledge({
      q: q.value.trim(),
      page: targetPage,
      jenis: jenis.value.trim() || undefined,
      tahun: tahun.value.trim() ? Number(tahun.value.trim()) : undefined,
    });
  } catch (err) {
    res.value = null;
    searchError.value = errMsg(err);
  } finally {
    searching.value = false;
  }
}

// --- Clause library section ---
const judul = ref("");
const clauseType = ref("");
const text = ref("");
const topik = ref("");
const clauseNotice = ref<string | null>(null);
const clauseError = ref<string | null>(null);
const savingClause = ref(false);

async function saveClause() {
  savingClause.value = true;
  clauseNotice.value = null;
  clauseError.value = null;
  try {
    const r = await createStandardClause({
      judul: judul.value.trim(),
      clause_type: clauseType.value.trim(),
      text: text.value.trim(),
      topik: topik.value.trim() || undefined,
    });
    clauseNotice.value = `Klausa tersimpan (${r.standard_clause_id.slice(0, 8)}, indexed=${r.indexed}).`;
    judul.value = "";
    clauseType.value = "";
    text.value = "";
    topik.value = "";
  } catch (err) {
    clauseError.value = errMsg(err);
  } finally {
    savingClause.value = false;
  }
}
</script>

<template>
  <div class="page-header">
    <h1 class="page-title">Knowledge Repository</h1>
  </div>

  <!-- Monitoring Table -->
  <div class="card">
    <h2 class="card-title">Uploaded Documents Monitoring</h2>
    <div class="form-row" style="margin-bottom: 1rem">
      <InputText
        v-model="searchDocuments"
        placeholder="Cari judul, atau mis. perda no 1 tahun 2026 pasal 24"
        aria-label="Search documents"
        style="flex: 1"
      />
      <Button label="Refresh" icon="pi pi-refresh" @click="loadDocuments" :loading="loadingDocuments" />
    </div>
    <p
      v-if="searchReading"
      class="muted"
      data-testid="search-reading"
      style="margin: -0.5rem 0 1rem; font-size: 0.85rem"
    >
      Dibaca sebagai: {{ searchReading }}
    </p>

    <Message v-if="monitoringError" severity="error" :closable="false">
      {{ monitoringError }}
    </Message>

    <!-- Regulations Table -->
    <div style="margin-bottom: 2rem">
      <h3 style="font-size: 0.95rem; margin-bottom: 0.75rem; font-weight: 600">Regulations ({{ filteredRegulations.length }}{{ searchDocuments.trim() ? ` dari ${regulations.length}` : "" }})</h3>
      <DataTable
        :value="filteredRegulations"
        :loading="loadingDocuments"
        paginator
        :rows="regulationRows"
        :rows-per-page-options="rowsPerPageOptions"
        responsive-layout="scroll"
        size="small"
        striped-rows
        table-style="min-width: 50rem; font-size: 0.875rem"
      >
        <Column field="jenis_peraturan" header="Jenis" style="width: 9%" />
        <Column field="nomor" header="No." style="width: 9%" />
        <Column field="tahun" header="Thn" style="width: 6%" />
        <Column header="Pasal" style="width: 9%">
          <template #body="{ data }">
            {{ data.pasal || "—" }}
          </template>
        </Column>
        <Column field="judul" header="Judul" style="width: 24%" />
        <Column field="status" header="Status" style="width: 10%" />
        <Column field="tanggal_berlaku" header="Berlaku" style="width: 12%" />
        <Column field="source" header="Source" style="width: 10%" />
        <Column header="File Ref" style="width: 8%; text-align: center">
          <template #body="{ data }">
            <a v-if="data.file_ref && (data.file_ref.startsWith('http://') || data.file_ref.startsWith('https://'))"
              :href="data.file_ref" 
              target="_blank" 
              rel="noopener noreferrer"
              :title="data.file_ref"
              style="color: #0066cc; text-decoration: none; display: inline-flex; align-items: center; justify-content: center"
            >
              <i class="pi pi-external-link" style="font-size: 1rem"></i>
            </a>
            <Button
              v-else-if="data.file_ref"
              icon="pi pi-download"
              text
              rounded
              :title="data.file_ref"
              aria-label="Download file"
              @click="downloadFile('regulation', data.regulation_id)"
            />
            <span v-else style="color: #999; display: inline-flex; align-items: center; justify-content: center">
              <i class="pi pi-file" style="font-size: 1rem"></i>
            </span>
          </template>
        </Column>
        <Column header="Act" style="width: 8%; text-align: center">
          <template #body="{ data }">
            <Button 
              icon="pi pi-trash" 
              severity="danger" 
              text 
              rounded
              @click="deleteDoc('regulation', data.regulation_id)"
              aria-label="Delete regulation"
            />
          </template>
        </Column>
      </DataTable>
    </div>

    <!-- Articles Table -->
    <div>
      <h3 style="font-size: 0.95rem; margin-bottom: 0.75rem; font-weight: 600">Articles ({{ filteredArticles.length }}{{ searchDocuments.trim() ? ` dari ${articles.length}` : "" }})</h3>
      <DataTable
        :value="filteredArticles"
        :loading="loadingDocuments"
        paginator
        :rows="articleRows"
        :rows-per-page-options="rowsPerPageOptions"
        responsive-layout="scroll"
        size="small"
        striped-rows
        table-style="min-width: 50rem; font-size: 0.875rem"
      >
        <Column field="judul" header="Judul" style="width: 28%" />
        <Column field="sumber" header="Sumber" style="width: 20%" />
        <Column field="tahun" header="Thn" style="width: 8%" />
        <Column field="status" header="Status" style="width: 12%" />
        <Column field="source" header="Source" style="width: 12%" />
        <Column header="File Ref" style="width: 8%; text-align: center">
          <template #body="{ data }">
            <a v-if="data.file_ref && (data.file_ref.startsWith('http://') || data.file_ref.startsWith('https://'))"
              :href="data.file_ref" 
              target="_blank" 
              rel="noopener noreferrer"
              :title="data.file_ref"
              style="color: #0066cc; text-decoration: none; display: inline-flex; align-items: center; justify-content: center"
            >
              <i class="pi pi-external-link" style="font-size: 1rem"></i>
            </a>
            <Button
              v-else-if="data.file_ref"
              icon="pi pi-download"
              text
              rounded
              :title="data.file_ref"
              aria-label="Download file"
              @click="downloadFile('article', data.article_id)"
            />
            <span v-else style="color: #999; display: inline-flex; align-items: center; justify-content: center">
              <i class="pi pi-file" style="font-size: 1rem"></i>
            </span>
          </template>
        </Column>
        <Column header="Act" style="width: 10%; text-align: center">
          <template #body="{ data }">
            <Button 
              icon="pi pi-trash" 
              severity="danger" 
              text 
              rounded
              @click="deleteDoc('article', data.article_id)"
              aria-label="Delete article"
            />
          </template>
        </Column>
      </DataTable>
    </div>
  </div>

  <div class="card">
    <h2 class="card-title">Repository search</h2>
    <div class="form-row">
      <InputText
        v-model="q"
        placeholder="Kata kunci / query semantik"
        aria-label="Search query"
        style="flex: 2; min-width: 240px"
        @keyup.enter="runSearch(1)"
      />
      <InputText
        v-model="jenis"
        placeholder="Jenis (UU/PP/...)"
        aria-label="Filter jenis"
        style="flex: 1"
      />
      <InputText
        v-model="tahun"
        placeholder="Tahun"
        aria-label="Filter tahun"
        style="width: 90px"
      />
      <Button
        label="Search"
        :disabled="!q.trim() || searching"
        :loading="searching"
        @click="runSearch(1)"
      />
    </div>

    <Message
      v-if="searchError"
      severity="error"
      :closable="false"
      data-testid="knowledge-error"
      style="margin-top: 1rem"
    >
      {{ searchError }}
    </Message>

    <p
      v-if="res && res.no_results"
      class="muted"
      data-testid="knowledge-empty"
      style="margin-top: 0.75rem"
    >
      Tidak ada hasil ditemukan.
    </p>

    <div v-if="res && !res.no_results" data-testid="knowledge-results" style="margin-top: 0.75rem">
      <p class="muted" style="font-size: 0.9rem">
        {{ res.total_results }} hasil - halaman {{ res.page }}/{{ res.total_pages }}
      </p>
      <ul class="result-list">
        <li v-for="h in res.results" :key="`${h.source_type}:${h.source_id}`">
          <strong>{{ h.title }}</strong>
          <span class="muted" style="font-size: 0.8rem">
            [{{ h.source_type }}{{ h.jenis_peraturan ? `, ${h.jenis_peraturan}` : "" }}{{ h.tahun ? `, ${h.tahun}` : "" }}{{ h.status ? `, ${h.status}` : "" }}]
          </span>
          <div class="muted" style="font-size: 0.9rem">{{ h.snippet }}</div>
        </li>
      </ul>
      <div class="form-row">
        <Button
          label="Previous"
          outlined
          :disabled="res.page <= 1 || searching"
          @click="runSearch(res.page - 1)"
        />
        <Button
          label="Next"
          outlined
          :disabled="res.page >= res.total_pages || searching"
          @click="runSearch(res.page + 1)"
        />
      </div>
    </div>
  </div>

  <div class="card" style="max-width: 640px">
    <h2 class="card-title">Reusable clause library</h2>
    <div class="form-grid">
      <InputText v-model="judul" placeholder="Judul klausa" aria-label="Clause judul" />
      <InputText
        v-model="clauseType"
        placeholder="Kategori klausa (mis. Confidentiality)"
        aria-label="Clause type"
      />
      <Textarea
        v-model="text"
        placeholder="Isi klausa / template"
        aria-label="Clause text"
        rows="4"
        auto-resize
      />
      <InputText v-model="topik" placeholder="Topik (opsional)" aria-label="Clause topik" />
      <div>
        <Button
          label="Save clause"
          icon="pi pi-save"
          :disabled="!judul.trim() || !clauseType.trim() || !text.trim() || savingClause"
          :loading="savingClause"
          @click="saveClause"
        />
      </div>
      <Message v-if="clauseNotice" severity="success" :closable="false" data-testid="clause-notice">
        {{ clauseNotice }}
      </Message>
      <Message v-if="clauseError" severity="error" :closable="false" data-testid="clause-error">
        {{ clauseError }}
      </Message>
    </div>
  </div>
</template>

<style scoped>
.result-list {
  margin: 0;
  padding-left: 1.1rem;
  display: flex;
  flex-direction: column;
  gap: 0.5rem;
}
</style>
