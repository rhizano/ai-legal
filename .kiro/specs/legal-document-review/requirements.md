# Requirements Document

> Dokumen Kebutuhan (Requirements)

## Introduction
<!-- Pendahuluan -->

Dokumen ini menetapkan kebutuhan untuk sebuah AI-Powered Legal Document Review & Compliance Checker. Sistem ini mengotomatiskan analisis kepatuhan dokumen kontrak terhadap knowledge base peraturan perundang-undangan Indonesia dan artikel/analisis hukum. Sistem melakukan ingestion dan indexing peraturan, melakukan parsing kontrak yang diunggah, menjalankan analisis kepatuhan klausa demi klausa menggunakan Retrieval-Augmented Generation (RAG) dengan hybrid search dan reranking, mengklasifikasikan risiko, mengusulkan amendemen redline, dan menghasilkan laporan audit yang dapat diekspor. Sistem beroperasi sebagai asisten Human-in-the-Loop untuk yurisdiksi Indonesia dan tidak menggantikan keputusan hukum formal.

> **Sinkronisasi (November 2026):** dokumen ini telah diselaraskan dengan aplikasi yang berjalan. Perubahan utama: penyedia LLM/embedding hanya Vertex AI dan Legal_Knowledge_API hanya Aturan_MCP (Kebutuhan 21); upload kontrak hanya .docx (8.2–8.4 ditangguhkan); Green_Flag mensyaratkan Citation terverifikasi dan Red_Flag tanpa Citation diturunkan (13.2, 13.4, 13.5); hierarki norma, lex posterior, dan pemilihan sitasi (13.7); filter Perda berdasarkan Domisili_Para_Pihak (12.9, 12.10, 13.8); status per Pasal, refresh, dan cache Aturan_MCP (3.15–3.22); Jenis KUHPerdata; mode analisis ulang (12.6, 12.7); Revised_Document track changes (15.7); aturan persetujuan (17.8, 17.9); Token_Usage dan zona waktu UTC+7 (20.9–20.12).

## Glossary
<!-- Glosarium -->

- **System**: Keseluruhan aplikasi AI-Powered Legal Document Review & Compliance Checker.
- **Ingestion_Engine**: Subsistem yang mengimpor dokumen peraturan dan artikel hukum ke dalam Knowledge_Base, melalui upload manual atau pemanggilan Legal_Knowledge_API.
- **Knowledge_Base**: Repositori terindeks berisi peraturan Indonesia dan artikel hukum yang digunakan sebagai sumber grounding untuk analisis.
- **Legal_Knowledge_API**: Integrasi ke layanan pengetahuan hukum eksternal berbasis AI yang dipanggil oleh System untuk menemukan dan membaca peraturan serta artikel hukum Indonesia yang relevan dengan sebuah Clause guna mendukung review, serta untuk mengisi dan memutakhirkan Knowledge_Base. Implementasi default adalah Aturan.org MCP (lihat Aturan_MCP); nama Legal_Knowledge_API dipertahankan sebagai istilah umum yang dirujuk oleh kebutuhan lain.
- **Aturan_MCP**: Server Model Context Protocol (MCP) milik Aturan.org yang diakses melalui Streamable HTTP pada endpoint `https://mcp.aturan.org/mcp`, menyediakan legal knowledge layer atas peraturan perundang-undangan Indonesia. Aturan_MCP adalah implementasi konkret dari Legal_Knowledge_API yang digunakan System. Autentikasi dilakukan dengan API Key yang dikirim sebagai HTTP header `Authorization: Bearer <API_KEY>`.
- **MCP_Tool**: Salah satu tool yang diekspos oleh Aturan_MCP, yaitu tepat satu dari `cari_peraturan_terkait` (discovery regulasi), `cari_pasal_terkait` (discovery norma/Pasal), `cari_judul_peraturan` (resolusi identitas regulasi, literal/full-text), `baca_isi_pasal` (membaca bunyi satu Pasal), dan `baca_isi_pasal_batch` (membaca hingga 20 Pasal dalam satu pemanggilan).
- **Regulation_Id**: Identifier regulasi 6 digit (`^[0-9]{6}$`) yang dikembalikan oleh MCP_Tool Aturan.org dan digunakan untuk membaca bunyi Pasal; nilai ini hanya boleh berasal dari hasil retrieval dan tidak boleh direkayasa atau ditebak.
- **Regulation_Document**: Sebuah rekaman peraturan hukum yang disimpan dalam Knowledge_Base. Jenis Peraturan dibatasi pada {UU, Perppu, PP, Perpres, Keppres, Permen, POJK, PBI, Perda, KUHPerdata}. Rekaman hasil Aturan_MCP disimpan per Pasal; Perda membawa Wilayah penerbitnya.
- **Jenis_Tidak_Didukung**: Jenis peraturan yang dikembalikan Aturan_MCP tetapi tidak dapat disimpan atau dikutip (mis. Peraturan Gubernur/Bupati/Walikota, Surat Edaran). Kandidat dengan jenis ini dilewati sebelum dibaca.
- **Wilayah**: Wilayah penerbit sebuah Perda (mis. "Provinsi DKI Jakarta", "Kota Surakarta"), diambil dari nama peraturan.
- **Domisili_Para_Pihak**: Wilayah (provinsi dan kabupaten/kota) tempat para pihak sebuah Contract_Document berdomisili, diekstraksi dari teks kontrak. Menentukan Perda mana yang boleh dipakai sebagai bukti dan Citation.
- **Status_Pasal**: Status keberlakuan sebuah Pasal menurut Aturan_MCP (`status_pasal`: diubah/dicabut beserta peraturan pengubahnya), yang dapat berbeda dari status peraturan induknya.
- **Legal_Article**: Sebuah analisis atau artikel referensi hukum yang disimpan dalam Knowledge_Base.
- **Indexer**: Subsistem yang melakukan chunking yang sadar hierarki (hierarchy-aware) dan membangun hybrid search index.
- **Hybrid_Search_Index**: Index gabungan dense-embedding (vektor) dan BM25 sparse-keyword atas Knowledge_Base.
- **Contract_Parser**: Subsistem yang melakukan parsing file kontrak yang diunggah dan memisahkannya menjadi klausa.
- **Contract_Document**: Sebuah file kontrak yang diunggah (.docx) yang diajukan untuk direview. Format .pdf masih dikenali untuk rekaman lama, tetapi upload baru hanya menerima .docx.
- **Revised_Document**: File .docx hasil revisi sebuah Contract_Document yang memuat Redline sebagai Word track changes (penghapusan dan penyisipan) serta satu komentar per klausa yang direvisi.
- **Token_Usage**: Catatan jumlah token input dan output (termasuk token thinking) per pemanggilan LLM/embedding, yang diakumulasikan untuk Dashboard.
- **Clause**: Bagian dari Contract_Document yang telah dipisahkan dan diklasifikasikan (misalnya Confidentiality, Limitation of Liability, Rights and Obligations, Termination, Dispute Resolution).
- **Analysis_Engine**: Subsistem berbasis RAG yang mengevaluasi klausa terhadap peraturan yang di-retrieve.
- **Reranking_Engine**: Komponen cross-encoder yang mengurutkan ulang kandidat peraturan hasil retrieval berdasarkan relevansi terhadap suatu klausa.
- **Risk_Classification**: Tingkat risiko yang diberikan pada sebuah klausa: Red Flag, Yellow Flag, atau Green Flag.
- **Red_Flag**: Klasifikasi risiko tinggi yang menunjukkan klausa yang secara eksplisit melanggar provisi wajib suatu peraturan. Red_Flag selalu membawa Citation terverifikasi atas provisi yang dilanggar.
- **Yellow_Flag**: Klasifikasi risiko sedang yang menunjukkan klausa yang ambigu, tidak standar, berpotensi menimbulkan sengketa, atau tidak memiliki dasar hukum yang dapat diverifikasi.
- **Green_Flag**: Klasifikasi patuh: ditemukan Citation terverifikasi dan klausa sesuai dengannya serta dengan praktik standar. Klausa tanpa Citation terverifikasi tidak pernah Green_Flag.
- **Citation**: Referensi hukum yang eksak (misalnya "Pasal 1338 KUHPerdata", "UU No. 11 Tahun 2008 Pasal 18") yang dilampirkan pada sebuah temuan.
- **Redline**: Usulan perubahan frasa atau amendemen untuk sebuah Clause yang bermasalah.
- **Precedent**: Sebuah kontrak lampau, kasus hukum, atau keputusan legal internal yang tersimpan dalam Knowledge_Base untuk referensi.
- **Approved_Document**: Sebuah Contract_Document final yang telah disetujui/difinalisasi sebelumnya, disimpan dalam Knowledge_Base sebagai referensi pola klausa yang telah diterima (approved pattern). Approved_Document berfungsi sebagai referensi pendukung dan bukan sebagai dasar utama penilaian risiko maupun sebagai sumber Citation hukum.
- **Document_Category**: Kategori dokumen dalam taksonomi yang dikonfigurasi (misalnya NDA, Perjanjian Kerja Sama, Perjanjian Pengadaan, Perjanjian Sewa) yang digunakan untuk mengklasifikasikan dan menyimpan dokumen.
- **Dashboard**: Antarmuka pengguna berbasis web yang menampilkan dokumen dan hasil analisis.
- **Audit_Report**: Dokumen yang dapat diekspor (.pdf atau .docx) yang merangkum hasil review.
- **Audit_Log**: Catatan persisten atas tindakan pengguna dan sistem.
- **User**: Anggota Tim Legal Korporat, Legal Officer, Legal Counsel, anggota tim Finance, anggota tim Tax, atau anggota Unit Bisnis/Pengadaan yang menggunakan System. Setiap User memiliki peran yang menentukan tindakan yang diizinkan.

## Requirements
<!-- Kebutuhan -->

### Kebutuhan 1: Ingestion Konten Peraturan dan Hukum

**Kisah Pengguna:** Sebagai Legal Officer, saya ingin mengimpor peraturan dan artikel hukum ke dalam knowledge base, agar analisis kontrak didasarkan pada sumber hukum Indonesia yang otoritatif.

> Catatan: Kebutuhan ini mencakup ingestion manual (unggah oleh User). Ingestion otomatis melalui pemanggilan API pengetahuan hukum berbasis AI dicakup pada Kebutuhan 3.

#### Kriteria Penerimaan

1. WHEN seorang User mengunggah file peraturan (.pdf, .docx, .txt, atau .html; Jenis salah satu dari UU, Perppu, PP, Perpres, Keppres, Permen, POJK, PBI, Perda, atau KUHPerdata) hingga 50 MB, THE Ingestion_Engine SHALL menyimpan file tersebut sebagai Regulation_Document dalam Knowledge_Base dan SHALL mengembalikan konfirmasi yang mengidentifikasi Regulation_Document yang tersimpan.
2. WHEN seorang User mengunggah file analisis hukum hingga 50 MB, THE Ingestion_Engine SHALL menyimpan file tersebut sebagai Legal_Article dalam Knowledge_Base dan SHALL mengembalikan konfirmasi yang mengidentifikasi Legal_Article yang tersimpan.
3. WHEN sebuah Regulation_Document atau Legal_Article disimpan, THE Ingestion_Engine SHALL menangkap Jenis, Nomor, dan Tahun-nya; IF salah satu field tersebut tidak dapat ditentukan, THEN THE Ingestion_Engine SHALL menandai rekaman tersebut sebagai memerlukan pelengkapan metadata.
4. IF sebuah file yang diunggah menggunakan format selain format yang didukung, THEN THE Ingestion_Engine SHALL menolak file tersebut, tidak membuat rekaman apa pun, dan mengembalikan pesan yang mengidentifikasi format yang tidak didukung serta format yang didukung.
5. IF sebuah dokumen yang di-ingest menduplikasi Regulation_Document yang sudah ada yang diidentifikasi oleh Jenis, Nomor, dan Tahun yang sama, THEN THE Ingestion_Engine SHALL mengembalikan notifikasi duplikat, mempertahankan rekaman yang ada tanpa perubahan, dan SHALL NOT membuat rekaman kedua.
6. WHEN seorang User terautentikasi membuka daftar Knowledge_Base, THE System SHALL menampilkan Regulation_Document dan Legal_Article beserta sumbernya (manual atau Aturan_MCP) dan referensi file/URL-nya, dan SHALL mengizinkan User berwenang mengunduh file asli serta menghapus rekaman beserta chunk index-nya.
7. WHEN seorang User mengisi Tanggal Berlaku pada form ingestion, THE System SHALL menerima tanggal dalam format YYYY-MM-DD (dengan date picker) dan SHALL mewajibkan field tersebut.

### Kebutuhan 2: Metadata Peraturan dan Version Control

**Kisah Pengguna:** Sebagai Legal Counsel, saya ingin setiap peraturan membawa metadata terstruktur dan status, agar saya dapat mengandalkan versi hukum yang berlaku saat ini selama analisis.

#### Kriteria Penerimaan

1. WHEN sebuah Regulation_Document disimpan, THE Ingestion_Engine SHALL mencatat field metadata wajib Jenis Peraturan, Nomor, Tahun, Judul, Status, dan Tanggal Berlaku, serta field hierarkis Bab, Pasal, dan Ayat jika ada.
2. THE System SHALL membatasi field Status dari sebuah Regulation_Document tepat pada salah satu nilai Aktif, Diubah, atau Dicabut, dan SHALL menolak nilai lain dengan indikasi error.
3. IF satu atau lebih field metadata wajib hilang atau kosong ketika sebuah Regulation_Document disimpan, THEN THE Ingestion_Engine SHALL menandai Regulation_Document tersebut sebagai tidak lengkap, mengidentifikasi setiap field yang hilang berdasarkan nama, dan mempertahankan metadata yang telah disediakan untuk dikoreksi.
4. WHEN seorang User memperbarui Status sebuah Regulation_Document, THE System SHALL mencatat User yang bertindak, Status sebelumnya, Status baru, dan timestamp modifikasi ke dalam Audit_Log.
5. WHILE sebuah Regulation_Document memiliki Status Dicabut, THE Analysis_Engine SHALL mengecualikan Regulation_Document tersebut dari hasil Citation untuk setiap analisis yang dimulai setelah perubahan Status tersebut.
6. WHERE sebuah Regulation_Document memiliki Status Aktif, THE Analysis_Engine SHALL memperlakukan Regulation_Document tersebut sebagai grounding yang memenuhi syarat untuk analisis baru.
7. WHILE sebuah Regulation_Document memiliki Status Dicabut, THE Analysis_Engine SHALL mengecualikan rekaman tersebut dari bukti (evidence) yang diberikan kepada LLM, bukan hanya dari Citation.
8. WHILE sebuah Regulation_Document memiliki Status Diubah, THE Analysis_Engine SHALL menyertakan penanda "STATUS: DIUBAH" beserta catatan peraturan pengubahnya pada identitas bukti, sehingga LLM tidak mendasarkan pelanggaran pada bunyi yang sudah tidak berlaku.
9. THE System SHALL menyimpan untuk setiap Regulation_Document catatan status (`status_note`, mis. "Diubah oleh UU No. X Tahun Y (Pasal Z)") dan waktu verifikasi terakhir ke sumber (`synced_at`).

### Kebutuhan 3: Integrasi Legal_Knowledge_API via Aturan.org MCP

**Kisah Pengguna:** Sebagai Legal Officer, saya ingin sistem memanggil layanan pengetahuan hukum eksternal berbasis AI melalui Aturan.org MCP untuk menemukan dan membaca peraturan serta Pasal yang relevan dengan sebuah klausul, agar Knowledge_Base tetap mutakhir dan review klausul didukung bunyi norma hukum terkini yang terverifikasi tanpa unggah manual.

> Catatan: Kebutuhan ini mencakup perolehan pengetahuan hukum melalui pemanggilan Legal_Knowledge_API yang pada implementasi default dilayani oleh Aturan_MCP (MCP over Streamable HTTP pada `https://mcp.aturan.org/mcp`, autentikasi API Key Bearer). Aturan_MCP bersifat retrieval layer, bukan mesin yang menyimpulkan hukum; relevansi semantik bukan relevansi hukum. Penilaian risiko dan Citation atas klausul tetap mengikuti Kebutuhan 13 dan Kebutuhan 14; retrieval internal atas Knowledge_Base diatur pada Kebutuhan 5. Alur penggunaan MCP_Tool mengikuti pola DISCOVER → IDENTIFY → READ → ANALYZE.

#### Kriteria Penerimaan

1. WHEN seorang User menyimpan konfigurasi Legal_Knowledge_API yang memuat endpoint Aturan_MCP dan sebuah API Key, THE System SHALL memvalidasi bahwa endpoint adalah URL yang well-formed (default `https://mcp.aturan.org/mcp`) dan API Key tidak kosong, menyimpan konfigurasi tersebut dengan API Key sebagai secret yang tidak ditampilkan kembali, dan mengembalikan konfirmasi; IF endpoint tidak well-formed atau API Key kosong, THEN THE System SHALL menolak konfigurasi tersebut tanpa menyimpannya dan mengembalikan pesan yang mengidentifikasi bagian yang tidak valid.
2. WHEN THE System memanggil Aturan_MCP, THE System SHALL mengirimkan API Key yang tersimpan melalui HTTP header `Authorization: Bearer <API_KEY>` dan SHALL NOT menuliskan nilai API Key tersebut ke Audit_Log maupun ke log aplikasi.
3. WHEN THE Analysis_Engine mengevaluasi sebuah Clause, THE Analysis_Engine SHALL dapat memanggil MCP_Tool discovery (`cari_peraturan_terkait`, `cari_pasal_terkait`, atau `cari_judul_peraturan`) dengan konteks Clause tersebut sebagai query untuk memperoleh kandidat regulasi dan/atau Pasal sebagai kandidat grounding, dan SHALL mengirimkan query semantik yang berisi paling sedikit 3 kata dengan panjang 1 sampai 2.000 karakter.
4. WHEN THE Analysis_Engine telah mengidentifikasi sebuah kandidat Pasal beserta Regulation_Id yang berasal dari hasil MCP_Tool, THE Analysis_Engine SHALL membaca bunyi lengkap Pasal tersebut melalui `baca_isi_pasal` atau `baca_isi_pasal_batch` sebelum menjadikan Pasal tersebut sebagai dasar temuan atau sumber Citation, dan SHALL NOT memperlakukan hit semantik (preview) sebagai bunyi norma final.
5. THE System SHALL NOT merekayasa atau menebak Regulation_Id, nomor Pasal, judul, nomor, tahun, maupun bunyi norma; THE System SHALL hanya menggunakan Regulation_Id dan nomor Pasal yang dikembalikan oleh MCP_Tool, dan IF sebuah Regulation_Id tidak lagi tersedia saat pembacaan, THEN THE System SHALL mengulang retrieval melalui MCP_Tool discovery alih-alih menebak identifier.
6. WHEN THE System memanggil `baca_isi_pasal_batch`, THE System SHALL mengirimkan paling banyak 20 item per pemanggilan, SHALL memeriksa field keberhasilan per item pada hasil, dan SHALL hanya menggunakan item yang berhasil dibaca sebagai sumber bunyi norma; IF lebih dari 20 Pasal diperlukan, THEN THE System SHALL membagi pembacaan menjadi beberapa batch berukuran paling banyak 20 item.
7. WHEN sebuah Pasal yang telah dibaca melalui Aturan_MCP beserta identitas regulasinya dipetakan menjadi Regulation_Document atau Legal_Article untuk Knowledge_Base, THE System SHALL menyimpan hasil tersebut beserta metadata terstruktur Jenis Peraturan, Nomor, Tahun, Judul, Status, dan Tanggal Berlaku bila tersedia; IF satu atau lebih field metadata wajib tidak tersedia dalam hasil, THEN THE System SHALL menandai rekaman tersebut sebagai memerlukan pelengkapan metadata dan mengidentifikasi setiap field yang hilang berdasarkan nama.
8. WHEN THE System memanggil MCP_Tool apa pun, THE System SHALL menerapkan rate limit yang dapat dikonfigurasi dengan nilai default paling banyak 1 pemanggilan per detik per akun (sejalan dengan batas scheduler Aturan.org, di mana satu pemanggilan batch dihitung sebagai satu slot), dan timeout pemanggilan paling lama 30 detik.
9. IF sebuah hasil dari Aturan_MCP identik dengan Regulation_Document atau Legal_Article yang sudah ada dalam Knowledge_Base yang diidentifikasi oleh kombinasi Jenis, Nomor, dan Tahun yang sama atau oleh Regulation_Id/identifier kanonik yang sama, THEN THE System SHALL mempertahankan rekaman yang ada tanpa perubahan dan SHALL NOT membuat rekaman duplikat.
10. IF Aturan_MCP tidak tersedia, mengembalikan error, atau tidak merespons dalam 30 detik, THEN THE System SHALL mencoba ulang pemanggilan tersebut hingga 3 kali, melanjutkan evaluasi Clause berbasis Knowledge_Base yang ada tanpa menghasilkan error fatal, dan mencatat kegagalan tersebut ke Audit_Log.
11. WHEN THE System menyelesaikan sebuah siklus pemanggilan Aturan_MCP untuk pemutakhiran Knowledge_Base, THE System SHALL mencatat entri Audit_Log yang memuat endpoint yang dipanggil, daftar MCP_Tool yang digunakan, jumlah dokumen baru, jumlah dokumen diperbarui, jumlah dokumen dilewati, jumlah kegagalan, dan timestamp berpresisi milidetik, tanpa memuat nilai API Key.
12. IF hasil Aturan_MCP menunjukkan bahwa Status sebuah peraturan berubah menjadi Diubah atau Dicabut relatif terhadap Regulation_Document terkait dalam Knowledge_Base, THEN THE System SHALL memperbarui field Status Regulation_Document tersebut sesuai nilai sumber dan mencatat Status sebelumnya, Status baru, endpoint sumber, dan timestamp ke Audit_Log.
13. WHEN sebuah Regulation_Document atau Legal_Article hasil Aturan_MCP berhasil disimpan ke Knowledge_Base, THE System SHALL meneruskan konten tersebut ke Indexer untuk di-index.
14. IF penyimpanan sebuah hasil Aturan_MCP ke Knowledge_Base gagal, THEN THE System SHALL membuang output parsial hasil tersebut, SHALL NOT meneruskannya ke Indexer, melanjutkan pemrosesan hasil yang tersisa, dan mencatat kegagalan tersebut ke Audit_Log.
15. WHEN THE System menentukan Status sebuah Pasal hasil Aturan_MCP, THE System SHALL menggabungkan status keberlakuan peraturan (`validity_status`) dan Status_Pasal, dengan urutan keparahan Dicabut > Diubah > Aktif, sehingga Pasal yang diubah/dicabut oleh peraturan lain tidak disimpan sebagai Aktif walaupun peraturan induknya masih berlaku.
16. WHEN sebuah Regulation_Document hasil Aturan_MCP terakhir diverifikasi lebih lama dari batas refresh yang dapat dikonfigurasi (default 168 jam), THE System SHALL membaca ulang Pasal tersebut saat dibutuhkan analisis dan memperbarui Status, `status_note`, dan `synced_at` tanpa meng-index ulang teks normanya; THE System SHALL juga menyediakan perintah refresh massal (CLI) untuk seluruh rekaman Aturan_MCP.
17. WHEN THE System melakukan discovery untuk sebuah Clause, THE System SHALL meminta paling banyak `top_k` kandidat yang dapat dikonfigurasi (default 20) dan membaca paling banyak sejumlah Pasal per Clause yang dapat dikonfigurasi (default 5); WHERE Domisili_Para_Pihak diketahui dan discovery regional diaktifkan, THE System SHALL menjalankan pass discovery regional tambahan dengan query berawalan wilayah (default top_k 10, paling banyak 3 Pasal dibaca).
18. WHEN sebuah kandidat discovery berupa Jenis_Tidak_Didukung atau Perda di luar Domisili_Para_Pihak, THE System SHALL melewati kandidat tersebut sebelum membaca Pasalnya sehingga kredit Aturan_MCP tidak terpakai untuk sumber yang tidak dapat dikutip.
19. THE System SHALL meng-cache hasil discovery per query (TTL default 168 jam) dan hasil pembacaan Pasal per (Regulation_Id, Pasal) (TTL default 720 jam) sehingga analisis ulang atas dokumen yang sama tidak memanggil ulang Aturan_MCP selama cache masih berlaku; hasil discovery yang gagal SHALL NOT di-cache.
20. WHERE Aturan_MCP menyediakan Kitab Undang-Undang Hukum Perdata (Burgerlijk Wetboek), THE System SHALL menyimpan Pasal-nya sebagai Regulation_Document berjenis KUHPerdata dengan identitas Staatsblad 1847 Nomor 23 bila nama peraturan tidak memuat Nomor dan Tahun, sehingga Pasal tersebut dapat dijadikan bukti dan Citation.
21. IF Aturan_MCP mengembalikan error `upstream_unavailable` atau kredit tidak cukup, THEN THE System SHALL memperlakukan pemanggilan tersebut sebagai gagal (dengan retry sesuai 3.10), melanjutkan analisis berbasis Knowledge_Base yang ada, dan SHALL NOT menyimpulkan bahwa tidak ada peraturan yang relevan.
22. WHEN seorang User menyimpan konfigurasi Legal_Knowledge_API, THE System SHALL menyimpannya sebagai satu-satunya baris konfigurasi aktif (menimpa baris sebelumnya) sehingga API Key yang dipakai selalu yang terakhir disimpan; API Key SHALL dibaca dari konfigurasi tersimpan atau environment, tidak pernah ditanam di kode sumber.

### Kebutuhan 4: Knowledge Base Histori Dokumen Final (Approved Pattern)

**Kisah Pengguna:** Sebagai Legal Counsel, saya ingin sistem menyimpan histori dokumen kontrak final yang sudah disetujui dan menggunakannya sebagai referensi pola yang telah diterima saat review, agar AI dapat mengenali klausa yang konsisten dengan dokumen final sebelumnya, tanpa menjadikan referensi ini sebagai dasar utama penilaian risiko.

> Catatan: Approved_Document merupakan referensi pendukung. Dasar utama penilaian risiko dan Citation tetap Regulation_Document sebagaimana Kebutuhan 13 dan Kebutuhan 14.

#### Kriteria Penerimaan

1. WHEN seorang User terautentikasi yang berwenang menandai sebuah Contract_Document final sebagai Approved_Document, THE System SHALL menyimpan Approved_Document tersebut ke Knowledge_Base beserta metadata Judul, Document_Category, Tanggal Approval, dan Pihak bila tersedia.
2. IF satu atau lebih field metadata wajib Approved_Document hilang atau kosong ketika disimpan, THEN THE System SHALL menandai Approved_Document tersebut sebagai tidak lengkap dan mengidentifikasi setiap field yang hilang berdasarkan nama.
3. IF seorang User yang tidak terautentikasi atau tidak berwenang mencoba menambahkan atau menandai sebuah Approved_Document, THEN THE System SHALL menolak tindakan tersebut, mempertahankan Knowledge_Base tanpa perubahan, dan mengembalikan pesan yang mengindikasikan otorisasi tidak mencukupi.
4. WHEN sebuah Approved_Document disimpan ke Knowledge_Base, THE Indexer SHALL melakukan chunking dan menambahkannya ke Hybrid_Search_Index sebagai entri yang terbedakan dari Regulation_Document sehingga dapat di-retrieve untuk pencocokan pola.
5. WHEN THE Analysis_Engine mengevaluasi sebuah Clause, THE Analysis_Engine SHALL dapat me-retrieve approved pattern yang relevan dari Approved_Document melalui Hybrid_Search_Index sebagai referensi pendukung.
6. WHERE sebuah Clause cocok dengan sebuah approved pattern dari Approved_Document, THE Analysis_Engine SHALL menandai temuan tersebut sebagai konsisten dengan dokumen final sebelumnya dan SHALL NOT mengubah Risk_Classification yang diturunkan dari Regulation_Document semata-mata atas dasar kecocokan tersebut.
7. THE Analysis_Engine SHALL NOT menjadikan sebuah Approved_Document sebagai Citation hukum, dan SHALL membatasi setiap Citation pada Regulation_Document atau Legal_Article sebagaimana Kebutuhan 14.
8. THE Analysis_Engine SHALL NOT menaikkan prioritas review sebuah Clause atau Contract_Document semata-mata atas dasar kecocokan maupun ketidakcocokan dengan sebuah approved pattern.
9. IF tidak ada approved pattern relevan yang ditemukan untuk sebuah Clause, THEN THE Analysis_Engine SHALL melanjutkan evaluasi berbasis Regulation_Document secara normal tanpa menghasilkan error.
10. WHEN sebuah Approved_Document ditambahkan atau dikaitkan dengan sebuah temuan Clause, THE System SHALL mencatat ke Audit_Log identitas User atau komponen yang bertindak, aksi yang dilakukan, Approved_Document yang terlibat, dan timestamp berpresisi milidetik.

### Kebutuhan 5: Indexing yang Sadar Hierarki dan Hybrid Search

**Kisah Pengguna:** Sebagai operator sistem, saya ingin peraturan di-chunk sesuai hierarki hukumnya dan diindeks untuk hybrid retrieval, agar analisis klausa me-retrieve provisi yang paling relevan secara akurat.

#### Kriteria Penerimaan

1. WHEN sebuah Regulation_Document di-ingest, THE Indexer SHALL melakukan chunking dokumen tersebut mengikuti batas hierarki Pasal dan Ayat-nya sedemikian rupa sehingga setiap chunk berkorespondensi dengan tepat satu Ayat, atau dengan satu Pasal ketika Pasal tersebut tidak memiliki Ayat.
2. IF sebuah Regulation_Document yang di-ingest tidak memiliki batas Pasal atau Ayat yang dapat di-parse, THEN THE Indexer SHALL menolak dokumen tersebut tanpa menambahkan chunk apa pun ke Hybrid_Search_Index dan SHALL mencatat error yang mengindikasikan bahwa hierarki hukum tidak dapat ditentukan.
3. WHEN THE Indexer melakukan chunking sebuah Regulation_Document, THE Indexer SHALL melampirkan identifier Pasal dan Ayat dari provisi sumber ke setiap chunk yang dihasilkan.
4. IF provisi sumber sebuah chunk tidak memiliki identifier Ayat, THEN THE Indexer SHALL melampirkan identifier Pasal dan menandai identifier Ayat sebagai tidak ada untuk chunk tersebut.
5. WHEN sebuah chunk dihasilkan, THE Indexer SHALL menambahkan chunk tersebut ke Hybrid_Search_Index menggunakan representasi dense embedding sekaligus representasi BM25 sparse-keyword.
6. IF representasi dense embedding untuk sebuah chunk tidak dapat dihasilkan, THEN THE Indexer SHALL mengabaikan chunk tersebut dari Hybrid_Search_Index, membiarkan index tidak berubah untuk chunk tersebut, dan mencatat error yang mengindikasikan bahwa pembuatan embedding gagal.
7. WHEN THE Analysis_Engine mengirimkan query retrieval, THE Hybrid_Search_Index SHALL mengembalikan paling banyak 50 kandidat chunk yang diurutkan berdasarkan combined score menurun, di mana combined score adalah weighted sum dari similarity dense-embedding dan relevansi BM25.
8. WHEN kurang dari 50 chunk cocok dengan sebuah query retrieval, THE Hybrid_Search_Index SHALL mengembalikan semua chunk yang cocok diurutkan berdasarkan combined score menurun.
9. THE System SHALL mencapai retrieval recall paling sedikit 90 persen pada evaluation set retrieval peraturan yang ditetapkan, diukur sebagai proporsi query evaluasi yang provisi yang diharapkannya muncul dalam result set yang dihasilkan oleh retrieval Hybrid_Search_Index yang diikuti reranking oleh Reranking_Engine.

### Kebutuhan 6: Legal Knowledge Management dan Pencarian Repositori

**Kisah Pengguna:** Sebagai anggota Tim Legal, saya ingin repositori dokumen hukum, klausa, dan preseden yang dapat dicari, agar pengetahuan hukum dapat digunakan kembali dan dirujuk dengan mudah.

#### Kriteria Penerimaan

1. WHEN seorang User terautentikasi mengirimkan sebuah query pencarian terhadap repositori yang berisi Regulation_Document, Legal_Article, klausa standar, dan Precedent, THE System SHALL mengembalikan paling banyak 20 hasil per halaman melalui Hybrid_Search_Index menggunakan pencarian kata kunci sekaligus semantik, diurutkan berdasarkan skor relevansi menurun.
2. WHEN seorang User terautentikasi menerapkan satu atau lebih filter metadata di antara Jenis Peraturan, Tahun, Status, kategori klausa, dan topik pada sebuah query pencarian, THE System SHALL mengembalikan hanya hasil yang cocok dengan setiap filter yang diterapkan, diurutkan berdasarkan skor relevansi menurun.
3. WHEN THE System mengembalikan sebuah hasil pencarian, THE System SHALL menyertakan untuk setiap hasil sebuah snippet yang memuat teks yang cocok dengan query beserta identifikasi rekaman sumbernya.
4. WHEN seorang User terautentikasi menyimpan sebuah klausa standar atau template klausa ke dalam repositori, THE System SHALL menyimpan klausa tersebut sebagai entri reusable clause library yang dapat di-retrieve pada pencarian berikutnya.
5. WHEN sebuah result set pencarian berisi lebih dari 20 hasil, THE System SHALL membagi hasil menjadi halaman berukuran paling banyak 20 hasil dan SHALL menyampaikan hasil berikutnya saat User terautentikasi meminta halaman berikutnya, dengan mempertahankan urutan relevansi menurun antar halaman.
6. IF tidak ada entri repositori yang cocok dengan sebuah query pencarian setelah penerapan seluruh filter, THEN THE System SHALL mengembalikan indikasi eksplisit bahwa tidak ada hasil ditemukan dan SHALL NOT mengembalikan entri repositori apa pun.
7. IF sebuah permintaan pencarian repositori berasal dari User yang tidak terautentikasi, THEN THE System SHALL menolak permintaan tersebut, mengembalikan error yang mengindikasikan bahwa autentikasi diperlukan, dan SHALL NOT mengungkapkan entri repositori atau snippet apa pun.
8. WHEN THE System memproses sebuah query pencarian dari User terautentikasi, THE System SHALL mencatat ke Audit_Log identitas User yang bertindak, teks query, filter yang diterapkan, jumlah hasil yang dikembalikan, dan timestamp pencarian.

### Kebutuhan 7: Precedent Research

**Kisah Pengguna:** Sebagai Legal Counsel, saya ingin mencari dan menganalisis kontrak lampau, kasus hukum, dan keputusan legal internal, agar review hukum saya konsisten dengan preseden sebelumnya.

#### Kriteria Penerimaan

1. WHEN seorang User terautentikasi menyimpan sebuah Precedent ke Knowledge_Base, THE System SHALL merekam metadata Judul, Tanggal, Pihak, dan Kategori untuk Precedent tersebut; IF satu atau lebih field metadata wajib tersebut hilang atau kosong, THEN THE System SHALL menandai Precedent sebagai tidak lengkap dan mengidentifikasi setiap field yang hilang berdasarkan nama.
2. WHEN seorang User terautentikasi mengirimkan sebuah query pencarian Precedent menggunakan kata kunci atau pencarian semantik, THE System SHALL mengembalikan paling banyak 50 Precedent melalui Hybrid_Search_Index diurutkan berdasarkan skor relevansi menurun.
3. WHEN THE System mengembalikan sebuah hasil Precedent, THE System SHALL menyertakan Judul dan identifier unik Precedent tersebut sehingga sumbernya dapat ditelusuri.
4. WHEN THE Analysis_Engine mengevaluasi sebuah Clause dan menemukan Precedent relevan, THE Analysis_Engine SHALL mengaitkan Precedent tersebut dengan temuan Clause sebagai referensi pendukung yang dapat ditelusuri.
5. IF tidak ada Precedent relevan yang ditemukan untuk sebuah query atau untuk sebuah Clause, THEN THE System SHALL menyatakan bahwa tidak ditemukan preseden terkait dan SHALL NOT merekayasa Precedent.
6. IF sebuah permintaan untuk mengakses atau mencari Precedent internal berasal dari User yang tidak terautentikasi atau yang tidak berwenang, THEN THE System SHALL menolak permintaan tersebut, mengembalikan error yang mengindikasikan otorisasi tidak mencukupi, dan SHALL NOT mengungkapkan konten Precedent apa pun.
7. WHEN seorang User terautentikasi mencari Precedent atau THE System mengaitkan Precedent dengan sebuah temuan, THE System SHALL mencatat ke Audit_Log identitas User atau komponen yang bertindak, aksi yang dilakukan, Precedent yang terlibat, dan timestamp.

### Kebutuhan 8: Upload dan Parsing Kontrak

**Kisah Pengguna:** Sebagai Legal Counsel, saya ingin mengunggah kontrak dalam format umum termasuk file hasil scan, agar kontrak apa pun dapat diajukan untuk direview.

#### Kriteria Penerimaan

1. WHEN seorang User mengunggah sebuah Contract_Document dalam format .docx hingga 50 MB, THE Contract_Parser SHALL melakukan parsing dokumen tersebut menjadi teks yang dapat dibaca mesin yang mempertahankan hierarki dokumen, dalam waktu 60 detik.
2. *(Ditangguhkan — upload Contract_Document .pdf dinonaktifkan; berlaku kembali bila .pdf diaktifkan.)* WHEN seorang User mengunggah sebuah Contract_Document dalam format .pdf hingga 50 MB, THE Contract_Parser SHALL melakukan parsing dokumen tersebut menjadi teks yang dapat dibaca mesin yang mempertahankan hierarki dokumen, dalam waktu 60 detik.
3. *(Ditangguhkan bersama 8.2.)* WHEN seorang User mengunggah sebuah Contract_Document .pdf yang halamannya tidak memiliki text layer tertanam, THE Contract_Parser SHALL menerapkan Optical Character Recognition untuk mengekstraksi teks dari halaman tersebut.
4. *(Ditangguhkan bersama 8.2.)* IF confidence Optical Character Recognition untuk sebuah halaman yang diekstraksi berada di bawah 80 persen, THEN THE Contract_Parser SHALL menandai halaman tersebut sebagai low-confidence dalam hasil parsing.
5. IF seorang User mengunggah sebuah Contract_Document dalam format selain .docx (termasuk .pdf dan .doc), THEN THE System SHALL menolak upload tersebut, tidak membuat rekaman apa pun, dan mengembalikan pesan yang mengidentifikasi format yang didukung.
6. IF sebuah Contract_Document yang diunggah berukuran nol byte, melebihi 50 MB, terproteksi password, atau rusak (corrupted), THEN THE System SHALL menolak upload tersebut dan mengembalikan pesan yang mengidentifikasi alasannya.
7. IF THE Contract_Parser tidak mengekstraksi teks apa pun dari sebuah Contract_Document yang diunggah, THEN THE System SHALL membuang output parsial apa pun dan mengembalikan pesan kegagalan parsing yang mengidentifikasi Contract_Document yang terdampak.
8. WHEN seorang User terautentikasi meminta file asli sebuah Contract_Document, THE System SHALL mengembalikan file yang diunggah tanpa perubahan dari object storage.
9. WHEN seorang User berperan Legal, Legal Officer, atau Legal Counsel menghapus sebuah Contract_Document, THE System SHALL menghapus Contract_Document beserta Clause, Finding, Citation, dan Redline-nya secara cascade, mempertahankan entri Audit_Log (append-only), dan mencatat penghapusan tersebut ke Audit_Log; THE System SHALL meminta konfirmasi User sebelum penghapusan.

### Kebutuhan 9: Parsing yang Sadar Layout dan Segmentasi Klausa

**Kisah Pengguna:** Sebagai Legal Counsel, saya ingin struktur kontrak dipertahankan serta klausa dipisahkan dan diklasifikasikan, agar analisis menyasar provisi kontraktual yang tepat.

#### Kriteria Penerimaan

1. WHEN THE Contract_Parser melakukan parsing sebuah Contract_Document, THE Contract_Parser SHALL menghasilkan representasi hierarkis di mana setiap Judul, Pasal, poin berhuruf, dan Tabel yang ada pada sumber direpresentasikan sebagai sebuah node, dengan mempertahankan urutan sekuensial asli dan nesting parent-child dari elemen-elemen tersebut.
2. WHEN THE Contract_Parser menyelesaikan parsing, THE Contract_Parser SHALL memisahkan Contract_Document menjadi Clause individual sedemikian rupa sehingga setiap Pasal dan poin berhuruf subordinatnya dipetakan menjadi tepat satu Clause, tanpa teks sumber yang terabaikan dari dan tanpa teks sumber yang terduplikasi di antara Clause yang dihasilkan.
3. WHEN THE Contract_Parser memisahkan sebuah Clause, THE Contract_Parser SHALL memberikan Clause tersebut tepat satu klasifikasi clause-type.
4. WHERE sebuah Clause cocok dengan kategori yang dikenali, THE Contract_Parser SHALL mengklasifikasikan Clause tersebut sebagai tepat satu dari Confidentiality, Limitation of Liability, Rights and Obligations, Termination, atau Dispute Resolution.
5. IF THE Contract_Parser tidak dapat mengklasifikasikan sebuah Clause ke dalam salah satu kategori yang dikenali, THEN THE Contract_Parser SHALL memberikan Clause tersebut clause-type Unclassified dan SHALL mempertahankan Clause tersebut dalam output segmentasi.
6. IF THE Contract_Parser tidak dapat melakukan parsing Contract_Document atau tidak mendeteksi struktur tingkat Pasal, THEN THE Contract_Parser SHALL menghentikan segmentasi, tidak mengembalikan set Clause parsial, dan mengembalikan hasil error yang mengindikasikan bahwa struktur dokumen tidak dapat di-parse.

### Kebutuhan 10: Klasifikasi Dokumen dan Rekomendasi Lokasi Penyimpanan

**Kisah Pengguna:** Sebagai anggota Tim Legal, saya ingin sistem otomatis merekomendasikan kategori dokumen dan lokasi library yang sesuai berdasarkan konten dan metadata, agar dokumen terorganisir secara konsisten.

#### Kriteria Penerimaan

1. WHEN sebuah Contract_Document di-ingest, THE System SHALL merekomendasikan tepat satu Document_Category dari taksonomi yang dikonfigurasi berdasarkan konten dan metadata Contract_Document tersebut.
2. WHEN THE System merekomendasikan sebuah Document_Category untuk sebuah Contract_Document, THE System SHALL merekomendasikan lokasi penyimpanan library yang dipetakan ke Document_Category tersebut.
3. WHEN THE System merekomendasikan sebuah Document_Category, THE System SHALL menyertakan skor keyakinan dalam rentang 0 sampai 100 persen untuk rekomendasi tersebut.
4. IF skor keyakinan rekomendasi Document_Category berada di bawah 70 persen, THEN THE System SHALL menandai Contract_Document tersebut untuk peninjauan manual dan SHALL NOT menetapkan Document_Category secara otomatis.
5. WHEN seorang User menerima atau mengoreksi Document_Category atau lokasi penyimpanan yang direkomendasikan, THE System SHALL menetapkan nilai yang dipilih User pada Contract_Document tersebut.
6. WHEN seorang User mengoreksi Document_Category atau lokasi penyimpanan, THE System SHALL mencatat ke Audit_Log identitas User yang bertindak, nilai sebelumnya, nilai baru, dan timestamp.
7. WHERE seorang User berwenang mengonfigurasi taksonomi Document_Category, THE System SHALL mengizinkan penambahan, pengubahan, dan penghapusan Document_Category dalam taksonomi tersebut.

### Kebutuhan 11: Perbandingan Versi Dokumen dan Deteksi Klausa Hilang

**Kisah Pengguna:** Sebagai Legal Counsel, saya ingin membandingkan dua versi dokumen kontrak serta mendeteksi klausa yang hilang dan inkonsistensi, agar saya dapat mengidentifikasi perubahan antar-versi dengan cepat.

#### Kriteria Penerimaan

1. WHEN seorang User memilih tepat dua Contract_Document yang keduanya telah berhasil dipisahkan menjadi Clause untuk dibandingkan, THE System SHALL memulai perbandingan antara kedua Contract_Document tersebut dan menyampaikan hasil perbandingan yang selesai dalam waktu 60 detik.
2. WHEN THE System membandingkan dua Contract_Document, THE System SHALL menghasilkan daftar perbedaan pada tingkat Clause yang mengklasifikasikan setiap Clause yang berbeda sebagai tepat satu dari Ditambahkan, Dihapus, atau Diubah, di mana Ditambahkan berarti Clause hanya ada pada dokumen kedua, Dihapus berarti Clause hanya ada pada dokumen pertama, dan Diubah berarti Clause yang terpasangkan antar kedua dokumen memiliki teks yang tidak identik.
3. WHEN THE System membandingkan dua Contract_Document, THE System SHALL mendeteksi, untuk setiap kategori klausa standar dari himpunan {Confidentiality, Limitation of Liability, Rights and Obligations, Termination, Dispute Resolution}, apakah kategori tersebut tidak terwakili oleh Clause mana pun pada salah satu Contract_Document, dan SHALL melaporkan setiap kategori yang hilang beserta Contract_Document yang bersangkutan.
4. WHEN THE System menganalisis sebuah Contract_Document untuk inkonsistensi internal, THE System SHALL melaporkan setiap pasangan Clause dalam Contract_Document tersebut yang menggunakan istilah terdefinisi yang sama dengan definisi yang bertentangan atau yang memuat rujukan silang ke Clause yang tidak ada dalam Contract_Document tersebut, dengan mengidentifikasi Clause yang terlibat pada setiap inkonsistensi.
5. WHEN THE System menyelesaikan perbandingan dua Contract_Document, THE System SHALL menyajikan hasil secara side-by-side dengan Clause yang terpasangkan disejajarkan pada baris yang sama dan Clause yang Ditambahkan atau Dihapus ditampilkan tanpa pasangan di sisi yang berlawanan.
6. IF seorang User memilih satu atau kedua Contract_Document yang belum di-parse atau belum dipisahkan menjadi Clause, THEN THE System SHALL menolak permintaan perbandingan tersebut, SHALL NOT menghasilkan hasil perbandingan parsial, dan mengembalikan indikasi error yang mengidentifikasi setiap Contract_Document yang belum siap dibandingkan.
7. WHEN THE System memulai sebuah perbandingan antara dua Contract_Document, THE System SHALL mencatat entri Audit_Log yang memuat identifier entri yang unik, tipe event, identitas User yang bertindak, identifier kedua Contract_Document yang dibandingkan, dan timestamp berpresisi milidetik.

### Kebutuhan 12: Evaluasi Kepatuhan Klausa demi Klausa

**Kisah Pengguna:** Sebagai Legal Officer, saya ingin setiap klausa dievaluasi secara individual terhadap peraturan yang relevan, agar saya menerima temuan yang presisi pada tingkat provisi.

#### Kriteria Penerimaan

1. WHEN sebuah Contract_Document telah dipisahkan menjadi Clause, THE Analysis_Engine SHALL mengevaluasi setiap Clause yang telah dipisahkan secara individual dan menghasilkan tepat satu temuan per Clause.
2. WHEN THE Analysis_Engine mengevaluasi sebuah Clause, THE Analysis_Engine SHALL me-retrieve antara 1 dan 50 kandidat chunk peraturan dari Hybrid_Search_Index dan mengurutkannya ulang menggunakan Reranking_Engine sebelum evaluasi.
3. WHEN THE Analysis_Engine mengevaluasi sebuah Clause menggunakan chunk peraturan yang telah di-rerank, THE Analysis_Engine SHALL menghasilkan temuan yang mereferensikan setiap chunk peraturan hasil rerank yang digunakan untuk Clause tersebut.
4. IF evaluasi sebuah Clause individual gagal, THEN THE Analysis_Engine SHALL mencatat temuan untuk Clause tersebut yang mengindikasikan error evaluasi, SHALL melanjutkan evaluasi Clause yang tersisa, dan SHALL mempertahankan semua temuan yang telah dihasilkan sebelumnya.
5. WHEN THE Analysis_Engine menyelesaikan evaluasi sebuah Contract_Document standar sebanyak 10 sampai 20 halaman, THE System SHALL menyampaikan analisis yang selesai dalam waktu 180 detik sejak analisis dimulai.
6. WHEN seorang User menjalankan analisis atas Contract_Document yang sebagian Clause-nya belum memiliki Finding atau memiliki Finding error, THE Analysis_Engine SHALL hanya mengevaluasi ulang Clause tersebut (mode retry_failed) dan mempertahankan Finding yang sudah berhasil beserta validasinya; WHEN seluruh Clause sudah memiliki Finding yang berhasil, THE Analysis_Engine SHALL menjalankan evaluasi ulang penuh (mode full_rerun) yang menghapus seluruh Finding, Citation, dan Redline sebelumnya lalu mengevaluasi semua Clause.
7. BEFORE analisis ulang yang memanggil Aturan_MCP atau menghapus hasil validasi dijalankan, THE Dashboard SHALL meminta konfirmasi User yang menjelaskan bahwa kredit Aturan_MCP dapat terpakai dan validasi sebelumnya akan dihapus.
8. WHEN THE Analysis_Engine mengevaluasi sebuah Clause, THE Analysis_Engine SHALL menyertakan konteks kontrak (judul kontrak, judul pasal-pasal lain, dan Domisili_Para_Pihak) sebagai konteks latar, dan SHALL mendasarkan Risk_Classification, provisi yang dilanggar, serta issues semata-mata pada teks Clause yang dinilai, bukan pada fakta yang hanya tertulis di pasal lain.
9. WHEN THE Analysis_Engine memulai analisis sebuah Contract_Document, THE Analysis_Engine SHALL mengekstraksi Domisili_Para_Pihak satu kali per analisis; IF domisili tidak dapat ditentukan, THEN THE Analysis_Engine SHALL tidak memakai Perda apa pun sebagai bukti maupun Citation untuk analisis tersebut.
10. WHEN THE Analysis_Engine menyusun bukti untuk sebuah Clause, THE Analysis_Engine SHALL melampirkan pada setiap chunk peraturan identitas peraturannya (jenis, Wilayah bila Perda, nomor, tahun, judul, tanggal berlaku, dan penanda Diubah bila ada), dan SHALL membuang Perda yang Wilayah-nya tidak sesuai Domisili_Para_Pihak atau tidak diketahui.

### Kebutuhan 13: Klasifikasi Kepatuhan dan Risiko

**Kisah Pengguna:** Sebagai Legal Officer, saya ingin setiap klausa diberi tingkat risiko yang jelas, agar saya dapat memprioritaskan review atas provisi berisiko tinggi.

#### Kriteria Penerimaan

1. WHEN THE Analysis_Engine menyelesaikan evaluasi sebuah Clause, THE Analysis_Engine SHALL memberikan Clause tersebut tepat satu Risk_Classification dari himpunan {Red_Flag, Yellow_Flag, Green_Flag}.
2. IF sebuah Clause bertentangan dengan provisi wajib (mandatory) dari sebuah Regulation_Document yang di-retrieve dari Knowledge_Base, THEN THE Analysis_Engine SHALL memberikan Clause tersebut klasifikasi Red_Flag dan melampirkan Citation yang eksak dari provisi yang dilanggar; IF provisi yang dilanggar tidak teresolusi ke rekaman Knowledge_Base, THEN THE Analysis_Engine SHALL menurunkan klasifikasi menjadi Yellow_Flag dengan penanda tidak ditemukan dasar hukum, menambahkan issue bahwa klausa perlu ditinjau manual, dan mencatat penurunan tersebut ke Audit_Log (`finding.red_flag_downgraded`).
3. IF sebuah Clause tidak bertentangan dengan provisi wajib tetapi tidak lengkap relatif terhadap kategori yang dikenali, menyimpang dari praktik standar, atau memungkinkan interpretasi yang saling bertentangan, THEN THE Analysis_Engine SHALL memberikan Clause tersebut klasifikasi Yellow_Flag.
4. IF sebuah Clause tidak memenuhi kondisi Red_Flag maupun Yellow_Flag, sesuai dengan peraturan terkait yang di-retrieve, DAN sedikitnya satu provisi pendukungnya teresolusi menjadi Citation, THEN THE Analysis_Engine SHALL memberikan Clause tersebut klasifikasi Green_Flag.
5. IF tidak ada Regulation_Document relevan yang di-retrieve untuk sebuah Clause, LLM menilai tidak ada bukti yang relevan, atau tidak satu pun provisi yang disebut teresolusi menjadi Citation (termasuk saat Aturan_MCP gagal), THEN THE Analysis_Engine SHALL memberikan Yellow_Flag dengan penanda tidak ditemukan dasar hukum serta issue "perlu ditinjau ulang secara manual", SHALL NOT memberikan Green_Flag, dan mencatat penurunan dari Green ke Yellow ke Audit_Log (`finding.green_flag_unverified`).
6. IF sebuah Clause memenuhi kondisi Red_Flag maupun Yellow_Flag sekaligus, THEN THE Analysis_Engine SHALL memberikan klasifikasi Red_Flag.
7. WHEN beberapa bukti yang berlaku mengatur hal yang sama, THE Analysis_Engine SHALL memilih provisi dengan hierarki tertinggi (UU/Perppu/KUHPerdata > PP > Perpres/Keppres > Permen/POJK/PBI > Perda) sebagai provisi yang dilanggar, dan bila sederajat, provisi dengan tanggal berlaku paling baru (lex posterior), meskipun isi bukti-bukti tersebut sejalan; Perda hanya dipakai sebagai provisi yang dilanggar bila tidak ada ketentuan nasional pada bukti yang mengatur hal tersebut, dan selain itu hanya sebagai Citation pendukung.
8. THE Analysis_Engine SHALL hanya memakai Perda yang Wilayah-nya sesuai Domisili_Para_Pihak sebagai bukti maupun Citation.
9. WHEN THE Analysis_Engine menghasilkan sebuah temuan, THE Analysis_Engine SHALL menyertakan rationale singkat dan daftar issues (bertingkat Material atau Minor, masing-masing dengan saran perbaikan) dalam bahasa Indonesia; hanya issue Material dari penilaian kualitas drafting yang dapat menaikkan klasifikasi menjadi Yellow_Flag.

### Kebutuhan 14: Guardrail Citation dan Grounding

**Kisah Pengguna:** Sebagai Legal Counsel, saya ingin setiap temuan didukung oleh citation hukum yang eksak dan tanpa hukum yang direkayasa, agar saya dapat mempercayai dan memverifikasi analisis.

#### Kriteria Penerimaan

1. WHEN THE Analysis_Engine menghasilkan temuan yang di-grounding pada sebuah Regulation_Document, THE Analysis_Engine SHALL melampirkan Citation yang memuat jenis peraturan, nomor, tahun, dan Pasal yang berlaku serta, jika teks peraturan yang menjadi grounding menyebutkannya, Ayat.
2. IF Hybrid_Search_Index dan Reranking_Engine tidak mengembalikan peraturan yang relevan dengan sebuah Clause, THEN THE Analysis_Engine SHALL menyatakan bahwa tidak ditemukan dasar hukum untuk Clause tersebut dan SHALL NOT melampirkan Citation pada temuan.
3. THE Analysis_Engine SHALL membatasi setiap Citation pada sebuah Regulation_Document atau Legal_Article yang ada dalam Knowledge_Base, yang dicocokkan berdasarkan jenis peraturan, nomor, tahun, dan Pasal atau Ayat yang dikutip.
4. IF sebuah temuan kandidat mereferensikan peraturan, Pasal, atau Ayat yang tidak ada dalam Knowledge_Base, THEN THE Analysis_Engine SHALL menekan (suppress) temuan tersebut dan SHALL mencatat penekanan tersebut beserta referensi yang tidak terselesaikan ke dalam Audit_Log.
5. IF sebuah temuan kandidat teresolusi ke sebuah Regulation_Document yang Status-nya dalam Knowledge_Base adalah Diubah atau Dicabut, THEN THE Analysis_Engine SHALL mempertahankan temuan tersebut dan SHALL menandai Citation dengan Status tersebut.
6. WHEN THE Analysis_Engine meresolusi sebuah referensi yang dinilai LLM, THE Analysis_Engine SHALL menormalkan penulisan referensi sebelum dicocokkan (mis. Nomor "27 Tahun 2026" atau "Nomor 6 Tahun 2004" menjadi "27"/"6", Ayat "(2)" menjadi "2", label Jenis panjang seperti "Peraturan Menteri" atau "Perda Provinsi DKI Jakarta" ke kosakata Jenis), dan SHALL mencocokkan Ayat yang dikutip terhadap chunk Pasal-level bila rekaman disimpan per Pasal.
7. THE Analysis_Engine SHALL menyimpan tepat satu Citation per provisi (jenis, nomor, tahun, Pasal, Ayat) untuk setiap temuan dan untuk setiap Redline, walaupun LLM menyebut provisi yang sama lebih dari sekali dengan label berbeda.
8. WHEN THE Dashboard menampilkan sebuah Citation yang sumbernya hasil Aturan_MCP, THE Dashboard SHALL menampilkan Citation tersebut sebagai tautan ke halaman Pasal di Aturan.org.

### Kebutuhan 15: Usulan Redline dan Revisi

**Kisah Pengguna:** Sebagai Legal Counsel, saya ingin usulan perubahan kata untuk klausa yang bermasalah, agar saya dapat memperbaiki masalah kepatuhan secara efisien.

#### Kriteria Penerimaan

1. WHEN THE Analysis_Engine memberikan sebuah Clause klasifikasi Red_Flag, THE Analysis_Engine SHALL menghasilkan sebuah Redline untuk Clause tersebut.
2. WHEN THE Analysis_Engine memberikan sebuah Clause klasifikasi Yellow_Flag, THE Analysis_Engine SHALL menghasilkan sebuah Redline untuk Clause tersebut.
3. WHEN THE Analysis_Engine menghasilkan sebuah Redline, THE Analysis_Engine SHALL menyajikan frasa Clause asli secara lengkap dan frasa usulan amendemen secara lengkap dalam tata letak side-by-side, dengan mempertahankan frasa Clause asli tanpa perubahan.
4. WHERE sebuah Redline yang dihasilkan di-grounding pada sebuah Regulation_Document, THE Analysis_Engine SHALL melampirkan pada Redline tersebut setiap Citation pendukung yang mengidentifikasi provisi Regulation_Document spesifik yang dijadikan rujukan.
5. IF THE Analysis_Engine tidak dapat meng-grounding sebuah Redline yang dihasilkan pada Regulation_Document mana pun dalam Knowledge_Base, THEN THE Analysis_Engine SHALL menyajikan Redline tersebut dengan indikasi bahwa tidak ditemukan dasar hukum pendukung dan SHALL NOT melampirkan Citation pada Redline tersebut.
6. IF pembuatan sebuah Redline gagal (mis. error atau timeout layanan LLM), THEN THE System SHALL mempertahankan Finding dan Citation-nya, mencatat kegagalan ke Audit_Log (`redline.generation_failed`), dan SHALL NOT memblokir persetujuan dokumen karena Redline yang tidak ada.
7. WHEN seorang User meminta dokumen revisi sebuah Contract_Document yang telah dianalisis, THE System SHALL menghasilkan Revised_Document .docx tanpa mengubah data review, yang memuat setiap Redline berkeputusan accepted (diff per kata; paragraf yang berubah besar ditandai sebagai satu penghapusan dan satu penyisipan) sebagai Word track changes, dengan mempertahankan format asli bila file sumber .docx tersedia (bila tidak, dokumen dibangun ulang dari teks Clause dan User diberi peringatan) (teks dihapus dicoret dan berwarna merah; teks disisipkan di-highlight kuning dengan huruf hitam) dengan nama reviewer "Erajaya Legal Review (AI)", dan satu komentar per klausa yang direvisi berisi penilaian risiko, issues beserta saran, dan Citation.
8. WHEN THE Dashboard menampilkan sebuah Redline, THE Dashboard SHALL menyorot perbedaan antara frasa asli dan frasa usulan (diff highlighting).

### Kebutuhan 16: Review Dokumen Side-by-Side (Per Dokumen)

**Kisah Pengguna:** Sebagai User, saya ingin melihat dokumen asli berdampingan dengan analisis per-klausanya, agar saya dapat mereview temuan dalam konteks.

> Catatan: Kebutuhan ini mencakup tampilan tinjauan per satu Contract_Document. Metrik agregat lintas dokumen dan KPI dicakup pada Kebutuhan 20.

#### Kriteria Penerimaan

1. WHEN seorang User membuka sebuah Contract_Document yang status analisisnya completed, THE Dashboard SHALL menyajikan konten dokumen asli dan hasil analisis per-Clause dalam satu tampilan dengan konten yang berdampingan dan selaras per-Clause.
2. IF seorang User membuka sebuah Contract_Document yang analisisnya belum selesai, THEN THE Dashboard SHALL mengindikasikan bahwa analisis sedang berlangsung atau belum dimulai dan SHALL NOT menyajikan hasil analisis yang belum lengkap sebagai final.
3. WHEN THE Dashboard menampilkan sebuah Clause, THE Dashboard SHALL menampilkan Risk_Classification Clause, temuan terkait, dan baik Citation yang dilampirkan maupun indikasi bahwa tidak ditemukan dasar hukum.
4. WHERE sebuah Clause memiliki Redline terkait, THE Dashboard SHALL menampilkan frasa asli dan frasa usulan amendemen untuk Clause tersebut.
5. WHEN seorang User memodifikasi sebuah hasil analisis melalui Dashboard, THE System SHALL mencatat User yang bertindak, Clause yang terdampak, nilai sebelumnya, nilai baru, dan timestamp ke dalam Audit_Log.
6. IF pencatatan sebuah modifikasi Dashboard ke dalam Audit_Log gagal, THEN THE System SHALL menolak modifikasi tersebut, mempertahankan hasil analisis sebelumnya tanpa perubahan, dan mengembalikan indikasi error.
7. WHILE sebuah Contract_Document belum pernah dianalisis, THE Dashboard SHALL menonaktifkan navigasi ke tampilan review dokumen tersebut.
8. WHERE sebuah Clause berklasifikasi Green_Flag, THE Dashboard SHALL menampilkannya secara read-only tanpa tombol validasi, karena Green_Flag tidak memerlukan validasi.
9. WHILE review_status sebuah Contract_Document adalah Selesai (telah disetujui), THE Dashboard SHALL menonaktifkan seluruh kontrol validasi temuan dan keputusan Redline serta menampilkan pemberitahuan bahwa keputusan telah dikunci.
10. THE Dashboard SHALL menyediakan toggle "Hide resolved" yang menyembunyikan (tanpa menghapus) Clause yang temuannya sudah divalidasi, dan SHALL mempertahankan posisi gulir serta menampilkan notifikasi singkat saat User memvalidasi temuan.
11. WHEN seorang User membuka tampilan review melalui tautan dengan parameter Clause (mis. dari daftar isu kepatuhan pada Dashboard), THE Dashboard SHALL menggulir ke Clause tersebut dan menyorotnya.
12. WHEN THE Dashboard menampilkan sebuah Clause pada tampilan review atau pada daftar risiko Approval Summary, THE Dashboard SHALL menampilkan domain review Clause tersebut (tepat satu dari Legal, Finance, atau Tax) setelah clause-type; Clause ber-clause-type Unclassified SHALL selalu berdomain Legal. Hak validasi per domain diatur pada Kebutuhan 18.9.

### Kebutuhan 17: Ringkasan Persetujuan (Approval Summary)

**Kisah Pengguna:** Sebagai approver (Legal Counsel atau Legal Officer), saya ingin ringkasan dokumen yang ringkas dan menonjolkan poin-poin kunci, agar saya dapat mengambil keputusan persetujuan dengan cepat.

#### Kriteria Penerimaan

1. WHEN THE Analysis_Engine menyelesaikan analisis sebuah Contract_Document, THE System SHALL menghasilkan sebuah Approval Summary yang memuat key terms, obligations, risiko yang mencantumkan setiap Clause ber-Red_Flag dan ber-Yellow_Flag, deviasi dari praktik standar, dan outstanding items yang belum terselesaikan.
2. WHEN THE System menghasilkan sebuah Approval Summary, THE Approval Summary SHALL mencantumkan jumlah Clause untuk masing-masing nilai Red_Flag, Yellow_Flag, dan Green_Flag.
3. WHEN THE System mencantumkan sebuah poin risiko dalam Approval Summary, THE System SHALL mereferensikan Clause terkait untuk poin tersebut; WHERE sebuah Citation tersedia untuk poin risiko tersebut, THE System SHALL menyertakan Citation tersebut.
4. WHEN THE System menghasilkan sebuah Approval Summary, THE Approval Summary SHALL mencantumkan daftar Redline yang diusulkan; IF tidak ada Redline yang diusulkan, THEN THE Approval Summary SHALL menyatakan bahwa tidak ada Redline yang diusulkan.
5. WHEN seorang User approver mengambil keputusan atas sebuah Approval Summary, THE System SHALL merekam keputusan tersebut sebagai tepat satu dari disetujui, ditolak, atau diminta revisi.
6. WHEN seorang User approver mengambil keputusan atas sebuah Approval Summary, THE System SHALL mencatat ke Audit_Log keputusan tersebut, identitas approver, dan timestamp.
7. THE Approval Summary SHALL memuat pemberitahuan yang menyatakan bahwa hasil bersifat advisory dan tidak merupakan keputusan hukum formal.
8. IF seorang approver memilih keputusan disetujui sementara masih ada temuan Red_Flag/Yellow_Flag yang belum accepted/rejected/needs-revision atau Redline yang belum accepted/rejected, THEN THE System SHALL menolak keputusan tersebut (tanpa menulis apa pun) dan mengembalikan jumlah temuan dan Redline yang masih tertunda; temuan Green_Flag SHALL NOT dihitung sebagai tertunda. Keputusan ditolak dan diminta revisi tetap tersedia kapan saja.
9. WHEN keputusan disetujui berhasil direkam, THE System SHALL menetapkan review_status Contract_Document menjadi Selesai, mencatat completed_timestamp, dan menetapkan validation_status menjadi tervalidasi penuh, sehingga dokumen muncul pada daftar dokumen disetujui dan dihitung pada metrik turnaround.

### Kebutuhan 18: Validasi dan Umpan Balik Multi-Tim (Legal, Finance, Tax)

**Kisah Pengguna:** Sebagai anggota tim Legal, Finance, atau Tax, saya ingin memvalidasi temuan AI, menyetujui rekomendasi, dan memberi umpan balik, agar kualitas review meningkat dan keputusan tetap di tangan manusia.

#### Kriteria Penerimaan

1. THE System SHALL mendukung peran User tepat satu dari Legal, Finance, atau Tax, dan SHALL mengizinkan setiap peran tersebut ditetapkan pada sebuah Contract_Document atau pada temuan Clause individual.
2. WHEN seorang User yang terautentikasi dengan peran Legal, Finance, atau Tax menandai sebuah temuan Clause, THE System SHALL menyimpan status validasi temuan tersebut sebagai tepat satu dari accepted, rejected, atau needs-revision, beserta alasan tekstual opsional hingga 2.000 karakter.
3. WHEN seorang User yang terautentikasi dengan peran Legal, Finance, atau Tax menerima atau menolak sebuah Redline yang diusulkan, THE System SHALL menyimpan keputusan tersebut sebagai tepat satu dari accepted atau rejected pada Redline yang bersangkutan.
4. WHEN seorang User yang terautentikasi dengan peran Legal, Finance, atau Tax mengirimkan feedback tekstual hingga 5.000 karakter pada sebuah temuan Clause, THE System SHALL menyimpan feedback tersebut secara persisten dan SHALL menjadikannya tersedia sebagai masukan untuk penyempurnaan kualitas review.
5. WHEN seorang User menandai sebuah temuan sebagai accepted, rejected, atau needs-revision, menerima atau menolak sebuah Redline, atau mengirimkan feedback, THE System SHALL mencatat ke Audit_Log identitas User, peran User, aksi yang dilakukan, nilai sebelumnya, nilai baru, dan timestamp tindakan tersebut.
6. THE System SHALL merefleksikan status validasi sebuah Contract_Document sebagai tepat satu dari menunggu validasi, tervalidasi sebagian, atau tervalidasi penuh, di mana tervalidasi penuh berlaku hanya ketika setiap temuan Clause pada Contract_Document tersebut telah bernilai accepted atau rejected.
7. IF seorang User yang tidak terautentikasi, atau seorang User yang perannya tidak ditetapkan pada Contract_Document atau temuan yang bersangkutan, mencoba memvalidasi temuan atau menyetujui Redline, THEN THE System SHALL menolak tindakan tersebut, mempertahankan status validasi dan Redline yang ada tanpa perubahan, dan mengembalikan pesan yang mengindikasikan otorisasi tidak mencukupi.
8. THE Analysis_Engine SHALL NOT menetapkan status validasi apa pun pada sebuah temuan Clause secara otomatis, dan THE System SHALL memberlakukan bahwa setiap transisi menuju accepted, rejected, atau needs-revision dipicu oleh tindakan seorang User.
9. WHEN seorang User memvalidasi temuan atau memutuskan Redline sebuah Clause, THE System SHALL mengizinkan tindakan tersebut hanya bila domain Clause sesuai dengan tim User (Legal → Legal, Finance → Finance, Tax → Tax) atau User berperan Legal Officer atau Legal Counsel (semua domain); IF tidak sesuai, THEN THE System SHALL menolak dengan pesan otorisasi tidak mencukupi tanpa mengubah state, dan THE Dashboard SHALL menonaktifkan kontrol tindakan untuk Clause di luar domain User.
10. WHILE THE System berjalan dalam environment development (prototype), THE Dashboard SHALL menyediakan pilihan role berupa drop-down (satu identitas per role) sehingga User dapat bertindak sebagai role mana pun; daftar token SHALL NOT tersedia di environment lain.

### Kebutuhan 19: Audit Report yang Dapat Diekspor

**Kisah Pengguna:** Sebagai Legal Officer, saya ingin mengekspor laporan review yang terstruktur, agar saya dapat membagikan dan mengarsipkan penilaian kepatuhan.

> Catatan: Kebutuhan ini mencakup ekspor laporan audit per satu Contract_Document. Ekspor laporan metrik/KPI agregat lintas dokumen dicakup pada Kebutuhan 20.

#### Kriteria Penerimaan

1. WHEN seorang User meminta ekspor sebuah Contract_Document yang telah direview dan memilih format .pdf, .docx, atau .html, THE System SHALL menghasilkan sebuah file Audit_Report dalam format yang dipilih User dalam waktu 30 detik.
2. IF seorang User meminta ekspor sebuah Contract_Document yang belum menyelesaikan review, THEN THE System SHALL menolak permintaan ekspor tersebut dan menyajikan indikasi error yang menyatakan bahwa review belum lengkap, tanpa menghasilkan file Audit_Report.
3. IF pembuatan Audit_Report gagal setelah permintaan ekspor yang valid, THEN THE System SHALL menyajikan indikasi error bahwa ekspor tidak selesai dan SHALL mempertahankan Contract_Document yang direview beserta hasil analisisnya tanpa perubahan.
4. WHEN THE System menghasilkan sebuah Audit_Report, THE Audit_Report SHALL mencakup bagian Risk Matrix, bagian Executive Summary, set Redline lengkap, dan daftar referensi hukum.
5. WHEN THE System menyertakan sebuah referensi hukum dalam sebuah Audit_Report, THE Audit_Report SHALL menyajikan Citation yang eksak untuk referensi tersebut yang mengidentifikasi peraturan, pasal, dan jika berlaku klausanya.
6. IF sebuah temuan dalam Audit_Report tidak memiliki referensi hukum yang relevan dalam Knowledge_Base, THEN THE Audit_Report SHALL menyatakan bahwa tidak ditemukan dasar hukum terkait alih-alih menyajikan sebuah Citation.

### Kebutuhan 20: Legal Reporting dan Dashboard KPI

**Kisah Pengguna:** Sebagai Legal Officer, saya ingin dashboard dan laporan yang mencakup status review, risiko, isu kepatuhan, dan waktu penyelesaian, agar saya dapat memantau kinerja proses review hukum.

> Catatan: Kebutuhan ini mencakup metrik agregat dan KPI lintas banyak Contract_Document. Tinjauan per dokumen dicakup pada Kebutuhan 16 dan ekspor laporan per dokumen pada Kebutuhan 19.

#### Kriteria Penerimaan

1. WHEN seorang User terautentikasi membuka Dashboard, THE Dashboard SHALL menampilkan status review Contract_Document sebagai tepat satu dari Belum Dimulai, Sedang Berjalan, atau Selesai, beserta jumlah Contract_Document untuk masing-masing status.
2. WHEN THE Dashboard menampilkan distribusi risiko agregat, THE Dashboard SHALL menampilkan jumlah dan persentase Clause untuk masing-masing nilai Red_Flag, Yellow_Flag, dan Green_Flag, dengan total persentase sama dengan 100 persen.
3. WHEN THE Dashboard menampilkan metrik turnaround, THE Dashboard SHALL menampilkan rata-rata durasi dalam jam dari timestamp upload hingga timestamp status Selesai untuk Contract_Document yang telah selesai dalam cakupan filter aktif.
4. WHEN THE Dashboard menampilkan isu kepatuhan terbuka, THE Dashboard SHALL mencantumkan setiap temuan Red_Flag atau Yellow_Flag yang belum terselesaikan dengan mengidentifikasi Contract_Document dan Clause terkait.
5. WHEN seorang User terautentikasi menerapkan filter rentang tanggal, kategori dokumen, atau status, THE Dashboard SHALL menghitung ulang seluruh metrik hanya atas Contract_Document yang cocok dengan filter tersebut.
6. WHEN seorang User terautentikasi meminta ekspor laporan dan memilih format .pdf atau .csv, THE System SHALL menghasilkan sebuah file laporan dalam format yang dipilih yang kontennya konsisten dengan filter aktif.
7. THE System SHALL menurunkan seluruh nilai metrik KPI dari Audit_Log dan hasil analisis sedemikian rupa sehingga setiap nilai dapat ditelusuri ke sumbernya.
8. IF tidak ada Contract_Document yang cocok dengan filter aktif, THEN THE Dashboard SHALL menyatakan bahwa tidak ada data untuk ditampilkan dan SHALL NOT menampilkan nilai metrik numerik.
9. WHEN THE System memanggil layanan LLM atau embedding, THE System SHALL mencatat Token_Usage (penyedia, model, operasi, token input, token output termasuk token thinking, dan timestamp), dan THE Dashboard SHALL menampilkan akumulasi token input dan token output.
10. THE Dashboard SHALL menampilkan distribusi status review dan distribusi risiko sebagai diagram pie berdampingan, dan SHALL mengelompokkan isu kepatuhan terbuka per Contract_Document dengan Red_Flag di urutan teratas; setiap isu SHALL menaut ke Clause terkait pada tampilan review.
11. THE System SHALL menyimpan seluruh timestamp dalam UTC dan SHALL menampilkan setiap tanggal dan waktu pada antarmuka maupun laporan dalam zona waktu UTC+7 (WIB).
12. WHEN THE Dashboard menampilkan metrik KPI, THE System SHALL menghitungnya langsung dari data terkini tanpa cache, sehingga penghapusan atau persetujuan dokumen langsung tercermin.

### Kebutuhan 21: Privasi Data dan Kerahasiaan

**Kisah Pengguna:** Sebagai Legal Officer, saya ingin data kontrak dijaga kerahasiaannya dan dikecualikan dari pelatihan model, agar informasi klien yang sensitif terlindungi.

> Catatan: System hanya memakai satu penyedia on-cloud, **Vertex AI**, untuk LLM, embedding, dan parsing multimodal. DeepSeek, Gemini API (AI Studio), Ollama, dan mode deployment on-prem telah dihapus, begitu pula setelan pemilih penyedia. Konten Contract_Document hanya boleh dikirim bila Zero-Data Retention dikonfirmasi (`LLM_ZERO_DATA_RETENTION_CONFIRMED`). Satu-satunya Legal_Knowledge_API adalah Aturan_MCP.

#### Kriteria Penerimaan

1. WHERE THE System mengirimkan konten Contract_Document ke layanan large-language-model eksternal, THE System SHALL hanya menggunakan layanan yang konfigurasi Zero-Data Retention-nya telah dikonfirmasi sebelum transmisi.
2. IF konfigurasi Zero-Data Retention sebuah layanan large-language-model eksternal tidak dapat dikonfirmasi, THEN THE System SHALL NOT mengirimkan konten Contract_Document ke layanan tersebut, SHALL mengembalikan error yang mengindikasikan bahwa transmisi diblokir, dan SHALL mempertahankan Contract_Document dalam keadaan pra-transmisinya.
3. *(Tidak berlaku — mode self-hosted/on-prem telah dihapus; System hanya berjalan dengan penyedia on-cloud yang ZDR-nya dikonfirmasi.)* WHERE THE System di-deploy dalam mode self-hosted atau private-cloud, THE System SHALL memproses konten Contract_Document tanpa mengirimkan konten tersebut ke layanan large-language-model eksternal mana pun.
4. WHEN sebuah permintaan mencoba mengakses sebuah Contract_Document atau hasil analisisnya, THE System SHALL memberikan akses hanya kepada User yang autentikasinya valid pada saat permintaan.
5. IF sebuah permintaan untuk mengakses sebuah Contract_Document atau hasil analisisnya berasal dari User yang tidak terautentikasi, THEN THE System SHALL menolak permintaan tersebut, mengembalikan error yang mengindikasikan bahwa autentikasi diperlukan, dan tidak mengungkapkan konten Contract_Document atau hasil analisis apa pun.
6. THE System SHALL membaca seluruh API Key dan kredensial (Vertex AI service account, Aturan_MCP) dari environment atau konfigurasi tersimpan, SHALL NOT menanamnya di kode sumber, dan SHALL NOT menuliskannya ke log; setiap setelan konfigurasi baru SHALL ditambahkan ke `.env` dan `.env.example` sekaligus.
7. WHERE mode thinking model dikonfigurasi, THE System SHALL mengizinkan pengaturan aktif/nonaktif beserta budget token atau level thinking (keduanya saling eksklusif); WHILE thinking dinonaktifkan, THE System SHALL mengirimkan pengaturan nonaktif secara eksplisit ke penyedia; token thinking SHALL dihitung sebagai token output pada Token_Usage.

### Kebutuhan 22: Audit Trail

**Kisah Pengguna:** Sebagai Legal Officer, saya ingin log lengkap atas tindakan sistem dan pengguna, agar review dapat ditelusuri dan dipertanggungjawabkan.

#### Kriteria Penerimaan

1. WHEN seorang User mengunggah sebuah Contract_Document, THE System SHALL mencatat entri Audit_Log yang memuat identifier entri yang unik, tipe event, identitas User yang bertindak, identifier Contract_Document yang terdampak, dan timestamp berpresisi milidetik.
2. WHEN THE Analysis_Engine menyelesaikan sebuah analisis, THE System SHALL mencatat entri Audit_Log yang memuat identifier entri yang unik, tipe event, identifier Contract_Document yang dianalisis, dan timestamp berpresisi milidetik.
3. WHEN seorang User memodifikasi sebuah hasil analisis, THE System SHALL mencatat entri Audit_Log yang memuat identifier entri yang unik, tipe event, identitas User yang bertindak, hasil yang terdampak, nilai sebelumnya, nilai baru, dan timestamp berpresisi milidetik.
4. THE System SHALL mempertahankan entri Audit_Log sebagai rekaman append-only.
5. IF sebuah permintaan mencoba memodifikasi atau menghapus entri Audit_Log yang sudah ada, THEN THE System SHALL menolak permintaan tersebut, membiarkan entri tidak berubah, dan mengembalikan indikasi error immutability.
6. IF penulisan sebuah entri Audit_Log gagal, THEN THE System SHALL menolak event yang mengoriginasi, mempertahankan keadaan pra-event, dan mengembalikan indikasi error.
7. THE System SHALL mempertahankan setiap entri Audit_Log selama minimal 2555 hari.

### Kebutuhan 23: Peran Advisory Human-in-the-Loop

**Kisah Pengguna:** Sebagai Legal Counsel, saya ingin sistem diposisikan sebagai asisten alih-alih pengambil keputusan, agar tanggung jawab hukum formal tetap berada pada tim legal.

#### Kriteria Penerimaan

1. WHEN THE Dashboard menyajikan hasil analisis, THE Dashboard SHALL menampilkan, dalam tampilan yang sama dengan hasil dan sebelum hasil apa pun diekspor, sebuah pemberitahuan yang menyatakan bahwa hasil bersifat advisory dan tidak merupakan keputusan hukum formal.
2. WHILE hasil analisis ditampilkan pada Dashboard, THE Dashboard SHALL menjaga pemberitahuan advisory tetap terlihat dan SHALL NOT mengizinkannya untuk ditutup (dismiss) atau disembunyikan.
3. WHEN THE System menghasilkan sebuah Audit_Report, THE Audit_Report SHALL mencakup, pada halaman pertamanya, sebuah pemberitahuan yang menyatakan bahwa hasil bersifat advisory dan tidak merupakan keputusan hukum formal.
4. THE Analysis_Engine SHALL membatasi sumber grounding-nya pada peraturan dan artikel hukum dalam yurisdiksi Indonesia.
5. IF THE Analysis_Engine tidak menemukan sumber grounding yurisdiksi Indonesia yang relevan dengan sebuah Clause yang sedang dianalisis, THEN THE Analysis_Engine SHALL menyatakan bahwa tidak ditemukan dasar hukum yang berlaku dan SHALL NOT meng-grounding temuan pada sumber mana pun di luar yurisdiksi Indonesia.
6. THE Dashboard SHALL menyembunyikan entri antarmuka untuk fitur yang belum terverifikasi end-to-end walaupun endpoint backend-nya sudah tersedia, sampai fitur tersebut diverifikasi.
