<script setup lang="ts">
/**
 * Justice Scale Logo Component
 * 
 * Timbangan keadilan yang mereferensikan hukum dengan desain modern
 * Menampilkan keseimbangan (balance) yang merupakan prinsip fundamental hukum
 */
</script>

<template>
  <div class="justice-scale-logo">
    <!-- SVG Logo: Timbangan Keadilan -->
    <svg viewBox="0 0 120 120" xmlns="http://www.w3.org/2000/svg" class="scale-icon">
      <!-- Tiang/Penyangga Utama -->
      <g class="scale-stand">
        <!-- Alas -->
        <rect x="35" y="95" width="50" height="4" rx="2" fill="currentColor" />
        <!-- Tiang vertikal -->
        <path d="M 60 95 L 60 20 Q 60 15 65 15 L 65 20 L 65 95" stroke="currentColor" stroke-width="3" fill="none" stroke-linecap="round" />
        <!-- Dekorasi tiang -->
        <circle cx="60" cy="25" r="2" fill="currentColor" />
        <circle cx="60" cy="35" r="2" fill="currentColor" />
        <circle cx="60" cy="45" r="2" fill="currentColor" />
      </g>

      <!-- Tiang Penyangga (top) -->
      <g class="scale-top">
        <rect x="35" y="18" width="50" height="3" rx="1.5" fill="currentColor" />
        <!-- Penanda poros -->
        <circle cx="60" cy="19.5" r="2" fill="currentColor" />
      </g>

      <!-- Tuas Kiri -->
      <g class="scale-left">
        <path d="M 60 19.5 Q 40 19.5 25 28" stroke="currentColor" stroke-width="2.5" fill="none" stroke-linecap="round" />
        <!-- Wadah kiri -->
        <rect x="15" y="28" width="20" height="18" rx="2" fill="none" stroke="currentColor" stroke-width="2" />
        <!-- Rantai kiri -->
        <line x1="18" y1="28" x2="18" y2="22" stroke="currentColor" stroke-width="1.5" />
        <line x1="25" y1="28" x2="25" y2="20" stroke="currentColor" stroke-width="1.5" />
        <line x1="32" y1="28" x2="32" y2="22" stroke="currentColor" stroke-width="1.5" />
      </g>

      <!-- Tuas Kanan -->
      <g class="scale-right">
        <path d="M 60 19.5 Q 80 19.5 95 28" stroke="currentColor" stroke-width="2.5" fill="none" stroke-linecap="round" />
        <!-- Wadah kanan -->
        <rect x="85" y="28" width="20" height="18" rx="2" fill="none" stroke="currentColor" stroke-width="2" />
        <!-- Rantai kanan -->
        <line x1="88" y1="28" x2="88" y2="20" stroke="currentColor" stroke-width="1.5" />
        <line x1="95" y1="28" x2="95" y2="22" stroke="currentColor" stroke-width="1.5" />
        <line x1="102" y1="28" x2="102" y2="20" stroke="currentColor" stroke-width="1.5" />
      </g>

      <!-- Buku Hukum (di wadah kiri) -->
      <g class="law-book">
        <rect x="17" y="32" width="16" height="12" rx="1" fill="currentColor" opacity="0.8" />
        <line x1="25" y1="32" x2="25" y2="44" stroke="white" stroke-width="0.8" opacity="0.6" />
      </g>

      <!-- Dekorasi keseimbangan (di wadah kanan) -->
      <g class="balance-decoration">
        <circle cx="95" cy="35" r="2" fill="currentColor" opacity="0.8" />
        <circle cx="100" cy="36" r="1.5" fill="currentColor" opacity="0.8" />
        <circle cx="102" cy="33" r="1" fill="currentColor" opacity="0.8" />
      </g>

      <!-- Garis keseimbangan horizontal (menunjukkan balance) -->
      <path d="M 25 45.5 Q 60 44.5 95 45.5" stroke="currentColor" stroke-width="1" fill="none" opacity="0.5" stroke-dasharray="2,2" />
    </svg>

    <!-- Text Label -->
    <div class="logo-text">Legal Review</div>
  </div>
</template>

<style scoped lang="scss">
.justice-scale-logo {
  display: flex;
  align-items: center;
  gap: 0.75rem;
  color: inherit;
  font-weight: 600;
}

.scale-icon {
  width: 2rem;
  height: 2rem;
  color: currentColor;
  flex-shrink: 0;
}

.logo-text {
  font-size: 1rem;
  font-weight: 600;
  letter-spacing: 0.3px;
  color: inherit;
}
</style>
