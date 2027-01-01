const DEVICE_ID_KEY = 'weclone.device_id'

let memoryDeviceId: string | null = null

function randomUuid(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID()
  }
  if (typeof crypto !== 'undefined' && typeof crypto.getRandomValues === 'function') {
    const bytes = new Uint8Array(16)
    crypto.getRandomValues(bytes)
    bytes[6] = (bytes[6] & 0x0f) | 0x40
    bytes[8] = (bytes[8] & 0x3f) | 0x80
    const hex = Array.from(bytes, (item) => item.toString(16).padStart(2, '0')).join('')
    return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`
  }
  return `device-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`
}

export function getDeviceId(): string {
  if (memoryDeviceId) {
    return memoryDeviceId
  }
  try {
    const stored = localStorage.getItem(DEVICE_ID_KEY)
    if (stored && stored.length >= 8) {
      memoryDeviceId = stored
      return stored
    }
    const created = randomUuid()
    localStorage.setItem(DEVICE_ID_KEY, created)
    memoryDeviceId = created
    return created
  } catch {
    memoryDeviceId = randomUuid()
    return memoryDeviceId
  }
}
