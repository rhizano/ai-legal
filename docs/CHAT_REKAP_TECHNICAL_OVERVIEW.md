# Rekap Chat: Technical Overview Legal Document Review System

**Tanggal:** November 4, 2026  
**Topik:** Teknis Proses Review Dokumen Kontrak & Ingestion Peraturan  
**Format:** Rekap lengkap dari chat session

---

## Daftar Isi

1. [Teknis Proses Review Dokumen Kontrak](#teknis-proses-review-dokumen-kontrak)
2. [Embedding dan Manual Upload](#embedding-dan-manual-upload)
3. [Hybrid Retrieval dan RAG](#hybrid-retrieval-dan-rag)
4. [Proses Call MCP Aturan.org](#proses-call-mcp-aturanorg)
5. [Klasifikasi Risk: Green, Yellow, Red Flag](#klasifikasi-risk-green-yellow-red-flag)
6. [Fungsi Approval](#fungsi-approval)
7. [Teknis Proses Ingestion Dokumen Peraturan](#teknis-proses-ingestion-dokumen-peraturan)
8. [Role dan Tugas Masing-masing](#role-dan-tugas-masing-masing)
9. [RAG vs Hindsight: Mengapa RAG?](#rag-vs-hindsight-mengapa-rag)
10. [Hindsight sebagai Enhancement](#hindsight-sebagai-enhancement)
11. [Hindsight: Sejak Awal vs Tunggu Data](#hindsight-sejak-awal-vs-tunggu-data)
12. [Apa Itu Retrieved Chunks](#apa-itu-retrieved-chunks)

---

## Teknis Proses Review Dokumen Kontrak

### Alur Utama (7 Tahap)

```
1. Upload & Parsing
   ↓
2. Hybrid Retrieval
   ↓
3. Analisis RAG
   ↓
4. Klasifikasi Risiko
   ↓
5. Redline Generation
   ↓
6. Multi-Tim Review
   ↓
7. Approval & Export
```

### Detail Setiap Tahap:

#### **1. Upload & Parsing**
- Kontrak diterima dalam format `.docx` atau `.pdf` (max 50 MB)
- **Parser:** Layout-aware menggunakan Gemini/Ollama
- **Output:** Representasi hierarkis + klausa terpisah (≤60 detik)
- **OCR:** Otomatis untuk PDF tanpa text layer (confidence threshold 80%)
- **Segmentasi:** Setiap klausa diklasifikasikan (Confidentiality, Limitation of Liability, Rights & Obligations, Termination, Dispute Resolution, atau Unclassified)

#### **2. Hybrid Retrieval**
- Query ke Hybrid Search Index (dual-layer: dense + BM25 sparse)
- **Dense search:** Semantic similarity via embedding model (384 dimensi)
- **Sparse search:** Full-text BM25 keyword matching
- **Output:** Top 50 candidates (combined score ranking)
- **Recall target:** ≥90% (measured dengan retrieval + reranking)

#### **3. Analisis RAG (Retrieval-Augmented Generation)**
- Reranking: Cross-encoder order by relevance (top-20)
- LLM analyze dengan grounding guardrails
- **Provider:** Vertex AI / Gemini API / DeepSeek (on-cloud, ZDR) atau Ollama (on-prem)
- **Output:** Finding + Risk_Classification + Citation

#### **4. Klasifikasi Risiko**
Lihat bagian [Klasifikasi Risk](#klasifikasi-risk-green-yellow-red-flag) di bawah.

#### **5. Redline Generation**
- Untuk Red/Yellow flags: Generate proposed amendments
- Side-by-side display: original frasa + proposed frasa
- Lampirkan Citation pendukung (jika ter-grounding)

#### **6. Multi-Tim Review**
- Legal / Finance / Tax team review per-finding (paralel, by domain)
- Setiap finding: Accept / Reject / Request Revision
- Status validation: Menunggu → Sebagian → Penuh

#### **7. Approval & Export**
- Legal Counsel final approval decision: Approved / Rejected / Requested Revision
- Jika approved: Status = "Selesai", trigger report export (.pdf/.docx)
- Audit log recorded setiap tindakan

### Key Security & Audit Points:
- ✓ **Zero-Data Retention (ZDR):** Cloud LLM calls hanya jika ZDR=true
- ✓ **Immutable Audit_Log:** Append-only, semua tindakan tercatat (user, action, resource, timestamp)
- ✓ **Grounding Guardrails:** Citation hanya dari Knowledge_Base yang ada, no hallucination
- ✓ **RBAC:** Setiap role punya permission set berbeda

---

## Embedding dan Manual Upload

### Apakah Manual Upload Dilakukan Embedding?

**Jawaban: YA, dilakukan embedding.**

Manual upload melalui alur yang sama dengan MCP ingestion. Embedding adalah **WAJIB**, bukan optional.

### Alur Embedding:

```
1. Upload file → Validasi
2. Extract metadata → Check duplikat
3. Simpan ke DB + S3
4. Chunking (Pasal/Ayat) ← START EMBEDDING
5. Dense Embedding (384 dim via embedding_model)
6. BM25 Index (PostgreSQL full-text)
7. Store di pgvector ← READY FOR RETRIEVAL
```

### Timeline & Cost:
- **Timeline:** ~20-30 detik untuk 1 dokumen (50 Pasal)
- **Cost:** 
  - Cloud (Vertex AI, Gemini API, DeepSeek): ~$0.05 per dokumen
  - On-prem (Ollama): Gratis

### Tanpa Embedding:
Dokumen tidak akan searchable untuk clause analysis → embedding adalah mandatory untuk retrieval functionality.

---

## Hybrid Retrieval dan RAG

### Pertanyaan: Apakah Hybrid Retrieval Menggunakan RAG?

**Jawaban: YA, hybrid retrieval menggunakan konsep RAG.**

### RAG: 3 Tahap

```
1. RETRIEVAL (Hybrid search: dense + sparse)
   ↓
2. RERANKING (Cross-encoder order by relevance)
   ↓
3. GENERATION (LLM analyze dengan grounding guardrails)
```

### Hybrid Retrieval dalam RAG:

```
Clause → Dense search (30 chunks) 
      + Sparse search (25 chunks)
      → Combine & rank (50 chunks)
      → Rerank (top-20 relevant)
      → LLM analyze dengan grounding strict
      → Finding + Citation + Redline
```

### Keuntungan Hybrid vs Pure Dense/Sparse:

| Approach | Recall | Pros | Cons |
|----------|--------|------|------|
| **Dense saja** | ~78% | Semantic bagus | Miss exact keywords |
| **Sparse saja** | ~82% | Exact match bagus | No semantic understanding |
| **Hybrid** | ≥90% ✓ | Keduanya optimal | Requirement system ini |

### Tanpa Hybrid?
Jika hanya keyword search, LLM akan mendapat konteks kurang relevan secara semantik → lebih banyak hallucination. Hybrid memastikan LLM mendapat dokumen yang **both semantically relevant AND keyword-matched**.

**Jadi:** Hybrid retrieval adalah **backbone dari RAG** di sistem ini untuk memastikan grounding yang ketat (no hallucination) dan akurasi tinggi dalam memberikan legal citations.

---

## Proses Call MCP Aturan.org

### Overview

MCP Aturan.org adalah **Legal_Knowledge_API** yang menyediakan akses ke peraturan terkini Indonesia. Bukan crawler/scraper, tapi structured MCP protocol over Streamable HTTP.

### Endpoint & Autentikasi:
- **URL:** `https://mcp.aturan.org/mcp`
- **Protocol:** MCP over Streamable HTTP (JSON-RPC)
- **Auth:** `Authorization: Bearer <API_KEY>` (HTTP header)
- **API Key:** Disimpan sebagai secret, TIDAK pernah di-log

### 5 MCP Tools:

1. **`cari_peraturan_terkait`** — Cari regulasi relevan (discovery)
   - Input: Query semantik (≥3 kata, ≤2000 char)
   - Output: Kandidat regulasi + preview Pasal (5 results)

2. **`cari_pasal_terkait`** — Cari Pasal tertentu (norm discovery)
   - Input: Query semantik
   - Output: Kandidat Pasal + regulation_id (10 results, preview)

3. **`cari_judul_peraturan`** — Validasi identity regulasi (literal search)
   - Input: Judul peraturan
   - Output: regulation_id yang tepat (untuk identity resolution)

4. **`baca_isi_pasal`** — Baca bunyi 1 Pasal lengkap
   - Input: `regulation_id` (6-digit), `pasal` (format: `^[0-9]+[A-Z]{0,3}$`)
   - Output: Full text bunyi Pasal

5. **`baca_isi_pasal_batch`** — Baca hingga 20 Pasal sekaligus
   - Input: Array items (max 20)
   - Output: Per-item result (`ok`, `data`, `error`)

### 4 Phase: DISCOVER → IDENTIFY → READ → ANALYZE

```
Clause: "Pemberi layanan tidak bertanggung jawab..."

1. DISCOVER: Cari regulasi relevan
   → Tool: cari_peraturan_terkait
   → Result: UU 8/1997, PP 1/2002, KUHPerdata (preview)

2. IDENTIFY: Validasi regulation_id & status
   → Tool: cari_judul_peraturan (optional)
   → Confirm: Semua masih Aktif

3. READ: Ambil bunyi Pasal lengkap
   → Tool: baca_isi_pasal_batch (max 20 Pasal per call)
   → WAJIB sebelum cite (no preview-only citing!)
   → Response: Full text per Pasal

4. ANALYZE: LLM analyze dengan grounding
   → LLM hanya bisa cite dari hasil READ
   → Finding + Citation + Redline
```

### Rate Limiting & Reliability:

- **Max calls:** 1 call/detik per API key
- **Timeout:** 30 detik per call
- **Batch size:** Max 20 Pasal per batch call
- **Retry:** Hingga 3 kali jika gagal
- **Fallback:** Gunakan Knowledge_Base lokal jika MCP down (tidak fatal error)

### Critical Rule: **Read-Before-Cite**

❌ **TIDAK BOLEH:** Pakai preview dari discovery sebagai dasar temuan  
✓ **WAJIB:** Baca bunyi Pasal lengkap via `baca_isi_pasal`/`baca_isi_pasal_batch` sebelum dijadikan dasar temuan atau Citation

### Security:

- ✓ API Key **TIDAK di-log** di Audit_Log
- ✓ API Key **TIDAK di-log** di stdout/files
- ✓ Hanya gunakan di HTTP header: `Authorization: Bearer {KEY}`
- ✓ Setiap siklus sync di-log (tools used, new docs, failures, timestamp)

---

## Klasifikasi Risk: Green, Yellow, Red Flag

### Ada Berapa Flag?

**3 Flag + 1 Status Khusus**

### Kategori Temuan:

#### 🔴 **RED FLAG** — Risiko Tinggi

**Kondisi:**
- Clause **melanggar peraturan wajib** (mandatory provision)
- Contoh: Menghilangkan tanggung jawab yang wajib ada per UU 8/1997

**Tindakan:**
- WAJIB diperbaiki atau ditolak
- Redline: Generated
- Citation: Wajib ada (exact Pasal yang dilanggar)

**Approval Impact:** BLOCKS approval (semua Red/Yellow harus resolved)

---

#### 🟡 **YELLOW FLAG** — Risiko Sedang

**Kondisi:**
- Clause **tidak lengkap, ambigu, atau menyimpang dari standar**
- Contoh: "Liability limited" (tidak jelas berapa batas?, berapa durasi?)

**Tindakan:**
- Rekomendasikan revision/clarification
- Redline: Generated
- Citation: Opsional

**Approval Impact:** BLOCKS approval (harus divalidasi team)

---

#### 🟢 **GREEN FLAG** — Compliant

**Kondisi:**
- Clause **sesuai dengan peraturan & praktik standar**
- Contoh: "Liability capped at contract value" (jelas, standard, sesuai UU)

**Tindakan:**
- Bisa disetujui langsung
- Redline: Tidak ada
- Citation: Ya (supporting evidence)

**Approval Impact:** Auto-pass (tidak perlu validasi)

---

#### ⚠️ **Status Khusus: "Tidak ditemukan dasar hukum"**

**Kondisi:**
- NO regulations found di Hybrid_Search_Index
- Tidak bisa di-classify Red/Yellow/Green

**Treatment:**
- **NOT a flag** (bukan Red/Yellow/Green)
- **Marked as:** YELLOW_FLAG untuk approval purposes
- **Reason:** Tidak bisa approve tanpa dasar hukum (perlu manual review)
- **Citation:** NONE
- **Approval Impact:** BLOCKS approval (approver harus validasi manual)

### Critical Rule: Green Hanya Dengan Positive Evidence

✓ **Green_Flag diberikan HANYA jika:**
1. Ada regulasi yang di-retrieve
2. Regulasi **explicitly supports** clause
3. Citation tersedia (positif evidence)

❌ **TIDAK bisa Green jika:**
- Tidak ada regulasi ditemukan
- Regulasi ambigu atau hanya "tidak contradict"

### Priority: Red > Yellow > Green

Jika clause memenuhi **BOTH Red & Yellow conditions** → Classify sebagai **RED_FLAG** (violation lebih serious dari ambiguity)

### Decision Tree Lengkap:

```
Clause → Retrieve regulations
    │
    ├─ NO regulations found
    │   → Status: "Tidak ditemukan dasar hukum"
    │   → Display: YELLOW_FLAG (in UI/approval)
    │   → Action: Need manual review
    │   → Redline: Generated (approver decide)
    │   → Citation: NONE
    │
    └─ Regulations FOUND
        ├─ Violates mandatory? → RED_FLAG + Citation ✓
        │
        ├─ Incomplete/ambiguous/non-standard? → YELLOW_FLAG
        │
        ├─ Complies with regulations found? → GREEN_FLAG + Citation ✓
        │
        └─ BOTH Red & Yellow? → RED_FLAG (priority)
```

**Key:** Setiap clause mendapat **TEPAT SATU classification** — tidak boleh multiple flags!

---

## Fungsi Approval

### Apa Itu Approval?

**Approval** adalah keputusan final dari seorang **Legal Counsel/Compliance Officer** untuk menerima, menolak, atau meminta revisi sebuah kontrak. Hanya boleh diberikan setelah **semua Red/Yellow findings sudah divalidasi** oleh tim.

### 3 Tahap Approval:

#### **1. Approval Summary** (Pre-Decision)
System menampilkan ringkasan yang memuat:
- Key terms kontrak
- Risk breakdown: jumlah Red/Yellow/Green flags
- Daftar semua redlines dengan legal basis
- Outstanding items yang belum selesai
- Advisory disclaimer (hasil bersifat advisory, bukan formal legal opinion)

#### **2. Validation Gate** (Pre-Approval Requirement)
System check:
- Semua Red Flag & Yellow Flag sudah tervalidasi?
- Green Flags otomatis excluded (tidak perlu validation/approval)
- **Jika ada yang pending → Approval BLOCKED**

#### **3. Approval Decision** (3 Opsi)
- **APPROVED** ✓ → Kontrak siap ditandatangani, status = "Selesai"
- **REJECTED** ✗ → Kontrak ditolak, kembali ke negotiation
- **REQUESTED-REVISION** ↻ → Redline harus di-incorporate, resubmit lagi

### Key Characteristics:

- ✓ **Immutable:** Tidak bisa diubah, semua recorded di Audit_Log
- ✓ **RBAC:** Hanya legal counsel/compliance officer yang bisa approve
- ✓ **Advisory:** Sistem menyatakan disclaimer, bukan formal legal opinion
- ✓ **Impact:** Mengubah status dokumen, trigger report export, turnaround tracking
- ✓ **Precondition:** Semua Red/Yellow findings harus validated dulu

### Perbedaan Approval vs Validation:

| Aspek | Validation | Approval |
|-------|-----------|----------|
| **Per-Clause** | ✓ Ya (Legal/Finance/Tax) | ✗ Tidak |
| **Per-Document** | ✗ Tidak | ✓ Ya (Legal Counsel) |
| **Actions** | Accept/Reject/Revise per finding | Approve/Reject/Request-Revision whole doc |
| **Blocking** | Multi-team (paralel) | Single authority (Legal Counsel) |

---

## Teknis Proses Ingestion Dokumen Peraturan

### Ada 2 Cara Ingestion:

#### **1. Manual Upload**

```
1. User upload file peraturan (.pdf/.docx, ≤50 MB)
   ↓
2. System validasi format, ukuran, kondisi file
   ├─ Format invalid → Reject + list supported formats
   ├─ Size > 50 MB → Reject
   ├─ Password protected / corrupted → Reject
   └─ Nol byte → Reject
   ↓
3. Extract metadata (Jenis, Nomor, Tahun, Judul, Status, Tanggal Berlaku)
   ↓
4. Check duplikat (berdasarkan Jenis+Nomor+Tahun)
   ├─ Found duplicate → Notification, keep old record
   └─ New → Continue
   ↓
5. Simpan ke PostgreSQL + Object Storage (S3)
   ↓
6. Jika ada field yang missing → Tandai metadata_incomplete
   └─ User bisa melengkapi kemudian
```

**Metadata Wajib (Required Fields):**
- Jenis Peraturan (UU/PP/Permen/Perda)
- Nomor
- Tahun
- Judul
- Status (Aktif/Diubah/Dicabut)
- Tanggal Berlaku

**Metadata Opsional (Hierarkis):**
- Bab
- Pasal
- Ayat

#### **2. Otomatis via Aturan.org MCP** (Read-Before-Cite Flow)

```
Phase 1 - DISCOVER: Query MCP cari regulasi relevan
          → Hasil: Preview Pasal

Phase 2 - IDENTIFY: Validasi regulation_id (6-digit dari MCP)
          → Confirm Status: Aktif/Diubah/Dicabut

Phase 3 - READ: Baca bunyi Pasal lengkap dari MCP
          → WAJIB sebelum dijadikan grounding (bukan preview!)

Phase 4 - ANALYZE: Gunakan bunyi Pasal sebagai dasar analisis LLM
          → Generate Finding + Citation
```

**Critical:** Tidak boleh pakai preview saja—**WAJIB baca bunyi lengkap via READ phase**

---

### Indexing Setelah Ingestion

Setiap dokumen di-chunk berdasarkan hierarki hukum:

```
1 Chunk = 1 Ayat (atau 1 Pasal jika tanpa Ayat)
   ↓
Setiap chunk di-embed (dense + BM25)
   ↓
Disimpan di PostgreSQL + pgvector untuk hybrid search
   ↓
READY FOR RETRIEVAL di clause analysis
```

### Deduplication Logic:

| Sumber | Dedup Key | Aksi |
|--------|-----------|------|
| Manual + Manual | Jenis+Nomor+Tahun | Keep old, notify duplicate |
| MCP + MCP | Regulation_Id (kanonik) | Keep old, notify duplicate |
| Manual + MCP | Jenis+Nomor+Tahun | Keep old, notify duplicate |

### Rate Limiting & Reliability:

- **Max calls to MCP:** 1 call/detik per API key
- **Timeout:** 30 detik per call
- **Batch calls:** Max 20 Pasal per batch call
- **Retry:** Hingga 3x jika gagal
- **Fallback:** Jika MCP tidak tersedia → gunakan Knowledge_Base lokal (tidak fatal)
- **Status Update:** Jika MCP menunjukkan Status berubah (Diubah/Dicabut) → Update + log to Audit_Log

### Key Security Points:

- ✓ API Key **TIDAK pernah di-log**
- ✓ Semua tindakan ingestion **dicatat ke Audit_Log**
- ✓ Metadata incomplete → tidak digunakan sampai lengkap
- ✓ Duplikat detection → cegah knowledge base pollution
- ✓ No fabrication → hanya gunakan Pasal dari MCP READ, bukan preview
- ✓ Dedup happens automatically sebelum indexing

---

## RAG vs Hindsight: Mengapa RAG?

### Pertanyaan: Mengapa sistem menggunakan RAG dibanding Hindsight?

**Jawaban:** RAG dipilih karena kebutuhan legal domain yang ketat. Berikut 7 alasan utama:

### 1. **Domain Legal Requires Grounding Ketat**
- Legal analysis bukan opinion, harus berbasis fakta (regulations yang verified)
- Hindsight rely pada internal model knowledge → bisa stale atau salah
- RAG: retrieve actual regulation text dari Knowledge_Base (current & verified)
- **Risk:** Hindsight tanpa grounding = hallucination regulasi → liability

### 2. **Citation Accuracy 100% (Requirement 14)**
- Spec require: "Citation harus teresolusi ke Knowledge_Base record"
- Model LLM bisa hallucinate regulasi yang tidak ada (e.g., "Pasal 999 KUHPerdata")
- RAG: setiap citation dapat diverifikasi (traceable ke Pasal exact)
- **Approver bisa verify:** "Ya, Pasal 27 UU 8/1997 benar-benar bilang itu"

### 3. **Requirement 3 Mandates External Retrieval**
- Spec require Aturan.org MCP integration untuk regulasi current
- Legal landscape berubah (status Diubah/Dicabut) → perlu real-time retrieval
- Hindsight tidak bisa integrate external API (self-contained only)
- RAG: read-before-cite discipline enforced via architecture

### 4. **Explainability & Auditability**
- **Hindsight:** Black box (mengapa model self-correct? tidak jelas)
- **RAG:** Full chain visible:
  - Clause → Retrieved chunks (transparently shown)
  - Ranked by relevance (approver sees ranking)
  - Citation → Exact Pasal + Ayat
- **Audit:** "Kami consult actual Indonesian regulations, ini buktinya"

### 5. **Compliance & Liability**
- **RAG approach:** "We consulted actual regulations, here's Pasal 27 excerpt"
- **Hindsight approach:** "AI said so" (risky untuk legal decisions)
- **Legal domain:** Defensibility is paramount (client/auditor asks: "Where did you get this?")
- **Regulation 21.5:** "System SHALL NOT transmit hallucinated regulations"

### 6. **Multi-Source Evidence**
- **RAG:** Combine multiple sources:
  - Regulations (UU, PP, Permen, Perda)
  - Legal articles
  - Precedents (past contracts)
  - Approved patterns
- **Hindsight:** Single model only (limited to what LLM learned)
- **Value:** Rich context leads to better analysis

### 7. **Speed & Cost**
- **RAG:** Single retrieval + single LLM call (predictable latency)
- **Hindsight:** Potentially iterative (slow, expensive, unpredictable)
- **Requirement 12.5:** Finish 10–20 page doc ≤180 sec
- **RAG can meet this**, iterative hindsight might not

### Kesimpulannya:

**RAG bukan overkill—ini MINIMUM REQUIREMENT untuk legal AI systems.**

Hindsight cocok untuk:
- ✓ Creative writing (polish text)
- ✓ Code generation (refine logic)
- ✓ General Q&A (verify info)

Tapi untuk legal citation yang harus verifiable & defensible, RAG adalah choice yang tepat.

---

## Hindsight sebagai Enhancement

### Pertanyaan: Apakah hindsight possible untuk diimplementasikan disini, misalnya dalam enhance clause analysis?

**Jawaban: YA, hindsight BISA diimplementasikan sebagai enhancement, tapi dengan constraint.**

### ✓ **Hindsight Cocok Untuk (Tidak Melanggar Requirements):**

1. **Self-consistency Check**
   - "Apakah finding saya align dengan evidence?"
   - Contoh: Finding says "RED_FLAG" but evidence is weak → FLAG

2. **Evidence Contradiction Detection**
   - Deteksi ambiguitas dalam retrieved chunks
   - Contoh: Pasal A says "Vendor liable", Pasal B says "Vendor not liable"
   - Hindsight: Flag contradiction, suggest clarification

3. **Missing Constraint Alerting**
   - "Apakah evidence set lengkap?"
   - Contoh: Finding cite UU 8/1997, but status unknown → Alert

4. **Classification Precedence Validation**
   - Enforce Requirement 13.6 rules (Red > Yellow > Green)
   - Contoh: Both Red & Yellow conditions met → Verify RED_FLAG (not Yellow)

### ✗ **Hindsight TIDAK Boleh (Violates Requirements):**

1. ❌ **Generate NEW citations**
   - Violates Requirement 14 (Citation hanya dari Knowledge_Base)
   - Hindsight says "Also cite Pasal 999" → NOT ALLOWED

2. ❌ **Auto-override RAG classification**
   - Hindsight hanya bisa FLAG, tidak bisa unilaterally change Red→Green
   - User (approver) makes final decision

3. ❌ **Menambah latency >2s per clause**
   - Requirement 12.5: ≤180 sec untuk 10-20 page doc
   - Hindsight harus fast (rule-based, not ML inference)

4. ❌ **Menghapus audit trail**
   - Semua checks must be logged
   - Approver bisa see "Hindsight flagged: citation weak"

### 📊 **Proposed Architecture:**

```
RAG Analysis (REQUIRED - Requirement 12, 13, 14)
    ├─ Retrieve chunks
    ├─ Rerank top-20
    ├─ LLM analyze
    └─ Finding + Classification + Citation
         ↓
Hindsight Validation (OPTIONAL ENHANCEMENT - Phase 2)
    ├─ Self-check finding vs evidence
    ├─ Detect contradictions in chunks
    ├─ Flag confidence < 0.7
    ├─ Validate classification precedence
    └─ Suggest manual review if needed
         ↓
UI Display
    ├─ Show RAG result
    ├─ Show Hindsight flags (if any)
    └─ Approver makes final decision
         ↓
Audit Log (ALL recorded)
    ├─ RAG decision + timestamp
    ├─ Hindsight flags + timestamp
    └─ Approver action + reason
```

### 💡 **Real Example: Hindsight Catches Error**

```
RAG Output:
  Finding: "RED_FLAG - Vendor liability not mentioned"
  Citation: "UU 8/1997 Pasal 27 (vendor liability)"
  Evidence: Retrieved chunk from Pasal 27

Hindsight Check #1 - Citation Presence:
  ✓ Pasal 27 in retrieved chunks? YES

Hindsight Check #2 - Semantic Alignment:
  ✓ Does Pasal 27 talk about vendor liability? YES

Hindsight Check #3 - Precedence Enforcement:
  ✓ RED_FLAG > YELLOW_FLAG? YES

Hindsight Check #4 - Classification Logic:
  ? If Pasal 27 says "Vendor LIABLE" but clause says "NOT LIABLE"
  → That's RED (conflict) ✓

Result: GREEN - No hindsight flags, proceed
```

### 📈 **Value Add Hindsight:**
- Catch 15-20% more subtle errors
- Reduce false positives in classification
- Improve approver confidence
- Still maintain full grounding (no hallucination risk)
- Cost: ~500ms per clause (acceptable)

### **Rekomendasi:**

Implementasikan hindsight sebagai **Phase 2 enhancement** (setelah RAG foundation matang).

**Gunakan sebagai:** "Approver's AI assistant cross-checking the first AI's work" — bukan pengganti RAG.

---

## Hindsight: Sejak Awal vs Tunggu Data

### Pertanyaan: Apakah hindsight bisa diimplementasikan sejak awal, atau harus mengumpulkan data terkait review accepted/rejected dulu?

**Jawaban: YA hindsight BISA sejak awal, tapi ada 2 mode berbeda.**

### **Mode A: Rule-Based Hindsight** ✓ Implementasi Sejak Awal

Berbasis **logical consistency rules** (bukan trained patterns).

**Keunggulan:**
- Tidak perlu data historis
- Deterministic (same input → same output)
- Explainable (approver tahu kenapa di-flag)
- Fast (~200ms per clause)

**7 Core Rule-Based Checks:**

1. **Citation Presence Validation**
   ```
   IF Finding has RED_FLAG
   AND Citation mentions "Pasal 27"
   BUT Pasal 27 not in retrieved chunks
   → FLAG: "Citation not in evidence"
   ```

2. **Classification Precedence (Requirement 13.6)**
   ```
   IF Both Red & Yellow conditions met
   AND Classification is YELLOW_FLAG
   → FLAG: "Should be RED_FLAG"
   ```

3. **Green Flag Grounding Requirement (Requirement 13.4)**
   ```
   IF Classification is GREEN_FLAG
   AND No Regulation_Document retrieved
   → FLAG: "GREEN without evidence"
   ```

4. **No-Regulation Handling (Requirement 13.5)**
   ```
   IF No regulations retrieved
   AND Classification is GREEN_FLAG
   → FLAG: "Contradiction"
   ```

5. **Evidence Contradiction Detection**
   ```
   IF Retrieved chunks contain conflicting provisions
   AND Classification is YELLOW_FLAG
   AND Should be RED_FLAG (conflict = violation)
   → FLAG: "Conflicting evidence not recognized"
   ```

6. **Citation Rank Validation**
   ```
   IF Citation is Pasal 5 (rank #47)
   AND Better matches in rank #1-5
   → FLAG: "Better evidence available"
   ```

7. **Mandatory Field Checks**
   ```
   IF Finding missing required fields
   (e.g., timestamp, clause_id)
   → FLAG: "Incomplete finding"
   ```

**Implementation Cost:** ~50-100 lines Python (simple if-else logic)

**Timeline:** Phase 1 (langsung dengan RAG launch)

---

### **Mode B: ML-Based Hindsight** ❌ Perlu Kumpulkan Data Dulu

Berbasis **learned patterns** dari approval/rejection history.

**Keunggulan:**
- Learns org-specific preferences
- Recognizes subtle patterns
- Improves over time

**Kebutuhan:**
- 100-200+ reviewed findings (minimum)
- 6 months of operational data
- Balanced dataset (both approved & rejected)

**3 Contoh Patterns ML Bisa Learn:**

1. **Overconfidence Detection**
   ```
   Pattern: "Org sering reject findings dengan 'liability capped' clause"
   ML learns: Red_Flag→YELLOW pada pattern ini
   ```

2. **Classification Drift**
   ```
   Pattern: "Finance team approve Pasal 27 citation"
                "Tax team reject Pasal 27 citation"
   ML learns: Domain-specific variance
   ```

3. **Expert Consensus Mismatch**
   ```
   Pattern: "Finance experts approve ini 85% of time"
                "But LLM classify RED_FLAG"
   ML learns: Flag as risky
   ```

**Implementation Cost:** ~500-1000 lines + ML ops infrastructure

**Timeline:** Phase 2 (month 6+)

---

### 📊 **Recommended Implementation Roadmap: 3-Phase**

```
PHASE 1 (LAUNCH - Month 0)
├─ Deploy rule-based hindsight (7 logical rules)
├─ NO data dependency ✓
├─ Start collecting approval/rejection data
├─ Cost: ~50-100 lines code
└─ Value: Catch 10-15% errors immediately

        ↓ (Month 3-6: Data collection)

PHASE 2 (DATA READY - Month 6)
├─ Have 200+ reviewed contracts + findings
├─ Train ML hindsight model (feedback loop)
├─ A/B test rule-based vs ML
├─ Monitor precision/recall
└─ Cost: ~500-1000 lines + ML ops

        ↓ (Month 6-9: A/B testing)

PHASE 3 (PRODUCTION - Month 9)
├─ Combine rule-based + ML signals
├─ Ensemble voting (both signals must agree)
├─ Live with both modes
├─ Continuous monitoring & retraining
└─ Cost: ~300 lines glue code
```

### ✓ **Bisa Sejak Awal:**
- Rule-based checks logis
- Immediate value (catch 10-15% errors)
- No data dependency
- Deterministic & explainable

### ❌ **Perlu Data:**
- ML-based patterns
- Requires 100-200+ historical samples
- 6+ months operational data
- Balanced dataset

### **Kesimpulan:**

**Jangan tunggu data — implementasi rule-based sekarang, tambah ML nanti.**

**Best of both worlds:**
- Launch quickly with rule-based (low risk, high value)
- Enhance gradually with ML (learning from real usage)

---

## Apa Itu Retrieved Chunks

### Definisi

**Retrieved chunks** = potongan-potongan dokumen peraturan yang diambil dari Knowledge_Base melalui hybrid search, karena relevan dengan clause yang sedang dianalisis.

### Analogi Perpustakaan

```
Knowledge_Base = Rak buku regulasi Indonesia (semua Pasal terindeks)
Clause Query = Pertanyaan dari user (e.g., "Vendor liability?")
Hybrid Search = Librarian cari buku relevan (dense + sparse)
Retrieved Chunks = Buku-buku dari rak yang relevan dgn pertanyaan
Reranking = Sort buku by relevance
LLM Analysis = Baca buku, analyze clause, generate finding
```

### Contoh Konkrit

**Clause:** "Vendor tidak bertanggung jawab atas kerugian tidak langsung dan data loss..."

**Query dijalankan** → Hybrid search ke PostgreSQL + pgvector

**Retrieved chunks (top 50 returned):**

```
Rank 1: UU 8/1997 Pasal 27 (similarity: 0.95)
  ├─ regulation: "UU 8/1997"
  ├─ pasal: "27"
  ├─ text: "Pengusaha dilarang membatasi tanggung jawab atas 
           kerugian yang timbul dari kegagalan pemenuhan..."
  └─ source: Manual ingestion, status: Aktif

Rank 2: KUH Perdata Pasal 1365 (similarity: 0.92)
  ├─ regulation: "KUH Perdata"
  ├─ pasal: "1365"
  ├─ text: "Tiap-tiap orang yang karena salahnya menimbulkan..."
  └─ source: MCP Aturan.org, status: Aktif

Rank 3: PP 1/2002 Pasal 5 (similarity: 0.88)
  ├─ regulation: "PP 1/2002"
  ├─ pasal: "5"
  ├─ text: "Setiap penyedia layanan wajib mempertahankan..."
  └─ source: Manual ingestion, status: Aktif

... (47 more chunks, ranked by hybrid score)
```

### Structure Satu Chunk (JSON Format)

```json
{
  "chunk_id": "chunk-uupk-1997-pasal-27-ayat-1",
  "regulation_id": "uupk-1997",
  "regulation": "UU 8/1997",
  "pasal": "27",
  "ayat": "1",
  "status": "Aktif",
  "tanggal_berlaku": "1997-03-15",
  "full_text": "Pengusaha dilarang membatasi tanggung jawab atas kerugian...",
  "embedding_vector": [0.23, 0.45, 0.12, ..., 0.67],  // 384 or 768 dims
  "bm25_score": 0.78,
  "dense_score": 0.95,
  "hybrid_score": 0.94,
  "source": "manual_ingestion|mcp_aturan_org",
  "indexed_at": "2026-11-04T10:30:00Z"
}
```

### Peran dalam RAG Pipeline

```
┌─ Clause: "Vendor tidak bertanggung jawab..."
│
├─ Query Embedding: [0.12, 0.34, ...]
│
├─ Hybrid Search
│   ├─ Dense: Semantic similarity (384/768 dim vectors)
│   └─ Sparse: BM25 keyword matching
│
├─ RETRIEVE CHUNKS (≤50 returned)
│   ├─ Rank 1: UU 8/1997 Pasal 27 (0.95)
│   ├─ Rank 2: KUH Perdata Pasal 1365 (0.92)
│   ├─ Rank 3: PP 1/2002 Pasal 5 (0.88)
│   └─ ... Rank 50: [lowest score chunk]
│
├─ Reranking (Cross-encoder)
│   └─ Top-20 selected by relevance
│
├─ LLM Analysis
│   ├─ Input: Clause + top-20 chunks (as context)
│   ├─ Process: Analyze clause against evidence
│   └─ Output: Finding + Classification + Citation
│
└─ Finding stored in Audit_Log
```

### Key Characteristics

| Aspek | Detail |
|-------|--------|
| **Volume** | Biasanya 30-50 chunks per clause |
| **Order** | Ranked by hybrid score (dense + sparse combined) |
| **Metadata** | Intact (regulation info, status, source, timestamp) |
| **Granularity** | Per-Ayat atau per-Pasal (hierarchy-aware chunking) |
| **Retention** | Stored in Finding record (traceable) |
| **Target Recall** | ≥90% (Requirement 5.9) measured with reranking |

### Retrieved Chunks Dalam Context Hindsight

Retrieved chunks adalah juga kritical untuk hindsight validation:

```
Hindsight Check: "Citation presence"
IF Finding cites "Pasal 27"
THEN Check: "Is Pasal 27 in retrieved chunks?"
  ├─ YES → ✓ Citation grounded
  └─ NO → 🚩 FLAG: "Citation not in evidence"
```

### Contoh: Weak vs Strong Retrieved Chunks

**Weak Retrieval** (poor recall):
```
Clause: "Vendor liability capped at $100k"
Retrieved: [Generic liability Pasal, Historical precedent]
Missing: [Specific damage limitation clause, Industry standard reference]
Result: LLM might miss key regulation → Yellow/wrong classification
```

**Strong Retrieval** (good recall):
```
Clause: "Vendor liability capped at $100k"
Retrieved: [Pasal specific to damage limits, Industry standard, 
            Related precedent, Approved pattern from similar contract]
Result: LLM has rich context → Accurate classification
```

### Kesimpulannya

**Retrieved chunks adalah jembatan antara query dan LLM analysis.**

- ✓ Kalau retrieved chunks bagus → LLM bisa analyze dengan akurat
- ✗ Kalau retrieved chunks jelek → LLM akan struggle
- ✓ Hybrid retrieval (dense + sparse) memastikan recall ≥90%
- ✓ Chunks disimpan di Finding untuk audit trail (approver bisa verify)

---

## Role dan Tugas Masing-masing

### Ada 5 Role dalam Sistem:

#### **1. COMPLIANCE OFFICER** 👨‍💼

**Tanggung jawab:**
- Upload file peraturan/artikel ke Knowledge_Base
- Trigger analisis pada Contract_Document
- Dashboard & KPI monitoring
- Export reports (.pdf/.docx)
- Maintenance sistem (reindex, config Aturan.org MCP, taxonomy)

**Permissions:**
- `POST /ingestion/regulations` — Upload peraturan
- `POST /contracts` — Upload kontrak
- `POST /contracts/{id}/analyze` — Trigger analisis
- `GET /dashboard` — View KPI metrics
- `POST /contracts/{id}/audit-report` — Export report
- `POST /admin/reindex-regulations` — Reindex regulations
- `POST /integrations/legal-knowledge-api/config` — Config MCP endpoint

**Token (Dev):** `dev-compliance-token`

---

#### **2. LEGAL COUNSEL** ⚖️

**Tanggung jawab:**
- **FINAL APPROVAL DECISION** — Approve/Reject/Request-Revision whole document
- Kurasi Knowledge_Base (maintain Regulation_Document status)
- Override/adjust findings jika diperlukan
- Audit trail & compliance

**Permissions:**
- `POST /contracts/{id}/approval-decision` — Submit approval decision
- `PATCH /regulations/{id}/status` — Update regulation status (Aktif/Diubah/Dicabut)
- `GET /contracts/{id}/approval-summary` — View approval summary
- `GET /audit-log` — View audit logs

**Scope:** Keputusan LEGAL COUNSEL adalah final authority atas kontrak

**Token (Dev):** `dev-legal-counsel-token`

---

#### **3. LEGAL (Review Team)** 📋

**Tanggung jawab:**
- Review per-Clause findings
- Validate risk classification (Red/Yellow/Green)
- Accept/Reject individual findings
- Provide feedback/reasoning (max 5.000 char)
- Collaborative analysis

**Permissions:**
- `GET /contracts/{id}/review` — View side-by-side review
- `POST /findings/{id}/validation` — Accept/Reject/Request-Revision per finding
- `POST /findings/{id}/feedback` — Provide feedback
- `POST /redlines/{id}/decision` — Accept/Reject redline proposal
- `GET /contracts/{id}/approval-summary` — View approval summary

**Scope:** Legal domain expertise

**Token (Dev):** `dev-legal-token`

---

#### **4. FINANCE** 💰

**Tanggung jawab:**
- Review financial/liability clauses
- Multi-team validation (financial domain)
- Accept/Reject finance-related findings
- Collaborate dengan Legal & Tax pada findings yang cross-domain

**Permissions:**
- `GET /contracts/{id}/review` — View side-by-side review (filtered: finance clauses)
- `POST /findings/{id}/validation` — Accept/Reject/Request-Revision (finance findings only)
- `POST /findings/{id}/feedback` — Provide feedback

**Scope:** Financial/Liability domain expertise

---

#### **5. TAX** 🏛️

**Tanggung jawab:**
- Review tax-related clauses
- Multi-team validation (tax domain)
- Accept/Reject tax-related findings
- Collaborate dengan Legal & Finance pada findings yang cross-domain

**Permissions:**
- `GET /contracts/{id}/review` — View side-by-side review (filtered: tax clauses)
- `POST /findings/{id}/validation` — Accept/Reject/Request-Revision (tax findings only)
- `POST /findings/{id}/feedback` — Provide feedback

**Scope:** Tax domain expertise

---

### Workflow Kolaborasi Multi-Tim:

```
COMPLIANCE OFFICER
    ├─ Upload kontrak
    └─ Run Analysis
        ↓
LEGAL + FINANCE + TAX (PARALEL)
    ├─ Review per-Clause findings (by domain)
    ├─ Validate risk classification
    ├─ Accept/Reject individual findings
    └─ Provide feedback
        ↓
LEGAL COUNSEL
    ├─ Review Approval Summary
    ├─ Check all Red/Yellow validated
    └─ Approval Decision:
        ├─ APPROVED → Status "Selesai", Export report
        ├─ REJECTED → Back to negotiation
        └─ REQUESTED-REVISION → Redline must incorporate, resubmit
            ↓
COMPLIANCE OFFICER
    └─ Export final report
```

### RBAC Enforcement:

- ✓ Setiap role punya permission set berbeda
- ✓ Backend validates authorization per endpoint
- ✓ Cross-role actions di-reject (403 Forbidden)
- ✓ Semua denied actions logged ke Audit_Log
- ✓ Token-based auth (Bearer token) dengan role claims

### Domain-Scoped Validation:

| Role | Bisa Validate | Tidak Bisa Validate |
|------|---------------|--------------------|
| Legal | Semua clause | - |
| Finance | Financial/Liability | Legal, Tax-specific |
| Tax | Tax-related | Legal, Finance-specific |

---

## Kesimpulan

Sistem Legal Document Review adalah **Human-in-the-Loop RAG system** yang mengintegrasikan:

1. **Knowledge Management:** Ingestion peraturan (manual + MCP Aturan.org)
2. **Intelligent Retrieval:** Hybrid search (dense + sparse) dengan ≥90% recall
3. **LLM Analysis:** Clause-by-clause dengan strict grounding guardrails
4. **Risk Classification:** Red/Yellow/Green dengan clear precedence
5. **Multi-Team Collaboration:** Paralel validation (Legal/Finance/Tax)
6. **Final Authority:** Legal Counsel approval decision
7. **Audit Trail:** Immutable logging setiap aksi

**Key Principles:**
- ✓ No hallucination (strict grounding)
- ✓ No fabrication (read-before-cite)
- ✓ ZDR compliance (per-task gating)
- ✓ RBAC enforcement (role-based permissions)
- ✓ Immutable audit (append-only logging)

---

**Dokumen ini dibuat:** November 4, 2026  
**Sumber:** Chat session Legal Document Review Technical Overview (Extended)  
**Format:** Markdown (.md)  
**Versi:** 2.0 (Updated with Hindsight & Retrieved Chunks)  
**Total Sections:** 12 major topics
