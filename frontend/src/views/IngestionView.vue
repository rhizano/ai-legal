<script setup lang="ts">
import { ref, onMounted, computed } from "vue";
import InputText from "primevue/inputtext";
import Select from "primevue/select";
import Button from "primevue/button";
import Message from "primevue/message";
import {
  ingestRegulation,
  ingestArticle,
  updateRegulationStatus,
} from "@/lib/api";
import { errMsg } from "@/lib/errors";

const statusOptions = ["Aktif", "Diubah", "Dicabut"];
const jenisPeraturanOptions = ["UU", "PP", "Permen", "Perda", "Perppu", "Perpres", "Keppres", "Pojk", "PBI", "KUHPerdata"];

// Helper: normalize date to YYYY-MM-DD format
function normalizeTanggalFormat() {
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

// --- Regulation section ---
const regFile = ref<File | null>(null);
const jenisPeraturan = ref("");
const nomor = ref("");
const tahun = ref("");
const judul = ref("");
const regStatus = ref<string>("");
const tanggal = ref("");
const regNotice = ref<string | null>(null);
const regError = ref<string | null>(null);
const regBusy = ref(false);

function onRegFile(e: Event) {
  regFile.value = (e.target as HTMLInputElement).files?.[0] ?? null;
}

async function submitRegulation() {
  if (!regFile.value) return;
  regBusy.value = true;
  regNotice.value = null;
  regError.value = null;
  try {
    const r = await ingestRegulation(regFile.value, {
      jenis: jenisPeraturan.value.trim() || undefined,
      nomor: nomor.value.trim() || undefined,
      tahun: tahun.value.trim() || undefined,
      judul: judul.value.trim() || undefined,
      status: regStatus.value || undefined,
      tanggal_berlaku: tanggal.value.trim() || undefined,
    });
    regNotice.value = `Regulation ${r.regulation_id.slice(0, 8)} - ${r.status}${r.missing_fields.length ? ` (hilang: ${r.missing_fields.join(", ")})` : ""}.`;
  } catch (err) {
    regError.value = errMsg(err);
  } finally {
    regBusy.value = false;
  }
}

// --- Article section ---
const artFile = ref<File | null>(null);
const artJudul = ref("");
const sumber = ref("");
const artTahun = ref("");
const artNotice = ref<string | null>(null);
const artError = ref<string | null>(null);
const artBusy = ref(false);

function onArtFile(e: Event) {
  artFile.value = (e.target as HTMLInputElement).files?.[0] ?? null;
}

async function submitArticle() {
  if (!artFile.value) return;
  artBusy.value = true;
  artNotice.value = null;
  artError.value = null;
  try {
    const r = await ingestArticle(artFile.value, {
      judul: artJudul.value.trim() || undefined,
      sumber: sumber.value.trim() || undefined,
      tahun: artTahun.value.trim() || undefined,
    });
    artNotice.value = `Article ${r.article_id.slice(0, 8)} - ${r.status}.`;
  } catch (err) {
    artError.value = errMsg(err);
  } finally {
    artBusy.value = false;
  }
}

// --- Status change section ---
const statusId = ref("");
const newStatus = ref<string>("Dicabut");
const statusNotice = ref<string | null>(null);
const statusError = ref<string | null>(null);
const statusBusy = ref(false);

async function submitStatus() {
  statusBusy.value = true;
  statusNotice.value = null;
  statusError.value = null;
  try {
    const r = await updateRegulationStatus(
      statusId.value.trim(),
      newStatus.value as "Aktif" | "Diubah" | "Dicabut",
    );
    statusNotice.value = `Status: ${r.previous_status} -> ${r.new_status}.`;
  } catch (err) {
    statusError.value = errMsg(err);
  } finally {
    statusBusy.value = false;
  }
}
</script>

<template>
  <div class="page-header">
    <h1 class="page-title">Knowledge Ingestion</h1>
  </div>

  <div class="card" style="max-width: 640px">
    <h2 class="card-title">Upload Regulation_Document</h2>
    <div class="form-grid">
      <input type="file" aria-label="Regulation file" @change="onRegFile" />
      <div class="form-row">
        <Select
          v-model="jenisPeraturan"
          :options="jenisPeraturanOptions"
          placeholder="Jenis Peraturan"
          aria-label="Jenis Peraturan"
          show-clear
        />
        <InputText v-model="nomor" placeholder="Nomor" aria-label="Nomor" style="width: 100px" />
        <InputText v-model="tahun" placeholder="Tahun" aria-label="Tahun" style="width: 90px" />
      </div>
      <InputText v-model="judul" placeholder="Judul" aria-label="Judul" />
      <div class="form-row">
        <Select
          v-model="regStatus"
          :options="statusOptions"
          placeholder="(Status)"
          aria-label="Status"
          show-clear
          style="min-width: 160px"
        />
        <InputText 
          v-model="tanggal" 
          type="date" 
          aria-label="Tanggal berlaku (optional)"
          @blur="normalizeTanggalFormat"
        />
      </div>
      <div>
        <Button
          label="Upload regulation"
          icon="pi pi-upload"
          :disabled="!regFile || regBusy"
          :loading="regBusy"
          @click="submitRegulation"
        />
      </div>
      <Message v-if="regNotice" severity="success" :closable="false" data-testid="reg-notice">
        {{ regNotice }}
      </Message>
      <Message v-if="regError" severity="error" :closable="false" data-testid="reg-error">
        {{ regError }}
      </Message>
    </div>
  </div>

  <div class="card" style="max-width: 640px">
    <h2 class="card-title">Upload Legal_Article</h2>
    <div class="form-grid">
      <input type="file" aria-label="Article file" @change="onArtFile" />
      <InputText v-model="artJudul" placeholder="Judul" aria-label="Article judul" />
      <div class="form-row">
        <InputText v-model="sumber" placeholder="Sumber" aria-label="Sumber" style="flex: 1" />
        <InputText v-model="artTahun" placeholder="Tahun" aria-label="Article tahun" style="width: 90px" />
      </div>
      <div>
        <Button
          label="Upload article"
          icon="pi pi-upload"
          :disabled="!artFile || artBusy"
          :loading="artBusy"
          @click="submitArticle"
        />
      </div>
      <Message v-if="artNotice" severity="success" :closable="false" data-testid="art-notice">
        {{ artNotice }}
      </Message>
      <Message v-if="artError" severity="error" :closable="false" data-testid="art-error">
        {{ artError }}
      </Message>
    </div>
  </div>

  <div class="card" style="max-width: 640px">
    <h2 class="card-title">Change Regulation_Document Status</h2>
    <div class="form-grid">
      <div class="form-row">
        <InputText
          v-model="statusId"
          placeholder="Regulation_Document id (UUID)"
          aria-label="Regulation id"
          style="flex: 1; min-width: 240px"
        />
        <Select
          v-model="newStatus"
          :options="statusOptions"
          aria-label="New status"
          style="min-width: 160px"
        />
        <Button
          label="Change status"
          :disabled="!statusId.trim() || statusBusy"
          :loading="statusBusy"
          @click="submitStatus"
        />
      </div>
      <Message v-if="statusNotice" severity="success" :closable="false" data-testid="status-notice">
        {{ statusNotice }}
      </Message>
      <Message v-if="statusError" severity="error" :closable="false" data-testid="status-error">
        {{ statusError }}
      </Message>
    </div>
  </div>
</template>
