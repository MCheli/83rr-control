export type Theme = 'dark' | 'light'
const theme = ref<Theme>('dark')

export function useTheme() {
  return theme
}

export function initTheme() {
  try {
    const saved = localStorage.getItem('cp-theme')
    if (saved === 'light' || saved === 'dark') theme.value = saved
  } catch {}
  document.documentElement.setAttribute('data-theme', theme.value)
}

export function toggleTheme() {
  theme.value = theme.value === 'dark' ? 'light' : 'dark'
  document.documentElement.setAttribute('data-theme', theme.value)
  try {
    localStorage.setItem('cp-theme', theme.value)
  } catch {}
}

/** Read a CSS custom property (resolved for the current theme). */
export function cssVar(name: string): string {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim()
}

export const SERIES_VARS = ['--accent', '--accent-2', '--ok', '--warn', '--bad', '--info']
