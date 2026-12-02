<script setup lang="ts">
import { onMounted, ref } from "vue";
import InputText from "primevue/inputtext";
import Select from "primevue/select";
import Button from "primevue/button";
import { getToken, setToken } from "@/lib/auth";
import { getDevRoles, type DevRole } from "@/lib/api";

defineProps<{ title: string }>();
const emit = defineEmits<{ (e: "toggle-sidebar"): void }>();

// Prototype role picker: the backend (development only) lists one token per
// role, so a business user can act as any role and try every action.
const roles = ref<DevRole[]>([]);
const selectedToken = ref<string | null>(null);
// Fallback for non-development backends (no role list): free-text token.
const token = ref("");
const saved = ref(false);
const dark = ref(false);

onMounted(async () => {
  token.value = getToken() ?? "";
  try {
    roles.value = await getDevRoles();
  } catch {
    roles.value = [];
    return;
  }
  const current = roles.value.find((r) => r.token === token.value);
  if (current) {
    selectedToken.value = current.token;
  } else if (roles.value.length > 0) {
    // No (or an unknown) token yet: start as the first role.
    selectedToken.value = roles.value[0].token;
    setToken(roles.value[0].token);
    window.location.reload();
  }
});

function onRoleChange(value: string | null) {
  if (!value || value === getToken()) return;
  setToken(value);
  // Reload so every page refetches its data with the new role's permissions.
  window.location.reload();
}

function save() {
  setToken(token.value);
  saved.value = true;
  setTimeout(() => (saved.value = false), 1500);
}

function toggleDark() {
  dark.value = !dark.value;
  document.documentElement.classList.toggle("app-dark", dark.value);
}
</script>

<template>
  <header class="layout-topbar">
    <Button
      icon="pi pi-bars"
      text
      rounded
      aria-label="Toggle menu"
      class="sidebar-toggle"
      @click="emit('toggle-sidebar')"
    />
    <span class="topbar-title">{{ title }}</span>

    <div class="topbar-spacer"></div>

    <div class="topbar-right">
      <template v-if="roles.length > 0">
        <label for="role-picker" class="muted" style="font-size: 0.8rem">Role</label>
        <Select
          v-model="selectedToken"
          input-id="role-picker"
          :options="roles"
          option-label="role"
          option-value="token"
          aria-label="Act as role"
          size="small"
          style="width: 210px"
          data-testid="role-picker"
          @update:model-value="onRoleChange"
        >
          <template #option="{ option }">
            <div class="role-option">
              <div class="role-option-name">{{ option.role }}</div>
              <div class="role-option-desc">{{ option.description }}</div>
            </div>
          </template>
        </Select>
      </template>
      <template v-else>
        <label for="auth-token" class="muted" style="font-size: 0.8rem">Token</label>
        <InputText
          id="auth-token"
          v-model="token"
          type="password"
          placeholder="bearer token"
          aria-label="Auth token"
          style="width: 190px"
          size="small"
        />
        <Button :label="saved ? 'Saved' : 'Save'" size="small" @click="save" />
      </template>
      <Button
        :icon="dark ? 'pi pi-sun' : 'pi pi-moon'"
        text
        rounded
        aria-label="Toggle dark mode"
        @click="toggleDark"
      />
    </div>
  </header>
</template>

<style scoped>
.sidebar-toggle {
  display: none;
}
@media (max-width: 991px) {
  .sidebar-toggle {
    display: inline-flex;
  }
}
.role-option {
  display: flex;
  flex-direction: column;
  max-width: 320px;
}
.role-option-name {
  font-weight: 600;
}
.role-option-desc {
  font-size: 0.75rem;
  opacity: 0.75;
  white-space: normal;
}
</style>
