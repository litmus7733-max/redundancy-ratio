#!/usr/bin/env python3
"""「여섯 용사의 대결」 시즌2(은퇴자·인출기) 엔진. 기획안 B(연 3% 정액 인출 + 5년 치 비상금 버킷).

시즌1(사회초년생·적립기) 엔진 scripts/backtest.py 는 고치지 않고 읽기만 한다(자료 읽기·SHA-256 대조·목표 RR·순위 규칙 재사용).
시즌2 시나리오는 scenarios/season2/, 결과는 results/season2/ 에만 쓴다(시즌1 경로를 덮어쓰지 않음).

확정 스펙(2026-12-11 PM [SPEC-APPROVED], 기획안 B)
- 시작: 총자산 W₀ = 100,000. 월 생활비 w = W₀ × 3% ÷ 12 = 250. 비상금 버킷 B₀ = 60w = 15,000.
  투자계좌 현금 C₀ = W₀ − B₀ = 85,000, 위험자산 S₀ = 0, 부채 D₀ = 0. 노동소득·세금·거래비용 없음.
  버킷은 목표 RR 계산·리밸런싱·차입 담보에서 뺀다(투자계좌만 RR 대상).
- 한 달 계산 순서
  ① 첫 달은 수익률·이자 없이 인출부터 한다.
     둘째 달부터 S ← S × (Pₜ / Pₜ₋₁), C·D·B 에 각각 (1 + r/12)(r = 그 달 금리 구간의 연이율. 차입 = 저축).
  ② V = S + C − D(투자계좌 순자산), N = V + B(총순자산). V 가 직전 월 거래 후 투자계좌 순자산보다 낮으면 손실 월.
  ③ N ≤ 0 이면 즉시 파산(부활 없음, 원인 = 인출 전 순자산 0 이하).
     V < 0 < N 이면 투자계좌를 청산(보유자산 전부 매도)하고 버킷에서 −V 만큼 부채 부족액을 먼저 갚는다.
  ④ 생활비 w 인출. 손실 월 = 버킷 → 투자계좌, 평시 = 투자계좌 → 버킷 순.
     투자계좌에서는 순자산 V 한도 안에서 현금부터 쓰고 부족분만 보유자산을 판다(생활비 목적 신규 차입 없음).
     평시 버킷 보충(리필)은 없다. 양쪽을 써도 모자라면 낼 수 있는 만큼만 내고 미지급액을 기록한다.
     인출 후 N ≤ 0(정확히 0 포함)이면 파산(원인 = 인출 후 고갈).
  ⑤ 리밸런싱: 그 달 말 종가로 만든 자체 낙폭으로 시즌1 v1.7 목표 RR 을 그대로 부른다.
     인출 후 투자계좌 순자산 V′ 기준 목표 보유액 S* = V′ × (1 − RR). 인내형 = max(인출 후 보유액, S*), 절제형 = S*.
     V′ − 보유액이 양수면 현금, 음수면 부채. 버킷은 건드리지 않는다. 새 비중은 다음 달 수익률부터.
     생활비 목적 매도와 전략 리밸런싱 매도(인내형은 0)를 따로 기록한다.
- 출력: 최종 순자산, 파산 월·원인, 미지급 생활비, 종료 실질 고갈(생존 + 0 < N < 0.2 W₀) 여부.
- 순위: 생존자는 최종 순자산 내림차순, 파산자는 그 아래에서 늦게 파산한 순(시즌1 규칙 그대로).

참가자: 게임의 자체 신호 순혈 6용사(성실·신중·용기·인내MDD·절제MDD·유연MDD). 신호는 fixed·drawdown 만 받는다.

사용법
  python3 scripts/season2.py --scenario scenarios/season2/s2_us_r1.json   → results/season2/backtest_s2_us_r1_<RUN_ID>/
  python3 scripts/season2.py --reproduce results/season2/backtest_<…>       (재계산·저장본·run.json SHA-256 대조)
  python3 scripts/season2.py --generate-scenarios                          (scenarios/season2/ 18건 + duel/ 162건 다시 쓰기)
  python3 scripts/season2.py --all [--prices-dir data/local/season2_prices]   (180건 한 번에. 가격 CSV 는 scripts/season2_prices.py)
종료 코드: 0 = 성공, 1 = 입력 오류·재현 불일치
Python 표준 라이브러리만 쓴다. 월별 기록(monthly_records.csv)은 올리지 않는다(.gitignore).
"""
import argparse
import csv
import io
import itertools
import json
import math
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import backtest as bt  # noqa: E402  (시즌1 엔진: 읽기 전용 재사용)

ENGINE_VERSION = "s2-1.0"
RULES_VERSION = "season2-B"
ROOT = bt.ROOT
InputError = bt.InputError

SEASON2_HEROES = ("성실", "신중", "용기", "인내MDD", "절제MDD", "유연MDD")
SIGNALS = ("fixed", "drawdown")
CAUSES = {"pre_withdrawal": "인출 전 순자산 0 이하", "after_withdrawal": "인출 후 고갈"}

RECORD_COLUMNS = [
    "date", "participant", "status", "loss_month", "account_before", "net_worth_before",
    "liquidation_sell", "liquidation_repay", "paid_account", "paid_bucket", "unpaid", "living_sell",
    "stock", "cash", "debt", "bucket", "account", "net_worth",
    "target_rr", "actual_rr", "buy", "strategy_sell", "cause",
]
SUMMARY_COLUMNS = [
    "rank", "participant", "name", "status", "last_date", "final_net_worth", "final_bucket",
    "total_paid", "unpaid_living", "drained", "bankrupt_date", "bankrupt_cause",
]

ASSUMPTIONS = [
    "시즌2 기획안 B: 총자산 100,000, 월 생활비 250(초기 자산의 연 3% ÷ 12) 정액 인출, 비상금 버킷 60개월 치(15,000)를 투자계좌와 따로 둔다.",
    "첫 달은 수익률·이자 없이 인출부터 한다. 둘째 달부터 월말 종가 배수로 보유자산을, 연이율 ÷ 12 월복리로 투자계좌 현금·부채와 버킷을 정산한다.",
    "인출 전 투자계좌 순자산이 직전 월 거래 후 투자계좌 순자산보다 낮으면 손실 월이며, 손실 월은 버킷 → 투자계좌, 평시는 투자계좌 → 버킷 순으로 인출한다.",
    "투자계좌에서는 순자산 한도 안에서 현금부터 쓰고 부족분만 보유자산을 판다. 생활비 목적 신규 차입과 평시 버킷 보충은 없다.",
    "총순자산(투자계좌 + 버킷)이 인출 전에 0 이하이거나 인출 후 0 이하(정확히 0 포함)가 되면 파산하고 부활하지 않는다. "
    "투자계좌만 0 아래면 계좌를 청산하고 버킷으로 부족액을 먼저 갚는다.",
    "목표 RR 은 시즌1 참가자 규칙 v1.7(고정 비중·전장 자체 월말 낙폭)을 그대로 쓰고, 인출 후 투자계좌 순자산에만 적용한다. 버킷은 리밸런싱·담보에서 뺀다.",
    "MDD 계열은 각 전장 자체 지수의 시작 월 말부터 추적한 월말 고점 대비 하락률을 쓰고, 리밸런싱일 종가에 체결한다고 가정한다(시즌1과 같음).",
    "종료 실질 고갈 = 마지막 달까지 생존했지만 최종 총순자산이 초기 자산의 20% 미만(0 초과).",
]


# ---------------------------------------------------------------- 시나리오
def validate_scenario(sc):
    if not isinstance(sc, dict):
        raise InputError("시나리오: JSON 객체가 아님")
    if sc.get("season") != 2:
        raise InputError("시나리오: season 은 2 이어야 함(시즌1 시나리오는 scripts/backtest.py 로 돌린다)")
    for key in ("scenario_id", "season2_rules_version", "participant_rules_version", "data_run_id", "asset",
                "start_month", "initial_wealth", "withdrawal_rate", "bucket_months", "depletion_threshold",
                "borrow_rate", "cash_rate", "transaction_cost", "tax", "participants"):
        if key not in sc:
            raise InputError(f"시나리오: '{key}' 항목 없음")
    if sc["season2_rules_version"] != RULES_VERSION:
        raise InputError(f"시나리오: season2_rules_version 은 {RULES_VERSION} 이어야 함")
    for key in ("scenario_id", "participant_rules_version", "data_run_id"):
        if not isinstance(sc[key], str):
            raise InputError(f"시나리오: {key} 는 문자열이어야 함")
    if not re.fullmatch(r"[0-9A-Za-z._-]+", sc["scenario_id"]):
        raise InputError("시나리오: scenario_id 형식 오류")
    if not bt.RUN_ID_RE.match(sc["data_run_id"]):
        raise InputError("시나리오: data_run_id 형식 오류")
    if not isinstance(sc["asset"], str) or sc["asset"] not in bt.ASSETS:
        raise InputError(f"시나리오: 지원하지 않는 asset (지원 자산: {', '.join(bt.ASSETS)})")
    for key in ("transaction_cost", "tax"):
        if bt._finite_number(sc[key], key) != 0:
            raise InputError(f"시나리오: {key}=0 만 지원")
    w0 = bt._finite_number(sc["initial_wealth"], "initial_wealth")
    rate = bt._finite_number(sc["withdrawal_rate"], "withdrawal_rate")
    months = sc["bucket_months"]
    thr = bt._finite_number(sc["depletion_threshold"], "depletion_threshold")
    if w0 <= 0:
        raise InputError("시나리오: initial_wealth 는 0보다 커야 함")
    if not 0 < rate < 1:
        raise InputError("시나리오: withdrawal_rate 는 0과 1 사이여야 함")
    if isinstance(months, bool) or not isinstance(months, int) or months < 0:
        raise InputError("시나리오: bucket_months 는 0 이상의 정수여야 함")
    if w0 * rate / 12.0 * months > w0:
        raise InputError("시나리오: 비상금 버킷이 초기 자산보다 큼")
    if not 0 <= thr < 1:
        raise InputError("시나리오: depletion_threshold 는 0 이상 1 미만이어야 함")
    for key, required in (("start_month", True), ("end_month", False)):
        v = sc.get(key)
        if v is None and not required:
            continue
        if not isinstance(v, str) or not bt.MONTH_RE.fullmatch(v):
            raise InputError(f"시나리오: {key} 형식 오류(문자열 YYYY-MM)")
    if sc.get("end_month") is not None and sc["end_month"] < sc["start_month"]:
        raise InputError("시나리오: end_month 가 start_month 보다 앞섬")
    bt._validate_rates(sc)
    for seg in sc.get("rate_schedule") or [sc]:          # 버킷 이자는 저축 이율을 쓰므로 차입 = 저축만 받는다
        if seg["borrow_rate"] != seg["cash_rate"]:
            raise InputError("시나리오: 시즌2는 차입 이율 = 저축 이율만 지원")
    ps = sc["participants"]
    if not isinstance(ps, list) or not ps:
        raise InputError("시나리오: participants 가 비어 있음")
    seen = set()
    for p in ps:
        if not isinstance(p, dict):
            raise InputError("시나리오: participants 의 각 항목은 JSON 객체여야 함")
        short = p.get("short")
        if not isinstance(short, str) or not short or short in seen:
            raise InputError("시나리오: 참가자 short 이름이 없거나 중복")
        seen.add(short)
        if not isinstance(p.get("name"), str) or not p["name"]:
            raise InputError(f"시나리오: {short} 의 name 이 없거나 문자열이 아님")
        if p.get("style") not in bt.STYLES:
            raise InputError(f"시나리오: {short} 의 style 은 restrained/patient 중 하나")
        sig = p.get("signal")
        if not isinstance(sig, dict) or sig.get("type") not in SIGNALS:
            raise InputError(f"시나리오: {short} 의 signal.type 은 시즌2에서 fixed·drawdown(자체 신호)만 받음")
        if sig["type"] == "fixed":
            if bt._finite_number(sig.get("rr"), f"{short}.rr") >= 1:
                raise InputError(f"시나리오: {short} 의 rr 은 1(100%)보다 작아야 함")
        else:
            vals = [bt._finite_number(sig.get(k), f"{short}.{k}") for k in ("x_low", "rr_at_low", "x_high", "rr_at_high")]
            if not vals[0] < vals[2]:
                raise InputError(f"시나리오: {short} 의 x_low < x_high 가 아님")
            if max(vals[1], vals[3]) >= 1:
                raise InputError(f"시나리오: {short} 의 rr 은 1(100%)보다 작아야 함")
    return sc


def setup(sc):
    """시나리오에서 시작 값을 꺼낸다: (W₀, 월 생활비 w, 버킷 B₀)."""
    w0 = float(sc["initial_wealth"])
    w = w0 * float(sc["withdrawal_rate"]) / 12.0
    return w0, w, w * int(sc["bucket_months"])


# ---------------------------------------------------------------- 한 달 계산
def season2_step(state, growth, target, style, first, rate, w):
    """참가자 한 명의 한 달 계산.

    state: {stock, cash, debt, bucket, account_prev, paid}(전월 최종 상태), growth: 이번 달 종가 배수(첫 달은 쓰지 않음),
    rate: 그 달 연이율(현금·부채·버킷 공통), w: 월 생활비.
    반환: (새 state 또는 None(파산), 기록 dict)
    """
    stock, cash, debt, bucket = state["stock"], state["cash"], state["debt"], state["bucket"]
    if not first:                                                          # ① 수익률과 이자
        stock = stock * growth
        if rate:
            k = 1.0 + rate / 12.0
            cash, debt, bucket = cash * k, debt * k, bucket * k
    account = stock + cash - debt                                          # ② 투자계좌·총순자산
    net = account + bucket
    bt._require_finite(stock, cash, debt, bucket, account, net)
    loss = (not first) and account < state["account_prev"]
    rec = {"loss_month": loss, "account_before": account, "net_worth_before": net,
           "liquidation_sell": 0.0, "liquidation_repay": 0.0, "paid_account": 0.0, "paid_bucket": 0.0,
           "unpaid": 0.0, "living_sell": 0.0, "buy": 0.0, "strategy_sell": 0.0,
           "target_rr": None, "actual_rr": None, "cause": ""}
    if not first and net <= 0:                                             # ③ 인출 전 파산
        rec.update(status="bankrupt", stock=stock, cash=cash, debt=debt, bucket=bucket, account=account,
                   net_worth=net, cause="pre_withdrawal")
        return None, rec
    if account < 0:                                                        #    투자계좌 청산 + 버킷으로 부족액 선상환
        rec["liquidation_sell"] = stock
        rec["liquidation_repay"] = -account
        bucket = bucket + account
        stock = cash = debt = 0.0
        account = 0.0
    need = w                                                               # ④ 생활비 인출
    for source in (("bucket", "account") if loss else ("account", "bucket")):
        if need <= 0:
            break
        if source == "account":
            amount = min(need, max(account, 0.0))
            use_cash = min(cash, amount)
            cash -= use_cash
            sold = amount - use_cash
            if sold > 0:
                stock -= sold
                rec["living_sell"] = sold
            rec["paid_account"] = amount
            account = stock + cash - debt
        else:
            amount = min(need, max(bucket, 0.0))
            bucket -= amount
            rec["paid_bucket"] = amount
        need -= amount
    rec["unpaid"] = max(need, 0.0)
    net = account + bucket
    bt._require_finite(stock, cash, debt, bucket, account, net)
    if net <= 0 or rec["unpaid"] > 0:                                      #    인출 후 고갈(정확히 0 포함)
        rec.update(status="bankrupt", stock=stock, cash=cash, debt=debt, bucket=bucket, account=account,
                   net_worth=net, cause="after_withdrawal")
        return None, rec
    new_stock = bt.rebalance_stock(stock, account, target, style)          # ⑤ 리밸런싱(투자계좌만)
    rec["buy"] = max(new_stock - stock, 0.0)
    rec["strategy_sell"] = max(stock - new_stock, 0.0)
    new_cash, new_debt = bt.split_cash_debt(account, new_stock)
    actual = (new_cash - new_debt) / account if account > 0 else None
    bt._require_finite(new_stock, new_cash, new_debt, rec["buy"], rec["strategy_sell"])
    rec.update(status="alive", stock=new_stock, cash=new_cash, debt=new_debt, bucket=bucket,
               account=account, net_worth=net, target_rr=target, actual_rr=actual)
    paid = state["paid"] + rec["paid_account"] + rec["paid_bucket"]
    return {"stock": new_stock, "cash": new_cash, "debt": new_debt, "bucket": bucket,
            "account_prev": account, "paid": paid}, rec


def _rate_for(schedule, scenario, ym):
    if schedule is None:
        return float(scenario["cash_rate"])
    idx = bt._month_index(ym)
    for seg in schedule:
        if bt._month_index(seg["from"]) <= idx and (seg["to"] is None or idx <= bt._month_index(seg["to"])):
            return float(seg["cash_rate"])
    raise InputError(f"rate_schedule 에 {ym} 금리 구간 없음")


def run(scenario, months):
    """시간순 월말 자료 [{date, price, …}]로 (records, summary)를 계산한다."""
    w0, w, b0 = setup(scenario)
    thr = float(scenario["depletion_threshold"])
    months = bt.add_drawdowns(months)
    schedule = scenario.get("rate_schedule")
    participants = scenario["participants"]
    start = {"stock": 0.0, "cash": w0 - b0, "debt": 0.0, "bucket": b0, "account_prev": w0 - b0, "paid": 0.0}
    states = {p["short"]: dict(start) for p in participants}
    per = {p["short"]: [] for p in participants}
    dead = {}
    records = []
    for i, m in enumerate(months):
        rate = _rate_for(schedule, scenario, m["date"][:7])
        growth = None if i == 0 else m["price"] / months[i - 1]["price"]
        for p in participants:
            s = p["short"]
            if s in dead:
                continue
            target = bt.target_rr(p["signal"], m)
            new_state, rec = season2_step(states[s], growth, target, p["style"], i == 0, rate, w)
            rec = dict(rec, date=m["date"], participant=s)
            records.append(rec)
            per[s].append(rec)
            if new_state is None:
                dead[s] = (m["date"], rec["cause"], states[s]["paid"] + rec["paid_account"] + rec["paid_bucket"])
            else:
                states[s] = new_state
    summary = []
    for p in participants:
        s = p["short"]
        last = per[s][-1]
        alive = s not in dead
        final = last["net_worth"]
        summary.append({
            "participant": s, "name": p["name"], "status": "alive" if alive else "bankrupt",
            "last_date": last["date"], "final_net_worth": final, "final_bucket": last["bucket"],
            "total_paid": states[s]["paid"] if alive else dead[s][2],
            "unpaid_living": sum(r["unpaid"] for r in per[s]),
            "drained": bool(alive and 0 < final < thr * w0),
            "bankrupt_date": dead[s][0] if not alive else "",
            "bankrupt_cause": dead[s][1] if not alive else "",
        })
    return records, bt.rank_participants(summary)


# ---------------------------------------------------------------- 출력
def _cell(v):
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, str):
        return v
    if isinstance(v, int):                                                   # 순위처럼 정수는 시즌1 summary.csv 와 같게 "1"
        return str(v)
    return bt.fmt(v)


def records_csv(records):
    buf = io.StringIO()
    wr = csv.writer(buf, lineterminator="\n")
    wr.writerow(RECORD_COLUMNS)
    for r in records:
        wr.writerow([_cell(r[c]) for c in RECORD_COLUMNS])
    return buf.getvalue().encode("utf-8")


def summary_csv(summary):
    buf = io.StringIO()
    wr = csv.writer(buf, lineterminator="\n")
    wr.writerow(SUMMARY_COLUMNS)
    for s in summary:
        wr.writerow([_cell(s[c]) for c in SUMMARY_COLUMNS])
    return buf.getvalue().encode("utf-8")


def compute(root, scenario, prices_dir=None):
    """시나리오를 실행해 출력 파일 바이트와 입력 정보를 돌려준다(아무것도 쓰지 않음).

    prices_dir 가 없으면 확정 데이터 monthly.csv(매니페스트 SHA-256 대조)를, 있으면 그 폴더의 검증된 가격 CSV
    (scripts/season2_prices.py, 정크 스프레드 없음)를 쓴다. 어느 쪽을 썼는지는 run.json 의 input.data_source 에 남는다."""
    validate_scenario(scenario)
    if prices_dir:
        import season2_prices as sp
        rows, data_sha, data_rel = sp.load_price_csv(root, prices_dir, scenario["asset"])
        source = "price_csv"
    else:
        rows, data_sha, data_rel = bt.load_monthly(root, scenario["data_run_id"], asset=scenario["asset"])
        source = "manifest_monthly"
    months = bt.select_period(rows, scenario["start_month"], scenario.get("end_month"))
    info = {"data_source": source, "data_file": data_rel, "data_sha256": data_sha,
            "first_month": months[0]["date"], "last_month": months[-1]["date"], "months": len(months)}
    records, summary = run(scenario, months)
    return {"monthly_records.csv": records_csv(records), "summary.csv": summary_csv(summary)}, info, summary


def write_result(root, scenario_bytes, scenario, run_id, results_dir="results/season2", prices_dir=None):
    outputs, info, summary = compute(root, scenario, prices_dir=prices_dir)
    results = Path(root) / results_dir
    final = results / f"backtest_{scenario['scenario_id']}_{run_id}"
    staging = results / f".staging_backtest_{run_id}"
    if final.exists() or staging.exists():
        raise InputError(f"결과 폴더가 이미 있음(덮어쓰지 않음): {final}")
    staging.mkdir(parents=True)
    files = dict(outputs)
    files["scenario.json"] = scenario_bytes
    for name, data in files.items():
        (staging / name).write_bytes(data)
    run_info = {
        "run_id": run_id,
        "season": 2,
        "engine_version": ENGINE_VERSION,
        "engine_sha256": bt.sha256_file(Path(__file__)),
        "season1_engine_sha256": bt.sha256_file(Path(bt.__file__)),
        "scenario_id": scenario["scenario_id"],
        "season2_rules_version": scenario["season2_rules_version"],
        "participant_rules_version": scenario["participant_rules_version"],
        "scenario_sha256": bt.sha256_bytes(scenario_bytes),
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


def reproduce(root, result_dir):
    result_dir = Path(result_dir)
    try:
        run_info = json.loads((result_dir / "run.json").read_text(encoding="utf-8"))
        scenario_bytes = (result_dir / "scenario.json").read_bytes()
        scenario = json.loads(scenario_bytes.decode("utf-8"))
    except (OSError, ValueError):
        raise InputError(f"결과 폴더의 run.json/scenario.json 을 읽을 수 없음: {result_dir}")
    ok = bt.sha256_bytes(scenario_bytes) == run_info.get("scenario_sha256")
    print(f"  scenario.json: 기록과 {'일치' if ok else '불일치'}")
    recorded_input = run_info.get("input") or {}
    prices_dir = None
    if recorded_input.get("data_source") == "price_csv":                    # 검증된 가격 CSV 로 만든 결과는 같은 폴더의 CSV 로 재현
        prices_dir = str(Path(recorded_input["data_file"]).parent)
    outputs, info, _ = compute(root, scenario, prices_dir=prices_dir)
    same_input = info["data_sha256"] == (run_info.get("input") or {}).get("data_sha256")
    ok = ok and same_input
    print(f"  입력 {info['data_file']}: 기록과 {'일치' if same_input else '불일치'}")
    for name, data in outputs.items():
        recorded = (run_info.get("outputs") or {}).get(name)
        stored = result_dir / name
        stored_sha = bt.sha256_file(stored) if stored.is_file() else None
        new_sha = bt.sha256_bytes(data)
        same = new_sha == recorded == stored_sha
        ok = ok and same
        print(f"  {name}: 재계산={'일치' if new_sha == recorded else '불일치'}, 저장본={'일치' if stored_sha == recorded else '불일치'}")
    return ok


def matrix_cell(row):
    """Dot B 매트릭스 표기: 파산 = ×YYYY-MM, 실질 고갈 = ~정수, 그 밖 = 정수(반올림)."""
    if row["status"] == "bankrupt":
        return "×" + row["bankrupt_date"][:7]
    value = int(round(row["final_net_worth"]))
    return f"~{value}" if row["drained"] else value


# ---------------------------------------------------------------- 시나리오 만들기
FIELDS = [  # (asset, 시나리오 접두어, 시즌1 확정 실행 ID, 시작 월, 전장 이름)
    ("SP500TR", "us", "20261128T050030Z", "1997-01", "미국"),
    ("NIKKEI225", "nk225", "20261205T024704Z", "1997-01", "니케이225"),
    ("AMZN", "amzn", "20261206T030545Z", "1997-05", "아마존"),
    ("HSI", "hsi", "20261209T000358Z", "1997-01", "항셍"),
    ("KOSPI", "kospi", "20261209T093248Z", "1997-01", "코스피"),
    ("GOLD", "gold", "20261209T234849Z", "1997-01", "황금"),
]
RATES = {"r1": 0.01, "r2": 0.05, "r3": 0.10}
RATE_CODE = {"L": 0.01, "M": 0.05, "H": 0.10}
SEG_FROM = [None, "2007-01", "2017-01"]
SEG_TO = ["2006-12", "2016-12", None]
PARTICIPANTS = [
    {"short": "성실", "name": "적립식투자(성실)", "style": "patient", "signal": {"type": "fixed", "rr": 0.0}},
    {"short": "신중", "name": "자산배분맨(신중)", "style": "restrained", "signal": {"type": "fixed", "rr": 0.3}},
    {"short": "용기", "name": "레버리지맨(용기)", "style": "patient", "signal": {"type": "fixed", "rr": -0.3}},
    {"short": "인내MDD", "name": "주식순환맨(인내MDD)", "style": "patient",
     "signal": {"type": "drawdown", "x_low": -0.3, "rr_at_low": -0.3, "x_high": 0.0, "rr_at_high": 0.3}},
    {"short": "절제MDD", "name": "주식순환맨(절제MDD)", "style": "restrained",
     "signal": {"type": "drawdown", "x_low": -0.3, "rr_at_low": -0.3, "x_high": 0.0, "rr_at_high": 0.3}},
    {"short": "유연MDD", "name": "주식추세맨(유연MDD)", "style": "restrained",
     "signal": {"type": "drawdown", "x_low": -0.3, "rr_at_low": 0.3, "x_high": 0.0, "rr_at_high": -0.3}},
]


def _base(scenario_id, field, description):
    asset, _, run_id, start, _ = field
    return {
        "scenario_id": scenario_id, "season": 2, "season2_rules_version": RULES_VERSION,
        "description": description, "participant_rules_version": "v1.7",
        "data_run_id": run_id, "asset": asset, "start_month": start, "end_month": None,
        "initial_wealth": 100000, "withdrawal_rate": 0.03, "bucket_months": 60, "depletion_threshold": 0.2,
        "borrow_rate": None, "cash_rate": None, "transaction_cost": 0, "tax": 0,
        "participants": PARTICIPANTS,
    }


def make_scenarios():
    """{상대 경로: 시나리오 dict}: 공식 18건(6전장 × 고정 금리 3) + 대결 162건(6전장 × 금리 경로 27)."""
    common = ("총자산 100,000, 월 생활비 250(연 3% 정액) 인출, 비상금 버킷 60개월 치 15,000(리필 없음, 손실 월 우선 사용). "
              "자체 신호 순혈 6용사, 참가자 규칙 v1.7, 거래비용·세금 0, 강제청산 없음.")
    out = {}
    for field in FIELDS:
        asset, prefix, _, start, title = field
        for rk, rate in RATES.items():
            sid = f"s2_{prefix}_{rk}"
            sc = _base(sid, field, f"시즌2(은퇴자·인출기) 기획안 B · {title} 전장 · 연 {rate * 100:g}%(차입 = 저축 = 버킷). " + common)
            sc["borrow_rate"] = sc["cash_rate"] = rate
            out[f"{sid}.json"] = sc
        for combo in itertools.product("LMH", repeat=3):
            code = "".join(combo)
            sid = f"s2_duel_{prefix}_{code}"
            sched = []
            for k, c in enumerate(combo):
                sched.append({"from": SEG_FROM[k] or start, "to": SEG_TO[k],
                              "borrow_rate": RATE_CODE[c], "cash_rate": RATE_CODE[c]})
            desc = (f"시즌2 대결 · {title} 전장 금리 경로 {code}("
                    + ", ".join(f"{s['from']}~{s['to'] or '끝'} 연 {s['cash_rate'] * 100:g}%" for s in sched) + "). " + common)
            sc = _base(sid, field, desc)
            sc["rate_schedule"] = sched
            out[f"duel/{sid}.json"] = sc
    return out


def scenario_bytes(sc):
    return (json.dumps(sc, ensure_ascii=False, indent=1) + "\n").encode("utf-8")


def generate_scenarios(root):
    base = Path(root) / "scenarios" / "season2"
    n = 0
    for rel, sc in make_scenarios().items():
        validate_scenario(sc)
        p = base / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(scenario_bytes(sc))
        n += 1
    return n


def main(argv=None):
    ap = argparse.ArgumentParser(description=f"여섯 용사의 대결 시즌2(은퇴자) 엔진 {ENGINE_VERSION}, 기획안 B")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--scenario", help="시즌2 시나리오 JSON 경로")
    g.add_argument("--reproduce", help="재현 확인할 결과 폴더")
    g.add_argument("--generate-scenarios", action="store_true", help="scenarios/season2/ 를 다시 쓴다")
    g.add_argument("--all", action="store_true", help="scenarios/season2/ 의 공식 18건 + 대결 162건을 한 번에 실행")
    ap.add_argument("--run-id", help="실행 ID 지정(시험용, 형식 YYYYMMDDTHHMMSSZ)")
    ap.add_argument("--prices-dir", default=None,
                    help="확정 monthly.csv 대신 검증된 가격 CSV 폴더(예: data/local/season2_prices, scripts/season2_prices.py 참고)")
    ap.add_argument("--results-dir", default=None,
                    help="결과 상위 폴더(저장소 기준). 기본: 대결 시나리오는 results/season2/duel, 나머지는 results/season2")
    args = ap.parse_args(argv)
    try:
        if args.generate_scenarios:
            print(f"시나리오 {generate_scenarios(ROOT)}건을 scenarios/season2/ 에 썼다")
            return 0
        if args.reproduce:
            print(f"[재현 확인] {args.reproduce}")
            ok = reproduce(ROOT, args.reproduce)
            print("재현 성공" if ok else "재현 실패")
            return 0 if ok else 1
        run_id = args.run_id or datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        if not bt.RUN_ID_RE.match(run_id):
            raise InputError("--run-id 형식 오류")
        if args.all:
            base = ROOT / "scenarios" / "season2"
            n = 0
            for p in sorted(base.glob("*.json")) + sorted((base / "duel").glob("*.json")):
                raw = p.read_bytes()
                sc = json.loads(raw.decode("utf-8"))
                rd = args.results_dir or ("results/season2/duel" if sc.get("rate_schedule") else "results/season2")
                write_result(ROOT, raw, sc, run_id, results_dir=rd, prices_dir=args.prices_dir)
                n += 1
            print(f"시즌2 {n}건 실행(run_id {run_id})")
            return 0
        raw = Path(args.scenario).read_bytes()
        scenario = json.loads(raw.decode("utf-8"))
        results_dir = args.results_dir or ("results/season2/duel" if scenario.get("rate_schedule") else "results/season2")
        final, summary = write_result(ROOT, raw, scenario, run_id, results_dir=results_dir, prices_dir=args.prices_dir)
        print(f"결과: {final}")
        for s in summary:
            print(f"  {s['rank']:>2}  {s['participant']:<6} {matrix_cell(s)}"
                  + (f"  ({CAUSES[s['bankrupt_cause']]})" if s["bankrupt_cause"] else ""))
        return 0
    except InputError as e:
        print(f"[멈춤] {e}", file=sys.stderr)
        return 1
    except (OSError, ValueError) as e:
        print(f"[오류] {type(e).__name__}: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
