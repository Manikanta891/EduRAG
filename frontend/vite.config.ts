import { defineConfig, loadEnv } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), 'EDURAG_')
  const proxy = {
    '/api': {
      target: env.EDURAG_API_TARGET || 'http://127.0.0.1:8000',
      changeOrigin: false,
    },
  }

  return {
    plugins: [react(), tailwindcss()],
    server: { proxy },
    preview: { proxy },
  }
})
