<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { MessagePlugin } from 'tdesign-vue-next'

import ThemeToggle from '@/components/ThemeToggle.vue'
import ChatComposer from '@/features/chat/components/ChatComposer.vue'
import ChatMessages from '@/features/chat/components/ChatMessages.vue'
import ChatSidebar from '@/features/chat/components/ChatSidebar.vue'
import FeedbackDialog from '@/features/chat/components/FeedbackDialog.vue'
import {
  ApiError,
  cancelChatStream,
  deleteConversation,
  fetchAccounts,
  fetchConversationMessages,
  fetchConversations,
  startChatStream,
} from '@/lib/http'
import { followChatStream } from '@/lib/stream'
import { authState, ensureSession, logout } from '@/stores/auth'
import type { ChatDonePayload, Conversation, UiMessage } from '@/types/chat'

const conversations = ref<Conversation[]>([])
const accounts = ref<string[]>([])
const activeThreadId = ref<string | null>(null)
const activeAccount = ref('')
const messages = ref<UiMessage[]>([])
const streaming = ref(false)
const loadingHistory = ref(false)
const sidebarOpen = ref(false)
const feedbackOpen = ref(false)
const currentStreamId = ref<string | null>(null)
const bootError = ref('')

let abortController: AbortController | null = null
let messageSeq = 0

const activeConversation = computed(
  () => conversations.value.find((item) => item.thread_id === activeThreadId.value) ?? null,
)
const activeTitle = computed(() => activeConversation.value?.title?.trim() || '新对话')
const username = computed(() => authState.user?.username ?? '')
const accountLocked = computed(() => Boolean(activeThreadId.value))

function nextMessageId(): string {
  messageSeq += 1
  return `msg-${Date.now()}-${messageSeq}`
}

function errorMessage(error: unknown, fallback: string): string {
  if (error instanceof ApiError) {
    return error.message
  }
  if (error instanceof Error && error.message) {
    return error.message
  }
  return fallback
}

async function loadConversations(): Promise<void> {
  try {
    conversations.value = await fetchConversations()
  } catch {
    conversations.value = []
  }
}

async function loadAccounts(): Promise<void> {
  try {
    accounts.value = await fetchAccounts()
  } catch {
    accounts.value = []
  }
  if (!activeAccount.value && accounts.value.length > 0) {
    activeAccount.value = accounts.value[0]
  }
}

function resetChat(): void {
  messages.value = []
  activeThreadId.value = null
}

function handleNewChat(): void {
  if (streaming.value) {
    void handleStop()
  }
  resetChat()
  sidebarOpen.value = false
  if (!activeAccount.value && accounts.value.length > 0) {
    activeAccount.value = accounts.value[0]
  }
}

async function handleSelect(threadId: string): Promise<void> {
  if (streaming.value) {
    await handleStop()
  }
  sidebarOpen.value = false
  if (activeThreadId.value === threadId && messages.value.length > 0) {
    return
  }
  loadingHistory.value = true
  try {
    const history = await fetchConversationMessages(threadId)
    const conversation = conversations.value.find((item) => item.thread_id === threadId)
    activeThreadId.value = threadId
    if (conversation) {
      activeAccount.value = conversation.account
    }
    messages.value = history.map((item) => ({
      id: nextMessageId(),
      role: item.role,
      content: item.content,
    }))
  } catch (error) {
    MessagePlugin.error(errorMessage(error, '加载历史对话失败'))
    await loadConversations()
  } finally {
    loadingHistory.value = false
  }
}

async function handleDelete(threadId: string): Promise<void> {
  if (streaming.value && activeThreadId.value === threadId) {
    await handleStop()
  }
  try {
    await deleteConversation(threadId)
  } catch (error) {
    if (!(error instanceof ApiError && error.status === 404)) {
      MessagePlugin.error(errorMessage(error, '删除对话失败'))
      return
    }
  }
  conversations.value = conversations.value.filter((item) => item.thread_id !== threadId)
  if (activeThreadId.value === threadId) {
    resetChat()
  }
  MessagePlugin.success('对话已删除')
}

async function handleSend(text: string): Promise<void> {
  if (streaming.value) {
    return
  }
  const content = text.trim()
  if (!content) {
    return
  }
  const isNew = !activeThreadId.value
  const account = activeAccount.value.trim()
  if (isNew && !account) {
    MessagePlugin.warning('请先选择或输入要对话的公众号')
    return
  }

  const assistantId = nextMessageId()
  messages.value.push({ id: nextMessageId(), role: 'user', content })
  messages.value.push({
    id: assistantId,
    role: 'assistant',
    content: '',
    streaming: true,
    status: '正在连接对话服务…',
  })
  const currentAssistant = (): UiMessage | undefined =>
    messages.value.find((item) => item.id === assistantId)
  const controller = new AbortController()
  abortController = controller
  streaming.value = true
  sidebarOpen.value = false
  let startedThreadId: string | null = null

  try {
    const started = await startChatStream({
      input: content,
      account: isNew ? account : undefined,
      thread_id: activeThreadId.value ?? undefined,
    })
    startedThreadId = started.thread_id
    activeThreadId.value = started.thread_id
    if (!activeAccount.value) {
      activeAccount.value = started.account
    }
    currentStreamId.value = started.stream_id
    if (isNew) {
      const now = new Date().toISOString()
      conversations.value = [
        {
          thread_id: started.thread_id,
          title: '',
          account: started.account,
          created_at: now,
          updated_at: now,
        },
        ...conversations.value.filter((item) => item.thread_id !== started.thread_id),
      ]
    }

    await followChatStream(
      started.stream_id,
      {
        onStatus: (message, data) => {
          const target = currentAssistant()
          if (!target) {
            return
          }
          if (data.stage === 'queued') {
            const position = typeof data.position === 'number' ? data.position : 0
            target.status =
              message ||
              (position > 0
                ? `当前排队第 ${position} 位，请稍候…`
                : '当前排队人数较多，请稍候…')
            return
          }
          target.status = message
        },
        onDelta: (chunk) => {
          const target = currentAssistant()
          if (target) {
            target.content += chunk
          }
        },
        onDone: (payload: ChatDonePayload) => {
          const target = currentAssistant()
          if (!target) {
            return
          }
          target.content = payload.answer
          target.streaming = false
          target.status = ''
          target.meta = {
            toolCalls: payload.tool_calls.length,
            ragCount: payload.rag_count,
            articleCount: payload.article_count,
            webCount: payload.web_count,
            tokens: payload.token_usage?.total_tokens ?? 0,
          }
          if (isNew) {
            conversations.value = conversations.value.map((item) =>
              item.thread_id === payload.thread_id
                ? { ...item, title: payload.title, updated_at: new Date().toISOString() }
                : item,
            )
          }
        },
        onError: (_code, message) => {
          const target = currentAssistant()
          if (!target) {
            return
          }
          target.streaming = false
          target.status = ''
          target.error = message
        },
        onCancelled: () => {
          const target = currentAssistant()
          if (!target) {
            return
          }
          target.streaming = false
          target.status = ''
          target.stopped = true
          if (isNew) {
            activeThreadId.value = null
          }
        },
      },
      controller.signal,
    )
  } catch (error) {
    const message =
      error instanceof ApiError && error.status === 429
        ? error.message || '当前对话人数较多，请稍后重试'
        : errorMessage(error, '发送失败，请稍后重试')
    const target = currentAssistant()
    if (target) {
      target.streaming = false
      target.status = ''
      target.error = message
    }
    if (error instanceof ApiError && error.code === 'conversation_not_found') {
      activeThreadId.value = null
    }
    if (error instanceof ApiError && error.status === 429) {
      MessagePlugin.warning(message)
    } else {
      MessagePlugin.error(message)
    }
  } finally {
    streaming.value = false
    currentStreamId.value = null
    abortController = null
    const target = currentAssistant()
    if (target) {
      target.streaming = false
    }
    if (
      isNew &&
      startedThreadId &&
      activeThreadId.value === startedThreadId &&
      target &&
      (target.error || target.stopped)
    ) {
      activeThreadId.value = null
    }
    await loadConversations()
  }
}

async function handleStop(): Promise<void> {
  const streamId = currentStreamId.value
  if (!streamId) {
    return
  }
  try {
    await cancelChatStream(streamId)
  } catch {
    // 取消失败时由下面的兜底中止读取
  }
  window.setTimeout(() => {
    if (currentStreamId.value === streamId) {
      abortController?.abort()
    }
  }, 1000)
}

async function bootstrap(): Promise<void> {
  try {
    await ensureSession()
    bootError.value = ''
  } catch (error) {
    bootError.value = errorMessage(error, '自动登录失败，请稍后重试')
    return
  }
  await Promise.all([loadConversations(), loadAccounts()])
}

function handleRetryBoot(): void {
  bootError.value = ''
  void bootstrap()
}

async function handleLogout(): Promise<void> {
  if (streaming.value) {
    await handleStop()
  }
  await logout()
  resetChat()
  await bootstrap()
}

onMounted(() => {
  void bootstrap()
})

onBeforeUnmount(() => {
  abortController?.abort()
})
</script>

<template>
  <div v-if="bootError" class="boot-error">
    <div class="boot-error-card">
      <p class="boot-error-title">暂时无法连接服务</p>
      <p class="boot-error-message">{{ bootError }}</p>
      <button type="button" class="boot-retry" @click="handleRetryBoot">重试</button>
    </div>
  </div>
  <div v-else class="chat-layout">
    <ChatSidebar
      :conversations="conversations"
      :active-thread-id="activeThreadId"
      :username="username"
      :open="sidebarOpen"
      @new-chat="handleNewChat"
      @select="handleSelect"
      @delete="handleDelete"
      @feedback="feedbackOpen = true"
      @logout="handleLogout"
    />
    <FeedbackDialog v-model:visible="feedbackOpen" />
    <div v-if="sidebarOpen" class="sidebar-mask" @click="sidebarOpen = false"></div>

    <main class="chat-main">
      <header class="chat-header">
        <button
          type="button"
          class="menu-button"
          aria-label="打开历史对话"
          @click="sidebarOpen = true"
        >
          <svg viewBox="0 0 24 24" width="19" height="19" fill="none" aria-hidden="true">
            <path
              d="M4 7h16M4 12h16M4 17h10"
              stroke="currentColor"
              stroke-width="1.8"
              stroke-linecap="round"
            />
          </svg>
        </button>
        <div class="chat-header-title">{{ activeTitle }}</div>
        <div class="chat-header-actions">
          <span v-if="activeAccount" class="account-pill">{{ activeAccount }}</span>
          <ThemeToggle />
        </div>
      </header>

      <div v-if="loadingHistory" class="chat-loading">
        <span class="loading-dot"></span>
        <span>正在加载对话…</span>
      </div>

      <template v-else-if="messages.length">
        <ChatMessages :messages="messages" />
        <div class="composer-dock">
          <ChatComposer
            v-model:account="activeAccount"
            :accounts="accounts"
            :streaming="streaming"
            :account-locked="accountLocked"
            placeholder="继续追问…"
            @send="handleSend"
            @stop="handleStop"
          />
        </div>
      </template>

      <section v-else class="chat-welcome">
        <div class="welcome-mark">
          <svg viewBox="0 0 24 24" width="28" height="28" fill="none" aria-hidden="true">
            <path
              d="M3.6 7.4C3.6 5.52 5.12 4 7 4h10c1.88 0 3.4 1.52 3.4 3.4v5.4c0 1.88-1.52 3.4-3.4 3.4h-5.1l-4.62 3.36c-.66.48-1.58.01-1.58-.81V7.4Z"
              fill="currentColor"
              fill-opacity="0.95"
            />
            <circle cx="9" cy="9.2" r="1.15" fill="#4d6bfe" />
            <circle cx="13.4" cy="9.2" r="1.15" fill="#4d6bfe" />
            <path
              d="M9.1 12.3c.85.62 1.82.93 2.9.93 1.07 0 2.04-.31 2.9-.93"
              stroke="#4d6bfe"
              stroke-width="1.4"
              stroke-linecap="round"
            />
          </svg>
        </div>
        <h2>有什么可以帮你？</h2>
        <p>选一个公众号博主，聊聊观点、市场与日常</p>
        <div class="welcome-composer">
          <ChatComposer
            v-model:account="activeAccount"
            :accounts="accounts"
            :streaming="streaming"
            :account-locked="false"
            placeholder="给博主发消息…"
            @send="handleSend"
            @stop="handleStop"
          />
        </div>
      </section>
    </main>
  </div>
</template>

<style scoped>
.chat-layout {
  display: flex;
  height: 100vh;
  overflow: hidden;
  background: var(--wc-surface);
}

.sidebar-mask {
  position: fixed;
  inset: 0;
  z-index: 20;
  background: var(--wc-mask);
}

.chat-main {
  position: relative;
  display: flex;
  flex: 1;
  flex-direction: column;
  min-width: 0;
  background: var(--wc-surface);
}

.chat-header {
  display: flex;
  flex: none;
  align-items: center;
  gap: 12px;
  height: 56px;
  padding: 0 20px;
}

.menu-button {
  display: none;
  place-items: center;
  width: 34px;
  height: 34px;
  border: none;
  border-radius: 10px;
  background: transparent;
  color: var(--wc-text-secondary);
  cursor: pointer;
}

.menu-button:hover {
  background: var(--wc-surface-hover);
}

.chat-header-title {
  overflow: hidden;
  color: var(--wc-text);
  font-size: 15px;
  font-weight: 600;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.chat-header-actions {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-left: auto;
}

.account-pill {
  display: inline-block;
  max-width: 220px;
  overflow: hidden;
  padding: 4px 12px;
  border-radius: 999px;
  background: var(--wc-brand-soft);
  color: var(--wc-brand);
  font-size: 12px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.chat-loading {
  display: flex;
  flex: 1;
  align-items: center;
  justify-content: center;
  gap: 10px;
  color: var(--wc-text-tertiary);
  font-size: 14px;
}

.loading-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--wc-brand);
  animation: loading-pulse 1.1s ease-in-out infinite;
}

@keyframes loading-pulse {
  0%,
  100% {
    opacity: 0.3;
    transform: scale(0.85);
  }

  50% {
    opacity: 1;
    transform: scale(1.05);
  }
}

.chat-welcome {
  display: flex;
  flex: 1;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 12px;
  padding: 24px 24px 90px;
}

.welcome-mark {
  display: grid;
  place-items: center;
  width: 58px;
  height: 58px;
  border-radius: 18px;
  background: var(--wc-logo-gradient);
  color: var(--wc-on-brand);
  box-shadow: 0 16px 34px rgba(77, 107, 254, 0.3);
}

.chat-welcome h2 {
  margin: 8px 0 0;
  color: var(--wc-text-strong);
  font-size: 28px;
  font-weight: 700;
  letter-spacing: -0.02em;
}

.chat-welcome p {
  margin: 0;
  color: var(--wc-text-secondary);
  font-size: 14px;
}

.welcome-composer {
  width: min(100%, 760px);
  margin-top: 20px;
}

.composer-dock {
  display: flex;
  flex: none;
  justify-content: center;
  padding: 12px 24px 22px;
}

.composer-dock :deep(.composer) {
  width: min(100%, 800px);
}

@media (max-width: 860px) {
  .menu-button {
    display: grid;
  }

  .chat-header {
    padding: 0 12px;
  }

  .chat-welcome {
    padding: 16px 16px 60px;
  }

  .chat-welcome h2 {
    font-size: 24px;
  }

  .composer-dock {
    padding: 8px 12px 16px;
  }
}

.boot-error {
  display: flex;
  align-items: center;
  justify-content: center;
  height: 100vh;
  padding: 24px;
  background: var(--wc-surface);
}

.boot-error-card {
  width: min(100%, 380px);
  padding: 28px 26px;
  border: 1px solid var(--wc-composer-border);
  border-radius: 20px;
  background: var(--wc-surface);
  box-shadow: var(--wc-shadow-composer);
  text-align: center;
}

.boot-error-title {
  margin: 0 0 8px;
  color: var(--wc-text-strong);
  font-size: 17px;
  font-weight: 600;
}

.boot-error-message {
  margin: 0 0 20px;
  color: var(--wc-text-secondary);
  font-size: 13px;
  word-break: break-word;
}

.boot-retry {
  min-width: 112px;
  height: 40px;
  border: none;
  border-radius: 12px;
  background: var(--wc-brand);
  color: var(--wc-on-brand);
  font-size: 14px;
  font-weight: 500;
  cursor: pointer;
}

.boot-retry:hover {
  background: var(--wc-brand-strong);
}
</style>
