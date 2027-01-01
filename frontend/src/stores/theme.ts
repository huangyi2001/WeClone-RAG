import { computed, reactive } from 'vue'

export type ThemeMode = 'light' | 'dark' | 'system'
export type ResolvedTheme = 'light' | 'dark'

const STORAGE_KEY = 'weclone.theme'
const mediaQuery = window.matchMedia('(prefers-color-scheme: dark)')

function isThemeMode(value: string | null): value is ThemeMode {
  return value === 'light' || value === 'dark' || value === 'system'
}

function readStoredMode(): ThemeMode {
  const saved = localStorage.getItem(STORAGE_KEY)
  return isThemeMode(saved) ? saved : 'system'
}

export const themeState = reactive<{ mode: ThemeMode; systemDark: boolean }>({
  mode: readStoredMode(),
  systemDark: mediaQuery.matches,
})

export const resolvedTheme = computed<ResolvedTheme>(() =>
  themeState.mode === 'system' ? (themeState.systemDark ? 'dark' : 'light') : themeState.mode,
)

function applyResolvedTheme(resolved: ResolvedTheme): void {
  const root = document.documentElement
  if (resolved === 'dark') {
    root.setAttribute('theme-mode', 'dark')
  } else {
    root.removeAttribute('theme-mode')
  }
  root.dataset.theme = resolved
  root.style.colorScheme = resolved
}

export function applyTheme(): void {
  applyResolvedTheme(resolvedTheme.value)
}

export function setThemeMode(mode: ThemeMode): void {
  themeState.mode = mode
  localStorage.setItem(STORAGE_KEY, mode)
  applyTheme()
}

export function initTheme(): void {
  applyTheme()
}

mediaQuery.addEventListener('change', (event) => {
  themeState.systemDark = event.matches
  if (themeState.mode === 'system') {
    applyTheme()
  }
})

window.addEventListener('storage', (event) => {
  if (event.key === STORAGE_KEY && isThemeMode(event.newValue)) {
    themeState.mode = event.newValue
    applyTheme()
  }
})
