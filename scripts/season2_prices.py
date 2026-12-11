#!/usr/bin/env python3
"""검증된 6전장 월말 가격 CSV(정크 스프레드 없음)로 시즌1 6용사 결과를 대조하고, 시즌2 엔진에 가격을 넘긴다.

배경(2026-12-11): 확정 데이터 monthly.csv(가격 + 정크 스프레드, 매니페스트 SHA-256 고정)가 없는 컴퓨터에서
Dot 이 시즌1 결과와 대조해 둔 전장별 월말 가격만으로 시즌2를 돌리기 위한 경로다.
- 가격 파일은 저장소에 올리지 않는다(.gitignore 의 data/local/ 아래 data/local/season2_prices/<ASSET>.csv).
  열은 date(YYYY-MM-DD), <가격 열>(backtest.ASSETS 의 price_col) 두 개뿐이다.
- 자체 신호 순혈 6용사(성실·신중·용기·인내MDD·절제MDD·유연MDD)는 고정 비중이거나 전장 자체 낙폭만 보므로
  정크 스프레드·미국 낙폭이 필요 없다. 이 6명만 계산한다.
- check-season1: 시즌1 공식 18건 + 대결 162건(같은 시나리오의 최신 run_id)의 summary.csv 에서 6용사 행을 꺼내
  같은 엔진(backtest.run)으로 다시 계산한 값과 글자까지(fmt 문자열) 비교한다. 시즌1 결과 파일은 읽기만 한다.

사용법: python3 scripts/season2_prices.py --check-season1 [--prices-dir data/local/season2_prices] [--duel]
종료 코드: 0 = 전부 일치, 1 = 불일치·입력 오류
"""
import argparse
import csv
import io
import json
import math
import re
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import backtest as bt  # noqa: E402

ROOT = bt.ROOT
DEFAULT_DIR = "data/local/season2_prices"
PURE_HEROES = ("성실", "신중", "용기", "인내MDD", "절제MDD", "유연MDD")
OFFICIAL_ID = re.compile(r"(?:duel_)?(?:us|nk225|amzn|hsi|kospi|gold)_(?:r[123]|[LMH]{3})")
COMPARE = ("status", "last_date", "final_net_worth", "cum_income", "irr_annual", "mdd", "max_debt", "bankrupt_date")


def price_path(root, prices_dir, asset):
    return Path(root) / prices_dir / f"{asset}.csv"


def load_price_csv(root, prices_dir, asset):
    """→ (행 목록[{date, price, spread=0.0}], 파일 SHA-256, 저장소 기준 상대 경로)."""
    if asset not in bt.ASSETS:
        raise bt.InputError(f"지원하지 않는 asset: {asset}")
    p = price_path(root, prices_dir, asset)
    if not p.is_file():
        raise bt.InputError(f"가격 파일 없음: {prices_dir}/{asset}.csv")
    raw = p.read_bytes()
    col = bt.ASSETS[asset]["price_col"]
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8")))
    if reader.fieldnames != ["date", col]:
        raise bt.InputError(f"{asset}.csv 열 이름이 date,{col} 가 아님")
    rows = []
    for i, r in enumerate(reader, start=2):
        try:
            d = datetime.strptime(r["date"], "%Y-%m-%d").date()
            price = float(r[col])
        except (ValueError, TypeError):
            raise bt.InputError(f"{asset}.csv {i}행: 날짜 또는 숫자 형식 오류")
        if not (math.isfinite(price) and price > 0):
            raise bt.InputError(f"{asset}.csv {i}행: 가격이 유한한 양수가 아님")
        rows.append({"date": d.isoformat(), "price": price, "spread": 0.0})
    if not rows:
        raise bt.InputError(f"{asset}.csv 가 비어 있음")
    for a, b in zip(rows, rows[1:]):
        if bt._month_index(b["date"][:7]) - bt._month_index(a["date"][:7]) != 1:
            raise bt.InputError(f"{asset}.csv 월이 연속되지 않음: {a['date']} → {b['date']}")
    try:
        rel = str(p.resolve().relative_to(Path(root).resolve()))
    except ValueError:
        rel = str(p)
    return rows, bt.sha256_bytes(raw), rel


def _latest_runs(results_dir):
    latest = {}
    for d in sorted(Path(results_dir).glob("backtest_*")):
        if not (d / "run.json").is_file() or not (d / "summary.csv").is_file() or not (d / "scenario.json").is_file():
            continue
        run = json.loads((d / "run.json").read_text(encoding="utf-8"))
        sid = run.get("scenario_id")
        if not OFFICIAL_ID.fullmatch(sid or ""):                # 예전 v1.0 기록 등은 빼고 전장 × 금리 시나리오만
            continue
        if (sid not in latest or run.get("run_id", "") >= latest[sid][0]):
            latest[sid] = (run.get("run_id", ""), d)
    return {sid: d for sid, (_, d) in sorted(latest.items())}


def check_dir(root, prices_dir, results_dir):
    """→ (비교한 결과 폴더 수, 비교한 6용사 행 수, 불일치 목록)."""
    cache, diffs, n_rows = {}, [], 0
    runs = _latest_runs(Path(root) / results_dir)
    for sid, d in runs.items():
        sc = json.loads((d / "scenario.json").read_text(encoding="utf-8"))
        asset = sc["asset"]
        if asset not in cache:
            cache[asset] = load_price_csv(root, prices_dir, asset)[0]
        pure = [p for p in sc["participants"] if p["short"] in PURE_HEROES]
        if sorted(p["short"] for p in pure) != sorted(PURE_HEROES):
            diffs.append(f"{d.name}: 6용사 구성이 다름")
            continue
        sc6 = dict(sc, participants=pure)
        months = bt.select_period(cache[asset], sc["start_month"], sc.get("end_month"))
        _, summary = bt.run(sc6, months)
        got = {s["participant"]: s for s in summary}
        with (d / "summary.csv").open(encoding="utf-8", newline="") as f:
            official = {r["participant"]: r for r in csv.DictReader(f)}
        for hero in PURE_HEROES:
            n_rows += 1
            o, g = official[hero], got[hero]
            for k in COMPARE:
                gv = g[k] if k in ("status", "last_date", "bankrupt_date") else bt.fmt(g[k])
                if str(gv) != o[k]:
                    diffs.append(f"{d.name} {hero} {k}: 재계산 {gv} ≠ 공식 {o[k]}")
    return len(runs), n_rows, diffs


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--check-season1", action="store_true", required=True)
    ap.add_argument("--prices-dir", default=DEFAULT_DIR)
    ap.add_argument("--duel", action="store_true", help="대결 162건도 대조")
    args = ap.parse_args(argv)
    ok = True
    try:
        targets = [("results", "공식")] + ([("results/duel", "대결")] if args.duel else [])
        for rd, label in targets:
            n_runs, n_rows, diffs = check_dir(ROOT, args.prices_dir, rd)
            print(f"시즌1 {label}: 결과 {n_runs}건 × 6용사 = {n_rows}행, 불일치 {len(diffs)}개")
            for x in diffs[:30]:
                print("  " + x)
            ok = ok and not diffs
    except bt.InputError as e:
        print(f"[멈춤] {e}", file=sys.stderr)
        return 1
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
