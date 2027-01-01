import { apiBase, getAccessToken } from '@/lib/http'
import type { ChatDonePayload } from '@/types/chat'

export interface StreamHandlers {
  onStatus?: (message: string, data: Record<string, unknown>) => void
  onDelta?: (text: string) => void
  onDone?: (payload: ChatDonePayload) => void
  onError?: (code: string, message: string) => void
  onCancelled?: (message: string) => void
}

interface ParsedEvent {
  id: number
  type: string
  data: Record<string, unknown>
}

function parseBlock(block: string): ParsedEvent | null {
  let id = 0
  let type = 'message'
  const dataLines: string[] = []
  for (const line of block.split('\n')) {
    if (!line || line.startsWith(':')) {
      continue
    }
    const index = line.indexOf(':')
    const field = index === -1 ? line : line.slice(0, index)
    const value = index === -1 ? '' : line.slice(index + 1).replace(/^ /, '')
    if (field === 'id') {
      id = Number(value) || 0
    } else if (field === 'event') {
      type = value || 'message'
    } else if (field === 'data') {
      dataLines.push(value)
    }
  }
  if (!id && dataLines.length === 0) {
    return null
  }
  let data: Record<string, unknown> = {}
  try {
    data = JSON.parse(dataLines.join('\n')) as Record<string, unknown>
  } catch {
    data = {}
  }
  return { id, type, data }
}

function dispatchEvent(event: ParsedEvent, handlers: StreamHandlers): boolean {
  switch (event.type) {
    case 'status':
      handlers.onStatus?.(String(event.data.message ?? ''), event.data)
      return false
    case 'delta':
      handlers.onDelta?.(String(event.data.text ?? ''))
      return false
    case 'done':
      handlers.onDone?.(event.data as unknown as ChatDonePayload)
      return true
    case 'error':
      handlers.onError?.(
        String(event.data.code ?? 'stream_error'),
        String(event.data.message ?? '生成失败'),
      )
      return true
    case 'cancelled':
      handlers.onCancelled?.(String(event.data.message ?? '已停止生成'))
      return true
    default:
      return false
  }
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => {
    window.setTimeout(resolve, ms)
  })
}

export async function followChatStream(
  streamId: string,
  handlers: StreamHandlers,
  signal: AbortSignal,
): Promise<void> {
  let lastId = 0
  let attempts = 0
  while (!signal.aborted) {
    try {
      const token = getAccessToken()
      const headers: Record<string, string> = {}
      if (token) {
        headers.Authorization = `Bearer ${token}`
      }
      const res = await fetch(
        `${apiBase()}/api/v1/chat/stream/${encodeURIComponent(streamId)}?last_id=${lastId}`,
        { headers, signal },
      )
      if (!res.ok || !res.body) {
        if (res.status === 401) {
          handlers.onError?.('not_authenticated', '登录状态已失效，请重新登录')
          return
        }
        if (res.status === 404) {
          handlers.onError?.('stream_not_found', '对话流已结束或不存在')
          return
        }
        throw new Error(`stream request failed: ${res.status}`)
      }
      const reader = res.body.getReader()
      const decoder = new TextDecoder('utf-8')
      let buffer = ''
      while (true) {
        const { value, done } = await reader.read()
        if (done) {
          break
        }
        buffer += decoder.decode(value, { stream: true })
        let boundary = buffer.indexOf('\n\n')
        while (boundary !== -1) {
          const block = buffer.slice(0, boundary)
          buffer = buffer.slice(boundary + 2)
          boundary = buffer.indexOf('\n\n')
          const event = parseBlock(block)
          if (!event) {
            continue
          }
          lastId = event.id
          if (dispatchEvent(event, handlers)) {
            return
          }
        }
      }
    } catch {
      if (signal.aborted) {
        return
      }
    }
    attempts += 1
    if (attempts >= 3) {
      break
    }
    await sleep(300 * attempts)
  }
  if (!signal.aborted) {
    handlers.onError?.('stream_interrupted', '连接中断，请重试')
  }
}
