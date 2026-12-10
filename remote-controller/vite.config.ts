import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

// 폰에서 접속해야 하니 같은 와이파이의 다른 기기에도 열어 둔다 (host: true). TV 화면(5173)과 안 겹치게 5174.
export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    host: true,
    port: 5174,
    // 폰 마이크는 https 에서만 켜진다 → cloudflared 터널(https://….trycloudflare.com)로 열 수 있게 허용하고,
    // 같은 주소의 /ws 를 중계 서버(8787)로 넘겨 https 페이지에서도 wss 로 붙게 한다
    allowedHosts: ['.trycloudflare.com'],
    proxy: { '/ws': { target: 'ws://localhost:8787', ws: true } },
  },
})
