import { reactive } from 'vue'

import {
  clearTokens,
  fetchMe,
  getAccessToken,
  getRefreshToken,
  loginWithDevice,
  logoutRequest,
  setTokens,
} from '@/lib/http'
import { getDeviceId } from '@/lib/device'
import type { UserInfo } from '@/types/chat'

export const authState = reactive<{
  accessToken: string | null
  user: UserInfo | null
}>({
  accessToken: getAccessToken(),
  user: null,
})

export async function login(): Promise<void> {
  const tokens = await loginWithDevice(getDeviceId())
  setTokens(tokens.access_token, tokens.refresh_token)
  authState.accessToken = tokens.access_token
  authState.user = await fetchMe()
}

export async function restoreUser(): Promise<UserInfo | null> {
  if (!authState.accessToken) {
    authState.accessToken = getAccessToken()
  }
  if (!getAccessToken()) {
    authState.user = null
    return null
  }
  try {
    authState.user = await fetchMe()
    authState.accessToken = getAccessToken()
    return authState.user
  } catch {
    authState.user = null
    return null
  }
}

export async function logout(): Promise<void> {
  const refresh = getRefreshToken()
  if (refresh) {
    try {
      await logoutRequest(refresh)
    } catch {
      // 登出接口失败不影响本地清理
    }
  }
  clearTokens()
  authState.accessToken = null
  authState.user = null
}
