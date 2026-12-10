// 받아쓰기: 브라우저 내장 SpeechRecognition (ko-KR). 키·서버 없음.
// 크롬·엣지·사파리에서 됨 (파이어폭스 X). 마이크는 https 나 localhost 주소에서만 켜진다.
// 소리는 브라우저 회사 서버에서 글자로 바뀐다. 나중에 서버 받아쓰기로 바꿀 땐 이 파일만 바꾸면 됨.

type Alt = { transcript: string }
type RecResult = ArrayLike<Alt> & { isFinal: boolean }
type RecEvent = { results: ArrayLike<RecResult> }
type Rec = {
  lang: string
  interimResults: boolean
  maxAlternatives: number
  continuous: boolean
  start(): void
  stop(): void
  abort(): void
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

/** 듣기 시작. 손을 떼면 stop() → 그때까지 들은 말을 onText(첫 후보, 다른 후보들), 아무것도 못 들었으면 onFail(까닭).
 *  12/10 사용자: 꾹 누르고 말하는데 혼자 풀림 → 폰 크롬 받아쓰기는 잠깐 쉬면 저절로 끝나서, 누르고 있는 동안은 다시 켜서 이어 듣고
 *  들은 조각을 모아 둠. 손을 뗄 때만 TV 로 보냄 (잠깐 멈췄다 말해도 됨). */
export function listen(onText: (text: string, alts: string[]) => void, onFail: (why: string) => void) {
  const R = recClass()
  if (!R) {
    onFail(cannotListen() ?? '')
    return { stop() {} }
  }
  let held = true // 손가락이 버튼 위에 있음
  let sent = false
  let r: Rec | null = null
  let cur = '' // 이번 받아쓰기에서 들은 말 (중간 결과 포함)
  let curAlts: string[] = []
  const said: string[] = [] // 앞선 받아쓰기들에서 들은 말
  let alts: string[] = []
  let restarts = 0
  let guard: ReturnType<typeof setTimeout> | undefined

  const finish = () => {
    if (sent) return
    sent = true
    clearTimeout(guard)
    const text = [...said, cur].join(' ').replace(/\s+/g, ' ').trim()
    if (text) onText(text, said.length ? [] : alts)
    else onFail(ERRORS['no-speech'])
  }
  const fail = (why: string) => {
    if (sent) return
    sent = true
    held = false
    clearTimeout(guard)
    onFail(why)
  }
  const keep = () => {
    if (cur) said.push(cur)
    if (said.length === 1) alts = curAlts
    cur = ''
    curAlts = []
  }
  const begin = () => {
    const x = new R()
    r = x
    x.lang = 'ko-KR'
    x.interimResults = true // 손을 일찍 떼도 그때까지 들은 말을 씀
    x.maxAlternatives = 3
    x.continuous = false // 폰 크롬은 true 면 같은 말이 겹쳐 오는 일이 있어 끊어 듣고 이어 붙임
    x.onresult = (e) => {
      let t = ''
      let a: string[] = []
      for (let i = 0; i < e.results.length; i++) {
        const res = e.results[i]
        t += res[0]?.transcript ?? ''
        if (res.isFinal) a = Array.from(res, (v) => v.transcript.trim()).slice(1).filter(Boolean)
      }
      cur = t.trim()
      curAlts = a
    }
    x.onerror = (e) => {
      if (e.error === 'aborted' || e.error === 'no-speech') return // 쉬는 동안 끝난 것 → onend 에서 다시 켬
      if (e.error === 'network' && held && restarts < 3) return // 잠깐 끊김 → 다시 켜 봄
      fail(ERRORS[e.error] ?? `받아쓰기 오류: ${e.error}`)
    }
    x.onend = () => {
      if (r !== x) return
      keep()
      if (held && !sent && restarts++ < 20) {
        try {
          begin()
          return
        } catch {
          // 다시 못 켜면 들은 데까지 보냄
        }
      }
      finish()
    }
    x.start()
  }
  try {
    begin()
  } catch (err) {
    fail(`받아쓰기를 시작하지 못했어요: ${(err as Error).message}`)
  }
  return {
    stop: () => {
      if (!held) return
      held = false
      try {
        r?.stop() // 마지막 말을 마저 받아쓴 뒤 onend → finish
      } catch {
        finish()
      }
      guard = setTimeout(() => {
        keep()
        finish()
      }, 1500) // onend 가 안 오는 브라우저 대비
    },
  }
}
