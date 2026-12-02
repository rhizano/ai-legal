#!/usr/bin/env python
"""Seed sample regulation files for testing the reindex pipeline."""

from app.config import get_settings
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from app.models.regulation_document import RegulationDocument
import os

settings = get_settings()
engine = create_engine(settings.database.url)

# Get the first 10 regulations
with Session(engine) as db:
    regulations = db.query(RegulationDocument).limit(10).all()
    
    for i, reg in enumerate(regulations, 1):
        # Create sample regulation content
        sample_content = f"""PERATURAN PERUNDANG-UNDANGAN INDONESIA

Jenis: {reg.jenis_peraturan}
Nomor: {reg.nomor}
Tahun: {reg.tahun}

TENTANG PENGATURAN DAN PEMBINAAN

{"="*60}

Pasal 1
Ketentuan Umum

Dalam Peraturan ini yang dimaksud dengan:
(1) Pengaturan adalah kegiatan menetapkan standar, kriteria, prosedur, dan/atau mekanisme yang mengatur pelaksanaan sesuatu.
(2) Pembinaan adalah kegiatan pemberian bimbingan, arahan, dan pengawasan kepada pihak lain agar mematuhi dan melaksanakan ketentuan peraturan perundang-undangan.
(3) Organisasi adalah bentuk susunan yang terdiri atas orang-orang yang bersatu untuk mencapai tujuan bersama.

Pasal 2
Ruang Lingkup

(1) Ruang lingkup Peraturan ini mencakup pengaturan dan pembinaan di bidang:
    a. Administrasi;
    b. Teknis;
    c. Keuangan.

(2) Pelaksanaan pengaturan dan pembinaan sebagaimana dimaksud pada ayat (1) dilakukan oleh lembaga yang berwenang.

Pasal 3
Tujuan

Peraturan ini bertujuan untuk:
(1) Menetapkan ketentuan pengaturan dan pembinaan;
(2) Memberikan kepastian hukum;
(3) Meningkatkan pelayanan kepada masyarakat.

Pasal 4
Ketentuan Peralihan

Peraturan ini mulai berlaku pada tanggal diundangkan.

Ditetapkan di Jakarta
Pada tanggal 1 Januari {reg.tahun}"""
        
        # Create file name based on regulation ID
        filename = f"reg_{reg.id}.txt"
        filepath = os.path.join(settings.object_storage_dir, filename)
        
        # Write the sample file
        with open(filepath, 'w', encoding='utf-8') as f:
            f.write(sample_content.strip())
        
        # Update the database to point to the file
        reg.file_ref = filename
        db.add(reg)
        
        print(f"{i}. Created {filename} for {reg.jenis_peraturan} No. {reg.nomor} Tahun {reg.tahun}")
    
    db.commit()
    print("\nAll 10 sample regulation files created and database updated.")
