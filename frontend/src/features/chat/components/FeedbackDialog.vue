<script setup lang="ts">
import { ref, watch } from 'vue'
import { MessagePlugin } from 'tdesign-vue-next'

import { ApiError, createFeedback, fetchFeedbacks } from '@/lib/http'
import type { FeedbackItem } from '@/types/chat'

const PAGE_SIZE = 10
const MAX_LENGTH = 500

const props = defineProps<{
  visible: boolean
}>()

const emit = defineEmits<{
  'update:visible': [value: boolean]
}>()

const items = ref<FeedbackItem[]>([])
const draft = ref('')
const loading = ref(false)
const loadingMore = ref(false)
const submitting = ref(false)
const hasMore = ref(false)
const errorText = ref('')
const listRef = ref<HTMLElement | null>(null)

function errorMessage(error: unknown, fallback: string): string {
  if (error instanceof ApiError) {
    return error.message
  }
  if (error instanceof Error && error.message) {
    return error.message
  }
  return fallback
}

function timeLabel(value: string): string {
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) {
    return ''
  }
  const hour = String(date.getHours()).padStart(2, '0')
  const minute = String(date.getMinutes()).padStart(2, '0')
  return `${hour}:${minute}`
}

async function loadPage(reset: boolean): Promise<void> {
  if (reset) {
    if (loading.value) {
      return
    }
    loading.value = true
    items.value = []
    hasMore.value = false
  } else {
    if (loading.value || loadingMore.value || !hasMore.value) {
      return
    }
    loadingMore.value = true
  }
  errorText.value = ''
  const offset = reset ? 0 : items.value.length
  try {
    const page = await fetchFeedbacks(offset, PAGE_SIZE)
    if (reset) {
      items.value = page.items
      hasMore.value = page.has_more
      if (listRef.value) {
        listRef.value.scrollTop = 0
      }
    } else {
      const known = new Set(items.value.map((item) => item.id))
      items.value = [...items.value, ...page.items.filter((item) => !known.has(item.id))]
      hasMore.value = page.has_more
    }
  } catch (error) {
    errorText.value = errorMessage(error, '加载意见反馈失败')
    if (!reset) {
      MessagePlugin.error(errorText.value)
    }
  } finally {
    loading.value = false
    loadingMore.value = false
  }
}

function handleScroll(event: Event): void {
  const target = event.target as HTMLElement
  if (target.scrollTop + target.clientHeight >= target.scrollHeight - 48) {
    void loadPage(false)
  }
}

async function submit(): Promise<void> {
  const content = draft.value.trim()
  if (!content || submitting.value) {
    return
  }
  if (content.length > MAX_LENGTH) {
    MessagePlugin.warning(`反馈内容不能超过 ${MAX_LENGTH} 字`)
    return
  }
  submitting.value = true
  try {
    const item = await createFeedback(content)
    items.value = [item, ...items.value.filter((row) => row.id !== item.id)]
    draft.value = ''
    MessagePlugin.success('感谢你的反馈')
  } catch (error) {
    MessagePlugin.error(errorMessage(error, '提交反馈失败，请稍后重试'))
  } finally {
    submitting.value = false
  }
}

function handleVisibleChange(value: boolean): void {
  emit('update:visible', value)
}

watch(
  () => props.visible,
  (value) => {
    if (value) {
      draft.value = ''
      void loadPage(true)
    }
  },
)
</script>

<template>
  <t-dialog
    :visible="visible"
    header="意见反馈"
    :footer="false"
    width="560px"
    :close-on-overlay-click="true"
    @update:visible="handleVisibleChange"
  >
    <div class="feedback-body">
      <div class="feedback-compose">
        <textarea
          v-model="draft"
          class="feedback-input"
          rows="3"
          :maxlength="MAX_LENGTH"
          placeholder="告诉我们你的建议或遇到的问题…"
          @keydown.ctrl.enter.prevent="submit"
          @keydown.meta.enter.prevent="submit"
        ></textarea>
        <div class="feedback-compose-foot">
          <span class="feedback-count">{{ draft.length }}/{{ MAX_LENGTH }}</span>
          <t-button
            theme="primary"
            size="small"
            :loading="submitting"
            :disabled="!draft.trim()"
            @click="submit"
          >
            提交反馈
          </t-button>
        </div>
      </div>

      <div class="feedback-list-title">今日反馈</div>
      <div ref="listRef" class="feedback-list" @scroll="handleScroll">
        <div v-if="loading" class="feedback-empty">正在加载…</div>
        <template v-else>
          <div v-if="!items.length" class="feedback-empty">
            {{ errorText || '今天还没有反馈，来提第一条吧' }}
          </div>
          <div v-for="item in items" :key="item.id" class="feedback-item">
            <div class="feedback-item-content">{{ item.content }}</div>
            <div class="feedback-item-time">{{ timeLabel(item.created_at) }}</div>
          </div>
          <button
            v-if="items.length"
            type="button"
            class="feedback-more"
            :disabled="!hasMore || loadingMore"
            @click="loadPage(false)"
          >
            <template v-if="loadingMore">正在加载…</template>
            <template v-else-if="hasMore">继续下拉加载更多</template>
            <template v-else>没有更多了</template>
          </button>
        </template>
      </div>
    </div>
  </t-dialog>
</template>

<style scoped>
.feedback-body {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.feedback-compose {
  border: 1px solid var(--wc-composer-border);
  border-radius: 14px;
  background: var(--wc-surface);
  transition: border-color 0.15s ease, box-shadow 0.15s ease;
}

.feedback-compose:focus-within {
  border-color: var(--wc-brand-border-strong);
  box-shadow: 0 6px 20px rgba(77, 107, 254, 0.12);
}

.feedback-input {
  display: block;
  width: 100%;
  min-height: 84px;
  padding: 12px 14px 4px;
  border: none;
  outline: none;
  background: transparent;
  color: var(--wc-text);
  font-size: 14px;
  line-height: 1.6;
  resize: none;
}

.feedback-input::placeholder {
  color: var(--wc-placeholder);
}

.feedback-compose-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 4px 10px 10px 14px;
}

.feedback-count {
  color: var(--wc-text-tertiary);
  font-size: 12px;
}

.feedback-list-title {
  margin-top: 4px;
  color: var(--wc-text-secondary);
  font-size: 13px;
  font-weight: 600;
}

.feedback-list {
  max-height: 320px;
  min-height: 140px;
  overflow-y: auto;
  border: 1px solid var(--wc-border);
  border-radius: 14px;
  background: var(--wc-surface-muted);
}

.feedback-empty {
  padding: 40px 16px;
  color: var(--wc-text-tertiary);
  font-size: 13px;
  text-align: center;
}

.feedback-item {
  padding: 12px 14px;
  border-bottom: 1px solid var(--wc-border);
}

.feedback-item:last-of-type {
  border-bottom: none;
}

.feedback-item-content {
  color: var(--wc-text);
  font-size: 14px;
  line-height: 1.65;
  white-space: pre-wrap;
  word-break: break-word;
}

.feedback-item-time {
  margin-top: 6px;
  color: var(--wc-text-tertiary);
  font-size: 12px;
}

.feedback-more {
  display: block;
  width: 100%;
  padding: 10px 0;
  border: none;
  background: transparent;
  color: var(--wc-text-tertiary);
  font-size: 12px;
  cursor: pointer;
}

.feedback-more:not(:disabled):hover {
  color: var(--wc-brand);
}

.feedback-more:disabled {
  cursor: default;
}
</style>
