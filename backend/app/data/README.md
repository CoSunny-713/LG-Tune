# 데이터 수집 설계 (A · 데이터)

> 이 폴더(`backend/app/data/`)의 작업 기준. 다른 담당이 기대는 약속(DB 칸, 채널 번호 규칙, 외부 자료 출처)은 `docs/명세.md` 에도 적는다.
> 처음 작성: 이슈 #12 (2026-11-27) · 수집 DB: 이슈 #24 (2026-11-30) · U+ 받기: 이슈 #28 (2026-12-01) · 제목 정리·시리즈 묶기: 이슈 #31 · 후보 채널·진열대: 이슈 #33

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
> **지금 동작하는 범위 (#33)**: U+ 받기 → 원본 저장 → 정리 → 출처별 저장 → 시리즈 묶기 → **후보 채널 고르기** → (`--load`) **진열대(공통 DB) 넣기**. 짝짓기·보강·실패 시 대체는 그 뒤.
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
- 끝 시각 = 같은 채널 다음 방송 시작. 그날 마지막 방송은 모름(`None`)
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
- 제목 속 `제28회 …배` 처럼 이름의 일부인 회차는 남김
- `방송 시간이 아닙니다(…)`, `성인 유료 채널` 같은 안내는 건너뜀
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
| 4 | 이름으로 뺌: 성인·종교 (공공 채널 KTV·국회방송 등은 남김) | `ADULT_CHANNELS`, `RELIGION_CHANNELS` |
| 5 | 같은 번호 지역 방송은 서울 채널만 (5 SBS, 7 KBS2, 9 KBS1, 11 MBC). 같은 이름이 둘이면 하나만 | `SEOUL_BY_NUMBER` |

## 진열대 넣기 (`load.py`, `--load`)
- 후보 채널만 공통 `channels`(`id` = U+ 채널 이름)·`programs` 에. 표 모양 그대로, `cast` 는 빈칸
- 고른 날짜 범위의 `programs` 만 바꿔치기 (범위 밖 날짜, `seniors`·`watch_logs` 등 다른 표는 그대로)
- 장르: 제목 키워드(genre_map) → 채널 장르(`CHANNEL_GENRE_TO_STANDARD`) → `기타`
- 끝 시각: 같은 채널 다음 방송 시작 (다음 날 첫 방송까지 봄). 모르면 시작 + 60분 (추정)
- `is_live`: `(생)`·`<생>` 표시만. `is_new`: 규칙으로 알 수 없어 `False` (모름)
- **순서 주의**: `pnpm sample` 은 공통 DB 를 통째로 지우고 샘플을 다시 넣는다. 샘플 어르신·시청 기록과 실제 편성을 같이 쓰려면 `pnpm sample` → `--load` 순서로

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
