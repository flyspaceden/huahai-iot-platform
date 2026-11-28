import { defineConfig, searchForWorkspaceRoot } from 'vite'
import react from '@vitejs/plugin-react'

const localAdminTarget = process.env.VITE_ADMIN_LOCAL_API
if (localAdminTarget && !/^http:\/\/(127\.0\.0\.1|localhost):\d+$/.test(localAdminTarget)) throw new Error('VITE_ADMIN_LOCAL_API_MUST_BE_LOOPBACK')
const adminTarget = localAdminTarget ?? 'http://127.0.0.1:8081'

export default defineConfig({
  cacheDir: '.cache/vite',
  plugins: [react()],
  server: {
    // 病原图片在仓库根目录的数据包里（与后端共用），?url 导入需要显式放行该目录。
    fs: { allow: [searchForWorkspaceRoot(process.cwd()), '../src/huahai_iot_admin/data/pathogen_media'] },
    // Local API demo only: the browser stays on 127.0.0.1:4174 while Vite
    // forwards its same-origin /api requests to the loopback FastAPI process.
    proxy: {
      '/api/iot/farm': {
        target: localAdminTarget ?? (process.env.VITE_FARM_LOCAL_TEST === 'true' ? 'http://127.0.0.1:8941' : adminTarget),
        changeOrigin: false,
      },
      '/disease-preview/api': {
        target: 'http://127.0.0.1:8769',
        changeOrigin: false,
        rewrite: path => path.replace(/^\/disease-preview/, ''),
      },
      '/api/iot/admin': {
        target: adminTarget,
        changeOrigin: false,
      },
    },
  },
  test: {
    include: ['{src,tests}/**/*.{test,spec}.{ts,tsx,js,jsx}'],
    environment: 'jsdom',
    setupFiles: './src/test/setup.ts',
    globals: true,
  },
})
