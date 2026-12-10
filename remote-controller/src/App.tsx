// 폰 리모컨 화면 (디자인: 테레비:ZONE 리모컨 시안).
// 버튼을 누르면 중계 서버로 remote.press 를 보낸다. 방향키·음량·채널은 꾹 누르면 반복.
import { useEffect, useRef, useState } from 'react'
import { connect, type BuddyNote, type RemoteButton, type Status, type VoiceReply } from './connection'
import { cannotListen, listen } from './listen'
import { MicIcon, MinusIcon, PlusIcon, Triangle } from './icons'

// 머리 로고·이름 (로고 원본 = public/logo_lg.svg)
// 로고는 빌드 안에 넣음(?inline) → 서버가 한 장으로 내주는 /voice/phone 에서도 보임
import LOGO_SRC from '../public/logo_lg.svg?inline'
const BRAND_NAME = '테레비:ZONE' // 12/9 사용자: 서비스 이름은 '테레비'

const REPEAT_DELAY_MS = 400 // 꾹 누르면 이만큼 뒤부터
const REPEAT_EVERY_MS = 150 // 이 간격으로 반복
const REPEATABLE: RemoteButton[] = ['up', 'down', 'left', 'right', 'vol_up', 'vol_down', 'ch_up', 'ch_down']

// 여러 번 쓰는 버튼 모양
const QUAD = 'grid place-items-center bg-panel transition-colors duration-100 active:bg-chip-press [&>svg]:-rotate-45' // 돌린 칸 안에서 화살표는 똑바로
const PILL = 'h-14.5 min-w-19.5 rounded-full bg-chip px-5 text-[15px] font-semibold active:bg-chip-press'
const ROCKER = 'flex flex-col items-center gap-1 rounded-2xl bg-chip px-3.5 pt-5.5 pb-3.5'
const PAIR_BTN = 'grid h-13 w-16 place-items-center rounded-xl active:bg-chip-press'
const CONN_COLOR: Record<Status, string> = { connecting: 'bg-conn-wait', open: 'bg-conn-open', closed: 'bg-conn-closed' }

const NOTES_KEY = 'tz_notes' // 받은 글은 폰에 남겨 둠 (다시 열어 볼 수 있게)
const loadNotes = (): BuddyNote[] => {
  try {
    const v = JSON.parse(localStorage.getItem(NOTES_KEY) || '[]')
    return Array.isArray(v) ? v.filter((n) => n && typeof n.text === 'string').slice(0, 10) : []
  } catch {
    return []
  }
}

// 사진을 긴 변 720px JPEG 로 줄임 (중계에 실어 보낼 크기, 100KB 안팎)
async function shrink(file: File): Promise<string> {
  const img = await createImageBitmap(file)
  const k = Math.min(1, 720 / Math.max(img.width, img.height))
  const c = document.createElement('canvas')
  c.width = Math.round(img.width * k)
  c.height = Math.round(img.height * k)
  c.getContext('2d')!.drawImage(img, 0, 0, c.width, c.height)
  let q = 0.72
  let out = c.toDataURL('image/jpeg', q)
  while (out.length > 180_000 && q > 0.35) out = c.toDataURL('image/jpeg', (q -= 0.12))
  return out
}

// 글 속 주소는 누를 수 있게 (나들이 계획의 지도 주소)
function Lines({ text }: { text: string }) {
  return (
    <>
      {text.split(/(https?:\/\/[^\s]+)/g).map((part, i) =>
        /^https?:\/\//.test(part) ? (
          <a key={i} className="font-semibold text-white underline" href={part} target="_blank" rel="noreferrer">
            {part.includes('map.kakao.com') ? '지도 열기 ›' : part}
          </a>
        ) : (
          part
        ),
      )}
    </>
  )
}

export default function App() {
  const [status, setStatus] = useState<Status>('connecting')
  const [talking, setTalking] = useState(false)
  const [heard, setHeard] = useState('') // 들은 말
  const [answer, setAnswer] = useState('') // TV 의 대답 (TV 가 소리로도 읽음)
  const [notes, setNotes] = useState<BuddyNote[]>(loadNotes) // TV 가 '내 폰으로 보내기'로 보낸 글 (새 글이 앞)
  const [showNotes, setShowNotes] = useState(false)
  const file = useRef<HTMLInputElement | null>(null)
  const conn = useRef<ReturnType<typeof connect> | null>(null)
  const mic = useRef<{ stop(): void } | null>(null)
  // 받아쓰기를 못 쓰는 곳(폰에서 http 주소 등)이면 그 까닭을 버튼 안에 보여 줌
  const [noMic] = useState(cannotListen)
  const timers = useRef<{ delay?: ReturnType<typeof setTimeout>; every?: ReturnType<typeof setInterval> }>({})

  useEffect(() => {
    conn.current = connect(
      setStatus,
      (r: VoiceReply) => {
        setHeard(r.heard)
        setAnswer(r.say)
      },
      (n: BuddyNote) => {
        navigator.vibrate?.([30, 60, 30])
        setNotes((old) => {
          const next = [n, ...old.filter((x) => x.id !== n.id)].slice(0, 10)
          try {
            localStorage.setItem(NOTES_KEY, JSON.stringify(next))
          } catch {
            // 저장 자리가 없으면 이번 화면에서만
          }
          return next
        })
        setShowNotes(true)
      },
    )
    return () => conn.current?.close()
  }, [])

  // 사진 고르기 → 줄여서 TV 의 '우리 집 동물 앨범'으로
  const sendPhoto = async (f: File | undefined) => {
    if (!f) return
    try {
      const ok = conn.current?.photo(await shrink(f))
      setHeard('')
      setAnswer(ok ? '사진을 TV 앨범으로 보냈어요.' : 'TV와 연결되지 않았어요.')
    } catch {
      setAnswer('이 사진은 보낼 수 없어요. 다른 사진으로 해 보세요.')
    }
  }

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
  // 12/10 사용자: 꾹 누르고 말하는데 혼자 풀림 → 손가락이 조금 움직여도 안 풀리게 이 버튼이 손가락을 붙잡음(pointer capture),
  // 버튼 밖으로 살짝 나가도 안 끊고(leave 무시), 화면 스크롤로 넘기지 않음(touch-none). 떼거나 취소될 때만 멈춤
  const talk = {
    onPointerDown: (e: React.PointerEvent) => {
      e.preventDefault()
      try {
        e.currentTarget.setPointerCapture(e.pointerId)
      } catch {
        // 못 잡아도 동작은 같음
      }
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
        {/* 피그마 모바일리모컨: 오른쪽 위 '✓ 연결됨' (연결 전엔 '연결 중…') */}
        <span className="ml-auto flex items-center gap-1 text-[12px] text-sub" title={status === 'open' ? 'TV와 연결됨' : '연결 안 됨'}>
          <svg width="13" height="13" viewBox="0 0 13 13" fill="none" aria-hidden>
            <circle cx="6.5" cy="6.5" r="5.8" stroke="currentColor" strokeWidth="1.2" />
            <path d="M4 6.6l1.7 1.7L9.1 4.9" stroke="currentColor" strokeWidth="1.2" strokeLinecap="round" strokeLinejoin="round" />
          </svg>
          <span className={status === 'open' ? '' : 'opacity-60'}>{status === 'open' ? '연결됨' : '연결 중…'}</span>
          <span className={`ml-1 size-1.5 rounded-full ${CONN_COLOR[status]}`} />
        </span>
      </header>

      {/* 피그마: '나만의 TV 리모컨' 줄. 사진 보내기·받은 글(우리 기능)은 이 줄 오른쪽에 */}
      <section className="-mb-1 flex items-center gap-2">
        <span className="text-[17px]">나만의 TV 리모컨</span>
        <button
          className="ml-auto rounded-full bg-chip px-3 py-1.5 text-[13px] font-semibold active:bg-chip-press"
          onClick={() => file.current?.click()}
        >
          사진 보내기
        </button>
        <input
          ref={file}
          type="file"
          accept="image/*"
          className="hidden"
          onChange={(e) => {
            void sendPhoto(e.target.files?.[0])
            e.target.value = ''
          }}
        />
        {notes.length > 0 && (
          <button
            className="rounded-full bg-chip px-3 py-1.5 text-[13px] font-semibold active:bg-chip-press"
            onClick={() => setShowNotes(true)}
          >
            받은 글 {notes.length}
          </button>
        )}
      </section>

      {/* 눌러서 말하기 */}
      <button
        className={`flex h-[clamp(96px,16dvh,128px)] touch-none flex-col items-center justify-center gap-1 rounded-[20px] px-4 transition-[background-color,scale] duration-[120ms] active:scale-[0.98] active:bg-accent-press ${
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
            '“요리 ZONE 열어줘”'
          )}
        </small>
      </button>

      {/* 뒤로·홈 (피그마 최신 판: 방향키 위 양쪽) */}
      <section className="flex justify-between">
        <button className={PILL} {...press('back')}>
          뒤로
        </button>
        <button className={PILL} {...press('home')}>
          홈
        </button>
      </section>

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
      {/* TV 가 'LG 버디로 내 폰에 보내기'로 보낸 글 (장보기 목록·나들이 계획·공연 일정). 새 글이 오면 저절로 열림 */}
      {showNotes && (
        <div className="fixed inset-0 z-10 flex flex-col bg-bg px-5 pt-[calc(env(safe-area-inset-top)+16px)] pb-[calc(env(safe-area-inset-bottom)+16px)]">
          <div className="flex items-center border-b-[1.5px] border-line pb-3.5">
            <strong className="text-[18px] font-bold">TV에서 보낸 글</strong>
            <span className="ml-2 text-[13px] text-sub">LG 버디 연동 자리</span>
          </div>
          <div className="min-h-0 flex-1 overflow-y-auto py-3">
            {notes.map((n, i) => (
              <article key={n.id} className={`mb-3 rounded-2xl p-4 ${i === 0 ? 'bg-panel' : 'bg-chip'}`}>
                <h2 className="mb-1.5 text-[17px] font-bold">{n.title}</h2>
                <p className="text-[16px] leading-relaxed break-words whitespace-pre-line">
                  <Lines text={n.text} />
                </p>
              </article>
            ))}
          </div>
          <button className="h-14 rounded-full bg-accent text-[17px] font-bold active:bg-accent-press" onClick={() => setShowNotes(false)}>
            닫기
          </button>
        </div>
      )}
    </main>
  )
}
