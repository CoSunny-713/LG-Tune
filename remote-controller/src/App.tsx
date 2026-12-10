// 폰 리모컨 화면 (디자인: 텔레비:ZONE 리모컨 시안).
// 버튼을 누르면 중계 서버로 remote.press 를 보낸다. 방향키·음량·채널은 꾹 누르면 반복.
import { useEffect, useRef, useState } from 'react'
import { connect, type RemoteButton, type Status, type VoiceReply } from './connection'
import { cannotListen, listen } from './listen'
import { MicIcon, MinusIcon, PlusIcon, Triangle } from './icons'

// 머리 로고·이름. 로고 파일은 public/logo_lg.svg 에 넣기 (없으면 글자만 보임)
const LOGO_SRC = '/logo_lg.svg'
const BRAND_NAME = '텔레비:ZONE'

const REPEAT_DELAY_MS = 400 // 꾹 누르면 이만큼 뒤부터
const REPEAT_EVERY_MS = 150 // 이 간격으로 반복
const REPEATABLE: RemoteButton[] = ['up', 'down', 'left', 'right', 'vol_up', 'vol_down', 'ch_up', 'ch_down']

// 여러 번 쓰는 버튼 모양
const QUAD = 'grid place-items-center bg-panel transition-colors duration-100 active:bg-chip-press [&>svg]:-rotate-45' // 돌린 칸 안에서 화살표는 똑바로
const PILL = 'h-14.5 min-w-19.5 rounded-full bg-chip px-5 text-[15px] font-semibold active:bg-chip-press'
const ROCKER = 'flex flex-col items-center gap-1 rounded-2xl bg-chip px-3.5 pt-5.5 pb-3.5'
const PAIR_BTN = 'grid h-13 w-16 place-items-center rounded-xl active:bg-chip-press'
const CONN_COLOR: Record<Status, string> = { connecting: 'bg-conn-wait', open: 'bg-conn-open', closed: 'bg-conn-closed' }

export default function App() {
  const [status, setStatus] = useState<Status>('connecting')
  const [talking, setTalking] = useState(false)
  const [heard, setHeard] = useState('') // 들은 말
  const [answer, setAnswer] = useState('') // TV 의 대답 (TV 가 소리로도 읽음)
  const conn = useRef<ReturnType<typeof connect> | null>(null)
  const mic = useRef<{ stop(): void } | null>(null)
  // 받아쓰기를 못 쓰는 곳(폰에서 http 주소 등)이거나 주소에 ?typing 이 있으면 글자로 보내는 칸을 보여 줌 (시험용)
  const [noMic] = useState(cannotListen)
  const typing = noMic !== null || new URLSearchParams(location.search).has('typing')
  const timers = useRef<{ delay?: ReturnType<typeof setTimeout>; every?: ReturnType<typeof setInterval> }>({})

  useEffect(() => {
    conn.current = connect(setStatus, (r: VoiceReply) => {
      setHeard(r.heard)
      setAnswer(r.say)
    })
    return () => conn.current?.close()
  }, [])

  const send = (b: RemoteButton) => {
    if (conn.current?.press(b)) navigator.vibrate?.(12)
  }

  const stopRepeat = () => {
    clearTimeout(timers.current.delay)
    clearInterval(timers.current.every)
  }

  // 버튼 공통: 누르는 순간 한 번 보내고, 반복 버튼이면 꾹 누르는 동안 계속
  const press = (b: RemoteButton) => ({
    onPointerDown: (e: React.PointerEvent) => {
      e.preventDefault()
      send(b)
      if (REPEATABLE.includes(b)) {
        stopRepeat()
        timers.current.delay = setTimeout(() => {
          timers.current.every = setInterval(() => send(b), REPEAT_EVERY_MS)
        }, REPEAT_DELAY_MS)
      }
    },
    onPointerUp: stopRepeat,
    onPointerLeave: stopRepeat,
    onPointerCancel: stopRepeat,
  })

  // 말한 글자 → 중계 → TV. TV 가 음성 API 에 묻고, 실행하고, 대답을 소리로 읽고, voice.reply 로 돌려줌
  const sendVoice = (text: string, alts: string[] = []) => {
    setHeard(text)
    setAnswer(conn.current?.voice(text, alts) ? 'TV에 전하는 중…' : 'TV와 연결되지 않았어요.')
  }

  // 말하기: 누르고 있는 동안 듣고, 떼면 들은 말을 TV 로
  const stopTalk = () => {
    setTalking(false)
    mic.current?.stop()
    mic.current = null
  }
  const talk = {
    onPointerDown: (e: React.PointerEvent) => {
      e.preventDefault()
      navigator.vibrate?.(20)
      if (noMic) {
        setAnswer(noMic)
        return
      }
      setTalking(true)
      setHeard('')
      setAnswer('')
      mic.current = listen(sendVoice, (why) => {
        setTalking(false)
        setAnswer(why)
      })
    },
    onPointerUp: stopTalk,
    onPointerLeave: () => {
      if (talking) stopTalk()
    },
    onPointerCancel: stopTalk,
  }

  return (
    <main
      className="mx-auto flex h-dvh max-w-[430px] flex-col gap-[clamp(8px,2.4dvh,22px)] overflow-hidden px-5 pt-[calc(env(safe-area-inset-top)+clamp(8px,2dvh,16px))] pb-[calc(env(safe-area-inset-bottom)+clamp(10px,2.8dvh,24px))] [&>*]:shrink-0"
      onContextMenu={(e) => e.preventDefault()}
    >
      {/* 머리: 로고 + 이름 + 연결 점 */}
      <header className="flex items-center gap-1.5 border-b-[1.5px] border-line pb-3.5">
        <img className="h-5.5" src={LOGO_SRC} alt="" onError={(e) => (e.currentTarget.style.display = 'none')} />
        <span className="text-[18px] font-bold tracking-[-0.3px]">{BRAND_NAME}</span>
        <span
          className={`ml-auto size-2 rounded-full ${CONN_COLOR[status]}`}
          title={status === 'open' ? 'TV와 연결됨' : '연결 안 됨'}
        />
      </header>

      {/* 눌러서 말하기 */}
      <button
        className={`flex h-[clamp(96px,16dvh,128px)] flex-col items-center justify-center gap-1 rounded-[20px] px-4 transition-[background-color,scale] duration-[120ms] active:scale-[0.98] active:bg-accent-press ${
          talking ? 'scale-[0.98] bg-accent-press' : 'bg-accent'
        }`}
        {...talk}
      >
        <MicIcon />
        <strong className="mt-1 text-[17px] font-bold">{talking ? '듣고 있어요…' : '눌러서 말하기'}</strong>
        {/* 들은 말 · TV 대답 (TV 는 대답을 소리로도 읽음). 버튼 안에 둬서 화면 높이가 안 바뀜 */}
        <small className="line-clamp-2 text-center text-[13px] leading-snug text-sub" aria-live="polite">
          {heard || answer ? (
            <>
              {heard && `“${heard}” `}
              {answer && <b className="font-semibold text-white">{answer}</b>}
            </>
          ) : (
            '“요리 틀어줘”'
          )}
        </small>
      </button>
      {typing && (
        <form
          className="flex gap-2"
          onSubmit={(e) => {
            e.preventDefault()
            const input = e.currentTarget.elements.namedItem('say') as HTMLInputElement
            if (input.value.trim()) sendVoice(input.value.trim())
            input.value = ''
          }}
        >
          <input
            name="say"
            className="min-w-0 flex-1 rounded-xl bg-chip px-3 py-2.5 text-[15px]"
            placeholder="글자로 말하기 (시험용)"
          />
          <button className="rounded-xl bg-chip px-4 text-[15px] font-semibold active:bg-chip-press">보내기</button>
        </form>
      )}

      {/* 방향키: 원 안에 45° 돌린 2×2 칸 → 위·오른쪽·왼쪽·아래 네 조각 */}
      {/* 남는 높이를 다 쓰고, 방향키 원은 그 칸의 가로·세로 중 작은 쪽에 맞춤 (어느 폰이든 스크롤 없이 한 화면) */}
      <div className="flex min-h-0 flex-1 items-center justify-center [container-type:size]">
        <section className="relative size-dpad overflow-hidden rounded-full" aria-label="방향키">
          <div className="absolute inset-0 grid rotate-45 grid-cols-2 grid-rows-2 gap-2.5">
            <button className={QUAD} aria-label="위" {...press('up')}>
              <Triangle dir="up" />
            </button>
            <button className={QUAD} aria-label="오른쪽" {...press('right')}>
              <Triangle dir="right" />
            </button>
            <button className={QUAD} aria-label="왼쪽" {...press('left')}>
              <Triangle dir="left" />
            </button>
            <button className={QUAD} aria-label="아래" {...press('down')}>
              <Triangle dir="down" />
            </button>
          </div>
          <button
            className="absolute top-1/2 left-1/2 size-ok -translate-x-1/2 -translate-y-1/2 rounded-full bg-accent text-[19px] font-bold shadow-[0_0_0_12px_var(--color-bg)] transition-colors duration-100 active:bg-accent-press"
            {...press('ok')}
          >
            확인
          </button>
        </section>
      </div>

      {/* 뒤로·홈 */}
      <section className="flex justify-between">
        <button className={PILL} {...press('back')}>
          뒤로
        </button>
        <button className={PILL} {...press('home')}>
          홈
        </button>
      </section>

      {/* 음량·채널 */}
      <section className="mt-1.5 grid grid-cols-2 gap-3.5">
        <div className={ROCKER}>
          <span className="text-[15px] font-semibold">음량</span>
          <div className="flex w-full justify-around">
            <button className={PAIR_BTN} aria-label="음량 올리기" {...press('vol_up')}>
              <PlusIcon />
            </button>
            <button className={PAIR_BTN} aria-label="음량 내리기" {...press('vol_down')}>
              <MinusIcon />
            </button>
          </div>
        </div>
        <div className={ROCKER}>
          <span className="text-[15px] font-semibold">채널</span>
          <div className="flex w-full justify-around">
            <button className={PAIR_BTN} aria-label="채널 올리기" {...press('ch_up')}>
              <Triangle dir="up" size={28} />
            </button>
            <button className={PAIR_BTN} aria-label="채널 내리기" {...press('ch_down')}>
              <Triangle dir="down" size={28} />
            </button>
          </div>
        </div>
      </section>
    </main>
  )
}
