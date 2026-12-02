<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { useRoute, RouterLink } from "vue-router";
import Button from "primevue/button";
import Message from "primevue/message";
import Dialog from "primevue/dialog";
import Textarea from "primevue/textarea";
import AdvisoryBanner from "@/components/AdvisoryBanner.vue";
import {
  getApprovalSummary,
  postApprovalDecision,
  type ApprovalSummaryResponse,
} from "@/lib/api";
import { errMsg } from "@/lib/errors";

const route = useRoute();
const id = computed(() => String(route.params.id ?? ""));

// English UI labels; the value sent to the API must stay the Indonesian enum.
const DECISIONS = ["disetujui", "ditolak"] as const;
const DECISION_LABELS: Record<(typeof DECISIONS)[number], string> = {
  disetujui: "Approve",
  ditolak: "Reject",
};
const DECISION_SEVERITY: Record<(typeof DECISIONS)[number], string> = {
  disetujui: "success",
  ditolak: "danger",
};

const summary = ref<ApprovalSummaryResponse | null>(null);
const error = ref<string | null>(null);
const notice = ref<string | null>(null);
const busy = ref(false);

// A decided document (approved or rejected) is final: the buttons are locked and
// the chosen one is highlighted. The backend refuses a second decision (409).
const decidedAs = computed(() => summary.value?.approval_decision ?? null);
const isDecided = computed(() => decidedAs.value !== null);

// Reject needs a reason, collected in a dialog.
const REASON_MAX = 2000;
const rejectOpen = ref(false);
const rejectReason = ref("");
const rejectReasonMissing = computed(() => rejectReason.value.trim().length === 0);

function openReject() {
  rejectReason.value = "";
  rejectOpen.value = true;
}

async function confirmReject() {
  if (rejectReasonMissing.value) return;
  rejectOpen.value = false;
  await decide("ditolak", rejectReason.value.trim());
}

function onDecisionClick(d: (typeof DECISIONS)[number]) {
  if (d === "ditolak") openReject();
  else void decide(d);
}

async function load() {
  if (!id.value) return;
  error.value = null;
  try {
    summary.value = await getApprovalSummary(id.value);
  } catch (err) {
    summary.value = null;
    error.value = errMsg(err);
  }
}

// Approval ("disetujui") needs every Finding and Redline accepted or rejected.
// The backend enforces this too (409); the button is disabled up front so the
// approver sees why.
const pendingFindings = computed(() => summary.value?.pending_findings ?? 0);
const REDLINE_DECISION_LABELS: Record<string, string> = {
  accepted: "Diterima",
  rejected: "Ditolak",
};

function decisionLabel(decision: string): string {
  return REDLINE_DECISION_LABELS[decision] ?? "Belum diputuskan";
}

// Redline decision tally shown above the list (like the Risks summary).
const redlineTally = computed(() => {
  const list = summary.value?.redlines ?? [];
  return {
    pending: list.filter((r) => r.decision !== "accepted" && r.decision !== "rejected").length,
    accepted: list.filter((r) => r.decision === "accepted").length,
    rejected: list.filter((r) => r.decision === "rejected").length,
  };
});

function reviewLink(clauseId: string) {
  return { name: "contract-review", params: { id: id.value }, query: { clause: clauseId } };
}

const pendingRedlines = computed(() => summary.value?.pending_redlines ?? 0);
const approvalBlocked = computed(
  () => pendingFindings.value > 0 || pendingRedlines.value > 0,
);

function isDisabled(d: (typeof DECISIONS)[number]): boolean {
  if (busy.value || isDecided.value) return true;
  return d === "disetujui" && approvalBlocked.value;
}

async function decide(decision: (typeof DECISIONS)[number], reason?: string) {
  if (!id.value) return;
  if (decision === "disetujui" && approvalBlocked.value) {
    notice.value =
      `Belum bisa disetujui: ${pendingFindings.value} temuan dan ` +
      `${pendingRedlines.value} Redline belum di-accept/reject.`;
    return;
  }
  busy.value = true;
  notice.value = null;
  try {
    const res = await postApprovalDecision(id.value, decision, undefined, reason);
    notice.value = `Keputusan tercatat: ${res.decision}.`;
    // Reload so the buttons lock and the stored decision/reason are shown.
    await load();
  } catch (err) {
    notice.value = `Gagal mencatat keputusan — ${errMsg(err)}`;
  } finally {
    busy.value = false;
  }
}

onMounted(load);
</script>

<template>
  <AdvisoryBanner />

  <div class="page-header">
    <RouterLink :to="`/contracts/${encodeURIComponent(id)}`" class="back-link">
      &larr; Document detail
    </RouterLink>
    <h1 class="page-title" style="margin-top: 0.5rem">Approval Summary</h1>
    <p v-if="summary?.nama_file" class="contract-name">{{ summary.nama_file }}</p>
    <p class="muted" style="margin: 0"><code>{{ id }}</code></p>
  </div>

  <Message
    v-if="error"
    severity="error"
    :closable="false"
    data-testid="approval-error"
    style="margin-bottom: 1rem"
  >
    Gagal memuat: {{ error }}
  </Message>

  <div v-if="summary" data-testid="approval-summary">
    <div class="stat-grid" style="margin-bottom: 1.5rem">
      <div class="stat-box">
        <div class="stat-value" style="color: #d9534f">{{ summary.flag_counts.red }}</div>
        <div class="stat-label">Red</div>
      </div>
      <div class="stat-box">
        <div class="stat-value" style="color: #f0ad4e">{{ summary.flag_counts.yellow }}</div>
        <div class="stat-label">Yellow</div>
      </div>
      <div class="stat-box">
        <div class="stat-value" style="color: #5cb85c">{{ summary.flag_counts.green }}</div>
        <div class="stat-label">Green</div>
      </div>
      <div class="stat-box">
        <div class="stat-value">{{ summary.flag_counts.total }}</div>
        <div class="stat-label">Total</div>
      </div>
    </div>

    <div class="card">
      <h2 class="card-title">Risks ({{ summary.risks.length }})</h2>
      <ul class="plain-list">
        <li v-for="r in summary.risks" :key="r.finding_id">
          <RouterLink class="review-link" :to="reviewLink(r.clause_id)">
            <strong>{{ r.risk_classification }}</strong> · {{ r.node_path }}
          </RouterLink>
          · {{ r.clause_type }} · {{ r.domain ?? "Legal" }}
          {{ r.no_legal_basis ? " · (tidak ada dasar hukum)" : "" }}
          {{ r.citations.length > 0 ? ` · ${r.citations.length} citation` : "" }}
        </li>
      </ul>
    </div>

    <div class="card">
      <h2 class="card-title">Redlines</h2>
      <p v-if="summary.redlines.length === 0" class="muted">
        {{ summary.redlines_statement ?? "Tidak ada Redline." }}
      </p>
      <p v-if="summary.redlines.length > 0" class="redline-summary" data-testid="redline-summary">
        {{ summary.redlines.length }} Redline:
        <strong>{{ redlineTally.pending }}</strong> belum diputuskan ·
        <strong>{{ redlineTally.accepted }}</strong> diterima ·
        <strong>{{ redlineTally.rejected }}</strong> ditolak
      </p>
      <ul v-if="summary.redlines.length > 0" class="plain-list">
        <li v-for="rl in summary.redlines" :key="rl.redline_id" data-testid="redline-item">
          <RouterLink class="review-link" :to="reviewLink(rl.clause_id)">
            <strong>{{ decisionLabel(rl.decision) }}</strong> · Clause {{ rl.order_index }}
          </RouterLink>
          {{ rl.no_legal_basis ? " · (tidak ada dasar hukum)" : "" }}
        </li>
      </ul>
    </div>

    <div class="advisory-notice">{{ summary.advisory_notice }}</div>

    <div class="card">
      <h2 class="card-title">Approver decision</h2>
      <Message
        v-if="approvalBlocked && !isDecided"
        severity="warn"
        :closable="false"
        data-testid="approval-blocked"
        style="margin-bottom: 0.75rem"
      >
        Approve belum tersedia: {{ pendingFindings }} temuan dan
        {{ pendingRedlines }} Redline belum di-accept/reject.
      </Message>
      <div class="form-row">
        <Button
          v-for="d in DECISIONS"
          :key="d"
          :label="DECISION_LABELS[d]"
          :severity="DECISION_SEVERITY[d]"
          :outlined="isDecided && decidedAs !== d"
          :class="{ 'decision-chosen': decidedAs === d }"
          :disabled="isDisabled(d)"
          :data-testid="`decision-${d}`"
          @click="onDecisionClick(d)"
        />
      </div>
      <Message
        v-if="decidedAs === 'ditolak' && summary.approval_reason"
        severity="error"
        :closable="false"
        data-testid="approval-reason"
        style="margin-top: 0.75rem"
      >
        <strong>Alasan penolakan:</strong> {{ summary.approval_reason }}
      </Message>
      <Message
        v-if="notice"
        severity="info"
        :closable="false"
        data-testid="approval-notice"
        style="margin-top: 0.75rem"
      >
        {{ notice }}
      </Message>
    </div>
  </div>

  <Dialog
    v-model:visible="rejectOpen"
    modal
    header="Reject document"
    :style="{ width: '32rem' }"
    data-testid="reject-dialog"
  >
    <label for="reject-reason" class="muted" style="display: block; margin-bottom: 0.4rem">
      Alasan penolakan (wajib diisi)
    </label>
    <Textarea
      id="reject-reason"
      v-model="rejectReason"
      rows="5"
      :maxlength="REASON_MAX"
      auto-resize
      style="width: 100%"
      placeholder="Jelaskan alasan dokumen ditolak"
    />
    <template #footer>
      <Button label="Reject" severity="danger" :disabled="rejectReasonMissing" @click="confirmReject" />
      <Button label="Cancel" severity="secondary" text @click="rejectOpen = false" />
    </template>
  </Dialog>
</template>

<style scoped>
.back-link {
  color: var(--p-primary-color, #10b981);
  text-decoration: none;
  font-weight: 500;
}
.plain-list {
  margin: 0;
  padding-left: 1.1rem;
  display: flex;
  flex-direction: column;
  gap: 0.3rem;
}
/* The chosen decision stays fully visible (disabled buttons are normally dimmed). */
.decision-chosen {
  opacity: 1 !important;
  box-shadow: 0 0 0 3px rgba(0, 0, 0, 0.18);
  font-weight: 700;
}
.contract-name {
  margin: 0.25rem 0 0.15rem;
  font-size: 1.05rem;
  font-weight: 600;
}
.review-link {
  color: var(--p-primary-color, #10b981);
  text-decoration: none;
}
.review-link:hover {
  text-decoration: underline;
}
.redline-summary {
  margin: 0 0 0.75rem;
}
.advisory-notice {
  color: #664d03;
  background: #fff8e1;
  padding: 0.6rem 0.8rem;
  border-radius: 6px;
  margin-bottom: 1.5rem;
}
</style>
