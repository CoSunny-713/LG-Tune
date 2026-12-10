import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

// 폰에서 접속해야 하니 같은 와이파이의 다른 기기에도 열어 둔다 (host: true). TV 화면(5173)과 안 겹치게 5174.
export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: { host: true, port: 5174 },
})
