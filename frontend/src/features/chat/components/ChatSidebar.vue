<script setup lang="ts">
import type { Conversation } from '@/types/chat'

defineProps<{
  conversations: Conversation[]
  activeThreadId: string | null
  username: string
  open?: boolean
}>()

const emit = defineEmits<{
  'new-chat': []
  select: [threadId: string]
  delete: [threadId: string]
  feedback: []
  logout: []
}>()

function displayTitle(conversation: Conversation): string {
  return conversation.title?.trim() || '新对话'
}

function shortTime(value: string): string {
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) {
    return ''
  }
  const now = new Date()
  const sameDay =
    date.getFullYear() === now.getFullYear() &&
    date.getMonth() === now.getMonth() &&
    date.getDate() === now.getDate()
  if (sameDay) {
    const hour = String(date.getHours()).padStart(2, '0')
    const minute = String(date.getMinutes()).padStart(2, '0')
    return `${hour}:${minute}`
  }
  const month = String(date.getMonth() + 1).padStart(2, '0')
  const day = String(date.getDate()).padStart(2, '0')
  return `${month}-${day}`
}
</script>

<template>
  <aside class="sidebar" :class="{ 'is-open': open }">
    <div class="sidebar-brand">
      <span class="sidebar-logo">
        <svg viewBox="0 0 24 24" width="18" height="18" fill="none" aria-hidden="true">
          <path
            d="M3.8 7.5A3.7 3.7 0 0 1 7.5 3.8h9a3.7 3.7 0 0 1 3.7 3.7v5.2a3.7 3.7 0 0 1-3.7 3.7h-4.9l-4.4 3.2c-.66.48-1.58.01-1.58-.81L3.8 7.5Z"
            fill="currentColor"
          />
          <circle cx="9.2" cy="9.4" r="1.05" fill="#4d6bfe" />
          <circle cx="13.3" cy="9.4" r="1.05" fill="#4d6bfe" />
        </svg>
      </span>
      <span>WeClone-RAG</span>
    </div>

    <button class="new-chat-button" type="button" @click="emit('new-chat')">
      <svg viewBox="0 0 24 24" width="16" height="16" fill="none" aria-hidden="true">
        <path
          d="M12 5v14M5 12h14"
          stroke="currentColor"
          stroke-width="2"
          stroke-linecap="round"
        />
      </svg>
      新对话
    </button>

    <div class="sidebar-section-title">历史对话</div>

    <div class="conversation-list">
      <div v-if="!conversations.length" class="conversation-empty">还没有历史对话</div>
      <div
        v-for="conversation in conversations"
        :key="conversation.thread_id"
        class="conversation-item"
        :class="{ 'is-active': conversation.thread_id === activeThreadId }"
        @click="emit('select', conversation.thread_id)"
      >
        <div class="conversation-text">
          <div class="conversation-title">{{ displayTitle(conversation) }}</div>
          <div class="conversation-sub">
            {{ conversation.account }}<template v-if="shortTime(conversation.updated_at)">
              · {{ shortTime(conversation.updated_at) }}</template
            >
          </div>
        </div>
        <div class="conversation-delete" @click.stop>
          <t-popconfirm
            content="删除这条对话？"
            theme="danger"
            :confirm-btn="{ content: '删除', theme: 'danger' }"
            @confirm="emit('delete', conversation.thread_id)"
          >
            <button type="button" class="icon-button icon-button--danger" aria-label="删除对话">
              <svg viewBox="0 0 24 24" width="15" height="15" fill="none" aria-hidden="true">
                <path
                  d="M4.5 7h15M10 11.2v5.3M14 11.2v5.3M6.5 7l.8 11.1A1.7 1.7 0 0 0 9 19.8h6a1.7 1.7 0 0 0 1.7-1.7L17.5 7M9.2 7V5.6A1.6 1.6 0 0 1 10.8 4h2.4a1.6 1.6 0 0 1 1.6 1.6V7"
                  stroke="currentColor"
                  stroke-width="1.6"
                  stroke-linecap="round"
                  stroke-linejoin="round"
                />
              </svg>
            </button>
          </t-popconfirm>
        </div>
      </div>
    </div>

    <button type="button" class="feedback-button" @click="emit('feedback')">
      <svg viewBox="0 0 24 24" width="16" height="16" fill="none" aria-hidden="true">
        <path
          d="M4.2 6.4A2.4 2.4 0 0 1 6.6 4h10.8a2.4 2.4 0 0 1 2.4 2.4v6.9a2.4 2.4 0 0 1-2.4 2.4h-5.2l-4.3 3.1c-.5.36-1.2.01-1.2-.6V15.7h-.1a2.4 2.4 0 0 1-2.4-2.4V6.4Z"
          stroke="currentColor"
          stroke-width="1.6"
          stroke-linecap="round"
          stroke-linejoin="round"
        />
        <path d="M8.4 8.6h7.2M8.4 11.6h4.6" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" />
      </svg>
      意见反馈
    </button>

    <div class="sidebar-footer">
      <div class="user-chip">
        <span class="user-avatar">{{ username.slice(0, 1).toUpperCase() || 'U' }}</span>
        <span class="user-name">{{ username || '未登录' }}</span>
      </div>
      <button type="button" class="icon-button" title="退出登录" aria-label="退出登录" @click="emit('logout')">
        <svg viewBox="0 0 24 24" width="16" height="16" fill="none" aria-hidden="true">
          <path
            d="M14.2 8V5.8a1.6 1.6 0 0 0-1.6-1.6H6A1.6 1.6 0 0 0 4.4 5.8v12.4A1.6 1.6 0 0 0 6 19.8h6.6a1.6 1.6 0 0 0 1.6-1.6V16M9.6 12h10.2m0 0-3-3m3 3-3 3"
            stroke="currentColor"
            stroke-width="1.7"
            stroke-linecap="round"
            stroke-linejoin="round"
          />
        </svg>
      </button>
    </div>
  </aside>
</template>

<style scoped>
.sidebar {
  display: flex;
  flex: none;
  flex-direction: column;
  width: 272px;
  height: 100%;
  padding: 18px 14px 14px;
  border-right: 1px solid var(--wc-border);
  background: var(--wc-surface-muted);
}

.sidebar-brand {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 2px 8px 16px;
  color: var(--wc-text-strong);
  font-size: 16px;
  font-weight: 700;
  letter-spacing: -0.01em;
}

.sidebar-logo {
  display: grid;
  place-items: center;
  width: 28px;
  height: 28px;
  border-radius: 9px;
  background: var(--wc-logo-gradient);
  color: #ffffff;
}

.new-chat-button {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  width: 100%;
  height: 42px;
  border: 1px solid var(--wc-brand-border);
  border-radius: 12px;
  background: var(--wc-brand-soft);
  color: var(--wc-brand);
  font-size: 14px;
  font-weight: 600;
  cursor: pointer;
  transition: background 0.15s ease, border-color 0.15s ease;
}

.new-chat-button:hover {
  border-color: var(--wc-brand-border-strong);
  background: var(--wc-brand-soft-hover);
}

.sidebar-section-title {
  padding: 18px 8px 8px;
  color: var(--wc-text-tertiary);
  font-size: 12px;
}

.conversation-list {
  display: flex;
  flex: 1;
  flex-direction: column;
  gap: 2px;
  min-height: 0;
  margin: 0 -4px;
  padding: 0 4px;
  overflow-y: auto;
}

.conversation-empty {
  padding: 24px 8px;
  color: var(--wc-text-tertiary);
  font-size: 13px;
  text-align: center;
}

.conversation-item {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 10px 8px 10px 12px;
  border-radius: 10px;
  cursor: pointer;
  transition: background 0.15s ease;
}

.conversation-item:hover {
  background: var(--wc-surface-hover);
}

.conversation-item.is-active {
  background: var(--wc-surface-active);
}

.conversation-text {
  flex: 1;
  min-width: 0;
}

.conversation-title {
  overflow: hidden;
  color: var(--wc-text);
  font-size: 14px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.conversation-sub {
  margin-top: 3px;
  overflow: hidden;
  color: var(--wc-text-tertiary);
  font-size: 12px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.conversation-delete {
  flex: none;
  opacity: 0;
  transition: opacity 0.15s ease;
}

.conversation-item:hover .conversation-delete,
.conversation-item.is-active .conversation-delete {
  opacity: 1;
}

.icon-button {
  display: grid;
  place-items: center;
  width: 28px;
  height: 28px;
  border: none;
  border-radius: 8px;
  background: transparent;
  color: var(--wc-text-tertiary);
  cursor: pointer;
  transition: background 0.15s ease, color 0.15s ease;
}

.icon-button:hover {
  background: var(--wc-icon-hover-bg);
  color: var(--wc-text);
}

.icon-button--danger:hover {
  background: var(--wc-danger-soft);
  color: var(--wc-danger);
}

.feedback-button {
  display: flex;
  flex: none;
  align-items: center;
  gap: 8px;
  width: 100%;
  height: 36px;
  margin-top: 6px;
  padding: 0 10px;
  border: none;
  border-radius: 10px;
  background: transparent;
  color: var(--wc-text-secondary);
  font-size: 13px;
  cursor: pointer;
  transition: background 0.15s ease, color 0.15s ease;
}

.feedback-button:hover {
  background: var(--wc-surface-hover);
  color: var(--wc-text);
}

.sidebar-footer {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 8px;
  padding: 12px 6px 2px;
  border-top: 1px solid var(--wc-border);
}

.user-chip {
  display: flex;
  flex: 1;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.user-avatar {
  display: grid;
  flex: none;
  place-items: center;
  width: 28px;
  height: 28px;
  border-radius: 50%;
  background: var(--wc-avatar-bg);
  color: var(--wc-avatar-text);
  font-size: 13px;
  font-weight: 600;
}

.user-name {
  overflow: hidden;
  color: var(--wc-text);
  font-size: 13px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

@media (max-width: 860px) {
  .sidebar {
    position: fixed;
    top: 0;
    left: 0;
    z-index: 30;
    box-shadow: 0 12px 40px rgba(0, 0, 0, 0.28);
    transform: translateX(-100%);
    transition: transform 0.2s ease;
  }

  .sidebar.is-open {
    transform: translateX(0);
  }
}
</style>
