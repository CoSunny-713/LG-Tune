# bench — 엔진 비교 도구

가상 시청자로 하루표 엔진(v1 / v2)을 돌려 점수를 비교한다. 서버 기본 엔진은 v2, 이전 엔진은 `ENGINE_VERSION=v1`. **편성 DB는 읽기 전용**, 쓰기는 팀 DB의 `a_dev` 스키마에만 한다.

## 새 PC 에서 시작하기 (필요한 것: `TEAM_DB_URL` 하나)

```bash
git clone <저장소 주소> && cd LG-Tune/backend
uv sync
cp .env.example .env          # 그리고 .env 의 TEAM_DB_URL= 뒤에 팀 DB 주소를 붙여 넣는다 (Git·메신저에 올리지 말 것)
uv run python -m bench --engine v2 --splits 조정용 --compare baseline
```

- **`collect.db`(수집 DB) 는 필요 없다.** 편성표·인물·보강 데이터는 모두 팀 DB의 `a_dev` 에 들어 있다. `collect.db` 는 `--enrich`(새 데이터 보강) 를 직접 돌릴 때만 쓴다.
- 가상 시청자(`personas*.json`)와 기준 결과(`results/baseline.json` 등)는 Git에 올리지 않는다(실제 방송 제목이 들어 있음). 로컬 파일이 없으면 자동으로 `a_dev.bench_personas` / `a_dev.bench_baselines` 에서 읽는다.
- 유료 LLM 은 쓰지 않는다. `ALLOW_PAID_LLM=false` 그대로 두면 된다.

## 자주 쓰는 명령

| 하고 싶은 일 | 명령 |
| --- | --- |
| 지금 엔진 vs 저장된 기준 비교(보고서 `report.html`) | `uv run python -m bench --engine v2 --compare baseline` |
| 지금 엔진 결과를 저장 | `uv run python -m bench --engine v2 --save 이름` |
| 저장된 두 결과로 보고서만 | `uv run python -m bench --report A B` |
| 가상 시청자·기준 결과를 `a_dev` 에 올리기 | `uv run python -m bench --upload-bench` |
| 팀 요약 문서 만들기 | `uv run python -m bench.team_summary` (`--upload` 면 `a_dev.team_summary` 에도) |

- 분할: `조정용`(스위치 조정), `검증용`(채택 판단), `발견`(`--splits 발견`, 기본 제외).
- 엔진 스위치 설명은 `V2_CHANGES.md`, 변경 이력은 `CHANGELOG.md`.
- 결과 파일·보고서·`out/` 은 `.gitignore` 대상이다. 올리지 말 것.
