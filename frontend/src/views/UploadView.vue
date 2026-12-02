<script setup lang="ts">
import { ref } from "vue";
import { useRouter } from "vue-router";
import Button from "primevue/button";
import Message from "primevue/message";
import { uploadContract } from "@/lib/api";
import { errMsg } from "@/lib/errors";

const router = useRouter();
const file = ref<File | null>(null);
const uploading = ref(false);
const error = ref<string | null>(null);

function onFileChange(e: Event) {
  const input = e.target as HTMLInputElement;
  file.value = input.files?.[0] ?? null;
}

async function submit() {
  if (!file.value) return;
  uploading.value = true;
  error.value = null;
  try {
    const res = await uploadContract(file.value);
    router.push(`/contracts/${encodeURIComponent(res.contract_id)}`);
  } catch (err) {
    error.value = errMsg(err);
  } finally {
    uploading.value = false;
  }
}
</script>

<template>
  <div class="page-header">
    <h1 class="page-title">Upload Contract_Document</h1>
    <p class="page-subtitle">
      Format .docx, maksimum 50 MB. Setelah terunggah Anda diarahkan ke
      halaman detail dokumen untuk menjalankan analisis.
    </p>
  </div>

  <div class="card" style="max-width: 640px">
    <div class="form-grid">
      <input
        type="file"
        accept=".docx,application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        aria-label="Contract file"
        @change="onFileChange"
      />
      <div>
        <Button
          :label="uploading ? 'Uploading...' : 'Upload'"
          icon="pi pi-upload"
          :disabled="!file || uploading"
          :loading="uploading"
          @click="submit"
        />
      </div>
      <Message v-if="error" severity="error" :closable="false" data-testid="upload-error">
        {{ error }}
      </Message>
    </div>
  </div>
</template>
