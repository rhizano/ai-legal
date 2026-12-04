# Panduan Deployment dengan Docker

Panduan ini menjalankan Legal Document Review di satu server Ubuntu (22.04/24.04) dengan Docker Compose:

- **db:** PostgreSQL 16 dengan pgvector (image `pgvector/pgvector:pg16`). Ekstensi `vector` dan `pg_trgm` serta role aplikasi
  dibuat oleh skrip `docker/db-init/10-app-role.sh` saat database pertama kali dijalankan.
- **backend:** FastAPI (Python 3.11), image dibuild dari `backend/Dockerfile`.
- **frontend:** Vue 3 yang dibuild menjadi file statis dan disajikan nginx, image dibuild dari `frontend/Dockerfile`.
- **Layanan eksternal:** Vertex AI (LLM dan embedding) dan Aturan.org MCP (sumber regulasi).

> **Baca bagian [Batasan yang harus diketahui](#13-batasan-yang-harus-diketahui) sebelum mulai.**
> Aplikasi ini belum punya login untuk production. Deployment yang berfungsi saat ini hanya aman jika
> akses jaringannya dibatasi (VPN atau daftar IP yang diizinkan).

Untuk instalasi tanpa Docker (systemd dan nginx), lihat [DEPLOYMENT_LINUX.md](DEPLOYMENT_LINUX.md).

---

## 1. Arsitektur

```
Browser ──> nginx host (TLS, daftar IP) ──> 127.0.0.1:8080 ──> frontend (nginx, port 8080)
                                                                 ├─ /        file statis SPA
                                                                 └─ /api/*   ──> backend:8000 ──> db:5432
```

| Container | Image | Port | Data permanen (named volume) |
|---|---|---|---|
| `db` | `pgvector/pgvector:pg16` | tidak dipublikasikan | `pgdata` |
| `backend` | `legal-review-backend:latest` | tidak dipublikasikan | `object_storage` (file kontrak asli), `backend_logs` (log LLM/MCP) |
| `frontend` | `legal-review-frontend:latest` | `127.0.0.1:8080` | tidak ada |

- Frontend dibuild dengan `VITE_API_BASE_URL=/api`. Browser hanya memanggil satu origin, dan nginx di container frontend
  meneruskan `/api/<path>` ke `http://backend:8000/<path>`.
- Hanya port frontend yang dipublikasikan, secara default ke `127.0.0.1`. Backend dan database hanya terjangkau di jaringan internal compose.
- Kedua image berjalan sebagai user non-root: backend dengan UID 10001, frontend dengan user `nginx` dari image `nginx-unprivileged`.
- Backend terhubung ke database sebagai role biasa (`POSTGRES_APP_USER`, default `legal`) yang memiliki database aplikasi,
  bukan sebagai superuser. Superuser (`POSTGRES_USER`) hanya dipakai skrip init, backup, dan pemulihan. Pembagian ini sama
  dengan [DEPLOYMENT_LINUX.md](DEPLOYMENT_LINUX.md) bagian 3.
- Nama volume diawali nama project compose `legal-review`, misalnya `legal-review_pgdata`.

---

## 2. Prasyarat

| Komponen | Catatan |
|---|---|
| Docker Engine dan plugin compose | Ikuti [Install Docker Engine on Ubuntu](https://docs.docker.com/engine/install/ubuntu/). Paket `docker.io` bawaan apt sering terlalu lama. Cek dengan `docker compose version`. |
| git | Untuk mengambil kode |
| Akun GCP | Project dengan Vertex AI API aktif, service account berperan `Vertex AI User`, plus file kunci JSON |
| Akun Aturan.org | API key untuk mengambil regulasi |
| nginx di host (disarankan) | Reverse proxy dengan HTTPS dan pembatasan IP (bagian 7) |

Python, Node.js, dan PostgreSQL tidak perlu dipasang di host. Semuanya ada di dalam image.

Ambil kode, misalnya ke `/opt/legal-review`:

```bash
sudo mkdir -p /opt/legal-review && sudo chown "$USER" /opt/legal-review
git clone <url-repository> /opt/legal-review
cd /opt/legal-review
```

Semua perintah `docker compose` di panduan ini dijalankan dari folder root repository (yang berisi `docker-compose.yml`).

---

## 3. Konfigurasi

Ada dua file konfigurasi. Keduanya tidak boleh di-commit.

| File | Isi | Dibaca oleh |
|---|---|---|
| `.env` (root) | Variabel Docker: password database, path kunci GCP, port frontend | `docker compose` (interpolasi `docker-compose.yml`) |
| `backend/.env` | Setting backend `APP_*` dan `LLM_*` | Container backend (`env_file`) |

### 3.1 `.env` di root

```bash
cp .env.docker.example .env
openssl rand -hex 24          # salin hasilnya ke POSTGRES_PASSWORD
openssl rand -hex 24          # salin hasil kedua ke POSTGRES_APP_PASSWORD
nano .env
```

| Variabel | Default | Keterangan |
|---|---|---|
| `POSTGRES_PASSWORD` | kosong | **Wajib.** Password superuser. Compose berhenti dengan pesan `set POSTGRES_PASSWORD in .env` bila kosong. |
| `POSTGRES_APP_PASSWORD` | kosong | **Wajib.** Password role aplikasi yang dipakai backend. Gunakan nilai yang berbeda dari `POSTGRES_PASSWORD`. |
| `POSTGRES_USER` | `postgres` | Superuser, hanya untuk skrip init, backup, dan pemulihan |
| `POSTGRES_APP_USER` | `legal` | Role biasa (bukan superuser) pemilik database, dipakai backend. Harus berbeda dari `POSTGRES_USER`. |
| `POSTGRES_DB` | `legal_review` | Nama database aplikasi |
| `GCP_SA_KEY_FILE` | `./secrets/gcp-sa.json` | Path kunci GCP di host (bagian 4) |
| `FRONTEND_BIND_ADDRESS` | `127.0.0.1` | Alamat host untuk port frontend (bagian 7) |
| `FRONTEND_PORT` | `8080` | Port host untuk UI dan `/api` |
| `VITE_DEPLOYMENT_MODE` | `on_cloud` | Mode yang tampil di UI, ditetapkan saat build image |
| `RUN_MIGRATIONS` | `true` | Menjalankan `alembic upgrade head` setiap backend start |

Semua variabel `POSTGRES_*` hanya dipakai saat volume `pgdata` masih kosong (skrip `docker/db-init/10-app-role.sh` juga
hanya berjalan saat itu). Mengubahnya setelah itu tidak mengganti user atau password di database yang sudah ada.

### 3.2 `backend/.env`

```bash
cp backend/.env.example backend/.env
nano backend/.env
```

Ubah nilai berikut. Nama variabel sama dengan `backend/.env.example`:

```env
# --- Application ---
# Harus "development" untuk saat ini. Lihat catatan di bawah.
APP_ENVIRONMENT=development
APP_DEBUG=false

# Ganti SEMUA token dev dengan string acak yang panjang (contoh: openssl rand -hex 32).
APP_DEV_TOKEN_COMPLIANCE=...
APP_DEV_TOKEN_LEGAL_COUNSEL=...
APP_DEV_TOKEN_LEGAL=...
APP_DEV_TOKEN_FINANCE=...
APP_DEV_TOKEN_TAX=...
APP_DEV_TOKEN_PROCUREMENT=...

# --- Vertex AI ---
LLM_CLOUD_PROJECT=id-project-gcp-anda
LLM_CLOUD_LOCATION=global
# Isi true hanya jika Zero-Data Retention sudah dikonfirmasi untuk project ini.
LLM_ZERO_DATA_RETENTION_CONFIRMED=true

# --- Aturan.org MCP ---
LLM_LEGAL_KNOWLEDGE_API_KEY=atorg_key_anda
```

Nilai berikut **ditimpa** oleh `docker-compose.yml`, jadi isinya di `backend/.env` tidak berpengaruh di Docker:

| Variabel | Nilai di container |
|---|---|
| `DB_HOST`, `DB_PORT`, `DB_USER`, `DB_PASSWORD`, `DB_NAME`, `DB_DRIVER` | `db`, `5432`, lalu `POSTGRES_APP_USER`, `POSTGRES_APP_PASSWORD`, dan `POSTGRES_DB` dari `.env` root |
| `APP_OBJECT_STORAGE_DIR` | `/app/var/object_storage` (volume `object_storage`) |
| `LLM_CLOUD_CREDENTIALS_FILE` | `/run/secrets/gcp-sa.json` (file dari `GCP_SA_KEY_FILE`) |

**Mengapa `APP_ENVIRONMENT=development`.** Di luar `development`, backend tidak memasang daftar pengguna sama sekali.
Setiap endpoint terproteksi menjawab 401 dan tidak ada cara login, jadi aplikasi tidak bisa dipakai. Mode `development`
memasang token statis per role (Legal Officer, Legal Counsel, Legal Reviewer, Finance Reviewer, Tax Reviewer), dan menu Role
di UI memakainya.

**Konsekuensi keamanan.** Endpoint `GET /auth/dev-roles` (lewat proxy: `/api/auth/dev-roles`) tidak meminta login dan
mengembalikan semua token role. Siapa pun yang bisa menjangkau aplikasi bisa mengambil token itu dan bertindak sebagai role apa pun.
Mengganti nilai token tidak mengubah hal ini. Karena itu akses **harus** dibatasi di lapisan jaringan (bagian 7).

Catatan lain:

- `LLM_ZERO_DATA_RETENTION_CONFIRMED=false` membuat setiap klausa gagal dianalisis.
- Nilai model (`LLM_CLOUD_MODEL`, `LLM_CLOUD_EMBEDDING_MODEL`, dll.) ikut `backend/.env.example`.
- Kunci API Aturan.org juga bisa disimpan lewat halaman Configuration di aplikasi. Nilai di halaman itu mengalahkan `.env`.
- Perubahan `backend/.env` berlaku setelah container dibuat ulang: `docker compose up -d backend`.

Batasi izin kedua file:

```bash
chmod 600 .env backend/.env
```

---

## 4. Kunci service account GCP

Unggah file kunci JSON ke server (misalnya ke `~/gcp-sa.json`), lalu pasang dengan pemilik UID 10001 (user backend di container):

```bash
mkdir -p secrets
sudo install -m 400 -o 10001 -g 10001 ~/gcp-sa.json secrets/gcp-sa.json
shred -u ~/gcp-sa.json        # hapus salinan asal
```

- Folder `secrets/` sudah diabaikan oleh `.gitignore`.
- File di-mount read-only ke `/run/secrets/gcp-sa.json` di container backend.
- Jika file tidak ada di path `GCP_SA_KEY_FILE`, `docker compose up` berhenti dengan pesan
  `bind source path does not exist`. Compose sengaja diset `create_host_path: false`. Tanpa setelan itu Docker membuat
  **folder** kosong di path tersebut, container tetap jalan, dan setiap panggilan Vertex AI gagal. Jika folder seperti itu
  sudah terlanjur ada, hapus folder itu lalu pasang file kuncinya.

---

## 5. Build dan jalankan

```bash
docker compose up -d --build
docker compose ps
```

Build pertama memerlukan beberapa menit (mengunduh base image, `uv sync`, `npm ci`, `vite build`).

Urutan start diatur oleh healthcheck:

1. `db` start. Pada start pertama (volume `pgdata` kosong), skrip `docker/db-init/10-app-role.sh` berjalan sebagai superuser:
   membuat ekstensi `vector` dan `pg_trgm` (ekstensi `vector` hanya bisa dibuat superuser), lalu role `POSTGRES_APP_USER`
   sebagai pemilik database dan schema `public`. Healthcheck `pg_isready` lewat TCP baru lolos setelah skrip ini selesai.
2. `backend` start setelah `db` sehat. Entrypoint menjalankan `alembic upgrade head` dulu (sebagai role aplikasi), lalu uvicorn.
   Migrasi pertama memakai `CREATE EXTENSION IF NOT EXISTS`, jadi tidak perlu hak superuser karena ekstensinya sudah ada.
3. `frontend` start setelah `/health` backend menjawab.

Kolom `STATUS` di `docker compose ps` harus `healthy` untuk ketiga container. Jika backend gagal start, lihat
`docker compose logs backend` (biasanya error migrasi atau koneksi database).

---

## 6. Verifikasi

Di server:

```bash
curl -s http://127.0.0.1:8080/api/health
```

Respons yang benar memuat `"database":"connected"` dan `"environment":"development"`.

Lalu buka aplikasi lewat hostname di bagian 7 (atau lewat tunnel SSH: `ssh -L 8080:127.0.0.1:8080 user@server`, lalu buka
`http://localhost:8080`):

1. Halaman Home tampil dan menu **Role** di bagian atas terisi.
2. Membuka langsung URL halaman dalam (misalnya `/review`) tidak menghasilkan 404.
3. Unggah satu kontrak `.docx` dan jalankan **Run Analysis**. Semua klausa selesai tanpa pesan
   "Analisis selesai: N klausa, N gagal" untuk seluruh klausa.

Langkah 3 adalah **uji penerimaan** deployment. Langkah ini yang pertama kali menguji dari dalam container: membaca file kunci GCP
(pemilik UID 10001, mode 400), koneksi HTTPS keluar ke Vertex AI dan ke Aturan.org, serta penulisan ke volume `object_storage`.
Uji sebelum rilis hanya memakai kunci tiruan, jadi jangan anggap deployment selesai sebelum langkah ini berhasil. Jika gagal,
lihat `docker compose logs backend` dan baris Vertex AI dan "Semua klausa gagal" di bagian 12.

Halaman dokumentasi API (`/docs`) tidak berfungsi lewat `/api`, karena halaman itu memuat `/openapi.json` tanpa prefix.
Spesifikasi API tetap bisa diambil dari `/api/openapi.json`.

---

## 7. Akses jaringan

**Port yang dipublikasikan Docker melewati ufw.** Docker menulis aturan iptables sendiri, sehingga `ufw deny 8080` tidak menutup
port container. Karena itu `docker-compose.yml` mengikat port frontend ke `127.0.0.1` secara default.

Pilihan yang disarankan: nginx di host sebagai reverse proxy dengan HTTPS dan daftar IP, meneruskan ke `http://127.0.0.1:8080`.
Cukup satu hostname, karena `/api` sudah ditangani container frontend.

**Batasi akses dengan daftar IP**, bukan basic auth. Aplikasi mengirim token lewat header `Authorization: Bearer`,
yang bentrok dengan basic auth nginx.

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
    server_name legal.example.com;
    return 301 https://$host$request_uri;
}

server {
    listen 443 ssl;
    server_name legal.example.com;
    ssl_certificate     /etc/letsencrypt/live/legal.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/legal.example.com/privkey.pem;

    if ($legal_allowed = 0) { return 403; }

    # Samakan dengan APP_MAX_UPLOAD_MB (default 50).
    client_max_body_size 50m;

    location / {
        proxy_pass http://127.0.0.1:8080;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 300s;             # analisis kontrak bisa berjalan beberapa menit
        proxy_send_timeout 300s;
    }
}
```

```bash
sudo apt install nginx certbot python3-certbot-nginx
sudo ln -s /etc/nginx/sites-available/legal-review /etc/nginx/sites-enabled/
sudo certbot --nginx -d legal.example.com
sudo nginx -t && sudo systemctl reload nginx
```

Jalankan `certbot` sebelum `nginx -t` bila sertifikat belum ada, atau komentari dulu blok `ssl_*` sampai sertifikat terbit.
Buka port 80 dan 443 di ufw (`sudo ufw allow 'Nginx Full'`).

Alternatif: jika server hanya terjangkau dari jaringan privat atau VPN, isi `FRONTEND_BIND_ADDRESS=0.0.0.0` (atau IP antarmuka
privat) di `.env`, lalu `docker compose up -d`. Jangan lakukan ini di server dengan IP publik.

Uji dari jaringan yang **tidak** diizinkan (misalnya data seluler):

```bash
curl -s -o /dev/null -w '%{http_code}\n' https://legal.example.com/api/auth/dev-roles
```

Hasil harus `403`. Jika `200`, pembatasan akses belum bekerja.

---

## 8. Skrip pemeliharaan

Skrip di folder `backend` ada di image dan dijalankan di container backend yang sedang berjalan:

```bash
# Baca ulang Pasal Aturan.org yang lebih tua dari LLM_MCP_KB_REFRESH_HOURS (memakai kredit Aturan.org)
docker compose exec backend python refresh_regulations.py

# Baca ulang semua Pasal Aturan.org
docker compose exec backend python refresh_regulations.py --all

# Index ulang regulasi yang belum punya chunk
docker compose exec backend python reindex_existing_regulations.py
```

`seed_sample_regulations.py` hanya untuk pengujian (menulis file regulasi contoh). Jangan jalankan di data production.

Untuk menjalankan perintah sekali jalan tanpa migrasi: `docker compose run --rm -e RUN_MIGRATIONS=false backend <perintah>`.

---

## 9. Update versi

```bash
# 1. Backup dulu (bagian 10)
cd /opt/legal-review
git pull
docker compose up -d --build
docker image prune -f        # hapus image lama yang tidak terpakai
```

Backend menjalankan `alembic upgrade head` sebelum start, jadi migrasi baru ikut terpasang. Volume data tidak tersentuh.

---

## 10. Backup dan pemulihan

Yang harus di-backup:

1. **Database.** Berisi analisis, validasi, keputusan approval, dan audit log.
   ```bash
   docker compose exec -T db pg_dump -U postgres -Fc legal_review > backup_$(date +%F).dump
   ```
2. **Object storage** (volume `legal-review_object_storage`). File kontrak asli; database hanya menyimpan referensinya.
   ```bash
   docker run --rm -v legal-review_object_storage:/data -v "$PWD":/backup alpine \
     tar czf /backup/object_storage_$(date +%F).tar.gz -C /data .
   ```
3. **`.env`, `backend/.env`, dan `secrets/gcp-sa.json`.** Simpan di tempat terpisah dan terenkripsi.

Backup dan pemulihan memakai superuser. Ganti `postgres` dan `legal_review` jika `POSTGRES_USER` atau `POSTGRES_DB` diubah.

Pemulihan (database dan object storage harus berasal dari waktu backup yang sama):

```bash
docker compose stop backend frontend

# Database: hapus isi lama lalu pulihkan dari dump. Kepemilikan objek (role aplikasi) ikut dipulihkan.
docker compose exec -T db pg_restore -U postgres -d legal_review --clean --if-exists < backup_YYYY-MM-DD.dump

# Object storage
docker run --rm -v legal-review_object_storage:/data -v "$PWD":/backup alpine \
  sh -c 'rm -rf /data/* && tar xzf /backup/object_storage_YYYY-MM-DD.tar.gz -C /data && chown -R 10001:10001 /data'

docker compose up -d
```

`docker compose down` aman dipakai. **Jangan** memakai `docker compose down -v`, karena opsi `-v` menghapus volume database,
object storage, dan log.

---

## 11. Log

```bash
docker compose logs -f backend
docker compose logs -f frontend
```

Backend juga menulis log panggilan LLM dan MCP ke volume `legal-review_backend_logs` (`/app/logs` di container).
Berkas ini dirotasi harian dan disimpan sesuai `APP_CALL_LOG_RETENTION_DAYS`, tetapi **berisi teks kontrak**.
Perlakukan sebagai data sensitif dan jangan salin ke luar server tanpa alasan.

```bash
docker compose exec backend ls -l /app/logs
```

---

## 12. Pemecahan masalah

| Gejala | Penyebab umum | Tindakan |
|---|---|---|
| `set POSTGRES_PASSWORD in .env` atau `set POSTGRES_APP_PASSWORD in .env` | `.env` root belum dibuat atau password kosong | Ikuti bagian 3.1 |
| `env file .../backend/.env not found` | `backend/.env` belum dibuat | Ikuti bagian 3.2 |
| `bind source path does not exist` | File kunci GCP tidak ada di `GCP_SA_KEY_FILE` | Ikuti bagian 4 |
| Semua halaman menjawab 401 | `APP_ENVIRONMENT` bukan `development` | Set `development` di `backend/.env`, lalu `docker compose up -d backend` |
| Menu Role kosong | `/api/auth/dev-roles` menjawab 404 (bukan development) atau backend tidak terjangkau | Cek `APP_ENVIRONMENT` dan `docker compose ps` |
| `database: unavailable`, atau `password authentication failed for user "legal"` di log backend | Container `db` mati, atau password di volume `pgdata` berbeda dengan `POSTGRES_APP_PASSWORD` | `docker compose ps`, `docker compose logs db`. Password lama tetap berlaku sampai diubah: `docker compose exec db psql -U postgres -c "ALTER ROLE legal PASSWORD 'password-baru'"`. |
| Log `db` memuat `POSTGRES_APP_USER must differ from POSTGRES_USER`, lalu backend gagal dengan `role "..." does not exist` | Kedua nama user sama. Skrip init berhenti, `db` di-restart dan berjalan tanpa role aplikasi karena init tidak diulang. | Pakai nama berbeda di `.env`, hapus volume `pgdata` yang setengah jadi (`docker compose down`, lalu `docker volume rm legal-review_pgdata`, hanya pada instalasi baru tanpa data), lalu `docker compose up -d` |
| Vertex AI gagal, `Permission denied` atau `Is a directory` pada `/run/secrets/gcp-sa.json` | Pemilik file bukan UID 10001, atau path kunci berupa folder | Ulangi bagian 4 |
| Upload ditolak (413) | File lebih besar dari 50 MB, atau `client_max_body_size` di nginx host lebih kecil | Samakan dengan `APP_MAX_UPLOAD_MB` di nginx host dan `frontend/nginx.conf`. `frontend/nginx.conf` ikut dibuild ke image, jadi setelah mengubahnya jalankan `docker compose up -d --build frontend`. Perubahan `APP_MAX_UPLOAD_MB` berlaku setelah `docker compose up -d backend`. |
| `/api/...` menjawab 502 atau 504 | Backend belum sehat atau sedang restart; 504 berarti request lebih dari 300 detik | `docker compose ps`, `docker compose logs backend` |
| `port is already allocated` | Port `FRONTEND_PORT` sudah dipakai proses lain | Ganti `FRONTEND_PORT` di `.env`, sesuaikan `proxy_pass` di nginx host |
| `404 Publisher model ... not found` | Model tidak tersedia di `LLM_CLOUD_LOCATION` | Ikuti model terverifikasi di `backend/.env.example` |
| Semua klausa gagal | ZDR belum dikonfirmasi, atau kredensial MCP/Vertex salah | Cek `LLM_ZERO_DATA_RETENTION_CONFIRMED`, `LLM_LEGAL_KNOWLEDGE_API_KEY`, dan file kunci GCP |

---

## 13. Batasan yang harus diketahui

Batasan aplikasi di [DEPLOYMENT_LINUX.md bagian 13](DEPLOYMENT_LINUX.md#13-batasan-yang-harus-diketahui) juga berlaku di sini,
terutama belum adanya autentikasi production dan CORS yang terbuka. Tambahan khusus Docker:

1. **Build image di server tujuan.** Image mengikuti arsitektur mesin tempat build (amd64 atau arm64). `docker compose up -d --build`
   di server Ubuntu menghasilkan arsitektur yang benar. Jika build di mesin lain, gunakan `docker buildx build --platform linux/amd64`.
2. **Backend berjalan dengan satu proses uvicorn.** Analisis kontrak berjalan di request yang sama, jadi analisis panjang
   menahan satu koneksi sampai 300 detik.
3. **Nilai `VITE_*` ditetapkan saat build.** Mengubah `VITE_DEPLOYMENT_MODE` memerlukan `docker compose up -d --build frontend`.
4. **Migrasi berjalan setiap backend start.** Matikan dengan `RUN_MIGRATIONS=false` jika migrasi ingin dijalankan manual.
