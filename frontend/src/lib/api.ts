/**
 * API client for the FastAPI backend.
 *
 * Ported from frontend v1 (../frontend/src/lib/api.ts). Types mirror the
 * backend response shapes so the UI consumes them verbatim.
 */

import { authHeaders } from "./auth";
import { config } from "./config";

export interface HealthResponse {
  status: "ok";
  app_name: string;
  version: string;
  environment: string;
  external_llm_allowed: boolean;
  database: "connected" | "unavailable" | "unchecked";
}

export async function getHealth(
  baseUrl: string = config.apiBaseUrl,
  fetchImpl: typeof fetch = fetch,
): Promise<HealthResponse> {
  const res = await fetchImpl(`${baseUrl}/health`);
  if (!res.ok) {
    throw new Error(`Health check failed with status ${res.status}`);
  }
  return (await res.json()) as HealthResponse;
}

// ---------------------------------------------------------------------------
// GET /contracts/{id}/review — side-by-side per-Clause review (Kebutuhan 16)
// ---------------------------------------------------------------------------

export interface CitationView {
  citation_id: string;
  jenis_peraturan: string;
  nomor: string;
  tahun: number;
  pasal: string;
  ayat?: string | null;
  status_flag?: string | null;
  file_ref?: string | null;
}

export interface RedlineView {
  redline_id: string;
  original_text: string;
  proposed_text: string;
  no_legal_basis: boolean;
  decision: string;
  citations: CitationView[];
}

export interface FindingView {
  finding_id: string;
  risk_classification: string;
  no_legal_basis: boolean;
  evaluation_error: boolean;
  validation_status: string;
  validation_reason?: string | null;
  feedback?: string | null;
  citations: CitationView[];
  rationale?: string | null;
  issues?: string[];
}

export interface ClauseReviewRow {
  clause_id: string;
  order_index: number;
  clause_type: string;
  /** Review domain: Legal / Finance / Tax (label only). */
  domain?: string;
  node_path: string;
  text: string;
  finding?: FindingView | null;
  redlines: RedlineView[];
}

export interface ReviewResponse {
  contract_id: string;
  nama_file: string;
  review_status: string;
  analysis_state: string;
  is_final: boolean;
  clauses_total: number;
  clauses_analyzed: number;
  /** Clauses whose evaluation errored; they are not counted in clauses_analyzed. */
  clauses_failed?: number;
  rows: ClauseReviewRow[];
  progress?: string | null;
  /** UTC ISO timestamp of the latest finished analysis, or null. */
  analyzed_at?: string | null;
}

/** Fetch the side-by-side per-Clause review of a Contract_Document. */
export async function getReview(
  contractId: string,
  baseUrl: string = config.apiBaseUrl,
  fetchImpl: typeof fetch = fetch,
): Promise<ReviewResponse> {
  const res = await fetchImpl(
    `${baseUrl}/contracts/${encodeURIComponent(contractId)}/review`,
    { headers: authHeaders() },
  );
  if (!res.ok) {
    throw new Error(`Review fetch failed with status ${res.status}`);
  }
  return (await res.json()) as ReviewResponse;
}

// ---------------------------------------------------------------------------
// Shared request helpers (auth-aware)
// ---------------------------------------------------------------------------

/** An API error carrying the HTTP status and the backend detail message. */
export class ApiError extends Error {
  readonly status: number;
  constructor(status: number, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

async function readError(res: Response): Promise<string> {
  try {
    const body = (await res.json()) as { detail?: unknown };
    if (body && typeof body.detail === "string") return body.detail;
    return JSON.stringify(body);
  } catch {
    return `HTTP ${res.status}`;
  }
}

async function requestJson<T>(
  path: string,
  init: RequestInit,
  baseUrl: string,
  fetchImpl: typeof fetch,
): Promise<T> {
  const res = await fetchImpl(`${baseUrl}${path}`, {
    ...init,
    headers: authHeaders(null, {
      ...(init.body ? { "Content-Type": "application/json" } : {}),
      ...((init.headers as Record<string, string>) ?? {}),
    }),
  });
  if (!res.ok) {
    throw new ApiError(res.status, await readError(res));
  }
  const text = await res.text();
  return (text ? JSON.parse(text) : undefined) as T;
}

type Opt = { baseUrl?: string; fetchImpl?: typeof fetch };
const base = (o?: Opt) => o?.baseUrl ?? config.apiBaseUrl;
const impl = (o?: Opt) => o?.fetchImpl ?? fetch;

// ---------------------------------------------------------------------------
// Auth: current user and the development role picker
// ---------------------------------------------------------------------------

export interface MeResponse {
  auth_identity: string;
  roles: string[];
  /** Clause domains (Legal / Finance / Tax) this user may validate. */
  validation_domains: string[];
}

export interface DevRole {
  role: string;
  token: string;
  description: string;
}

/** GET /auth/me — the current user's roles and validation domains. */
export function getMe(o?: Opt): Promise<MeResponse> {
  return requestJson<MeResponse>(`/auth/me`, { method: "GET" }, base(o), impl(o));
}

/** GET /auth/dev-roles — one token per role (development only; 404 elsewhere). */
export function getDevRoles(o?: Opt): Promise<DevRole[]> {
  return requestJson<DevRole[]>(`/auth/dev-roles`, { method: "GET" }, base(o), impl(o));
}

// ---------------------------------------------------------------------------
// Contract upload / analyze / category (Kebutuhan 8, 10, 12)
// ---------------------------------------------------------------------------

export interface ContractUploadResponse {
  contract_id: string;
  parse_status: string;
  format: string;
  file_ref: string;
}

/** POST /contracts — multipart upload of a .docx/.pdf Contract_Document. */
export async function uploadContract(
  file: File,
  o?: Opt,
): Promise<ContractUploadResponse> {
  const form = new FormData();
  form.append("file", file);
  const res = await impl(o)(`${base(o)}/contracts`, {
    method: "POST",
    headers: authHeaders(),
    body: form,
  });
  if (!res.ok) throw new ApiError(res.status, await readError(res));
  return (await res.json()) as ContractUploadResponse;
}

export interface AnalyzeResponse {
  analysis_id: string;
  status: string;
  contract_id: string;
  clauses_total: number;
  clauses_failed: number;
  clauses_evaluated?: number;
  clauses_skipped?: number;
  finding_ids: string[];
  /** 'retry_failed' (hanya klausul gagal/belum) atau 'full_rerun' (semua, data dibersihkan). */
  mode?: "retry_failed" | "full_rerun";
}

/** 202 response of POST /contracts/{id}/analyze: the run started in the background. */
export interface AnalyzeAcceptedResponse {
  contract_id: string;
  status: string;
}
/** POST /contracts/{id}/analyze — start clause-by-clause analysis in the background. */
export function analyzeContract(id: string, o?: Opt): Promise<AnalyzeAcceptedResponse> {
  return requestJson<AnalyzeAcceptedResponse>(
    `/contracts/${encodeURIComponent(id)}/analyze`,
    { method: "POST" },
    base(o),
    impl(o),
  );
}
/** GET /contracts/{id}/analysis-status response. */
export interface AnalysisStatusResponse {
  running: boolean;
  started_at?: string | null;
  finished_at?: string | null;
  last_result?: AnalyzeResponse | null;
  last_error?: string | null;
}
/** GET /contracts/{id}/analysis-status — poll the background analysis run. */
export function getAnalysisStatus(id: string, o?: Opt): Promise<AnalysisStatusResponse> {
  return requestJson<AnalysisStatusResponse>(
    `/contracts/${encodeURIComponent(id)}/analysis-status`,
    {},
    base(o),
    impl(o),
  );
}

export interface DeleteContractResponse {
  contract_id: string;
  deleted: boolean;
  clauses_removed: number;
  findings_removed: number;
}

/** DELETE /contracts/{id} — delete a contract and all data derived from it. */
export function deleteContract(
  id: string,
  o?: Opt,
): Promise<DeleteContractResponse> {
  return requestJson<DeleteContractResponse>(
    `/contracts/${encodeURIComponent(id)}`,
    { method: "DELETE" },
    base(o),
    impl(o),
  );
}

export interface CategoryChoiceResponse {
  contract_id: string;
  previous_category: string | null;
  previous_storage_location: string | null;
  document_category: string | null;
  storage_location: string | null;
  needs_manual_review: boolean;
}

/** PATCH /contracts/{id}/category — accept/correct the Document_Category. */
export function patchCategory(
  id: string,
  body: { document_category?: string | null; storage_location?: string | null },
  o?: Opt,
): Promise<CategoryChoiceResponse> {
  return requestJson<CategoryChoiceResponse>(
    `/contracts/${encodeURIComponent(id)}/category`,
    { method: "PATCH", body: JSON.stringify(body) },
    base(o),
    impl(o),
  );
}

// ---------------------------------------------------------------------------
// Finding modify / validation / feedback / redline decision (Kebutuhan 16, 18)
// ---------------------------------------------------------------------------

export interface FindingModificationResponse {
  finding_id: string;
  clause_id: string;
  risk_classification: string;
  validation_status: string;
  validation_reason?: string | null;
  feedback?: string | null;
}

/** PATCH /findings/{id} — modify a Finding (audited). */
export function modifyFinding(
  id: string,
  body: {
    risk_classification?: string | null;
    validation_status?: string | null;
    validation_reason?: string | null;
    feedback?: string | null;
  },
  o?: Opt,
): Promise<FindingModificationResponse> {
  return requestJson<FindingModificationResponse>(
    `/findings/${encodeURIComponent(id)}`,
    { method: "PATCH", body: JSON.stringify(body) },
    base(o),
    impl(o),
  );
}

export interface FindingValidationResponse {
  finding_id: string;
  contract_id?: string | null;
  previous_status: string;
  validation_status: string;
  validation_reason?: string | null;
  document_validation_status?: string | null;
}

/** POST /findings/{id}/validation — accepted/rejected/needs-revision. */
export function validateFinding(
  id: string,
  body: { status: string; reason?: string | null },
  o?: Opt,
): Promise<FindingValidationResponse> {
  return requestJson<FindingValidationResponse>(
    `/findings/${encodeURIComponent(id)}/validation`,
    { method: "POST", body: JSON.stringify(body) },
    base(o),
    impl(o),
  );
}

/** POST /findings/{id}/feedback — persist textual feedback. */
export function submitFeedback(
  id: string,
  text: string,
  o?: Opt,
): Promise<{ finding_id: string; feedback: string }> {
  return requestJson(
    `/findings/${encodeURIComponent(id)}/feedback`,
    { method: "POST", body: JSON.stringify({ text }) },
    base(o),
    impl(o),
  );
}

/** POST /redlines/{id}/decision — accepted/rejected. */
export function decideRedline(
  id: string,
  decision: "accepted" | "rejected",
  o?: Opt,
): Promise<{ redline_id: string; previous_decision: string; decision: string }> {
  return requestJson(
    `/redlines/${encodeURIComponent(id)}/decision`,
    { method: "POST", body: JSON.stringify({ decision }) },
    base(o),
    impl(o),
  );
}

// ---------------------------------------------------------------------------
// Approval Summary (Kebutuhan 17)
// ---------------------------------------------------------------------------

export interface FlagCounts {
  red: number;
  yellow: number;
  green: number;
  total: number;
}

export interface ApprovalSummaryResponse {
  contract_id: string;
  nama_file?: string | null;
  /** Final decision once decided ("disetujui" / "ditolak"), else null. */
  approval_decision?: string | null;
  /** The approver's reason; only set for a rejection. */
  approval_reason?: string | null;
  key_terms: Array<{
    clause_id: string;
    order_index: number;
    clause_type: string;
    node_path: string;
    text: string;
  }>;
  risks: Array<{
    clause_id: string;
    order_index: number;
    clause_type: string;
    /** Review domain: Legal / Finance / Tax (label only). */
    domain?: string;
    node_path: string;
    risk_classification: string;
    finding_id: string;
    no_legal_basis: boolean;
    citations: CitationView[];
  }>;
  deviations: Array<Record<string, unknown>>;
  outstanding_items: Array<Record<string, unknown>>;
  flag_counts: FlagCounts;
  redlines: Array<{
    redline_id: string;
    clause_id: string;
    order_index: number;
    original_text: string;
    proposed_text: string;
    no_legal_basis: boolean;
    decision: string;
  }>;
  redlines_statement?: string | null;
  advisory_notice: string;
  /** Findings not yet accepted/rejected; approval is blocked while > 0. */
  pending_findings?: number;
  /** Redlines not yet accepted/rejected; approval is blocked while > 0. */
  pending_redlines?: number;
}

/** GET /contracts/{id}/approval-summary. */
export function getApprovalSummary(
  id: string,
  o?: Opt,
): Promise<ApprovalSummaryResponse> {
  return requestJson<ApprovalSummaryResponse>(
    `/contracts/${encodeURIComponent(id)}/approval-summary`,
    { method: "GET" },
    base(o),
    impl(o),
  );
}

/** POST /contracts/{id}/approval-decision — disetujui/ditolak/diminta revisi. */
export function postApprovalDecision(
  id: string,
  decision: "disetujui" | "ditolak" | "diminta revisi",
  o?: Opt,
  reason?: string,
): Promise<{
  contract_id: string;
  decision: string;
  approver?: string | null;
  audit_entry_id: string;
}> {
  return requestJson(
    `/contracts/${encodeURIComponent(id)}/approval-decision`,
    { method: "POST", body: JSON.stringify({ decision, reason }) },
    base(o),
    impl(o),
  );
}

// ---------------------------------------------------------------------------
// Dashboard KPI (Kebutuhan 20)
// ---------------------------------------------------------------------------

export interface DashboardKpiResponse {
  has_data: boolean;
  message?: string | null;
  matched_document_count: number;
  status_counts: Array<{ status: string; count: number }>;
  risk_distribution: Array<{
    risk_classification: string;
    count: number;
    percentage: number;
  }>;
  evaluated_clause_count: number;
  average_turnaround_hours?: number | null;
  completed_document_count: number;
  open_compliance_issues: Array<{
    contract_id: string;
    contract_name: string;
    clause_id: string;
    clause_order_index: number;
    clause_node_path: string;
    risk_classification: string;
    finding_id: string;
  }>;
}

/** GET /dashboard/kpi with optional filters. */
export function getDashboardKpi(
  filters?: {
    date_from?: string;
    date_to?: string;
    document_category?: string;
    review_status?: string;
  },
  o?: Opt,
): Promise<DashboardKpiResponse> {
  const qs = new URLSearchParams();
  if (filters?.date_from) qs.set("date_from", filters.date_from);
  if (filters?.date_to) qs.set("date_to", filters.date_to);
  if (filters?.document_category)
    qs.set("document_category", filters.document_category);
  if (filters?.review_status) qs.set("review_status", filters.review_status);
  const suffix = qs.toString() ? `?${qs.toString()}` : "";
  return requestJson<DashboardKpiResponse>(
    `/dashboard/kpi${suffix}`,
    { method: "GET" },
    base(o),
    impl(o),
  );
}

// ---------------------------------------------------------------------------
// Dashboard LLM token usage
// ---------------------------------------------------------------------------

export interface TokenUsageResponse {
  input_tokens: number;
  output_tokens: number;
  total_tokens: number;
  call_count: number;
  by_model: Array<{
    provider: string;
    model: string;
    input_tokens: number;
    output_tokens: number;
    call_count: number;
  }>;
}

/** GET /dashboard/token-usage — accumulated LLM input/output tokens. */
export function getTokenUsage(
  filters?: { date_from?: string; date_to?: string },
  o?: Opt,
): Promise<TokenUsageResponse> {
  const qs = new URLSearchParams();
  if (filters?.date_from) qs.set("date_from", filters.date_from);
  if (filters?.date_to) qs.set("date_to", filters.date_to);
  const suffix = qs.toString() ? `?${qs.toString()}` : "";
  return requestJson<TokenUsageResponse>(
    `/dashboard/token-usage${suffix}`,
    { method: "GET" },
    base(o),
    impl(o),
  );
}

// ---------------------------------------------------------------------------
// File-producing exports (Audit_Report, KPI report)
// ---------------------------------------------------------------------------

/** POST /contracts/{id}/audit-report — returns the generated file as a Blob. */
export async function exportAuditReport(
  id: string,
  format: "pdf" | "docx" | "html",
  o?: Opt,
): Promise<Blob> {
  const res = await impl(o)(
    `${base(o)}/contracts/${encodeURIComponent(id)}/audit-report`,
    {
      method: "POST",
      headers: authHeaders(null, { "Content-Type": "application/json" }),
      body: JSON.stringify({ format }),
    },
  );
  if (!res.ok) throw new ApiError(res.status, await readError(res));
  return await res.blob();
}

export interface ContractListItem {
  contract_id: string;
  contract_name: string;
  review_status: string;
  analyzed_at?: string | null;
  /** "disetujui" / "ditolak" once decided, else null. */
  approval_decision?: string | null;
}

/** GET /contracts?review_status=... — list contracts with optional filter. */
export function listContracts(
  reviewStatus?: string,
  o?: Opt,
): Promise<ContractListItem[]> {
  const qs = new URLSearchParams();
  if (reviewStatus) qs.set("review_status", reviewStatus);
  const suffix = qs.toString() ? `?${qs.toString()}` : "";
  return requestJson<ContractListItem[]>(
    `/contracts${suffix}`,
    { method: "GET" },
    base(o),
    impl(o),
  );
}

/** GET /contracts/{id}/file — returns the original uploaded file as a Blob. */
export async function downloadContractFile(id: string, o?: Opt): Promise<Blob> {
  const res = await impl(o)(
    `${base(o)}/contracts/${encodeURIComponent(id)}/file`,
    { method: "GET", headers: authHeaders() },
  );
  if (!res.ok) throw new ApiError(res.status, await readError(res));
  return await res.blob();
}

/**
 * GET /contracts/{id}/revised-document — a .docx with accepted Redlines applied.
 * The suggested filename comes from the Content-Disposition header.
 */
export async function downloadRevisedDocument(
  id: string,
  o?: Opt,
): Promise<{ blob: Blob; filename: string; formattingPreserved: boolean }> {
  const res = await impl(o)(
    `${base(o)}/contracts/${encodeURIComponent(id)}/revised-document`,
    { method: "GET", headers: authHeaders() },
  );
  if (!res.ok) throw new ApiError(res.status, await readError(res));
  const blob = await res.blob();
  const disposition = res.headers.get("content-disposition") ?? "";
  const match = /filename\*=UTF-8''([^;]+)/i.exec(disposition);
  const filename = match
    ? decodeURIComponent(match[1])
    : `revised-${id}.docx`;
  const formattingPreserved =
    res.headers.get("x-formatting-preserved") !== "false";
  return { blob, filename, formattingPreserved };
}
/**
 * GET /contracts/{id}/final-document — the final .docx of a completed review:
 * only accepted amendments applied, no Track Changes, no comments.
 */
export async function downloadFinalDocument(
  id: string,
  o?: Opt,
): Promise<{ blob: Blob; filename: string; formattingPreserved: boolean }> {
  const res = await impl(o)(
    `${base(o)}/contracts/${encodeURIComponent(id)}/final-document`,
    { method: "GET", headers: authHeaders() },
  );
  if (!res.ok) throw new ApiError(res.status, await readError(res));
  const blob = await res.blob();
  const disposition = res.headers.get("content-disposition") ?? "";
  const match = /filename\*=UTF-8''([^;]+)/i.exec(disposition);
  const filename = match ? decodeURIComponent(match[1]) : `final-${id}.docx`;
  const formattingPreserved =
    res.headers.get("x-formatting-preserved") !== "false";
  return { blob, filename, formattingPreserved };
}

/**
 * GET /ingestion/regulations/{id}/file — the original uploaded regulation file.
 * The suggested filename comes from the Content-Disposition header.
 */
export async function downloadRegulationFile(
  regulationId: string,
  o?: Opt,
): Promise<{ blob: Blob; filename: string }> {
  const res = await impl(o)(
    `${base(o)}/ingestion/regulations/${encodeURIComponent(regulationId)}/file`,
    { method: "GET", headers: authHeaders() },
  );
  if (!res.ok) throw new ApiError(res.status, await readError(res));
  const blob = await res.blob();
  const disposition = res.headers.get("content-disposition") ?? "";
  const match = /filename\*=UTF-8''([^;]+)/i.exec(disposition);
  const filename = match
    ? decodeURIComponent(match[1])
    : `regulation-${regulationId}`;
  return { blob, filename };
}

/**
 * GET /ingestion/articles/{id}/file — the original uploaded article file.
 * The suggested filename comes from the Content-Disposition header.
 */
export async function downloadArticleFile(
  articleId: string,
  o?: Opt,
): Promise<{ blob: Blob; filename: string }> {
  const res = await impl(o)(
    `${base(o)}/ingestion/articles/${encodeURIComponent(articleId)}/file`,
    { method: "GET", headers: authHeaders() },
  );
  if (!res.ok) throw new ApiError(res.status, await readError(res));
  const blob = await res.blob();
  const disposition = res.headers.get("content-disposition") ?? "";
  const match = /filename\*=UTF-8''([^;]+)/i.exec(disposition);
  const filename = match
    ? decodeURIComponent(match[1])
    : `article-${articleId}`;
  return { blob, filename };
}

/** POST /reports/kpi/export — returns the generated KPI report as a Blob. */
export async function exportKpiReport(
  format: "pdf" | "csv",
  filters?: {
    date_from?: string;
    date_to?: string;
    document_category?: string;
    review_status?: string;
  },
  o?: Opt,
): Promise<Blob> {
  const res = await impl(o)(`${base(o)}/reports/kpi/export`, {
    method: "POST",
    headers: authHeaders(null, { "Content-Type": "application/json" }),
    body: JSON.stringify({ format, ...(filters ?? {}) }),
  });
  if (!res.ok) throw new ApiError(res.status, await readError(res));
  return await res.blob();
}

// ---------------------------------------------------------------------------
// Document comparison (Kebutuhan 11)
// ---------------------------------------------------------------------------

export interface ClauseRefModel {
  clause_id: string;
  order_index: number;
  clause_type: string;
  node_path: string;
  text: string;
}

export interface ClauseDiffModel {
  op: string; // Ditambahkan | Dihapus | Diubah
  clause_a?: ClauseRefModel | null;
  clause_b?: ClauseRefModel | null;
}

export interface MissingCategoryModel {
  category: string;
  document: string;
  contract_id: string;
}

export interface SideBySideRowModel {
  left?: ClauseRefModel | null;
  right?: ClauseRefModel | null;
  changed: boolean;
}

export interface CompareResponse {
  doc_a_id: string;
  doc_b_id: string;
  diffs: ClauseDiffModel[];
  missing_categories: MissingCategoryModel[];
  side_by_side: SideBySideRowModel[];
}

/** POST /contracts/compare — compare two segmented Contract_Documents. */
export function compareContracts(
  docA: string,
  docB: string,
  o?: Opt,
): Promise<CompareResponse> {
  return requestJson<CompareResponse>(
    `/contracts/compare`,
    { method: "POST", body: JSON.stringify({ doc_a: docA, doc_b: docB }) },
    base(o),
    impl(o),
  );
}

// ---------------------------------------------------------------------------
// Document_Category taxonomy (Kebutuhan 10.7)
// ---------------------------------------------------------------------------

export interface CategoryResponse {
  category_id: string;
  name: string;
  storage_location_mapping: string;
  editable: boolean;
}

/** GET /taxonomy/categories. */
export function listCategories(o?: Opt): Promise<CategoryResponse[]> {
  return requestJson<CategoryResponse[]>(
    `/taxonomy/categories`,
    { method: "GET" },
    base(o),
    impl(o),
  );
}

/** POST /taxonomy/categories. */
export function createCategory(
  body: { name: string; storage_location_mapping: string; editable?: boolean },
  o?: Opt,
): Promise<CategoryResponse> {
  return requestJson<CategoryResponse>(
    `/taxonomy/categories`,
    { method: "POST", body: JSON.stringify(body) },
    base(o),
    impl(o),
  );
}

/** PATCH /taxonomy/categories/{id}. */
export function updateCategory(
  id: string,
  body: {
    name?: string | null;
    storage_location_mapping?: string | null;
    editable?: boolean | null;
  },
  o?: Opt,
): Promise<CategoryResponse> {
  return requestJson<CategoryResponse>(
    `/taxonomy/categories/${encodeURIComponent(id)}`,
    { method: "PATCH", body: JSON.stringify(body) },
    base(o),
    impl(o),
  );
}

/** DELETE /taxonomy/categories/{id}. */
export function deleteCategory(id: string, o?: Opt): Promise<CategoryResponse> {
  return requestJson<CategoryResponse>(
    `/taxonomy/categories/${encodeURIComponent(id)}`,
    { method: "DELETE" },
    base(o),
    impl(o),
  );
}

// ---------------------------------------------------------------------------
// Legal_Knowledge_API (Aturan.org MCP) config (Kebutuhan 3.1, 3.2)
// ---------------------------------------------------------------------------

export interface LkapiConfigView {
  configured: boolean;
  config_id?: string | null;
  endpoint?: string | null;
  auth_method?: string | null;
  has_api_key: boolean;
  rate_limit_per_sec?: number | null;
  timeout_seconds?: number | null;
  max_retries?: number | null;
  batch_max_items?: number | null;
}

/** GET /integrations/legal-knowledge-api/config — never returns the API key. */
export function getLkapiConfig(o?: Opt): Promise<LkapiConfigView> {
  return requestJson<LkapiConfigView>(
    `/integrations/legal-knowledge-api/config`,
    { method: "GET" },
    base(o),
    impl(o),
  );
}

export interface LkapiConfigSaveResponse {
  config_id: string;
  endpoint: string;
  auth_method: string;
  rate_limit_per_sec: number;
  timeout_seconds: number;
  max_retries: number;
  batch_max_items: number;
}

/** POST /integrations/legal-knowledge-api/config — save endpoint + API key. */
export function saveLkapiConfig(
  body: { endpoint?: string; api_key: string },
  o?: Opt,
): Promise<LkapiConfigSaveResponse> {
  return requestJson<LkapiConfigSaveResponse>(
    `/integrations/legal-knowledge-api/config`,
    { method: "POST", body: JSON.stringify(body) },
    base(o),
    impl(o),
  );
}

// ---------------------------------------------------------------------------
// Knowledge repository search + standard clause library (Kebutuhan 6)
// ---------------------------------------------------------------------------

export interface KnowledgeSearchHit {
  source_type: string;
  source_id: string;
  title: string;
  snippet: string;
  relevance_score: number;
  jenis_peraturan?: string | null;
  tahun?: number | null;
  status?: string | null;
  kategori_klausa?: string | null;
  topik?: string | null;
}

export interface KnowledgeSearchResponse {
  results: KnowledgeSearchHit[];
  page: number;
  page_size: number;
  total_results: number;
  total_pages: number;
  no_results: boolean;
}

/** GET /knowledge/search with filters + pagination. */
export function searchKnowledge(
  params: {
    q: string;
    page?: number;
    page_size?: number;
    jenis?: string;
    tahun?: number;
    status?: string;
    kategori?: string;
    topik?: string;
  },
  o?: Opt,
): Promise<KnowledgeSearchResponse> {
  const qs = new URLSearchParams();
  qs.set("q", params.q);
  if (params.page) qs.set("page", String(params.page));
  if (params.page_size) qs.set("page_size", String(params.page_size));
  if (params.jenis) qs.set("jenis", params.jenis);
  if (params.tahun) qs.set("tahun", String(params.tahun));
  if (params.status) qs.set("status", params.status);
  if (params.kategori) qs.set("kategori", params.kategori);
  if (params.topik) qs.set("topik", params.topik);
  return requestJson<KnowledgeSearchResponse>(
    `/knowledge/search?${qs.toString()}`,
    { method: "GET" },
    base(o),
    impl(o),
  );
}

export interface StandardClauseResponse {
  standard_clause_id: string;
  status: string;
  indexed: boolean;
}

/** POST /knowledge/clauses — save a reusable standard/template clause. */
export function createStandardClause(
  body: { judul: string; clause_type: string; text: string; topik?: string | null },
  o?: Opt,
): Promise<StandardClauseResponse> {
  return requestJson<StandardClauseResponse>(
    `/knowledge/clauses`,
    { method: "POST", body: JSON.stringify(body) },
    base(o),
    impl(o),
  );
}

// ---------------------------------------------------------------------------
// Precedents (Kebutuhan 7)
// ---------------------------------------------------------------------------

export interface PrecedentResponse {
  precedent_id: string;
  status: string;
  metadata_incomplete: boolean;
  missing_fields: string[];
}

export function createPrecedent(
  body: {
    judul?: string | null;
    tanggal?: string | null;
    pihak?: string[] | null;
    kategori?: string | null;
  },
  o?: Opt,
): Promise<PrecedentResponse> {
  return requestJson<PrecedentResponse>(
    `/precedents`,
    { method: "POST", body: JSON.stringify(body) },
    base(o),
    impl(o),
  );
}

export interface PrecedentSearchResponse {
  results: Array<{ precedent_id: string; judul: string; relevance_score: number }>;
  result_count: number;
}

export function searchPrecedents(
  q: string,
  k?: number,
  o?: Opt,
): Promise<PrecedentSearchResponse> {
  const qs = new URLSearchParams({ q });
  if (k) qs.set("k", String(k));
  return requestJson<PrecedentSearchResponse>(
    `/precedents/search?${qs.toString()}`,
    { method: "GET" },
    base(o),
    impl(o),
  );
}

// ---------------------------------------------------------------------------
// Approved_Document (Kebutuhan 4)
// ---------------------------------------------------------------------------

export interface ApprovedDocumentResponse {
  approved_document_id: string;
  status: string;
  metadata_incomplete: boolean;
  missing_fields: string[];
  indexed: boolean;
}

export function createApprovedDocument(
  body: {
    judul?: string | null;
    document_category?: string | null;
    tanggal_approval?: string | null;
    pihak?: string[] | null;
    text?: string;
  },
  o?: Opt,
): Promise<ApprovedDocumentResponse> {
  return requestJson<ApprovedDocumentResponse>(
    `/approved-documents`,
    { method: "POST", body: JSON.stringify(body) },
    base(o),
    impl(o),
  );
}

// ---------------------------------------------------------------------------
// Ingestion (Kebutuhan 1) + regulation Status (Kebutuhan 2)
// ---------------------------------------------------------------------------

export interface RegulationIngestionResponse {
  regulation_id: string;
  status: string;
  metadata_incomplete: boolean;
  missing_fields: string[];
  file_ref: string;
}

/** POST /ingestion/regulations — multipart upload + metadata fields. */
export async function ingestRegulation(
  file: File,
  meta: {
    jenis?: string;
    nomor?: string;
    tahun?: string;
    judul?: string;
    status?: string;
    tanggal_berlaku?: string;
    bab?: string;
    pasal?: string;
    ayat?: string;
  },
  o?: Opt,
): Promise<RegulationIngestionResponse> {
  const form = new FormData();
  form.append("file", file);
  for (const [k, v] of Object.entries(meta)) {
    if (v) form.append(k, v);
  }
  const res = await impl(o)(`${base(o)}/ingestion/regulations`, {
    method: "POST",
    headers: authHeaders(),
    body: form,
  });
  if (!res.ok) throw new ApiError(res.status, await readError(res));
  return (await res.json()) as RegulationIngestionResponse;
}

export interface ArticleIngestionResponse {
  article_id: string;
  status: string;
  metadata_incomplete: boolean;
  missing_fields: string[];
  file_ref: string;
}

/** POST /ingestion/articles — multipart upload + metadata fields. */
export async function ingestArticle(
  file: File,
  meta: { judul?: string; sumber?: string; tahun?: string },
  o?: Opt,
): Promise<ArticleIngestionResponse> {
  const form = new FormData();
  form.append("file", file);
  for (const [k, v] of Object.entries(meta)) {
    if (v) form.append(k, v);
  }
  const res = await impl(o)(`${base(o)}/ingestion/articles`, {
    method: "POST",
    headers: authHeaders(),
    body: form,
  });
  if (!res.ok) throw new ApiError(res.status, await readError(res));
  return (await res.json()) as ArticleIngestionResponse;
}

/** PATCH /regulations/{id}/status — change a Regulation_Document's Status. */
export function updateRegulationStatus(
  id: string,
  statusValue: "Aktif" | "Diubah" | "Dicabut",
  o?: Opt,
): Promise<{ regulation_id: string; previous_status: string; new_status: string }> {
  return requestJson(
    `/regulations/${encodeURIComponent(id)}/status`,
    { method: "PATCH", body: JSON.stringify({ status: statusValue }) },
    base(o),
    impl(o),
  );
}


// ---------------------------------------------------------------------------
// Regulations monitoring (list, delete)
// ---------------------------------------------------------------------------

export interface RegulationListItem {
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

export function listRegulations(o?: Opt): Promise<RegulationListItem[]> {
  return requestJson<RegulationListItem[]>(
    `/ingestion/regulations-list`,
    { method: "GET" },
    base(o),
    impl(o),
  );
}

export function deleteRegulation(
  regulationId: string,
  o?: Opt,
): Promise<{ deleted_id: string }> {
  return requestJson<{ deleted_id: string }>(
    `/ingestion/regulations/${regulationId}`,
    { method: "DELETE" },
    base(o),
    impl(o),
  );
}

// ---------------------------------------------------------------------------
// Articles monitoring (list, delete)
// ---------------------------------------------------------------------------

export interface ArticleListItem {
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

export function listArticles(o?: Opt): Promise<ArticleListItem[]> {
  return requestJson<ArticleListItem[]>(
    `/ingestion/articles-list`,
    { method: "GET" },
    base(o),
    impl(o),
  );
}

export function deleteArticle(
  articleId: string,
  o?: Opt,
): Promise<{ deleted_id: string }> {
  return requestJson<{ deleted_id: string }>(
    `/ingestion/articles/${articleId}`,
    { method: "DELETE" },
    base(o),
    impl(o),
  );
}
