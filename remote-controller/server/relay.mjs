// 중계 서버: 폰 리모컨 → TV 웹페이지로 버튼 신호를 그대로 전달한다. (본 레포 백엔드와 별개)
// 실행: pnpm relay  (기본 포트 8787, 바꾸려면 PORT=9000 pnpm relay)
// 접속하는 쪽은 먼저 {type:'ui.ready', data:{screen:'remote'|'tv'}} 를 보낸다.
// remote 가 보낸 remote.press 는 연결된 모든 tv 에 전달된다.
import { WebSocketServer } from 'ws'
import os from 'node:os'

const PORT = Number(process.env.PORT ?? 8787)
const wss = new WebSocketServer({ port: PORT, host: '0.0.0.0' })
const screens = new Map() // socket → 'remote' | 'tv'

function count(kind) {
  return [...screens.values()].filter((k) => k === kind).length
}

function status() {
  console.log(`[relay] 리모컨 ${count('remote')}개 · TV ${count('tv')}개 연결됨`)
}

wss.on('connection', (socket) => {
  screens.set(socket, 'unknown')

  socket.on('message', (raw) => {
    let msg
    try {
      msg = JSON.parse(raw.toString())
    } catch {
      return // JSON 이 아니면 무시
    }
    if (msg.type === 'ui.ready') {
      screens.set(socket, msg.data?.screen === 'remote' ? 'remote' : 'tv')
      status()
      return
    }
    if (msg.type === 'remote.press' && screens.get(socket) === 'remote') {
      const text = JSON.stringify(msg)
      for (const [target, kind] of screens) {
        if (kind === 'tv' && target.readyState === target.OPEN) target.send(text)
      }
      console.log(`[relay] ${msg.data?.button} → TV ${count('tv')}개`)
    }
  })

  socket.on('close', () => {
    screens.delete(socket)
    status()
  })
})

// 폰에서 접속할 주소를 알려 주기 (같은 와이파이의 IPv4)
const ips = Object.values(os.networkInterfaces())
  .flat()
  .filter((n) => n && n.family === 'IPv4' && !n.internal)
  .map((n) => n.address)
console.log(`[relay] ws://0.0.0.0:${PORT} 에서 대기 중`)
for (const ip of ips) console.log(`[relay] 폰 리모컨: http://${ip}:5174   TV 시험 화면: http://${ip}:5174/tv-demo.html`)
