<script setup lang="ts">
/**
 * SideBySideReview — original document beside per-Clause analysis (Kebutuhan 16, 23).
 *
 * The persistent advisory banner is always rendered above the results. When the
 * analysis is not final, a progress indication is shown instead of presenting
 * incomplete results as final (Kebutuhan 16.2). When `actions` is provided,
 * inline validation controls are rendered (Kebutuhan 18).
 */
import { computed, ref, watch } from "vue";
import InputText from "primevue/inputtext";
import Message from "primevue/message";
import AdvisoryBanner from "./AdvisoryBanner.vue";
import CitationLink from "./CitationLink.vue";
import { riskClass, riskLabel } from "@/lib/risk";
import { computeCharDiff, formatDiffAsHTML } from "@/lib/diff";
import type {
  FindingView,
  ReviewResponse,
} from "@/lib/api";

export interface ReviewActions {
  validateFinding: (
    findingId: string,
    status: "accepted" | "rejected" | "needs-revision",
    reason?: string,
  ) => Promise<void> | void;
  submitFeedback: (findingId: string, text: string) => Promise<void> | void;
  decideRedline: (
    redlineId: string,
    decision: "accepted" | "rejected",
  ) => Promise<void> | void;
}

const props = withDefaults(
  defineProps<{
    review: ReviewResponse;
    actions?: ReviewActions;
    hideResolved?: boolean;
    /** clause_id to visually highlight (e.g. deep-linked from the Dashboard). */
    highlightClauseId?: string | null;
    /**
     * When true the review is locked: an approved document's validation and
     * redline decisions can no longer be changed, so every action control is
     * disabled (Kebutuhan 17.5 — the approval decision is final).
     */
    readonly?: boolean;
    /**
     * Clause domains (Legal / Finance / Tax) the current role may validate.
     * Controls on other domains' clauses are disabled; null = not known yet
     * (the backend enforces the rule regardless).
     */
    allowedDomains?: string[] | null;
  }>(),
  { hideResolved: false, highlightClauseId: null, readonly: false, allowedDomains: null },
);

type Row = ReviewResponse["rows"][number];

function rowDomain(row: Row): string {
  return row.domain ?? "Legal";
}

/** True when the current role's team does not own this clause's domain. */
function outsideDomain(row: Row): boolean {
  return props.allowedDomains != null && !props.allowedDomains.includes(rowDomain(row));
}

/** Action controls are locked for approved documents and other teams' clauses. */
function locked(row: Row): boolean {
  return props.readonly || outsideDomain(row);
}

const cannotValidateAnything = computed(
  () => props.allowedDomains != null && props.allowedDomains.length === 0,
);

const NO_LEGAL_BASIS_TEXT = "Tidak ditemukan dasar hukum yang berlaku.";

// A clause is "resolved" once its finding has been validated to any status
// other than the untouched default ("none"). With Hide resolved on, those
// rows are removed from the list so the reviewer sees only what still needs work.
function isResolved(row: ReviewResponse["rows"][number]): boolean {
  const s = row.finding?.validation_status;
  return !!s && s !== "none";
}

const visibleRows = computed(() =>
  props.hideResolved
    ? props.review.rows.filter((r) => !isResolved(r))
    : props.review.rows,
);

const hiddenResolvedCount = computed(
  () => props.review.rows.length - visibleRows.value.length,
);

// Per-finding local input state (validation reason), keyed by finding id.
// The feedback input is hidden for now (see the template note), so no feedback
// state is kept here. Initialize from finding.validation_reason if available.
const reasons = ref<Record<string, string>>({});

// Reset and initialize reasons when the review data changes
watch(
  () => props.review.rows,
  (rows) => {
    const newReasons: Record<string, string> = {};
    for (const row of rows) {
      if (row.finding?.validation_reason) {
        newReasons[row.finding.finding_id] = row.finding.validation_reason;
      }
    }
    reasons.value = newReasons;
  },
  { immediate: true },
);

// "needs-revision" is intentionally omitted from the UI: it is a non-final
// "parked" state that keeps a document out of "tervalidasi penuh" and blocks
// export, which confused reviewers. The backend still accepts the value
// (validateFinding's type union keeps it) should we reintroduce the button.
function validationStatuses(): Array<"accepted" | "rejected" | "needs-revision"> {
  return ["accepted", "rejected"];
}

function findingValidationActive(f: FindingView, s: string): boolean {
  return f.validation_status === s;
}

function getProposedTextWithDiff(original: string, proposed: string): string {
  const segments = computeCharDiff(original, proposed);
  return formatDiffAsHTML(segments);
}

// How many issues are material vs minor (backend prefixes each with a tag).
function issueCount(issues: string[] | undefined, level: "Material" | "Minor"): number {
  if (!issues) return 0;
  return issues.filter((i) => i.startsWith(`[${level}]`)).length;
}

// A short badge summarising the issue mix, e.g. "2 material · 1 minor".
function issueSummary(issues: string[] | undefined): string {
  const material = issueCount(issues, "Material");
  const minor = issueCount(issues, "Minor");
  const parts: string[] = [];
  if (material) parts.push(`${material} material`);
  if (minor) parts.push(`${minor} minor`);
  return parts.join(" · ");
}

// Split an issue string into its level tag and the text after it.
function splitIssue(issue: string): { level: string; text: string } {
  const m = issue.match(/^\[(Material|Minor)\]\s*(.*)$/s);
  if (m) return { level: m[1], text: m[2] };
  return { level: "", text: issue };
}
</script>

<template>
  <div data-testid="side-by-side-review">
    <AdvisoryBanner />

    <div class="card">
      <h1 style="margin: 0">{{ review.nama_file }}</h1>
      <p class="muted" style="margin: 0.25rem 0 0">
        Status review: {{ review.review_status }} | Klausa dianalisis
        {{ review.clauses_analyzed }}/{{ review.clauses_total }}
      </p>
    </div>

    <Message
      v-if="readonly"
      severity="success"
      :closable="false"
      data-testid="review-approved-note"
      style="margin-bottom: 1rem"
    >
      Dokumen ini sudah disetujui. Keputusan validasi dan redline terkunci dan
      tidak dapat diubah lagi.
    </Message>
    <Message
      v-else-if="cannotValidateAnything"
      severity="info"
      :closable="false"
      data-testid="role-no-validation-note"
      style="margin-bottom: 1rem"
    >
      Role Anda tidak dapat memvalidasi temuan atau memutuskan redline. Pilih
      role Legal Reviewer, Finance Reviewer, Tax Reviewer, Legal Officer, atau Legal Counsel di kanan atas.
    </Message>

    <div v-if="review.is_final" class="card">
      <div class="review-col-head" data-testid="column-headers">
        <div>Original Document</div>
        <div>Per-Clause Analysis</div>
      </div>

      <p
        v-if="hideResolved && hiddenResolvedCount > 0"
        class="muted"
        data-testid="hidden-resolved-note"
        style="font-size: 0.85rem; margin: 0 0 0.5rem"
      >
        {{ hiddenResolvedCount }} klausa yang sudah divalidasi disembunyikan.
      </p>
      <p
        v-if="visibleRows.length === 0"
        class="muted"
        data-testid="all-resolved-note"
      >
        Semua klausa sudah divalidasi.
      </p>

      <div
        v-for="row in visibleRows"
        :key="row.clause_id"
        :id="`clause-${row.clause_id}`"
        class="review-row"
        :class="{ 'review-row-highlight': row.clause_id === highlightClauseId }"
        data-testid="clause-row"
      >
        <!-- Left: original clause -->
        <div data-testid="clause-original" class="clause-original-panel">
          <div class="clause-meta">
            {{ row.node_path }} | {{ row.clause_type }} | {{ rowDomain(row) }}
          </div>
          <div class="original-text-container">
            <p class="pre-wrap">{{ row.text }}</p>
          </div>
        </div>

        <!-- Right: analysis -->
        <div data-testid="clause-analysis">
          <template v-if="row.finding">
            <span
              class="risk-badge"
              :class="riskClass(row.finding.risk_classification)"
              data-testid="risk-badge"
            >
              {{ riskLabel(row.finding.risk_classification) }}
            </span>
            <span
              v-if="issueSummary(row.finding.issues)"
              class="issue-summary"
              data-testid="issue-summary"
            >
              {{ issueSummary(row.finding.issues) }}
            </span>
            <span
              v-if="row.finding.validation_status && row.finding.validation_status !== 'none'"
              class="muted"
              style="margin-left: 0.5rem; font-size: 0.8rem"
              data-testid="validation-status"
            >
              status: {{ row.finding.validation_status }}
            </span>

            <p v-if="row.finding.evaluation_error" style="color: #d9534f; font-size: 0.85rem" data-testid="evaluation-error">
              Evaluasi klausa gagal.
            </p>

            <!-- Assessment: the judge's reasoning, shown first so each clause reads distinctly. -->
            <div v-if="row.finding.rationale" data-testid="finding-rationale" style="margin-top: 0.4rem; font-size: 0.85rem">
              <strong class="muted" style="font-size: 0.75rem">Assessment</strong>
              <p style="margin: 0.1rem 0 0">{{ row.finding.rationale }}</p>
            </div>

            <!-- Issues & suggestions, graded material vs minor. -->
            <div
              v-if="row.finding.issues && row.finding.issues.length"
              data-testid="finding-issues"
              style="margin-top: 0.4rem; font-size: 0.85rem"
            >
              <strong class="muted" style="font-size: 0.75rem">Issues &amp; suggestions</strong>
              <ul class="issue-list">
                <li v-for="(issue, i) in row.finding.issues" :key="i">
                  <span
                    v-if="splitIssue(issue).level"
                    class="issue-tag"
                    :class="splitIssue(issue).level.toLowerCase()"
                  >
                    {{ splitIssue(issue).level }}
                  </span>
                  {{ splitIssue(issue).text }}
                </li>
              </ul>
            </div>

            <!-- Grounding: citations when present, else a quiet no-legal-basis note. -->
            <ul
              v-if="row.finding.citations.length"
              class="citation-list"
              data-testid="citation-list"
              style="margin-top: 0.4rem"
            >
              <li v-for="c in row.finding.citations" :key="c.citation_id" style="font-size: 0.85rem">
                <CitationLink :citation="c" source-type="regulation" @error="(msg) => console.error(msg)" />
              </li>
            </ul>
            <p
              v-else-if="row.finding.no_legal_basis"
              class="muted no-legal-basis-note"
              data-testid="no-legal-basis"
            >
              {{ NO_LEGAL_BASIS_TEXT }}
            </p>

            <!-- Inline validation actions (Red/Yellow only, not Green) -->
            <div
              v-if="actions && row.finding.risk_classification !== 'Green_Flag'"
              class="finding-actions"
              data-testid="finding-actions"
            >
              <div class="action-row">
                <template v-for="s in validationStatuses()" :key="s">
                  <button
                    v-if="s === 'accepted'"
                    class="action-button action-button-accepted"
                    :class="{ active: findingValidationActive(row.finding, s) }"
                    :disabled="locked(row)"
                    @click="actions.validateFinding(row.finding.finding_id, s, reasons[row.finding.finding_id] || undefined)"
                  >
                    {{ s }}
                  </button>
                  <button
                    v-else
                    class="action-button action-button-rejected"
                    :class="{ active: findingValidationActive(row.finding, s) }"
                    :disabled="locked(row)"
                    @click="actions.validateFinding(row.finding.finding_id, s, reasons[row.finding.finding_id] || undefined)"
                  >
                    {{ s }}
                  </button>
                </template>
              </div>
              <InputText
                v-model="reasons[row.finding.finding_id]"
                placeholder="alasan validasi (opsional)"
                :aria-label="`validation reason for ${row.finding.finding_id}`"
                :disabled="locked(row)"
                size="small"
              />
              <p
                v-if="!readonly && outsideDomain(row)"
                class="muted domain-lock-note"
                data-testid="domain-lock-note"
              >
                Klausul ber-domain {{ rowDomain(row) }} hanya dapat divalidasi oleh
                tim {{ rowDomain(row) }} atau Legal Officer / Legal Counsel.
              </p>
              <!--
                Feedback UI is intentionally hidden: feedback is currently only
                stored + audited (Kebutuhan 18.4) and is not yet fed back into
                the AI, so it added clutter without a payoff. The backend
                endpoint and the submitFeedback action remain intact, so the
                input can be restored here once a refinement loop exists.
              -->
            </div>
          </template>
          <p v-else class="muted" data-testid="clause-not-analyzed">Belum dianalisis.</p>

          <!-- Redlines -->
          <div
            v-for="rl in row.redlines"
            :key="rl.redline_id"
            class="redline-block"
            data-testid="redline-block"
          >
            <div class="redline-container">
              <div class="redline-item">
                <strong style="font-size: 0.75rem; color: #6c757d; display: block; margin-bottom: 0.3rem">Original phrase</strong>
                <p class="pre-wrap redline-text" data-testid="redline-original">{{ rl.original_text }}</p>
              </div>
              <div class="redline-item">
                <strong style="font-size: 0.75rem; color: #6c757d; display: block; margin-bottom: 0.3rem">Proposed amendment</strong>
                <p class="pre-wrap redline-text redline-proposed-text" v-html="getProposedTextWithDiff(rl.original_text, rl.proposed_text)" data-testid="redline-proposed"></p>
              </div>
            </div>
            <p v-if="rl.no_legal_basis" style="font-size: 0.85rem" data-testid="redline-no-legal-basis">
              {{ NO_LEGAL_BASIS_TEXT }}
            </p>
            <ul v-else-if="rl.citations.length" class="citation-list" data-testid="citation-list">
              <li v-for="c in rl.citations" :key="c.citation_id" style="font-size: 0.85rem">
                <CitationLink :citation="c" source-type="regulation" @error="(msg) => console.error(msg)" />
              </li>
            </ul>
            <div
              v-if="actions"
              class="action-row"
              data-testid="redline-actions"
              style="margin-top: 0.4rem"
            >
              <template v-for="d in (['accepted', 'rejected'] as const)" :key="d">
                <button
                  v-if="d === 'accepted'"
                  class="action-button action-button-accepted"
                  :class="{ active: rl.decision === d }"
                  :disabled="locked(row)"
                  @click="actions.decideRedline(rl.redline_id, d)"
                >
                  {{ d }}
                </button>
                <button
                  v-else
                  class="action-button action-button-rejected"
                  :class="{ active: rl.decision === d }"
                  :disabled="locked(row)"
                  @click="actions.decideRedline(rl.redline_id, d)"
                >
                  {{ d }}
                </button>
              </template>
            </div>
          </div>
        </div>
      </div>
    </div>

    <div v-else class="card" data-testid="progress-indicator">
      <p>
        {{
          review.progress ??
          "Analisis sedang berlangsung atau belum dimulai. Hasil belum lengkap dan belum final."
        }}
      </p>
    </div>
  </div>
</template>

<style scoped>
/* Keep a deep-linked clause clear of any sticky header when scrolled into view,
   and briefly highlight it so the user sees where they landed. */
.review-row {
  scroll-margin-top: 5rem;
}
.review-row-highlight {
  animation: clause-flash 2.5s ease-out 1;
  border-radius: 6px;
}
@keyframes clause-flash {
  0%,
  40% {
    background-color: var(--p-primary-100, #dcf0e7);
    box-shadow: 0 0 0 3px var(--p-primary-200, #b8e1ce);
  }
  100% {
    background-color: transparent;
    box-shadow: none;
  }
}
.citation-list {
  margin: 0.25rem 0;
  padding-left: 1.1rem;
  font-size: 0.85rem;
}
.issue-summary {
  margin-left: 0.5rem;
  font-size: 0.75rem;
  color: var(--text-muted);
  font-weight: 600;
}
.issue-list {
  margin: 0.1rem 0 0;
  padding-left: 1.1rem;
  list-style: none;
}
.issue-list li {
  margin-bottom: 0.25rem;
}
.issue-tag {
  display: inline-block;
  font-size: 0.65rem;
  font-weight: 700;
  text-transform: uppercase;
  letter-spacing: 0.03em;
  border-radius: 3px;
  padding: 0 0.35rem;
  margin-right: 0.35rem;
  vertical-align: baseline;
}
.issue-tag.material {
  background-color: #fde2e1;
  color: #b42318;
}
.issue-tag.minor {
  background-color: #eef1f4;
  color: #667085;
}
.no-legal-basis-note {
  margin: 0.4rem 0 0;
  font-size: 0.78rem;
  font-style: italic;
}
.domain-lock-note {
  margin: 0;
  font-size: 0.78rem;
  font-style: italic;
}
.finding-actions {
  margin-top: 0.5rem;
  display: flex;
  flex-direction: column;
  gap: 0.4rem;
  font-size: 0.85rem;
}
.action-row {
  display: flex;
  gap: 0.3rem;
  flex-wrap: wrap;
  align-items: center;
}
.redline-proposed-text mark {
  background-color: #dcfce7;
  color: inherit;
  font-weight: 500;
  padding: 0 2px;
  border-radius: 2px;
}
.redline-proposed-text s {
  color: #999;
  opacity: 0.7;
  text-decoration: line-through;
}

/* Action buttons with different colors for accepted/rejected */
.action-button {
  padding: 0.4rem 0.8rem;
  border: 1px solid;
  border-radius: 4px;
  font-size: 0.85rem;
  cursor: pointer;
  transition: all 0.2s ease;
  background-color: transparent;
  font-weight: 700;
}

.action-button:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.action-button-accepted {
  color: #10b981;
  border-color: #10b981;
}

.action-button-accepted:hover:not(:disabled) {
  background-color: #ecfdf5;
}

.action-button-accepted.active {
  background-color: #10b981;
  color: white;
  border-color: #10b981;
}

.action-button-rejected {
  color: #f59e0b;
  border-color: #f59e0b;
}

.action-button-rejected:hover:not(:disabled) {
  background-color: #fffbeb;
}

.action-button-rejected.active {
  background-color: #f59e0b;
  color: white;
  border-color: #f59e0b;
}
</style>
