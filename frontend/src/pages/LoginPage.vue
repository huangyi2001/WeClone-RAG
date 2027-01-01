<script setup lang="ts">
import { ref } from 'vue'
import { useRouter } from 'vue-router'
import { MessagePlugin } from 'tdesign-vue-next'

import ThemeToggle from '@/components/ThemeToggle.vue'
import { ApiError } from '@/lib/http'
import { login } from '@/stores/auth'

const router = useRouter()
const loading = ref(false)

async function handleStart(): Promise<void> {
  if (loading.value) {
    return
  }
  loading.value = true
  try {
    await login()
    await router.replace({ name: 'chat' })
  } catch (error) {
    const message = error instanceof ApiError ? error.message : '登录失败，请稍后重试'
    MessagePlugin.error(message)
  } finally {
    loading.value = false
  }
}
</script>

<template>
  <div class="login-page">
    <div class="login-theme">
      <ThemeToggle />
    </div>
    <div class="login-glow login-glow--one"></div>
    <div class="login-glow login-glow--two"></div>
    <div class="login-card">
      <div class="brand">
        <div class="brand-mark">
          <svg viewBox="0 0 24 24" width="32" height="32" fill="none" aria-hidden="true">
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
        <h1 class="brand-title">WeClone-RAG</h1>
        <p class="brand-subtitle">免费测试中，一键开始与博主对话</p>
      </div>
      <button class="login-submit login-start" type="button" :disabled="loading" @click="handleStart">
        <span v-if="loading" class="login-spinner"></span>
        <span>{{ loading ? '正在进入…' : '立即开始使用' }}</span>
      </button>
      <p class="login-hint">自动为你创建匿名账号并绑定当前设备，下次打开无需重新登录</p>
    </div>
  </div>
</template>

<style scoped>
.login-page {
  position: relative;
  display: flex;
  align-items: center;
  justify-content: center;
  min-height: 100vh;
  padding: 24px;
  overflow: hidden;
  background: var(--wc-login-bg);
  transition: background-color 0.2s ease;
}

.login-theme {
  position: absolute;
  top: 20px;
  right: 20px;
  z-index: 2;
}

.login-glow {
  position: absolute;
  border-radius: 50%;
  filter: blur(90px);
  opacity: 0.55;
  pointer-events: none;
}

.login-glow--one {
  top: -140px;
  left: -80px;
  width: 420px;
  height: 420px;
  background: var(--wc-glow-1);
}

.login-glow--two {
  right: -100px;
  bottom: -160px;
  width: 380px;
  height: 380px;
  background: var(--wc-glow-2);
}

.login-card {
  position: relative;
  z-index: 1;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 32px;
  width: min(100%, 420px);
}

.brand {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 14px;
  text-align: center;
}

.brand-mark {
  display: grid;
  place-items: center;
  width: 68px;
  height: 68px;
  border-radius: 22px;
  background: var(--wc-logo-gradient);
  color: #ffffff;
  box-shadow: 0 18px 38px rgba(77, 107, 254, 0.34);
}

.brand-title {
  margin: 0;
  font-size: 34px;
  font-weight: 700;
  letter-spacing: -0.02em;
  color: var(--wc-text-strong);
}

.brand-subtitle {
  margin: 0;
  font-size: 16px;
  color: var(--wc-text-secondary);
}

.login-start {
  width: 100%;
}

.login-submit {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 10px;
  width: 100%;
  height: 54px;
  border: none;
  border-radius: 18px;
  background: var(--wc-brand);
  color: var(--wc-on-brand);
  font-size: 16px;
  font-weight: 600;
  cursor: pointer;
  box-shadow: 0 12px 26px rgba(77, 107, 254, 0.28);
  transition: background 0.2s ease, transform 0.12s ease, box-shadow 0.2s ease;
}

.login-submit:hover:not(:disabled) {
  background: var(--wc-brand-strong);
  box-shadow: 0 14px 30px rgba(77, 107, 254, 0.34);
}

.login-submit:active:not(:disabled) {
  transform: translateY(1px);
}

.login-submit:disabled {
  cursor: not-allowed;
  background: var(--wc-send-disabled-bg);
  color: var(--wc-text-tertiary);
  box-shadow: none;
}

.login-spinner {
  width: 16px;
  height: 16px;
  border: 2px solid rgba(255, 255, 255, 0.45);
  border-top-color: #ffffff;
  border-radius: 50%;
  animation: login-spin 0.8s linear infinite;
}

@keyframes login-spin {
  to {
    transform: rotate(360deg);
  }
}

.login-hint {
  margin: 0;
  font-size: 13px;
  color: var(--wc-text-tertiary);
}
</style>
