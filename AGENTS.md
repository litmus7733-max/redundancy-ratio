# 여분 비율(yeobun-ratio) 프로젝트 설명서

> CLAUDE.md(Engineer: Claude Code용)와 AGENTS.md(Reviewer: Codex용)는 **같은 내용**이다.
> 한쪽을 고치면 다른 쪽도 똑같이 고친다.

## 1. 프로젝트 요약

- **여분 비율(RR)** = 100% − 주식 비중.
  - RR 30% → 주식 70%, 현금 30%
  - RR −30% → 주식 130% (순자산의 30%를 차입)
- **대상 자산**: S&P 500 총수익 지수(배당 재투자 포함).
- **기간**: 1997-01 ~ 최신 완료 월말.
- **참가자 5명**: 모두 매월 노동소득 200 투입, 초기 자산 0, 단위 없음, 환율 무시.

| 참가자 | 규칙 |
|---|---|
| 적립맨 | RR 0% 고정 |
| 자분맨 | RR 30% 고정 |
| 레버맨 | RR −30% 고정 |
| 채권사이클맨(역발상) | 정크 스프레드 ≤ 3% → RR +30%, ≥ 9% → RR −30%, 사이는 직선 보간 |
| 주식사이클맨(역발상) | S&P 500 TR의 직전 고점 대비 하락률 0% → RR +30%, ≤ −30% → RR −30%, 사이는 직선 보간 |

- 매월 말 소득을 넣은 뒤 목표 RR로 리밸런싱한다.
- 신호는 **그 달 말까지 알려진 값만** 사용하고, 바뀐 비중은 **이후** 수익률에 적용한다.
- 차입이자·저축이자·거래비용·세금 = 0. 강제청산 없음.
- 순위는 최종 순자산. IRR을 함께 표시. 최대낙폭(MDD)은 참고용.

## 2. 역할 분담

| 역할 | 담당 | 하는 일 |
|---|---|---|
| PM | 사람(코딩 비전문) | 방향 설정, 전략 확정, 최종 의사결정 |
| Planner | ChatGPT | 시나리오 기획, 작업지시서 작성, 결과 해석 |
| Engineer | Claude Code | 코드 작성·유지보수, 데이터 수집, 백테스트 실행, 결과 기록·시각화 |
| Reviewer | Codex | 데이터·코드·계산 결과의 독립 검증 |

- 코드 작성·수정은 원칙적으로 Engineer가 한다.
- Reviewer는 검증하고 개선점을 제안한다. Reviewer가 찾은 문제는 Engineer가 고친다.
- PM은 코딩을 모른다. 명령어는 Engineer가 직접 실행하고, PM이 직접 해야 하는 일(로그인 등)만 쉬운 말로 알린다.

## 3. 폴더 규칙

```
data/raw/          원본 데이터. 절대 수정 금지. 새로 받은 파일은 새 이름(실행 시각 포함)으로 추가만 한다.
  BAMLH0A0HYM2_history.csv   PM 제공 정크 스프레드 원본(1996-12-31~2026-04-02, 읽기 전용, SHA-256 고정)
  fred/            FRED 정크 스프레드 스냅샷(대조 통과분)  BAMLH0A0HYM2_<RUN_ID>.csv
  fred_rejected/   대조 실패한 FRED 스냅샷(PM 확인용)
  yahoo/           Yahoo ^SP500TR, ^GSPC 원본 JSON          SP500TR_<RUN_ID>.json
  damodaran/       교차점검용 Damodaran 연간 수익률 HTML
data/processed/    가공 데이터. 최신본(*.csv) + versions/<RUN_ID>/ (버전별 영구 보존)
data/manifests/    실행별 기록(입력·출력 SHA-256, 행 수, 점검 결과). 지수 값은 넣지 않는다. 업로드함.
data/update_log.csv  데이터 갱신 이력(추가만)
scripts/           실행 코드
scenarios/         시나리오 정의
results/           실행 결과. 실행마다 새 폴더/파일로 추가하고 덮어쓰지 않는다.
reports/           보고서(PM·Planner·Reviewer가 읽음). 날짜를 붙여 추가한다.
```

- `RUN_ID` 형식: `YYYYMMDDTHHMMSSZ`(UTC).
- 데이터 파일(data/raw, data/processed)은 라이선스 문제로 **GitHub에 올리지 않는다**(.gitignore). 이 컴퓨터에만 있다.

## 4. 데이터 정의

### 정크 스프레드 — `data/processed/junk_spread_daily.csv` (date, junk_spread, source)
- ICE BofA US High Yield Index Option-Adjusted Spread (FRED: BAMLH0A0HYM2), 단위 %.
- PM 제공 원본 위에 FRED 최신 스냅샷을 시간순으로 이어 붙인다.
  - 겹치는 날짜는 **먼저 있던 값을 유지**하고 새 값과 대조만 한다.
  - 차이 > 0.05%p, 한쪽만 빈 값, 겹치는 구간의 날짜 불일치, 틈(겹침 없음) → **멈추고 PM에게 질문**.
- FRED는 2026년 4월부터 최근 3년치만 제공한다 → 과거 스냅샷(data/raw/fred)이 없어지면 복구할 수 없다. 지우지 말 것.
- 빈 값(휴일 등)은 빈 칸 그대로 둔다. 월말이 주말이면 ICE가 주말 날짜 값을 내기도 한다(그대로 보존).

### S&P 500 TR — `data/processed/sp500tr.csv` (date, sp500tr)
- 출처: Yahoo Finance `^SP500TR`(S&P Dow Jones Indices의 공식 S&P 500 Total Return 지수), 일별 종가, 1988-01-04부터.
- Yahoo가 주는 float32 근삿값을 소수 2자리로 반올림(공식 지수 표기 자릿수).
- 1988~1996 자료는 주식사이클맨의 초기 고점 계산용. 1997년 이전 고점은 1996년 안에 있다(1987년 고점은 이보다 훨씬 낮음).
- 교차점검: ^GSPC와 거래일 목록 비교, Damodaran 연간 수익률(배당 포함)과 비교.
- 다음 갱신 때 과거 값이 바뀌거나 사라지면 멈추고 PM에게 질문.

### 월말 자료 — `data/processed/monthly.csv` (date, sp500tr, junk_spread)
- `date` = 그 달 **S&P 마지막 거래일**(리밸런싱 시점). 예: 2024-03은 Good Friday 때문에 2024-03-28.
- `sp500tr` = 그 날 종가.
- `junk_spread` = 그 날보다 **앞선 날짜** 중 가장 최근 값(발표 시차 반영: ICE 종가 기준 값은 다음 날 공개되므로 당일 값은 쓰지 않는다).
- 미완료 월 제외: 다음 달 S&P 자료가 생기고 달력상 월이 끝난 경우에만 포함.
- 검증용 상세: `monthly_audit.csv`(관측일, 시차, 당일 참고값, 전일 S&P 등).
- 시작 월: 1997-01.

## 5. 작업 원칙

1. 원본 데이터 수정 금지.
2. 결과 기록은 추가만 하고 덮어쓰지 않는다.
3. 과거 결과를 재현할 수 있게 한다(원본 스냅샷 + 버전 폴더 + 매니페스트 SHA-256).
4. 미래 데이터 사용 금지(신호는 리밸런싱 시점에 공개된 값만).
5. 데이터 누락·오류를 임의로 보정하지 않는다(빈 값은 빈 값으로 두고 보고한다).
6. 중요한 판단이 필요하면 PM에게 질문한다.
7. 데이터 라이선스를 지킨다: 업로드 가능 여부가 불분명한 데이터와 로그인 정보는 올리지 않는다.
8. GitHub 저장소는 **비공개(private)** 로만 유지한다. 절대 공개로 바꾸지 않는다.

## 6. 자주 하는 작업

- **"데이터 갱신해줘"** → `python3 scripts/update_data.py`
  - 결과: `data/processed/versions/<RUN_ID>/`, 최신본 `data/processed/*.csv`, 기록 `data/manifests/<RUN_ID>.json`, `data/update_log.csv`
  - 종료 코드 2 = PM 확인이 필요해서 멈춤(가공 결과는 저장하지 않음).
  - 갱신 후 매니페스트와 업데이트 로그를 커밋·푸시한다.
- **재현 확인** → `python3 scripts/update_data.py --rebuild <RUN_ID>` (저장된 원본만으로 다시 만들어 SHA-256 비교)
- Python 표준 라이브러리만 사용(추가 설치 불필요).

## 7. 보고서

- 작업이 끝나면 `reports/YYYY-MM-DD_<주제>.md`로 보고서를 추가한다(기존 보고서 덮어쓰기 금지).
- PM이 읽을 수 있게 쉬운 말로 쓰고, Planner·Reviewer가 확인할 수 있게 파일 경로와 숫자를 남긴다.
