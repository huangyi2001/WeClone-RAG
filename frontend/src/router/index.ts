import { createRouter, createWebHistory } from 'vue-router'

import { getAccessToken } from '@/lib/http'
import ChatPage from '@/pages/ChatPage.vue'
import LoginPage from '@/pages/LoginPage.vue'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    {
      path: '/login',
      name: 'login',
      component: LoginPage,
      meta: { guest: true },
    },
    {
      path: '/',
      name: 'chat',
      component: ChatPage,
      meta: { requiresAuth: true },
    },
    {
      path: '/:pathMatch(.*)*',
      redirect: '/',
    },
  ],
})

router.beforeEach((to) => {
  const hasToken = Boolean(getAccessToken())
  if (to.meta.requiresAuth && !hasToken) {
    return { name: 'login' }
  }
  if (to.meta.guest && hasToken) {
    return { name: 'chat' }
  }
  return true
})

export default router
