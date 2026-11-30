# 데이터 수집 설계 (A · 데이터)

> 이 폴더(`backend/app/data/`)의 작업 기준. 다른 담당이 기대는 약속(DB 칸, 채널 번호 규칙, 외부 자료 출처)은 `docs/명세.md` 에도 적는다.
> 처음 작성: 이슈 #12 (2026-11-27) · 수집 DB: 이슈 #24 (2026-11-30)

## 출처
| 순서 | 출처 | 가져오는 것 | 비고 |
| --- | --- | --- | --- |
| 기준 | U+tv 홈페이지 채널 안내 | 후보 채널, 시간표, **U+ 채널 번호** | 오늘 포함 5일치, **시작 시각만** 있음. epg2xml LG 코드 참고 (https://github.com/epg2xml/epg2xml/blob/main/epg2xml/providers/lg.py), 코드는 복사하지 않음 |
| 보강 1 | 스카이라이프 편성표 `https://www.skylife.co.kr/api/api/public/tv/schedule/YYYYMMDD` | 출연진, 세부 장르, 생방송 여부 | 같은 채널 + 가까운 시각 + 비슷한 제목으로 U+ 방송과 짝지음 |
| 보강 2 | TMDB | 시리즈 출연진(고정/게스트 구분), 인물(동명이인) 확인 | API 키는 `backend/.env` → `settings` 로만 읽음 |

## 원칙
- **수집에 수작업 없음.** 규칙으로 안 되는 빈칸·애매한 판단만 LLM이 맡는다.
- LLM 결과는 **정해진 JSON 형식**으로 받고 서버가 검사한다. 판단 결과는 저장해 같은 질문을 다시 하지 않는다.
- 테스트에서는 **가짜 LLM**, **가짜 응답**(값이 전부 가상)만 쓰고 네트워크를 쓰지 않는다.

## 흐름 (`pipeline.py`)
```
받기(sources) → 원본 저장(raw_store) → 정리(normalize) → 출처별 저장 → 짝짓기(merge) → 보강(enrich) → 공통 DB 넣기(load)
```
- **매일 새벽 자동 수집.** 실행 입구는 `uv run python -m app.data --date YYYY-MM-DD` (매일 돌리는 방법은 나중에 정함)
- **실패 시**: U+ 실패 → 스카이라이프만 / 둘 다 실패 → 전날 저장본으로 진행
- U+ 는 시작 시각만 있으므로 **끝 시각 = 같은 채널 다음 방송의 시작 시각**
- 장르는 `data/sample/genre_map.json` 표준 장르로 바꾼다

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

## 파일
| 파일 | 하는 일 |
| --- | --- |
| `sources/uplus.py` · `skylife.py` · `tmdb.py` | 외부 응답 받기 (아직 빈 함수) |
| `sources/fake.py` | 테스트용 가짜 응답 (전부 가상 값) |
| `collect_db.py` | 수집 DB 표 정의, DB 열기, 덮어쓰기 도우미, 인물 저장 |
| `raw_store.py` | 원본 저장·읽기(`raw_responses`), 가장 최근 저장본 찾기 |
| `normalize.py` | 출처별 응답 → 공통 모양(`ProgramDraft`), 제목에서 회차 떼기 |
| `merge.py` | U+ ↔ 스카이라이프 짝짓기 |
| `enrich/cast.py` | TMDB 출연진·동명이인 |
| `enrich/judge.py` | LLM 판단 (형식 검사·`llm_judgments` 저장) |
| `load.py` | 공통 DB에 넣기 |
| `pipeline.py` · `__main__.py` | 전체 순서 · 실행 입구 |

## 남은 일 (공통 PR 필요)
- `docs/명세.md` 7절 "외부 자료 출처"에 U+tv, 스카이라이프, TMDB, epg2xml(참고) 기록 + 이용약관 확인 → **실제 수집 코드를 넣기 전에**
- `settings.py` 에 `tmdb_api_key` 추가
