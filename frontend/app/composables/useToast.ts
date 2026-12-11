export type ToastTone = 'ok' | 'bad' | 'warn' | 'info'
export interface Toast {
  id: number
  tone: ToastTone
  title: string
  detail?: string
}

const toasts = ref<Toast[]>([])
let seq = 0

export function useToasts() {
  return toasts
}

export function toast(tone: ToastTone, title: string, detail?: string, ms = 6000) {
  const id = ++seq
  toasts.value = [...toasts.value, { id, tone, title, detail }]
  setTimeout(() => dismissToast(id), ms)
}

export function dismissToast(id: number) {
  toasts.value = toasts.value.filter((t) => t.id !== id)
}
