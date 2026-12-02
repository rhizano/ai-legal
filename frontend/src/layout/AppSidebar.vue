<script setup lang="ts">
import { RouterLink } from "vue-router";
import { menuSections } from "./menu";

defineProps<{ mobileActive: boolean }>();
defineEmits<{ (e: "navigate"): void }>();
</script>

<template>
  <aside class="layout-sidebar" :class="{ 'mobile-active': mobileActive }">
    <div class="sidebar-brand">
      <img src="@/assets/icon.jpg" alt="Legal Review Logo" class="brand-icon" />
      <span>Legal Review</span>
    </div>

    <ul class="sidebar-menu">
      <template v-for="section in menuSections" :key="section.title">
        <li class="sidebar-section-title">{{ section.title }}</li>
        <li v-for="item in section.items" :key="item.to">
          <RouterLink
            :to="item.to"
            class="sidebar-link"
            active-class="active"
            :exact-active-class="item.to === '/' ? 'active' : ''"
            @click="$emit('navigate')"
          >
            <i :class="item.icon"></i>
            <span>{{ item.label }}</span>
          </RouterLink>
        </li>
      </template>
    </ul>
  </aside>
</template>

<style scoped>
.brand-icon {
  width: 1.5rem;
  height: 1.5rem;
  object-fit: contain;
}
</style>
