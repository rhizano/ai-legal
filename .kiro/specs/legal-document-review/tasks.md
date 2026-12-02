# Implementation Plan: AI-Powered Legal Document Review & Compliance Checker

> Rencana Implementasi (Tasks)

## Overview
<!-- Ikhtisar -->

Rencana ini menerjemahkan `design.md` menjadi serangkaian tugas coding inkremental untuk membangun sistem Human-in-the-Loop berbasis RAG bagi yurisdiksi Indonesia. Tech stack saat ini: **Python + FastAPI** (backend/orkestrasi), **Vue 3 + Vite + PrimeVue** (frontend, satu aplikasi di `frontend/`), **PostgreSQL + pgvector** (penyimpanan relasional + vektor + full-text/BM25 untuk Hybrid_Search_Index), **Vertex AI** (satu-satunya penyedia, on-cloud, Zero-Data Retention) untuk LLM/embedding, **Aturan.org MCP** sebagai satu-satunya Legal_Knowledge_API, dan antarmuka **cross-encoder reranker** (penyedia live belum tersambung; fallback combined score).

> **Sinkronisasi (November 2026):** tugas 1–28 adalah rencana awal; beberapa detailnya telah digantikan (lihat catatan "Digantikan" pada tugas terkait). Tugas 29–44 mencatat pekerjaan yang sudah diimplementasikan setelahnya, dan tugas 45 berisi pekerjaan terbuka.

Urutan tugas: fondasi (skema data, migrasi, skeleton proyek) → penyimpanan & Audit_Log → auth/RBAC → alur pengetahuan (ingestion, Legal_Knowledge_API via Aturan.org MCP, Indexer) → alur review (parsing, analisis, risk, guardrail, redline) → fitur lanjutan (perbandingan, dashboard, ekspor) → integrasi & pengujian menyeluruh. Setiap langkah dibangun di atas langkah sebelumnya dan diakhiri dengan wiring ke komponen yang sudah ada.

Konvensi: nama entitas ber-underscore (Knowledge_Base, Contract_Document, Analysis_Engine, Hybrid_Search_Index, Legal_Knowledge_API (Aturan.org MCP), Approved_Document, Precedent, Document_Category, Audit_Log) dipertahankan konsisten dengan `requirements.md` dan `design.md`.

## Tasks

- [x] 1. Siapkan skeleton proyek dan fondasi konfigurasi
  - Buat struktur direktori monorepo: `backend/` (FastAPI, Python) dan `frontend/` (React/Next.js); konfigurasikan dependency manager (Poetry/uv untuk Python, npm/pnpm untuk Node).
  - Buat modul konfigurasi aplikasi (environment, mode on-cloud vs on-prem, koneksi PostgreSQL, endpoint LLM/embedding) dan setup kerangka testing (pytest + Hypothesis untuk Python, Vitest/Jest untuk frontend).
  - Buat skeleton FastAPI app dengan health-check endpoint dan dependency injection untuk sesi database.
  - _Requirements: 21.3_

- [x] 2. Definisikan skema data dan migrasi database (PostgreSQL + pgvector)
  - [x] 2.1 Aktifkan ekstensi pgvector dan buat migrasi dasar
    - Tulis migrasi (Alembic) untuk mengaktifkan ekstensi `vector` dan `pg_trgm`/`tsvector` untuk full-text/BM25.
    - _Requirements: 5.5_
  - [x] 2.2 Implementasikan model data inti Knowledge_Base
    - Definisikan tabel/ORM model untuk Regulation_Document, Legal_Article, Precedent, Approved_Document, Document_Category/Taxonomy sesuai Data Models pada design.
    - Sertakan field metadata wajib, `metadata_incomplete`, `missing_fields[]`, `canonical_id`, `source`, `status` enum {Aktif, Diubah, Dicabut}, `index_type` untuk Approved_Document.
    - _Requirements: 1.1, 1.2, 2.1, 4.1, 7.1_
  - [x] 2.3 Implementasikan model data alur review
    - Definisikan tabel/ORM untuk Contract_Document, Clause, Finding, Citation, Redline, Legal_Knowledge_API Config, User & Role.
    - Sertakan enum clause_type, risk_classification, parse_status, review_status, validation_status, serta FK Clause→Contract_Document dan Finding→Clause (tepat satu Finding per Clause).
    - _Requirements: 8.1, 9.3, 12.1, 13.1, 14.1, 15.1, 18.1_
  - [ ]* 2.4 Tulis unit test untuk constraint model dan enum
    - Uji constraint enum Status peraturan dan clause_type menolak nilai di luar himpunan.
    - _Requirements: 2.2, 9.4_

- [x] 3. Implementasikan Audit_Log append-only sebagai fondasi lintas-komponen
  - [x] 3.1 Implementasikan repository Audit_Log
    - Tulis `append(entry) -> {entry_id}` dengan unique id, event_type, actor, resource_ref, previous_value, new_value, timestamp berpresisi milidetik.
    - Tegakkan immutability di layer DB (trigger/grant) dan aplikasi: tolak UPDATE/DELETE dengan error immutability; tolak event asal bila penulisan log gagal; retensi ≥2555 hari sebagai kebijakan skema.
    - _Requirements: 22.1, 22.2, 22.3, 22.4, 22.5, 22.6, 22.7_
  - [ ]* 3.2 Tulis property-based test untuk append-only Audit_Log
    - **Property 20: Audit_Log bersifat append-only dan immutable**
    - **Validates: Requirements 22.4, 22.5**

- [x] 4. Implementasikan Auth & RBAC
  - [x] 4.1 Implementasikan autentikasi dan middleware otorisasi
    - Tulis `authorize(user, action, resource) -> Decision{allow|deny, reason}` dan middleware yang membungkus endpoint domain.
    - Dukung peran Legal/Finance/Tax serta peran operasional; penolakan mengembalikan "autentikasi diperlukan"/"otorisasi tidak mencukupi" tanpa mengungkap konten.
    - _Requirements: 6.7, 7.6, 18.1, 18.7, 21.4, 21.5_
  - [ ]* 4.2 Tulis property-based test untuk kontrol akses
    - **Property 22: Kontrol akses tidak mengungkap konten tanpa otorisasi**
    - **Validates: Requirements 6.7, 7.6, 18.7, 21.5**

- [x] 5. Implementasikan Ingestion_Engine (ingestion manual peraturan & artikel)
  - [x] 5.1 Implementasikan validasi upload dan penyimpanan rekaman
    - Tulis `POST /ingestion/regulations` dan `POST /ingestion/articles`: validasi format didukung & ukuran ≤50 MB, simpan ke Knowledge_Base + object storage, kembalikan konfirmasi dengan id.
    - Tolak format tak didukung tanpa membuat rekaman; ekstrak metadata (Jenis/Nomor/Tahun) dan tandai rekaman memerlukan pelengkapan bila tak dapat ditentukan.
    - _Requirements: 1.1, 1.2, 1.3, 1.4_
  - [x] 5.2 Implementasikan deteksi duplikat dan metadata & version control
    - Deteksi duplikat via Jenis+Nomor+Tahun → notifikasi duplikat, pertahankan rekaman lama, tanpa rekaman kedua.
    - Catat field metadata wajib + hierarkis (Bab/Pasal/Ayat); tandai tidak lengkap dengan daftar field hilang; batasi Status ke {Aktif, Diubah, Dicabut}.
    - Tulis `PATCH /regulations/{id}/status` yang mencatat User/Status lama/baru/timestamp ke Audit_Log.
    - _Requirements: 1.5, 2.1, 2.3, 2.4, 2.5, 2.6_
  - [ ]* 5.3 Tulis property-based test untuk penandaan metadata tidak lengkap
    - **Property 14: Penandaan metadata tidak lengkap akurat**
    - **Validates: Requirements 1.3, 2.1, 2.3, 3.7, 7.1**
  - [ ]* 5.4 Tulis property-based test untuk dedup dan enum Status
    - **Property 15: Dedup tidak pernah membuat rekaman kedua** dan **Property 16: Status peraturan dibatasi pada enum yang sah**
    - **Validates: Requirements 1.5, 3.5, 2.2**

- [x] 6. Implementasikan Indexer & Hybrid_Search_Index
  - [x] 6.1 Implementasikan hierarchy-aware chunking
    - Tulis chunker: satu chunk per Ayat (satu chunk per Pasal bila tanpa Ayat), lampirkan identifier Pasal/Ayat; tandai Ayat "tidak ada" bila tak ada.
    - Tolak dokumen tanpa batas Pasal/Ayat yang dapat di-parse (tanpa menambah chunk) dan catat error hierarki.
    - _Requirements: 5.1, 5.2, 5.3, 5.4_
  - [x] 6.2 Implementasikan embedding dan penulisan ke Hybrid_Search_Index
    - Buat dense embedding (Vertex AI on-cloud atau Ollama on-prem) + representasi BM25/tsvector; tulis ke pgvector + full-text index.
    - Gagal embedding sebuah chunk → abaikan chunk itu, index tak berubah, catat error.
    - _Requirements: 5.5, 5.6_
  - [x] 6.3 Implementasikan query retrieval hybrid
    - Tulis `retrieve(query, k=50)`: combined score = weighted sum dense + BM25; kembalikan ≤50 kandidat terurut menurun; <50 bila lebih sedikit cocok.
    - _Requirements: 5.7, 5.8_
  - [ ]* 6.4 Tulis property-based test untuk chunking dan retrieval
    - **Property 9: Chunking sadar hierarki memetakan satu chunk per Ayat/Pasal dengan identifier** dan **Property 10: Retrieval dibatasi 50 dan terurut menurun**
    - **Validates: Requirements 5.1, 5.3, 5.4, 5.7, 5.8**

- [x] 7. Implementasikan Legal_Knowledge_API Integration — Aturan.org MCP client
  - [x] 7.1 Implementasikan konfigurasi dan validasi Legal_Knowledge_API (Aturan.org MCP)
    - Tulis `POST /integrations/legal-knowledge-api/config`: field endpoint (default `https://mcp.aturan.org/mcp`) + `api_key`; validasi URL well-formed + API Key tidak kosong; simpan API Key sebagai secret (tidak ditampilkan kembali, tidak di-log); kembalikan konfirmasi; tolak bila tidak valid tanpa menyimpan.
    - _Requirements: 3.1, 3.2_
  - [x] 7.2 Implementasikan MCP client dan tool discovery/read dengan rate limit, timeout, retry
    - Tulis MCP client (Streamable HTTP) yang mengirim `Authorization: Bearer <API_KEY>` tanpa mencatat API Key; bungkus lima MCP_Tool: `cari_peraturan_terkait`, `cari_pasal_terkait`, `cari_judul_peraturan`, `baca_isi_pasal`, `baca_isi_pasal_batch`.
    - Tulis `discoverForClause(clauseContext)` (query semantik ≥3 kata, 1–2.000 karakter) → kandidat regulasi/Pasal + `regulation_id`; `readPasal`/`readPasalBatch` (≤20 item, periksa `ok` per item) untuk read-before-cite; jangan merekayasa/menebak `regulation_id`, ulang discovery bila `regulation_id` tak tersedia.
    - Rate limit default ≤1 pemanggilan/detik per akun (satu batch = satu slot), timeout ≤30 detik, retry ≤3; fallback ke Knowledge_Base yang ada tanpa error fatal; catat kegagalan ke Audit_Log.
    - _Requirements: 3.3, 3.4, 3.5, 3.6, 3.8, 3.10_
  - [x] 7.3 Implementasikan penyimpanan hasil, dedup, update Status, dan sync cycle
    - Petakan Pasal yang telah dibaca (bunyi norma dari `baca_isi_pasal`/batch) + identitas regulasi menjadi Regulation_Document/Legal_Article dengan metadata; tandai memerlukan pelengkapan bila field hilang; dedup via Jenis+Nomor+Tahun atau Regulation_Id/identifier kanonik.
    - Update Status (Diubah/Dicabut) dari sumber + catat ke Audit_Log; teruskan hasil sukses ke Indexer; hasil gagal → buang parsial, jangan index, lanjut sisa batch, catat kegagalan.
    - Tulis `runKnowledgeSyncCycle()` yang mencatat endpoint, daftar MCP_Tool, new/updated/skipped/failures, timestamp milidetik ke Audit_Log (tanpa API Key).
    - _Requirements: 3.7, 3.9, 3.11, 3.12, 3.13, 3.14_
  - [ ]* 7.4 Tulis integration test untuk perilaku Aturan.org MCP client
    - Mock server MCP untuk memverifikasi autentikasi API Key Bearer (API Key tidak di-log), kontrak lima MCP_Tool, read-before-cite, no-fabrication `regulation_id`, partial-success `baca_isi_pasal_batch` (≤20 item), rate limit ≤1 pemanggilan/detik, timeout 30 detik, retry ≤3, fallback, update Status, dan logging siklus.
    - _Requirements: 3.2, 3.4, 3.5, 3.6, 3.8, 3.10, 3.11, 3.12_
  - [ ]* 7.5 Tulis property-based test untuk resiliensi batch penyimpanan
    - **Property 23: Penyimpanan hasil Legal_Knowledge_API (Aturan.org MCP) yang gagal tidak di-index dan tidak menghentikan sisa batch**
    - **Validates: Requirements 3.13, 3.14**
  - [x] 7.6 Sambungkan transport MCP Streamable HTTP live ke Aturan.org
    - Tulis `app/services/mcp_http_transport.py` (`HttpMcpTransport`) yang mengimplementasikan seam `McpTransport`: handshake `initialize` (negosiasi `Mcp-Session-Id`, `notifications/initialized`), `tools/call` JSON-RPC 2.0, `Accept: application/json, text/event-stream` (parse JSON maupun satu frame SSE), unwrap `result.structuredContent`/`content[].text`; `Authorization: Bearer <API_KEY>` di tiap request dan tidak pernah di-log; stdlib `urllib` (tanpa dependensi baru); error → `McpError`, timeout → `McpTimeoutError`.
    - Tulis `app/services/legal_knowledge_mcp_factory.py` (`build_mcp_client`/`build_clause_fetcher`) yang membangun `MCPClient` live dari config tersimpan (endpoint + api_key) atau `None` bila belum dikonfigurasi; wire `analyze_contract` agar memakai fetcher live saat `fetcher is None` dan config tersedia (opt-in, kegagalan non-fatal → fallback ke Knowledge_Base).
    - _Requirements: 3.2, 3.3, 3.4, 3.8, 3.10_

- [x] 8. Checkpoint - Pastikan fondasi pengetahuan lulus uji
  - Ensure all tests pass, ask the user if questions arise.

- [x] 9. Implementasikan Approved_Document pattern & Precedent
  - [x] 9.1 Implementasikan penyimpanan dan indexing Approved_Document
    - Tulis `POST /approved-documents` (hanya User berwenang): simpan + metadata (Judul, Document_Category, Tanggal Approval, Pihak); otorisasi kurang → tolak tanpa mengubah Knowledge_Base; metadata hilang → tandai tidak lengkap.
    - Index Approved_Document via Indexer sebagai entri `index_type=approved_pattern` yang terbedakan dari Regulation_Document; catat tindakan ke Audit_Log.
    - _Requirements: 4.1, 4.2, 4.3, 4.4, 4.10_
  - [x] 9.2 Implementasikan penyimpanan dan pencarian Precedent
    - Tulis `POST /precedents` dan `GET /precedents/search`: catat metadata (Judul/Tanggal/Pihak/Kategori), tandai tidak lengkap bila hilang; retrieval ≤50 via Hybrid_Search_Index terurut relevansi; sertakan Judul + identifier unik; tolak akses tak berwenang tanpa mengungkap konten; catat ke Audit_Log.
    - _Requirements: 7.1, 7.2, 7.3, 7.6, 7.7_
  - [x] 9.3 Implementasikan pattern matching Approved_Document & asosiasi Precedent
    - Tulis `matchApprovedPattern(clause)` dan `findPrecedents(clause)`: cocok → tandai "konsisten dengan dokumen final sebelumnya" tanpa mengubah Risk_Classification dan tanpa menaikkan prioritas; tak ada pattern → lanjut normal tanpa error; tak ada Precedent → nyatakan tidak ditemukan tanpa rekayasa; jangan jadikan Approved_Document sebagai Citation.
    - _Requirements: 4.5, 4.6, 4.7, 4.8, 4.9, 7.4, 7.5_
  - [ ]* 9.4 Tulis property-based test untuk invarian Approved_Document
    - **Property 5: Kecocokan Approved_Document tidak mengubah Risk_Classification** dan **Property 6: Approved_Document tidak pernah menjadi Citation**
    - **Validates: Requirements 4.6, 4.8, 4.7, 14.3**

- [x] 10. Implementasikan Knowledge Management & Repository Search
  - [x] 10.1 Implementasikan pencarian repositori dengan filter dan pagination
    - Tulis `GET /knowledge/search?q=&filters=&page=`: hybrid keyword + semantik, ≤20 hasil/halaman terurut relevansi, filter metadata (Jenis/Tahun/Status/kategori/topik), snippet + identifikasi sumber, pagination mempertahankan urutan; tanpa hasil → indikasi eksplisit; tak terautentikasi → tolak tanpa mengungkap entri/snippet; catat query ke Audit_Log.
    - _Requirements: 6.1, 6.2, 6.3, 6.5, 6.6, 6.7, 6.8_
  - [x] 10.2 Implementasikan reusable clause library
    - Tulis `POST /knowledge/clauses`: simpan klausa standar/template sebagai entri yang dapat di-retrieve pada pencarian berikutnya.
    - _Requirements: 6.4_

- [x] 11. Implementasikan Contract_Parser (upload, parsing, OCR)
  - [x] 11.1 Implementasikan upload dan validasi Contract_Document
    - Tulis `POST /contracts`: terima .docx/.pdf ≤50 MB; tolak format lain + daftar format didukung; tolak nol byte/>50 MB/password-protected/corrupted + alasan.
    - *Digantikan:* upload kini hanya menerima .docx (`contract_upload.SUPPORTED_EXTENSIONS`); .pdf/.doc ditolak 415 (Kebutuhan 8.5; 8.2–8.4 ditangguhkan).
    - _Requirements: 8.5, 8.6_
  - [x] 11.2 Implementasikan parsing layout-aware dan OCR
    - Tulis `parse(file) -> DocumentTree`: parsing .docx/.pdf ≤60 detik mempertahankan hierarki (Vertex AI multimodal on-cloud atau Ollama on-prem); OCR untuk halaman tanpa text layer; confidence <80% → tandai low-confidence; tanpa teks terekstraksi → buang parsial, kembalikan kegagalan parsing.
    - _Requirements: 8.1, 8.2, 8.3, 8.4, 8.7_

- [x] 12. Implementasikan segmentasi dan klasifikasi Clause
  - [x] 12.1 Implementasikan representasi hierarkis dan segmentasi partisi
    - Tulis `segment(tree) -> Clause[]`: node Judul/Pasal/poin berhuruf/Tabel mempertahankan urutan & nesting; tiap Pasal + poin subordinat → tepat satu Clause tanpa teks terabaikan/terduplikasi; tanpa struktur Pasal → hentikan, tanpa Clause parsial, kembalikan error.
    - _Requirements: 9.1, 9.2, 9.6_
  - [x] 12.2 Implementasikan klasifikasi clause-type
    - Beri tepat satu clause-type dari {Confidentiality, Limitation of Liability, Rights and Obligations, Termination, Dispute Resolution}; tak dikenali → Unclassified dan pertahankan dalam output.
    - _Requirements: 9.3, 9.4, 9.5_
  - [ ]* 12.3 Tulis property-based test untuk segmentasi dan clause-type
    - **Property 11: Segmentasi klausa adalah partisi teks sumber** dan **Property 12: Setiap Clause memiliki tepat satu clause-type**
    - **Validates: Requirements 9.2, 9.3, 9.4, 9.5**

- [x] 13. Implementasikan Document Classification & Storage Recommendation
  - [x] 13.1 Implementasikan rekomendasi Document_Category dan lokasi penyimpanan
    - Tulis `recommendCategory(contract)`: rekomendasikan tepat satu Document_Category + lokasi library + skor keyakinan 0–100%; confidence <70% → tandai review manual tanpa penetapan otomatis.
    - _Requirements: 10.1, 10.2, 10.3, 10.4_
  - [x] 13.2 Implementasikan penerapan pilihan User dan konfigurasi taksonomi
    - Tulis `PATCH /contracts/{id}/category` (terima/koreksi, catat Audit_Log nilai lama/baru) dan `POST/PATCH/DELETE /taxonomy/categories` untuk User berwenang.
    - _Requirements: 10.5, 10.6, 10.7_

- [x] 14. Checkpoint - Pastikan parsing & klasifikasi dokumen lulus uji
  - Ensure all tests pass, ask the user if questions arise.

- [x] 15. Implementasikan Reranking_Engine dan Analysis_Engine clause-by-clause RAG
  - [x] 15.1 Implementasikan Reranking_Engine
    - Tulis `rerank(clause, candidates[])` menggunakan cross-encoder yang mengurutkan ulang kandidat retrieval berdasarkan relevansi terhadap Clause.
    - _Requirements: 12.2_
  - [x] 15.2 Implementasikan orkestrasi evaluasi klausa demi klausa
    - Tulis `POST /contracts/{id}/analyze` dan `evaluateClause(clause)`: retrieve 1–50 kandidat → rerank → opsional panggil Legal_Knowledge_API (Aturan.org MCP; baca bunyi Pasal sebelum dijadikan dasar/Citation); satu Finding per Clause mereferensikan chunk hasil rerank; evaluasi satu Clause gagal → catat Finding error, lanjut sisa, pertahankan Finding sebelumnya; target ≤180 detik untuk 10–20 halaman.
    - _Requirements: 12.1, 12.3, 12.4, 12.5_
  - [ ]* 15.3 Tulis integration test latensi analisis end-to-end
    - Assert analisis dokumen standar 10–20 halaman selesai ≤180 detik pada dokumen representatif.
    - _Requirements: 12.5_

- [x] 16. Implementasikan Risk Classification dan Citation/Grounding Guardrails
  - [x] 16.1 Implementasikan klasifikasi risiko dengan precedence Red_Flag
    - Tulis `classify(clause, rerankedEvidence)`: tepat satu Risk_Classification; konflik provisi wajib → Red_Flag + Citation eksak; ambigu/tidak standar → Yellow_Flag; sesuai → Green_Flag; tanpa peraturan relevan → bukan Green_Flag + "tidak ada dasar hukum"; Red & Yellow terpenuhi → Red_Flag.
    - _Requirements: 13.1, 13.2, 13.3, 13.4, 13.5, 13.6_
  - [x] 16.2 Implementasikan guardrail Citation anti-halusinasi dan grounding yurisdiksi
    - Tulis `enforceCitations(finding)`: Citation memuat jenis+nomor+tahun+Pasal (+Ayat bila disebut), dibatasi ke rekaman Knowledge_Base; referensi tak teresolusi → suppress + catat ke Audit_Log; tanpa peraturan relevan → nyatakan tanpa dasar hukum tanpa Citation; rekaman Diubah/Dicabut → pertahankan + tandai Status; Dicabut dikecualikan dari analisis baru; grounding dibatasi yurisdiksi Indonesia.
    - _Requirements: 14.1, 14.2, 14.3, 14.4, 14.5, 23.4, 23.5_
  - [ ]* 16.3 Tulis property-based test untuk klasifikasi risiko dan dasar hukum
    - **Property 3: Setiap Clause mendapat tepat satu Risk_Classification dengan precedence Red_Flag** dan **Property 4: Tanpa dasar hukum relevan tidak pernah Green_Flag**
    - **Validates: Requirements 13.1, 13.6, 13.5, 14.2**
  - [ ]* 16.4 Tulis property-based test untuk guardrail Citation dan grounding
    - **Property 1: Setiap Citation teresolusi ke rekaman Knowledge_Base**, **Property 2: Grounding dibatasi yurisdiksi Indonesia**, dan **Property 7: Citation menandai Status Diubah/Dicabut dan Dicabut dikecualikan dari analisis baru**
    - **Validates: Requirements 14.3, 14.4, 23.4, 23.5, 14.5, 2.5**

- [x] 17. Implementasikan Redline Generator
  - [x] 17.1 Implementasikan pembuatan Redline untuk Red_Flag/Yellow_Flag
    - Tulis `generateRedline(clause, finding)`: hasilkan Redline untuk Clause Red/Yellow; sajikan frasa asli lengkap (immutable) + usulan amendemen side-by-side; lampirkan Citation pendukung bila ter-grounding; tanpa dasar hukum → tandai tanpa Citation.
    - _Requirements: 15.1, 15.2, 15.3, 15.4, 15.5_
  - [ ]* 17.2 Tulis property-based test untuk integritas frasa asli Redline
    - **Property 8: Redline untuk Red/Yellow mempertahankan frasa asli tanpa perubahan**
    - **Validates: Requirements 15.1, 15.2, 15.3**

- [x] 18. Implementasikan Document Comparison & deteksi inkonsistensi
  - [x] 18.1 Implementasikan perbandingan dua Contract_Document
    - Tulis `POST /contracts/compare`: keduanya tersegmentasi, ≤60 detik; diff per-Clause {Ditambahkan, Dihapus, Diubah}; deteksi kategori klausa standar yang hilang; side-by-side selaras; salah satu belum di-parse → tolak tanpa hasil parsial; catat Audit_Log saat mulai.
    - _Requirements: 11.1, 11.2, 11.3, 11.5, 11.6, 11.7_
  - [x] 18.2 Implementasikan deteksi inkonsistensi internal
    - Tulis `detectInconsistencies(doc)`: laporkan pasangan Clause dengan istilah terdefinisi bertentangan atau cross-reference ke Clause tak ada, identifikasi Clause terlibat.
    - _Requirements: 11.4_
  - [ ]* 18.3 Tulis property-based test untuk klasifikasi diff
    - **Property 13: Klasifikasi diff perbandingan konsisten dengan operasi**
    - **Validates: Requirements 11.2**

- [x] 19. Implementasikan privasi data / Zero-Data Retention enforcement
  - [x] 19.1 Implementasikan ZDR guard pada konektor LLM
    - Tulis konektor yang hanya mentransmisikan konten Contract_Document ke layanan on-cloud (Gemini/Vertex AI) bila ZDR terkonfirmasi; tak terkonfirmasi → blokir transmisi, kembalikan error, pertahankan dokumen pra-transmisi; mode on-prem via Ollama memproses tanpa mengirim ke layanan eksternal.
    - _Requirements: 21.1, 21.2, 21.3_
  - [ ]* 19.2 Tulis property-based test untuk ZDR
    - **Property 21: Zero-Data Retention ditegakkan sebelum transmisi**
    - **Validates: Requirements 21.1, 21.2**
  - [x] 19.3 Tambahkan opsi penyedia LLM on-cloud DeepSeek
    - *Digantikan oleh tugas 46:* DeepSeek telah dihapus.
    - Tambah `LLM_CLOUD_PROVIDER` {vertex_ai | deepseek} dan setelan `LLM_DEEPSEEK_*` (base_url, api_key rahasia, model, embedding_model) di config + `.env.example`; DeepSeek untuk tugas teks (analisis/klasifikasi klausa), bukan parsing/OCR (bukan multimodal).
    - Tambah `DeepSeekRiskJudgmentProvider` dan pilih via `get_risk_judgment_provider` saat on_cloud + `cloud_provider=deepseek`; transmisi konten tetap melalui guard ZDR (tak terkonfirmasi → blokir) apa pun penyedianya; API key tidak di-log.
    - _Requirements: 21.1, 21.2_
  - [x] 19.4 Tambahkan Gemini API + pemilihan penyedia LLM/embedding independen dengan ZDR per-tugas
    - *Digantikan oleh tugas 29:* Gemini API dan Ollama telah dihapus; `ModelProvider` hanya {vertex_ai, deepseek}. Pemilihan penyedia independen dan ZDR per-tugas tetap berlaku.
    - Tambah enum `ModelProvider` {vertex_ai, gemini_api, deepseek, ollama} dan setelan `LLM_PROVIDER` + `EMBEDDING_PROVIDER` independen (default dari `deployment_mode`); tambah setelan Gemini API (`LLM_GEMINI_API_*`: base_url, api_key rahasia, model, embedding_model) yang berbeda dari Vertex (tanpa project/location GCP) di config + `.env.example`.
    - Buat `Settings.resolved_llm_provider` / `resolved_embedding_provider` dan `transmission_allowed_for(provider)` (ZDR per-tugas: cloud butuh ZDR, ollama selalu lokal); wire `get_risk_judgment_provider` ke `resolved_llm_provider` dan `get_embedding_provider` ke `resolved_embedding_provider`; tambah `GeminiApiRiskJudgmentProvider`, `GeminiApiEmbeddingProvider`, `DeepSeekEmbeddingProvider` (raise sampai di-wire).
    - Dukung kombinasi mis. LLM=gemini_api (cloud) dengan embedding=ollama (on-prem); parsing/OCR tetap Vertex/Ollama.
    - _Requirements: 21.1, 21.2, 21.3_
  - [x] 19.5 Implementasikan konektor Gemini API live (judge + embed) dengan ZDR
    - *Digantikan oleh tugas 29:* `GeminiApiClient` tidak lagi dipakai sebagai penyedia; `gemini_connector.py` dipertahankan sebagai modul bersama untuk prompt judge (`_JUDGE_INSTRUCTIONS`), parser judgement, dan `_parse_provision`.
    - Tulis `app/services/gemini_connector.py` (`GeminiApiClient`) dengan seam transport (`GeminiTransport`, default `urllib` tanpa dependensi baru) yang memanggil Gemini generateContent (judgement JSON ketat) dan embedContent; API key dikirim via header `x-goog-api-key`, tidak pernah di-log; https wajib.
    - Rutekan setiap transmisi konten melalui `LLMConnector.transmit` (ZDR per-tugas: diblokir bila cloud + ZDR belum dikonfirmasi); wire `GeminiApiRiskJudgmentProvider.judge` dan `GeminiApiEmbeddingProvider.embed` ke client; conflict tanpa provision di-downgrade agar tak ada Red_Flag tak ter-grounding.
    - _Requirements: 12.1, 13.1, 13.2, 21.1, 21.2_

- [x] 20. Checkpoint - Pastikan pipeline analisis & kerahasiaan lulus uji
  - Ensure all tests pass, ask the user if questions arise.

- [x] 21. Implementasikan Document Review Side-by-Side (frontend + API)
  - [x] 21.1 Implementasikan API dan modifikasi temuan dengan audit
    - Tulis `GET /contracts/{id}/review` (tampilan selaras per-Clause) dan `PATCH /findings/{id}`: tampilkan Risk_Classification, temuan, Citation/indikasi tanpa dasar hukum, Redline; analisis belum selesai → indikasi progres tanpa menyajikan hasil tak lengkap sebagai final; gagal tulis Audit_Log → tolak modifikasi, pertahankan hasil.
    - _Requirements: 16.1, 16.2, 16.3, 16.4, 16.5, 16.6_
  - [x] 21.2 Implementasikan komponen UI side-by-side dan banner advisory
    - Bangun komponen React/Next.js: dokumen asli + analisis per-Clause selaras; banner advisory "hasil bersifat advisory dan bukan keputusan hukum formal" yang selalu terlihat dan tidak dapat ditutup selama hasil ditampilkan.
    - _Requirements: 23.1, 23.2_

- [x] 22. Implementasikan Validation Workflow Multi-Tim
  - [x] 22.1 Implementasikan endpoint validasi, keputusan Redline, dan feedback
    - Tulis `POST /findings/{id}/validation` {accepted|rejected|needs-revision, reason? ≤2000}, `POST /redlines/{id}/decision` {accepted|rejected}, `POST /findings/{id}/feedback` {text ≤5000}; transisi status hanya oleh tindakan User (Analysis_Engine tidak otomatis); otorisasi kurang → tolak tanpa mengubah state; status validasi dokumen {menunggu, sebagian, penuh}; catat seluruh tindakan ke Audit_Log.
    - _Requirements: 18.2, 18.3, 18.4, 18.5, 18.6, 18.7, 18.8_
  - [x] 22.2 Implementasikan aksi validasi inline di UI + wildcard assignment dev
    - Tambah kontrol opsional (`actions`) pada `SideBySideReview`: validasi temuan (accepted/rejected/needs-revision + alasan), kirim feedback, keputusan Redline; halaman review memanggil API dan me-refresh; tanpa `actions` komponen tetap read-only.
    - Tambah `WILDCARD_ASSIGNMENT` ("*" dan "<type>:*") pada otorisasi scoped agar User review-team dapat memvalidasi lintas resource; beri assignment wildcard pada token dev (seed) sehingga aksi validasi berjalan di development.
    - _Requirements: 18.1, 18.2, 18.3, 18.4, 18.7_

- [x] 23. Implementasikan Approval Summary
  - [x] 23.1 Implementasikan pembuatan Approval Summary dan perekaman keputusan
    - Tulis `GET /contracts/{id}/approval-summary`: key terms, obligations, risiko per Clause Red/Yellow, deviasi, outstanding items; jumlah Clause per flag; referensi Clause + Citation bila ada; daftar Redline (atau nyatakan tidak ada); pemberitahuan advisory.
    - Tulis `POST /contracts/{id}/approval-decision` {disetujui|ditolak|diminta revisi} yang mencatat keputusan, approver, timestamp ke Audit_Log.
    - _Requirements: 17.1, 17.2, 17.3, 17.4, 17.5, 17.6, 17.7_
  - [ ]* 23.2 Tulis property-based test untuk konservasi jumlah Clause
    - **Property 17: Konservasi jumlah Clause pada Approval Summary**
    - **Validates: Requirements 17.2**

- [x] 24. Implementasikan Audit_Report Export
  - [x] 24.1 Implementasikan ekspor Audit_Report per dokumen
    - Tulis `POST /contracts/{id}/audit-report` {pdf|docx}: hasilkan ≤30 detik dengan Risk Matrix, Executive Summary, set Redline lengkap, daftar referensi hukum + Citation eksak (atau "tidak ditemukan dasar hukum"); review belum lengkap → tolak tanpa file; gagal → indikasi error, pertahankan dokumen & hasil; pemberitahuan advisory pada halaman pertama.
    - _Requirements: 19.1, 19.2, 19.3, 19.4, 19.5, 19.6, 23.3_

- [x] 25. Implementasikan Reporting / Dashboard KPI
  - [x] 25.1 Implementasikan metrik KPI agregat dengan filter
    - Tulis `GET /dashboard/kpi?filters=`: status review + jumlah per status; distribusi risiko (jumlah+persentase total 100%); turnaround rata-rata jam upload→Selesai; isu kepatuhan terbuka (Red/Yellow belum terselesaikan + Contract_Document/Clause); filter menghitung ulang metrik; traceability ke Audit_Log/analisis; filter kosong → "tidak ada data" tanpa nilai numerik.
    - _Requirements: 20.1, 20.2, 20.3, 20.4, 20.5, 20.7, 20.8_
  - [x] 25.2 Implementasikan ekspor laporan KPI
    - Tulis `POST /reports/kpi/export` {pdf|csv} dengan konten konsisten filter aktif.
    - _Requirements: 20.6_
  - [ ]* 25.3 Tulis property-based test untuk distribusi dan filter metrik
    - **Property 18: Distribusi risiko agregat berjumlah 100 persen** dan **Property 19: Metrik Dashboard hanya dihitung atas dokumen yang cocok filter**
    - **Validates: Requirements 20.2, 20.5**

- [x] 26. Integrasi end-to-end dan evaluasi kualitas
  - [x] 26.1 Wire Orkestrator Review lintas komponen
    - Hubungkan Orkestrator: upload → parse → segment → analyze → classify → guardrail → redline → review → approval → export; pastikan setiap tindakan material menulis ke Audit_Log dan tidak ada kode orphan.
    - _Requirements: 12.1, 16.1, 22.1, 22.2_
  - [ ]* 26.2 Tulis integration test pipeline review end-to-end
    - Uji alur penuh pada 1–3 dokumen representatif (upload → parse → analyze → redline → review → export).
    - _Requirements: 12.1, 16.1, 19.1_
  - [ ]* 26.3 Implementasikan evaluasi retrieval recall sebagai regression gate
    - Jalankan hybrid retrieval + cross-encoder reranking pada evaluation set; assert recall ≥90%.
    - _Requirements: 5.9_
  - [ ]* 26.4 Tulis integration test latensi parsing, perbandingan, dan ekspor
    - Assert parsing ≤60 detik, perbandingan ≤60 detik, ekspor Audit_Report ≤30 detik pada dokumen representatif.
    - _Requirements: 8.1, 8.2, 11.1, 19.1_

- [x] 27. Checkpoint akhir - Pastikan seluruh test lulus
  - Ensure all tests pass, ask the user if questions arise.

- [x] 28. Rangkai aplikasi frontend end-to-end (UI + dev auth)
  - *Digantikan oleh tugas 42:* path Next.js di bawah (`lib/*.ts`, `/contracts/[id]`, `AppShell`) berasal dari rencana awal; frontend yang berjalan adalah Vue 3 di `frontend/src` (views + `lib/api.ts`). Folder `frontend2/` usang.
  - [x] 28.1 Seed autentikasi development + client auth di frontend
    - Backend: `app/auth/dev_seed.py` meng-register bearer token statik (Legal Officer/Legal Counsel/Legal) saat `APP_ENVIRONMENT=development`; no-op di luar development; token via `APP_DEV_TOKEN_*`. Frontend: `lib/auth.ts` menyimpan token di localStorage dan mengirim `Authorization: Bearer` pada tiap panggilan; bilah Token di `AppShell`.
    - _Requirements: 21.4, 21.5_
  - [x] 28.2 Client API lengkap + halaman alur
    - `lib/api.ts` auth-aware untuk upload/analyze/category/review/finding-modify/validation/feedback/redline-decision/approval/audit-report/dashboard/kpi-export (dengan `ApiError`). Halaman: `/upload`, `/contracts/[id]` (status + analisis + ekspor), `/contracts/[id]/review` (side-by-side + aksi validasi), `/contracts/[id]/approval` (summary + keputusan), `/dashboard` (KPI + ekspor). Root layout memakai `AppShell` (nav + token + footer mode/API).
    - _Requirements: 8.1, 12.1, 16.1, 17.1, 19.1, 20.1_
  - [x] 28.3 Endpoint read untuk konfigurasi + halaman Perbandingan & Konfigurasi
    - Backend: tambah `GET /taxonomy/categories` (list, `list_categories` service) dan `GET /integrations/legal-knowledge-api/config` (view endpoint+knobs, `has_api_key`, TANPA nilai API key) — keduanya di-gate otorisasi yang sama dengan endpoint tulisnya.
    - Frontend: halaman `/compare` (bandingkan dua Contract_Document: diff per-Clause, kategori standar hilang, tampilan berdampingan) dan `/config` (CRUD taksonomi Document_Category + simpan konfigurasi Legal_Knowledge_API/Aturan.org MCP). Nav `AppShell` diperluas (Bandingkan, Konfigurasi).
    - _Requirements: 10.7, 11.1, 11.2, 11.3, 11.5, 3.1, 3.2_

- [x] 29. Refaktor penyedia menjadi on-cloud saja (Vertex AI + DeepSeek) dengan konektor Vertex REST
  - Hapus Gemini API, Ollama, dan `DeploymentMode`; `ModelProvider` = {vertex_ai, deepseek}; perbarui `config.py`, `.env`, `.env.example`, dan import yang terdampak.
  - Tulis `app/services/vertex_connector.py` (`VertexAIClient`) via REST + `google-auth` (pin `google-auth==2.62.2`, `requests==2.34.2`); model `gemini-3.5-flash-lite` di location `global`; embedding `gemini-embedding-001` (768 dimensi); transmisi melalui guard ZDR.
  - _Requirements: 21.1, 21.2, 21.6_

- [x] 30. Implementasikan mode thinking yang dapat dikonfigurasi
  - `LLM_CLOUD_THINKING_ENABLED` / `_BUDGET` / `_LEVEL` (budget dan level saling eksklusif, divalidasi di `LLMSettings`); thinking nonaktif dikirim eksplisit (MINIMAL, atau budget 0 untuk 2.5); 3.5-flash-lite memakai level. Token thinking dihitung sebagai output.
  - _Requirements: 21.7, 20.9_

- [x] 31. Implementasikan akumulasi Token_Usage dan kartu Dashboard
  - Migrasi 0011 `llm_token_usage`; `app/services/token_usage.py` (`record_llm_usage`, `summarize_token_usage`) dipanggil dari konektor Vertex/DeepSeek; `GET /dashboard/token-usage`; kartu token input/output di `DashboardView.vue`.
  - _Requirements: 20.9_

- [x] 32. Terapkan zona waktu UTC+7 untuk tampilan
  - `backend/app/timezone.py` dan `frontend/src/utils/timezone.ts`; penyimpanan tetap UTC (termasuk Alembic); steering `coding-standards.md` memuat aturan ini.
  - _Requirements: 20.11_

- [x] 33. Implementasikan filter Perda berdasarkan Domisili_Para_Pihak
  - `app/services/jurisdiction.py` (`extract_contract_jurisdiction` satu pemanggilan LLM per analisis, `ContractJurisdiction.allows*`, `regional_query_hint`, `parse_issuing_region`); migrasi 0012 `regulation_documents.wilayah` (backfill); filter di tiga titik: kandidat discovery, bukti judge, resolver Citation; domisili tak diketahui → tanpa Perda.
  - _Requirements: 12.9, 12.10, 13.8_

- [x] 34. Tingkatkan recall discovery Aturan.org MCP
  - `LLM_MCP_DISCOVERY_TOP_K`=20, `LLM_MCP_MAX_READS_PER_CLAUSE`=5; pass regional (`LLM_MCP_REGIONAL_*`); lewati Jenis_Tidak_Didukung dan Perda luar wilayah sebelum dibaca (`_storable_candidate`, `GroundingSummary.unsupported/out_of_jurisdiction`).
  - _Requirements: 3.17, 3.18_

- [x] 35. Implementasikan cache Aturan.org MCP
  - Migrasi 0009 `mcp_discovery_cache` (TTL 168 jam saat lookup; kunci memuat top_k; fallback tidak di-cache) dan 0010 `mcp_read_cache` (TTL 720 jam).
  - _Requirements: 3.19_

- [x] 36. Implementasikan keberlakuan peraturan (currency) dan refresh Knowledge_Base
  - `resolve_currency` (validity_status + status_pasal, Dicabut > Diubah > Aktif); migrasi 0013 `status_note`, `synced_at`; `refresh_stored_pasal` / `_is_stale` (`LLM_MCP_KB_REFRESH_HOURS`=168) tanpa re-index; CLI `refresh_regulations.py --all`; label bukti memuat tanggal berlaku dan "STATUS: DIUBAH"; rekaman Dicabut dibuang dari bukti.
  - _Requirements: 2.7, 2.8, 2.9, 3.12, 3.15, 3.16_

- [x] 37. Perketat guardrail klasifikasi dan Citation
  - Red tanpa Citation provisi yang dilanggar → Yellow + `no_legal_basis` + audit `finding.red_flag_downgraded`.
  - Green tanpa Citation (termasuk `has_relevant_evidence=False`, MCP gagal, provisi ter-suppress) → Yellow + `UNVERIFIED_BASIS_ISSUE` + audit `finding.green_flag_unverified`.
  - Normalisasi referensi judge (`_parse_provision`, `_bare_nomor`: "27 Tahun 2026" → "27"; Ayat "(2)" → "2"), `_canonical_jenis` untuk label berwilayah, `_ayat_forms` ("1 huruf g"), Citation unik per provisi untuk Finding dan Redline (`_unique_citation_models`).
  - Test: `tests/test_green_policy_and_kuhperdata.py`, `tests/test_review_orchestrator.py`.
  - _Requirements: 13.2, 13.4, 13.5, 14.6, 14.7_

- [x] 38. Perbarui prompt judge
  - Penilaian A (kepatuhan) dan B (drafting) terpisah; issues Material/Minor + saran; anti-kebocoran konteks kontrak; keberlakuan wilayah; hierarki norma (`norm_hierarchy`); lex posterior; aturan pemilihan sitasi (tier tertinggi lalu terbaru, Perda hanya bila tidak ada ketentuan nasional). Hierarki hanya di prompt (override deterministik ditolak).
  - _Requirements: 12.8, 13.7, 13.9_

- [x] 39. Perluas Jenis Peraturan termasuk KUHPerdata
  - Migrasi 0007 (Perppu, Perpres, Keppres, POJK, PBI) dan 0014 (KUHPerdata); alias di `ingestion._JENIS_ALIASES`; deteksi KUHPerdata dari judul di `mcp_grounding._resolve_jenis` (Aturan.org: regulation_id `990100`, hierarchy "Undang-undang (UU)", tanpa Nomor/Tahun → Staatsblad 1847 No. 23); tier 1 di `norm_hierarchy`; opsi dropdown di `IngestionView.vue`.
  - _Requirements: 1.1, 3.20_

- [x] 40. Implementasikan Revised_Document dengan Word track changes
  - `GET /contracts/{id}/revised-document`; `app/services/docx_track_changes.py` + `revised_document.py`; Redline accepted sebagai `w:del` (coret merah) / `w:ins` (highlight kuning, huruf hitam), author "Erajaya Legal Review (AI)" / "ELR", satu komentar per klausa; fallback rebuild dengan header `X-Formatting-Preserved: false`. Diverifikasi di Microsoft Word.
  - _Requirements: 15.7_

- [x] 41. Implementasikan mode analisis ulang dan konfirmasi
  - `analyze_document`: `retry_failed` vs `full_rerun` otomatis (pembersihan Finding/Citation/Redline dalam commit yang sama dengan `analysis.started`); dialog konfirmasi di `ContractDetailView.vue` (kredit MCP); Open Review nonaktif sebelum analisis pertama.
  - _Requirements: 12.6, 12.7, 16.7_

- [x] 42. Bangun frontend Vue 3 (menggantikan rencana Next.js)
  - Views: Home, Upload (.docx), ReviewDocuments (Detail + Delete dengan konfirmasi), ContractDetail, ContractReview (side-by-side, dua grup aksi, Hide resolved, deep-link `?clause=`, Citation sebagai tautan, diff highlighting, unduh revised document, read-only bila Selesai), ContractApproval, ApprovedDocuments (unduh audit report + view), Dashboard (KPI, pie chart, token usage, isu terbuka per dokumen), Knowledge (monitoring Knowledge_Base, paginasi 10/25/50/100), Ingestion (Jenis dropdown, tanggal YYYY-MM-DD + date picker), Precedents, Compare, Config. Tema PrimeVue hijau botol gelap, sidebar 15rem, logo timbangan keadilan, favicon `icon.jpg`, footer profesional.
  - _Requirements: 1.6, 1.7, 8.9, 14.8, 15.8, 16.1–16.11, 17.8, 20.9, 20.10_

- [x] 43. Implementasikan alur persetujuan dan endpoint pendukung
  - Approval memblokir "disetujui" selama ada Finding Red/Yellow atau Redline yang belum diputuskan (Green dikecualikan); "disetujui" menetapkan Selesai + completed_timestamp + validasi penuh; `GET /contracts` untuk daftar dokumen; `GET /contracts/{id}/file`; `DELETE /contracts/{id}` (cascade, `Action.DELETE_CONTRACT`); Audit_Report format html; KPI dihitung langsung tanpa cache.
  - _Requirements: 8.8, 8.9, 17.8, 17.9, 19.1, 20.12_

- [x] 44. Perbaiki konfigurasi Legal_Knowledge_API menjadi satu baris aktif
  - `legal_knowledge_api.save_config` menimpa satu baris (sebelumnya menambah baris dan pembacaan memilih baris arbitrer, sehingga key lama dapat terpakai); baris lama dibersihkan.
  - _Requirements: 3.1, 3.22_

- [x] 46. Sederhanakan konfigurasi backend: Vertex AI satu-satunya penyedia LLM/embedding
  - Hapus DeepSeek (`deepseek_connector.py`, `DeepSeek*Provider`, setelan `LLM_DEEPSEEK_*`), enum `ModelProvider`, setelan `LLM_LLM_PROVIDER` / `LLM_EMBEDDING_PROVIDER` / `LLM_CLOUD_PROVIDER`, `resolved_*_provider`, `transmission_allowed_for`, dan transport urllib yang tidak terpakai di `gemini_connector`; getter penyedia selalu Vertex AI.
  - Susun ulang `.env` dan `.env.example` ke lima bagian (Application, Database, Vertex AI, Contract parsing, Aturan.org MCP); tambah `APP_OBJECT_STORAGE_DIR`.
  - _Requirements: 21.1, 21.2, 21.6_

- [x] 47. Tambahkan domain review (Legal / Finance / Tax) per klausul
  - `app/services/clause_domain.py` (`classify_domain`): Unclassified → Legal; istilah pajak/keuangan di judul klausul menentukan; selain itu isi harus padat topik (≥2 hit dan ≥1 hit per 40 kata); Tax didahulukan; selain itu Legal. Kolom `clauses.domain` (migrasi 0015, backfill klausul lama tanpa analisis ulang); diisi saat segmentasi.
  - Ditampilkan setelah tipe klausul di halaman Review (`Pasal 3 | Rights and Obligations | Finance`) dan daftar Risks di Approval Summary.
  - _Requirements: 16.12_

- [x] 48. Pemilih role (prototype) dan hak validasi per domain
  - Token dev satu per role (`APP_DEV_TOKEN_COMPLIANCE/LEGAL_COUNSEL/LEGAL/FINANCE/TAX/PROCUREMENT`, `dev_seed.dev_role_profiles`); `GET /auth/dev-roles` (hanya development, selain itu 404) dan `GET /auth/me` (roles + `validation_domains`). Topbar memakai drop-down role (fallback input token bila bukan development); ganti role → reload halaman. Business/Procurement disembunyikan dari drop-down (semua tindakannya juga dimiliki Legal Officer); token-nya tetap berlaku.
  - Hak validasi: Legal/Finance/Tax hanya domainnya sendiri; Legal Officer & Legal Counsel semua domain; Business/Procurement tidak memvalidasi. Ditegakkan di `validation_workflow` (`DomainNotPermittedError` → 403, tanpa penulisan) untuk validasi temuan dan keputusan Redline; UI menonaktifkan tombol klausul di luar domain dan menampilkan catatan. Feedback tidak dibatasi domain.
  - _Requirements: 18.1, 18.7, 18.9_

- [ ] 45. Pekerjaan terbuka
  - [ ] 45.1 Sambungkan reranker cross-encoder live (Vertex AI) menggantikan fallback combined score
    - _Requirements: 5.9, 12.2_
  - [ ]* 45.2 Jalankan evaluasi recall retrieval ≥90% sebagai regression gate (lihat 26.3)
    - _Requirements: 5.9_
  - [ ] 45.3 Tolak validasi/keputusan Redline di backend untuk dokumen berstatus Selesai (saat ini hanya dikunci di UI)
    - _Requirements: 16.9, 17.5_
  - [ ] 45.4 Perbaiki fake fetcher pada dua test lama `tests/test_review_service.py` (`get_citation_source_file_ref`) agar tidak perlu di-deselect
  - [ ] 45.5 Verifikasi penyimpanan dan Citation KUHPerdata pada kontrak yang benar-benar mengutip KUHPerdata (mis. pengesampingan Pasal 1266)
    - _Requirements: 3.20_
  - [ ] 45.6 Putuskan apakah Peraturan Gubernur/Bupati/Walikota perlu dapat disimpan dan dikutip (saat ini Jenis_Tidak_Didukung)
    - _Requirements: 3.18_
  - [ ]* 45.7 Tulis property-based test untuk Property 24–28
    - _Requirements: 13.2, 12.9, 2.7, 3.15, 14.7_

## Notes
<!-- Catatan -->

- Tugas bertanda `*` bersifat opsional (unit/integration/property test) dan dapat dilewati untuk MVP yang lebih cepat; tugas inti tanpa `*` wajib diimplementasikan.
- Setiap tugas mereferensikan kriteria requirement spesifik untuk traceability penuh atas Kebutuhan 1–23.
- Property-based test menggunakan library PBT bahasa target (Hypothesis untuk Python), minimal 100 iterasi per property, dengan tag `# Feature: legal-document-review, Property {number}: {property_text}`.
- Checkpoint (tugas 8, 14, 20, 27) memastikan validasi inkremental di titik-titik integrasi utama.
- Menjalankan backend: `cd backend; .venv\Scripts\python.exe -m uvicorn app.main:app --port 8000 --reload` (jangan memakai Python miniconda: psycopg gagal "no pq wrapper available"). Postgres berjalan di container Docker `pgvector-db` (Docker Desktop harus aktif). Frontend: `cd frontend; npm run dev` (port 3100).
- Nama entitas ber-underscore dipertahankan konsisten dengan `requirements.md` dan `design.md`.

## Task Dependency Graph

```json
{
  "waves": [
    { "id": 0, "tasks": ["1", "2.1"] },
    { "id": 1, "tasks": ["2.2", "2.3"] },
    { "id": 2, "tasks": ["2.4", "3.1"] },
    { "id": 3, "tasks": ["3.2", "4.1"] },
    { "id": 4, "tasks": ["4.2", "5.1", "6.1"] },
    { "id": 5, "tasks": ["5.2", "6.2"] },
    { "id": 6, "tasks": ["5.3", "5.4", "6.3"] },
    { "id": 7, "tasks": ["6.4", "7.1", "11.1"] },
    { "id": 8, "tasks": ["7.2", "11.2"] },
    { "id": 9, "tasks": ["7.3", "12.1"] },
    { "id": 10, "tasks": ["7.4", "7.5", "12.2", "13.1"] },
    { "id": 11, "tasks": ["9.1", "9.2", "12.3", "13.2"] },
    { "id": 12, "tasks": ["9.3", "10.1"] },
    { "id": 13, "tasks": ["9.4", "10.2", "15.1"] },
    { "id": 14, "tasks": ["15.2", "19.1"] },
    { "id": 15, "tasks": ["15.3", "16.1", "19.2"] },
    { "id": 16, "tasks": ["16.2"] },
    { "id": 17, "tasks": ["16.3", "16.4", "17.1"] },
    { "id": 18, "tasks": ["17.2", "18.1", "22.1"] },
    { "id": 19, "tasks": ["18.2", "21.1", "23.1"] },
    { "id": 20, "tasks": ["18.3", "21.2", "23.2", "24.1", "25.1"] },
    { "id": 21, "tasks": ["25.2", "26.1"] },
    { "id": 22, "tasks": ["25.3", "26.2", "26.3", "26.4"] },
    { "id": 23, "tasks": ["29", "32", "42"] },
    { "id": 24, "tasks": ["30", "31", "33", "35", "39", "41", "43", "44"] },
    { "id": 25, "tasks": ["34", "36", "37", "40"] },
    { "id": 26, "tasks": ["38"] },
    { "id": 27, "tasks": ["45.1", "45.3", "45.4", "45.5", "45.6"] },
    { "id": 28, "tasks": ["45.2", "45.7"] }
  ]
}
```
