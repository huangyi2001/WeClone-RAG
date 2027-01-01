import { createRouter, createWebHistory } from 'vue-router'

import ChatPage from '@/pages/ChatPage.vue'
import { ensureSession } from '@/stores/auth'

const router = createRouter({
  history: createWebHistory(),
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
