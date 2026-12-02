# System Requirements Specification (SRS)
## AI-Powered Legal Document Review & Compliance Checker

---

### 1. Pendahuluan & Tujuan
* **1.1 Purpose:** Dokumen ini mendeskripsikan kebutuhan fungsional dan non-fungsional untuk membangun sistem *AI Legal Document Review*. Sistem ini bertujuan untuk mengotomatisasi analisis kepatuhan (*compliance check*) dokumen kontrak terhadap basis pengetahuan (*knowledge base*) yang terdiri dari sekumpulan Peraturan Perundang-undangan Indonesia serta artikel/analisis hukum (seperti dari Hukumonline).
* **1.2 Target Users:** Corporate Legal Team, Compliance Officer, Legal Counsel, dan Business/Procurement Unit.
* **1.3 High-Level Scope:** 
  * Manajemen Knowledge Base Hukum & Peraturan.
  * Ingestion & Parsing Dokumen Kontrak (PDF/DOCX).
  * Mesin Analisis Kepatuhan berbasis RAG (Retrieval-Augmented Generation) & Hybrid Search.
  * Generasi Laporan Evaluasi, *Redlining*, Matriks Risiko, dan Sitasi Regulasi.

---

### 2. Kebutuhan Fungsional (Functional Requirements)

#### 2.1 Knowledge Base & Data Ingestion Engine
* **FR-KB-01 (Regulatory & Legal Ingestion):**
  * Sistem dapat melakukan *ingestion* (unggah manual atau *automated crawler/scrapper*) dokumen peraturan (UU, PP, Permen, Perda) dan artikel/analisis hukum dari website referensi.
* **FR-KB-02 (Metadata & Version Control):**
  * Setiap dokumen peraturan wajib memiliki metadata terstruktur: *Jenis Peraturan, Nomor, Tahun, Judul, Bab, Pasal, Ayat, Status (Aktif / Diubah / Dicabut), dan Tanggal Berlaku*.
* **FR-KB-03 (Hybrid Indexing & Chunking):**
  * Sistem harus melakukan *chunking* berbasis struktur hierarki pasal/ayat (bukan *fixed-size token chunking* sembarangan).
  * Sistem harus mengindeks data menggunakan *Hybrid Search Index* (Vector Search / Dense Embeddings + BM25 / Sparse Keyword Search).

#### 2.2 Preprocessing & Parsing Dokumen Kontrak
* **FR-CT-01 (Document Upload & Parsing):**
  * Sistem mendukung pengunggahan file kontrak berformat `.docx` dan `.pdf` (termasuk *scanned PDF* via OCR).
* **FR-CT-02 (Layout-Aware Parsing & Clause Segmentation):**
  * Sistem harus mempertahankan struktur hierarki dokumen (Judul, Pasal, Poin A/B/C, Tabel).
  * Sistem secara otomatis mengklasifikasikan dan memecah dokumen kontrak ke dalam segmen klausul (misal: *Klausul Kerahasiaan, Pembatasan Tanggung Jawab, Hak & Kewajiban, Pemutusan Kontrak, Penyelesaian Sengketa*).

#### 2.3 Analysis & Compliance Engine (RAG)
* **FR-AN-01 (Clause-by-Clause Evaluation):**
  * Sistem menganalisis setiap klausul secara individual dan membandingkannya dengan regulasi relevan yang diambil melalui *Reranking Engine*.
* **FR-AN-02 (Compliance & Risk Classification):**
  * Sistem mengategorikan temuan analisis ke dalam kriteria risiko:
    * **Red Flag (High Risk/Violation):** Klausul yang secara eksplisit melanggar regulasi/UU.
    * **Yellow Flag (Medium Risk/Ambiguity):** Klausul yang berpotensi memicu sengketa, tidak standar, atau berisiko tinggi bagi perusahaan.
    * **Green Flag (Compliant):** Klausul yang sudah sesuai dengan regulasi dan praktik standar.
* **FR-AN-03 (Citation & Grounding Guardrails):**
  * Setiap temuan atau catatan hukum wajib menyertakan **sitasi eksak** (misal: *Pasal 1338 KUHPerdata*, *UU No. 11 Tahun 2008 Pasal 18*).
  * Jika tidak ada regulasi relevan di Knowledge Base, sistem tidak boleh berhalusinasi dan harus menyatakan bahwa tidak ditemukan dasar hukum terkait.
* **FR-AN-04 (Proposed Redline & Revision):**
  * Sistem wajib memberikan rekomendasi perubahan frasa (*suggested redline/amendment*) untuk klausul yang bermasalah.

#### 2.4 User Interface & Reporting
* **FR-UI-01 (Dashboard Analysis & Side-by-Side View):**
  * Antarmuka menampilkan dokumen asli bersandingan dengan hasil analisis per klausul (*side-by-side layout*).
* **FR-UI-02 (Exportable Audit Report):**
  * Sistem dapat mengekspor hasil review ke dalam format `.pdf` atau `.docx` yang dilengkapi dengan Matriks Risiko, Ringkasan Eksekutif, *Redline*, dan Daftar Referensi Hukum.

---

### 3. Kebutuhan Non-Fungsional (Non-Functional Requirements)

* **NFR-SEC-01 (Data Privacy & Confidentiality):**
  * Dokumen kontrak bersifat rahasia. Menggunakan LLM API enterprise dengan kebijakan *Zero-Data Retention* (data tidak digunakan untuk pelatihan model) atau opsi deployment *Self-Hosted / Private Cloud*.
* **NFR-PERF-01 (Processing Latency):**
  * Proses analisis penuh untuk dokumen kontrak standar (10–20 halaman) diselesaikan dalam waktu kurang dari **2–3 menit**.
* **NFR-ACC-01 (Accuracy & Factuality):**
  * Tingkat akurasi pemanggilan pasal (*retrieval recall*) minimum 90% melalui kombinasi *Hybrid Search* dan *Cross-Encoder Reranking*.
* **NFR-AUD-01 (Audit Trail):**
  * Seluruh riwayat pengunggahan, analisis, dan modifikasi hasil oleh pengguna harus tercatat dalam log audit.

---

### 4. Usulan Tech Stack & Arsitektur Sistem

```
┌────────────────────────────────────────────────────────────────────────┐
│                              FRONTEND                                  │
│                 Web Dashboard (React / Next.js)                        │
└──────────────────────────────────┬─────────────────────────────────────┘
                                   │
                                   ▼
┌────────────────────────────────────────────────────────────────────────┐
│                           BACKEND & API                                │
│                     Python (FastAPI) / Node.js                         │
└──────────────┬───────────────────┬───────────────────┬─────────────────┘
               │                   │                   │
               ▼                   ▼                   ▼
┌──────────────────────┐ ┌──────────────────┐ ┌──────────────────────────┐
│   Parsing & Layout   │ │ Vector & Hybrid  │ │  LLM & Guardrails Engine │
│ (LlamaParse/Docling) │ │      Search      │ │ (Claude 3.5 / Gemini /   │
└──────────────────────┘ │(Qdrant/pgvector) │ │   NeMo Guardrails)       │
                         └──────────────────┘ └──────────────────────────┘
```

---

### 5. Asumsi & Batasan System (Constraints)
1. **Human-in-the-Loop (HITL):** Output AI berfungsi sebagai **asisten/drafting tool** dan tidak menggantikan keputusan legal formal dari tim hukum perusahaan.
2. **Cakupan Yurisdiksi:** Model RAG difokuskan pada hukum dan peraturan yang berlaku di yurisdiksi Indonesia.