# Legal Document Review

Aplikasi untuk menganalisis dan me-review kontrak (dokumen legal format DOCX) dengan bantuan AI. Setiap klausul kontrak dibandingkan dengan regulasi Indonesia dan artikel hukum di knowledge base, lalu hasilnya ditampilkan sebagai temuan dan usulan redline. Keputusan akhir diambil oleh reviewer manusia.

## Fitur

- Upload kontrak format `.docx` (maksimal 50 MB).
- Run Analysis per klausul. Klausul yang gagal dapat dianalisis ulang, dan analisis lengkap dapat dijalankan ulang.
- Halaman review berdampingan per klausul, dengan temuan dan redline. Reviewer dapat memutuskan setiap redline dan memvalidasi temuan.
- Approval Summary berisi jumlah risiko, daftar temuan, dan redline, serta keputusan approve atau reject.
- Compare untuk membandingkan dua dokumen kontrak per klausul.
- Dashboard dengan metrik KPI dan ekspor CSV atau PDF.
- Pengelolaan knowledge base: ingest regulasi (PDF, DOCX, TXT, HTML), precedent, dokumen approved, dan kategori dokumen.

## Tech stack

- Backend: Python 3.11+, FastAPI, SQLAlchemy 2, Alembic, psycopg 3, pypdf, python-docx, reportlab.
- Frontend: Vue 3, Vite 6, PrimeVue 4, Vue Router 4, Chart.js, TypeScript.
- Database: PostgreSQL dengan ekstensi `vector` (pgvector) dan `pg_trgm`.
- AI: Google Vertex AI untuk LLM, embedding, dan parsing multimodal. Tidak ada provider lain.
- Sumber regulasi: Aturan.org MCP (`https://mcp.aturan.org/mcp`).

## Struktur repository

```
backend/              FastAPI, migrasi Alembic, layanan analisis, tests
frontend/             Aplikasi Vue 3 + Vite (satu aplikasi)
docs/                 Dokumentasi teknis, requirement, dan panduan peran
.kiro/                Steering dan spec untuk Kiro
DEPLOYMENT_LINUX.md   Panduan deployment di Linux
DEPLOYMENT_DOCKER.md  Panduan deployment dengan Docker Compose
DEPLOYMENT_WINDOWS.md Panduan deployment di Windows
docker-compose.yml    Docker Compose: db (pgvector), backend, frontend
docker/db-init/       Skrip init PostgreSQL untuk Docker (ekstensi dan role aplikasi)
```

## Prasyarat

- Python 3.11 atau lebih baru, dan [uv](https://docs.astral.sh/uv/).
- Node.js 18 atau lebih baru, dan npm.
- PostgreSQL 14 atau lebih baru, dengan ekstensi `vector` (pgvector) dan `pg_trgm` tersedia.
- GCP project dengan Vertex AI API aktif, dan service account dengan role `Vertex AI User`.
- API key Aturan.org untuk analisis berbasis regulasi Aturan.org (opsional, lihat bagian Aturan.org).

## Setup backend

Jalankan perintah berikut di folder `backend`:

```powershell
cd backend
uv sync --extra dev
copy .env.example .env
```

`uv sync` membuat virtual environment di `backend\.venv`. Perintah `--extra dev` juga memasang dependensi untuk testing.

Isi `backend\.env`, minimal bagian berikut:

- `DB_*`: koneksi ke PostgreSQL.
- `LLM_CLOUD_PROJECT`: ID GCP project. `LLM_CLOUD_LOCATION` tetap `global`.
- `LLM_ZERO_DATA_RETENTION_CONFIRMED`: isi `true` hanya jika Zero-Data Retention di GCP sudah dikonfirmasi. Selama `false`, isi kontrak tidak dikirim ke Vertex AI.
- `LLM_LEGAL_KNOWLEDGE_API_KEY`: API key Aturan.org (lihat bagian Aturan.org).

### Kredensial Vertex AI

Pilih salah satu cara berikut.

1. Set variabel environment user `GOOGLE_APPLICATION_CREDENTIALS` ke path file JSON service account:

   ```powershell
   [Environment]::SetEnvironmentVariable("GOOGLE_APPLICATION_CREDENTIALS", "C:\path\ke\service-account.json", "User")
   ```

2. Atau isi `LLM_CLOUD_CREDENTIALS_FILE` di `backend\.env` dengan path file yang sama.

Jika `LLM_CLOUD_CREDENTIALS_FILE` kosong, backend memakai Application Default Credentials dari `GOOGLE_APPLICATION_CREDENTIALS`.

Jalankan migrasi database:

```powershell
uv run alembic upgrade head
```

## Setup frontend

Jalankan perintah berikut di folder `frontend`:

```powershell
cd frontend
npm install
copy .env.example .env.local
```

`VITE_API_BASE_URL` di `.env.local` menunjuk ke backend. Nilai default-nya `http://localhost:8000`.

## Menjalankan aplikasi

Gunakan dua terminal.

Terminal 1, backend:

```powershell
cd backend
uv run uvicorn app.main:app --reload --port 8000
```

Terminal 2, frontend:

```powershell
cd frontend
npm run dev
```

Buka `http://localhost:3100` di browser. Frontend berjalan di port 3100 sesuai `vite.config.ts`.

Cek backend:

- Health check: `http://localhost:8000/health`. Field `database` bernilai `connected` jika database dapat dijangkau.
- Dokumentasi API: `http://localhost:8000/docs`.

Di mode development (`APP_ENVIRONMENT=development`), UI menyediakan pemilih peran untuk login dengan token development. Token per peran diatur lewat `APP_DEV_TOKEN_*` di `backend\.env`. Token ini tidak aktif di environment lain.

## Konfigurasi Aturan.org

Aturan.org MCP menjadi sumber regulasi untuk analisis klausul.

- Endpoint default: `https://mcp.aturan.org/mcp`. Tidak perlu diubah.
- Isi `LLM_LEGAL_KNOWLEDGE_API_KEY` dengan API key Anda di `backend\.env`. Key dikirim sebagai header `Authorization: Bearer`.
- Batas pemakaian Aturan.org adalah 1 panggilan per detik per akun. Atur lewat `LLM_LEGAL_KNOWLEDGE_API_RATE_LIMIT_PER_SEC` (default `1.0`).
- Jika key kosong, analisis tetap berjalan memakai knowledge base lokal dan tidak memanggil Aturan.org.

## Keamanan

- Jangan commit file `.env`, `.env.local`, file JSON service account, atau file log. `.gitignore` di root sudah mengabaikan file-file tersebut, termasuk `*.log`, `backend/logs/*.log`, `*service-account*.json`, `*credentials*.json`, dan `*.pem`.
- Log LLM dan MCP memuat teks kontrak. Perlakukan log sebagai data sensitif.
- API key Aturan.org dan kredensial Vertex AI hanya boleh berada di environment atau file lokal yang tidak di-commit.
- Aplikasi ini belum memiliki login untuk production, dan CORS masih terbuka untuk semua origin. Jalankan hanya di jaringan yang dibatasi (VPN atau daftar IP yang diizinkan).

## Testing

```powershell
cd backend
uv run pytest
```

```powershell
cd frontend
npm run typecheck
npm run build
```

## Deployment

- Linux (systemd dan nginx): [DEPLOYMENT_LINUX.md](DEPLOYMENT_LINUX.md)
- Docker (Docker Compose: PostgreSQL + pgvector, backend, frontend nginx): [DEPLOYMENT_DOCKER.md](DEPLOYMENT_DOCKER.md)
- Windows (Windows Service dengan NSSM dan Caddy atau IIS): [DEPLOYMENT_WINDOWS.md](DEPLOYMENT_WINDOWS.md)

Baca bagian "Batasan yang harus diketahui" di panduan yang dipakai sebelum deployment.

## Dokumentasi

Dokumentasi tambahan ada di folder [docs/](docs/), antara lain:

- [ROLES_AND_PERMISSIONS_GUIDE.md](docs/ROLES_AND_PERMISSIONS_GUIDE.md): peran dan hak akses.
- [MCP_ATURAN_ORG_TECHNICAL_DETAIL.md](docs/MCP_ATURAN_ORG_TECHNICAL_DETAIL.md): detail teknis integrasi Aturan.org.
- [legal_document_review_requirements.md](docs/legal_document_review_requirements.md): requirement aplikasi.

## Batasan

- Endpoint ekspor audit report (PDF atau DOCX) tersedia di backend (`POST /contracts/{id}/audit-report`), tetapi tombol ekspornya di halaman detail kontrak sementara disembunyikan karena belum diuji.
- Belum ada login untuk production (lihat bagian Keamanan).
