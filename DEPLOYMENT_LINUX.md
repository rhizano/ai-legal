# Panduan Deployment di Linux

Panduan ini memasang Legal Document Review di satu server Linux (diuji dengan asumsi Ubuntu 22.04/24.04 dengan systemd):

- **Backend:** FastAPI (Python 3.11+), berjalan sebagai service systemd.
- **Frontend:** Vue 3, dibuild menjadi file statis dan disajikan nginx.
- **Database:** PostgreSQL 14+ dengan ekstensi `vector` (pgvector) dan `pg_trgm`.
- **Layanan eksternal:** Vertex AI (LLM dan embedding) dan Aturan.org MCP (sumber regulasi).

> **Baca bagian [Batasan yang harus diketahui](#13-batasan-yang-harus-diketahui) sebelum mulai.**
> Aplikasi ini belum punya login untuk production. Deployment yang berfungsi saat ini hanya aman jika
> akses jaringannya dibatasi (VPN atau daftar IP yang diizinkan).

---

## 1. Prasyarat

| Komponen | Versi | Catatan |
|---|---|---|
| Python | 3.11 atau lebih baru | Ubuntu 22.04 hanya membawa 3.10. `uv` dapat memasang Python 3.11+ sendiri (lihat bagian 5). |
| uv | terbaru | Mengelola venv dari `uv.lock` |
| Node.js | 18 atau lebih baru (disarankan 20 LTS atau 22) | Hanya untuk build frontend. Paket `nodejs` bawaan apt sering terlalu lama; pakai NodeSource atau nvm. |
| PostgreSQL | 14 atau lebih baru | Wajib ekstensi `vector` dan `pg_trgm` |
| nginx | terbaru | Reverse proxy, file statis, HTTPS |
| Akun GCP | Project dengan Vertex AI API aktif | Service account berperan `Vertex AI User`, plus file kunci JSON |
| Akun Aturan.org | API key | Dipakai untuk mengambil regulasi |

Port yang dibuka ke luar hanya 80 dan 443. Backend (8000) dan PostgreSQL (5432) cukup mendengarkan di `127.0.0.1`.

Pasang uv untuk semua user (agar bisa dipakai user `legalreview`):

```bash
curl -LsSf https://astral.sh/uv/install.sh | sudo env UV_INSTALL_DIR=/usr/local/bin UV_NO_MODIFY_PATH=1 sh
uv --version
```

---

## 2. Siapkan user dan direktori

Jalankan aplikasi dengan user sistem sendiri, bukan `root`.

```bash
sudo useradd --system --create-home --shell /usr/sbin/nologin legalreview
sudo mkdir -p /opt/legal-review /var/lib/legal-review/object_storage /etc/legal-review
sudo chown -R legalreview:legalreview /opt/legal-review /var/lib/legal-review
```

| Path | Isi |
|---|---|
| `/opt/legal-review` | Kode sumber (`backend/`, `frontend/`) |
| `/var/lib/legal-review/object_storage` | File kontrak asli yang diunggah. Data permanen, wajib di-backup. |
| `/etc/legal-review` | Kunci service account GCP |

Salin kode ke `/opt/legal-review` (`git clone` atau `rsync`) sehingga ada `/opt/legal-review/backend` dan `/opt/legal-review/frontend`.

---

## 3. Siapkan PostgreSQL

Pasang PostgreSQL dan paket pgvector sesuai versi Anda, misalnya `sudo apt install postgresql postgresql-16-pgvector`
(nomor versi mengikuti PostgreSQL yang terpasang; di Ubuntu 22.04 gunakan repositori PGDG).

Buat user dan database, lalu aktifkan ekstensi. Ekstensi `vector` hanya bisa dibuat oleh superuser, jadi lakukan sebagai `postgres`:

```bash
sudo -u postgres psql <<'SQL'
CREATE USER legal WITH PASSWORD 'GANTI_DENGAN_PASSWORD_KUAT';
CREATE DATABASE legal_review OWNER legal;
SQL

sudo -u postgres psql -d legal_review <<'SQL'
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;
SQL
```

Biarkan `listen_addresses = 'localhost'` di `postgresql.conf` kecuali database memang di server lain.

---

## 4. Konfigurasi backend

```bash
cd /opt/legal-review/backend
cp .env.example .env
```

Ubah nilai berikut di `backend/.env`. Nama variabel sama dengan `.env.example`:

```env
# --- Application ---
# Harus "development" untuk saat ini. Lihat catatan di bawah.
APP_ENVIRONMENT=development
APP_DEBUG=false
APP_OBJECT_STORAGE_DIR=/var/lib/legal-review/object_storage

# Ganti SEMUA token dev dengan string acak yang panjang (contoh: openssl rand -hex 32).
APP_DEV_TOKEN_COMPLIANCE=...
APP_DEV_TOKEN_LEGAL_COUNSEL=...
APP_DEV_TOKEN_LEGAL=...
APP_DEV_TOKEN_FINANCE=...
APP_DEV_TOKEN_TAX=...
APP_DEV_TOKEN_PROCUREMENT=...

# --- Database ---
DB_HOST=127.0.0.1
DB_PORT=5432
DB_USER=legal
DB_PASSWORD=GANTI_DENGAN_PASSWORD_KUAT
DB_NAME=legal_review
DB_DRIVER=postgresql+psycopg

# --- Vertex AI ---
LLM_CLOUD_PROJECT=id-project-gcp-anda
LLM_CLOUD_LOCATION=global
LLM_CLOUD_CREDENTIALS_FILE=/etc/legal-review/gcp-sa.json
# Isi true hanya jika Zero-Data Retention sudah dikonfirmasi untuk project ini.
LLM_ZERO_DATA_RETENTION_CONFIRMED=true

# --- Aturan.org MCP ---
LLM_LEGAL_KNOWLEDGE_API_ENDPOINT=https://mcp.aturan.org/mcp
LLM_LEGAL_KNOWLEDGE_API_KEY=atorg_key_anda
```

**Mengapa `APP_ENVIRONMENT=development`.** Di luar `development`, backend tidak memasang daftar pengguna sama sekali.
Setiap endpoint terproteksi menjawab 401 dan tidak ada cara login, jadi aplikasi tidak bisa dipakai. Mode `development`
memasang token statis per role (Legal Officer, Legal Counsel, Legal Reviewer, Finance Reviewer, Tax Reviewer), dan menu Role
di UI memakainya.

**Konsekuensi keamanan.** Endpoint `GET /auth/dev-roles` tidak meminta login dan mengembalikan semua token role. Siapa pun yang
bisa menjangkau backend bisa mengambil token itu dan bertindak sebagai role apa pun. Mengganti nilai token tidak mengubah hal ini.
Karena itu akses ke server **harus** dibatasi di lapisan jaringan (bagian 8).

Catatan lain:

- `LLM_ZERO_DATA_RETENTION_CONFIRMED=false` membuat setiap klausa gagal dianalisis.
- Nilai model (`LLM_CLOUD_MODEL`, `LLM_CLOUD_EMBEDDING_MODEL`, dll.) ikut `.env.example`. Komentar di sana mencatat model yang sudah diverifikasi.
- Setting baru harus ditambahkan di `.env` dan `.env.example`.
- Kunci API Aturan.org juga bisa disimpan lewat halaman Configuration di aplikasi. Nilai di halaman itu mengalahkan `.env`.

Batasi izin file:

```bash
sudo chown legalreview:legalreview /opt/legal-review/backend/.env
sudo chmod 600 /opt/legal-review/backend/.env
```

Pasang kunci service account GCP (ganti path sumber sesuai lokasi file yang Anda unggah):

```bash
sudo install -m 600 -o legalreview -g legalreview ~/gcp-sa.json /etc/legal-review/gcp-sa.json
shred -u ~/gcp-sa.json        # hapus salinan asal
```

Jika `LLM_CLOUD_CREDENTIALS_FILE` dikosongkan, backend memakai `GOOGLE_APPLICATION_CREDENTIALS` dari environment service.

---

## 5. Pasang dependency dan jalankan migrasi

Jalankan sebagai user `legalreview`:

```bash
sudo -u legalreview -H bash -c '
  cd /opt/legal-review/backend
  uv sync --frozen                         # memakai uv.lock; uv memasang Python 3.11+ bila perlu
  .venv/bin/alembic upgrade head           # semua migrasi sampai head
'
```

Perintah `alembic` harus dijalankan dari folder `backend`,
karena `alembic.ini` memakai path relatif `app/migrations`.

Migrasi pertama membuat ekstensi `vector` dan `pg_trgm` dengan `IF NOT EXISTS`. Karena ekstensi sudah dibuat di bagian 3,
user `legal` tidak perlu hak superuser.

Cek koneksi database:

```bash
sudo -u legalreview -H bash -c 'cd /opt/legal-review/backend && .venv/bin/python -c "from app.config import get_settings; print(get_settings().database.host)"'
```

---

## 6. Jalankan backend sebagai service

Buat `/etc/systemd/system/legal-review-backend.service`:

```ini
[Unit]
Description=Legal Document Review backend (FastAPI)
After=network-online.target postgresql.service
Wants=network-online.target

[Service]
Type=simple
User=legalreview
Group=legalreview
WorkingDirectory=/opt/legal-review/backend
ExecStart=/opt/legal-review/backend/.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000 --proxy-headers
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now legal-review-backend
sudo systemctl status legal-review-backend
curl -s http://127.0.0.1:8000/health
```

Respons yang benar memuat `"database": "connected"`. Nilai `"unavailable"` berarti PostgreSQL tidak terjangkau; periksa `DB_*`.
Jangan memakai `--reload` di server.

Backend menulis log ke `/opt/legal-review/backend/logs/` (`llm_calls.log`, `mcp_calls.log`). Berkas ini berotasi otomatis
(10 MB, 5 cadangan), tetapi **berisi teks kontrak**. Batasi aksesnya:

```bash
sudo chmod 700 /opt/legal-review/backend/logs
```

---

## 7. Build dan pasang frontend

Frontend membaca alamat backend **saat build**, jadi `VITE_API_BASE_URL` harus diisi sebelum `npm run build`.
Nilai di shell lebih diutamakan daripada file `.env*`.

```bash
cd /opt/legal-review/frontend
npm ci
VITE_API_BASE_URL=https://legal-api.example.com \
VITE_DEPLOYMENT_MODE=on_cloud \
npm run build

sudo mkdir -p /var/www/legal-review
sudo rsync -a --delete dist/ /var/www/legal-review/
```

Untuk mengubah alamat backend, build ulang. Build bisa dilakukan di komputer lain, lalu `dist/` disalin ke server.

---

## 8. nginx, HTTPS, dan pembatasan akses

Gunakan dua hostname: `legal.example.com` (frontend) dan `legal-api.example.com` (backend). Ganti dengan domain Anda.

**Batasi akses dengan daftar IP**, bukan basic auth. Aplikasi mengirim token lewat header `Authorization: Bearer`,
yang bentrok dengan basic auth nginx. Jika server berada di jaringan privat atau di balik VPN, daftar IP ini bisa
diganti dengan blok jaringan internal Anda.

`/etc/nginx/sites-available/legal-review`:

```nginx
# Ganti dengan IP/blok jaringan yang boleh mengakses aplikasi.
geo $legal_allowed {
    default          0;
    203.0.113.0/24   1;
    10.0.0.0/8       1;
}

server {
    listen 80;
    server_name legal.example.com legal-api.example.com;
    return 301 https://$host$request_uri;
}

server {
    listen 443 ssl;
    server_name legal.example.com;
    ssl_certificate     /etc/letsencrypt/live/legal.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/legal.example.com/privkey.pem;

    if ($legal_allowed = 0) { return 403; }

    root /var/www/legal-review;
    index index.html;
    location / {
        try_files $uri $uri/ /index.html;   # router frontend memakai history mode
    }
}

server {
    listen 443 ssl;
    server_name legal-api.example.com;
    ssl_certificate     /etc/letsencrypt/live/legal-api.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/legal-api.example.com/privkey.pem;

    if ($legal_allowed = 0) { return 403; }

    # Samakan dengan APP_MAX_UPLOAD_MB (default 50).
    client_max_body_size 50m;

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 300s;             # analisis kontrak bisa berjalan beberapa menit
    }
}
```

Aktifkan dan buat sertifikat:

```bash
sudo ln -s /etc/nginx/sites-available/legal-review /etc/nginx/sites-enabled/
sudo certbot --nginx -d legal.example.com -d legal-api.example.com
sudo nginx -t && sudo systemctl reload nginx
```

Jalankan `certbot` sebelum `nginx -t` bila sertifikat belum ada, atau komentari dulu blok `ssl_*` sampai sertifikat terbit.

---

## 9. Verifikasi

1. Dari jaringan yang diizinkan, buka `https://legal.example.com`. Halaman Home tampil dan menu **Role** di bagian atas terisi.
2. `curl -s https://legal-api.example.com/health` menunjukkan `"database": "connected"`.
3. Dari jaringan yang **tidak** diizinkan (misalnya data seluler), kedua hostname menjawab 403, termasuk
   `https://legal-api.example.com/auth/dev-roles`. Jika masih menjawab 200, pembatasan akses belum bekerja.
4. Unggah satu kontrak `.docx` dan jalankan **Run Analysis**. Semua klausa selesai tanpa pesan
   "Analisis selesai: N klausa, N gagal" untuk seluruh klausa.

---

## 10. Update versi

```bash
# 1. Backup dulu (bagian 11)

# 2. Backend
sudo -u legalreview -H bash -c '
  cd /opt/legal-review && git pull          # atau salin kode baru
  cd backend
  uv sync --frozen
  .venv/bin/alembic upgrade head
'
sudo systemctl restart legal-review-backend

# 3. Frontend
cd /opt/legal-review/frontend
npm ci
VITE_API_BASE_URL=https://legal-api.example.com npm run build
sudo rsync -a --delete dist/ /var/www/legal-review/
```

Jalankan `alembic upgrade head` sebelum me-restart backend.

---

## 11. Backup dan pemulihan

Yang harus di-backup:

1. **Database.** Berisi analisis, validasi, keputusan approval, dan audit log.
   ```bash
   sudo -u postgres pg_dump -Fc legal_review > /backup/legal_review_$(date +%F).dump
   ```
2. **Object storage** (`/var/lib/legal-review/object_storage`). File kontrak asli; database hanya menyimpan referensinya.
   ```bash
   tar -czf /backup/object_storage_$(date +%F).tar.gz -C /var/lib/legal-review object_storage
   ```
3. **`backend/.env` dan kunci GCP.** Simpan di tempat terpisah dan terenkripsi.

Pemulihan: `pg_restore -d legal_review <file.dump>`, lalu kembalikan object storage ke path yang sama.
Database dan object storage harus berasal dari waktu backup yang sama.

---

## 12. Pemecahan masalah

| Gejala | Penyebab umum | Tindakan |
|---|---|---|
| Semua halaman menjawab 401 | `APP_ENVIRONMENT` bukan `development` | Set `development` (lihat bagian 4) lalu restart |
| Menu Role kosong | `/auth/dev-roles` mengembalikan 404 (bukan development) atau backend tidak terjangkau | Cek `APP_ENVIRONMENT` dan alamat `VITE_API_BASE_URL` |
| `database: unavailable` | PostgreSQL mati atau `DB_*` salah | `systemctl status postgresql`, cek `DB_*` |
| `permission denied to create extension "vector"` | Ekstensi belum dibuat oleh superuser | Jalankan `CREATE EXTENSION` sebagai `postgres` (bagian 3) |
| "Gagal memuat: Failed to fetch" | `VITE_API_BASE_URL` salah saat build, atau nginx menolak | Build ulang frontend, cek `/var/log/nginx/error.log` |
| `404 Publisher model ... not found` | Model tidak tersedia di `LLM_CLOUD_LOCATION` | Ikuti model terverifikasi di `.env.example` |
| Semua klausa gagal | ZDR belum dikonfirmasi, atau kredensial MCP/Vertex salah | Cek `LLM_ZERO_DATA_RETENTION_CONFIRMED`, `LLM_LEGAL_KNOWLEDGE_API_KEY`, dan file kunci GCP |
| Upload ditolak (413) | `client_max_body_size` lebih kecil dari file | Samakan dengan `APP_MAX_UPLOAD_MB` |

Log:

```bash
journalctl -u legal-review-backend -f
sudo tail -f /var/log/nginx/error.log
```

---

## 13. Batasan yang harus diketahui

Berikut kondisi kode saat ini. Item 1 menentukan apakah deployment layak dipakai.

1. **Belum ada autentikasi untuk production.** Hanya mode `development` yang punya pengguna (token statis).
   `GET /auth/dev-roles` membagikan semua token tanpa login. Akses harus dibatasi dengan VPN atau daftar IP (bagian 8).
   Untuk pengguna sungguhan perlu SSO/OIDC lewat `set_auth_backend`, yang belum dibuat.
2. **CORS terbuka untuk semua origin** (`allow_origins=["*"]` di `backend/app/main.py`). Batasi ke domain frontend.
3. **Backend berjalan dengan satu proses uvicorn.** Cukup untuk uji coba internal; analisis kontrak berjalan di request yang sama.
4. **`README.md` di root masih menyebut DeepSeek, Ollama, dan `APP_DEPLOYMENT_MODE`.** Itu sudah usang; ikuti panduan ini dan `backend/.env.example`.
