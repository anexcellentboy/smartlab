import tailwindcss from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import { fileURLToPath, URL } from 'node:url'
import { defineConfig, loadEnv } from 'vite'

// 前端只通过环境变量拿到 API 地址，禁止任何硬编码 URL
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), '')
  const target = env.VITE_DEV_PROXY_TARGET || 'http://127.0.0.1:5000'
  return {
    plugins: [react(), tailwindcss()],
    resolve: {
      // 与 tsconfig.app.json 的 paths 对应：源码按 feature 分目录后用 `@/` 引用
      alias: { '@': fileURLToPath(new URL('./src', import.meta.url)) },
    },
    server: {
      host: '0.0.0.0',
      port: Number(env.VITE_DEV_PORT || 5173),
      proxy: {
        // 开发态走同源代理，登录 cookie 才能带上；生产用 VITE_API_BASE 跨域 + 显式 CORS
        '/api': { target, changeOrigin: true },
        '/socket.io': { target, changeOrigin: true, ws: true },
      },
    },
    build: { outDir: 'dist', sourcemap: false, chunkSizeWarningLimit: 1200 },
  }
})
