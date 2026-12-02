<script setup lang="ts">
import { computed, ref } from "vue";
import { useRoute } from "vue-router";
import Toast from "primevue/toast";
import ConfirmDialog from "primevue/confirmdialog";
import AppSidebar from "./layout/AppSidebar.vue";
import AppTopbar from "./layout/AppTopbar.vue";
import AppFooter from "./layout/AppFooter.vue";

const route = useRoute();
const mobileActive = ref(false);

const title = computed(() => (route.meta?.title as string) ?? "");

function toggleSidebar() {
  mobileActive.value = !mobileActive.value;
}

function closeSidebar() {
  mobileActive.value = false;
}
</script>

<template>
  <div class="layout-wrapper">
    <AppSidebar :mobile-active="mobileActive" @navigate="closeSidebar" />
    <AppTopbar :title="title" @toggle-sidebar="toggleSidebar" />

    <div class="layout-main">
      <main class="layout-content">
        <RouterView />
      </main>
      <AppFooter />
    </div>

    <Toast />
    <ConfirmDialog />
  </div>
</template>
