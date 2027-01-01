import { createApp } from 'vue'
import TDesign from 'tdesign-vue-next'
import 'tdesign-vue-next/es/style/index.css'

import App from './App.vue'
import router from './router'
import { initTheme } from './stores/theme'
import './styles/main.css'

initTheme()

let reloading = false
window.addEventListener('auth:expired', () => {
  if (reloading) {
    return
  }
  reloading = true
  window.location.reload()
})

createApp(App).use(router).use(TDesign).mount('#app')
