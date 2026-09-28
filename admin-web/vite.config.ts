import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

export default defineConfig({
  plugins: [react()],
  server: {
    // Local API demo only: the browser stays on 127.0.0.1:4174 while Vite
    // forwards its same-origin /api requests to the loopback FastAPI process.
    proxy: {
      '/disease-preview/api': {
        target: 'http://127.0.0.1:8769',
        changeOrigin: false,
        rewrite: path => path.replace(/^\/disease-preview/, ''),
      },
      '/api/iot/admin': {
        target: 'http://127.0.0.1:8081',
        changeOrigin: false,
      },
    },
  },
  test: {
    environment: 'jsdom',
    setupFiles: './src/test/setup.ts',
    globals: true,
  },
})
