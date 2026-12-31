import { defineConfig, loadEnv } from 'vite'
import react from '@vitejs/plugin-react'

// https://vite.dev/config/
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), '')

  // In production builds, VITE_API_BASE_URL must point to the deployed API.
  // In local dev, the proxy below forwards /api and /ws to localhost:8000.
  const apiBase = env.VITE_API_BASE_URL || 'http://localhost:8000'
  const wsBase  = apiBase.replace(/^http/, 'ws')

  return {
    plugins: [react()],
    server: {
      proxy: {
        '/api': {
          target: apiBase,
          changeOrigin: true,
        },
        '/ws': {
          target: wsBase,
          ws: true,
        },
      },
    },
  }
})
