import { createRouter, createWebHistory } from 'vue-router'

import ChatPage from '@/pages/ChatPage.vue'
import { ensureSession } from '@/stores/auth'

function resolveHistoryBase(): string {
  const base = import.meta.env.BASE_URL
  if (base.startsWith('/')) {
    return base
  }
  try {
    return new URL(base, window.location.href).pathname
  } catch {
    return '/'
  }
}

const router = createRouter({
  history: createWebHistory(resolveHistoryBase()),
  routes: [
    {
      path: '/',
      name: 'chat',
      component: ChatPage,
    },
    {
      path: '/:pathMatch(.*)*',
      redirect: '/',
    },
  ],
})

router.beforeEach(async () => {
  try {
    await ensureSession()
  } catch {
    // 自动登录失败时仍放行，由聊天页展示错误状态并允许重试
  }
  return true
})

export default router
