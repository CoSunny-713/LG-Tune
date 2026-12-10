// 중계 서버와 연결하고 리모컨 버튼을 remote.press 로 보낸다.
// 서버 주소 고르는 순서:
//   ① 주소창 ?server=  (예: ?server=192.168.0.10:8787 → ws://192.168.0.10:8787/ws, 또는 전체 주소 ?server=wss://…/relay)
//   ② 빌드 환경변수 VITE_RELAY_URL  (Vercel: wss://d3gg6c84ek76tu.cloudfront.net/relay, AWS 중계 서버)
//   ③ 둘 다 없으면 ws://(페이지를 연 컴퓨터):8787/ws  (로컬 개발: pnpm dev 의 server/relay.mjs)
// 메시지 모양은 LG-Tune contracts/ws.py 의 RemotePress·UiReady 와 같게 맞춰 둠.

export type RemoteButton =
  | 'ok' | 'cancel' | 'back' | 'home' | 'ai' | 'input'
  | 'up' | 'down' | 'left' | 'right'
  | 'ch_up' | 'ch_down' | 'vol_up' | 'vol_down'

export type Status = 'connecting' | 'open' | 'closed'

/** 접속할 중계 서버 주소 (위 ①→②→③ 순서). */
export function serverUrl(): string {
  const fromQuery = new URLSearchParams(location.search).get('server')
  if (fromQuery) {
    if (/^wss?:\/\//.test(fromQuery)) return fromQuery
    // "호스트:포트" 만 주면 앞뒤를 채운다. https 페이지에서는 ws:// 가 막히므로 wss://
    return `${location.protocol === 'https:' ? 'wss' : 'ws'}://${fromQuery}/ws`
  }
  const fromEnv = import.meta.env.VITE_RELAY_URL
  if (fromEnv) return fromEnv
  return `ws://${location.hostname}:8787/ws`
}

// crypto.randomUUID 는 https·localhost 에서만 있다. 폰에서 http://노트북IP 로 열면 없어서 대신 만든다.
function newId(): string {
  if (typeof crypto.randomUUID === 'function') return crypto.randomUUID()
  return `${Date.now().toString(16)}-${Math.random().toString(16).slice(2)}`
}

function envelope(type: string, data: object): string {
  return JSON.stringify({ v: 1, type, ts: new Date().toISOString(), id: newId(), data })
}

/** 끊기면 2초 뒤 다시 붙는 연결. press(button) 으로 버튼을 보낸다. */
export function connect(onStatus: (s: Status) => void) {
  let ws: WebSocket | null = null
  let stopped = false
  let retry: ReturnType<typeof setTimeout> | undefined

  const open = () => {
    onStatus('connecting')
    try {
      ws = new WebSocket(serverUrl())
    } catch (err) {
      console.error('[remote] 중계 서버 접속 실패', err)
      onStatus('closed')
      if (!stopped) retry = setTimeout(open, 2000)
      return
    }
    ws.onopen = () => {
      onStatus('open')
      ws?.send(envelope('ui.ready', { screen: 'remote' }))
    }
    ws.onclose = () => {
      onStatus('closed')
      if (!stopped) retry = setTimeout(open, 2000)
    }
    // 서버가 보내는 clock.tick 등은 리모컨에서는 안 씀
  }
  open()

  return {
    press(button: RemoteButton): boolean {
      if (ws?.readyState !== WebSocket.OPEN) return false
      ws.send(envelope('remote.press', { button }))
      return true
    },
    close() {
      stopped = true
      clearTimeout(retry)
      ws?.close()
    },
  }
}
