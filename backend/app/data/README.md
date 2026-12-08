# 데이터 수집 설계 (A · 데이터)

> 이 폴더(`backend/app/data/`)의 작업 기준. 다른 담당이 기대는 약속(DB 칸, 채널 번호 규칙, 외부 자료 출처)은 `docs/명세.md` 에도 적는다.
> 처음 작성: 이슈 #12 (2026-11-27) · 수집 DB: 이슈 #24 (2026-11-30) · U+ 받기: 이슈 #28 (2026-12-01) · 제목 정리·시리즈 묶기: 이슈 #31 · 후보 채널·진열대: 이슈 #33 · 장르·방송 공백·테스트 세트: 이슈 #36 · TMDB 출연진: 이슈 #39 · 테스트 세트 출연자 선호: 이슈 #42 · 편성 꼬리표·지난 진행자·시연일 점검: 이슈 #44 · LLM 어댑터·검색 없는 작업: 이슈 #47

## 출처
| 순서 | 출처 | 가져오는 것 | 비고 |
| --- | --- | --- | --- |
| 기준 | U+tv 홈페이지 채널 안내 | 후보 채널, 시간표, **U+ 채널 번호** | 오늘 포함 5일치, **시작 시각만** 있음. epg2xml LG 코드 참고 (https://github.com/epg2xml/epg2xml/blob/main/epg2xml/providers/lg.py), 코드는 복사하지 않음 |
| 보강 1 | 스카이라이프 편성표 | 출연진, 세부 장르, 생방송 여부 | 같은 채널 + 가까운 시각 + 비슷한 제목으로 U+ 방송과 짝지음. **옛 주소 `…/api/api/public/tv/schedule/YYYYMMDD` 는 404 → 새 주소 찾기 이슈 #29** |
| 보강 2 | TMDB | 시리즈 출연진(고정/게스트 구분), 인물(동명이인) 확인 | API 키는 `backend/.env` → `settings` 로만 읽음 |

## 원칙
- **수집에 수작업 없음.** 규칙으로 안 되는 빈칸·애매한 판단만 LLM이 맡는다.
- LLM 결과는 **정해진 JSON 형식**으로 받고 서버가 검사한다. 판단 결과는 저장해 같은 질문을 다시 하지 않는다.
- 테스트에서는 **가짜 LLM**, **가짜 응답**(값이 전부 가상)만 쓰고 네트워크를 쓰지 않는다.

## 흐름 (`pipeline.py`)
```
받기(sources) → 원본 저장(raw_store) → 정리(normalize) → 출처별 저장 → 짝짓기(merge) → 보강(enrich) → 공통 DB 넣기(load)
```
> **지금 동작하는 범위 (#36)**: U+ 받기 → 원본 저장 → 정리 → 출처별 저장 → 시리즈 묶기 → 후보 채널 고르기 → (`--load`) 진열대(공통 DB) 넣기 → (`python -m app.data.testset`) **실제 편성 기반 테스트 세트**. 짝짓기·보강·실패 시 대체는 그 뒤.
> `--reparse`: 받지 않고 저장된 원본으로 그 날짜들을 다시 정리 (정리 규칙을 고친 뒤). `--load` 는 `--fake`(또는 test 프로필)와 같이 쓸 수 없음.
> 여러 날: `--from 2026-12-01 --to 2026-12-05`. `--load` 를 주면 그 날짜들의 후보 채널 편성만 공통 `programs` 에서 바꿈.
> `--series-only`: 받지 않고 저장된 방송으로 제목 정리·시리즈 묶기만 다시 (규칙을 고친 뒤 옛 데이터에 적용할 때).
- **매일 새벽 자동 수집.** 실행 입구는 `uv run python -m app.data --date YYYY-MM-DD` (매일 돌리는 방법은 나중에 정함)
- **실패 시**: U+ 실패 → 스카이라이프만 / 둘 다 실패 → 전날 저장본으로 진행
- U+ 는 시작 시각만 있으므로 **끝 시각 = 같은 채널 다음 방송의 시작 시각**
- 장르는 `data/sample/genre_map.json` 표준 장르로 바꾼다

## U+ 받기 (`sources/uplus.py`)
- 주소 하나: `GET https://www.lguplus.com/uhdc/fo/prdv/chnlgid/v1/tv-schedule-list`
  - 인자 없이 → 채널 목록 `brdCntrTvChnlIDtoList`(347개 안팎) + 채널 장르 `brdGnreDtoList`
  - `urcBrdCntrTvChnlId=<채널ID>&brdCntrTvChnlBrdDt=YYYYMMDD` → 그 채널의 그날 편성 `brdCntTvSchIDtoList` (+ 채널 목록이 매번 중복으로 붙음)
- 채널 번호는 지역 방송이 나눠 쓴다 (예: 5번 = SBS·TJB·KNN…). 채널은 번호가 아니라 **U+ 채널 ID** 로 구분
- 하루 수집 = 채널 목록 1번 + 채널마다 1번 (약 350번), 간격 1초 → 6~7분
- 원본: 채널 목록은 하루 1번(`kind="channels"`, `key=날짜`), 채널별 편성은 중복 채널 목록을 뺀 뒤 저장(`kind="schedule"`, `key="날짜:채널ID"`)

**사이트 부담 줄이기 (`sources/http.py`)**
- 요청 사이 최소 1초 (앞 요청이 끝난 때부터), 시간 제한 10초, 실패하면 재시도 2번 (더 오래 쉬었다가)
- 4xx(404 등)는 다시 해도 같으므로 재시도하지 않음 (429 는 재시도)
- User-Agent 는 브라우저로 꾸미지 않고 `LG-Tune student project (...)` 로 정체를 밝힘
- 한 채널이 실패해도 나머지는 계속(응답 모양·항목 칸 모양이 이상해도). 실패 채널은 `collect_runs.counts["failed_channels"]`, 상태는 `partial`
- 같은 채널·같은 날을 다시 받으면 그날 옛 방송 줄을 지우고 새로 넣음 (시작 시각이 바뀐 옛 줄이 남지 않게)
  - 단, 일부 방송의 시작 시각이 없으면 지우지 않고 덮어쓰기만 (`counts["incomplete_channels"]`). 요청 날짜와 다른 항목은 넣지 않음 (`counts["other_day_items"]`)

**정리 규칙 (`normalize.py`)**
- 끝 시각 = 같은 채널 다음 방송 시작. **단 그 사이에 안내 항목(`방송 시간이 아닙니다` 등)이 있으면 안내 시작에서 끝남 (안내 = 방송 공백, 그 사이는 비워 둠).** 그날 마지막 방송은 모름(`None`). 계산한 끝은 `src_programs.end` 에 저장
- 요청 날짜와 다른 항목은 넣지 않음 (날짜 검사를 시작 시각 검사보다 먼저)
- 제목 정리는 `titles.py` (목록은 파일 맨 위 한 곳). 뗀 부분은 버리지 않고 `src_programs.extra` 에:
  | 표기 (예) | 칸 |
  | --- | --- |
  | `<재>`, `(재)` | `rerun` |
  | `[3부]`, `(1부)`, ` 2부`, `… 2부 : 부제` | `part` (+ `subtitle`) |
  | `[12회]`, `(12회)`, ` 7회`, `(3)`, `[3]` | `episode` (칸) |
  | `[1회-3회]`, `[2부(16~38회)]`, ` 1~2부` | `episode_range`, `part_range` |
  | 끝 `[부제]`, `[[부제]]`, 잘린 `[부제..` | `subtitle` |
  | `[최종회]`, `[첫회]` | `final`, `first` |
  | `(원어)`, `(자막)`, `(한국어 더빙)` | `lang` |
  | `(청주)`, `(광주 수중계)`, `(안동 참여)` | `region` |
  | 앞 `[자막]`, `[음성다중]`, `[tvN시네마]` … (`FLAG_LABELS`) | `labels` (떼어 냄) |
  | 앞 `[목록에 없는 꼬리표]` | `label`, `label_role="모름"` (**떼지 않음**, LLM 판단은 다음) |
  | 그 밖의 `<생>`, 앞 `(생)` | `tags` |
  | 앞 편성 꼬리표 `일일드라마`·`주말드라마`·`월화드라마`·`대하드라마` … (`SLOT_PREFIXES`) | `slot` (떼어 냄 → 본방 `일일드라마 욕망의 덫` 과 재방 `욕망의 덫` 이 한 시리즈) |
- 제목 속 `제28회 …배` 처럼 이름의 일부인 회차는 남김
- `방송 시간이 아닙니다(…)`, `성인 유료 채널`, `다음 방송을 준비 중입니다` 같은 안내는 건너뜀 (방송 공백)
- 실제 12/1 데이터(9,410편): 표기가 남은 제목 2,218편(76.4%) → 253편(97.3%). 남은 것은 일부러 남긴 '뜻 모를 앞 꼬리표' 211편 + 대회 이름 42편

## 시리즈 묶기 (`series.py`)
- 키 = **핵심 제목만, 채널 무관**: `title:<비교용 제목>` (띄어쓰기·문장부호 빼고 소문자). 지역 방송·재방 채널에 나와도 한 시리즈 (예: `나는 자연인이다` 22개 채널)
- 흔한 제목(`GENERIC_TITLES`: 뉴스·영화·특선영화 …)과 3글자 미만 제목은 합치지 않고 채널 계열별: `ch:<채널 계열>:<비교용 제목>`. **애매하면 나눠 둠**
- 채널 계열 = 같은 번호의 지역 방송 → 서울 이름 (`대전 KBS1` → `KBS1`)
- 묶기 전에 `raw_title` 로 제목 정리를 다시 해서, 규칙이 바뀌어도 옛 줄까지 맞춤 (몇 번 돌려도 같은 결과)
- 결과는 그 실행의 `collect_runs.counts["series"]` 에 남김. 시리즈 연결이 빈 방송이 있으면 경고
- 실제 12/1 데이터: 지금 키(`채널ID:제목`) 6,497개 → **3,709개** (채널 계열별로 나눈 것 73개)
- 등급 코드 0~4 → 전체/7세/12세/15세/19세. 방송 장르는 아직 U+ 코드 그대로(`src_programs.genre`), 표준 장르로 바꾸는 표는 다음 이슈
- 화질·자막·화면해설·수화는 `extra` 에

## 저장 위치
| 무엇 | 어디 | Git |
| --- | --- | --- |
| 원본 응답·출처별 채널/방송·인물·LLM 판단·실행 기록 | **수집 DB** `backend/data/collect.db` (A 내부용) | 올리지 않음 (`backend/data/*.db*`) |
| 결과 | 공통 DB `channels`(`number` = U+ 채널 번호)·`programs` | 올리지 않음 |

> 하루표 엔진은 수집 DB를 보지 않고 공통 DB의 `channels`·`programs` 만 본다 (명세 2장). 공통 표 모양은 바꾸지 않는다.

## 수집 DB 표 (`collect_db.py`)
같은 데이터는 덮어쓴다(upsert). 덮어쓰는 표에는 `updated_at`(마지막 갱신 시각)이 있다.

| 표 | 한 줄 = | 주요 칸 | 같은 데이터 기준 |
| --- | --- | --- | --- |
| `raw_responses` | 받은 원본 응답 | `source`(uplus/skylife/tmdb), `kind`(schedule/series/credits/person), `key`(날짜 또는 TMDB ID), `fetched_at`, `payload`(원본 JSON), `run_id` | `source + kind + key` (같은 날짜·출처면 최신으로) |
| `collect_runs` | 수집 실행 한 번 | `day`, `started_at`, `finished_at`, `status`(running/ok/partial/failed), `used`, `counts`, `error` | 덮어쓰지 않음 (기록이 쌓임) |
| `src_channels` | 출처별 채널 | `source`, `src_id`, `name`, `number`(U+ 번호), `genre`, `is_candidate`(하루표 후보), `channel_id`(공통 `channels.id`) | `source + src_id` |
| `src_programs` | 출처별 방송 | `source`, `src_channel_id`, `start`, `end`(U+ 는 빔), `raw_title`(받은 그대로), `title`(정리본), `episode`, `description`, `rating`, `genre`(원문), `cast`, `is_live`, `is_new`, `series_id`, `matched_id`(짝지은 다른 출처 방송), `extra` | `source + src_channel_id + start` |
| `series` | 프로그램(회차 묶음) | `series_key`(공통 `programs.series_key` 와 같은 값), `title`, `tmdb_id`, `genres`, `keywords` | `series_key` |
| `people` | 인물 | `tmdb_id`(비어도 됨), `name`, `name_key`(정규화한 이름), `aliases`(다른 표기), `status`, `birth`, `known_for` | `tmdb_id`, 없으면 `name_key` |
| `series_people` | 프로그램 ↔ 인물 | `series_id`, `person_id`, `role`(host/regular/guest/unknown), `source`(schedule/tmdb/llm), `character`, `episode_count`(출연 회차 수) | `series_id + person_id` |
| `llm_judgments` | LLM 판단 | `kind`(series_key/match/genre/person), `question_key`(질문 해시), `question`, `answer`, `confidence`, `model`, `created_at` | `kind + question_key` |

**people 같은 사람 판단**
- TMDB에 없는 이름만 있는 출연자도 저장한다 (`status = name_only`)
- 정규화한 이름 = 괄호 안 설명·공백·점을 지우고 소문자. 예: `홍 길동(가수)` → `홍길동`
- `tmdb_id` 가 있으면 그것으로 찾고, 없으면 `tmdb_id` 가 빈 사람 중 `name_key` 가 같은 사람으로 찾는다
- 이름만 있던 사람이 TMDB로 확인되면 같은 줄을 `tmdb_verified` 로 올린다. 다른 표기는 `aliases` 에 모은다
- TMDB `tmdb_id` 가 다른 동명이인은 따로 저장한다. 가리기 애매하면 `ambiguous`

**LLM 판단**: 형식이 맞는 답만 저장한다. 틀린 답은 저장하지 않아 다음에 다시 묻는다.

## 후보 채널 (`candidates.py`)
목록은 파일 맨 위 한 곳. 위에서부터 보고 처음 걸린 이유로 뺀다 (이슈 #31 결정).
| 순서 | 규칙 | 목록 |
| --- | --- | --- |
| 1 | 편성 없는 채널 뺌 | — |
| 2 | 예외로 남김 (어른도 보는 EBS 교육 채널) | `KEEP_CHANNELS` |
| 3 | 장르째로 뺌: 홈쇼핑·어린이/교육, 장르 없음(U+ 성인 분류) | `EXCLUDE_GENRES` |
| 4 | 이름으로 뺌: 홍보·VOD 안내(`…월정액`, `U+tv 라이브` 등)·성인·종교 (공공 채널 KTV·국회방송 등은 남김) | `PROMO_CHANNELS`·`PROMO_NAME_PARTS`, `ADULT_CHANNELS`, `RELIGION_CHANNELS` |
| 5 | 같은 번호 지역 방송은 서울 채널만 (5 SBS, 7 KBS2, 9 KBS1, 11 MBC). 같은 이름이 둘이면 하나만 | `SEOUL_BY_NUMBER` |

## 진열대 넣기 (`load.py`, `--load`)
- 후보 채널만 공통 `channels`(`id` = U+ 채널 이름)·`programs` 에. 표 모양 그대로, `cast` 는 빈칸
- 고른 날짜 범위의 `programs` 만 바꿔치기 (범위 밖 날짜, `seniors`·`watch_logs` 등 다른 표는 그대로)
- 장르: `genres.py` — **U+ 방송 장르 코드 → 제목 키워드 → 채널 장르 → 기타** (#36 결정), 같은 시리즈는 장르 하나로 통일(가장 많이 나온 것)
- 끝 시각: 수집 때 정한 끝(다음 방송 또는 방송 공백 시작) → 다음 날 첫 방송 → 시작 + 60분 (추정)
- 지우는 범위: 그 날짜의 후보 채널 + 가짜 샘플 채널(`data/sample/channels.json`) 방송만. 넣을 방송이 0편인 날짜는 건드리지 않음. 수집이 없거나 실패·불완전한 날짜는 경고
- `is_live`: `(생)`·`<생>` 표시만. `is_new`: 규칙으로 알 수 없어 `False` (모름)
- **순서 주의**: `pnpm sample` 은 공통 DB 를 통째로 지우고 샘플을 다시 넣는다. 샘플 어르신·시청 기록과 실제 편성을 같이 쓰려면 `pnpm sample` → `--load` 순서로

## 표준 장르 (`genres.py`)
**U+ 방송 장르 코드 대응표 (추정)** — U+ 가 이름표를 주지 않아 실제 편성(12/1~12/4, 후보 채널)을 보고 정함. 코드가 정한 장르 안에서만 제목 키워드로 좁힘(`좁힘` 칸)
| 코드 | 실제로 본 프로그램 | 표준 장르 | 좁힘 (제목 키워드) |
| --- | --- | --- | --- |
| 00 | 실미도, 엘도라도 | 영화 | — |
| 02 | 페파 피그, 엄마 까투리 (만화) | 교양 | — |
| 03 | 일일드라마, 전원일기, 야인시대 | 드라마 | 사극 |
| 05 | 탁구·스키·볼링 중계 | 스포츠 | — |
| 06 | 왕초보 영어, EBS 강좌 (교육) | 교양 | — |
| 07 | 딩동댕 딩동댕, TV 유치원 (어린이) | 교양 | — |
| 08 | 나 혼자 산다, 미스트롯 4, 현역가왕 (예능) | 예능 | 트로트·요리·건강 |
| 09 | 가요무대, 성인가요 콘서트 (음악·가요) | 트로트 | — |
| 10 | e스포츠·게임 | 취미 | — |
| 11 | Animal Cribs 등 외화 다큐 | 다큐 | — |
| 12 | 나는 자연인이다, 인간극장, KBS 뉴스 (교양·정보·다큐 섞임) | 교양 | 뉴스·시사·다큐·건강·요리·취미·트로트 |
| 13 | 월정액·VOD 안내 | (모름) → 키워드·채널 | — |
| 16 | 부동산·경제 | 시사 | — |
| 31 | 기타 | (모름) → 키워드·채널 | — |

- 코드로 모르면 제목 키워드(단, `사극` 은 키워드만으로 붙이지 않음: genre_map 의 `조선`·`고려`·`왕의` 가 골프·바둑 제목에도 걸려서) → 채널 장르 → 기타
- 실제 12/1~12/5 진열대: '기타' 4.1% → **0.0%**, 드라마 64편 → 2,659편, 시리즈마다 장르 하나

## TMDB 출연진 (`sources/tmdb.py`, `enrich/tmdb_match.py`, `enrich/cast.py`, `--tmdb`)
`uv run python -m app.data --series-only --tmdb --from 2026-12-01 --to 2026-12-05` (키: `backend/.env` `TMDB_API_KEY`, "API 읽기 액세스 토큰", Bearer. 코드에서는 `settings.tmdb_api_key` 로만, 출력해도 `**********`)
- 대상: 후보 채널에서 그 날짜들에 3편 이상 나온 시리즈 중 드라마·사극·예능·교양·트로트·다큐·건강·요리 (뉴스·시사·스포츠·취미 제외, 영화는 다음에)
- 받은 응답은 `raw_responses`(source=`tmdb`, kind=search/tv/credits/person)에 저장, 같은 요청은 다시 안 보냄. 간격 0.25초
- **짝짓기 (보수적으로)**: 검색어 = 앞말(`일일드라마`·방송사 이름) 뗀 제목 → 끝 시즌 번호 뗀 것 → `:` 뒤 부제 뗀 것
  - 확실: 같은 제목 + 한국 작품 하나 + 방송사 맞음 (나온 채널 이름의 KBS·MBC·SBS·JTBC… ↔ TMDB networks)
  - 방송사를 확인할 수 없으면: 제목이 흔하지 않을 때(4글자 이상, 흔한 제목 아님, 같은 이름 작품 하나)만 확실
  - 애매: 같은 제목 여럿, 방송사 안 맞음, 제목이 비슷하기만 함, 흔한 제목 → 후보를 `series_matches.candidates` 에 남김 (다음 PR 에서 LLM)
  - 결과는 `series_matches`, 확실할 때만 `series.tmdb_id`
- **출연진**: aggregate credits → `people`(tmdb_id, 다른 이름, 활동 분야 `department`) · `series_people`(source=`tmdb`)
  - 역할: 배역에 진행·MC 등 → host / 출연 회차 ≥ 전체의 50% → regular / 나머지 guest
  - **지금 기준으로 (#44)**: 시즌이 여러 개면 최신 시즌 출연진으로 판단하고 최신 시즌에 없는 예전 진행·고정은 `former`(지난 출연). 최신 시즌 출연진이 비어 있으면 시즌 하나처럼
  - 시즌 하나로 계속 방송 중인 오래된 프로그램(100회 이상 또는 3년 넘음)의 진행·고정은 `check`(확인 필요, 다음 PR 에서 검색으로 확인). 단 드라마·사극의 고정 출연은 안 바뀌므로 그대로 regular
  - `former`·`check` 는 진열대 cast 에서 빠짐. 실제 12/1~12/5: 확인 필요 62개 시리즈·196명, 지난 출연 35개 시리즈·108명, 출연진 있는 방송 8.7%
  - 진행·고정은 시리즈당 최대 5명 인물 상세(다른 이름·생일). 한글 이름이 있으면 대표 이름으로, 원래 이름은 다른 이름에. 게스트는 이름·활동 분야만
- 진열대 `programs.cast` = 확실히 연결된 시리즈의 진행·고정 이름 (회차 많은 순, 최대 8명). 게스트는 회마다 달라 안 넣음
- 화면에 TMDB 로고·출처 문구 필요 (명세 7장)

## LLM 판단 (`enrich/llm.py`, `enrich/judge.py`, `enrich/llm_tasks.py`)
- **어댑터** (`LLMAdapter`): `ask_json(prompt, schema)` = 검색 없이 JSON 판단, `search(prompt)` = 검색 + 근거 출처. 진짜 `GeminiAdapter`(REST, 새 패키지 없음)와 `FakeLLM`(테스트). `ClaudeAdapter`(공식 `anthropic` 패키지, Messages API)도 같은 모양. `DATA_LLM_PROVIDER`·모델 이름은 `backend/.env`, test 프로필은 늘 가짜
- **판단기** (`Judge`): 정해진 JSON 형식을 서버가 검사 → 확신 없으면 '모름'. 결과는 `llm_judgments` 에 저장해 다시 안 물음. 검색 판단은 "검색 → JSON 정리" 2단계(Gemini 2.5·3.x 는 검색과 JSON 형식을 같이 못 씀)이고, **근거 문장에 없는 이름은 버림**. 하루 검색 한도(`GEMINI_DAILY_SEARCH_LIMIT`)를 넘으면 `SearchBudgetExceeded` 로 멈추고 다음 날 이어서
- **작업 (검색 없음)**: ② `tmdb_pick`(TMDB '애매' → 후보 정보로 맞는 작품 고르기, 확신 0.7 미만은 모름), ⑤ `genre_keywords`(장르 검증·키워드 3~5개)·`label_role`(뜻 모를 꼬리표가 프로그램 이름인지)·`korean_name`(로마자 → 한글, 확신 0.8 미만은 모름). ⑤ 는 10개씩 묶어 물음
- 보내는 건 **공개 편성 정보만** (시청자 정보 없음). Gemini 무료 등급은 입력이 구글 제품 개선에 쓰임 (명세 7장)
- **시험 (2026-12-02, 30개씩)**: ② `gemini-3.5-flash` 답 23개 중 틀림 0 (확실 16·모름 7, 모름도 맞는 판단), `gemini-3-flash-preview` 답 23개 중 틀림 0 이지만 2025~2026년 작품을 '미래'로 보고 모름이 10개 → 기본 모델 `gemini-3.5-flash`. ⑤ 는 한도로 못 받음
- **Gemini 무료 등급의 한계**: 모델당 하루 요청 약 20번(그 뒤 429), 구글 검색 도구는 3.x 모두 429, `gemini-2.5-flash` 는 새 사용자에게 막힘(404), `gemini-3.8-flash` 는 503. 그래서 검색(①③④)·대량 작업은 Claude 어댑터로 (아래 '유료 LLM')
- DB 이식성: 이 코드는 SQLAlchemy 일반 방식만 씀 (PostgreSQL 로 바뀔 수 있음). 기존 SQLite 전용 곳: `collect_db.upsert()`(on_conflict), `Person` 부분 인덱스(`sqlite_where`), `init_collect_db()` 의 `PRAGMA`·`ALTER TABLE`, `testset.export_db()`(SQLite 파일 복사)

## 유료 LLM — Claude (`enrich/llm.py` ClaudeAdapter · `budget.py` · `pricing.py` · `search_tasks.py` · `llm_run.py`)
**견적 → 시험 → 승인 → 상한 걸고 실행 → 기록.** 모든 명령은 `cd backend` 에서 `uv run python -m app.data ...`
1. `--estimate` — 견적. 스위치가 꺼져 있어도 됨(무료 토큰 세기만). 작업별 처리할 개수(이미 판단한 건 제외)·호출 수·예상 입력/출력 토큰·검색 수·금액·월 예산(`LLM_MONTHLY_BUDGET`) 대비 %. 검색 작업(①③④)은 미리 셀 수 없어 시험 전엔 `시험 필요`
2. (사람) `backend/.env` 에서 `ALLOW_PAID_LLM=true`, `DATA_LLM_PROVIDER=claude` 로 바꿈 — **AI 는 이 값을 바꾸지 않음**
3. `--trial 30 --max-cost 5` — 작업마다 30개(묶음 작업은 묶음 단위) 시험. 합계가 상한을 넘기 전에 멈춤. 끝나면 결과 종류(답함/모름/형식 틀림/근거 없어 버림)·예시·실측 평균으로 갱신한 견적. 맞음/틀림은 사람이 예시와 `llm_judgments` 를 보고 판단(자동으로 아는 건 모름·형식·근거·장르의 규칙 일치 여부뿐)
4. `--run --max-cost N` — 상한 필수. 견적이 상한보다 크거나 시험 안 한 검색 작업이 있으면 거부(`--task 이름,이름` 으로 나눠 실행). 매 호출의 실제 usage(토큰·`web_search_requests`)로 금액을 쌓고 상한에 닿으면 멈춤 → 같은 명령으로 이어서(이미 판단한 건 건너뜀). 시연일(12/4) 방송을 모든 작업에서 먼저
5. `--usage-report` — 월·날짜·작업·모델별 호출 수·토큰·검색·금액
- **작업 이름**: `episode_singers`(④ 트로트 회차별 출연 가수) `check_cast`(① 확인 필요 시리즈의 지금 진행·고정) `find_cast`(③ TMDB 에 없는 시리즈) `tmdb_pick`(②) `genre_keywords`·`label_role`·`korean_name`(⑤). 결과는 `llm_judgments` 에 저장만 하고 진열대 cast 반영은 정확도를 본 뒤 따로
- **안전장치**: 스위치 꺼짐이면 어떤 유료 요청도 안 나감(`PaidLlmDisabled`). 호출 전에 "지금까지 쓴 금액 + 이 호출 최대치(답변 최대 토큰·검색 횟수 상한·글자 수 기준 입력)" 가 상한을 넘으면 호출하지 않음. gate(문지기) 없이는 호출 불가 → 모든 호출이 `llm_calls` 에 기록(날짜·작업·모델·토큰·검색 수·금액)
- **호출별 상한**: 답변 최대 `CLAUDE_MAX_TOKENS`(2000), 검색 `CLAUDE_SEARCH_MAX_USES`(3), 묶음 `llm_tasks.BATCH`(10), 서버가 검색을 쉬었다 이어받는 횟수 2번까지
- **가격표**: `enrich/pricing.py` 한 곳 (공식 요금표 확인일 2026-12-02, 견적 화면에 표시). 모르는 모델이면 금액을 못 구해 거부
- **#49**: 검색은 됐는데 정리만 실패하면 검색 결과를 `kind:search` 로 먼저 저장해 두어 다음엔 정리만 다시. 묶음 답에서 빠진 항목은 그 항목만 모아 다시 물음(최대 3번). 묶음 구성은 전체 목록 기준이라 이어서 해도 저장된 답을 그대로 찾음
- 보내는 건 공개 편성 정보뿐. 키는 `settings.anthropic_api_key` 로만 읽고 출력·저장 안 함. Claude 5.5 는 `temperature` 를 못 쓰므로 보내지 않음

## 테스트 세트 (`testset.py`, 로컬 전용)
`uv run python -m app.data.testset` — 진열대의 실제 편성으로 시청자 3명·시청 기록·음성 규칙을 만든다 (씨앗 고정)
- 12/1~12/4 = 시청 기록, 12/5 = 하루표를 만들 날(기록 없음). 공통 DB 의 `seniors`·`watch_logs`·`user_rules`·`plan_items` 만 바꿈
- 공유용으로 공통 DB 를 통째로 `backend/data/mymode-testset.db` 에 복사 (Git 에서 빠짐). 받은 사람은 `backend/data/mymode.db` 로 두기
- 시청자 설정은 파일 맨 위 `PROFILES` 한 곳 (실제 시리즈 키). 고른 키가 진열대에 없으면 멈춤
- 고르기: ① 종류(좋아하는 시리즈·가족 추천 40% / 자주 보는 시리즈 22% / **좋아하는 출연자가 나오는 방송 13%** / 좋아하는 장르+채널 12% / 좋아하는 장르 8% / 그 밖 5%) → ② 시리즈 → ③ 방송. 이어보기는 하루 목표 개수만큼, 중간 끄기·피드백은 정확한 개수
- 좋아하는 출연자(`seed_prefs.cast`): s1 서권순·남성진, s2 안재모·김영철 (진열대 TMDB 진행·고정 출연자, 12/5 에도 출연 방송 있음), s3 은 비움. 기록의 `cast` = 본 방송 출연진
- **덮어쓰기 전 확인**: 시청자 관련 표에 테스트 세트 id(s1·s2·s3) 밖의 시청자·기록이 있으면 멈추고 알림. `--force` 일 때만 덮어씀 (가짜 샘플은 같은 id 라 그대로 바뀜)
- **시연일**: `--demo-date 2026-12-05`(기본). 기록은 시연일 전날까지, 신규 사용자 s3 은 전날 하루치. 만들 때 시연일에 선호 시리즈·pin·가족 추천·선호 출연자 방송이 깨어 있는 시간에 있는지 점검하고 없으면 경고. `--check-only` 는 DB 를 안 바꾸고 점검만
- 순서: `pnpm sample`(공통 DB 새로) → `python -m app.data --reparse --load --from 2026-12-01 --to 2026-12-05` → `python -m app.data.testset`

## 파일
| 파일 | 하는 일 |
| --- | --- |
| `sources/http.py` | 요청 간격·시간 제한·재시도·정직한 User-Agent |
| `sources/uplus.py` | U+ 채널 목록·채널별 편성 받기 |
| `sources/skylife.py` · `tmdb.py` | 아직 빈 함수 (스카이라이프는 #29) |
| `sources/fake.py` · `sources/fake_data/` | 테스트용 가짜 응답. U+ 는 실제와 같은 칸 이름·모양, 값은 전부 가상 |
| `collect_db.py` | 수집 DB 표 정의, DB 열기, 덮어쓰기 도우미, 인물 저장 |
| `raw_store.py` | 원본 저장·읽기(`raw_responses`), 가장 최근 저장본 찾기 |
| `normalize.py` | 출처별 응답 → 공통 모양(`ChannelDraft`·`ProgramDraft`) |
| `titles.py` | 제목 정리 규칙과 목록 |
| `series.py` | 시리즈 묶기 (`series` 표, `src_programs.series_id`) |
| `candidates.py` | 후보 채널 규칙과 목록 |
| `genres.py` | 표준 장르 규칙과 U+ 코드 대응표 |
| `sources/tmdb.py` · `enrich/tmdb_match.py` · `enrich/cast.py` | TMDB 받기(캐시) · 작품 짝짓기 · 출연진 채우기 |
| `testset.py` | 실제 편성 기반 테스트 세트 (로컬 전용) |
| `enrich/llm.py` · `judge.py` · `llm_tasks.py` | LLM 어댑터(Gemini·Claude·가짜) · 판단기(검사·저장·검색 한도) · 검색 없는 작업 ②⑤ |
| `enrich/search_tasks.py` · `llm_run.py` · `budget.py` · `pricing.py` · `llm_cli.py` | 검색 작업 ①③④ · 견적·시험·실행·기록 · 상한·스위치·호출 기록 · 가격표 · 명령 입구 |
| `merge.py` | U+ ↔ 스카이라이프 짝짓기 |
| `enrich/cast.py` | TMDB 출연진·동명이인 |
| `enrich/judge.py` | LLM 판단 (형식 검사·`llm_judgments` 저장) |
| `load.py` | 진열대(공통 DB) 넣기 (`--load`) |
| `pipeline.py` · `__main__.py` | 전체 순서 · 실행 입구 |

## 남은 일
- U+tv: 이용약관 제25조(자동화 수단 접근은 사전 허락 필요) → 멘토 피드백으로 비영리 교육 목적 수집 진행 중 (명세 7장). 하루 1번·간격 1초·프로젝트 이름 UA·재배포 안 함을 지킨다
- 스카이라이프 이용약관 확인 (#29)
- 뜻 모를 앞 꼬리표 211편(`label_role="모름"`) LLM 판단
- 스카이라이프 새 주소 (#29), TMDB (명세 7장 기록 + `settings.py` 에 `tmdb_api_key`, 공통 PR)
