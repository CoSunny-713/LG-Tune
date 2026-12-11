# Codex 인계 문서 (2026-12-11 기준, 12:05 KST 상태 갱신)

> Claude 사용 한도 때문에 Codex가 이어서 개발하기 위한 문서. **규칙 원본은 저장소 `AGENTS.md`**, 모양(API·DB) 원본은 `docs/명세.md`. 이 문서는 "지금 어디까지 왔고 무엇을 하면 되는지"만 적는다. 비밀키는 여기 없다(사용자 PC의 `backend/.env` 에만).

## 1. 프로젝트 한 줄

| 항목 | 내용 |
| --- | --- |
| 이름 | **테레비:ZONE** (코드 이름 `mymode`·`LG TUNE`은 안 바꿈). 정의: "취향을 편성하는 개인 방송국" |
| 대상 | 시니어. **LG 이지 TV에 시범 기능으로 얹는 전제** (webOS 일반 앱은 채널 전환·자동 실행 불가 → LG가 직접 얹어야 성립) |
| 핵심 | 켜면 하루표(편성)대로 자동 재생 + 취향별 ZONE(주제 채널) + ZONE별 생활 기능 + 버튼 누르고 말하기 |
| 콘텐츠 | 실시간 방송(IPTV) + **LG 채널 + 유튜브는 필수로 섞음**. OTT 안 씀 |
| 셋톱 제어 | 실제는 IR·통신사 제휴(가정). 시연은 시뮬레이션 |
| 사용자 | 이 fork 주인(CoSunny-713). 개발 초보, 바이브 코딩. **답은 반말·짧게·표 위주, 쉬운 말** |
| 마감 | 12/12(토)까지 개발 마무리 목표 |

## 2. 저장소·브랜치 규칙 (가장 중요)

| 저장소 / 브랜치 | 지금 | 규칙 |
| --- | --- | --- |
| fork `CoSunny-713/LG-Tune` · **`jinhyeok-2`** | `dd036d6` (PR 84까지, 12/11 12:05 KST) | **모든 작업 PR의 base.** 새 브랜치 → PR → 사용자가 확인 후 병합. PR 위에 PR 쌓지 않기. 합칠 땐 **merge commit**(squash X) |
| 팀 `lgax-team2/LG-Telev-ZONE` · `Zone-Preview` | `7c0b162` (12/11부터 안 거침) | 12/11 사용자: "preview zone 을 굳이 거치지 말자" → jinhyeok-2 를 바로 release 로 |
| 팀 · `release` | `2d2d206` (jinhyeok-2 dd036d6 merge, AWS·Vercel 성공) | 여기 합치면 자동 배포(frontend→Vercel, backend→AWS, GitHub Actions). **사용자 컨펌 후에만** |
| 팀 · `main` / fork `main` | — | **절대 push·merge 금지** (최종에 사용자가 직접) |
| 옛 `jinhyeok` | — | 안 씀 |

`AGENTS.md` 와 다른 점(사용자 결정이 우선): 합칠 땐 squash 대신 merge commit / 글자 최소 28px 대신 피그마 크기 그대로 / 브랜치 이름은 `영역/내용` 대신 아무 이름 가능.

**건드리지 말 것:** 팀 엔진(`backend/app/engine/`, `backend/app/engine_v2/` = 팀원 엔진, 읽기만), 팀원 폴더(`backend/app/data·voice·devices·chat·memory·llm`, `frontend/src/`), `settings.py`, `main.py`, `AGENTS.md`, 루트 `README.md`, `.github/`. `contracts/*.json`·`frontend/src/shared/api/*.ts` 는 손으로 고치지 말고 `pnpm gen`.
**우리 영역:** `backend/app/zone/`(ZONE 층, 팀 엔진을 읽기만 함), `backend/tests/test_zone_*`, `frontend/preview/zone-flow/`(TV 확인 화면), `frontend/preview/phone/`(폰 리모컨 빌드본), `remote-controller/`. 명세 7절 외부 자료 출처 표는 자료 추가 시 기록.

## 3. 폴더 구조 (우리가 만지는 곳)

| 경로 | 무엇 |
| --- | --- |
| `backend/app/zone/api.py` | ZONE API 라우터 묶음. 머리말에 경로 목록 |
| `backend/app/zone/voice_api.py` | 화면 내주기: `GET /api/zones/{id}/voice/tv` (TV 화면), `…/voice/phone?room=` (폰 리모컨) |
| `backend/app/zone/tvplan.py` | TV 화면용 하루표·ZONE 편성(팀 엔진 결과 위에 섞기) |
| `backend/app/zone/demo_video.py` · `demo_videos.json` · `video_pool.json` · `video_filter.py` | 편성 칸 → 시연용 유튜브 영상 매칭(320개 풀) |
| `backend/app/zone/features.py` · `features_api.py` | ZONE 기능(My Point `features/point`, 요리법, 나들이 `outing`, 공연, 앨범 등) |
| `backend/app/zone/voice.py` · `smalltalk.py` · `stt.py` | 음성 뜻 파악(규칙 우선, 못 읽으면 Haiku), 일반 질문 |
| `backend/app/zone/relay.py` | 폰 리모컨 ↔ TV 중계 WebSocket `/api/zones/relay?room=&role=` |
| `frontend/preview/zone-flow/index.html` | **모양**(피그마 그대로). 끝에 `window.ZF_SKIN = {drawer, make, search, premium, s11, s13}` 그림 함수 |
| `frontend/preview/zone-flow/flows.js` | **동작**(드로어·말로 만들기·찾기·AI 맞춤 서비스). `index.html` 맨 끝 `window.ZF.install((__code,__v)=>eval(__code))` 한 줄로 안쪽 이름을 읽어 함수를 감쌈 |
| `frontend/preview/zone-flow/README.md` | `TVRemote` 입력·`state()`·화면별 키 설명 |
| `remote-controller/` | 폰 리모컨 소스. 고치면 `pnpm remote:pages` 로 빌드해 `frontend/preview/phone/` 도 같이 커밋 |

**ZF.install 규칙:** flows.js 가 감싸는 이름(`GRID·render·key·act·home·voiceText·ready·engApply·setupDone·mpLoad·mpAnswer·fxFood·fxRecipe·fxPlaces·fxHobby`)은 index.html 에서 **`function` 선언으로 남아야** 함(화살표·const 로 바꾸면 깨짐). `ZF.install` 줄은 항상 블록 **맨 마지막**. 모양 = index.html, 동작 = flows.js 로 나눠 고친다.

## 4. 실행·테스트

| 할 일 | 명령 |
| --- | --- |
| 처음 설치 | `pnpm setup` (uv·pnpm 필요, Python 3.12+, Node 22.12+) |
| 백엔드 실행 | `pnpm dev:be` → TV 화면 `http://localhost:8000/api/zones/demo1/voice/tv`, 폰 `…/voice/phone?room=demo` |
| 백엔드 검사(PR 전) | `cd backend && uv run ruff check . && uv run ruff format --check . && uv run pytest -q` (12/11 release 기준 1,980개) |
| 화면 검사(PR 전) | `cd frontend && pnpm typecheck && pnpm build` |
| 계약 다시 만들기 | `pnpm gen` (contracts 바꿨을 때, 결과도 커밋) |
| 키 | `backend/.env` (예시 `.env.example`). 키 없으면 fake/규칙으로 돌아감. `test` 프로필은 네트워크 호출 금지 |

검수는 **실제 편성 칸으로** 할 것(예시 방송만 눌러 보고 끝내지 말 것).

## 5. 배포 주소

| 무엇 | 주소 |
| --- | --- |
| 본 시연 TV (AWS 백엔드가 화면까지) | https://d3gg6c84ek76tu.cloudfront.net/api/zones/demo1/voice/tv (API 문서 `/docs`) |
| 말하기 되는 폰 리모컨 | https://lg-telev-zone.vercel.app/preview/phone/index.html?room=demo (부스마다 TV·폰 같은 `?room=`) |
| 팀원 미리보기 TV (Vercel) | https://lg-telev-zone.vercel.app/preview/zone-flow/index.html |
| 팀원 폰 리모컨(버튼만) | https://remote-controller-chi.vercel.app |

## 6. 열린 PR (fork, 12/11 12:05 KST 확인)

없음. 12/11 사용자 "있는 거 다 병합하고 release 에 반영" → PR 80·82·83·84 를 jinhyeok-2 에 merge commit 으로 합치고 release 로 보냄(Zone-Preview 건너뜀). 82 충돌(명세 7절 사진 줄)은 두 줄 다 살림.

## 7. 진행 중이던 일 (우선순위 순, 12/11 12:05 KST)

1~4번(제목과 같은 영상·다음 영상·ZONE 주제 거르기·실제 시각)과 6번(ZONE 기능 화면)은 PR 80·82 로 끝남. 규칙은 프로젝트 메모 `video-match-1211`·`paid-features-1211`, 화면 쪽 `frontend/preview/zone-flow/README.md`.

| # | 할 일 | 메모 |
| --- | --- | --- |
| 1 | **여행 계획에 실제 음식점 붙이기** (사용자 12/11 승인) | 국내 = 한국관광공사 TourAPI 위치기반(음식점), 해외 = Google Places Nearby. AI 는 지어내지 말고 받은 가게로 순서만. 키는 사용자 PC `backend/.env` 에만. 결과는 13 결과 화면(`flows.js` premRun travel 길) |
| 2 | 유튜브 영상 찾기 켜기 | `ZONE_YOUTUBE=api` + `ZONE_YOUTUBE_API_KEY` (사용자 PC). 없으면 영상 없는 칸은 이름·그림만 |
| 3 | 이용 규칙 다시 정하기 | 지금 = 광고 1편 1번·1회 이용권·구독(`flows.js` PAY). 사용자 "나중에 바꾸자" |
| 4 | 사진 없는 곳 19곳 | 클라우드에서 위키미디어 내려받기 429 |

## 8. 사용자 결정 원칙 (지킬 것)

| 주제 | 결정 |
| --- | --- |
| 디자인 | 팀 피그마를 **글자 크기까지 그대로**(28px 최소 규칙은 사용자가 풂). 피그마에 없는 화면만 초안 |
| 내용 | **방송 속 레시피·장소를 지어내지 않음.** 없는 건 "아직 준비 못 했어요", 샘플이면 샘플 표시. 요리는 '일반 요리법' 표시. AI는 꼭 필요한 곳만 (LLM = Haiku) |
| 문구 톤 | 시니어의 일상에 영향을 주는 느낌. 기능 나열·너무 짧은 문구 X. ZONE 이름은 레트로 말투 |
| 홈 앞줄 ZONE 5개 | 음식 '금강산도 식후경' / 여행 '리모컨 들고 세계 일주' / 추억 '추억의 테레비 극장' / 배움 '어디 나도 한번 해볼까!' / 동물 '말은 못 해도 다 아는 녀석들' |
| 숨김 ZONE | 사랑 '내가 중매 서고 싶네'(기능 카드 없음)·드라마·예능·뉴스·응원·운동. "나 로맨스 재밌어해"처럼 말하면 앞줄로 나옴 |
| ZONE 기능 | 보내기 = 'LG 버디로 내 폰에 보내기'(폰에 실제 도착) / 음식 = 장보기 + 스마트 가전(ThinQ) 레시피 전달 **자리** / 여행 = 나들이 계획(혼자·노부부, Travel+ 자리) / 추억 = 공연 일정만(KOPIS) / 배움 = 이지 TV 키오스크 연습·두뇌 게임 연결 / 동물 = 앨범. LG 연동은 '연동 자리' 표시 |
| 음성 | 이름 부르기 없음, 버튼 누르고 말하기. 날씨 안 넣음. 시간·날짜는 AI 없이, 상식은 Haiku 한두 문장, 건강·약·돈은 안내만 |
| 보류 | 10초 예고 띠(만들지 말 것). 시연 준비(부스 흐름·영상)는 사용자가 꺼내기 전 말하지 말 것 |
| 부스 | 다시 온 사용자 기억은 `?remember=1` 일 때만(앞사람 취향 안 남게) |
| PR 낼 때 | **'확인하는 법'을 같이**: 사용자 회사 PC(PowerShell, `C:\Users\aicam\Documents\LG-ZONE` = 팀 Zone-Preview clone)에서 `git fetch https://github.com/CoSunny-713/LG-Tune.git <브랜치>` → `git switch --detach FETCH_HEAD` → `pnpm dev:be` → 어느 화면에서 뭘 보면 되는지. 돌아갈 땐 `git switch -`. 병합 재촉 X |
| 보고 | 끝나면 무엇을/왜 3줄 요약 + 사람이 할 일 |

## 9. Codex 첫 지시문 (그대로 복사)

```
보고는 한국어로, 반말로 짧게 표 위주로 해. (모델: 쓸 수 있는 가장 좋은 Codex 모델, 생각 난이도 high)

저장소: github.com/CoSunny-713/LG-Tune (개인 fork). 기준 브랜치 jinhyeok-2.
먼저 읽어: AGENTS.md, backend/HANDOFF_CODEX.md(이 인계 문서), docs/명세.md, frontend/preview/zone-flow/README.md.

절대 규칙
- main 에 push·merge 금지. 팀 저장소 lgax-team2/LG-Telev-ZONE 은 건드리지 마(사용자가 직접 올림).
- backend/app/engine/, backend/app/engine_v2/(팀 엔진), 팀원 폴더, settings.py, main.py, AGENTS.md, 루트 README, .github/ 수정 금지.
- 작업은 jinhyeok-2 에서 새 브랜치(codex/<내용>) → PR(base=jinhyeok-2) 하나씩. PR 위에 PR 쌓지 마. 병합은 내가 함.
- 비밀키를 코드·PR·로그에 쓰지 마. 방송 속 레시피·장소를 지어내지 마(없으면 "아직 준비 못 했어요", 샘플은 샘플 표시).
- index.html = 모양, flows.js = 동작. ZF.install 이 감싸는 함수 이름은 function 선언으로 유지, ZF.install 줄은 맨 끝.

먼저 할 것
0) 열린 PR #80, #82 가 병합됐는지 확인. 안 됐으면 내게 "80 → 82 순서로 병합할지" 물어보고, 그 사이엔 #80 브랜치(claude/project-thread-qcdy5s) 위에서 시작해(아래 일들이 #80 코드에 걸려 있음).
1) 첫 재생 칸의 유튜브 영상이 편성 제목과 같은 영상이 되게 (backend/app/zone/demo_video.py).
2) "다음 영상으로 넘겨 줘" 음성이 ZONE 이동이 아니라 같은 편성표의 다음 방송을 틀게 (zone/voice.py + 화면).
3) ZONE별 실제 편성 칸을 뽑아 주제와 안 맞는 영상(예: 여행 ZONE의 고양이·건설·자동차)을 거르게 (video_filter.py / video_pool.json). 걸러진 목록을 PR 본문에 표로.
4) 폰 리모컨·TV 화면의 9:41 고정 시각을 빼고 실제 현재 시각 기준으로 재생되게.
각 일마다 테스트 먼저(backend/tests/test_zone_*), 끝나면
  cd backend && uv run ruff check . && uv run ruff format --check . && uv run pytest -q
  cd frontend && pnpm typecheck && pnpm build
통과시키고 PR. PR 본문에 '확인하는 법'(회사 PC PowerShell: git fetch https://github.com/CoSunny-713/LG-Tune.git <브랜치> → git switch --detach FETCH_HEAD → pnpm dev:be → http://localhost:8000/api/zones/demo1/voice/tv 에서 어디를 보면 되는지)을 꼭 넣어.

ZONE 기능 탭 페이지 개편(탭 없애고 My Point에서 묻기)은 내가 정하기 전엔 손대지 마.
```
