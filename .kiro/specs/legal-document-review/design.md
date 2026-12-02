# Design Document

> Dokumen Desain Teknis (Design)

## Overview
<!-- Ikhtisar -->

Dokumen ini menjabarkan desain teknis untuk **AI-Powered Legal Document Review & Compliance Checker**, sebuah sistem Human-in-the-Loop untuk yurisdiksi Indonesia yang mengotomatiskan analisis kepatuhan Contract_Document terhadap Knowledge_Base peraturan perundang-undangan dan artikel hukum. Sistem menerima ingestion peraturan (manual maupun melalui Legal_Knowledge_API), melakukan indexing yang sadar hierarki, mem-parsing kontrak, mengevaluasi klausa demi klausa menggunakan Retrieval-Augmented Generation (RAG) dengan hybrid search dan reranking, mengklasifikasikan risiko, mengusulkan Redline, dan menghasilkan Audit_Report yang dapat diekspor.

Desain mengikuti prinsip-prinsip inti berikut agar selaras dengan requirements:

- **Grounding ketat (Kebutuhan 14, 23):** Analysis_Engine hanya boleh menghasilkan Citation yang teresolusi ke Regulation_Document atau Legal_Article yang benar-benar ada dalam Knowledge_Base; hukum yang direkayasa (hallucinated) harus di-suppress. Grounding dibatasi pada yurisdiksi Indonesia.
- **Approved_Document sebagai referensi pendukung (Kebutuhan 4):** pola yang telah disetujui tidak pernah menjadi dasar utama penilaian risiko maupun sumber Citation hukum.
- **Human-in-the-Loop (Kebutuhan 18, 23):** sistem bersifat advisory; transisi status validasi selalu dipicu tindakan User.
- **Kerahasiaan dan auditabilitas (Kebutuhan 21, 22):** System hanya memakai Vertex AI (on-cloud) untuk LLM dan embedding; Zero-Data Retention (ZDR) ditegakkan sebelum transmisi; Audit_Log bersifat append-only dengan retensi minimal 2555 hari.
- **Green berarti terverifikasi (Kebutuhan 13):** Green_Flag hanya bila ada Citation terverifikasi yang dipatuhi klausa; tanpa Citation hasilnya Yellow_Flag. Red_Flag tanpa Citation terverifikasi diturunkan menjadi Yellow_Flag.
- **Keberlakuan hukum (Kebutuhan 2, 3, 12, 13):** bukti hanya dari peraturan yang berlaku (Dicabut dibuang, Diubah ditandai, status per Pasal disegarkan berkala), Perda hanya dari wilayah domisili para pihak, dan judge memilih norma tertinggi dan terbaru.
- **Integrasi MCP, bukan crawling (Kebutuhan 3):** pemutakhiran pengetahuan hukum dilakukan melalui pemanggilan Legal_Knowledge_API yang dilayani Aturan.org MCP (lima MCP_Tool atas Streamable HTTP, autentikasi API Key Bearer) dengan disiplin read-before-cite dan no-fabrication Regulation_Id, bukan web scraping.

### Tech Stack

Stack yang berjalan saat ini (disinkronkan November 2026):

- **Satu penyedia model: Vertex AI** untuk LLM, embedding, dan parsing multimodal. DeepSeek, Gemini API (AI Studio), Ollama, `DeploymentMode` (on-prem), `ModelProvider`, dan setelan pemilih penyedia (`LLM_LLM_PROVIDER`, `LLM_EMBEDDING_PROVIDER`, `LLM_CLOUD_PROVIDER`) telah dihapus; getter penyedia (`get_risk_judgment_provider`, `get_amendment_provider`, `get_embedding_provider`) selalu mengembalikan implementasi Vertex AI.
- **Vertex AI** dipanggil melalui REST dengan `google-auth` (bukan SDK aiplatform), memakai Application Default Credentials / service account (`GOOGLE_APPLICATION_CREDENTIALS`). Model `gemini-3.5-flash-lite` pada location `global`; embedding `gemini-embedding-001` berdimensi 768. Mode thinking dapat diatur (`LLM_CLOUD_THINKING_ENABLED`, `_BUDGET`, `_LEVEL`; budget dan level saling eksklusif; model 3.5-flash-lite mengabaikan budget sehingga memakai level). Thinking nonaktif dikirim eksplisit (level MINIMAL atau budget 0).
- **Legal_Knowledge_API** hanya Aturan.org MCP.
- Guard ZDR (`LLM_ZERO_DATA_RETENTION_CONFIRMED`): tanpa konfirmasi, transmisi konten Contract_Document diblokir (Kebutuhan 21).

| Lapisan | Pilihan | Catatan |
|---|---|---|
| Frontend | Vue 3 + Vite + TypeScript, PrimeVue 4 (tema hijau botol gelap), Chart.js, vue-router | Satu aplikasi di `frontend/` (port dev 3100). Semua tanggal ditampilkan UTC+7 (`src/utils/timezone.ts`). |
| Backend / API | Python + FastAPI, SQLAlchemy, Alembic | Dijalankan dengan Python venv backend (`.venv`). Timestamp disimpan UTC; helper tampilan WIB di `app/timezone.py`. |
| Parsing | Teks lokal dari .docx (python-docx); parser multimodal Vertex AI opsional (`multimodal_parser_enabled`, default nonaktif) | Upload kontrak hanya .docx. Jalur .pdf/OCR ditangguhkan. |
| Vector & Hybrid Search | PostgreSQL + pgvector (dense) + `tsvector`/BM25 (sparse) | Satu basis data (container Docker `pgvector-db` di development). |
| Reranking | Antarmuka cross-encoder; penyedia live belum tersambung | Fallback: urutan combined score hybrid, 10 teratas (`RERANK_TOP_N`) menjadi bukti untuk judge. |
| LLM & Guardrails | Vertex AI, dengan guardrail grounding berbasis aturan | Prompt judge (`gemini_connector._JUDGE_INSTRUCTIONS`) dipakai `vertex_connector`. |
| Penyimpanan relasional | PostgreSQL | Metadata, Finding, Audit_Log (append-only), cache MCP, Token_Usage. |
| Object storage | Filesystem lokal (`var/object_storage`) dengan antarmuka `ObjectStorage` | File asli Contract_Document dan peraturan; dapat diganti S3-compatible. |

Embeddings disimpan di **pgvector** pada basis data yang sama dengan metadata relasional, Finding, dan Audit_Log. Full-text search/BM25 PostgreSQL (`tsvector`) menyediakan komponen sparse untuk hybrid search.

## Architecture
<!-- Arsitektur -->

Sistem menggunakan arsitektur berlapis (layered) dengan pemisahan tegas antara lapisan presentasi, API/orkestrasi, domain layanan, dan penyimpanan. Dua alur utama adalah (1) **alur pengetahuan** (ingestion + indexing peraturan/artikel, baik manual maupun via Legal_Knowledge_API) dan (2) **alur review** (upload kontrak → parsing → analisis klausa demi klausa → klasifikasi risiko → redline → review → ekspor).

```mermaid
graph TB
    subgraph Client["Frontend (Vue 3 + PrimeVue)"]
        UI_Dash["Dashboard & Review Side-by-Side"]
        UI_Upload["Upload & Konfigurasi"]
        UI_Report["Approval Summary & Export"]
    end

    subgraph API["Backend / API (FastAPI)"]
        Gateway["API Gateway + Auth & RBAC"]
        Orchestrator["Orkestrator Review"]
    end

    subgraph Knowledge["Alur Pengetahuan"]
        Ingestion["Ingestion_Engine"]
        LKAPI["Legal_Knowledge_API — Aturan.org MCP client"]
        Indexer["Indexer (hierarchy-aware chunking)"]
    end

    subgraph Review["Alur Review Kontrak"]
        Parser["Contract_Parser (layout-aware + OCR + segmentasi + klasifikasi)"]
        Analysis["Analysis_Engine (clause-by-clause RAG)"]
        Rerank["Reranking_Engine (cross-encoder)"]
        Guard["Citation/Grounding Guardrails + LLM"]
        Redline["Redline Generator"]
        Compare["Document Comparison"]
        Juris["Jurisdiction (domisili para pihak)"]
        Revised["Revised Document (docx track changes)"]
    end

    subgraph Stores["Penyimpanan Data"]
        HSI["Hybrid_Search_Index (PostgreSQL + pgvector: dense + full-text/BM25)"]
        RDB["(PostgreSQL: metadata, Finding, Audit_Log, pgvector)"]
        OBJ["(Object Storage: file asli & laporan)"]
    end

    LegalExt["Aturan.org MCP (https://mcp.aturan.org/mcp, Streamable HTTP, API Key)"]
    LLMExt["LLM/Embedding: Vertex AI (on-cloud, ZDR)"]

    UI_Dash --> Gateway
    UI_Upload --> Gateway
    UI_Report --> Gateway
    Gateway --> Orchestrator

    Orchestrator --> Ingestion
    Orchestrator --> Parser
    Orchestrator --> Analysis
    Orchestrator --> Compare

    Ingestion --> Indexer
    LKAPI <--> LegalExt
    LKAPI --> Ingestion
    Indexer --> HSI
    Ingestion --> RDB
    Ingestion --> OBJ

    Parser --> OBJ
    Parser --> RDB
    Analysis --> HSI
    Analysis --> Rerank
    Analysis --> Guard
    Analysis --> LKAPI
    Guard <--> LLMExt
    Analysis --> Redline
    Analysis --> Juris
    Juris <--> LLMExt
    Analysis --> RDB
    Revised --> RDB
    Revised --> OBJ
    Orchestrator --> Revised
    Compare --> RDB

    Gateway --> RDB
    Orchestrator --> RDB
```

### Alur Data Utama

**Alur A — Ingestion & Indexing Pengetahuan (Kebutuhan 1, 2, 3, 5):**
1. File peraturan/artikel diunggah (manual) atau diperoleh via Legal_Knowledge_API (Aturan.org MCP: discover → identify → read Pasal).
2. Ingestion_Engine memvalidasi format, mengekstrak metadata hukum, dan mendeteksi duplikat (Jenis+Nomor+Tahun atau identifier kanonik).
3. Rekaman tersimpan ke Knowledge_Base (PostgreSQL + object storage).
4. Indexer melakukan hierarchy-aware chunking (per Pasal/Ayat), membuat dense embedding + BM25, dan menulis ke Hybrid_Search_Index.

**Alur B — Review Kontrak (Kebutuhan 8, 9, 12, 13, 14, 15):**
1. Contract_Document (.docx) diunggah, diparsing, lalu disegmentasi menjadi Clause terklasifikasi.
2. Analisis dimulai: mode ditentukan otomatis (retry_failed bila ada Clause tanpa Finding / Finding error; full_rerun bila semua sudah berhasil, dengan pembersihan Finding/Citation/Redline). Domisili_Para_Pihak diekstraksi sekali per analisis dengan satu pemanggilan LLM.
3. Untuk tiap Clause yang dievaluasi: grounding Aturan.org MCP (discovery pass klausa + pass regional; kandidat Perda luar wilayah dan Jenis_Tidak_Didukung dilewati sebelum dibaca; cache discovery & read; refresh status Pasal yang sudah basi) → Pasal yang dibaca disimpan dan di-index → retrieval hybrid dari Knowledge_Base (≤50) → identitas peraturan dilampirkan pada tiap chunk, chunk Dicabut dan Perda luar domisili dibuang → rerank (fallback combined score, 10 teratas).
4. Judge LLM (dengan konteks kontrak + domisili, aturan anti-kebocoran, hierarki norma, lex posterior, pemilihan sitasi) menghasilkan penilaian; `classify()` menerapkan precedence; guardrail meresolusi provisi ke Knowledge_Base (normalisasi Nomor/Ayat/Jenis), men-suppress yang tak teresolusi, menurunkan Red tanpa Citation dan Green tanpa Citation menjadi Yellow, dan menyimpan Citation unik.
5. Redline dibuat untuk Red_Flag/Yellow_Flag (kegagalan Redline tidak membatalkan Finding).
6. Hasil ditampilkan side-by-side; User memvalidasi; Approval Summary, Audit_Report, dan Revised_Document dapat dihasilkan.

Setiap tindakan material pada kedua alur menulis entri append-only ke Audit_Log (Kebutuhan 22).

## Components and Interfaces
<!-- Komponen dan Antarmuka -->

Bagian ini menguraikan tanggung jawab tiap komponen, antarmuka/endpoint utama, serta input/output. Endpoint ditulis sebagai kontrak logis REST; detail path dapat disesuaikan saat implementasi.

### 1. Auth & RBAC (Kebutuhan 4, 6, 7, 18, 21)

**Tanggung jawab:** Autentikasi User dan penegakan otorisasi berbasis peran (Legal, Finance, Tax, serta peran operasional seperti Legal Officer/Legal Counsel). Menegakkan bahwa akses Contract_Document, Precedent internal, dan repositori hanya untuk User terautentikasi/berwenang.

**Antarmuka:**
- Middleware otorisasi yang membungkus seluruh endpoint domain.
- `authorize(user, action, resource) -> Decision{allow|deny, reason}`.

**Input/Output:** Input kredensial/konteks permintaan; output keputusan izin. Penolakan mengembalikan error "otorisasi tidak mencukupi" / "autentikasi diperlukan" tanpa mengungkap konten (Kebutuhan 6.7, 7.6, 18.7, 21.5).

### 2. Ingestion_Engine (Kebutuhan 1, 2)

**Tanggung jawab:** Mengimpor Regulation_Document dan Legal_Article (manual), memvalidasi format & ukuran (≤50 MB), mengekstrak metadata hukum, menandai rekaman tidak lengkap, dan mendeteksi duplikat.

**Antarmuka:**
- `POST /ingestion/regulations` — unggah file peraturan → `{regulation_id, status, missing_fields[]}`.
- `POST /ingestion/articles` — unggah artikel hukum → `{article_id, status, missing_fields[]}`.
- `PATCH /regulations/{id}/status` — ubah Status (mencatat ke Audit_Log; Kebutuhan 2.4).
- `GET /ingestion/regulations-list`, `GET /ingestion/articles-list` — daftar Knowledge_Base (sumber, file_ref/URL Aturan.org) untuk halaman Knowledge (Kebutuhan 1.6).
- `GET /ingestion/regulations/{id}/file`, `GET /ingestion/articles/{id}/file` — unduh file asli; `DELETE /ingestion/regulations/{id}`, `DELETE /ingestion/articles/{id}` — hapus rekaman + chunk (Kebutuhan 1.6).
- `POST /admin/reindex-regulations` — re-index rekaman yang belum punya chunk (operasional).

**Format & Jenis:** file .pdf/.docx/.txt/.html; Jenis {UU, Perppu, PP, Perpres, Keppres, Permen, POJK, PBI, Perda, KUHPerdata} dengan alias label panjang (mis. "Peraturan Menteri", "Kitab Undang-Undang Hukum Perdata") yang dipetakan oleh `ingestion.resolve_jenis_label`. Tanggal Berlaku wajib, format YYYY-MM-DD.

**Logika kunci:**
- Format tak didukung → tolak, tidak membuat rekaman, kembalikan daftar format didukung (Kebutuhan 1.4).
- Duplikat (Jenis+Nomor+Tahun) → notifikasi duplikat, pertahankan rekaman lama, tidak membuat rekaman kedua (Kebutuhan 1.5).
- Field Status dibatasi {Aktif, Diubah, Dicabut} (Kebutuhan 2.2).
- Metadata wajib hilang → tandai tidak lengkap + daftar field hilang (Kebutuhan 2.3).

### 3. Legal_Knowledge_API Integration — Aturan.org MCP (Kebutuhan 3)

**Tanggung jawab:** **MCP client** (bukan crawler, bukan REST generik) yang terhubung ke Aturan_MCP melalui Streamable HTTP pada `https://mcp.aturan.org/mcp` dengan autentikasi API Key Bearer, memanggil lima MCP_Tool untuk menemukan dan membaca peraturan/Pasal relevan dengan sebuah Clause, dan memutakhirkan Knowledge_Base. Menegakkan read-before-cite, no-fabrication Regulation_Id, rate limit, timeout, retry, dedup, update Status, dan logging siklus. Mengikuti pola DISCOVER → IDENTIFY → READ → ANALYZE.

**MCP_Tool yang dikonsumsi:**
- `cari_peraturan_terkait(query, top_k=40)` — regulation discovery; hasil `groups` + `semantic_hit_pasals` (kandidat Pasal) per regulasi.
- `cari_pasal_terkait(query, top_k=10)` — norm discovery; kandidat Pasal + `regulation_id`.
- `cari_judul_peraturan(query, top_k=10, sort)` — identity resolution literal/full-text; menghasilkan `regulation_id`.
- `baca_isi_pasal(regulation_id, pasal)` — baca bunyi satu Pasal (`regulation_id` 6 digit, `pasal` `^[0-9]+[A-Z]{0,3}$`).
- `baca_isi_pasal_batch(items[1..20])` — baca hingga 20 Pasal (boleh lintas regulasi); hasil per item membawa `ok`/`data`/`error`, dapat berhasil sebagian.

**Antarmuka:**
- `POST /integrations/legal-knowledge-api/config` — simpan endpoint (default `https://mcp.aturan.org/mcp`) + API Key dengan validasi URL well-formed dan API Key tidak kosong; API Key disimpan sebagai secret dan tidak ditampilkan kembali (Kebutuhan 3.1).
- Internal: MCP transport client yang mengirim `Authorization: Bearer <API_KEY>` dan tidak pernah menuliskan API Key ke log/Audit_Log (Kebutuhan 3.2).
- Internal: `discoverForClause(clauseContext) -> ClauseCandidates` memanggil tool discovery dengan query ≥3 kata (Kebutuhan 3.3).
- Internal: `readPasal(regulation_id, pasal)` dan `readPasalBatch(items[≤20]) -> PerItemResult[]` (read-before-cite; periksa `ok` per item) (Kebutuhan 3.4, 3.6).
- Internal: `runKnowledgeSyncCycle() -> {endpoint, tools_used[], new, updated, skipped, failures, timestamp}` (Kebutuhan 3.11).

**Logika kunci:**
- Autentikasi API Key Bearer; endpoint default Aturan.org; API Key sebagai secret, tidak di-log (Kebutuhan 3.1, 3.2).
- Query discovery semantik ≥3 kata, 1–2.000 karakter (Kebutuhan 3.3).
- **Read-before-cite:** hit semantik hanya kandidat; bunyi norma dibaca via `baca_isi_pasal`/`baca_isi_pasal_batch` sebelum dijadikan dasar temuan atau Citation (Kebutuhan 3.4).
- **No-fabrication:** `regulation_id`/nomor Pasal/judul/nomor/tahun/bunyi norma hanya dari hasil MCP_Tool; `regulation_id` hilang → ulang discovery, jangan menebak (Kebutuhan 3.5).
- Batch ≤20 item/pemanggilan; periksa `ok` per item, hanya item sukses dipakai; >20 Pasal → bagi beberapa batch (Kebutuhan 3.6).
- Hasil yang dibaca dipetakan ke Regulation_Document/Legal_Article + metadata; metadata wajib hilang → tandai memerlukan pelengkapan + daftar field (Kebutuhan 3.7).
- Rate limit default ≤1 pemanggilan/detik per akun (satu batch = satu slot scheduler); timeout ≤30 detik (Kebutuhan 3.8).
- Dedup via Jenis+Nomor+Tahun atau Regulation_Id/identifier kanonik (Kebutuhan 3.9).
- Retry hingga 3 kali saat tidak tersedia/error/timeout; fallback melanjutkan evaluasi berbasis Knowledge_Base yang ada tanpa error fatal; catat kegagalan ke Audit_Log (Kebutuhan 3.10).
- Siklus sync mencatat endpoint, daftar MCP_Tool, new/updated/skipped/failures, timestamp milidetik, tanpa API Key (Kebutuhan 3.11).
- Perubahan Status (Diubah/Dicabut) dari sumber → update + catat Status lama/baru/endpoint/timestamp (Kebutuhan 3.12).
- Penyimpanan sukses → teruskan ke Indexer (Kebutuhan 3.13); penyimpanan gagal → buang output parsial, jangan index, lanjut sisa hasil, catat kegagalan (Kebutuhan 3.14).

**Implementasi saat ini (modul):**
- `mcp_http_transport.HttpMcpTransport` — Streamable HTTP, handshake `initialize`, `tools/call` JSON-RPC, unwrap `structuredContent`; `ok=false` (mis. `upstream_unavailable`) dan "Kredit Aturan.org tidak cukup" dipetakan ke `McpError`/`McpInsufficientCreditError`. Setiap panggilan dicatat ke `backend/logs/mcp_calls.log` tanpa API Key.
- `legal_knowledge_api_client.MCPClient` — rate limit, timeout, retry (≤3, total 4 percobaan → `McpCallFailed`), `discover_for_clause`, batch read.
- `legal_knowledge_mcp_factory` — `build_mcp_client` / `build_clause_fetcher` dari config aktif; dua pass discovery per Clause: **pass klausa** (`cari_pasal_terkait`, `LLM_MCP_DISCOVERY_TOP_K`=20, maks `LLM_MCP_MAX_READS_PER_CLAUSE`=5 Pasal dibaca) dan **pass regional** bila domisili diketahui (query berawalan "Peraturan Daerah <wilayah>", `LLM_MCP_REGIONAL_TOP_K`=10, maks 3 dibaca; `LLM_MCP_REGIONAL_DISCOVERY_ENABLED`). Kunci cache discovery memuat query + top_k.
- `mcp_discovery_cache` — cache discovery per hash query, TTL `LLM_MCP_DISCOVERY_CACHE_TTL_HOURS` (168 jam); hasil fallback/gagal tidak di-cache; hasil kosong yang sukses di-cache.
- `mcp_read_cache` — cache `baca_isi_pasal` per (regulation_id, pasal), TTL `mcp_read_cache_ttl_hours` (720 jam).
- `mcp_grounding` — `_storable_candidate` (lewati Jenis_Tidak_Didukung sebelum dibaca), filter Perda luar domisili, `_store_read_pasal` (simpan per Pasal + index; Perda membawa `wilayah`; KUHPerdata dikenali dari judul dengan identitas fallback Staatsblad 1847 No. 23), `resolve_currency` (gabungan `validity_status` + `status_pasal`, Dicabut > Diubah > Aktif, `status_note`), `refresh_stored_pasal` / `_is_stale` (`LLM_MCP_KB_REFRESH_HOURS`=168; perbarui status/note/`synced_at` tanpa re-index), `GroundingSummary` (requested, reused, stored, skipped, failed, read_cache_hits, out_of_jurisdiction, unsupported, refreshed).
- `refresh_regulations.py` — CLI refresh massal status Pasal hasil Aturan.org (`--all`).
- `legal_knowledge_api.save_config` — menimpa satu baris konfigurasi aktif (single-row upsert), sehingga tidak ada pemilihan baris acak.

### 4. Indexer & Hybrid_Search_Index (Kebutuhan 4, 5)

**Tanggung jawab:** Hierarchy-aware chunking peraturan (satu chunk per Ayat; per Pasal bila tanpa Ayat), melampirkan identifier Pasal/Ayat, membuat dense embedding + BM25, dan mengelola Hybrid_Search_Index. Juga meng-index Approved_Document sebagai entri terbedakan.

**Antarmuka:**
- Internal: `indexDocument(doc) -> {chunks_added, errors[]}`.
- Query: `retrieve(query, k=50) -> Candidate[]` (combined score menurun).

**Logika kunci:**
- Tanpa batas Pasal/Ayat yang dapat di-parse → tolak, tidak menambah chunk, catat error hierarki (Kebutuhan 5.2).
- Gagal embedding sebuah chunk → abaikan chunk itu, index tak berubah, catat error (Kebutuhan 5.6).
- Retrieval mengembalikan ≤50 kandidat; <50 bila lebih sedikit yang cocok; combined score = weighted sum dense + BM25 (Kebutuhan 5.7, 5.8).
- Approved_Document di-chunk dan diberi penanda tipe terbedakan dari Regulation_Document (Kebutuhan 4.4).

### 5. Contract_Parser (Kebutuhan 8, 9)

**Tanggung jawab:** Parsing Contract_Document .docx (≤50 MB) dalam ≤60 detik dari text layer lokal (python-docx; parser multimodal Vertex AI opsional), membangun representasi hierarkis (Judul/Pasal/poin berhuruf/Tabel sebagai node), dan segmentasi + klasifikasi Clause. Jalur .pdf + OCR ditangguhkan (`ContractFormat.pdf` tetap ada untuk rekaman lama).

**Antarmuka:**
- `POST /contracts` — unggah (.docx saja; selain itu 415) → `{contract_id, parse_status, low_confidence_pages[]}`.
- `GET /contracts` — daftar Contract_Document (untuk halaman Review Documents dan Approved Documents; bukan endpoint KPI).
- `GET /contracts/{id}/file` — unduh file asli tanpa perubahan.
- `DELETE /contracts/{id}` — hapus cascade (Clause, Finding, Citation, Redline, role assignment kontrak), file object storage dihapus best-effort, entri `contract.deleted` ditulis sebelum penghapusan; di-gate `Action.DELETE_CONTRACT` (Legal, Legal Officer, Legal Counsel).
- Internal: `parse(file) -> DocumentTree`.
- Internal: `segment(tree) -> Clause[]`.

**Logika kunci:**
- Format bukan .docx → tolak + daftar format didukung (Kebutuhan 8.5); nol byte / >50 MB / password-protected / corrupted → tolak + alasan (Kebutuhan 8.6).
- OCR diterapkan pada halaman tanpa text layer; confidence <80% → tandai low-confidence (Kebutuhan 8.3, 8.4).
- Tidak ada teks terekstraksi → buang output parsial, kembalikan kegagalan parsing (Kebutuhan 8.7).
- Segmentasi: tiap Pasal + poin berhuruf subordinatnya → tepat satu Clause, tanpa teks terabaikan/terduplikasi (Kebutuhan 9.2); tepat satu clause-type per Clause dari {Confidentiality, Limitation of Liability, Rights and Obligations, Termination, Dispute Resolution} atau Unclassified (Kebutuhan 9.3–9.5).
- Tidak ada struktur tingkat Pasal → hentikan segmentasi, tanpa Clause parsial, kembalikan error (Kebutuhan 9.6).

### 6. Analysis_Engine — Clause-by-Clause RAG (Kebutuhan 12, 13, 23)

**Tanggung jawab:** Mengevaluasi setiap Clause secara individual (tepat satu temuan per Clause), me-retrieve 1–50 kandidat chunk, memanggil Reranking_Engine, memanggil Legal_Knowledge_API (Aturan.org MCP, read-before-cite) bila dikonfigurasi, menjalankan judge LLM pada Vertex AI (ZDR) dengan guardrails, memberi Risk_Classification, dan memicu Redline.

**Antarmuka:**
- `POST /contracts/{id}/analyze` — mulai analisis → `{analysis_id, status, clauses_total, clauses_failed, clauses_evaluated, clauses_skipped, finding_ids[], mode}`; `mode` ∈ {`retry_failed`, `full_rerun`} ditentukan otomatis (Kebutuhan 12.6). Frontend meminta konfirmasi sebelum menjalankan (kredit MCP, validasi terhapus; Kebutuhan 12.7).
- Internal: `analysis_engine.evaluate_clause(clause) -> ClauseFinding`; `review_orchestrator.analyze_document` + `_persist_clause_result` (Finding → guardrail → aturan downgrade → Citation unik → Redline).

**Komposisi bukti (`analysis_engine`):**
- `_default_retriever` → `retrieval.retrieve(k=50)` → `_with_regulation_identity`: setiap chunk diberi awalan `[<Jenis> <Wilayah?> Nomor N Tahun T tentang <judul>; berlaku sejak <tanggal>; STATUS: DIUBAH - <note>?]`; chunk Dicabut dan Perda di luar domisili (`ContractJurisdiction.allows_record`) dibuang.
- `_default_reranker` → `RERANK_TOP_N` = 10.
- `_judge_context` → `CONTEXT_MARKER` + outline kontrak (judul pasal lain) + deskripsi domisili; judge hanya menilai teks sebelum marker (anti-kebocoran, Kebutuhan 12.8).
- Kegagalan per Clause → Finding error (`evaluation_error`, Yellow_Flag, `no_legal_basis`), Clause lain tetap jalan.

**Logika kunci:**
- Satu temuan per Clause; evaluasi individual gagal → catat temuan error untuk Clause itu, lanjutkan sisa, pertahankan temuan sebelumnya (Kebutuhan 12.1, 12.4).
- Temuan mereferensikan setiap chunk hasil rerank yang dipakai (Kebutuhan 12.3).
- Target latensi: dokumen standar 10–20 halaman selesai ≤180 detik (Kebutuhan 12.5).
- Grounding dibatasi yurisdiksi Indonesia; tanpa sumber Indonesia relevan → nyatakan tidak ada dasar hukum, jangan grounding ke luar Indonesia (Kebutuhan 23.4, 23.5).

### 7. Reranking_Engine (Kebutuhan 5, 12)

**Tanggung jawab:** Cross-encoder yang mengurutkan ulang kandidat hasil retrieval berdasarkan relevansi terhadap Clause, mendukung target recall ≥90% (retrieval + rerank).

**Antarmuka:** Internal: `rerank(clause, candidates[]) -> rankedCandidates[]`.

**Status saat ini:** `VertexAICrossEncoderProvider.score_pairs` belum tersambung ke reranker live dan melempar `RerankingError`; `analysis_engine._default_reranker` menangkapnya dan memakai urutan `combined_score` hasil hybrid retrieval, lalu mengambil 10 kandidat teratas. Target recall ≥90% (Kebutuhan 5.9) belum diukur.

### 8. Risk Classification & Citation/Grounding Guardrails (Kebutuhan 13, 14)

**Tanggung jawab:** Memberi tepat satu Risk_Classification per Clause dan menegakkan guardrail grounding berbasis aturan atas keluaran judge LLM (Vertex AI): Citation hanya untuk rekaman yang ada di Knowledge_Base; referensi tak teresolusi di-suppress dan dicatat.

**Antarmuka:**
- Internal: `classify(clause, rerankedEvidence) -> Risk_Classification`.
- Internal: `enforceCitations(finding) -> {finding|suppressed, auditEntry}`.

**Logika kunci:**
- {Red_Flag, Yellow_Flag, Green_Flag}; konflik provisi wajib → Red_Flag + Citation eksak; keduanya terpenuhi → Red_Flag (Kebutuhan 13.1–13.3, 13.6).
- Tanpa Regulation_Document relevan → bukan Green_Flag; nyatakan tidak ada dasar hukum (Kebutuhan 13.5, 14.2).
- Citation wajib memuat jenis+nomor+tahun+Pasal (+Ayat bila disebut); dibatasi ke rekaman Knowledge_Base (Kebutuhan 14.1, 14.3).
- Referensi tak ada di Knowledge_Base → suppress + catat referensi tak terselesaikan ke Audit_Log (Kebutuhan 14.4).
- Rekaman Diubah/Dicabut → pertahankan temuan + tandai Citation dengan Status (Kebutuhan 14.5); Dicabut dikecualikan untuk analisis baru (Kebutuhan 2.5) dan dibuang dari bukti (Kebutuhan 2.7).

**Judge LLM (`gemini_connector._JUDGE_INSTRUCTIONS`, dipakai `vertex_connector`):** dua penilaian terpisah (A. kepatuhan terhadap bukti; B. kualitas drafting), output JSON `{relevant_evidence[], conflicts_mandatory, conflicting_provision, supporting_provisions[≤3], issues[≤4]{tingkat, masalah, saran}, ambiguous_or_nonstandard, rationale}`. Aturan prompt: anti-kebocoran konteks; keberlakuan wilayah Perda; hierarki norma (`norm_hierarchy.HIERARCHY_ORDERING_ID`: UU/Perppu/KUHPerdata > PP > Perpres/Keppres > Permen/POJK/PBI > Perda); lex posterior (gunakan "berlaku sejak"; jangan dasarkan pada bukti "STATUS: DIUBAH"); **pemilihan sitasi** (bila beberapa bukti mengatur hal yang sama, meskipun sejalan, `conflicting_provision` = jenis tertinggi lalu terbaru; Perda hanya bila tidak ada ketentuan nasional). Hierarki ditegakkan hanya di prompt; override deterministik atas dasar keberadaan tier lebih tinggi sengaja tidak dipakai (tidak ada sinyal subjek yang sama).

**`risk_classification.classify` (precedence):**
1. Tanpa bukti → Yellow_Flag + `no_legal_basis` (provider tidak dipanggil).
2. `conflicts_mandatory` → Red_Flag + `conflicting_provision`.
3. `has_relevant_evidence=False` dan tidak ada issue Material → Yellow_Flag + `no_legal_basis` + `UNVERIFIED_BASIS_ISSUE`.
4. `ambiguous_or_nonstandard` (issue Material dari penilaian B) → Yellow_Flag.
5. Selain itu → Green_Flag (kandidat; masih diuji guardrail).

**Guardrail & aturan pasca-judge (`citation_guardrails.enforce_citations`, `review_orchestrator._persist_clause_result`):**
- Normalisasi referensi: `gemini_connector._parse_provision` / `citation_guardrails._bare_nomor` (Nomor "27 Tahun 2026" → "27", tahun diambil dari ekor bila kosong; Ayat "(2)" → "2"); `_canonical_jenis` memetakan label panjang/berwilayah ke enum; `_ayat_forms` mencocokkan Ayat (termasuk "1 huruf g") pada chunk rekaman Pasal-level.
- Red_Flag yang `conflicting_provision`-nya tidak menjadi Citation → Yellow_Flag + `no_legal_basis` + issue tinjau manual + audit `finding.red_flag_downgraded`.
- Green_Flag tanpa satu pun Citation → Yellow_Flag + `no_legal_basis` + `UNVERIFIED_BASIS_ISSUE` + audit `finding.green_flag_unverified`.
- Provisi yang tidak teresolusi → audit `citation.suppressed` (`unresolved_reference`).
- Citation disimpan unik per (jenis, nomor, tahun, Pasal, Ayat) untuk Finding dan untuk Redline (`_unique_citation_models`).

### 9. Redline Generator (Kebutuhan 15)

**Tanggung jawab:** Menghasilkan Redline untuk Clause Red_Flag/Yellow_Flag, menyajikan frasa asli (tanpa perubahan) dan usulan amendemen side-by-side, serta melampirkan Citation pendukung bila ter-grounding.

**Antarmuka:** Internal: `generateRedline(clause, finding) -> Redline{original, proposed, citations[]|noLegalBasis}`.

**Logika kunci:** analisis ulang mengganti Redline lama Clause tersebut (Clause Green tidak memiliki Redline). Kegagalan provider amendemen (mis. 503/timeout) dicatat sebagai `redline.generation_failed`; Finding dan Citation tetap tersimpan dan persetujuan tidak terblokir (Kebutuhan 15.6).

### 9a. Revised Document — Word Track Changes (Kebutuhan 15.7)

**Tanggung jawab:** Menghasilkan .docx revisi dari Redline berkeputusan `accepted` tanpa mengubah basis data.

**Antarmuka:** `GET /contracts/{id}/revised-document` (gate REVIEW_DOCUMENT) → file .docx; header `X-Formatting-Preserved` (true bila format asli dipertahankan). 404 kontrak tidak ada, 409 belum tersegmentasi. CORS mengekspos `Content-Disposition` dan `X-Formatting-Preserved`.

**Logika kunci (`revised_document.py`, `docx_track_changes.py`):**
- Baris Clause dicari sebagai paragraf pada .docx asli (pencocokan tanpa sensitivitas spasi); diff per baris lalu per kata; similaritas kata < 0,4 → satu penghapusan utuh + satu penyisipan utuh; baris tambahan/hapus ikut melacak tanda paragraf.
- `w:del` dengan coret + merah (FF0000); `w:ins` dengan highlight kuning + huruf hitam (000000); author "Erajaya Legal Review (AI)", inisial "ELR"; format run asli dipertahankan.
- Satu komentar per klausa yang direvisi: label risiko, catatan tanpa dasar hukum bila ada, rationale, issues + saran, daftar Citation unik (jenis + wilayah Perda + nomor/tahun + judul + Pasal + Ayat + status), dan alasan validasi reviewer.
- Sumber bukan .docx / file tidak ada / baris tak ditemukan → dokumen dibangun ulang dari teks Clause dengan track changes + komentar yang sama, `formatting_preserved=False` (UI memberi peringatan). Batasan: baris di dalam tabel Word tidak ditangani; tidak ada penomoran ulang Pasal.

### 9b. Jurisdiction — Domisili Para Pihak (Kebutuhan 12.9, 12.10, 13.8)

**Tanggung jawab:** Menentukan wilayah para pihak dan membatasi Perda pada wilayah tersebut.

**Logika kunci (`jurisdiction.py`):** `extract_contract_jurisdiction` memanggil LLM satu kali per analisis (operasi token `jurisdiction`) atas teks pembuka kontrak → `ContractJurisdiction{regions: Region[], determined}` (setiap Region = tingkat provinsi/kabupaten/kota + nama). `allows(...)` / `allows_record(doc)` mengizinkan peraturan non-daerah selalu, dan Perda hanya bila (tingkat, nama) wilayah penerbitnya sama persis dengan salah satu Region para pihak; domisili tidak diketahui (`determined=False`) atau wilayah penerbit tidak terbaca → Perda ditolak. `regional_query_hint` menyusun awalan query pass regional; `parse_issuing_region` mengambil wilayah dari nama peraturan saat disimpan. Filter diterapkan di tiga titik: kandidat discovery (sebelum dibaca), bukti judge, dan resolver Citation (`SqlAlchemyKnowledgeBaseResolver(record_filter=...)`). Kegagalan ekstraksi → tanpa Perda (bukan error fatal).

### 10. Document Comparison (Kebutuhan 11)

**Tanggung jawab:** Membandingkan tepat dua Contract_Document (keduanya tersegmentasi) ≤60 detik; mengklasifikasikan diff per-Clause (Ditambahkan/Dihapus/Diubah), mendeteksi kategori klausa standar yang hilang, dan inkonsistensi internal (istilah terdefinisi bertentangan, cross-reference ke Clause tak ada).

**Antarmuka:**
- `POST /contracts/compare` — body `{doc_a, doc_b}` → `{diffs[], missing_categories[], side_by_side}`.
- Internal: `detectInconsistencies(doc) -> Inconsistency[]`.

**Logika kunci:** Salah satu dokumen belum di-parse/segmentasi → tolak, tanpa hasil parsial, identifikasi dokumen belum siap (Kebutuhan 11.6); catat Audit_Log saat memulai perbandingan (Kebutuhan 11.7).

### 11. Precedent & Approved_Document Pattern Matching (Kebutuhan 4, 7)

**Tanggung jawab:** Menyimpan/mencari Precedent dan Approved_Document; meng-retrieve approved pattern sebagai referensi pendukung; mengaitkan Precedent relevan dengan temuan. Tidak mengubah Risk_Classification maupun prioritas review atas dasar kecocokan; tidak menjadikan Approved_Document sebagai Citation.

**Antarmuka:**
- `POST /approved-documents` (hanya User berwenang) → simpan + metadata; otorisasi kurang → tolak tanpa mengubah Knowledge_Base (Kebutuhan 4.1–4.3).
- `POST /precedents`, `GET /precedents/search` → ≤50 hasil, diurutkan relevansi; metadata wajib hilang → tandai tidak lengkap (Kebutuhan 7.1–7.3).
- Internal: `matchApprovedPattern(clause) -> {matched, patternRef|none}`; `findPrecedents(clause) -> Precedent[]`.

**Logika kunci:** Cocok approved pattern → tandai "konsisten dengan dokumen final sebelumnya" tanpa mengubah Risk_Classification (Kebutuhan 4.6); tak ada pattern → lanjut normal tanpa error (Kebutuhan 4.9); tak ada Precedent → nyatakan tidak ditemukan, jangan rekayasa (Kebutuhan 7.5).

### 12. Knowledge Management & Repository Search (Kebutuhan 6)

**Tanggung jawab:** Pencarian repositori (Regulation_Document, Legal_Article, klausa standar, Precedent) via Hybrid_Search_Index (keyword + semantik), filter metadata, pagination ≤20/halaman, snippet + identifikasi sumber, dan reusable clause library.

**Antarmuka:**
- `GET /knowledge/search?q=&filters=&page=` → `{results[], page, total}` dengan snippet (Kebutuhan 6.1–6.3, 6.5).
- `POST /knowledge/clauses` — simpan klausa standar/template (Kebutuhan 6.4).

**Logika kunci:** Tanpa hasil setelah filter → indikasi eksplisit "tidak ada hasil" (Kebutuhan 6.6); permintaan tak terautentikasi → tolak tanpa mengungkap entri/snippet (Kebutuhan 6.7); catat query ke Audit_Log (Kebutuhan 6.8).

### 13. Document Classification & Storage Recommendation (Kebutuhan 10)

**Tanggung jawab:** Merekomendasikan tepat satu Document_Category + lokasi penyimpanan library dengan skor keyakinan 0–100%; menandai review manual bila <70%; menerapkan pilihan User; mendukung konfigurasi taksonomi.

**Antarmuka:**
- Internal: `recommendCategory(contract) -> {category, storageLocation, confidence}`.
- `PATCH /contracts/{id}/category` — terima/koreksi (catat Audit_Log; Kebutuhan 10.5, 10.6).
- `POST/PATCH/DELETE /taxonomy/categories` (User berwenang; Kebutuhan 10.7).

**Logika kunci:** Confidence <70% → tandai review manual, tidak menetapkan otomatis (Kebutuhan 10.4).

### 14. Approval Summary (Kebutuhan 17, 23)

**Tanggung jawab:** Menghasilkan ringkasan (key terms, obligations, risiko per Clause Red/Yellow, deviasi, outstanding items), jumlah Clause per flag, daftar Redline, perekaman keputusan approver, dan pemberitahuan advisory.

**Antarmuka:**
- `GET /contracts/{id}/approval-summary` → objek Approval Summary.
- `POST /contracts/{id}/approval-decision` — {disetujui|ditolak|diminta revisi} (catat Audit_Log; Kebutuhan 17.5, 17.6).

**Logika kunci:** summary membawa `pending_findings` dan `pending_redlines`. Finding dianggap selesai bila `accepted`, `rejected`, atau `needs-revision`; hanya Finding Red/Yellow yang dihitung (Green tidak pernah tertunda); Redline selesai bila `accepted`/`rejected`. "disetujui" dengan sisa > 0 → 409 tanpa penulisan apa pun (Kebutuhan 17.8). "disetujui" sukses → `review_status=Selesai`, `completed_timestamp=now (UTC)`, `validation_status=penuh` (Kebutuhan 17.9). Summary untuk dokumen yang belum dianalisis → 409.

### 15. Document Review Side-by-Side (Kebutuhan 16)

**Tanggung jawab:** Menampilkan dokumen asli + hasil analisis per-Clause selaras; menampilkan Risk_Classification, temuan, Citation/indikasi tanpa dasar hukum, dan Redline; mencatat modifikasi ke Audit_Log.

**Antarmuka:** `GET /contracts/{id}/review` → tampilan side-by-side (membawa `review_status`, rationale, issues, Citation dengan `file_ref` URL Pasal Aturan.org); `PATCH /findings/{id}` → modifikasi (gagal tulis Audit_Log → tolak modifikasi; Kebutuhan 16.6).

**Frontend (`ContractReviewView.vue`, `SideBySideReview.vue`):** dua grup aksi per Clause (validasi temuan dan keputusan Redline; tombol accepted hijau, rejected oranye, custom-styled); Green read-only; `readonly` bila `review_status === "Selesai"` (penguncian hanya di UI); toggle "Hide resolved"; refresh via `getReview()` tanpa lompatan gulir, toast kanan-atas 3 detik; input alasan dikosongkan saat berpindah temuan; deep-link `?clause=<id>` menggulir ke atas elemen `#clause-<id>`; Citation sebagai tautan; diff highlighting pada Redline; tombol "Download revised document". `ContractDetailView.vue`: Run/Re-run Analysis dengan dialog konfirmasi (kredit MCP), tombol Open Review nonaktif sebelum analisis pertama, unduh file asli.

### 16. Validation Workflow Multi-Tim (Kebutuhan 18)

**Tanggung jawab:** Mendukung peran Legal/Finance/Tax pada Contract_Document atau temuan; menyimpan status validasi {accepted, rejected, needs-revision} + alasan ≤2.000 karakter; keputusan Redline {accepted, rejected}; feedback ≤5.000 karakter; status validasi dokumen {menunggu, sebagian, penuh}.

**Antarmuka:**
- `POST /findings/{id}/validation` — {status, reason?}.
- `POST /redlines/{id}/decision` — {accepted|rejected}.
- `POST /findings/{id}/feedback` — {text}.

**Logika kunci:** Transisi status hanya oleh tindakan User; Analysis_Engine tidak menetapkan status otomatis (Kebutuhan 18.8); otorisasi kurang → tolak tanpa mengubah state (Kebutuhan 18.7); seluruh tindakan dicatat ke Audit_Log (Kebutuhan 18.5).

### 17. Reporting / Dashboard KPI (Kebutuhan 20) & Audit_Report Export (Kebutuhan 19)

**Tanggung jawab (Dashboard KPI):** Status review + jumlah per status, distribusi risiko (jumlah+persentase, total 100%), turnaround (rata-rata jam upload→Selesai), isu kepatuhan terbuka, filter yang menghitung ulang metrik, ekspor .pdf/.csv konsisten filter, traceability metrik ke Audit_Log/analisis, dan "tidak ada data" bila filter kosong.

**Tanggung jawab (Audit_Report):** Ekspor per-dokumen .pdf/.docx ≤30 detik dengan Risk Matrix, Executive Summary, set Redline lengkap, daftar referensi hukum + Citation eksak; tolak bila review belum lengkap; pertahankan state bila gagal.

**Antarmuka:**
- `GET /dashboard/kpi?filters=` → metrik agregat (dihitung langsung, tanpa cache; `review_status` filter hanya menerima nilai enum ReviewStatus, selain itu 422).
- `GET /dashboard/token-usage?date_from=&date_to=` → `{input_tokens, output_tokens, total_tokens, call_count, by_model[{provider, model, input_tokens, output_tokens, call_count}]}` (output termasuk token thinking; hanya pemanggilan sejak metering diperkenalkan).
- `POST /reports/kpi/export` — {format: pdf|csv}.
- `POST /contracts/{id}/audit-report` — {format: pdf|docx|html}; laporan HTML terformat profesional, juga dipakai sebagai unduhan dokumen pada halaman Approved Documents.

**Token_Usage (`token_usage.py`, tabel `llm_token_usage`):** setiap pemanggilan Vertex AI (operasi mis. `judge`, `jurisdiction`, `embed`, serta operasi teks lain seperti amendemen Redline) mencatat provider, model, operation, input_tokens, output_tokens (candidates + thoughts), created_at. Pencatatan bersifat best-effort: kegagalan pencatatan tidak menggagalkan analisis.

**Dashboard (`DashboardView.vue`):** kartu KPI + kartu token input/output; panel Review Status dan Risk Distribution berdampingan sebagai pie chart (legend kanan); rata-rata turnaround "-" bila belum ada dokumen Selesai; isu terbuka dikelompokkan per dokumen, Red di atas, menaut ke `?clause=`.

### 18. Audit_Log (Kebutuhan 22)

**Tanggung jawab:** Rekaman append-only atas tindakan User & sistem dengan unique id, event type, aktor, resource, nilai lama/baru (bila relevan), dan timestamp berpresisi milidetik; retensi ≥2555 hari; menolak modifikasi/penghapusan; menolak event asal bila penulisan log gagal.

**Antarmuka:**
- Internal: `append(entry) -> {entry_id}` (append-only).
- `GET /audit-log?filters=` (read-only, untuk User berwenang).

## Data Models
<!-- Model Data -->

Model data berikut menggunakan konvensi field dari Glosarium requirements. Tipe bersifat logis (implementasi memetakan ke PostgreSQL dengan ekstensi pgvector untuk vektor embedding).

### Regulation_Document (Kebutuhan 1, 2, 3)

| Field | Tipe | Keterangan |
|---|---|---|
| id | UUID | Identifier unik |
| jenis_peraturan | enum {UU, PP, Permen, Perda, Perppu, Perpres, Keppres, POJK, PBI, KUHPerdata} | Jenis Peraturan (wajib; migrasi 0007 dan 0014 menambah nilai) |
| wilayah | string? | Wilayah penerbit untuk Perda (migrasi 0012, di-backfill dari judul) |
| status_note | string? (≤512) | Catatan status, mis. "Diubah oleh UU ... (Pasal ...)" (migrasi 0013) |
| synced_at | timestamp? | Waktu verifikasi terakhir ke Aturan.org (migrasi 0013) |
| nomor | string | Nomor (wajib) |
| tahun | integer | Tahun (wajib) |
| judul | string | Judul (wajib) |
| bab | string? | Bab (hierarkis, opsional) |
| pasal | string? | Pasal (hierarkis) |
| ayat | string? | Ayat (hierarkis) |
| status | enum {Aktif, Diubah, Dicabut} | Status (wajib) |
| tanggal_berlaku | date | Tanggal Berlaku (wajib) |
| canonical_id | string? | Identifier kanonik / Regulation_Id Aturan.org (untuk dedup via Legal_Knowledge_API) |
| source | enum {manual, legal_knowledge_api} | Asal rekaman (legal_knowledge_api = via Aturan.org MCP) |
| metadata_incomplete | boolean | True bila ada field wajib hilang |
| missing_fields | string[] | Nama field yang hilang |
| file_ref | string | Referensi object storage, atau URL Pasal Aturan.org (`pasal_url`) untuk rekaman MCP; URL hanya metadata, tidak di-fetch saat retrieval |

Rekaman hasil Aturan.org disimpan **per Pasal** (`pasal` = "Pasal N", `ayat` NULL); Ayat dicocokkan melalui chunk. `canonical_id` = Regulation_Id 6 digit.

### Legal_Article (Kebutuhan 1, 3)

Field inti serupa Regulation_Document namun bertipe artikel: `id, judul, sumber, tahun?, status?, canonical_id?, source, metadata_incomplete, missing_fields[], file_ref`.

### Precedent (Kebutuhan 7)

| Field | Tipe | Keterangan |
|---|---|---|
| id | UUID | Identifier unik (telusur sumber) |
| judul | string | Judul (wajib) |
| tanggal | date | Tanggal (wajib) |
| pihak | string[] | Pihak (wajib) |
| kategori | string | Kategori (wajib) |
| metadata_incomplete | boolean | Penanda tidak lengkap |
| missing_fields | string[] | Field hilang |

### Approved_Document (Kebutuhan 4)

| Field | Tipe | Keterangan |
|---|---|---|
| id | UUID | Identifier unik |
| judul | string | Judul |
| document_category | string | Document_Category |
| tanggal_approval | date | Tanggal Approval |
| pihak | string[]? | Pihak (bila tersedia) |
| index_type | const "approved_pattern" | Penanda terbedakan dari Regulation_Document di index |
| metadata_incomplete | boolean | Penanda tidak lengkap |
| missing_fields | string[] | Field hilang |

### Contract_Document (Kebutuhan 8, 9, 10, 16, 20)

| Field | Tipe | Keterangan |
|---|---|---|
| id | UUID | Identifier unik |
| nama_file | string | Nama file asli |
| format | enum {docx, pdf} | Format |
| parse_status | enum {pending, parsed, failed} | Status parsing |
| document_category | string? | Document_Category (null bila flagged manual) |
| storage_location | string? | Lokasi library |
| category_confidence | number (0–100) | Skor keyakinan |
| needs_manual_review | boolean | True bila confidence <70% |
| review_status | enum {Belum Dimulai, Sedang Berjalan, Selesai} | Status review |
| validation_status | enum {menunggu, sebagian, penuh} | Status validasi |
| low_confidence_pages | int[] | Halaman OCR low-confidence |
| upload_timestamp | timestamp(ms) | Untuk turnaround |
| completed_timestamp | timestamp(ms)? | Untuk turnaround |
| file_ref | string | Referensi object storage |

### Clause (Kebutuhan 9, 11, 12, 13)

| Field | Tipe | Keterangan |
|---|---|---|
| id | UUID | Identifier unik |
| contract_id | UUID | FK ke Contract_Document |
| order_index | integer | Urutan sekuensial |
| clause_type | enum {Confidentiality, Limitation of Liability, Rights and Obligations, Termination, Dispute Resolution, Unclassified} | Tepat satu klasifikasi |
| text | string | Teks klausa |
| node_path | string | Jejak node hierarkis (Judul/Pasal/poin/Tabel) |

### Finding (Kebutuhan 12, 13, 14, 18)

| Field | Tipe | Keterangan |
|---|---|---|
| id | UUID | Identifier unik |
| clause_id | UUID | FK ke Clause (tepat satu temuan per Clause) |
| risk_classification | enum {Red_Flag, Yellow_Flag, Green_Flag} | Risk_Classification |
| no_legal_basis | boolean | True bila tidak ada dasar hukum ditemukan |
| evaluation_error | boolean | True bila evaluasi Clause gagal |
| used_chunk_refs | string[] | Chunk hasil rerank yang dipakai |
| citations | Citation[] | Citation terlampir (bisa kosong) |
| rationale | string? | Ringkasan penilaian judge (migrasi 0008) |
| issues | string[] | Issues "[Material]/[Minor] ... Saran: ..." termasuk catatan downgrade (migrasi 0008) |
| precedent_refs | UUID[] | Precedent pendukung |
| approved_pattern_match | boolean | Konsistensi dengan Approved_Document (tidak mengubah risk) |
| validation_status | enum {none, accepted, rejected, needs-revision} | Diisi hanya oleh tindakan User |
| validation_reason | string? (≤2000) | Alasan validasi |
| feedback | string? (≤5000) | Feedback multi-tim |

### Risk_Classification

Enumerasi tetap: `Red_Flag | Yellow_Flag | Green_Flag` (lihat Finding.risk_classification).

### Citation (Kebutuhan 14, 19)

| Field | Tipe | Keterangan |
|---|---|---|
| id | UUID | Identifier unik |
| source_record_type | enum {regulation_document, legal_article} | Jenis rekaman sumber |
| source_record_id | UUID | Rekaman Regulation_Document/Legal_Article yang ADA di Knowledge_Base |
| finding_id | UUID | Finding pemilik Citation |
| redline_id | UUID? | Diisi untuk salinan Citation pendukung Redline |
| jenis_peraturan | string | Jenis |
| nomor | string | Nomor |
| tahun | integer | Tahun |
| pasal | string | Pasal |
| ayat | string? | Ayat (bila disebut) |
| status_flag | enum {Aktif, Diubah, Dicabut}? | Penanda Status pada Citation |

### Redline (Kebutuhan 15)

| Field | Tipe | Keterangan |
|---|---|---|
| id | UUID | Identifier unik |
| clause_id | UUID | FK ke Clause |
| original_text | string | Frasa asli (immutable) |
| proposed_text | string | Usulan amendemen |
| citations | Citation[] | Citation pendukung (kosong bila no legal basis) |
| no_legal_basis | boolean | Penanda tanpa dasar hukum |
| decision | enum {none, accepted, rejected} | Keputusan validasi User |

### Document_Category / Taxonomy (Kebutuhan 10)

`{id, name, storage_location_mapping, editable: boolean}`.

### Audit_Log Entry (Kebutuhan 22)

| Field | Tipe | Keterangan |
|---|---|---|
| entry_id | UUID | Identifier unik entri |
| event_type | string | Tipe event |
| actor | {user_id?, role?, component?} | User atau komponen yang bertindak |
| resource_ref | string | Resource terdampak |
| previous_value | json? | Nilai sebelumnya (bila relevan) |
| new_value | json? | Nilai baru (bila relevan) |
| timestamp | timestamp(ms) | Presisi milidetik |

Properti penyimpanan: append-only, immutable, retensi ≥2555 hari.

### User & Role (Kebutuhan 18, 21)

`{id, auth_identity, roles: subset of [Legal, Finance, Tax, Legal Officer, Legal Counsel, Business/Procurement], assignments: {contract_id|finding_id -> role}}`.

### Legal_Knowledge_API Config (Kebutuhan 3)

| Field | Tipe | Keterangan |
|---|---|---|
| endpoint | URL | Endpoint Aturan_MCP; default `https://mcp.aturan.org/mcp`; harus well-formed |
| auth_method | enum {api_key} | Metode autentikasi; API Key Bearer |
| api_key | secret | API Key Aturan.org; wajib tidak kosong; disimpan aman, tidak ditampilkan kembali, tidak di-log |
| rate_limit_per_sec | number | Default ≤1 pemanggilan/detik per akun (satu batch = satu slot) |
| timeout_seconds | number | Default ≤30 detik |
| max_retries | number | Default 3 |
| batch_max_items | number | Maks item `baca_isi_pasal_batch`; ≤20 |

Tabel `legal_knowledge_api_configs` berisi **satu baris aktif**; penyimpanan menimpa baris tersebut.

### MCP Caches (Kebutuhan 3.19)

- `mcp_discovery_cache {id, query_hash (sha256 query ternormalisasi + top_k), candidates json, tool, endpoint, created_at}` — TTL 168 jam saat lookup (migrasi 0009).
- `mcp_read_cache {id, regulation_id, pasal, payload json, created_at}` — TTL 720 jam (migrasi 0010).

### Token_Usage (Kebutuhan 20.9)

`llm_token_usage {id, provider, model, operation, input_tokens, output_tokens, created_at}` (migrasi 0011).

### Migrasi Alembic

Head saat ini: `0014_jenis_kuhperdata`. Urutan: 0001 extensions → 0002 knowledge base core → 0003 review flow → 0004 audit log → 0005 chunk hybrid index → 0006 standard clause library → 0007 extend jenis → 0008 finding rationale/issues → 0009 MCP discovery cache → 0010 MCP read cache → 0011 llm_token_usage → 0012 regulation wilayah → 0013 regulation currency (status_note, synced_at) → 0014 jenis KUHPerdata.

### Konfigurasi utama (`backend/.env`, disinkronkan dengan `.env.example`)

Bagian file: 1. Application, 2. Database, 3. Vertex AI, 4. Contract parsing, 5. Aturan.org MCP. `APP_OBJECT_STORAGE_DIR`; `LLM_CLOUD_PROJECT`, `LLM_CLOUD_PARSER_MODEL`, `LLM_MULTIMODAL_PARSER_ENABLED` (false), `LLM_CLOUD_LOCATION` (global), `LLM_CLOUD_MODEL` (gemini-3.5-flash-lite), `LLM_CLOUD_EMBEDDING_MODEL` (gemini-embedding-001), `LLM_CLOUD_CREDENTIALS_FILE`, `LLM_EMBEDDING_DIM` (768); `LLM_CLOUD_THINKING_ENABLED` / `_BUDGET` / `_LEVEL`; `LLM_DEEPSEEK_*`; `LLM_ZERO_DATA_RETENTION_CONFIRMED`; `LLM_LEGAL_KNOWLEDGE_API_*` (endpoint, key, rate limit, timeout, retries, batch); `LLM_MCP_DISCOVERY_TOP_K` (20), `LLM_MCP_MAX_READS_PER_CLAUSE` (5), `LLM_MCP_REGIONAL_DISCOVERY_ENABLED` (true), `LLM_MCP_REGIONAL_TOP_K` (10), `LLM_MCP_REGIONAL_MAX_READS_PER_CLAUSE` (3), `LLM_MCP_DISCOVERY_CACHE_TTL_HOURS` (168), `LLM_MCP_KB_REFRESH_HOURS` (168), `LLM_MCP_READ_CACHE_TTL_HOURS` (720).

## Correctness Properties
<!-- Properti Kebenaran -->

*Sebuah property adalah karakteristik atau perilaku yang harus selalu benar untuk setiap eksekusi valid dari sebuah sistem — pada dasarnya sebuah pernyataan formal tentang apa yang seharusnya dilakukan sistem. Property menjadi jembatan antara spesifikasi yang terbaca manusia dan jaminan kebenaran yang dapat diverifikasi mesin.*

Setiap property di bawah ini bersifat universal ("Untuk setiap ...") dan dapat diimplementasikan sebagai satu property-based test dengan minimal 100 iterasi. Property telah melalui refleksi untuk menghilangkan redundansi: kriteria penandaan metadata (1.3/2.1/2.3/3.7/7.1) digabung menjadi satu property metadata; kriteria dedup (1.5/3.5) digabung; kriteria otorisasi (6.7/7.6/18.7/21.5) digabung.

### Property 1: Setiap Citation teresolusi ke rekaman Knowledge_Base (tanpa hukum rekayasa)

Untuk setiap temuan yang dikeluarkan oleh Analysis_Engine, setiap Citation yang terlampir harus mereferensikan sebuah Regulation_Document atau Legal_Article yang benar-benar ada dalam Knowledge_Base (dicocokkan berdasarkan jenis, nomor, tahun, dan Pasal/Ayat); setiap temuan kandidat yang mereferensikan peraturan/Pasal/Ayat yang tidak ada harus di-suppress dan tidak pernah muncul pada output.

**Validates: Requirements 14.3, 14.4**

### Property 2: Grounding dibatasi yurisdiksi Indonesia

Untuk setiap temuan yang ter-grounding, seluruh sumber grounding-nya berada dalam yurisdiksi Indonesia; jika tidak ada sumber yurisdiksi Indonesia yang relevan untuk sebuah Clause, temuan tidak di-grounding ke sumber mana pun dan ditandai tidak ditemukan dasar hukum.

**Validates: Requirements 23.4, 23.5**

### Property 3: Setiap Clause mendapat tepat satu Risk_Classification dengan precedence Red_Flag

Untuk setiap Clause yang telah dievaluasi, Analysis_Engine menghasilkan tepat satu Risk_Classification dari {Red_Flag, Yellow_Flag, Green_Flag}; jika kondisi Red_Flag dan Yellow_Flag terpenuhi sekaligus, hasilnya adalah Red_Flag.

**Validates: Requirements 13.1, 13.6**

### Property 4: Green_Flag selalu membawa Citation terverifikasi

Untuk setiap Finding yang dipersistensi dengan Green_Flag, Finding tersebut memiliki sedikitnya satu Citation yang teresolusi ke Knowledge_Base; untuk setiap Clause tanpa bukti relevan, tanpa provisi yang teresolusi, atau yang judge-nya menyatakan tidak ada bukti relevan, hasilnya Yellow_Flag dengan `no_legal_basis` dan tanpa Citation.

**Validates: Requirements 13.4, 13.5, 14.2**

### Property 5: Kecocokan Approved_Document tidak mengubah Risk_Classification

Untuk setiap Clause, mengevaluasi Clause tersebut dengan maupun tanpa kecocokan approved pattern dari Approved_Document menghasilkan Risk_Classification yang identik (yang diturunkan dari Regulation_Document), dan kecocokan tersebut tidak menaikkan prioritas review.

**Validates: Requirements 4.6, 4.8**

### Property 6: Approved_Document tidak pernah menjadi Citation

Untuk setiap temuan, tidak ada Citation yang sumbernya adalah sebuah Approved_Document; seluruh Citation dibatasi pada Regulation_Document atau Legal_Article.

**Validates: Requirements 4.7, 14.3**

### Property 7: Citation menandai Status Diubah/Dicabut dan Dicabut dikecualikan dari analisis baru

Untuk setiap temuan yang teresolusi ke Regulation_Document berstatus Diubah atau Dicabut, temuan dipertahankan dan Citation ditandai dengan Status tersebut; dan untuk setiap analisis yang dimulai setelah sebuah Regulation_Document bernilai Dicabut, rekaman tersebut tidak pernah muncul sebagai Citation.

**Validates: Requirements 14.5, 2.5**

### Property 8: Redline untuk Red/Yellow mempertahankan frasa asli tanpa perubahan

Untuk setiap Clause dengan klasifikasi Red_Flag atau Yellow_Flag, sebuah Redline dihasilkan dan frasa asli yang disajikan pada Redline identik dengan teks Clause sumber tanpa perubahan.

**Validates: Requirements 15.1, 15.2, 15.3**

### Property 9: Chunking sadar hierarki memetakan satu chunk per Ayat/Pasal dengan identifier

Untuk setiap Regulation_Document dengan struktur Pasal/Ayat yang dapat di-parse, Indexer menghasilkan tepat satu chunk per Ayat (atau satu chunk per Pasal ketika Pasal tidak memiliki Ayat) dan setiap chunk membawa identifier Pasal (serta Ayat bila ada).

**Validates: Requirements 5.1, 5.3, 5.4**

### Property 10: Retrieval dibatasi 50 dan terurut menurun

Untuk setiap query retrieval, Hybrid_Search_Index mengembalikan paling banyak 50 kandidat yang terurut non-naik berdasarkan combined score; bila jumlah chunk yang cocok kurang dari 50, seluruh chunk yang cocok dikembalikan dalam urutan yang sama.

**Validates: Requirements 5.7, 5.8**

### Property 11: Segmentasi klausa adalah partisi teks sumber

Untuk setiap Contract_Document yang berhasil diparsing hingga tingkat Pasal, gabungan teks seluruh Clause hasil segmentasi menutup seluruh teks sumber tingkat Pasal tanpa teks yang terabaikan dan tanpa teks yang terduplikasi antar-Clause.

**Validates: Requirements 9.2**

### Property 12: Setiap Clause memiliki tepat satu clause-type

Untuk setiap Clause hasil segmentasi, Contract_Parser memberikan tepat satu clause-type dari {Confidentiality, Limitation of Liability, Rights and Obligations, Termination, Dispute Resolution, Unclassified}.

**Validates: Requirements 9.3, 9.4, 9.5**

### Property 13: Klasifikasi diff perbandingan konsisten dengan operasi

Untuk setiap pasangan Contract_Document di mana dokumen kedua dibentuk dari dokumen pertama melalui operasi penambahan/penghapusan/pengubahan Clause, daftar diff mengklasifikasikan setiap Clause yang berbeda tepat satu dari Ditambahkan (hanya di dokumen kedua), Dihapus (hanya di dokumen pertama), atau Diubah (terpasangkan dengan teks tidak identik), sesuai operasi yang diterapkan.

**Validates: Requirements 11.2**

### Property 14: Penandaan metadata tidak lengkap akurat

Untuk setiap rekaman (Regulation_Document, Legal_Article, Approved_Document, atau Precedent) yang disimpan dengan subset field wajib dikosongkan, sistem menandai rekaman sebagai tidak lengkap dan himpunan missing_fields yang dilaporkan tepat sama dengan himpunan field wajib yang dikosongkan, sambil mempertahankan field yang telah disediakan.

**Validates: Requirements 1.3, 2.1, 2.3, 3.7, 7.1**

### Property 15: Dedup tidak pernah membuat rekaman kedua

Untuk setiap dokumen yang di-ingest (manual maupun via Legal_Knowledge_API) yang menduplikasi rekaman yang sudah ada berdasarkan kombinasi Jenis+Nomor+Tahun yang sama atau identifier kanonik yang sama, sistem mempertahankan rekaman yang ada tanpa perubahan dan jumlah rekaman untuk kunci tersebut tetap satu.

**Validates: Requirements 1.5, 3.9**

### Property 16: Status peraturan dibatasi pada enum yang sah

Untuk setiap nilai Status yang diberikan pada sebuah Regulation_Document, sistem menerima nilai tersebut jika dan hanya jika ia adalah anggota {Aktif, Diubah, Dicabut}, dan menolak nilai lain dengan indikasi error.

**Validates: Requirements 2.2**

### Property 17: Konservasi jumlah Clause pada Approval Summary

Untuk setiap hasil analisis Contract_Document, jumlah Clause Red_Flag ditambah Yellow_Flag ditambah Green_Flag yang dilaporkan pada Approval Summary sama dengan jumlah total Clause yang dievaluasi pada dokumen tersebut.

**Validates: Requirements 17.2**

### Property 18: Distribusi risiko agregat berjumlah 100 persen

Untuk setiap himpunan Contract_Document dalam cakupan filter aktif yang memuat setidaknya satu Clause, persentase agregat Red_Flag, Yellow_Flag, dan Green_Flag yang ditampilkan Dashboard berjumlah 100 persen (dalam toleransi pembulatan yang terdefinisi).

**Validates: Requirements 20.2**

### Property 19: Metrik Dashboard hanya dihitung atas dokumen yang cocok filter

Untuk setiap kombinasi filter rentang tanggal, kategori dokumen, atau status, seluruh nilai metrik yang dihitung Dashboard setara dengan metrik yang dihitung langsung hanya atas subset Contract_Document yang cocok dengan filter tersebut.

**Validates: Requirements 20.5**

### Property 20: Audit_Log bersifat append-only dan immutable

Untuk setiap urutan operasi terhadap Audit_Log, upaya memodifikasi atau menghapus entri yang sudah ada ditolak dan membiarkan entri tersebut tidak berubah; satu-satunya operasi yang mengubah log adalah penambahan entri baru, sehingga himpunan entri bertambah secara monoton.

**Validates: Requirements 22.4, 22.5**

### Property 21: Zero-Data Retention ditegakkan sebelum transmisi

Untuk setiap upaya pengiriman konten Contract_Document ke Vertex AI pada tugas apa pun (LLM, ekstraksi domisili, atau embedding), transmisi terjadi jika dan hanya jika konfigurasi Zero-Data Retention terkonfirmasi; jika tidak terkonfirmasi, transmisi diblokir, error dikembalikan, dan Contract_Document dipertahankan dalam keadaan pra-transmisinya.

**Validates: Requirements 21.1, 21.2**

### Property 22: Kontrol akses tidak mengungkap konten tanpa otorisasi

Untuk setiap permintaan akses terhadap Contract_Document, hasil analisis, entri repositori, atau Precedent internal, konten hanya diungkapkan jika permintaan berasal dari User yang terautentikasi dan berwenang; selain itu permintaan ditolak tanpa mengungkapkan konten atau snippet apa pun.

**Validates: Requirements 6.7, 7.6, 18.7, 21.5**

### Property 23: Penyimpanan hasil Legal_Knowledge_API (Aturan.org MCP) yang gagal tidak di-index dan tidak menghentikan sisa batch

Untuk setiap batch hasil Legal_Knowledge_API di mana subset hasil gagal disimpan ke Knowledge_Base, setiap hasil yang gagal tidak diteruskan ke Indexer dan output parsialnya dibuang, sedangkan seluruh hasil yang tersisa tetap diproses hingga selesai.

**Validates: Requirements 3.13, 3.14**

### Property 24: Red_Flag selalu membawa Citation provisi yang dilanggar

Untuk setiap Finding yang dipersistensi dengan Red_Flag, provisi yang dinilai dilanggar (dibandingkan pada nomor ternormalisasi, tahun, dan Pasal) termasuk dalam Citation Finding tersebut; bila tidak, Finding tersebut adalah Yellow_Flag dengan `no_legal_basis` dan entri audit `finding.red_flag_downgraded`.

**Validates: Requirements 13.2**

### Property 25: Perda hanya dari wilayah domisili para pihak

Untuk setiap analisis, setiap bukti dan Citation berjenis Perda memiliki Wilayah yang sama (tingkat dan nama) dengan salah satu wilayah Domisili_Para_Pihak; bila domisili tidak ditentukan, tidak ada bukti maupun Citation berjenis Perda.

**Validates: Requirements 12.9, 12.10, 13.8**

### Property 26: Rekaman Dicabut tidak pernah menjadi bukti

Untuk setiap analisis yang dimulai setelah sebuah Regulation_Document bernilai Dicabut, tidak ada chunk dari rekaman tersebut yang muncul dalam bukti yang diberikan kepada judge.

**Validates: Requirements 2.7**

### Property 27: Status per Pasal tidak pernah lebih ringan dari sumbernya

Untuk setiap pasangan (`validity_status`, `status_pasal`) dari Aturan_MCP, Status yang disimpan adalah yang paling parah di antara keduanya menurut Dicabut > Diubah > Aktif.

**Validates: Requirements 3.15**

### Property 28: Citation unik per provisi

Untuk setiap Finding (dan setiap Redline), tidak ada dua Citation dengan (jenis, nomor ternormalisasi, tahun, Pasal, Ayat) yang sama.

**Validates: Requirements 14.7**

## Error Handling
<!-- Penanganan Error -->

Strategi penanganan error dirancang agar kegagalan bersifat terlokalisasi, state tidak rusak, dan setiap kegagalan material terekam di Audit_Log.

### Parsing & OCR (Kebutuhan 8, 9)
- Format tidak didukung, nol byte, >50 MB, password-protected, atau corrupted → tolak upload, tidak membuat rekaman, kembalikan pesan beralasan.
- OCR confidence <80% → tandai halaman low-confidence (bukan kegagalan fatal).
- Tidak ada teks terekstraksi atau tidak ada struktur tingkat Pasal → buang output parsial, kembalikan error parsing yang mengidentifikasi dokumen; tidak mengembalikan set Clause parsial.

### Legal_Knowledge_API — Aturan.org MCP (Kebutuhan 3)
- Tidak tersedia / error / timeout 30 detik → retry hingga 3 kali; bila tetap gagal, fallback melanjutkan evaluasi Clause berbasis Knowledge_Base yang ada tanpa error fatal; catat kegagalan ke Audit_Log.
- Rate limit ≤1 pemanggilan/detik per akun (satu batch = satu slot scheduler); timeout ≤30 detik dipaksakan oleh client.
- `baca_isi_pasal_batch` dapat berhasil sebagian → hanya item ber-`ok` dipakai; item gagal tidak dianggap terbaca dan tidak dijadikan Citation.
- `regulation_id` tidak tersedia / insufficient_credit → jangan mengarang bunyi Pasal; ulang discovery atau nyatakan dasar belum cukup.
- Metadata wajib hilang pada respons → tandai memerlukan pelengkapan, bukan gagal total.
- Penyimpanan hasil gagal → buang parsial, jangan index, lanjut sisa batch, catat kegagalan.
- `ok=false` dengan kode `upstream_unavailable` atau pesan kredit tidak cukup → diperlakukan sebagai kegagalan (retry, lalu fallback); hasil fallback tidak di-cache sehingga run berikutnya mencoba live lagi. Akibat pada klasifikasi: Clause tanpa Citation menjadi Yellow_Flag + `no_legal_basis` (bukan Green).
- Kegagalan cache (tulis/baca) tidak pernah menggagalkan analisis.

### Ekstraksi Domisili (Kebutuhan 12.9)
- Pemanggilan LLM gagal atau domisili tidak ditemukan → `ContractJurisdiction(determined=False)`; analisis berlanjut tanpa Perda.

### Embedding & Indexing (Kebutuhan 5)
- Dense embedding gagal untuk sebuah chunk → abaikan chunk itu dari Hybrid_Search_Index, biarkan index tidak berubah untuk chunk tsb, catat error.
- Tidak ada batas Pasal/Ayat yang dapat di-parse → tolak dokumen, tidak menambah chunk, catat error hierarki.

### Evaluasi Klausa & Grounding (Kebutuhan 12, 14)
- Evaluasi satu Clause gagal → catat temuan error untuk Clause itu, lanjutkan sisa Clause, pertahankan temuan sebelumnya.
- Referensi Citation tak teresolusi → suppress referensi + catat ke Audit_Log; Red tanpa Citation → Yellow (audit `finding.red_flag_downgraded`); Green tanpa Citation → Yellow (audit `finding.green_flag_unverified`).
- Pembuatan Redline gagal → audit `redline.generation_failed`, Finding tetap.

### Ekspor Laporan (Kebutuhan 19)
- Review belum lengkap → tolak ekspor dengan indikasi error, tanpa menghasilkan file.
- Pembuatan Audit_Report gagal setelah permintaan valid → indikasi error "ekspor tidak selesai", pertahankan dokumen dan hasil analisis tanpa perubahan.

### Kerahasiaan / ZDR (Kebutuhan 21)
- ZDR tidak dapat dikonfirmasi (`LLM_ZERO_DATA_RETENTION_CONFIRMED=false`) → blokir transmisi tugas tersebut, kembalikan error, pertahankan Contract_Document pra-transmisi. Gejalanya: setiap Clause menjadi Finding error ("Analisis selesai: N klausa, N gagal"). Periksa setelan ini sebelum men-debug hal lain.

### Audit_Log (Kebutuhan 16, 22)
- Penulisan Audit_Log gagal → tolak event yang mengoriginasi (termasuk modifikasi hasil analisis via Dashboard), pertahankan keadaan pra-event, kembalikan indikasi error.
- Upaya modifikasi/penghapusan entri → ditolak dengan error immutability.

### Otorisasi (Kebutuhan 6, 7, 18, 21)
- Permintaan tak terautentikasi/tak berwenang → tolak, pertahankan state, kembalikan pesan "autentikasi diperlukan" atau "otorisasi tidak mencukupi" tanpa mengungkap konten.

## Testing Strategy
<!-- Strategi Pengujian -->

Pendekatan pengujian bersifat berlapis dan komplementer: unit test untuk contoh konkret dan edge case, integration test untuk integrasi dan perilaku layanan eksternal, serta property-based test untuk property kebenaran universal.

### Unit Testing
- Validasi format/ukuran file, enum Status, pemetaan taksonomi Document_Category, pembentukan snippet pencarian, dan pembangunan payload Citation.
- Edge case: OCR confidence pada batas (79/80/81 persen), Clause kosong, dokumen tanpa Ayat, filter tanpa hasil.
- Fokus pada contoh spesifik dan kondisi error; hindari menduplikasi cakupan property test.

### Integration Testing
- Legal_Knowledge_API (Aturan.org MCP): mock server MCP untuk memverifikasi autentikasi API Key Bearer (dan API Key tidak di-log), kontrak lima MCP_Tool, read-before-cite (Citation hanya setelah `baca_isi_pasal`), no-fabrication Regulation_Id, partial-success `baca_isi_pasal_batch` (≤20 item), rate limit ≤1 pemanggilan/detik, timeout 30 detik, retry ≤3, fallback ke Knowledge_Base, update Status, dan logging siklus (Kebutuhan 3). Ini adalah pemanggilan MCP berbasis AI — bukan crawling — sehingga diuji via kontrak klien/tool, bukan ekstraksi halaman web.
- Pipeline end-to-end alur review (upload → parse → analyze → redline → review → export) pada 1–3 dokumen representatif.
- ZDR enforcement terhadap Vertex AI (confirmed vs unconfirmed).
- Konektor Vertex AI dengan transport palsu: thinking config (enabled/disabled/level/budget), metering token (input, output + thoughts).
- Revised_Document: buka hasil .docx di Microsoft Word (COM, read-only) untuk memverifikasi jumlah revisi/komentar dan format (coret merah, highlight kuning); jangan menyentuh instance Word milik User.

### Menjalankan Test
- `cd backend; .venv\Scripts\python.exe -m pytest -q -p no:cacheprovider` (≈920 test). Dua test lama di `tests/test_review_service.py` (`test_get_review_completed_renders_aligned_rows_and_is_final`, `test_endpoint_get_review_success`) gagal karena fake fetcher tidak punya `get_citation_source_file_ref` dan di-deselect.

### Property-Based Testing
- Gunakan library property-based testing untuk bahasa target (mis. Hypothesis untuk Python); jangan implementasi PBT dari nol.
- Setiap Correctness Property (Property 1–28) diimplementasikan dengan **satu** property-based test, minimal **100 iterasi** per test.
- Setiap test diberi tag yang mereferensikan property desain dengan format:
  `# Feature: legal-document-review, Property {number}: {property_text}`
- Prioritas tinggi pada Property 1 (guardrail Citation/grounding), Property 3 (satu Risk_Classification), Property 5 (invarian Approved_Document), Property 20 (append-only Audit_Log), dan Property 21 (ZDR), karena mewakili jaminan kepatuhan dan kerahasiaan inti.

### Retrieval Quality Evaluation (Kebutuhan 5.9)
- Jalankan hybrid retrieval (dense + BM25) diikuti cross-encoder reranking pada evaluation set retrieval peraturan yang ditetapkan; assert recall ≥90% (proporsi query evaluasi yang provisi yang diharapkannya muncul pada result set). Jalankan sebagai regression gate pada perubahan model/index.

### Performance / Latency Testing (Kebutuhan 8.1, 8.2, 11.1, 12.5, 19.1)
- Parsing .docx/.pdf ≤60 detik untuk file ≤50 MB.
- Analisis end-to-end ≤180 detik untuk dokumen standar 10–20 halaman.
- Perbandingan dua dokumen ≤60 detik; ekspor Audit_Report ≤30 detik.
- Jalankan pada dokumen representatif; assert ambang; pantau regresi.

### Security / RBAC & Confidentiality Testing (Kebutuhan 6, 7, 18, 21, 22)
- Uji matriks otorisasi: permintaan tak terautentikasi/tak berwenang ke Contract_Document, Precedent internal, repositori, validasi, dan Redline harus ditolak tanpa kebocoran konten.
- Uji immutability Audit_Log (upaya modify/delete) dan ketahanan jalur event terhadap kegagalan tulis log.
- Uji ZDR per-tugas: tidak ada konten Contract_Document dikirim ke Vertex AI saat ZDR tak terkonfirmasi.

### Human-in-the-Loop & Advisory (Kebutuhan 17, 23)
- Verifikasi pemberitahuan advisory hadir pada tampilan hasil dan pada halaman pertama Audit_Report, serta tidak dapat ditutup (dismiss) selama hasil ditampilkan.
- Verifikasi Analysis_Engine tidak pernah menetapkan status validasi secara otomatis; seluruh transisi dipicu tindakan User.
