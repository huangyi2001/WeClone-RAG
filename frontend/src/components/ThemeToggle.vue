<script setup lang="ts">
import { computed, ref } from 'vue'

import { resolvedTheme, setThemeMode, themeState, type ThemeMode } from '@/stores/theme'

interface ThemeOption {
  value: ThemeMode
  label: string
}

const options: ThemeOption[] = [
  { value: 'light', label: '浅色' },
  { value: 'dark', label: '深色' },
  { value: 'system', label: '跟随系统' },
]

const visible = ref(false)
const isDark = computed(() => resolvedTheme.value === 'dark')
const currentLabel = computed(
  () => options.find((item) => item.value === themeState.mode)?.label ?? '跟随系统',
)

function choose(mode: ThemeMode): void {
  setThemeMode(mode)
  visible.value = false
}
</script>

<template>
  <t-popup
    v-model:visible="visible"
    trigger="click"
    placement="bottom-right"
    :overlay-inner-style="{ padding: 0 }"
  >
    <button type="button" class="theme-toggle" :title="`主题：${currentLabel}`" aria-label="切换主题">
      <svg v-if="themeState.mode === 'system'" viewBox="0 0 24 24" width="17" height="17" fill="none" aria-hidden="true">
        <rect x="3.5" y="4.8" width="17" height="11.6" rx="1.8" stroke="currentColor" stroke-width="1.7" />
        <path d="M8.4 19.4h7.2M12 16.4v3" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" />
      </svg>
      <svg v-else-if="isDark" viewBox="0 0 24 24" width="17" height="17" fill="none" aria-hidden="true">
        <path
          d="M20 14.6A8.2 8.2 0 0 1 9.4 4a8.4 8.4 0 1 0 10.6 10.6Z"
          stroke="currentColor"
          stroke-width="1.7"
          stroke-linejoin="round"
        />
      </svg>
      <svg v-else viewBox="0 0 24 24" width="17" height="17" fill="none" aria-hidden="true">
        <circle cx="12" cy="12" r="4.1" stroke="currentColor" stroke-width="1.7" />
        <path
          d="M12 3.2v2.1M12 18.7v2.1M20.8 12h-2.1M5.3 12H3.2M18.2 5.8l-1.5 1.5M7.3 16.7l-1.5 1.5M18.2 18.2l-1.5-1.5M7.3 7.3 5.8 5.8"
          stroke="currentColor"
          stroke-width="1.7"
          stroke-linecap="round"
        />
      </svg>
    </button>
    <template #content>
      <div class="theme-menu">
        <button
          v-for="option in options"
          :key="option.value"
          type="button"
          class="theme-option"
          :class="{ 'is-active': themeState.mode === option.value }"
          @click="choose(option.value)"
        >
          <span>{{ option.label }}</span>
          <svg
            v-if="themeState.mode === option.value"
            viewBox="0 0 24 24"
            width="15"
            height="15"
            fill="none"
            aria-hidden="true"
          >
            <path
              d="m5.5 12.4 4.2 4.2 8.8-9"
              stroke="currentColor"
              stroke-width="2"
              stroke-linecap="round"
              stroke-linejoin="round"
            />
          </svg>
        </button>
      </div>
    </template>
  </t-popup>
</template>

<style scoped>
.theme-toggle {
  display: grid;
  place-items: center;
  width: 34px;
  height: 34px;
  border: 1px solid var(--wc-border);
  border-radius: 10px;
  background: var(--wc-surface-muted);
  color: var(--wc-text-secondary);
  cursor: pointer;
  transition: background 0.15s ease, color 0.15s ease, border-color 0.15s ease;
}

.theme-toggle:hover {
  border-color: var(--wc-border-strong);
  background: var(--wc-surface-hover);
  color: var(--wc-text);
}

.theme-menu {
  display: flex;
  flex-direction: column;
  min-width: 148px;
  padding: 6px;
}

.theme-option {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  height: 36px;
  padding: 0 10px;
  border: none;
  border-radius: 8px;
  background: transparent;
  color: var(--wc-text);
  font-size: 13px;
  text-align: left;
  cursor: pointer;
  transition: background 0.15s ease;
}

.theme-option:hover {
  background: var(--wc-surface-hover);
}

.theme-option.is-active {
  color: var(--wc-brand);
  font-weight: 600;
}
</style>
