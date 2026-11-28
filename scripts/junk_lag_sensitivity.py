#!/usr/bin/env python3
"""정크 스프레드 발표 시점 민감도 점검(백테스트 아님).

채권사이클맨의 신호는 '리밸런싱일보다 앞선 날짜 중 가장 최근 관측값'을 쓴다.
그 값이 실제로 장 마감 전에 공개됐는지는 전체 기간에 대해 확인하지 못했으므로,
더 오래된 값(관측 1개·2개 더 이전)을 썼다면 목표 RR이 얼마나 달라지는지 센다.
참고로 당일 관측값(현재 규칙에서는 쓰지 않음)을 썼을 때의 차이도 센다.

목표 RR(작업 규칙): 스프레드 ≤ 3% → +30%, ≥ 9% → −30%, 사이는 직선 보간(1%p당 RR 10%p).

입력: 가장 최근 확정 실행의 버전 폴더(junk_spread_daily.csv, monthly_audit.csv).
      매니페스트 SHA-256과 같을 때만 계산한다.
출력: results/junk_lag_sensitivity_<분석 시각>.json (건수·통계·날짜만, 스프레드 값 없음)

사용법: python3 scripts/junk_lag_sensitivity.py
"""

from __future__ import annotations

import csv
import datetime as dt
import hashlib
import io
import json
import sys
from pathlib import Path

from update_data import StopForPM, VERSIONS, load_manifests, missing_logged_manifests, read_log

ROOT = Path(__file__).resolve().parent.parent
RESULTS = ROOT / "results"


def target_rr(s: float) -> float:
    if s <= 3:
        return 30.0
    if s >= 9:
        return -30.0
    return 30.0 - (s - 3.0) * 10.0


def zone(s: float) -> str:
    return "low" if s <= 3 else "high" if s >= 9 else "mid"


def main() -> int:
    try:
        rows = read_log()
        manifests = load_manifests()
    except (StopForPM, OSError) as e:
        print(f"확정 기록 확인 실패: {e}")
        return 1
    problems = missing_logged_manifests(rows, manifests)
    if problems:
        print("\n".join(problems))
        return 1
    if not manifests:
        print("확정 실행이 없습니다.")
        return 1
    rid = max(manifests)
    outputs = manifests[rid]["outputs"]
    hashes, inputs = {}, {}
    for name in ("junk_spread_daily.csv", "monthly_audit.csv"):
        path = VERSIONS / rid / name
        key = f"data/processed/versions/{rid}/{name}"
        try:
            data = path.read_bytes()
            want = outputs[key]["sha256"]
        except (OSError, KeyError):
            print(f"확정 입력 파일 또는 해시가 없습니다: {key}")
            return 1
        got = hashlib.sha256(data).hexdigest()
        if got != want:
            print(f"확정 실행의 입력 파일이 매니페스트와 다릅니다: {key}")
            return 1
        hashes[name] = got
        inputs[name] = list(csv.DictReader(io.StringIO(data.decode("utf-8"), newline="")))
    junk = [(dt.date.fromisoformat(r["date"]), float(r["junk_spread"]))
            for r in inputs["junk_spread_daily.csv"] if r["junk_spread"]]
    audit = inputs["monthly_audit.csv"]

    alts = {"same_day": 0, "one_older": 2, "two_older": 3}   # 현재 규칙 = 앞선 관측 중 1번째
    acc = {k: {"months": 0, "rr_changed": 0, "abs_sum": 0.0, "max_abs": 0.0, "max_month": None,
               "ge_5pp": 0, "ge_10pp": 0, "zone_changed": 0} for k in alts}
    mid_months = 0
    for r in audit:
        T = dt.date.fromisoformat(r["date"])
        before = [v for d, v in junk if d < T]
        cur = before[-1]
        # 감사표의 신호값과 같은지 확인(같은 규칙으로 계산했는지)
        if f"{cur}" != f"{float(r['junk_spread'])}":
            print(f"{r['month']}: 감사표 신호값과 다시 계산한 값이 다릅니다")
            return 1
        mid_months += zone(cur) == "mid"
        for k, n in alts.items():
            if n == 0:
                if not r["junk_spread_same_day_reference"]:
                    continue
                alt = float(r["junk_spread_same_day_reference"])
            else:
                if len(before) < n:
                    continue
                alt = before[-n]
            a = acc[k]
            a["months"] += 1
            d = abs(target_rr(alt) - target_rr(cur))
            if d > 1e-9:
                a["rr_changed"] += 1
            a["abs_sum"] += d
            if d > a["max_abs"]:
                a["max_abs"], a["max_month"] = d, r["month"]
            a["ge_5pp"] += d >= 5 - 1e-9
            a["ge_10pp"] += d >= 10 - 1e-9
            a["zone_changed"] += zone(alt) != zone(cur)

    summary = {
        "analysis": "junk spread publication-lag sensitivity (signal only, not a backtest)",
        "created_utc": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "input_run_id": rid,
        "input_sha256": hashes,
        "months": len(audit),
        "months_signal_between_3_and_9": mid_months,
        "rr_rule": "spread<=3 -> +30, >=9 -> -30, linear between (10 RR pp per 1 spread pp)",
        "alternatives": {
            k: {"months_compared": a["months"], "months_rr_changed": a["rr_changed"],
                "mean_abs_rr_change_pp": round(a["abs_sum"] / a["months"], 2) if a["months"] else None,
                "max_abs_rr_change_pp": round(a["max_abs"], 2), "max_change_month": a["max_month"],
                "months_change_ge_5pp": a["ge_5pp"], "months_change_ge_10pp": a["ge_10pp"],
                "months_zone_changed": a["zone_changed"]}
            for k, a in acc.items()},
    }
    RESULTS.mkdir(exist_ok=True)
    out = RESULTS / f"junk_lag_sensitivity_{summary['created_utc'].replace('-', '').replace(':', '')}.json"
    if out.exists():
        print(f"이미 있는 결과 파일: {out}")
        return 1
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"\n저장: {out.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
