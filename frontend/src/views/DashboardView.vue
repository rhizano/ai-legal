<script setup lang="ts">
import { onMounted, ref, computed } from "vue";
import { RouterLink } from "vue-router";
import Button from "primevue/button";
import Message from "primevue/message";
import Chart from "primevue/chart";
import {
  getDashboardKpi,
  getTokenUsage,
  exportKpiReport,
  type DashboardKpiResponse,
  type TokenUsageResponse,
} from "@/lib/api";
import { errMsg, downloadBlob } from "@/lib/errors";
import { riskClass } from "@/lib/risk";

const kpi = ref<DashboardKpiResponse | null>(null);
const tokens = ref<TokenUsageResponse | null>(null);
const tokenError = ref<string | null>(null);
const error = ref<string | null>(null);
const busy = ref(false);

const numberFormat = new Intl.NumberFormat("id-ID");
const formatCount = (n: number): string => numberFormat.format(n);

// Risk level priority: red > yellow > green
const riskPriority = (risk: string): number => {
  switch (risk) {
    case "Red":
      return 0;
    case "Yellow":
      return 1;
    case "Green":
      return 2;
    default:
      return 3;
  }
};

// Group issues by document name and sort red flags first within each group
const groupedIssues = computed(() => {
  if (!kpi.value?.open_compliance_issues) return [];

  // Group by contract_name
  const groups = new Map<string, typeof kpi.value.open_compliance_issues>();
  for (const issue of kpi.value.open_compliance_issues) {
    if (!groups.has(issue.contract_name)) {
      groups.set(issue.contract_name, []);
    }
    groups.get(issue.contract_name)!.push(issue);
  }

  // Sort issues within each group by risk (red first), then by clause order
  const result = [];
  for (const [docName, issues] of groups) {
    const sorted = [...issues].sort((a, b) => {
      const riskDiff = riskPriority(a.risk_classification) - riskPriority(b.risk_classification);
      if (riskDiff !== 0) return riskDiff;
      return a.clause_order_index - b.clause_order_index;
    });
    result.push({ docName, issues: sorted });
  }

  // Sort document groups alphabetically
  return result.sort((a, b) => a.docName.localeCompare(b.docName));
});

// Chart data for Review Status
const reviewStatusChart = computed(() => {
  if (!kpi.value?.status_counts) return null;
  
  const labels = kpi.value.status_counts.map(s => s.status);
  const data = kpi.value.status_counts.map(s => s.count);
  
  return {
    labels,
    datasets: [{
      data,
      backgroundColor: [
        '#FF6B6B', // Belum Dimulai - red
        '#FFA500', // Sedang Berjalan - orange
        '#4CAF50', // Selesai - green
      ],
      borderColor: '#ffffff',
      borderWidth: 2,
    }]
  };
});

// Chart data for Risk Distribution
const riskDistributionChart = computed(() => {
  if (!kpi.value?.risk_distribution) return null;
  
  const labels = kpi.value.risk_distribution.map(r => r.risk_classification);
  const data = kpi.value.risk_distribution.map(r => r.count);
  
  return {
    labels,
    datasets: [{
      data,
      backgroundColor: [
        '#FF6B6B', // Red_Flag - red
        '#FFA500', // Yellow_Flag - orange
        '#4CAF50', // Green_Flag - green
      ],
      borderColor: '#ffffff',
      borderWidth: 2,
    }]
  };
});

const chartOptions = {
  responsive: true,
  maintainAspectRatio: false,
  plugins: {
    legend: {
      position: 'right',
    }
  }
};

async function loadKpi() {
  error.value = null;
  try {
    kpi.value = await getDashboardKpi();
  } catch (err) {
    kpi.value = null;
    error.value = errMsg(err);
  }
}

// Token usage is loaded independently: it is shown even when no document
// matches the KPI filters, and a failure here must not hide the KPI.
async function loadTokens() {
  tokenError.value = null;
  try {
    tokens.value = await getTokenUsage();
  } catch (err) {
    tokens.value = null;
    tokenError.value = errMsg(err);
  }
}

async function load() {
  await Promise.all([loadKpi(), loadTokens()]);
}

async function download(format: "pdf" | "csv") {
  busy.value = true;
  error.value = null;
  try {
    const blob = await exportKpiReport(format);
    downloadBlob(blob, `kpi-report.${format}`);
  } catch (err) {
    error.value = errMsg(err);
  } finally {
    busy.value = false;
  }
}

onMounted(load);
</script>

<template>
  <div class="page-header">
    <h1 class="page-title">KPI Dashboard</h1>
  </div>

  <Message
    v-if="error"
    severity="error"
    :closable="false"
    data-testid="dashboard-error"
    style="margin-bottom: 1rem"
  >
    Gagal memuat: {{ error }}
  </Message>

  <div v-if="kpi && !kpi.has_data" class="card muted" data-testid="dashboard-empty">
    {{ kpi.message ?? "Tidak ada data untuk ditampilkan." }}
  </div>

  <template v-if="kpi && kpi.has_data">
    <div class="summary-token-container" style="margin-bottom: 1.5rem">
      <div class="summary-section">
        <h2 class="card-title">Summary Dokumen</h2>
        <div class="stat-grid">
          <div class="stat-box">
            <div class="stat-value">{{ kpi.matched_document_count }}</div>
            <div class="stat-label">Dokumen cocok</div>
          </div>
          <div class="stat-box">
            <div class="stat-value">{{ kpi.evaluated_clause_count }}</div>
            <div class="stat-label">Klausa dievaluasi</div>
          </div>
          <div class="stat-box">
            <div class="stat-value">
              {{
                kpi.average_turnaround_hours == null
                  ? "-"
                  : `${kpi.average_turnaround_hours.toFixed(1)} jam`
              }}
            </div>
            <div class="stat-label">Rata-rata turnaround</div>
          </div>
        </div>
      </div>

      <section aria-labelledby="token-usage-title" class="token-section">
        <h2 id="token-usage-title" class="card-title">Penggunaan token LLM</h2>
        <Message
          v-if="tokenError"
          severity="warn"
          :closable="false"
          data-testid="token-usage-error"
        >
          Gagal memuat penggunaan token: {{ tokenError }}
        </Message>
        <div v-else-if="tokens" class="stat-grid" data-testid="token-usage">
          <div class="stat-box">
            <div class="stat-value">{{ formatCount(tokens.input_tokens) }}</div>
            <div class="stat-label">Total input token</div>
          </div>
          <div class="stat-box">
            <div class="stat-value">{{ formatCount(tokens.output_tokens) }}</div>
            <div class="stat-label">Total output token</div>
          </div>
          <div class="stat-box">
            <div class="stat-value">{{ formatCount(tokens.call_count) }}</div>
            <div class="stat-label">Jumlah call LLM</div>
          </div>
        </div>
      </section>
    </div>

    <div class="cards-row">
      <div class="card">
        <h2 class="card-title">Review status</h2>
        <div v-if="reviewStatusChart" class="chart-box">
          <Chart type="pie" :data="reviewStatusChart" :options="chartOptions" />
        </div>
        <ul class="plain-list">
          <li v-for="s in kpi.status_counts" :key="s.status">
            {{ s.status }}: <strong>{{ s.count }}</strong>
          </li>
        </ul>
      </div>

      <div class="card">
        <h2 class="card-title">Risk distribution</h2>
        <div v-if="riskDistributionChart" class="chart-box">
          <Chart type="pie" :data="riskDistributionChart" :options="chartOptions" />
        </div>
        <ul class="plain-list">
          <li v-for="r in kpi.risk_distribution" :key="r.risk_classification">
            {{ r.risk_classification }}: <strong>{{ r.count }}</strong>
            ({{ r.percentage }}%)
          </li>
        </ul>
      </div>
    </div>

    <div class="card">
      <h2 class="card-title">
        Open compliance issues ({{ kpi.open_compliance_issues.length }})
      </h2>
      <div v-for="group in groupedIssues" :key="group.docName" class="issue-group">
        <h3 class="group-title">{{ group.docName }}</h3>
        <ul class="plain-list">
          <li v-for="i in group.issues" :key="i.finding_id">
            <RouterLink
              class="issue-link"
              :to="{
                name: 'contract-review',
                params: { id: i.contract_id },
                query: { clause: i.clause_id },
              }"
            >
              <span class="risk-badge" :class="riskClass(i.risk_classification)">
                {{ i.risk_classification }}
              </span>
              Clause {{ i.clause_order_index }}
              ({{ i.clause_node_path }})
            </RouterLink>
          </li>
        </ul>
      </div>
    </div>
  </template>

  <div class="form-row">
    <Button
      label="Export CSV"
      icon="pi pi-download"
      outlined
      :disabled="busy"
      @click="download('csv')"
    />
    <Button
      label="Export PDF"
      icon="pi pi-download"
      outlined
      :disabled="busy"
      @click="download('pdf')"
    />
  </div>
</template>

<style scoped>
.summary-token-container {
  display: flex;
  gap: 1.5rem;
}

.summary-section,
.token-section {
  flex: 1;
  min-width: 0;
}

.cards-row {
  display: flex;
  gap: 1.5rem;
  margin-bottom: 1.5rem;
}

.cards-row .card {
  flex: 1;
  min-width: 0;
}

.plain-list {
  margin: 0;
  padding-left: 1.1rem;
  display: flex;
  flex-direction: column;
  gap: 0.35rem;
}
.issue-group {
  margin-bottom: 1.5rem;
}
.group-title {
  margin: 0.75rem 0 0.5rem 0;
  font-size: 0.95rem;
  font-weight: 600;
  color: #555;
  border-bottom: 1px solid #e0e0e0;
  padding-bottom: 0.35rem;
}
.issue-link {
  color: inherit;
  text-decoration: none;
}
.issue-link:hover {
  text-decoration: underline;
}
.chart-box {
  width: 300px;
  height: 200px;
  margin-bottom: 1rem;
}
</style>
