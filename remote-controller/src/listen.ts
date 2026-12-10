// 받아쓰기: 브라우저 내장 SpeechRecognition (ko-KR). 키·서버 없음.
// 크롬·엣지·사파리에서 됨 (파이어폭스 X). 마이크는 https 나 localhost 주소에서만 켜진다.
// 소리는 브라우저 회사 서버에서 글자로 바뀐다. 나중에 서버 받아쓰기로 바꿀 땐 이 파일만 바꾸면 됨.

type Alt = { transcript: string }
type RecEvent = { results: ArrayLike<ArrayLike<Alt>> }
type Rec = {
  lang: string
  interimResults: boolean
  maxAlternatives: number
  continuous: boolean
  start(): void
  stop(): void
  onresult: ((e: RecEvent) => void) | null
  onerror: ((e: { error: string }) => void) | null
  onend: (() => void) | null
}

const ERRORS: Record<string, string> = {
  'not-allowed': '마이크를 쓸 수 없어요. 마이크를 허용하고, https 주소나 이 컴퓨터(localhost)에서 열어 주세요.',
  'service-not-allowed': '마이크를 쓸 수 없어요. 마이크를 허용하고, https 주소나 이 컴퓨터(localhost)에서 열어 주세요.',
  'no-speech': '말씀을 못 들었어요. 버튼을 누른 채로 말씀해 주세요.',
  'audio-capture': '마이크를 찾지 못했어요.',
  network: '받아쓰기 서버에 닿지 못했어요. 인터넷을 확인해 주세요.',
}

function recClass(): (new () => Rec) | null {
  const w = window as unknown as { SpeechRecognition?: new () => Rec; webkitSpeechRecognition?: new () => Rec }
  return w.SpeechRecognition ?? w.webkitSpeechRecognition ?? null
}

/** 받아쓰기를 못 쓰면 그 까닭, 쓸 수 있으면 null */
export function cannotListen(): string | null {
  if (!recClass()) return '이 브라우저는 받아쓰기가 안 돼요. 크롬이나 사파리로 열어 주세요.'
  if (!window.isSecureContext) return '마이크는 https 주소나 이 컴퓨터(localhost)에서만 켜져요.'
  return null
}

/** 듣기 시작. 손을 떼면 stop(). 들은 말은 onText(첫 후보, 다른 후보들), 못 들었으면 onFail(까닭) */
export function listen(onText: (text: string, alts: string[]) => void, onFail: (why: string) => void) {
  const R = recClass()
  if (!R) {
    onFail(cannotListen() ?? '')
    return { stop() {} }
  }
  const r = new R()
  r.lang = 'ko-KR'
  r.interimResults = false
  r.maxAlternatives = 3
  r.continuous = false
  let done = false
  r.onresult = (e) => {
    const alts = Array.from(e.results[0] ?? [], (a) => a.transcript.trim()).filter(Boolean)
    if (!alts.length || done) return
    done = true
    onText(alts[0], alts.slice(1))
  }
  r.onerror = (e) => {
    if (done || e.error === 'aborted') return
    done = true
    onFail(ERRORS[e.error] ?? `받아쓰기 오류: ${e.error}`)
  }
  r.onend = () => {
    if (!done) onFail(ERRORS['no-speech'])
    done = true
  }
  try {
    r.start()
  } catch (err) {
    done = true
    onFail(`받아쓰기를 시작하지 못했어요: ${(err as Error).message}`)
  }
  return { stop: () => r.stop() }
}
