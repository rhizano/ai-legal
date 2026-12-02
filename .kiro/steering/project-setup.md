# Project Setup & Build Instructions

## Project Overview

Legal Document Review adalah aplikasi untuk menganalisis dan me-review dokumen legal/kontrak menggunakan AI.

Struktur project:
- **backend/** - FastAPI application (Python)
- **frontend/** - Vue.js application (Node.js/npm)

## Backend Setup

### Prerequisites
- Python 3.9+
- Virtual environment (venv)

### Installation

```bash
cd backend
python -m venv venv
# Windows
venv\Scripts\activate
# macOS/Linux
source venv/bin/activate
pip install -r requirements.txt
```

## Environment Configuration

Copy `.env.example` ke `.env` dan sesuaikan settings:
```bash
cp .env.example .env
```

`.env` dikelompokkan per bagian: 1. Application, 2. Database, 3. Vertex AI, 4. Contract parsing, 5. Aturan.org MCP. Setiap setelan baru ditambahkan ke `.env` dan `.env.example` pada bagian yang sama.

### Vertex AI (Required — satu-satunya provider LLM & embedding)

Legal Document Review hanya memakai **Vertex AI** untuk LLM, embedding, dan parsing multimodal. Tidak ada pilihan provider lain (DeepSeek, Gemini API, Ollama sudah dihapus).

```env
LLM_CLOUD_PROJECT=your-gcp-project-id
# Current Gemini models are served only from "global"
LLM_CLOUD_LOCATION=global
LLM_CLOUD_CREDENTIALS_FILE=
LLM_ZERO_DATA_RETENTION_CONFIRMED=true
LLM_CLOUD_MODEL=gemini-3.5-flash-lite
LLM_CLOUD_EMBEDDING_MODEL=gemini-embedding-001
LLM_EMBEDDING_DIM=768
```

Persyaratan:
- GCP project dengan Vertex AI API enabled
- Service account credentials configured
- Zero-Data Retention (ZDR) confirmed di GCP

### Aturan.org MCP (Legal Knowledge API)

**Wajib dikonfigurasi** untuk functional document review (Requirement 3):

```env
LLM_LEGAL_KNOWLEDGE_API_ENDPOINT=https://mcp.aturan.org/mcp
LLM_LEGAL_KNOWLEDGE_API_KEY=atorg_key_your_api_key_here
LLM_LEGAL_KNOWLEDGE_API_RATE_LIMIT_PER_SEC=1.0
LLM_LEGAL_KNOWLEDGE_API_TIMEOUT_SECONDS=30
LLM_MCP_READ_CACHE_TTL_HOURS=720
```

Persyaratan:
- Akun Aturan.org dengan API access
- API key dari Aturan.org dashboard
- Rate limit: max 1 call/second per account

### Running Backend

```bash
cd backend
# Activate venv terlebih dahulu
python -m uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

Backend akan berjalan di `http://localhost:8000`

## Frontend Setup

### Prerequisites
- Node.js 16+ dan npm/yarn

### Installation

```bash
cd frontend
npm install
# atau
yarn install
```

### Running Frontend Development Server

```bash
cd frontend
npm run dev
# atau
yarn dev
```

Frontend akan berjalan di `http://localhost:5173` (atau port yang ditentukan)

## Database

Project menggunakan PostgreSQL untuk data storage. Pastikan:
- PostgreSQL sudah installed dan running
- Database sesuai dengan konfigurasi di `.env` backend

Untuk schema setup/migrations, lihat dokumentasi backend.

## Common Issues

- **"libpq not found"** - Pastikan PostgreSQL client libraries terinstall
- **Port conflict** - Ubah port di command atau `.env` jika port sudah terpakai
- **CORS errors** - Backend CORS sudah enabled, check CORS configuration di `backend/app/main.py`

## Cloud Provider & API Reference

### LLM/Embedding Provider

| Provider | Type | Supports | Config |
|----------|------|----------|--------|
| **Vertex AI** (GCP) | Cloud | LLM + Embeddings + Parsing/OCR | `LLM_CLOUD_PROJECT=...` |

### Legal Knowledge API

**Aturan.org MCP** — Indonesian legal regulations & jurisprudence:
- Endpoint: `https://mcp.aturan.org/mcp`
- Auth: API Key (Bearer token)
- Rate: 1 call/sec per account
- Docs: Contact Aturan.org support

### Vertex AI Setup (GCP)

**Required**:
1. GCP project with Vertex AI API enabled
2. Service account with the `Vertex AI User` role (least privilege for generate/embed)
3. JSON service account key downloaded (never commit it)

**Quick Start** (PowerShell):
```powershell
# 1. Credentials (permanent user env var), or set LLM_CLOUD_CREDENTIALS_FILE in .env
[Environment]::SetEnvironmentVariable("GOOGLE_APPLICATION_CREDENTIALS", "$env:USERPROFILE\.google\credentials.json", "User")

# 2. backend/.env (section 3. Vertex AI)
#   LLM_CLOUD_PROJECT=your-gcp-project-id
#   LLM_CLOUD_LOCATION=global
#   LLM_ZERO_DATA_RETENTION_CONFIRMED=true

# 3. Install dependencies into the project venv
cd backend; uv sync --inexact

# 4. Start backend with the venv python
.venv\Scripts\python.exe -m uvicorn app.main:app --port 8000 --reload
```

A `404 Publisher model ... not found` means the model is not available for the project in that location; models are listed per project in the Vertex AI Model Garden.

### Zero-Data Retention (ZDR)

Sebelum mengirim contract content ke Vertex AI, set:
```env
LLM_ZERO_DATA_RETENTION_CONFIRMED=true
```

Ini mengkonfirmasi bahwa:
- Provider cloud telah confirmed ZDR policies
- Deployment memahami implications dari data transmission
- Contract content akan dienkripsi dalam transit

### Parsing & OCR Configuration

Untuk layout-aware parsing (multimodal):
```env
LLM_MULTIMODAL_PARSER_ENABLED=true
LLM_PARSE_TIMEOUT_SECONDS=60
LLM_OCR_CONFIDENCE_THRESHOLD=80.0
```

Default: parse dari embedded text layer locally (offline, no external calls).
Bila diaktifkan, parsing memakai model Vertex AI `LLM_CLOUD_PARSER_MODEL`.

