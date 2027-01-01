<script setup lang="ts">
import { nextTick, ref, watch } from 'vue'

import { renderMarkdown } from '@/lib/markdown'
import type { MessageMeta, UiMessage } from '@/types/chat'

const props = defineProps<{
  messages: UiMessage[]
}>()

const scrollerRef = ref<HTMLDivElement | null>(null)

function metaItems(meta?: MessageMeta): string[] {
  if (!meta) {
    return []
  }
  const items: string[] = []
  if (meta.ragCount > 0) {
    items.push(`知识库 ${meta.ragCount} 条`)
  }
  if (meta.articleCount > 0) {
    items.push(`文章 ${meta.articleCount} 篇`)
  }
  if (meta.webCount > 0) {
    items.push(`联网搜索 ${meta.webCount} 条`)
  }
  if (items.length === 0 && meta.toolCalls > 0) {
    items.push('已尝试检索资料')
  }
  if (meta.tokens > 0) {
    items.unshift(`token ${meta.tokens.toLocaleString()}`)
  }
  return items
}

function renderedContent(message: UiMessage): string {
  const text = message.content + (message.streaming && message.content ? ' ▍' : '')
  return renderMarkdown(text)
}

watch(
  () =>
    props.messages
      .map(
        (item) =>
          `${item.id}:${item.content.length}:${item.streaming ? 1 : 0}:${item.status ?? ''}:${item.error ?? ''}`,
      )
      .join('|'),
  async () => {
    await nextTick()
    const el = scrollerRef.value
    if (el) {
      el.scrollTop = el.scrollHeight
    }
  },
)
</script>

<template>
  <div ref="scrollerRef" class="message-scroller">
    <div class="message-list">
      <div
        v-for="message in messages"
        :key="message.id"
        class="message-row"
        :class="`message-row--${message.role}`"
      >
        <template v-if="message.role === 'user'">
          <div class="user-bubble">{{ message.content }}</div>
        </template>
        <template v-else>
          <div class="assistant-avatar">
            <svg viewBox="0 0 24 24" width="18" height="18" fill="none" aria-hidden="true">
              <path
                d="M3.8 7.5A3.7 3.7 0 0 1 7.5 3.8h9a3.7 3.7 0 0 1 3.7 3.7v5.2a3.7 3.7 0 0 1-3.7 3.7h-4.9l-4.4 3.2c-.66.48-1.58.01-1.58-.81V7.5Z"
                fill="currentColor"
              />
              <circle cx="9.2" cy="9.4" r="1.05" fill="#4d6bfe" />
              <circle cx="13.3" cy="9.4" r="1.05" fill="#4d6bfe" />
            </svg>
          </div>
          <div class="assistant-body">
            <div
              v-if="message.content"
              class="assistant-content markdown-body"
              v-html="renderedContent(message)"
            ></div>
            <div v-if="message.streaming" class="assistant-status">
              <span class="status-dot"></span>
              <span>{{ message.status || '正在思考…' }}</span>
            </div>
            <div v-if="message.stopped && !message.content" class="assistant-note">已停止生成</div>
            <div v-if="message.stopped && message.content" class="assistant-note">已停止生成</div>
            <div v-if="message.error" class="assistant-error">{{ message.error }}</div>
            <div v-if="message.meta && metaItems(message.meta).length" class="assistant-meta">
              <span v-for="item in metaItems(message.meta)" :key="item" class="meta-chip">
                {{ item }}
              </span>
            </div>
          </div>
        </template>
      </div>
    </div>
  </div>
</template>

<style scoped>
.message-scroller {
  flex: 1;
  padding: 6px 24px 0;
  overflow-y: auto;
}

.message-list {
  display: flex;
  flex-direction: column;
  gap: 24px;
  width: min(100%, 820px);
  margin: 0 auto;
  padding-bottom: 14px;
}

.message-row {
  display: flex;
  gap: 12px;
}

.message-row--user {
  justify-content: flex-end;
}

.user-bubble {
  max-width: 78%;
  padding: 10px 16px;
  border-radius: 18px 18px 4px 18px;
  background: var(--wc-brand-soft);
  color: var(--wc-text);
  font-size: 15px;
  line-height: 1.65;
  white-space: pre-wrap;
  word-break: break-word;
}

.assistant-avatar {
  display: grid;
  flex: none;
  place-items: center;
  width: 32px;
  height: 32px;
  margin-top: 2px;
  border-radius: 10px;
  background: var(--wc-logo-gradient);
  color: #ffffff;
}

.assistant-body {
  flex: 1;
  min-width: 0;
  padding-top: 3px;
}

.assistant-status {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  margin-top: 6px;
  color: var(--wc-text-tertiary);
  font-size: 13px;
}

.status-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--wc-brand);
  animation: status-pulse 1.2s ease-in-out infinite;
}

@keyframes status-pulse {
  0%,
  100% {
    opacity: 0.35;
    transform: scale(0.85);
  }

  50% {
    opacity: 1;
    transform: scale(1.05);
  }
}

.assistant-note {
  margin-top: 6px;
  color: var(--wc-text-tertiary);
  font-size: 12px;
}

.assistant-error {
  margin-top: 8px;
  padding: 10px 12px;
  border-radius: 12px;
  background: var(--wc-danger-soft);
  color: var(--wc-danger-text);
  font-size: 13px;
  line-height: 1.6;
}

.assistant-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 12px;
}

.meta-chip {
  padding: 4px 10px;
  border-radius: 999px;
  background: var(--wc-chip-bg);
  color: var(--wc-chip-text);
  font-size: 12px;
}
</style>
