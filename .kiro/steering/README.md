# Steering Files

Steering files menyediakan konteks dan instruksi tambahan untuk Kiro dalam mengerjakan tasks di project ini.

## File yang tersedia:

- **project-setup.md** - Informasi tentang struktur project, cara setup, dan build/run instructions
- **coding-standards.md** - Konvensi koding, style guide, dan best practices untuk project ini
- **testing-guide.md** - Panduan testing, cara menjalankan tests, dan coverage requirements
- **deployment.md** - Instruksi deployment dan release procedures

## Cara menggunakan steering files:

1. **Always included** (default) - File akan selalu disertakan dalam konteks Kiro
2. **Manual inclusion** - Gunakan `#steering-file-name` dalam chat untuk include file tertentu
3. **Auto inclusion** - File dengan `inclusion: auto` akan auto-loaded berdasarkan matching description

Untuk menambah atau mengubah steering files, edit file yang relevan di folder ini.
