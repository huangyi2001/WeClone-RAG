<script setup lang="ts">
import { computed, nextTick, ref } from 'vue'
import { MessagePlugin } from 'tdesign-vue-next'

const props = defineProps<{
  accounts: string[]
  streaming: boolean
  accountLocked?: boolean
  disabled?: boolean
  placeholder?: string
}>()

const emit = defineEmits<{
  send: [text: string]
  stop: []
}>()

const account = defineModel<string>('account', { default: '' })
const text = ref('')
const textareaRef = ref<HTMLTextAreaElement | null>(null)
const composing = ref(false)

const options = computed(() => props.accounts.map((name) => ({ label: name, value: name })))

function autoResize(): void {
  const el = textareaRef.value
  if (!el) {
    return
  }
  el.style.height = 'auto'
  el.style.height = `${Math.min(el.scrollHeight, 200)}px`
}

function submit(): void {
  if (props.streaming || props.disabled) {
    return
  }
  const content = text.value.trim()
  if (!content) {
    return
  }
  if (!account.value.trim()) {
    MessagePlugin.warning('请先选择或输入要对话的公众号')
    return
  }
  emit('send', content)
  text.value = ''
  void nextTick(autoResize)
}

function handleKeydown(event: KeyboardEvent): void {
  if (event.key !== 'Enter' || event.shiftKey) {
    return
  }
  if (composing.value || event.isComposing) {
    return
  }
  event.preventDefault()
  submit()
}

function handleStop(): void {
  emit('stop')
}
</script>

<template>
  <div class="composer">
    <textarea
      ref="textareaRef"
      v-model="text"
      class="composer-input"
      rows="1"
      :placeholder="placeholder || '给博主发消息…'"
      :disabled="disabled"
      @input="autoResize"
      @keydown="handleKeydown"
      @compositionstart="composing = true"
      @compositionend="composing = false"
    ></textarea>
    <div class="composer-toolbar">
      <div class="composer-account">
        <span class="composer-account-label">对话博主</span>
        <t-select
          v-if="!accountLocked"
          v-model="account"
          class="composer-account-select"
          :options="options"
          filterable
          creatable
          :placeholder="accounts.length ? '选择或输入公众号' : '输入公众号名称'"
          :clearable="false"
          size="small"
        />
        <span v-else class="composer-account-locked">{{ account || '未选择公众号' }}</span>
      </div>
      <div class="composer-actions">
        <button
          v-if="streaming"
          type="button"
          class="composer-stop"
          aria-label="停止生成"
          title="停止生成"
          @click="handleStop"
        >
          <span class="stop-square"></span>
        </button>
        <button
          v-else
          type="button"
          class="composer-send"
          aria-label="发送"
          title="发送（Enter）"
          :disabled="disabled || !text.trim()"
          @click="submit"
        >
          <svg viewBox="0 0 24 24" width="17" height="17" fill="none" aria-hidden="true">
            <path
              d="M12 19V5M12 5l-6 6M12 5l6 6"
              stroke="currentColor"
              stroke-width="2.2"
              stroke-linecap="round"
              stroke-linejoin="round"
            />
          </svg>
        </button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.composer {
  width: 100%;
  padding: 14px 14px 10px 18px;
  border: 1px solid var(--wc-composer-border);
  border-radius: 24px;
  background: var(--wc-surface);
  box-shadow: var(--wc-shadow-composer);
  transition: border-color 0.2s ease, box-shadow 0.2s ease;
}

.composer:focus-within {
  border-color: var(--wc-brand-border-strong);
  box-shadow: var(--wc-shadow-composer-focus);
}

.composer-input {
  display: block;
  width: 100%;
  max-height: 200px;
  padding: 0;
  border: none;
  outline: none;
  background: transparent;
  color: var(--wc-text);
  font-size: 15px;
  line-height: 1.65;
  resize: none;
}

.composer-input::placeholder {
  color: var(--wc-placeholder);
}

.composer-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-top: 10px;
}

.composer-account {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.composer-account-label {
  flex: none;
  font-size: 12px;
  color: var(--wc-text-tertiary);
  white-space: nowrap;
}

.composer-account-select {
  width: 200px;
}

.composer-account-select :deep(.t-input) {
  height: 30px;
  min-height: 30px;
  padding: 0 12px;
  border-color: transparent;
  border-radius: 999px;
  background: var(--wc-composer-input-bg);
  color: var(--wc-text);
  font-size: 13px;
}

.composer-account-select :deep(.t-input:hover),
.composer-account-select :deep(.t-input.t-is-focused) {
  border-color: var(--wc-brand-border-strong);
  background: var(--wc-brand-soft);
}

.composer-account-locked {
  overflow: hidden;
  max-width: 200px;
  padding: 4px 12px;
  border-radius: 999px;
  background: var(--wc-brand-soft);
  color: var(--wc-brand);
  font-size: 13px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.composer-actions {
  display: flex;
  flex: none;
  align-items: center;
  gap: 8px;
}

.composer-send,
.composer-stop {
  display: grid;
  place-items: center;
  width: 34px;
  height: 34px;
  border: none;
  border-radius: 50%;
  cursor: pointer;
  transition: background 0.2s ease, transform 0.12s ease, opacity 0.2s ease;
}

.composer-send {
  background: var(--wc-brand);
  color: var(--wc-on-brand);
  box-shadow: 0 6px 16px rgba(77, 107, 254, 0.3);
}

.composer-send:hover:not(:disabled) {
  background: var(--wc-brand-strong);
}

.composer-send:active:not(:disabled) {
  transform: scale(0.94);
}

.composer-send:disabled {
  cursor: not-allowed;
  background: var(--wc-send-disabled-bg);
  box-shadow: none;
}

.composer-stop {
  background: var(--wc-stop-bg);
}

.composer-stop:hover {
  background: var(--wc-stop-hover);
}

.stop-square {
  display: block;
  width: 10px;
  height: 10px;
  border-radius: 2px;
  background: var(--wc-stop-fg);
}
</style>
