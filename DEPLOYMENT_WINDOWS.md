# Panduan Deployment di Windows

Panduan ini memasang Legal Document Review di satu server Windows (Windows Server 2019/2022, atau Windows 10/11).
Semua perintah memakai **PowerShell yang dibuka sebagai Administrator**.

- **Backend:** FastAPI (Python 3.11+), berjalan sebagai Windows Service lewat NSSM.
- **Frontend:** Vue 3, dibuild menjadi file statis dan disajikan Caddy atau IIS.
- **Database:** PostgreSQL 14+ dengan ekstensi `vector` (pgvector) dan `pg_trgm`.
- **Layanan eksternal:** Vertex AI (LLM dan embedding) dan Aturan.org MCP (sumber regulasi).

> **Baca bagian [Batasan yang harus diketahui](#13-batasan-yang-harus-diketahui) sebelum mulai.**
> Aplikasi ini belum punya login untuk production. Deployment yang berfungsi saat ini hanya aman jika
> akses jaringannya dibatasi (VPN atau daftar IP yang diizinkan).

---

## 1. Prasyarat

| Komponen | Versi | Catatan |
|---|---|---|
| Python | 3.11 atau lebih baru | Pasang dari python.org dengan opsi **Install for all users**. Jangan memakai Python dari Miniconda. |
| uv | terbaru | Mengelola venv dari `uv.lock` |
| Node.js | 18 atau lebih baru (disarankan 20 LTS atau 22) | Hanya untuk build frontend |
| PostgreSQL | 14 atau lebih baru | Wajib ekstensi `vector` dan `pg_trgm` |
| Caddy atau IIS | terbaru | Reverse proxy, file statis, HTTPS |
| NSSM | 2.24 | Menjalankan backend sebagai Windows Service |
| Akun GCP | Project dengan Vertex AI API aktif | Service account berperan `Vertex AI User`, plus file kunci JSON |
| Akun Aturan.org | API key | Dipakai untuk mengambil regulasi |

Pasang uv:

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

Tutup dan buka lagi PowerShell, lalu cek `uv --version`.

**Mengapa Python harus dipasang untuk semua user.** Backend berjalan dengan akun service tersendiri. Venv menunjuk ke
interpreter Python yang dipakai saat dibuat. Interpreter yang dipasang uv ada di profil user Anda dan tidak bisa dibaca
akun service. Python dari python.org untuk semua user berada di `C:\Program Files\Python312`, yang bisa dibaca semua akun.

Port yang dibuka ke luar hanya 80 dan 443. Backend (8000) dan PostgreSQL (5432) cukup mendengarkan di `127.0.0.1`:

```powershell
New-NetFirewallRule -DisplayName "Legal Review HTTP/HTTPS" -Direction Inbound -Protocol TCP -LocalPort 80,443 -Action Allow
```

---

## 2. Siapkan folder dan akun service

```powershell
New-Item -ItemType Directory -Force C:\legal-review, C:\legal-review-data\object_storage, C:\legal-review-data\logs, C:\legal-review-secrets | Out-Null

$pw = Read-Host "Password akun service" -AsSecureString
New-LocalUser -Name svc-legalreview -Password $pw -PasswordNeverExpires -UserMayNotChangePassword -Description "Legal Review service"
```

| Path | Isi |
|---|---|
| `C:\legal-review` | Kode sumber (`backend\`, `frontend\`) |
| `C:\legal-review-data\object_storage` | File kontrak asli yang diunggah. Data permanen, wajib di-backup. |
| `C:\legal-review-data\logs` | Log service (stdout dan stderr) |
| `C:\legal-review-secrets` | Kunci service account GCP |

Salin kode ke `C:\legal-review` (`git clone` atau salin folder) sehingga ada `C:\legal-review\backend` dan `C:\legal-review\frontend`.

Beri akun service hak yang dibutuhkan:

```powershell
# Kode dan venv: baca dan jalankan
icacls C:\legal-review /grant "svc-legalreview:(OI)(CI)RX" /T | Out-Null

# Data: ubah
icacls C:\legal-review-data /grant "svc-legalreview:(OI)(CI)M" | Out-Null
```

Hak tulis ke `C:\legal-review\backend\logs` diberikan di bagian 6, setelah folder itu dibuat oleh backend.

---

## 3. Siapkan PostgreSQL

Pasang PostgreSQL 14+ dari installer resmi. Lalu sediakan pgvector, pilih salah satu:

- **Docker Desktop** (Windows 10/11): jalankan image `pgvector/pgvector` dan publish port 5432 hanya ke `127.0.0.1`
  (`-p 127.0.0.1:5432:5432`).
- **Binary pgvector untuk Windows**: ikuti petunjuk instalasi Windows di repositori pgvector, sesuai versi PostgreSQL Anda.
- **PostgreSQL di server Linux lain**: arahkan `DB_HOST` ke server itu dan ikuti bagian 3 di `DEPLOYMENT_LINUX.md`.

Buat user, database, dan ekstensi. Ekstensi `vector` hanya bisa dibuat oleh superuser, jadi jalankan sebagai `postgres`
(sesuaikan path versi PostgreSQL):

```powershell
$psql = "C:\Program Files\PostgreSQL\16\bin\psql.exe"
$env:PGPASSWORD = Read-Host "Password superuser postgres"

& $psql -U postgres -h 127.0.0.1 -c "CREATE USER legal WITH PASSWORD 'GANTI_DENGAN_PASSWORD_KUAT';"
& $psql -U postgres -h 127.0.0.1 -c "CREATE DATABASE legal_review OWNER legal;"
& $psql -U postgres -h 127.0.0.1 -d legal_review -c "CREATE EXTENSION IF NOT EXISTS vector;"
& $psql -U postgres -h 127.0.0.1 -d legal_review -c "CREATE EXTENSION IF NOT EXISTS pg_trgm;"

Remove-Item Env:PGPASSWORD
```

Biarkan `listen_addresses = 'localhost'` di `postgresql.conf` kecuali database memang di server lain.

---

## 4. Konfigurasi backend

```powershell
cd C:\legal-review\backend
Copy-Item .env.example .env
notepad .env
```

Ubah nilai berikut di `backend\.env`. Nama variabel sama dengan `.env.example`. Tulis path dengan garis miring biasa (`/`):

```env
# --- Application ---
# Harus "development" untuk saat ini. Lihat catatan di bawah.
APP_ENVIRONMENT=development
APP_DEBUG=false
APP_OBJECT_STORAGE_DIR=C:/legal-review-data/object_storage

# Ganti SEMUA token dev dengan string acak yang panjang.
# Contoh pembuat token: -join ((48..57)+(97..122) | Get-Random -Count 48 | % {[char]$_})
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
LLM_CLOUD_CREDENTIALS_FILE=C:/legal-review-secrets/gcp-sa.json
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

Pasang kunci service account GCP (ganti path sumber sesuai lokasi file yang Anda unduh), lalu batasi aksesnya:

```powershell
Copy-Item "$env:USERPROFILE\Downloads\gcp-sa.json" C:\legal-review-secrets\gcp-sa.json

foreach ($f in "C:\legal-review\backend\.env", "C:\legal-review-secrets\gcp-sa.json") {
    icacls $f /inheritance:r /grant:r "svc-legalreview:(R)" "Administrators:(F)" "SYSTEM:(F)" | Out-Null
}

Remove-Item "$env:USERPROFILE\Downloads\gcp-sa.json"     # hapus salinan asal
```

Jika `LLM_CLOUD_CREDENTIALS_FILE` dikosongkan, backend memakai variabel environment `GOOGLE_APPLICATION_CREDENTIALS`.
Variabel itu harus diatur untuk service (lihat opsi `AppEnvironmentExtra` di NSSM), bukan untuk user Anda.

---

## 5. Pasang dependency dan jalankan migrasi

```powershell
cd C:\legal-review\backend
uv sync --frozen --python "C:\Program Files\Python312\python.exe"
.\.venv\Scripts\alembic.exe upgrade head
```

Sesuaikan path Python dengan versi yang terpasang. `uv sync` memakai `uv.lock`. `alembic` harus dijalankan dari folder
`backend`, karena `alembic.ini` memakai path relatif `app/migrations`.

Migrasi pertama membuat ekstensi `vector` dan `pg_trgm` dengan `IF NOT EXISTS`. Karena ekstensi sudah dibuat di bagian 3,
user `legal` tidak perlu hak superuser.

Selalu pakai `.\.venv\Scripts\...` dari folder `backend`. Jangan memakai `python` global; bisa menunjuk ke interpreter lain.

Cek koneksi database:

```powershell
.\.venv\Scripts\python.exe -c "from app.config import get_settings; print(get_settings().database.host)"
```

---

## 6. Jalankan backend sebagai Windows Service

Uji dulu secara manual:

```powershell
cd C:\legal-review\backend
.\.venv\Scripts\uvicorn.exe app.main:app --host 127.0.0.1 --port 8000
```

Dari PowerShell lain:

```powershell
Invoke-RestMethod http://127.0.0.1:8000/health
```

Respons yang benar memuat `database` bernilai `connected`. Nilai `unavailable` berarti PostgreSQL tidak terjangkau;
periksa `DB_*`. Hentikan uvicorn dengan Ctrl+C.

Backend menulis log aplikasi ke `C:\legal-review\backend\logs\` (`llm_calls.log`, `mcp_calls.log`; berotasi otomatis,
10 MB × 5). Folder itu terbentuk saat backend pertama kali jalan. Berikan hak tulis ke akun service:

```powershell
New-Item -ItemType Directory -Force C:\legal-review\backend\logs | Out-Null
icacls C:\legal-review\backend\logs /grant "svc-legalreview:(OI)(CI)M" | Out-Null
```

Log ini **berisi teks kontrak**. Jangan bagikan foldernya.

Daftarkan service dengan NSSM:

```powershell
nssm install LegalReviewBackend "C:\legal-review\backend\.venv\Scripts\uvicorn.exe" "app.main:app --host 127.0.0.1 --port 8000 --proxy-headers"
nssm set LegalReviewBackend AppDirectory "C:\legal-review\backend"
nssm set LegalReviewBackend ObjectName ".\svc-legalreview" "PASSWORD_AKUN_SERVICE"
nssm set LegalReviewBackend AppStdout "C:\legal-review-data\logs\backend.out.log"
nssm set LegalReviewBackend AppStderr "C:\legal-review-data\logs\backend.err.log"
nssm set LegalReviewBackend AppRotateFiles 1
nssm set LegalReviewBackend AppRotateBytes 10485760
nssm set LegalReviewBackend Start SERVICE_AUTO_START
nssm start LegalReviewBackend
nssm status LegalReviewBackend
```

Jika service gagal start dengan error 1069 ("logon failure"), beri akun itu hak **Log on as a service** lewat
`secpol.msc` > Local Policies > User Rights Assignment. Jangan memakai `--reload` di server.

---

## 7. Build dan pasang frontend

Frontend membaca alamat backend **saat build**, jadi `VITE_API_BASE_URL` harus diisi sebelum `npm run build`.
Nilai di shell lebih diutamakan daripada file `.env*`.

```powershell
cd C:\legal-review\frontend
npm ci
$env:VITE_API_BASE_URL = "https://legal-api.example.com"
$env:VITE_DEPLOYMENT_MODE = "on_cloud"
npm run build

New-Item -ItemType Directory -Force C:\inetpub\legal-review | Out-Null
robocopy C:\legal-review\frontend\dist C:\inetpub\legal-review /MIR
```

`robocopy` mengembalikan kode 1 saat berhasil menyalin; itu normal. Untuk mengubah alamat backend, build ulang.
Build bisa dilakukan di komputer lain, lalu isi `dist\` disalin ke server.

---

## 8. Reverse proxy, HTTPS, dan pembatasan akses

Gunakan dua hostname: `legal.example.com` (frontend) dan `legal-api.example.com` (backend). Ganti dengan domain Anda.

**Batasi akses dengan daftar IP**, bukan basic auth. Aplikasi mengirim token lewat header `Authorization: Bearer`,
yang bentrok dengan basic auth. Jika server berada di jaringan privat atau di balik VPN, daftar IP ini bisa diganti
dengan blok jaringan internal Anda.

### Pilihan A: Caddy

Pasang Caddy untuk Windows, lalu buat `C:\caddy\Caddyfile`. Path di Caddy memakai garis miring biasa:

```caddyfile
(hanya_internal) {
    # Ganti dengan IP/blok jaringan yang boleh mengakses aplikasi.
    @blocked not remote_ip 203.0.113.0/24 10.0.0.0/8
    respond @blocked 403
}

legal.example.com {
    import hanya_internal
    root * C:/inetpub/legal-review
    try_files {path} /index.html
    file_server
}

legal-api.example.com {
    import hanya_internal
    request_body {
        max_size 50MB
    }
    reverse_proxy 127.0.0.1:8000 {
        transport http {
            read_timeout 300s
            response_header_timeout 300s
        }
    }
}
```

Caddy mengurus sertifikat HTTPS otomatis bila DNS publik mengarah ke server ini dan port 80/443 terbuka.
Untuk jaringan internal tanpa DNS publik, tambahkan `tls internal` di setiap blok situs (browser perlu mempercayai CA Caddy).

Jalankan dan daftarkan sebagai service:

```powershell
caddy validate --config C:\caddy\Caddyfile
nssm install Caddy "C:\caddy\caddy.exe" "run --config C:\caddy\Caddyfile"
nssm start Caddy
```

### Pilihan B: IIS

1. Pasang IIS, **URL Rewrite**, dan **Application Request Routing (ARR)**. Di ARR, aktifkan proxy (Server Proxy Settings) dan set **Time-out** minimal 300 detik.
2. Situs `legal.example.com` menunjuk ke `C:\inetpub\legal-review`. Letakkan `web.config` berikut di folder itu agar rute SPA berfungsi (router frontend memakai history mode):
   ```xml
   <configuration>
     <system.webServer>
       <rewrite>
         <rules>
           <rule name="SPA" stopProcessing="true">
             <match url=".*" />
             <conditions logicalGrouping="MatchAll">
               <add input="{REQUEST_FILENAME}" matchType="IsFile" negate="true" />
               <add input="{REQUEST_FILENAME}" matchType="IsDirectory" negate="true" />
             </conditions>
             <action type="Rewrite" url="/index.html" />
           </rule>
         </rules>
       </rewrite>
     </system.webServer>
   </configuration>
   ```
3. Situs `legal-api.example.com` meneruskan semua permintaan ke `http://127.0.0.1:8000/` lewat aturan rewrite ARR.
   Atur batas unggah di `requestFiltering` > `requestLimits` > `maxAllowedContentLength="52428800"` (50 MB, samakan dengan `APP_MAX_UPLOAD_MB`).
4. Di kedua situs, buka **IP Address and Domain Restrictions**, izinkan hanya IP/blok jaringan Anda, dan atur aksi untuk yang tidak terdaftar ke **Deny (403)**.
5. Pasang sertifikat HTTPS di kedua situs.

---

## 9. Verifikasi

1. Dari jaringan yang diizinkan, buka `https://legal.example.com`. Halaman Home tampil dan menu **Role** di bagian atas terisi.
2. `Invoke-RestMethod https://legal-api.example.com/health` menunjukkan `database` bernilai `connected`.
3. Dari jaringan yang **tidak** diizinkan (misalnya data seluler), kedua hostname menjawab 403, termasuk
   `https://legal-api.example.com/auth/dev-roles`. Jika masih menjawab 200, pembatasan akses belum bekerja.
4. Unggah satu kontrak `.docx` dan jalankan **Run Analysis**. Semua klausa selesai tanpa pesan
   "Analisis selesai: N klausa, N gagal" untuk seluruh klausa.

---

## 10. Update versi

```powershell
# 1. Backup dulu (bagian 11)

# 2. Backend
cd C:\legal-review\backend
git pull                                    # atau salin kode baru
uv sync --frozen --python "C:\Program Files\Python312\python.exe"
.\.venv\Scripts\alembic.exe upgrade head
nssm restart LegalReviewBackend

# 3. Frontend
cd C:\legal-review\frontend
npm ci
$env:VITE_API_BASE_URL = "https://legal-api.example.com"
npm run build
robocopy C:\legal-review\frontend\dist C:\inetpub\legal-review /MIR
```

Jalankan `alembic upgrade head` sebelum me-restart backend. Setelah `git pull` atau menyalin kode, pastikan akun service
masih punya hak baca (`icacls C:\legal-review /grant "svc-legalreview:(OI)(CI)RX" /T`).

---

## 11. Backup dan pemulihan

Yang harus di-backup:

1. **Database.** Berisi analisis, validasi, keputusan approval, dan audit log.
   ```powershell
   & "C:\Program Files\PostgreSQL\16\bin\pg_dump.exe" -U postgres -h 127.0.0.1 -Fc legal_review -f "D:\backup\legal_review_$(Get-Date -Format yyyy-MM-dd).dump"
   ```
2. **Object storage** (`C:\legal-review-data\object_storage`). File kontrak asli; database hanya menyimpan referensinya.
   ```powershell
   Compress-Archive -Path C:\legal-review-data\object_storage -DestinationPath "D:\backup\object_storage_$(Get-Date -Format yyyy-MM-dd).zip"
   ```
3. **`backend\.env` dan kunci GCP.** Simpan di tempat terpisah dan terenkripsi.

Jadwalkan perintah di atas dengan Task Scheduler. Pemulihan: `pg_restore.exe -U postgres -h 127.0.0.1 -d legal_review <file.dump>`,
lalu kembalikan object storage ke path yang sama. Database dan object storage harus berasal dari waktu backup yang sama.

---

## 12. Pemecahan masalah

| Gejala | Penyebab umum | Tindakan |
|---|---|---|
| Semua halaman menjawab 401 | `APP_ENVIRONMENT` bukan `development` | Set `development` (lihat bagian 4) lalu `nssm restart LegalReviewBackend` |
| Menu Role kosong | `/auth/dev-roles` mengembalikan 404 (bukan development) atau backend tidak terjangkau | Cek `APP_ENVIRONMENT` dan alamat `VITE_API_BASE_URL` |
| `database: unavailable` | PostgreSQL mati atau `DB_*` salah | Cek service PostgreSQL di `services.msc`, cek `DB_*` |
| `permission denied to create extension "vector"` | Ekstensi belum dibuat oleh superuser | Jalankan `CREATE EXTENSION` sebagai `postgres` (bagian 3) |
| Service gagal start, error 1069 | Akun service belum punya hak "Log on as a service" | Atur lewat `secpol.msc` (bagian 6) |
| Service start lalu langsung berhenti | Akun service tidak bisa membaca venv, `.env`, atau interpreter Python | Cek `backend.err.log`; ulangi `icacls` di bagian 2 dan pastikan Python dipasang untuk semua user |
| Error menulis log (`PermissionError` di `logs`) | Akun service belum punya hak tulis ke `backend\logs` | Ulangi `icacls` di bagian 6 |
| `libpq not found` | Perintah memakai Python selain `backend\.venv` | Gunakan `.\.venv\Scripts\...` |
| "Gagal memuat: Failed to fetch" | `VITE_API_BASE_URL` salah saat build, atau proxy menolak | Build ulang frontend, cek log Caddy atau IIS |
| `404 Publisher model ... not found` | Model tidak tersedia di `LLM_CLOUD_LOCATION` | Ikuti model terverifikasi di `.env.example` |
| Semua klausa gagal | ZDR belum dikonfirmasi, atau kredensial MCP/Vertex salah | Cek `LLM_ZERO_DATA_RETENTION_CONFIRMED`, `LLM_LEGAL_KNOWLEDGE_API_KEY`, dan file kunci GCP |
| Upload ditolak (413) | Batas ukuran proxy lebih kecil dari file | Samakan dengan `APP_MAX_UPLOAD_MB` |

Lihat log backend:

```powershell
Get-Content C:\legal-review-data\logs\backend.err.log -Tail 100 -Wait
```

---

## 13. Batasan yang harus diketahui

Berikut kondisi kode saat ini. Item 1 menentukan apakah deployment layak dipakai.

1. **Belum ada autentikasi untuk production.** Hanya mode `development` yang punya pengguna (token statis).
   `GET /auth/dev-roles` membagikan semua token tanpa login. Akses harus dibatasi dengan VPN atau daftar IP (bagian 8).
   Untuk pengguna sungguhan perlu SSO/OIDC lewat `set_auth_backend`, yang belum dibuat.
2. **CORS terbuka untuk semua origin** (`allow_origins=["*"]` di `backend\app\main.py`). Batasi ke domain frontend.
3. **Backend berjalan dengan satu proses uvicorn.** Cukup untuk uji coba internal; analisis kontrak berjalan di request yang sama.
4. **`README.md` di root masih menyebut DeepSeek, Ollama, dan `APP_DEPLOYMENT_MODE`.** Itu sudah usang; ikuti panduan ini dan `backend\.env.example`.
