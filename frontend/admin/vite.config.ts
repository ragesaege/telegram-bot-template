import { defineConfig, type Plugin } from 'vite'
import react from '@vitejs/plugin-react'
import tailwind from '@tailwindcss/vite'
import { fileURLToPath, URL } from 'node:url'

// На сервере адрес /pay раздаёт nginx, в разработке — мы
const payPage: Plugin = {
  name: 'pay-page',
  configureServer(server) {
    server.middlewares.use((req, _res, next) => {
      if (/^\/pay(\/\d+)?\/?$/.test(req.url ?? '')) req.url = '/pay.html'
      next()
    })
  },
}

export default defineConfig({
  plugins: [react(), tailwind(), payPage],
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url)),
    },
  },
  // Пустой postcss задан намеренно. Tailwind v4 работает плагином Vite и
  // postcss не использует, но без явного значения Vite ищет конфиг вверх
  // по дереву каталогов и подхватывает чужой — например, лежащий в
  // домашней папке разработчика. Сборка при этом падает на машине, где он
  // есть, и проходит там, где его нет.
  css: { postcss: {} },
  server: { port: 5173, host: true },
  build: {
    outDir: 'dist',
    sourcemap: false,
    rolldownOptions: {
      input: ['index.html', 'pay.html'].map((name) =>
        fileURLToPath(new URL(name, import.meta.url)),
      ),
    },
  },
})
