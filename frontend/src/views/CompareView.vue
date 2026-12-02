<script setup lang="ts">
import { ref } from "vue";
import InputText from "primevue/inputtext";
import Button from "primevue/button";
import Message from "primevue/message";
import { compareContracts, type CompareResponse } from "@/lib/api";
import { errMsg } from "@/lib/errors";

const docA = ref("");
const docB = ref("");
const result = ref<CompareResponse | null>(null);
const error = ref<string | null>(null);
const busy = ref(false);

function opColor(op: string): string {
  if (op === "Ditambahkan") return "#5cb85c";
  if (op === "Dihapus") return "#d9534f";
  return "#f0ad4e"; // Diubah
}

async function run() {
  error.value = null;
  result.value = null;
  busy.value = true;
  try {
    result.value = await compareContracts(docA.value.trim(), docB.value.trim());
  } catch (err) {
    error.value = errMsg(err);
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <div class="page-header">
    <h1 class="page-title">Document Comparison</h1>
    <p class="page-subtitle">
      Bandingkan dua Contract_Document yang sudah di-parse dan disegmentasi.
    </p>
  </div>

  <div class="card">
    <div class="form-row">
      <InputText
        v-model="docA"
        placeholder="Dokumen A (UUID)"
        aria-label="Document A id"
        style="flex: 1; min-width: 220px"
      />
      <InputText
        v-model="docB"
        placeholder="Dokumen B (UUID)"
        aria-label="Document B id"
        style="flex: 1; min-width: 220px"
      />
      <Button
        :label="busy ? 'Comparing...' : 'Compare'"
        :disabled="!docA.trim() || !docB.trim() || busy"
        :loading="busy"
        @click="run"
      />
    </div>
  </div>

  <Message
    v-if="error"
    severity="error"
    :closable="false"
    data-testid="compare-error"
    style="margin-bottom: 1rem"
  >
    {{ error }}
  </Message>

  <div v-if="result" data-testid="compare-result">
    <div class="card">
      <h2 class="card-title">Per-Clause differences ({{ result.diffs.length }})</h2>
      <p v-if="result.diffs.length === 0" class="muted">Tidak ada perbedaan.</p>
      <ul v-else class="plain-list">
        <li v-for="(d, i) in result.diffs" :key="i">
          <span :style="{ color: opColor(d.op), fontWeight: 700 }">{{ d.op }}</span>
          {{
            d.op === "Ditambahkan"
              ? d.clause_b?.node_path
              : d.op === "Dihapus"
                ? d.clause_a?.node_path
                : `${d.clause_a?.node_path ?? ""} <-> ${d.clause_b?.node_path ?? ""}`
          }}
        </li>
      </ul>
    </div>

    <div class="card">
      <h2 class="card-title">
        Missing standard clause categories ({{ result.missing_categories.length }})
      </h2>
      <p v-if="result.missing_categories.length === 0" class="muted">
        Tidak ada kategori standar yang hilang.
      </p>
      <ul v-else class="plain-list">
        <li v-for="(m, i) in result.missing_categories" :key="i">
          {{ m.category }} - hilang pada dokumen {{ m.document }}
        </li>
      </ul>
    </div>

    <div class="card">
      <h2 class="card-title">Side-by-side view</h2>
      <table class="compare-table">
        <thead>
          <tr>
            <th>Document A</th>
            <th>Document B</th>
          </tr>
        </thead>
        <tbody>
          <tr
            v-for="(r, i) in result.side_by_side"
            :key="i"
            :style="{ background: r.changed ? '#fff8e1' : undefined }"
          >
            <td>{{ r.left ? `${r.left.node_path}: ${r.left.text}` : "" }}</td>
            <td>{{ r.right ? `${r.right.node_path}: ${r.right.text}` : "" }}</td>
          </tr>
        </tbody>
      </table>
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
.compare-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 0.85rem;
}
.compare-table th {
  text-align: left;
  border-bottom: 2px solid #334155;
  padding: 0.4rem;
}
.compare-table td {
  border-bottom: 1px solid var(--surface-border);
  padding: 0.4rem;
  vertical-align: top;
}
</style>
