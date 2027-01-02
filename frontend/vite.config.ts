import { fileURLToPath, URL } from 'node:url'

import vue from '@vitejs/plugin-vue'
import { defineConfig, loadEnv } from 'vite'

const ROOT_DIR = fileURLToPath(new URL('.', import.meta.url))

function normalizeBasePath(value: string | undefined): string {
  const path = (value ?? '').trim()
  if (!path) {
    return '/'
  }
  if (path === '.' || path === './') {
    return './'
  }
  if (path.startsWith('./')) {
    const relative = path.replace(/^\.\/+|\/+$/g, '')
    return relative ? `./${relative}/` : './'
  }
  const absolute = path.replace(/^\/+|\/+$/g, '')
  return absolute ? `/${absolute}/` : '/'
}

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, ROOT_DIR, '')
  const base = normalizeBasePath(process.env.VITE_BASE_PATH || env.VITE_BASE_PATH)
  const proxyTarget =
    process.env.VITE_PROXY_TARGET || env.VITE_PROXY_TARGET || 'http://127.0.0.1:8000'
  const hasAbsoluteBase = base.startsWith('/') && base !== '/'
  const apiPrefix = hasAbsoluteBase ? `${base}api` : '/api'
  return {
    base,
    plugins: [vue()],
    resolve: {
      alias: {
        '@': fileURLToPath(new URL('./src', import.meta.url)),
      },
    },
    server: {
      port: 5173,
      proxy: {
        [apiPrefix]: {
          target: proxyTarget,
          changeOrigin: true,
          ...(hasAbsoluteBase
            ? { rewrite: (path: string) => `/api${path.slice(apiPrefix.length)}` }
            : {}),
        },
      },
    },
  }
})
