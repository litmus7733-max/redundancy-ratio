#!/usr/bin/env python3
"""거치식(시즌2 기획안 B) 연구용 11명 결과와 v2.0 입력 대조 도구.

배경(2026-12-12, v2.0): 게임은 순혈 6용사만 뛰지만, 연구용 대시보드(docs/index.html)에는 적립식처럼 11명 전체의
거치식 결과를 싣는다. 전장 밖 신호(미국 정크 스프레드·미국 S&P 500 TR 낙폭)를 쓰는 5명까지 계산하려면
가격 외에 신호 열이 필요하다. Dot 이 검증한 6전장 입력 CSV(가격 + 신호 열)를 쓴다.

- 입력: data/local/v2_inputs/<ASSET>.csv (저장소에 올리지 않는다. .gitignore 의 data/local/)
  열: date, <가격 열>, junk_spread, junk_spread_observation_date, sp500tr_signal_date, sp500tr_signal_close, sp500_drawdown
  · junk_spread 는 리밸런싱일보다 앞선 날짜의 관측값(observation_date < date)이어야 한다.
  · sp500_drawdown 은 전장별 sp500_alignment(same_session: 신호일 ≤ date, prior_nyse_close: 신호일 < date)로 고른
    미국 S&P 500 TR 종가의 시작 월부터 추적한 고점 대비 하락률이다(0 이하).
- 엔진: scripts/season2.py 의 run()(s2-1.0, 규칙 season2-B)을 그대로 부른다. 시즌1·시즌2 엔진은 고치지 않는다.
  목표 RR 은 시즌1 v1.7 참가자 규칙(scenarios/<전장>_r<금리>.json 의 11명 정의) 그대로다.
- 시나리오: scenarios/season2_research/s2r_<전장>_r1~r3.json 18건(--generate-scenarios). 조건은 같은 금리의
  거치식 공식 시나리오(scenarios/season2/s2_<전장>_r<금리>.json)와 같고 참가자만 11명이다.
- 결과: results/season2_research/backtest_s2r_<…>_<RUN_ID>/ (run.json·scenario.json·summary.csv 는 올리고
  monthly_records.csv 는 올리지 않는다).

사용법
  python3 scripts/season2_research.py --check-season1 [--duel]   적립식 11명 공식 18건(198행, --duel 이면 대결 162건도)의
                                                                  summary.csv 전 열을 이 입력으로 다시 계산해 대조
  python3 scripts/season2_research.py --check-season2             거치식 공식 18건·대결 162건을 6용사로 다시 계산해 SHA-256 대조
  python3 scripts/season2_research.py --restore-records           최신 공식·대결 결과(적립식·거치식)의 월별 기록을 다시 만든다.
                                                                  다시 만든 파일의 SHA-256 이 run.json 기록과 같을 때만 쓴다(로컬 전용)
  python3 scripts/season2_research.py --generate-scenarios        scenarios/season2_research/ 18건 다시 쓰기
  python3 scripts/season2_research.py --all                       연구용 11명 18건 실행 → results/season2_research/
  python3 scripts/season2_research.py --reproduce <결과 폴더>      재현 확인
  python3 scripts/season2_research.py --check-matrix               최신 18건을 Dot 기준표(tests/fixtures/season2_research_matrix.json)와 대조
종료 코드: 0 = 성공·전부 일치, 1 = 불일치·입력 오류
Python 표준 라이브러리만 쓴다.
"""
import argparse
import csv
import io
import json
import math
import os
import re
import sys
from datetime import date, datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import backtest as bt  # noqa: E402  (적립식 엔진: 읽기 전용)
import season2 as s2  # noqa: E402  (거치식 엔진: 읽기 전용)

ROOT = bt.ROOT
InputError = bt.InputError
RESEARCH_VERSION = "s2r-1.0"
INPUT_DIR = "data/local/v2_inputs"
SCENARIO_DIR = Path("scenarios") / "season2_research"
RESULTS_DIR = "results/season2_research"
MATRIX_FIXTURE = Path("tests") / "fixtures" / "season2_research_matrix.json"
RESEARCH_HEROES = ("성실", "용기", "신중", "절제JS", "절제MDD", "인내JS", "인내MDD", "유연JS", "유연MDD",
                   "기다려전문가", "눈치가백단")
EXTRA_COLUMNS = ["junk_spread", "junk_spread_observation_date", "sp500tr_signal_date", "sp500tr_signal_close",
                 "sp500_drawdown"]
OFFICIAL_ID = re.compile(r"(?:duel_)?(?:us|nk225|amzn|hsi|kospi|gold)_(?:r[123]|[LMH]{3})")
SEASON2_ID = re.compile(r"s2_(?:duel_)?(?:us|nk225|amzn|hsi|kospi|gold)_(?:r[123]|[LMH]{3})")

ASSUMPTIONS = list(s2.ASSUMPTIONS) + [
    "연구용 11명: 시즌1 참가자 규칙 v1.7 의 11명 전체를 같은 거치식 조건으로 돌린다(게임은 순혈 6용사만 쓴다).",
    "JS 계열(절제JS·인내JS·유연JS·눈치가백단)은 미국 정크 스프레드의 리밸런싱일보다 앞선 날짜 관측값을 쓴다(시즌1과 같음).",
    "기다려전문가는 전장별 시점 규칙(same_session·prior_nyse_close)으로 고른 미국 S&P 500 TR 종가의 시작 월부터 추적한 "
    "고점 대비 낙폭을 쓴다(시즌1 v1.7과 같음).",
]


# ---------------------------------------------------------------- 입력
def input_path(root, inputs_dir, asset):
    return Path(root) / inputs_dir / f"{asset}.csv"


def _day(text, what, i, asset):
    try:
        return datetime.strptime(text, "%Y-%m-%d").date()
    except (TypeError, ValueError):
        raise InputError(f"{asset}.csv {i}행: {what} 날짜 형식 오류")


def load_inputs(root, asset, inputs_dir=INPUT_DIR):
    """→ (행 목록[{date, price, spread, sp500_drawdown}], 파일 SHA-256, 저장소 기준 상대 경로)."""
    if asset not in bt.ASSETS:
        raise InputError(f"지원하지 않는 asset: {asset}")
    p = input_path(root, inputs_dir, asset)
    if not p.is_file():
        raise InputError(f"입력 파일 없음: {inputs_dir}/{asset}.csv")
    raw = p.read_bytes()
    col = bt.ASSETS[asset]["price_col"]
    alignment = bt.ASSETS[asset]["sp500_alignment"]
    try:
        reader = csv.DictReader(io.StringIO(raw.decode("utf-8")))
        fields = reader.fieldnames
        body = list(reader)
    except UnicodeDecodeError:
        raise InputError(f"{asset}.csv 인코딩 오류(UTF-8 필요)")
    if fields != ["date", col] + EXTRA_COLUMNS:
        raise InputError(f"{asset}.csv 열 이름이 date,{col},{','.join(EXTRA_COLUMNS)} 가 아님")
    rows = []
    for i, r in enumerate(body, start=2):
        d = _day(r["date"], "date", i, asset)
        obs = _day(r["junk_spread_observation_date"], "정크 스프레드 관측일", i, asset)
        sig = _day(r["sp500tr_signal_date"], "S&P 500 신호일", i, asset)
        try:
            price, spread = float(r[col]), float(r["junk_spread"])
            close, dd = float(r["sp500tr_signal_close"]), float(r["sp500_drawdown"])
        except (TypeError, ValueError):
            raise InputError(f"{asset}.csv {i}행: 숫자 형식 오류")
        if not all(math.isfinite(v) for v in (price, spread, close, dd)) or price <= 0 or close <= 0:
            raise InputError(f"{asset}.csv {i}행: 가격·신호가 유한한 양수가 아님")
        if not -1.0 < dd <= 0.0:
            raise InputError(f"{asset}.csv {i}행: sp500_drawdown 이 (−1, 0] 범위가 아님")
        if not obs < d:
            raise InputError(f"{asset}.csv {i}행: 정크 스프레드 관측일이 리밸런싱일보다 앞서지 않음(미래 정보)")
        if not (sig <= d if alignment == "same_session" else sig < d):
            raise InputError(f"{asset}.csv {i}행: S&P 500 신호일이 {alignment} 규칙에 맞지 않음(미래 정보)")
        rows.append({"date": d.isoformat(), "price": price, "spread": spread, "sp500_drawdown": dd,
                     "_close": close})
    if not rows:
        raise InputError(f"{asset}.csv 가 비어 있음")
    peak = None
    for k, row in enumerate(rows):                          # 낙폭 열이 신호 종가의 누적 고점과 맞는지
        peak = row["_close"] if peak is None else max(peak, row["_close"])
        if abs(row["_close"] / peak - 1.0 - row["sp500_drawdown"]) > 1e-12:
            raise InputError(f"{asset}.csv {k + 2}행: sp500_drawdown 이 신호 종가의 고점 대비 하락률과 다름")
        if k and bt._month_index(row["date"][:7]) - bt._month_index(rows[k - 1]["date"][:7]) != 1:
            raise InputError(f"{asset}.csv 월이 연속되지 않음: {rows[k - 1]['date']} → {row['date']}")
    for row in rows:
        del row["_close"]
    try:
        rel = str(p.resolve().relative_to(Path(root).resolve()))
    except ValueError:
        rel = str(p)
    return rows, bt.sha256_bytes(raw), rel


class Inputs:
    """전장별 입력을 한 번만 읽는다."""

    def __init__(self, root=ROOT, inputs_dir=INPUT_DIR):
        self.root, self.inputs_dir, self.cache = root, inputs_dir, {}

    def get(self, asset):
        if asset not in self.cache:
            self.cache[asset] = load_inputs(self.root, asset, self.inputs_dir)
        return self.cache[asset]

    def months(self, scenario):
        rows = self.get(scenario.get("asset") or "SP500TR")[0]
        return bt.select_period(rows, scenario["start_month"], scenario.get("end_month"))


def latest_runs(results_dir, pattern):
    """결과 폴더에서 시나리오별 최신 run_id 폴더 {scenario_id: 폴더}."""
    latest = {}
    for d in sorted(Path(results_dir).glob("backtest_*")):
        if not all((d / n).is_file() for n in ("run.json", "summary.csv", "scenario.json")):
            continue
        run = json.loads((d / "run.json").read_text(encoding="utf-8"))
        sid = run.get("scenario_id") or ""
        if not pattern.fullmatch(sid):
            continue
        if sid not in latest or run.get("run_id", "") >= latest[sid][0]:
            latest[sid] = (run.get("run_id", ""), d)
    return {sid: d for sid, (_, d) in sorted(latest.items())}


# ---------------------------------------------------------------- 적립식·거치식 무변화 대조
def check_season1(root, results_dir, inputs):
    """적립식 공식 결과(최신 run_id)의 summary.csv 전 열·전 참가자를 다시 계산해 글자까지 비교한다.
    → (결과 폴더 수, 행 수, 불일치 목록)."""
    runs = latest_runs(Path(root) / results_dir, OFFICIAL_ID)
    diffs, n_rows = [], 0
    for sid, d in runs.items():
        sc = json.loads((d / "scenario.json").read_text(encoding="utf-8"))
        _, summary = bt.run(sc, inputs.months(sc))
        if bt.summary_csv(summary) == (d / "summary.csv").read_bytes():
            n_rows += len(summary)
            continue
        got = {s["participant"]: s for s in summary}
        with (d / "summary.csv").open(encoding="utf-8", newline="") as f:
            for o in csv.DictReader(f):
                n_rows += 1
                g = got.get(o["participant"])
                if g is None:
                    diffs.append(f"{d.name} {o['participant']}: 재계산에 없음")
                    continue
                for k, v in o.items():
                    gv = g.get(k)
                    gv = gv if isinstance(gv, str) else ("" if gv is None else bt.fmt(gv) if isinstance(gv, float) else str(gv))
                    if gv != v:
                        diffs.append(f"{d.name} {o['participant']} {k}: 재계산 {gv} ≠ 공식 {v}")
        if not diffs or not diffs[-1].startswith(d.name):
            diffs.append(f"{d.name}: summary.csv 바이트가 다름")
    return len(runs), n_rows, diffs


def check_season2(root, results_dir, inputs):
    """거치식 공식·대결 결과(6용사)를 이 입력으로 다시 계산해 summary.csv·monthly_records.csv SHA-256 을 run.json 과 대조."""
    runs = latest_runs(Path(root) / results_dir, SEASON2_ID)
    diffs = []
    for sid, d in runs.items():
        run = json.loads((d / "run.json").read_text(encoding="utf-8"))
        sc = json.loads((d / "scenario.json").read_text(encoding="utf-8"))
        records, summary = s2.run(sc, inputs.months(sc))
        for name, data in (("summary.csv", s2.summary_csv(summary)), ("monthly_records.csv", s2.records_csv(records))):
            if bt.sha256_bytes(data) != (run.get("outputs") or {}).get(name):
                diffs.append(f"{d.name}: {name} 재계산 SHA-256 이 기록과 다름")
    return len(runs), diffs


def restore_records(root, inputs, targets=None):
    """최신 공식·대결 결과의 monthly_records.csv(올리지 않는 파일)를 다시 만든다.
    다시 만든 바이트의 SHA-256 이 run.json 기록과 같을 때만 쓴다. 이미 있으면 SHA-256 만 확인한다.
    → {폴더 묶음: (쓴 수, 이미 있음, 불일치 목록)}"""
    targets = targets or (("results", OFFICIAL_ID, False), ("results/duel", OFFICIAL_ID, False),
                          ("results/season2", SEASON2_ID, True), ("results/season2/duel", SEASON2_ID, True))
    out = {}
    for rel, pattern, season2 in targets:
        wrote = kept = 0
        bad = []
        for sid, d in latest_runs(Path(root) / rel, pattern).items():
            run = json.loads((d / "run.json").read_text(encoding="utf-8"))
            recorded = (run.get("outputs") or {}).get("monthly_records.csv")
            p = d / "monthly_records.csv"
            if p.exists():
                if bt.sha256_file(p) == recorded:
                    kept += 1
                else:
                    bad.append(f"{d.name}: 있는 monthly_records.csv 가 기록과 다름(건드리지 않음)")
                continue
            sc = json.loads((d / "scenario.json").read_text(encoding="utf-8"))
            months = inputs.months(sc)
            data = s2.records_csv(s2.run(sc, months)[0]) if season2 else bt.records_csv(bt.run(sc, months)[0])
            if bt.sha256_bytes(data) != recorded:
                bad.append(f"{d.name}: 다시 만든 월별 기록이 기록과 다름(쓰지 않음)")
                continue
            p.write_bytes(data)
            wrote += 1
        out[rel] = (wrote, kept, bad)
    return out


# ---------------------------------------------------------------- 연구용 11명 시나리오
def make_scenarios(root=ROOT):
    """{파일 이름: 시나리오}. 조건은 거치식 공식 시나리오, 참가자는 같은 전장·금리의 적립식 공식 시나리오 11명."""
    official = s2.make_scenarios()
    out = {}
    for field in s2.FIELDS:
        _, prefix, _, _, title = field
        for rk, rate in s2.RATES.items():
            base = official[f"s2_{prefix}_{rk}.json"]
            s1 = json.loads((Path(root) / "scenarios" / f"{prefix}_{rk}.json").read_text(encoding="utf-8"))
            sid = f"s2r_{prefix}_{rk}"
            sc = dict(base)
            sc["scenario_id"] = sid
            sc["research_version"] = RESEARCH_VERSION
            sc["description"] = (f"거치식(시즌2 기획안 B) 연구용 11명 · {title} 전장 · 연 {rate * 100:g}%(차입 = 저축 = 버킷). "
                                 "총자산 100,000, 월 생활비 250(연 3% 정액) 인출, 비상금 버킷 60개월 치 15,000(리필 없음, 손실 월 우선 사용). "
                                 "참가자 규칙 v1.7 11명(적립식 공식 시나리오와 같은 정의), 거래비용·세금 0.")
            sc["participants"] = s1["participants"]
            out[f"{sid}.json"] = sc
    return out


def validate_research(root, sc):
    """연구용 시나리오가 거치식 공식 조건 + 적립식 공식 11명과 정확히 같은지 확인한다."""
    if not isinstance(sc, dict) or sc.get("research_version") != RESEARCH_VERSION:
        raise InputError(f"시나리오: research_version 은 {RESEARCH_VERSION} 이어야 함")
    expected = make_scenarios(root).get(f"{sc.get('scenario_id')}.json")
    if expected is None:
        raise InputError("시나리오: scenario_id 는 s2r_<전장>_r1~r3 이어야 함")
    if sc != expected:
        raise InputError(f"시나리오: {sc['scenario_id']} 이 거치식 공식 조건 + 적립식 11명 정의와 다름")
    if [p["short"] for p in sc["participants"]] != list(RESEARCH_HEROES):
        raise InputError("시나리오: 참가자가 11명 v1.7 구성과 다름")
    s2.validate_scenario(dict(sc, participants=[p for p in sc["participants"] if p["short"] in s2.SEASON2_HEROES]))
    for p in sc["participants"]:
        sig = p["signal"]
        if sig["type"] == "sp500_mdd_quadratic" and sig.get("sp500_alignment") != bt.ASSETS[sc["asset"]]["sp500_alignment"]:
            raise InputError(f"시나리오: {p['short']} 의 sp500_alignment 가 전장 규칙과 다름")
    return sc


def scenario_bytes(sc):
    return s2.scenario_bytes(sc)


def generate_scenarios(root):
    base = Path(root) / SCENARIO_DIR
    base.mkdir(parents=True, exist_ok=True)
    scs = make_scenarios(root)
    for name, sc in scs.items():
        validate_research(root, sc)
        (base / name).write_bytes(scenario_bytes(sc))
    return len(scs)


# ---------------------------------------------------------------- 실행·재현
def compute(root, scenario, inputs):
    validate_research(root, scenario)
    rows, data_sha, data_rel = inputs.get(scenario["asset"])
    months = bt.select_period(rows, scenario["start_month"], scenario.get("end_month"))
    records, summary = s2.run(scenario, months)
    info = {"data_source": "v2_inputs_csv", "data_file": data_rel, "data_sha256": data_sha,
            "first_month": months[0]["date"], "last_month": months[-1]["date"], "months": len(months)}
    return {"monthly_records.csv": s2.records_csv(records), "summary.csv": s2.summary_csv(summary)}, info, summary


def write_result(root, raw, scenario, run_id, inputs, results_dir=RESULTS_DIR):
    outputs, info, summary = compute(root, scenario, inputs)
    results = Path(root) / results_dir
    final = results / f"backtest_{scenario['scenario_id']}_{run_id}"
    staging = results / f".staging_backtest_{run_id}"
    if final.exists() or staging.exists():
        raise InputError(f"결과 폴더가 이미 있음(덮어쓰지 않음): {final}")
    staging.mkdir(parents=True)
    files = dict(outputs)
    files["scenario.json"] = raw
    for name, data in files.items():
        (staging / name).write_bytes(data)
    run_info = {
        "run_id": run_id,
        "season": 2,
        "research_version": RESEARCH_VERSION,
        "engine_version": s2.ENGINE_VERSION,
        "engine_sha256": bt.sha256_file(Path(s2.__file__)),
        "research_tool_sha256": bt.sha256_file(Path(__file__)),
        "season1_engine_sha256": bt.sha256_file(Path(bt.__file__)),
        "scenario_id": scenario["scenario_id"],
        "season2_rules_version": scenario["season2_rules_version"],
        "participant_rules_version": scenario["participant_rules_version"],
        "scenario_sha256": bt.sha256_bytes(raw),
        "data_run_id": scenario["data_run_id"],
        "asset": scenario["asset"],
        "input": info,
        "outputs": {name: bt.sha256_bytes(data) for name, data in outputs.items()},
        "bankrupt": [{"participant": s["participant"], "date": s["bankrupt_date"], "cause": s["bankrupt_cause"]}
                     for s in summary if s["status"] == "bankrupt"],
        "assumptions": ASSUMPTIONS,
        "created_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    with open(staging / "run.json", "w", encoding="utf-8") as f:
        json.dump(run_info, f, ensure_ascii=False, indent=1)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    os.rename(staging, final)
    return final, summary


def reproduce(root, result_dir, inputs):
    result_dir = Path(result_dir)
    try:
        run_info = json.loads((result_dir / "run.json").read_text(encoding="utf-8"))
        raw = (result_dir / "scenario.json").read_bytes()
        scenario = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError):
        raise InputError(f"결과 폴더의 run.json/scenario.json 을 읽을 수 없음: {result_dir}")
    ok = bt.sha256_bytes(raw) == run_info.get("scenario_sha256")
    print(f"  scenario.json: 기록과 {'일치' if ok else '불일치'}")
    outputs, info, _ = compute(root, scenario, inputs)
    same_input = info["data_sha256"] == (run_info.get("input") or {}).get("data_sha256")
    ok = ok and same_input
    print(f"  입력 {info['data_file']}: 기록과 {'일치' if same_input else '불일치'}")
    for name, data in outputs.items():
        recorded = (run_info.get("outputs") or {}).get(name)
        stored = result_dir / name
        stored_sha = bt.sha256_file(stored) if stored.is_file() else None
        new_sha = bt.sha256_bytes(data)
        same = new_sha == recorded and (stored_sha == recorded or (stored_sha is None and name == "monthly_records.csv"))
        ok = ok and same
        print(f"  {name}: 재계산={'일치' if new_sha == recorded else '불일치'}, "
              f"저장본={'없음(올리지 않는 파일)' if stored_sha is None else '일치' if stored_sha == recorded else '불일치'}")
    return ok


# ---------------------------------------------------------------- 기준표 대조
def summary_cell(row):
    """summary.csv 한 행(문자열) → Dot 기준표 칸(파산 ×YYYY-MM, 실질 고갈 ~정수, 그 밖 정수 반올림)."""
    if row["status"] == "bankrupt":
        return "×" + row["bankrupt_date"][:7]
    value = int(round(float(row["final_net_worth"])))
    return f"~{value}" if row["drained"] == "1" else str(value)


def matrix_from_results(root, results_dir=RESULTS_DIR):
    """최신 연구용 결과 18건 → {scenario_id: {"cells": {용사: 칸}, "winner": [1위 용사]}}."""
    out = {}
    for sid, d in latest_runs(Path(root) / results_dir, re.compile(r"s2r_(?:us|nk225|amzn|hsi|kospi|gold)_r[123]")).items():
        with (d / "summary.csv").open(encoding="utf-8", newline="") as f:
            rows = list(csv.DictReader(f))
        out[sid] = {"cells": {r["participant"]: summary_cell(r) for r in rows},
                    "winner": [r["participant"] for r in rows if r["rank"] == "1"]}
    return out


def compare_matrix(got, fixture):
    diffs = []
    expected = fixture["matrix"]
    if sorted(got) != sorted(expected):
        diffs.append(f"시나리오 구성이 다름: 결과 {sorted(got)} / 기준 {sorted(expected)}")
    for sid in sorted(set(got) & set(expected)):
        e, g = expected[sid], got[sid]
        for hero in RESEARCH_HEROES:
            if str(g["cells"].get(hero)) != str(e["cells"][hero]):
                diffs.append(f"{sid} {hero}: 결과 {g['cells'].get(hero)} ≠ 기준 {e['cells'][hero]}")
        if g["winner"] != e["winner"]:
            diffs.append(f"{sid} 1위: 결과 {g['winner']} ≠ 기준 {e['winner']}")
    return diffs


def six_hero_summary(summary):
    """11명 결과에서 순혈 6용사만 꺼내 6명끼리 순위를 다시 매긴 거치식 공식 순서의 summary(바이트 대조용)."""
    six = [{k: v for k, v in s.items() if k != "rank"} for s in summary if s["participant"] in s2.SEASON2_HEROES]
    order = {h: i for i, h in enumerate(p["short"] for p in s2.PARTICIPANTS)}
    six.sort(key=lambda s: order[s["participant"]])
    return bt.rank_participants(six)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--check-season1", action="store_true")
    g.add_argument("--check-season2", action="store_true")
    g.add_argument("--restore-records", action="store_true")
    g.add_argument("--generate-scenarios", action="store_true")
    g.add_argument("--all", action="store_true")
    g.add_argument("--reproduce")
    g.add_argument("--check-matrix", action="store_true")
    ap.add_argument("--duel", action="store_true", help="--check-season1 에서 대결 162건도 대조")
    ap.add_argument("--inputs-dir", default=INPUT_DIR)
    ap.add_argument("--run-id")
    args = ap.parse_args(argv)
    inputs = Inputs(ROOT, args.inputs_dir)
    try:
        if args.check_season1:
            ok = True
            for rd, label in [("results", "공식")] + ([("results/duel", "대결")] if args.duel else []):
                n_runs, n_rows, diffs = check_season1(ROOT, rd, inputs)
                print(f"적립식 {label}: 결과 {n_runs}건, {n_rows}행, 불일치 {len(diffs)}개")
                for x in diffs[:30]:
                    print("  " + x)
                ok = ok and not diffs
            return 0 if ok else 1
        if args.check_season2:
            ok = True
            for rd in ("results/season2", "results/season2/duel"):
                n, diffs = check_season2(ROOT, rd, inputs)
                print(f"거치식 {rd}: 결과 {n}건, 불일치 {len(diffs)}개")
                for x in diffs[:30]:
                    print("  " + x)
                ok = ok and not diffs
            return 0 if ok else 1
        if args.restore_records:
            ok = True
            for rel, (wrote, kept, bad) in restore_records(ROOT, inputs).items():
                print(f"{rel}: 새로 씀 {wrote}, 이미 있음 {kept}, 문제 {len(bad)}")
                for x in bad[:30]:
                    print("  " + x)
                ok = ok and not bad
            return 0 if ok else 1
        if args.generate_scenarios:
            print(f"시나리오 {generate_scenarios(ROOT)}건을 {SCENARIO_DIR}/ 에 썼다")
            return 0
        if args.reproduce:
            print(f"[재현 확인] {args.reproduce}")
            ok = reproduce(ROOT, args.reproduce, inputs)
            print("재현 성공" if ok else "재현 실패")
            return 0 if ok else 1
        if args.check_matrix:
            fixture = json.loads((ROOT / MATRIX_FIXTURE).read_text(encoding="utf-8"))
            diffs = compare_matrix(matrix_from_results(ROOT), fixture)
            print(f"Dot 기준표 대조: 18경기 × 11명 + 1위, 불일치 {len(diffs)}개")
            for x in diffs[:30]:
                print("  " + x)
            return 0 if not diffs else 1
        run_id = args.run_id or datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        if not bt.RUN_ID_RE.match(run_id):
            raise InputError("--run-id 형식 오류")
        n = 0
        for p in sorted((ROOT / SCENARIO_DIR).glob("s2r_*.json")):
            raw = p.read_bytes()
            sc = json.loads(raw.decode("utf-8"))
            final, summary = write_result(ROOT, raw, sc, run_id, inputs)
            print(f"  {final.name}: " + ", ".join(f"{s['participant']} {s2.matrix_cell(s)}" for s in summary[:3]) + " …")
            n += 1
        print(f"거치식 연구용 11명 {n}건 실행(run_id {run_id})")
        return 0
    except InputError as e:
        print(f"[멈춤] {e}", file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError) as e:
        print(f"[오류] {type(e).__name__}: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
