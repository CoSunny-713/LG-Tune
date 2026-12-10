// 중계 서버와 연결하고 리모컨 버튼을 remote.press 로, 말한 글자를 voice.text 로 보낸다. TV 의 대답은 voice.reply 로 받는다.
// 12/10: TV 가 'LG 버디로 내 폰에 보내기'로 보낸 글(buddy.note)을 받아 보여 주고 받았다고 알린다(buddy.ack).
//        폰에서 고른 사진은 buddy.photo 로 TV 의 '우리 집 동물 앨범'에 보낸다. (실제 LG 버디 연동 자리, 시연은 이 중계로)
// 서버 주소 고르는 순서:
//   ① 주소창 ?server=  (예: ?server=192.168.0.10:8787 → ws://192.168.0.10:8787/ws, 또는 전체 주소 ?server=wss://…/relay)
//   ② 빌드 환경변수 VITE_RELAY_URL  (Vercel: wss://d3gg6c84ek76tu.cloudfront.net/relay, AWS 중계 서버.
//      pnpm remote:pages 빌드 = .env.pages 의 우리 백엔드 중계 wss://…/api/zones/relay → 버튼 + 말하기, ?room= 으로 방)
//   ③ 둘 다 없으면 ws://(페이지를 연 컴퓨터):8787/ws  (로컬 개발: pnpm dev 의 server/relay.mjs)
//      https 로 열었으면(cloudflared 터널 등) wss://(같은 주소)/ws → vite 가 8787 로 넘김
// 메시지 모양은 LG-Tune contracts/ws.py 의 RemotePress·UiReady 와 같게 맞춰 둠.

export type RemoteButton =
  | 'ok' | 'cancel' | 'back' | 'home' | 'ai' | 'input'
  | 'up' | 'down' | 'left' | 'right'
  | 'ch_up' | 'ch_down' | 'vol_up' | 'vol_down'

export type Status = 'connecting' | 'open' | 'closed'

/** 접속할 중계 서버 주소 (위 ①→②→③ 순서). 우리 백엔드 중계(/api/zones/relay)면 ?room= 으로 방을 고름 (TV 화면과 같은 방). */
export function serverUrl(): string {
  const url = pickUrl()
  const room = new URLSearchParams(location.search).get('room')
  if (!url.includes('/api/zones/relay')) return url
  const u = new URL(url)
  u.searchParams.set('room', (room || u.searchParams.get('room') || 'demo').replace(/[^\w-]/g, '').slice(0, 32) || 'demo')
  u.searchParams.set('role', 'remote')
  return u.toString()
}

function pickUrl(): string {
  const fromQuery = new URLSearchParams(location.search).get('server')
  if (fromQuery) {
    if (/^wss?:\/\//.test(fromQuery)) return fromQuery
    // "호스트:포트" 만 주면 앞뒤를 채운다. https 페이지에서는 ws:// 가 막히므로 wss://
    return `${location.protocol === 'https:' ? 'wss' : 'ws'}://${fromQuery}/ws`
  }
  const fromEnv = import.meta.env.VITE_RELAY_URL
  if (fromEnv) return fromEnv
  // https(터널 등)로 열었으면 같은 주소의 /ws (vite 가 중계로 넘김). https 페이지에서 ws:// 는 막혀서
  if (location.protocol === 'https:') return `wss://${location.host}/ws`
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

/** TV 가 돌려주는 음성 대답 (voice.reply). status: do 실행 · confirm 되물음 · guide 안내 · retry 다시 · cancel 취소 */
export type VoiceReply = { heard: string; status: string; say: string }

/** TV 가 보낸 글 (buddy.note): 장보기 목록·나들이 계획·공연 일정 등 */
export type BuddyNote = { id: string; title: string; text: string; from?: string }

/** 끊기면 2초 뒤 다시 붙는 연결. press(button) 으로 버튼을, voice(text) 로 말한 글자를 보낸다. */
export function connect(
  onStatus: (s: Status) => void,
  onReply: (r: VoiceReply) => void = () => {},
  onNote: (n: BuddyNote) => void = () => {},
) {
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
    // TV 가 보낸 voice.reply 만 씀 (clock.tick 등은 리모컨에서는 안 씀)
    ws.onmessage = (e) => {
      try {
        const m = JSON.parse(e.data)
        if (m?.type === 'voice.reply' && m.data) onReply(m.data as VoiceReply)
        if (m?.type === 'buddy.note' && m.data && typeof m.data.text === 'string') {
          const n: BuddyNote = {
            id: String(m.data.id ?? m.id ?? Date.now()),
            title: String(m.data.title ?? 'TV에서 보낸 글').slice(0, 60),
            text: m.data.text.slice(0, 3000),
            from: m.data.from,
          }
          onNote(n)
          ws?.send(envelope('buddy.ack', { id: n.id })) // TV 화면에 "내 폰에 도착했어요"
        }
      } catch {
        // JSON 이 아니면 무시
      }
    }
  }
  open()

  return {
    press(button: RemoteButton): boolean {
      if (ws?.readyState !== WebSocket.OPEN) return false
      ws.send(envelope('remote.press', { button }))
      return true
    },
    /** 말한 글자 → TV. TV 가 음성 API 에 묻고 실행하고 대답을 소리로 읽는다. alts = 받아쓰기의 다른 후보 */
    voice(text: string, alts: string[] = []): boolean {
      if (ws?.readyState !== WebSocket.OPEN) return false
      ws.send(envelope('voice.text', { text, alts }))
      return true
    },
    /** 줄인 사진(data URL) → TV 의 '우리 집 동물 앨범' */
    photo(src: string, note = ''): boolean {
      if (ws?.readyState !== WebSocket.OPEN) return false
      ws.send(envelope('buddy.photo', { src, note, from: '가족' }))
      return true
    },
    close() {
      stopped = true
      clearTimeout(retry)
      ws?.close()
    },
  }
}
