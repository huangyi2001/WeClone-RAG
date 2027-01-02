import type {
  Conversation,
  FeedbackItem,
  FeedbackPage,
  HistoryMessage,
  StreamStart,
  TokenResponse,
  UserInfo,
} from '@/types/chat'

function normalizeBase(value: string | undefined): string {
  return (value ?? '').trim().replace(/\/+$/, '')
}

const API_BASE = normalizeBase(import.meta.env.VITE_API_BASE)

const ACCESS_KEY = 'weclone.access_token'
const REFRESH_KEY = 'weclone.refresh_token'

export class ApiError extends Error {
  status: number
  code: string

  constructor(status: number, code: string, message: string) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.code = code
  }
}

export function getAccessToken(): string | null {
  return localStorage.getItem(ACCESS_KEY)
}

export function getRefreshToken(): string | null {
  return localStorage.getItem(REFRESH_KEY)
}

export function setTokens(accessToken: string, refreshToken: string): void {
  localStorage.setItem(ACCESS_KEY, accessToken)
  localStorage.setItem(REFRESH_KEY, refreshToken)
}

export function clearTokens(): void {
  localStorage.removeItem(ACCESS_KEY)
  localStorage.removeItem(REFRESH_KEY)
}

function readErrorMessage(data: unknown, fallback: string): { code: string; message: string } {
  if (data && typeof data === 'object') {
    const payload = data as Record<string, unknown>
    const code = typeof payload.code === 'string' ? payload.code : 'request_failed'
    if (typeof payload.message === 'string') {
      return { code, message: payload.message }
    }
    if (Array.isArray(payload.detail)) {
      const first = payload.detail[0] as Record<string, unknown> | undefined
      if (first && typeof first.msg === 'string') {
        return { code: 'validation_error', message: first.msg }
      }
    }
    if (typeof payload.detail === 'string') {
      return { code, message: payload.detail }
    }
  }
  return { code: 'request_failed', message: fallback }
}

async function rawRequest(
  method: string,
  path: string,
  body?: unknown,
  token?: string | null,
): Promise<Response> {
  const headers: Record<string, string> = {}
  if (body !== undefined) {
    headers['Content-Type'] = 'application/json'
  }
  if (token) {
    headers.Authorization = `Bearer ${token}`
  }
  return fetch(`${API_BASE}${path}`, {
    method,
    headers,
    body: body !== undefined ? JSON.stringify(body) : undefined,
  })
}

let refreshing: Promise<string | null> | null = null

async function refreshAccessToken(): Promise<string | null> {
  const refresh = getRefreshToken()
  if (!refresh) {
    return null
  }
  if (!refreshing) {
    refreshing = (async () => {
      try {
        const res = await rawRequest(
          'POST',
          '/api/v1/auth/refresh',
          { refresh_token: refresh },
          null,
        )
        if (!res.ok) {
          clearTokens()
          return null
        }
        const data = (await res.json()) as TokenResponse
        setTokens(data.access_token, data.refresh_token)
        return data.access_token
      } catch {
        return null
      } finally {
        refreshing = null
      }
    })()
  }
  return refreshing
}

interface RequestOptions {
  method?: string
  body?: unknown
  auth?: boolean
}

async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const { method = 'GET', body, auth = true } = options
  let res = await rawRequest(method, path, body, auth ? getAccessToken() : null)
  if (res.status === 401 && auth && getRefreshToken()) {
    const renewed = await refreshAccessToken()
    if (renewed) {
      res = await rawRequest(method, path, body, renewed)
    }
  }
  if (!res.ok) {
    let parsed: unknown = null
    try {
      parsed = await res.json()
    } catch {
      parsed = null
    }
    const { code, message } = readErrorMessage(parsed, `请求失败（${res.status}）`)
    if (res.status === 401 && auth) {
      clearTokens()
      window.dispatchEvent(new Event('auth:expired'))
    }
    throw new ApiError(res.status, code, message)
  }
  if (res.status === 204) {
    return undefined as T
  }
  return (await res.json()) as T
}

export async function loginWithDevice(deviceId: string): Promise<TokenResponse> {
  return request<TokenResponse>('/api/v1/auth/login', {
    method: 'POST',
    body: { device_id: deviceId },
    auth: false,
  })
}

export async function fetchMe(): Promise<UserInfo> {
  return request<UserInfo>('/api/v1/users/me')
}

export async function logoutRequest(refreshToken: string): Promise<void> {
  await request<void>('/api/v1/auth/logout', {
    method: 'POST',
    body: { refresh_token: refreshToken },
    auth: false,
  })
}

export async function fetchConversations(): Promise<Conversation[]> {
  return request<Conversation[]>('/api/v1/conversations')
}

export async function fetchConversationMessages(threadId: string): Promise<HistoryMessage[]> {
  return request<HistoryMessage[]>(`/api/v1/conversations/${encodeURIComponent(threadId)}/messages`)
}

export async function deleteConversation(threadId: string): Promise<void> {
  await request<void>(`/api/v1/conversations/${encodeURIComponent(threadId)}`, {
    method: 'DELETE',
  })
}

export async function fetchAccounts(): Promise<string[]> {
  const data = await request<{ accounts: string[] }>('/api/v1/accounts')
  return data.accounts
}

export async function fetchFeedbacks(offset = 0, limit = 10): Promise<FeedbackPage> {
  const query = new URLSearchParams({ offset: String(offset), limit: String(limit) })
  return request<FeedbackPage>(`/api/v1/feedbacks?${query.toString()}`)
}

export async function createFeedback(content: string): Promise<FeedbackItem> {
  return request<FeedbackItem>('/api/v1/feedbacks', {
    method: 'POST',
    body: { content },
  })
}

export async function startChatStream(payload: {
  input: string
  account?: string
  thread_id?: string
}): Promise<StreamStart> {
  return request<StreamStart>('/api/v1/chat/stream', { method: 'POST', body: payload })
}

export async function cancelChatStream(streamId: string): Promise<void> {
  await request<void>(`/api/v1/chat/stream/${encodeURIComponent(streamId)}/cancel`, {
    method: 'POST',
  })
}

export function apiBase(): string {
  return API_BASE
}
