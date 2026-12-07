# 대결 모드 구간별 금리 엔진 v1.4 구현·검증 및 공식 81건 실행 보고서

- 작성일: 2026-12-07
- 브랜치: `game/duel-mode` (`main` 브랜치 및 기존 `results/backtest_*`·`scenarios/*.json` 미변경)
- 근거 문서: `reports/2026-12-07_duel_mode_work_order.md`
- 담당 배정(라우팅 기준표 준수):
  - 엔진 v1.4·시나리오 생성기·단위 테스트 구현: **Codex (`gpt-6.2-sol`)**
  - 독립 교차 리뷰(1차): **Claude Code (`claude -p --model sonnet`)**
  - 총괄 지휘·81건 실행·재현 검증·`docs/game.html` 빌드·문서·Git: **Orchestrator (agy)**

## 1. 엔진 수정 및 시나리오 생성

- **백테스트 엔진 v1.4 (`scripts/backtest.py`)**:
  - 시나리오의 구간별 금리 배열 `rate_schedule`을 지원한다. `rate_schedule` 지정 시 `borrow_rate`·`cash_rate`는 모두 `null`이어야 하며, 구간 겹침·빈 달·역순·중간 구간 `to: null`·시작/종료 월 미포함·음수/비유한 이율이면 `InputError`로 즉시 중단한다.
  - 정산 시점 규칙: 월 `t`의 1-b 이자 정산(전월 말 현금·부채 잔고에 월복리 `연이율 ÷ 12` 적용)에는 **월 `t`가 속한 구간의 연이율**을 사용한다(첫 달은 기존과 같이 정산하지 않음). `month_step()`의 핵심 수식은 변경하지 않았다.
  - `rate_schedule` 실행 결과의 `run.json` `assumptions`에 구간별 금리 정산 시점 규칙 문장을 추가한다.
  - 대결 결과를 대시보드용 공식 결과(`results/backtest_*`)와 분리 저장할 수 있도록 `--results-dir` 옵션을 추가했다(기본값 `results`).
- **81개 대결 시나리오 생성 (`scripts/generate_duel_scenarios.py` → `scenarios/duel/`)**:
  - 기존 `scenarios/us_r1.json`, `scenarios/nk225_r1.json`, `scenarios/amzn_r1.json`의 실험 조건과 참가자 규칙 v1.4(9명)를 그대로 유지하고, 금리 항목만 3구간(`시작 월~2006-12`, `2007-01~2016-12`, `2017-01~null`) × 27개 조합(`LLL`~`HHH`, L=1%·M=5%·H=10%)으로 치환해 총 **81개** 시나리오를 생성했다.

## 2. 독립 교차 리뷰 및 단위 시험

- **Claude Sonnet 독립 교차 리뷰**: **PASS (블로커 0건)**.
  - 구간 검증, 월 `t` 경계 정산, 금리 급등에 의한 소득 투입 전 파산 시점, 고정 금리 바이트 호환성, `--results-dir` 및 `--reproduce`, 생성기 모두 적합 판정.
  - 비차단 의견(81개 시나리오 테스트에서 `build_game.schedule_code` 외에 3구간 경계·금리 값을 직접 대조할 것)을 반영해 `tests/test_backtest.py`를 보강했다.
- **전체 단위 테스트**: `python3 -m unittest discover -s tests -v` → **197건 전부 통과** (`test_backtest.py` 98건, `test_build_game.py` 8건 등 포함).

## 3. 공식 대결 81건 실행 및 완료 조건 검증

- 실행 ID: **`20261207T120835Z`**
- 출력 위치: `results/duel/backtest_duel_<전장>_<조합>_20261207T120835Z/` (총 81개 폴더, `.gitignore`에 따라 `monthly_records.csv`는 로컬에만 보관하고 Git에는 업로드하지 않음)

| 검증 항목 (작업지시서 4장) | 결과 | 상세 |
|---|---|---|
| 1. 고정 금리 일치 (9건: 3전장 × `LLL`·`MMM`·`HHH`) | **통과** | 9건 모두 현재 활성 시나리오(`us_r1~r3`, `nk225_r1~r3`, `amzn_r1~r3`)와 `summary.csv`·`monthly_records.csv` SHA-256 바이트 일치. 니케이225·아마존 6건은 공식 보관본(`results/backtest_*`)과도 SHA-256 직접 일치. 미국 공식 보관본 3건(`20261204T122542Z` 등)은 옛 `B/S` 참가자 표기 때문에 이름 열만 다르며, 메모리에서 옛 표기를 적용해 비교하면 3건 모두 두 CSV의 SHA-256이 100% 일치함. |
| 2. 기존 공식 결과 재현 (10건) | **통과** | `results/backtest_*` 10건(`v1.0`, `us_r1~r3`, `nk225_r1~r3`, `amzn_r1~r3`) 전부 `--reproduce` 성공 및 파일 SHA-256 불변 확인. |
| 3. 구간 경계 손계산 시험 | **통과** | `tests/test_backtest.py` `TestRateSchedule`에서 `2006-12 → 2007-01`, `2016-12 → 2017-01` 경계 현금·부채 이자 및 금리 급등 파산을 정확 계산으로 검증. |
| 4. 형식 오류 시험 | **통과** | 겹침·빈 달·역순·중간 `to: null`·시작/끝 미포함·스칼라/스케줄 동시 지정·음수/비유한/bool 이율 모두 `InputError` 확인. |
| 5. 대결 81건 전체 `--reproduce` | **통과** | 81/81건 모두 `scenario.json`·입력 `monthly.csv`·`summary.csv`·`monthly_records.csv` SHA-256 재현 성공. |
| 6. 독립 교차 리뷰 | **통과** | Claude Sonnet 1차 리뷰 PASS (블로커 0건). |

## 4. 대결 81건 결과 요약 및 게임 페이지 빌드

- **게임 페이지 생성**: `python3 scripts/build_game.py` → `docs/game.html` (1,324,795 bytes, `approx: false`, 3전장 × 27/27 공식 결과 검산 통과).
- **전장별 27개 조합 1위 분포 및 파산 요약**:
  - **1전장 미국 (`SP500TR`, 27조합)**: 전원 생존. 9명·게임 6명 기준 모두 `용기` 24승, `인내MDD(인내)` 3승.
  - **2전장 니케이225 (`NIKKEI225`, 27조합)**: 전원 생존. 9명·게임 6명 기준 모두 `유연JS(유연)` 12승, `용기` 6승, `절제MDD(절제)` 6승, `신중` 3승.
  - **3전장 아마존 (`AMZN`, 27조합)**: 27개 조합 전부 `용기`·`인내MDD(인내)` 파산. 9명 기준 `인내JS` 18승·`유연MDD` 9승 / 게임 6명 기준 `유연(유연JS)` 18승·`성실` 9승.
- `CLAUDE.md`와 `AGENTS.md` 6장("자주 하는 작업")에 게임 갱신 명령(`python3 scripts/build_game.py`)과 v1.4 엔진·테스트 건수(197건)를 반영했다.
