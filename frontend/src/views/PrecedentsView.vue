<script setup lang="ts">
import { ref } from "vue";
import InputText from "primevue/inputtext";
import Button from "primevue/button";
import Message from "primevue/message";
import {
  createPrecedent,
  searchPrecedents,
  type PrecedentSearchResponse,
} from "@/lib/api";
import { errMsg } from "@/lib/errors";

// Helper: normalize date to YYYY-MM-DD format
function normalizeDateFormat() {
  let value = tanggal.value.trim();
  if (!value) return;

  // If already YYYY-MM-DD, keep as is
  if (/^\d{4}-\d{2}-\d{2}$/.test(value)) {
    return;
  }

  // Try to parse and normalize
  // Support: DD-MM-YYYY, DD/MM/YYYY, DDMMYYYY, DD.MM.YYYY
  let date: Date | null = null;
  
  if (/^\d{2}[-/\.]\d{2}[-/\.]\d{4}$/.test(value)) {
    const parts = value.match(/(\d{2})[-/\.](\d{2})[-/\.](\d{4})/);
    if (parts) {
      date = new Date(`${parts[3]}-${parts[2]}-${parts[1]}`);
    }
  } else if (/^\d{8}$/.test(value)) {
    // DDMMYYYY
    const day = value.slice(0, 2);
    const month = value.slice(2, 4);
    const year = value.slice(4, 8);
    date = new Date(`${year}-${month}-${day}`);
  }

  if (date && !isNaN(date.getTime())) {
    const yyyy = date.getFullYear();
    const mm = String(date.getMonth() + 1).padStart(2, '0');
    const dd = String(date.getDate()).padStart(2, '0');
    tanggal.value = `${yyyy}-${mm}-${dd}`;
  }
}

// --- Store section ---
const judul = ref("");
const tanggal = ref("");
const pihak = ref("");
const kategori = ref("");
const storeNotice = ref<string | null>(null);
const storeError = ref<string | null>(null);
const saving = ref(false);

async function save() {
  saving.value = true;
  storeNotice.value = null;
  storeError.value = null;
  try {
    const r = await createPrecedent({
      judul: judul.value.trim() || undefined,
      tanggal: tanggal.value.trim() || undefined,
      pihak: pihak.value.trim()
        ? pihak.value.split(",").map((s) => s.trim()).filter(Boolean)
        : undefined,
      kategori: kategori.value.trim() || undefined,
    });
    storeNotice.value =
      r.status === "stored_incomplete"
        ? `Tersimpan (metadata tidak lengkap: ${r.missing_fields.join(", ")}).`
        : "Tersimpan lengkap.";
    judul.value = "";
    tanggal.value = "";
    pihak.value = "";
    kategori.value = "";
  } catch (err) {
    storeError.value = errMsg(err);
  } finally {
    saving.value = false;
  }
}

// --- Search section ---
const q = ref("");
const res = ref<PrecedentSearchResponse | null>(null);
const searchError = ref<string | null>(null);
const searching = ref(false);

async function run() {
  searching.value = true;
  searchError.value = null;
  try {
    res.value = await searchPrecedents(q.value.trim());
  } catch (err) {
    res.value = null;
    searchError.value = errMsg(err);
  } finally {
    searching.value = false;
  }
}
</script>

<template>
  <div class="page-header">
    <h1 class="page-title">Precedent</h1>
  </div>

  <div class="card" style="max-width: 560px">
    <h2 class="card-title">Save Precedent</h2>
    <div class="form-grid">
      <InputText v-model="judul" placeholder="Judul" aria-label="Precedent judul" />
      <InputText 
        v-model="tanggal" 
        type="date" 
        aria-label="Precedent tanggal"
        @blur="normalizeDateFormat"
      />
      <InputText
        v-model="pihak"
        placeholder="Pihak (pisahkan dengan koma)"
        aria-label="Precedent pihak"
      />
      <InputText v-model="kategori" placeholder="Kategori" aria-label="Precedent kategori" />
      <div>
        <Button label="Save" icon="pi pi-save" :disabled="saving" :loading="saving" @click="save" />
      </div>
      <Message v-if="storeNotice" severity="success" :closable="false" data-testid="precedent-notice">
        {{ storeNotice }}
      </Message>
      <Message v-if="storeError" severity="error" :closable="false" data-testid="precedent-error">
        {{ storeError }}
      </Message>
    </div>
  </div>

  <div class="card">
    <h2 class="card-title">Search Precedent</h2>
    <div class="form-row">
      <InputText
        v-model="q"
        placeholder="Kata kunci / query"
        aria-label="Precedent query"
        style="flex: 1"
        @keyup.enter="run"
      />
      <Button label="Search" :disabled="!q.trim() || searching" :loading="searching" @click="run" />
    </div>

    <Message
      v-if="searchError"
      severity="error"
      :closable="false"
      data-testid="precedent-search-error"
      style="margin-top: 1rem"
    >
      {{ searchError }}
    </Message>

    <div v-if="res" data-testid="precedent-results" style="margin-top: 0.75rem">
      <p v-if="res.result_count === 0" class="muted">Tidak ditemukan preseden terkait.</p>
      <ul v-else class="plain-list">
        <li v-for="h in res.results" :key="h.precedent_id">
          {{ h.judul }}
          <span class="muted" style="font-size: 0.8rem">
            ({{ h.precedent_id.slice(0, 8) }}, skor {{ h.relevance_score.toFixed(3) }})
          </span>
        </li>
      </ul>
    </div>
  </div>
</template>

<style scoped>
.plain-list {
  margin: 0;
  padding-left: 1.1rem;
  display: flex;
  flex-direction: column;
  gap: 0.3rem;
}
</style>
