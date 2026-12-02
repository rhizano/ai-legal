<script setup lang="ts">
import { onMounted, ref } from "vue";
import InputText from "primevue/inputtext";
import Button from "primevue/button";
import Message from "primevue/message";
import {
  listCategories,
  createCategory,
  deleteCategory,
  getLkapiConfig,
  saveLkapiConfig,
  type CategoryResponse,
  type LkapiConfigView,
} from "@/lib/api";
import { errMsg } from "@/lib/errors";

// --- Taxonomy section ---
const cats = ref<CategoryResponse[]>([]);
const taxError = ref<string | null>(null);
const name = ref("");
const loc = ref("");
const taxBusy = ref(false);

async function loadCats() {
  taxError.value = null;
  try {
    cats.value = await listCategories();
  } catch (err) {
    taxError.value = errMsg(err);
  }
}

async function addCat() {
  taxBusy.value = true;
  taxError.value = null;
  try {
    await createCategory({
      name: name.value.trim(),
      storage_location_mapping: loc.value.trim(),
    });
    name.value = "";
    loc.value = "";
    await loadCats();
  } catch (err) {
    taxError.value = errMsg(err);
  } finally {
    taxBusy.value = false;
  }
}

async function removeCat(id: string) {
  taxError.value = null;
  try {
    await deleteCategory(id);
    await loadCats();
  } catch (err) {
    taxError.value = errMsg(err);
  }
}

// --- LKAPI section ---
const view = ref<LkapiConfigView | null>(null);
const lkapiError = ref<string | null>(null);
const lkapiNotice = ref<string | null>(null);
const endpoint = ref("");
const apiKey = ref("");
const lkapiBusy = ref(false);

async function loadLkapi() {
  lkapiError.value = null;
  try {
    const v = await getLkapiConfig();
    view.value = v;
    if (v.endpoint) endpoint.value = v.endpoint;
  } catch (err) {
    lkapiError.value = errMsg(err);
  }
}

async function saveLkapi() {
  lkapiBusy.value = true;
  lkapiNotice.value = null;
  lkapiError.value = null;
  try {
    await saveLkapiConfig({
      endpoint: endpoint.value.trim() || undefined,
      api_key: apiKey.value.trim(),
    });
    apiKey.value = "";
    lkapiNotice.value = "Konfigurasi tersimpan.";
    await loadLkapi();
  } catch (err) {
    lkapiError.value = errMsg(err);
  } finally {
    lkapiBusy.value = false;
  }
}

onMounted(() => {
  void loadCats();
  void loadLkapi();
});
</script>

<template>
  <div class="page-header">
    <h1 class="page-title">Configuration</h1>
  </div>

  <div class="card" data-testid="taxonomy-section">
    <h2 class="card-title">Document_Category Taxonomy</h2>
    <Message v-if="taxError" severity="error" :closable="false" data-testid="taxonomy-error">
      {{ taxError }}
    </Message>
    <table class="config-table">
      <thead>
        <tr>
          <th>Name</th>
          <th>Storage location</th>
          <th>Editable</th>
          <th></th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="c in cats" :key="c.category_id">
          <td>{{ c.name }}</td>
          <td>{{ c.storage_location_mapping }}</td>
          <td>{{ c.editable ? "yes" : "no" }}</td>
          <td>
            <Button
              v-if="c.editable"
              label="Delete"
              severity="danger"
              text
              size="small"
              @click="removeCat(c.category_id)"
            />
          </td>
        </tr>
        <tr v-if="cats.length === 0">
          <td colspan="4" class="muted">Belum ada kategori.</td>
        </tr>
      </tbody>
    </table>

    <div class="form-row" style="margin-top: 0.75rem">
      <InputText
        v-model="name"
        placeholder="Nama kategori (mis. NDA)"
        aria-label="Category name"
      />
      <InputText
        v-model="loc"
        placeholder="Lokasi penyimpanan (mis. library/nda)"
        aria-label="Storage location"
      />
      <Button
        label="Add"
        :disabled="!name.trim() || !loc.trim() || taxBusy"
        :loading="taxBusy"
        @click="addCat"
      />
    </div>
  </div>

  <div class="card" data-testid="lkapi-section">
    <h2 class="card-title">Legal_Knowledge_API (Aturan.org MCP)</h2>
    <Message v-if="lkapiError" severity="error" :closable="false" data-testid="lkapi-error">
      {{ lkapiError }}
    </Message>
    <p v-if="view" class="muted" data-testid="lkapi-status">
      Status:
      {{
        view.configured
          ? `terkonfigurasi (${view.endpoint}${view.has_api_key ? ", API key tersimpan" : ""})`
          : "belum dikonfigurasi"
      }}
    </p>
    <div class="form-grid" style="max-width: 520px">
      <InputText
        v-model="endpoint"
        placeholder="https://mcp.aturan.org/mcp"
        aria-label="MCP endpoint"
      />
      <InputText
        v-model="apiKey"
        type="password"
        placeholder="API key (tidak akan ditampilkan kembali)"
        aria-label="API key"
      />
      <div>
        <Button
          :label="lkapiBusy ? 'Saving...' : 'Save configuration'"
          icon="pi pi-save"
          :disabled="!apiKey.trim() || lkapiBusy"
          :loading="lkapiBusy"
          @click="saveLkapi"
        />
      </div>
      <Message v-if="lkapiNotice" severity="success" :closable="false" data-testid="lkapi-notice">
        {{ lkapiNotice }}
      </Message>
    </div>
  </div>
</template>

<style scoped>
.config-table {
  width: 100%;
  border-collapse: collapse;
  margin-top: 0.5rem;
}
.config-table th {
  text-align: left;
  border-bottom: 2px solid #334155;
  padding: 0.4rem;
}
.config-table td {
  border-bottom: 1px solid var(--surface-border);
  padding: 0.4rem;
}
</style>
