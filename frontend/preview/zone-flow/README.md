# ZONE 사용자 흐름 확인 화면 (중간본 · 계속 바뀜)

> ⚠ 팀원 확인용 중간본. 화면 오른쪽 '바로가기'로 바뀐 장면(취향 카드·30초 건너뛰기·바뀐 칸·ZONE 만들기·장소 공유)에 바로 가고, 아래 표에서 조합 ZONE 이름 35가지(`backend/app/zone/copy.json`)를 화면으로 볼 수 있다. 폰 리모컨 모양은 12/8 리모컨 디자인(390×844: 눌러서 말하기 · 원형 방향키+확인 · 뒤로/홈 · 음량/채널)을 따름. 최종 화면 코드가 아니고 React 화면(`frontend/src/`)과 따로 있다.
> 방송 제목·사진은 피그마 예시(실제 API 응답 아님). 화면 아래 회색 줄에 "실제로는 이 API를 부름"을 적어 둠.

- 열기: `index.html` 을 브라우저로 바로 연다 (서버 필요 없음). 1920×1080 TV 화면이 창에 맞게 줄어듦
- 사진은 파일 안에 넣어 둠(data URI) → 파일이 큼(1.4MB)

## 1. 리모컨 입력은 한 곳: `window.TVRemote`

키보드·화면 옆 리모컨·폰 리모컨이 모두 같은 함수를 탄다. **폰 리모컨은 이것만 부르면 된다.**

| 부르는 법 | 하는 일 |
| --- | --- |
| `TVRemote.press("up" \| "down" \| "left" \| "right" \| "ok" \| "back" \| "home")` | 버튼 하나. 모르는 값이면 `false` |
| `TVRemote.press("mic")` | 음성 예시 목록 열기/닫기 (시연용) |
| `TVRemote.press("end")` | 03 재생 화면에서 '방송 끝까지 보기'. ZONE 방송이면 1시간 넘는 방송을 끝까지 본 셈 → 07 이 저절로 뜸 (그날 이미 고름·'그대로 보기'·무응답 2번·'묻지 않기'면 안 뜨고 다음 ZONE 방송) |
| `TVRemote.press("volUp" \| "volDown" \| "chUp" \| "chDown")` | 음량 +/− (한 번 = 1칸, 0~100, 오른쪽 음량 표시 + 시연 영상 소리도 같이) · 채널 ▲▼ (아래 채널 표의 다음·이전 방송을 바로 틀고 위에 `CH 번호` 띠, 어느 화면에서 눌러도 03 으로). 음성 "소리 키워줘"(press 를 count 번)도 같은 길. 숫자 채널 버튼은 안 만듦. 진짜 TV 음량·셋톱 채널은 장치 연동 몫 |
| `TVRemote.channel(7)` | 채널 번호로 바로 (아래 채널 표). 음성 "7번 틀어줘" 응답의 `number`. 표에 없는 번호(1~999)도 그 번호로 틀고 방송은 예시 방송 중 하나(번호마다 같은 방송) |
| `TVRemote.say("홈 화면 보여줘")` | 음성 명령. 문장은 `TVRemote.state().voice` 목록과 같아야 함 (없으면 `false`) |
| `TVRemote.state()` | 지금 상태 (아래 2절) |
| `TVRemote.subscribe(fn)` | 화면이 바뀔 때마다 `fn(state)`. 폰 화면을 TV 와 맞출 때. 돌려받은 함수를 부르면 해제 |

다른 창·탭에서 보낼 때 (같은 브라우저 시험용):
```js
tvWindow.postMessage({ tvRemote: "ok" }, "*");            // 버튼
tvWindow.postMessage({ tvSay: "홈 화면 보여줘" }, "*");      // 음성
tvWindow.postMessage({ tvChannel: 7 }, "*");                 // 채널 번호
new BroadcastChannel("tv-remote").postMessage({ tvRemote: "down" });  // 같은 브라우저 다른 탭
```
진짜 휴대폰은 다른 기기라서 **폰 → (서버 중계: WebSocket) → TV 페이지에서 `TVRemote.press()`** 순서가 필요하다. **12/10 사용자: 중계 두 개를 TV 가 같이 들음** (화면 왼쪽 아래 배지 `리모컨 중계: 팀 ● · 말하기 ● 폰 n대 · 방 demo`).

| | 중계 | 폰 리모컨 | 되는 것 |
|---|---|---|---|
| 팀 | 팀원 저장소 [lgax-team2/remote-controller](https://github.com/lgax-team2/remote-controller) 중계 `wss://d3gg6c84ek76tu.cloudfront.net/relay` (로컬 `pnpm relay` 면 TV 주소에 `?relay=ws://localhost:8787`) | https://remote-controller-chi.vercel.app | 버튼만 |
| 말하기 | 우리 백엔드 안 중계 `/api/zones/relay?room=…&role=tv` (백엔드가 화면을 내줬으면 같은 주소, Vercel 이면 cloudfront). 방 = TV·폰 둘 다 `?room=` (기본 `demo`), 부스 TV 끼리 안 섞임. `?zrelay=off` 면 안 붙음 | Vercel `/preview/phone/index.html?room=…` (= `remote-controller/` 를 `pnpm remote:pages` 로 빌드해 `preview/phone/` 에 넣은 것. 리모컨 코드를 바꾸면 다시 빌드해서 같이 커밋) | 버튼 + 말하기 |

받는 모양 `{"type":"remote.press","data":{"button"}}`·`{"type":"voice.text",…}`. 말하기 시험(`/voice/test`)은 같은 브라우저 TV 로만(BroadcastChannel).


키보드: 방향키 · Enter(확인) · Esc(뒤로) · H(홈) · M(마이크). webOS 리모컨 '뒤로'(keyCode 461)도 뒤로.

## 2. 상태 읽기: `TVRemote.state()`

| 칸 | 뜻 |
| --- | --- |
| `screen` | 지금 화면 id (`s01` … `s13`, 광고 중 `ad`) |
| `screenName` | 화면 이름 (예: "04 서비스 메인 홈") |
| `focus` | 노란 테두리가 있는 칸 id (아래 3절 표) |
| `focusIndex`, `grid` | `grid` = 화면의 포커스 칸 줄 목록 (위→아래 줄, 줄 안 왼→오). `focusIndex` = 그걸 한 줄로 폈을 때 순번 |
| `program` | 재생 중(마지막으로 튼) 방송 제목 |
| `fromZone` | ZONE 에서 틀었나 (끝나면 07 로 감) |
| `infoShown` | 03 재생 화면 정보 띠가 보이나 |
| `toast` | 화면 오른쪽 위 알림 글 (없으면 null) |
| `lastApi` | 이 동작이 실제로 부를 API 설명 (ZONE 기능은 실제로 부른 API + 샘플이면 `sample=true`) |
| `volume` | 화면 음량 0~100 (처음 30) |
| `channel` | 지금 방송의 채널 번호 (채널 표에 없는 방송이면 null) |
| `voice` | `say()` 에 쓸 수 있는 문장 목록 |

## 3. 화면별 키

공통: 방향키 = `grid` 안에서 포커스 이동 (줄 끝에서 멈춤, 위·아래 줄로 가면 같은 칸 번호 근처) · 확인 = 포커스 칸 실행 · 홈 = 04 홈 (광고 중엔 안 됨. 처음 설정 중에 누르면 설정을 건너뛰고 홈). 처음 설정은 페이지를 새로 고칠 때(첫 진입)와 '처음으로' 버튼 때만 나옴 (12/10).

| 화면 | 포커스 칸 (`grid`) | 확인 | 뒤로 | 실제 API (이 브랜치) |
| --- | --- | --- | --- | --- |
| s00 이지 TV 홈 (피그마 01, 12/11 처음 화면) | `ez0`~`ez4` (위 타일 줄) · `ey0`~`ey4` (아래 앱 줄) | `ez0` ‘테레비:ZONE’ → 처음 설정(s01), 설정 끝났으면 03. 다른 타일은 안내 한 줄만 | 없음 | 없음 |
| s01 장르 고르기 (필수) | `g0`~`g7` (4개씩 2줄) · `next` | 장르 켜기/끄기 · 다음(1개 이상) | s00 | 관심사 저장 API 아직 없음 |
| s01b 최근 본 프로그램 | 위 `skip` `next` (찾은 목록이면 앞에 `sall` 전체 목록) · `p0`~ (4개씩, 최대 32개, 화면엔 피그마 자리 2줄 · 포커스 줄 따라 넘어감) · 맨 아래 `sq` 말로 찾기 칸 | 고르기 · 검색칸 확인 = 글자 입력(PC 키보드, Enter = 찾고 첫 카드로) · 말 = 찾기("동물농장", "임영웅 나오는 거" · "다 골랐어" · "건너뛰기" · "전체 목록") · 건너뛰기 → 03 · 다음 → 03 | 찾은 목록이면 전체 목록, 아니면 s01 | 〃 |
| s02 플랫폼 | (흐름에서 빠짐, 12/10 사용자. 코드는 남김) | | | |
| s03 자동 재생 | 정보 띠가 보일 때 `more3` `mp3` (오늘 취향을 고른 ZONE 방송 중이면 앞에 `undo3`) | 정보 띠가 숨어 있으면 아무 키나 → 띠만(버튼 안 골라짐). 띠는 가만히 두면 5초(버튼을 골랐으면 마지막 키 뒤 10초) 뒤 저절로 숨음. 화면 아래 안내 글(토스트)도 5초 뒤 저절로 사라짐(‘…’로 끝나는 진행 중 글은 일이 끝날 때). 시연용 대체 영상(유튜브) 자막은 기본 끔, “자막 켜줘/꺼줘”로 켜고 끔. 채널을 바꿔 영상을 불러오는 동안은 그림 대신 검은 화면 + 채널 띠(8초 지나도 영상이 안 나오면 그림). 띠가 막 떴을 때(방송이 바뀌어 새로 떴을 때도)는 아무 버튼도 안 골라져 있음 → 방향키 = `more3` 부터 고름, 아무것도 안 고른 채 확인 = 띠 닫기, 확인 두 번 빠르게 = ZONE 사이드바 (12/10 사용자). `more3` 이 방송 더 보기 → fx(지금 방송 주제 칸, 그 방송 이름으로) · `mp3` My Point → s10 · `undo3` 되돌리기 | 정보 띠가 보이면 숨기기, 숨어 있으면 온 화면으로: ZONE 방송 → s06 그 ZONE · 편성표에서 튼 방송 → s05 · 그 밖(처음 설정 뒤 자동 재생·홈에서 시청) → s04 (12/10) | 평소 `GET /api/schedules/{senior_id}` (팀 하루표). ZONE 방송 중이면 띠에 그 ZONE 편성 `GET /api/zones/{senior_id}/{ref}` — `items[].changed` 칸은 색 + '바뀜' 글자, 되돌리기 `POST …/taste/undo` (되돌리기 자리는 추천안, 확정 전) |
| s04 홈 (피그마 03) | `nmic` · `watch` `sched` · `all` · ZONE 칸 `z2`(금강산도 식후경) `z1`(리모컨 들고 세계 일주) `z0`(추억의 테레비 극장) `z3`(어디 나도 한번 해볼까!) `z4`(말은 못 해도 다 아는 녀석들) — 앞줄 5개, 4칸 보이고 5번째로 가면 줄이 밀림 (조합 ZONE 더하면 `znew` 맨 앞) · `resume` | 말로 찾기 · 지금 시청 · 편성표 · 추천 ZONE · ZONE 열기 · 이어보기 | s03 | `GET /api/zones/{senior_id}?at=` |
| s05 오늘의 편성표 (피그마 06 틀) | `watch` · `l1`~`l4` | 지금 방송 시청 · 그 방송 재생 → 03 | s04 | `GET /api/schedules/{senior_id}` |
| s06 ZONE | `start` `fork` `more` · `c0`~ (요리 ZONE 은 `more` 없음, 12/10 사용자) | ZONE 방송 시작 · 취향 더하기·넓히기 · 이 ZONE 기능 → fx · 그 방송 재생 | s04 | `GET /api/zones/{senior_id}/{ref}?at=` |
| fx ZONE 기능 | `t0`~`t6` (기능 칸) · `c0`~ (장소 카드, 확인 = 담기) · `a0`~ (결과에 딸린 동작) · `lg` `share` `close` (미리 보기 중엔 `pclose`) | 기능 바꾸기 · 장소 담기 · 다음 순서·다른 음식·인원수·지우기·다른 방송 · LG 연동 미리 보기(Travel+·My Page) · LG 버디(가족 카카오톡) 문구 미리 보기 · 닫기 | 미리 보기 닫기, 아니면 s06 | 아래 '확인 화면이 부르는 ZONE 기능 API' |
| s07 취향 더하기·넓히기 (피그마 05·05.1) | `keep`(기존 편성으로 보기) (저절로 떴을 땐 + `skip7`) · `deeper` `wider` (들어오면 `deeper`) | 고르기 → 재생 패널 3.5초 → 03 (다음 ZONE 방송, 띠에 바뀐 칸) · 그대로 · 건너뛰기 | 저절로 떴으면 건너뛰기와 같음, 아니면 s06 | 띄울지 `GET …/{ref}/taste/ask?program_id=&watched_min=` → `countdown_sec`(30) 동안 건너뛰기 버튼 아래 바가 차오르고 다 차면 `POST …/taste {direction:"skip"}`. 고르기 `POST …/taste {direction}` |
| s08 바뀐 편성 확인 | (흐름에서 빠짐, 12/8 밤) | 바뀐 칸은 03 띠에서 보여 줌 | | |
| s09 추천 ZONE (피그마 06) | `later` `add` (들어오면 `add`) | 내 ZONE 에 추가 → 06 · 나중에 → 04 | s04 | `POST /api/zones/{senior_id}/mix` · `…/mix/reject` |
| s10 My Point (`adv` ‘AI 맞춤 서비스’ = 곳·음식이 있으면 → s11 (12/11). 없으면 그 방송의 ZONE → 06, ZONE 없는 방송이면 기능 화면 → fx) | (피그마 07) `kakao`(나에게 보내기) `save` · `adv` — 곳·음식이 없으면 `close` · `adv` (미리 보기 중엔 `pclose`) | 저장하기 · 나에게 보내기(보낼 문구 미리 보기). 요리 방송이면 `save` = 레시피 정리, `kakao` = 장보기 문구 미리 보기 · 닫기 · 고급 기능 → 11 | 미리 보기 닫기, 아니면 s03 | 들어올 때 엔진 실시간 칸이면 `GET …/features/where?program_id=<그 칸, 채널로 튼 방송이면 그 채널의 지금 방송>`, 확인 화면 예시 방송이면 `?title=&theme=<그 방송 주제>`, LG 채널·유튜브 칸은 서버 안 부름(화면 정보로 '지금 보시는 건 …'). 첫 줄 = 무슨 방송인지(`about`), 곳·음식이 없으면 그 한 문단 + 닫기만 (12/10 '저게 뭐야?') · 저장 `POST …/features/places {name, program_id}` · 카카오톡 `GET …/features/places` 의 `share_text` (실제 전송 없음) |
| s11 · s12 · s13 AI 맞춤 서비스 (피그마 11 · 07.1 · 13, 12/11 다시 이음) | `make` `skip` · `o0`~`o2` · `thinq` `tv` | My Point `adv` 에서 곳·음식이 있을 때 들어옴. 11 제안 → 12 이용 방법(광고 3초 · 1회 · 구독, 결제 없음) → 13 결과 → `thinq` = LG 버디로 내 폰에 보내기(ThinQ 직접 저장은 연동 자리) | 11 → 10 · 12 → 11 · 13 → 03 | 여행 = `POST …/features/places` → `GET …/features/outing` (담아 둔 곳을 가까운 순서로, AI 안 씀) · 음식 = `POST …/features/recipe` (일반 요리법). 지어낸 일정 없음 |

### 겹쳐 뜨는 판 (flows.js, 12/11) — 사이드 드로어 · 새 ZONE 만들기 · 말로 찾기

동작·데이터는 `flows.js`, 모양은 `index.html` 의 `window.ZF_SKIN`. 판이 열려 있으면 `TVRemote.state().grid` 가 판의 포커스 줄이고 판 밖 칸은 안 눌림. 뒤로 = 판 닫기(만들기는 한 단계 앞으로), 홈 = 닫고 홈. 상태는 `ZF.state()`, 그림용 값은 `ZF.vm("drawer" | "make" | "search" | "s11" | "s13")`.

| 판 | 여는 길 | 포커스 칸 | 확인 | 실제 API |
| --- | --- | --- | --- | --- |
| 사이드 드로어 (피그마 04 · 04.4) | 홈 `all` 전체보기 · "나의 ZONE 보여줘" | 카드 `zf:z<번호>` + 그 카드의 `zf:e<번호>` 편집 `zf:d<번호>` 삭제 (좌우) · `zf:new` · `zf:sug` | 카드 = 그 ZONE(06) · 편집 = 말로 만든 ZONE 은 다시 만들기, 나머지는 취향 더하기·넓히기(07) · 삭제 = 두 번 눌러야 뺌(카드에 빨간 태그), 하나는 남김 · 새 ZONE 만들기 · 추천 ZONE(09) | `GET /api/zones/{senior_id}` · `DELETE …/{ref}` |
| 새 ZONE 만들기 (피그마 04.1 → 04.2 → 04.3 → 04.4) | 드로어 `zf:new` · "새 ZONE 만들어 줘" · "옛날 노래랑 여행 방송으로 ZONE 만들어 줘"(바로 2단계) | 1 `zf:mic` · 예시 `zf:x0`~`zf:x3` / 3 `zf:edit` `zf:start` | 예시 문장 = 그 말로 만들기 · 수정하기 = 다시 말하기 · 지금 시청하기 = 나의 ZONE 맨 앞에 넣고 드로어(배지) 4초 뒤 그 ZONE 방송(그 사이 리모컨을 누르면 드로어에 머묾). 말로는 "응"·"수정"·"취소" | `POST /api/zones/{id}/tv/make {text, genres, series, clock}` (저장 없음. 실제 앱은 `POST …/mix`) |
| 말로 찾기 (피그마 상단바 검색) | 홈 `nmic` · "가요무대 찾아 줘" | `zf:mic` · 방송 `zf:s<n>` · ZONE `zf:t<n>` · (없으면) 예시 `zf:q<n>` | 지금 하는 방송 = 바로 재생, 나중 방송 = 시각·채널 안내, ZONE = 그 ZONE(06) | `POST /api/zones/{id}/tv/search {q, …}` (오늘 편성표 제목·출연자에서만) |

"나훈아 좋아해" = 좋아하는 가수에 넣음(`PUT …/features/prefs` → 공연 일정이 그 이름으로 찾음). 주소에 `?remember=1` 을 붙이면 처음 설정을 이 브라우저에 기억해 다음에 열 때 설정 없이 이어 감(기본은 새로 열면 처음부터, 지우기 `ZF.forget()`).
서버 없이 연 화면에서는 만들기 = 화면에 든 이름표와 고정 예시 방송, 찾기 = 화면이 아는 방송 이름, AI 맞춤 서비스 = 옛 고정 예시(12/9 이전 그림) 그대로.

ZONE `ref`: `theme:food`(금강산도 식후경) · `theme:travel`(리모컨 들고 세계 일주) · `theme:memory`(추억의 테레비 극장, 트로트 포함) · `theme:culture`(어디 나도 한번 해볼까!) · `theme:animal`(말은 못 해도 다 아는 녀석들) · `theme:love`(내가 중매 서고 싶네, 연애 리얼리티) · 숨겨 두는 ZONE `theme:news`·`drama`·`variety`·`sports`·`exercise`·`animal`(멍 때리기 좋은 멍멍 — 12/9 오후 동물) · 조합 ZONE 은 `zone:<번호>` (이름 예: 주말에 옛 동네로 떠나는 날). '묻지 않기' 설정은 `GET·PUT /api/zones/{senior_id}/settings`.
화면 타일 순서 `z2 z0 z1 z3` 는 확인 화면 안 예시 데이터 순서라서 그렇고, 실제 앱은 API 가 준 `zones` 순서대로 그리면 된다.

### 채널 표 (시연용, 12/9)

`backend/app/zone/channels.py` 와 같은 표. 번호는 IPTV 지상파·종편 번호를 본뜬 것이라 실제 셋톱 번호와 다를 수 있다. 바꾸면 두 곳 다 고칠 것.

| CH | 7 | 9 | 11 | 19 | 101 | 102 | 103 | 104 | 105 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 방송국 | KBS2 | KBS1 | MBC | TV조선 | LG Channels | LG Channels | LG Channels | LG Channels | LG Channels |
| 방송 | 불후의 명곡 | 역사저널 그날 | 나 혼자 산다 | 미스터트롯3 | 추억의 콘서트 | 동물의 왕국 | 주말 텃밭 교실 | 그때 그 거리 | 손으로 만드는 하루 |

번호로 바로 가기는 음성으로만 ("7번 틀어줘", "엠비씨로 돌려", "KBS2 틀어줘"). 음성 API 응답 `actions[0]` 이 `intent:"channel", value:"set", number:7` → `TVRemote.channel(7)`. 12/10 사용자: 어느 번호를 말하든 그 채널로(1~999). 표에 없는 번호는 `CH 23` 띠 + 예시 방송 중 하나, 방송국 이름만 아는 채널(5 SBS·13 EBS·15 JTBC·16 MBN·17 tvN·18 채널A, 시연용 번호)도 같음. 숫자 패드는 안 만듦.

직접 돌린 채널이라 ZONE 방송이 아님(`fromZone=false`) → 12/1 결정대로 그 시간대 자동 편성은 멈추고, 끝날 때쯤 예고 띠로 하루표 복귀.

### 확인 화면이 부르는 ZONE 기능 API

백엔드가 화면을 내줄 때(`http://localhost:8000/api/zones/demo1/voice/tv`)만 진짜로 부른다. 파일로 열면(Live Server·artifact) "서버 없이 연 화면" 안내가 나온다.
어르신 id 는 `GET /api/zones/{id}/features/who` 로 받는다 (`demo1` 처럼 DB 에 없으면 DB 첫 어르신). 외부 연결 기본값은 가짜(시연 샘플) → `sample=true` 는 TV 밖 API 줄에만 표시.

| 기능 칸 | 부르는 API |
| --- | --- |
| 레시피·장보기 | `GET …/features/where?title=&theme=food` → 첫 음식 레시피를 바로 `POST …/features/recipe {dish, program_id, servings?}` (일반 요리법 + 장보기 `share_text`) |
| 가고 싶은 곳 | `GET …/features/where?title=&theme=travel` → `POST …/features/places` · `GET …/features/places` · `DELETE …/features/places/{id}` |
| 최애·공연 | `GET …/features/favorites` · `GET …/features/concerts` · `GET·PUT …/features/prefs` (가수 정하기) |
| 취미 가이드 | `POST …/features/hobby {topic}` |
| My Point (12/11) | `GET …/features/point?theme=&title=&video=&program_id=` → 제목에 나온 곳·음식(이름·한 문장·설명·실제 사진·볼거리). 유튜브·LG 채널 칸도 물음. 기능 칸을 실제 편성 칸에서 열 때는 잘린 이름 대신 전체 제목으로 물음(`flows.js` 가 `fxFood`·`fxPlaces`·`fxHobby` 를 감쌈). 사진 확인 쪽 `/api/zones/photos` |
| 칸마다 틀 영상 (12/11) | `POST …/tv/plan` 의 칸에 `video{id,title,channel,start,how}` · `swapped`. 규칙: ① 편성 제목과 같은 프로그램 영상(`how=program`) ② 없으면 같은 결만(뉴스·체조·클래식 같은 갈래 `topic`, LG 채널 칸은 손으로 짝지은 `lg_stand_in.json` = `stand_in`) ③ 그것도 없으면 그 칸을 유튜브 영상 칸으로 바꿈(`swapped` = 원래 제목). 제목과 다른 영상은 안 틂. ZONE 주제에 안 맞는 영상은 `topic_off.json` 에 적어 거름(팀원 `video_pool.json` 은 안 고침). `flows.js` 가 `video` 를 화면에 연결하고, 영상 없는 채널은 그림만 보임 |
| 시각 · 채널 (12/11) | 폰 리모컨 위 시각과 '오늘' 줄 = 실제 한국 시각(주소에 `?clock=HH:MM` 이면 그 시각 고정). 20초마다 보고 지금 칸이 끝났으면 편성을 다시 받음. 채널 ▲▼·"다음 영상으로 넘겨 줘" = U+ 셋톱 번호 순서로 다음 채널(셋톱의 모든 채널. 틀 영상이 없는 채널은 서버 `GET …/tv/find?title=` 로 그 프로그램 영상을 유튜브 공식 채널에서 찾고(`ZONE_YOUTUBE=api` + `ZONE_YOUTUBE_API_KEY`, 하루 약 90번, 찾은 것은 `backend/data/zone_yt_found.db.json` 에 남음), 못 찾으면 이름·그림만, 번호로 부르면 어느 채널이든 감). "다음 방송 틀어 줘" = 보던 편성표의 다음 칸 |
| 문화 탐방 | `GET …/features/culture-note?title=&theme=culture` (+ 장소 저장) |
| 팬 캘린더 · 운동 기록 | `GET …/features/fan-calendar` · `GET …/features/exercise` |

**12/10 방송 중 ZONE 사이드바 = ZONE 입구만** (사용자 정정: 기능까지 다 띄우면 보기 피곤 → 사이드바엔 ZONE 들어가는 칸만, 레시피 등 기능은 ZONE 안에서). 여는 법: 03 에서 **확인 두 번 빠르게(0.3초 안)** (당장은 이 방식, 바뀔 수 있음) 또는 정보 띠 '✦ 이 방송 더 보기'. 확인 한 번 = 정보 띠(편성)는 원래대로. 위 = 지금 방송의 ZONE 큰 카드(요리 방송 → '오늘 뭐 먹지?', 이름만. 안에 든 기능 줄은 넣지 않음), 아래 = 나의 ZONE 나머지. 포커스 id `sz0`~ (위에서부터). 확인 = 그 ZONE 화면 06 (뒤로 = 방송), 사이드바 뒤로 = 닫기(두 번 눌러 열었으면 방송만, 버튼으로 열었으면 정보 띠). 드라마·예능은 추억 ZONE, 뉴스·동물 등 ZONE 없는 방송은 '아직 나의 ZONE에 없는 방송' 한 줄 + ZONE 목록.

**12/10 음성 "저게 뭐야?" → My Point → ZONE**: 서버 음성 `where` 가 "저게/저거/이게 뭐야(머여)", "저 음식 뭐야", "마이 포인트"도 알아들음(가리키는 말 + 뭐, 짧은 말만. "자막이 뭐야"·"가수 이름이 뭐야"는 아님) → My Point(10). My Point 맨 아래 `adv` = '{그 방송의 ZONE} 들어가기 ›' → 06 (포커스는 ZONE 기능 버튼, 뒤로 = My Point). ZONE 없는 방송이면 전처럼 레시피·지도.

**12/10 음성 목적 5묶음 + 새 뜻 5개** (사용자 결정): 서버 응답 `actions[].group` = 틀기·바꾸기 / 이 방송 더 알기 / 내 편성 맞추기 / TV 조작 / 도움. 새 뜻 → 이 화면의 VOICE 문장(같은 뜻이면 서버 `match` 로 이 문장이 옴):

| 서버 뜻 | 이 화면 문장 | 하는 일 |
| --- | --- | --- |
| `next_program` | 다음 방송 틀어줘 | 편성표 다음 방송 (전부터 있던 문장, 이제 서버도 알아들음) |
| `other_now` | 이거 말고 딴 거 볼래 | 같은 시각 다른 방송, **이번 칸만** (하루표 그대로). "딴 거·다른 거"는 이쪽, "분위기·느낌" 말하면 `other_mood` |
| `zone_side` | 이거 더 보여줘 | 03 에서 이 방송의 ZONE 사이드바. "이런 거 더"처럼 종류를 말해야 `more_like`(취향 더하기) |
| `save` | 담아 줘 | 기능 화면 = 고른 카드(없으면 첫 카드) 담기 · My Point = 저장(요리면 레시피 정리) · 03 = My Point 열고 같은 버튼 |
| `share` | 가족한테 보내 줘 | 기능 화면 = LG 버디 미리 보기 · My Point = 카카오톡 버튼 · 03 = My Point 열고 같은 버튼 |
| `help` | 뭐라고 말하면 돼? / 지금 뭐 해? | 온보딩 3문장 안내 / 지금 방송 이름 (안내 글만) |

"안 들려"·"크게 해 줘"(소리 낱말 없음)는 `volume:up` 되묻기. 온보딩 3문장 = “요리 틀어줘” · “저게 뭐야?” · “소리 키워줘” (`voice.EXAMPLES`).

**12/10 기능 화면 모양** (글자 목록 → 한눈에): 맨 위 `내 취향` 한 줄(왜 이걸 보여 주는지) + 기능마다 그림.

| 기능 칸 | 화면 | LG 연동 자리 (지금은 미리 보기만) |
| --- | --- | --- |
| 레시피·장보기 | 음식 사진 크게 + 재료 칩(그대로 장보기 목록) + 순서 3개씩 | LG 버디로 가족에게 장보기 부탁 |
| 가고 싶은 곳 | 방송 속 장소 사진 카드(확인 = 담기) + 우리나라 지도 그림에 담은 곳 번호 핀 · 모아 보기 | LG Travel+ (여행 영상·가기 좋은 때) · LG 버디 |
| 최애·공연 | 최애 방송 포스터 카드 3장 + 공연 티켓(D-day·장소·예매처, KOPIS 포스터 있으면 씀) | LG 버디로 예매 부탁 |
| 취미 가이드 | 주제 그림 + 준비물 칩 + 순서 + 기록 팁 | — |
| 문화 탐방 | 종이 수첩 카드 + 종류 도장(유적·전시), 오른쪽 '내 탐방 수첩' 도장 6칸 | LG Travel+ · LG 버디 |
| 팬 캘린더 | 다음 경기 큰 카드 + 7일 달력 | webOS My Page 응원 팀 위젯 |
| 운동 기록 | 이번 주 일수·분 + 7일 도장 줄 + 오늘 아침·저녁 운동 방송 | — |

사진: API `image` 가 `sample:<이름>` 이면 이 파일에 든 예시 사진(실제 그곳·그 음식 사진 아님 → TV 밖 API 줄에 적음), 비어 있으면 주제 그림(직접 그린 SVG). 실제 서비스는 이 칸에 식약처 레시피 DB 완성 사진·한국관광공사 TourAPI 사진 주소를 넣으면 화면은 그대로. 지도 그림은 타일·인터넷 없이 그리는 한 장(해안선 대략, 울릉도·독도 포함) → 아래 OpenStreetMap 지도는 이제 My Point(10)만 씀.

음성 "이 레시피 정리해줘" = 지금 방송(요리가 아니면 예시 요리 방송)의 첫 음식 레시피를 바로 연 fx 화면 (`TVRemote.say`).

**지도** (My Point): OpenStreetMap 타일 그림(`https://tile.openstreetmap.org/{z}/{x}/{y}.png`, **API 키 필요 없음**)을 칸에 깔고 장소 좌표(`lat`·`lng`)에 번호 핀. 리모컨 화면이라 끌기·확대 없이 장소가 다 들어오는 한 장. 출처 표시 `© OpenStreetMap contributors` 필수, 타일 서버는 많이 쓰면 막히므로 시연용(실제 서비스는 자체·유료 타일 서버). 좌표는 지금 시연 샘플(시군청 근처 대략값)이라 같은 시군 장소는 핀이 옆으로 나란히 꽂힘. 실제 좌표는 `ZONE_GEOCODER=nominatim`(역시 키 없음)으로 켬.

`title=` 는 편성표 id 대신 방송 이름: 편성표에 있으면 그날 회차, 없으면(확인 화면 예시 방송) 저장 안 하는 임시 방송으로 회차 정보를 찾고 `program_id = title:<주제>:<날짜>:<이름>` 을 돌려준다. 이 id 로 레시피·장소 저장을 그대로 부르면 된다.

## 4. 백엔드 API 모양

`contracts/openapi.json` (자동 생성) · `frontend/src/shared/api/rest.ts` 의 `Zone*` 타입. 자세한 설명은 `docs/명세.md` 5절, 코드는 `backend/app/zone/api.py`.

### 편성표는 엔진 결과 (12/10, `backend/app/zone/tvplan.py`, 확인 화면 전용이라 openapi 밖)

백엔드가 이 화면을 내줄 때(`/api/zones/{id}/voice/tv`)만. 파일·Vercel 로 열거나 서버가 실패하면 예전 고정 예시 그대로.

| 언제 | 부르는 것 | 화면 |
| --- | --- | --- |
| 열 때 | `GET /api/zones/{id}/tv/setup?per=16` | 처음 설정 2단계 후보 = 고른 장르의 그날 편성표 프로그램 (장르마다 16개, 어린이·강의·광고성 빼고 시즌 중복 합침) |
| 처음 설정 2단계에서 말하거나 검색칸에 칠 때 | `GET /api/zones/{id}/tv/setup/search?q=` | 말에서 군말("나오는 거"·"찾아줘")을 걷고 편성표 1주치(시연일 앞뒤 7일)의 실제 프로그램만 제목·출연자·장르로 찾음. 없으면 "못 찾았어요" (지어내지 않음) |
| 열 때 · 2단계 들어갈 때(미리) · 설정 끝 | `POST /api/zones/{id}/tv/plan` `{genres, series, clock}` | 처음 편성(03)·확인 정보 띠·홈 큰 화면·전체 편성표(05)·ZONE 편성(06)·취향 더하기/넓히기(07·08·'바뀜')·추천 조합(09)·채널 ▲▼ |

- 처음 설정만 마친 새 어르신(기록 0, 고른 장르·프로그램 = 첫날 정보)을 요청 안에서만 만들어 **팀 v2 엔진**(load_inputs → build_plan)에 넣음. DB 에 아무것도 안 씀
- 시각 = 시연일(12/1) + 지금 시각. 주소에 `?clock=19:30` 을 붙이면 그 시각으로 (리허설용)
- 채널 ▲▼ · 음성 번호 = DB 채널표(번호순 216개)와 그 시각 방송. 왼쪽 위 `CH 번호`·방송·시간, 오른쪽 위 방송사
- 사진은 엔진에 없어 주제·장르별 그림. 칸별 고른 이유는 TV 에 안 띄움(관리자용). 긴 제목은 13자로 줄임
- **채널 띠 · ZONE 출처 (12/10)**: 편성표·ZONE·채널 ▲▼로 방송이 바뀌어 틀릴 때마다 위에 4초 — 왼쪽 위 `CH 번호`(LG 채널·유튜브·광고 칸이면 그 이름)·방송·시각, 오른쪽 위 방송사(LG 채널이면 '무료 · 광고'). ZONE 편성은 팀 ZONE 자동 편성(`service.timeline` 길: 적합한 실시간 → LG채널·유튜브 채우기 → 광고, 팀 PR 58) 그대로. 카드 3칸은 광고를 빼고, LG 채널 칸이 뒤에 있으면 세 번째 칸으로 당겨 보임. 유튜브·광고 칸은 그 영상(`embed_url`)을 그대로 틂. '샘플' 글자는 TV 에 안 띄움. 조합 ZONE 제안(09)은 실시간만.
- **시연용 빨리 감기 (진행자만, 키보드)**: `Shift+F` = 3일 뒤로(한 번 더 = 6일) · `Shift+R` = 되돌리기. 리모컨·TV 에 단추 없음.
  고른 취향 + 시연 중 8초 넘게 본 방송(+지금 보는 방송)을 씨앗으로 서버가 가상 시청 기록을 규칙으로 만들어(`days_after`, `watched`) 팀 엔진·ZONE 취향을 다시 돌림 → 전/후 편성을 나란히 보여 주고 확인 = 바뀐 편성. 같은 입력이면 같은 기록, DB 저장 없음

## 5. 음성 (눌러서 말하기) 연결

말은 **뜻 파악 API** 가 알아듣고, TV 화면은 버튼을 눌렀을 때와 같은 길로 움직인다. 코드는 `backend/app/zone/voice*.py`·`stt.py`.

```
폰 리모컨 (누른 채로 녹음) ──▶ POST /api/zones/{senior_id}/voice/audio   본문 = 녹음 파일 그대로
                                                   │  (리모컨 백엔드가 받아서 넘겨도 되고, 폰이 바로 불러도 됨)
                                                   ▼
        { heard, status, actions[], say, match } ──▶ TV 화면: status 가 do 면 실행, say 는 화면 글자·TTS 로
```

| 보낼 것 | 설명 |
| --- | --- |
| 본문 | 녹음 파일 바이트 (webm·mp4·m4a·wav·mp3·ogg, 2MB 까지). `Content-Type: audio/webm` 처럼 형식을 적음. 브라우저 `MediaRecorder` 결과를 그대로 보내면 됨 |
| `?screen=s03` | 지금 화면 id. "이거 어떻게 하는 거야?" 에 그 화면 쓰는 법으로 답함 |
| `?zone_ref=theme:food` | 지금 보는 ZONE (있으면). "이런 방송 더 보여줘" 가 그 ZONE 에 걸림 |
| `?program=한국인의 밥상` | 지금 방송 제목. "이 방송 빼줘" 답에 넣음 |
| `?candidates=문장` (여러 번) | `TVRemote.state().voice` 목록. 같은 뜻인 문장을 `match` 로 돌려줌 → `TVRemote.say(match)` |

글자로 보낼 땐 `POST /api/zones/{senior_id}/voice` 에 JSON `{text, screen, zone_ref, program, candidates, pending}`.

| 받는 것 | 뜻 |
| --- | --- |
| `status: "do"` | 바로 실행. `actions` (두 명령이면 2개, 말한 순서) |
| `status: "confirm"` | 되물음. `say`("자막을 켜 드릴까요?")를 들려주고, 다음 말을 보낼 때 `pending` 에 `actions[0]` 을 그대로 넣음 → "응" 이면 `do`, "아니" 면 `cancel` |
| `status: "guide"` | 9개 밖의 말·욕설. `say` 에 안내와 예시 |
| `status: "retry"` | 못 들음·잡음. "한 번 더 말씀해 주세요" |
| `actions[].intent` | `zone_on`(+`zone_ref`) · `more_like` · `other_mood` · `exclude` · `go_back` · `help` · `caption`(+`value` on/off) · `where` · `recipe` |
| `actions[].screen` · `api` | 확인 화면에서 갈 화면 id, 이어서 부를 우리 API (없으면 화면 안에서 처리) |
| `say` | 어르신께 보여 주고 읽어 줄 한 줄 (TTS 에 그대로 넣으면 됨) |

받아쓰기(STT)는 둘 중 하나
| 방법 | 키 | 어떻게 |
| --- | --- | --- |
| 브라우저 내장 (기본) | 필요 없음 | 폰·PC 브라우저의 `SpeechRecognition`(`lang="ko-KR"`)으로 글자를 얻어 `POST …/voice` 에 `text` 로 보냄. 크롬·엣지·사파리에서 됨 (파이어폭스·TV 브라우저는 안 됨). 소리는 브라우저 회사 서버에서 처리됨 |
| 서버 (선택) | `OPENAI_API_KEY` | 녹음을 `POST …/voice/audio` 로 보냄. `backend/.env` 에 `STT_PROVIDER=whisper` |

뜻 파악은 Claude 가 돕는다 (`backend/.env`)
```
LLM_PROVIDER=claude
ANTHROPIC_API_KEY=sk-ant-...
```
- 짧고 또렷한 말("자막 켜줘")은 규칙이 바로 실행하고, 꼬아 말한 말·긴 말·규칙이 모르는 말은 Claude(`claude-haiku-5-5`, 답은 이름표 한 줄)가 9개 중 하나로 판단한다
- 키가 없거나 Claude 가 3초 안에 답을 못 하면 규칙만으로 답한다 (멈추지 않음)

지킬 것
- **휴대폰 마이크는 https 나 localhost 에서만 켜진다** (두 방법 모두). 폰에서 `http://192.168.…` 로 열면 안 됨 → 시연 땐 https 주소(터널 등)가 필요

### TV 가 말로 대답하기 (12/10, `index.html` 의 `speakOut` 한 곳)

| 규칙 | 내용 |
| --- | --- |
| 언제 읽나 | **말로 물었을 때만.** 음성 시트 문장 · `TVRemote.say` · `{tvVoice}` · `{tvSpeak}`. 예고 띠·자동 전환·리모컨 버튼 결과는 소리 없음 (예고 소리 기본 꺼짐 결정 그대로) |
| 무엇을 읽나 | 화면이 따로 대답(토스트)하면 그 말, 없으면 서버 `say`. 괄호 속 시연 안내는 안 읽음. 되물음·못 알아들음도 TV 가 읽음 |
| 끊기 | 새 대답이 오면 하던 말을 끊음. 대답 뒤 5초 안의 늦은 대답(담기 등)도 읽고, 그 사이 리모컨 버튼을 누르면 끝 |
| 방송 소리 | 말하는 동안 시연 영상 소리를 30% 로 줄였다 되돌림 |
| 목소리 | 브라우저 내장(`speechSynthesis`, ko-KR, 키·서버 없음). 한국어 목소리가 없으면 글자만. 크롬은 그 탭을 한 번 눌러야(클릭) 소리가 남 |
| 끄기 | 오른쪽 아래 `TV 말소리(대답 읽기)` 버튼 · `?speech=off` · `TVRemote.speech(false)` (브라우저에 기억) |
| 밖에서 보낼 때 | `{tvSay, speak, id}` · `{tvChannel, speak, id}` · `{tvSpeak, id}` · `{tvVoice: 응답, id}`. `id` 가 있으면 TV 가 `{tvHeard: id}` 로 답함 → 말하기 시험 화면은 TV 탭이 없을 때만 직접 읽음 |
| 갈아 끼우기 | 팀원 TTS(`app/voice` 어댑터)로 바꿀 땐 `speakOut(text)` 안만 바꿈 (서버 wav 를 `new Audio` 로 재생 등) |

폰 리모컨(이 저장소 `remote-controller/`, 팀원 저장소에서 복사해 12/10 기능 추가. 맨 위에서 `pnpm relay`·`pnpm remote`): 누른 채 말하면 폰 브라우저가 받아쓴 글자를 `{"type":"voice.text","data":{text, alts}}` 로 중계에 보냄 → TV 가 `POST /api/zones/{id}/voice` 에 지금 화면·방송·문장 목록·되물음과 같이 묻고 → 실행·대답 읽기 → `{"type":"voice.reply","data":{heard, status, say}}` 를 폰에 돌려줌(폰 화면에 들은 말·대답). 서버 없이 연 화면(Vercel)은 목록 문장과 똑같이 말한 것만 알아들음. 중계 서버도 이 두 신호를 넘기게 바뀌어야 함(옛 중계는 `remote.press` 만 넘김).

혼자 시험: 서버를 켜고(`pnpm dev:be`) 같은 브라우저에서 두 탭을 연다.
- `http://localhost:8000/api/zones/demo1/voice/tv` : 이 확인 화면
- `http://localhost:8000/api/zones/demo1/voice/test` : 눌러서 말하기 (글자로도 시험 가능). 알아들은 말이 TV 탭으로 넘어감

정확도 다시 재기: `cd backend && uv run python -m app.zone.voice_eval --fails` (규칙만). Claude 포함은 `--llm --save-llm voice_llm_real.json`(키 필요, 끝에 Claude 호출 성공·오류·늦음 수가 나오고 답을 파일로 남김) 또는 `--llm-cache app/zone/voice_llm_real.json`(12/9 에 진짜 Claude API 가 한 답, 키 없이 다시 재기).

## 6. 시연용 대체 영상 (유튜브 · 실제 방송 아님)

방송 신호가 없어서 03 재생 화면은 그림이었다. 이제 편성 칸을 틀면 **같은 장르의 유튜브 공식 채널 영상**이 그 자리에서 재생된다 (딥링크: 영상 ID + 시작 초). TV 화면 위 "시연용 대체 영상 · 실제 방송 아님" 표시는 12/10 사용자 요청으로 뺐다 (영상 제목·출처 채널은 TV 화면 아래 줄에 계속 나옴).

| 무엇 | 어디 |
| --- | --- |
| 영상 목록 (ZONE·제목·채널·영상 ID·시작 초·길이·확인 날짜) | `backend/app/zone/demo_videos.json` (원본) → `demo-videos.js` (자동 생성: `cd backend && uv run python -m app.zone.demo_video`) |
| 고르는 규칙 | ① 칸 제목에 프로그램 이름이 있으면 그 영상 ② 아니면 그 장르에서 안 쓴 영상을 차례로 (시작 자리는 날마다 다름) ③ 다 쓰면 처음부터. `backend/app/zone/demo_video.py` |
| API | `GET /api/zones/demo-videos?zone=` 목록 · `GET /api/zones/{senior_id}/{ref}/videos` ZONE 편성 칸마다 영상 · `GET /api/zones/demo-videos/match?title=&genre=&seq=` 하루표 칸 하나 |

**여는 법 (중요)**: `index.html` 을 더블클릭(file://)으로 열면 유튜브가 재생을 막는다(오류 153, 보내는 주소가 없어서). 아래 둘 중 하나로 연다.
- 서버를 켠 김에: `pnpm dev:be` → `http://localhost:8000/api/zones/demo1/voice/tv`
- 서버 없이: 이 폴더에서 `python -m http.server 5500` → `http://localhost:5500`

| 해 볼 것 | 보이는 것 |
| --- | --- |
| 오른쪽 **시연용 대체 영상** 줄의 ZONE 버튼(요리·여행·…·운동) | 그 장르 영상이 03 화면에서 재생. 누를 때마다 다른 영상 |
| 평소 흐름 (홈 → ZONE → 방송 시작, 편성표에서 방송 고르기) | 그 방송 장르의 영상. `한국인의 밥상` 칸은 한국인의 밥상 영상 |
| 마이크 → "이거 말고 딴 거 볼래" (03 화면) | 편성은 그대로 두고 이 칸만 같은 장르의 다른 방송·영상으로 바뀜. 엔진 `GET /api/zones/{id}/{ref}/other` 규칙을 흉내: 1·2번째는 다른 실시간 방송(switch) → 3번째는 LG 채널(lg) → 4번째는 "바꿔 드릴 방송이 없어요"(none). 진짜 후보는 API 응답에서 확인. 다음 방송(예: 한국인의 밥상) 영상은 그 칸을 위해 아껴 둠 |
| 리모컨 음량 +/− | 영상 소리 (브라우저가 자동 재생 소리를 막으면 소리 없이 시작 → 음량 + 를 누르면 남) |
| 영상이 끝남 | '방송 끝까지 보기'와 같은 길 (다음 방송·취향 카드) |
| 퍼가기가 막힌 영상 | 알림 한 줄 뒤 같은 장르 다른 영상으로 넘어감 |

`TVRemote.state().video` = `{id, zone, title, playing, notice}` (03 화면에서만).

**전체 점검**: `http://localhost:8000/api/zones/demo1/voice/video-check` (또는 `http://localhost:5500/video-check.html`) → '점검 시작'. 목록의 영상을 전부 소리 없이 틀어 보고 재생됨/안 됨·길이를 표로 보여 준다 (2~3분). 아직 사전 확인을 못 한 영상(`checked: null`, 화면엔 안 씀)도 같이 본다. '결과 복사'로 나온 글을 넘기면 목록에 반영한다.

주의: 영상은 저장소에 담지 않고 유튜브 재생기로만 튼다. 유튜브 약관상 재생기 위에 글자를 덮는 건 정식 서비스에선 안 되므로 **시연·확인용**으로만 쓴다. 영상 주인이 퍼가기를 끄거나 지우면 그 영상은 안 나온다 → 시연 전에 '전체 점검'을 한 번 돌린다.

**12/10 기본 장르 6개 + 동물·사랑 기능**: 홈 '나의 ZONE' 한 줄에 6칸(음식·여행·추억·배움·동물·사랑, 칸 위 짧은 말 + 이름, 고른 칸의 아래 줄은 '나의 ZONE' 옆). ZONE 기능 탭 9개 — `동물 친구`(`GET …/features/animals`: 오늘 남은 동물 방송을 제목의 동물로 묶음) · `인연 카드`(`GET …/features/love-cards`: 오늘 인연 방송·편성표 출연자). 카드 확인 = 지금 하는 방송이면 틀고 아니면 시각 안내. 둘 다 편성표 사실만, 그림은 임시 그림(에셋 받으면 교체).

**12/10 기능 화면 오류 고침**: 팬 캘린더 = 제목 앞 `[팀:팀]` 인 경기 방송만(하이라이트·지난 시즌 재방 뺌), 끝난 것 빼고 날짜 칸 대표는 생중계 먼저 / 최애·공연 = 기록이 없어도 오늘 남은 추억 방송, 고를 이름은 편성표 출연자 칸 이름만(지어낸 가수 보기 뺌), 공연 자료(KOPIS) 연결 전엔 '준비 중' / 운동 = 지금 뒤 방송만. 세 화면 모두 `?at=` 로 화면 시각을 넘김

**12/10 오후 ZONE 기능 확정안** (위 '기본 장르 6개 + 동물·사랑 기능' 대체)

| 무엇 | 지금 동작 |
| --- | --- |
| 홈 앞줄 | 음식·여행·추억·배움·동물 5칸. 사랑·드라마·예능·뉴스·응원·운동은 숨김 ZONE (말로 부르면 열림) |
| 취향 말하기 | "나 로맨스 재밌어해" → 그 ZONE 이 홈 맨 앞 칸으로(`zone_like`), "로맨스 안 좋아해" → 내려감. 바뀔 때 한 줄로 알리고 되돌리는 말을 같이 알려 줌 |
| 내 폰으로 보내기 | 'LG 버디로 내 폰에 보내기'. 같은 방(`?room=`) 폰 리모컨(`/preview/phone/`)에 글이 실제로 도착(중계 `buddy.note` → 폰 `buddy.ack` → TV "내 폰에 도착했어요"). 폰이 없으면 붙을 때 다시 보냄. 실제 LG 버디 연동 자리 |
| 음식 | 장보기 목록 내 폰으로 + '스마트 가전으로 요리하기'(LG ThinQ 연동 자리: TV → 버디로 내 폰 → 폰 ThinQ 앱 → 가전. 지금은 레시피가 폰에 도착하는 데까지) |
| 여행 | '나들이 계획 짜 주기'(`GET …/features/outing`): 담아 둔 곳을 지역으로 묶어 가까운 순서로 하루 3곳, 폰에는 지도 주소까지. 여는 시간·걸리는 시간은 만들지 않음. 영상·가기 좋은 때·예약은 LG Travel+ 자리 |
| 추억 | 공연 일정만 내 폰으로(예매 대행은 추후 연동 자리) |
| 배움 | 취미 가이드 + 'LG 이지 TV로 더 해 보기'(키오스크 연습·두뇌건강 게임 연동 자리) |
| 동물 | '우리 집 동물 앨범': 폰 리모컨 '사진 보내기' → 중계 `buddy.photo` → TV 앨범(이 브라우저에 12장까지 남김). 아래 버튼 = 오늘 동물 방송. LG 버디 가족 사진 연동 자리 |
| 일반 질문 | "지금 몇 시야"·"넌 누구야" = 바로 대답, 건강·약·돈 = 의사·약사·가족 안내, 뉴스 = 뉴스 ZONE 되묻기, 상식 = AI 한두 문장(키 없으면 기존 안내), 날씨는 안 함. 주소에 `?clock=` 이 있으면 그 시각으로 답함 |
| 그림 | `pics.js` = 팀이 생성 도구로 만든 AI 생성 그림 23장(실제 방송 장면·실제 그 요리 사진 아님). 백엔드가 화면을 내줄 때 한 장으로 합쳐 줌 |

폰 리모컨을 같은 서버에서 열기: `/api/zones/{id}/voice/phone?room=방이름` (빌드본 `frontend/preview/phone` 을 한 장으로 내주고, 이 서버의 중계에 붙게 함). TV 는 `/api/zones/{id}/voice/tv?room=방이름`.
