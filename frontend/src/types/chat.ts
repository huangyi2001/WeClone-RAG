export interface TokenResponse {
  access_token: string
  refresh_token: string
  token_type: string
  expires_in: number
}

export interface UserInfo {
  id: string
  username: string
  email: string | null
  nickname: string | null
  is_active: boolean
  is_superuser: boolean
  created_at: string
}

export interface Conversation {
  thread_id: string
  title: string
  account: string
  created_at: string
  updated_at: string
}

export interface HistoryMessage {
  role: 'user' | 'assistant'
  content: string
}

export interface ToolCall {
  name: string
  arguments: Record<string, unknown>
  success: boolean
}

export interface RagHit {
  id: string
  title: string
  account: string
  author: string
  time: string
  text: string
  source: string
  chunk_index: number
  distance: number
  before?: string[]
  after?: string[]
  link: string
}

export interface ArticleRef {
  title: string
  time: string
}

export interface WebResult {
  title: string
  url: string
  site: string
  date: string
  passage: string
}

export interface StreamStart {
  stream_id: string
  thread_id: string
  account: string
}

export interface TokenUsage {
  prompt_tokens: number
  completion_tokens: number
  total_tokens: number
}

export interface ChatDonePayload {
  thread_id: string
  title: string
  account: string
  answer: string
  style_prompt: string
  tool_calls: ToolCall[]
  rag_hits: RagHit[]
  articles: ArticleRef[]
  web_results: WebResult[]
  errors: string[]
  token_usage: TokenUsage
}

export interface MessageMeta {
  toolCalls: number
  ragCount: number
  articleCount: number
  webCount: number
  tokens: number
}

export interface UiMessage {
  id: string
  role: 'user' | 'assistant'
  content: string
  streaming?: boolean
  status?: string
  stopped?: boolean
  error?: string
  meta?: MessageMeta
}

export interface FeedbackItem {
  id: string
  content: string
  created_at: string
}

export interface FeedbackPage {
  items: FeedbackItem[]
  has_more: boolean
}
