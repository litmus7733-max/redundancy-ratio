"""백테스트 엔진 v1.7 시험(v1.0·v1.2·v1.4·v1.5·v1.6 시험 포함).

- 손계산 시험은 가상 자료 6개월(주가 100, 110, 88, 66, 99, 89.1 / 정크 스프레드 2, 6, 9, 7.5, 3, 3)로 한다.
  v1.0(7명) 기대값은 보고서 reports/2026-11-29_backtest_engine_v1.0.md 의 표와 같다.
  v1.2 이자(9명) 기대값은 reports/2026-12-04_backtest_engine_v1.2_and_us_rates.md 5장의 표와,
  이 파일의 분수(Fraction) 독립 계산(reference_run, 엔진 함수를 부르지 않음)이다.
- 실행(CLI) 시험은 임시 폴더에 가상 데이터 버전과 매니페스트를 만들어 한다. 실제 data/ 에는 쓰지 않는다.
- 기다려전문가의 다중 전장 신호는 서로 다른 날짜와 가격의 가상 확정 데이터로 시험한다.
- 눈치가백단의 목표 RR과 월별 매매는 손계산 값과 비교한다.
- 실제 확정 데이터로 공식 결과의 재현을 읽기 전용으로 확인한다.
- 실제 확정 데이터로 전장별 신호 관측일과 v1.6 대비 결과를 확인한다.
"""

import copy
import csv
import hashlib
import importlib.util
import io
import json
import math
import random
import shutil
import subprocess
import sys
import tempfile
import unittest
from bisect import bisect_left
from fractions import Fraction
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "scripts" / "backtest.py"
SCENARIO = REPO / "scenarios" / "v1.0.json"
SCENARIO_V14 = REPO / "scenarios" / "v1.4.json"
NIKKEI_RUN_ID = "20261205T024704Z"
HSI_RUN_ID = "20261209T000358Z"
KOSPI_RUN_ID = "20261209T093248Z"
GOLD_RUN_ID = "20261209T234849Z"
SP500_RUN_ID = "20261128T050030Z"
WAITER = {
    "short": "기다려전문가", "name": "기다려전문가", "style": "patient",
    "signal": {"type": "sp500_mdd_quadratic", "base_rr": 0.30, "coeff": 3.2, "max_mdd": 0.50,
               "floor_rr": -0.50, "sp500_data_run_id": SP500_RUN_ID},
}


def waiter_with_alignment(alignment):
    return dict(WAITER, signal=dict(WAITER["signal"], sp500_alignment=alignment))


NUNCHI = {
    "short": "눈치가백단", "name": "눈치가백단", "style": "restrained",
    "signal": {"type": "junk_spread", "x_low": 3.0, "rr_at_low": -0.50, "x_high": 9.0, "rr_at_high": 0.30},
}
V17_DESCRIPTION_PHRASES = ("v1.7(11명)", "눈치가백단", "미국 정크 스프레드", "3% 이하", "−50%",
                           "9% 이상", "+30%", "직선 보간", "매수·매도 모두 허용")
OFFICIAL_RESULTS = (
    "backtest_v1.0_20261129T081320Z",
    "backtest_us_r1_20261204T122542Z",
    "backtest_us_r2_20261204T122542Z",
    "backtest_us_r3_20261204T122543Z",
    "backtest_nk225_r1_20261205T081734Z",
    "backtest_nk225_r2_20261205T081735Z",
    "backtest_nk225_r3_20261205T081735Z",
    "backtest_amzn_r1_20261206T032341Z",
    "backtest_amzn_r2_20261206T032341Z",
    "backtest_amzn_r3_20261206T032342Z",
    "backtest_us_r1_20261208T124637Z",
    "backtest_us_r2_20261208T124638Z",
    "backtest_us_r3_20261208T124640Z",
    "backtest_nk225_r1_20261208T124641Z",
    "backtest_nk225_r2_20261208T124643Z",
    "backtest_nk225_r3_20261208T124645Z",
    "backtest_amzn_r1_20261208T124646Z",
    "backtest_amzn_r2_20261208T124648Z",
    "backtest_amzn_r3_20261208T124649Z",
    "backtest_us_r1_20261208T234007Z",
    "backtest_us_r2_20261208T234008Z",
    "backtest_us_r3_20261208T234010Z",
    "backtest_nk225_r1_20261208T234011Z",
    "backtest_nk225_r2_20261208T234012Z",
    "backtest_nk225_r3_20261208T234014Z",
    "backtest_amzn_r1_20261208T234015Z",
    "backtest_amzn_r2_20261208T234016Z",
    "backtest_amzn_r3_20261208T234018Z",
    "backtest_hsi_r1_20261209T001056Z",
    "backtest_hsi_r2_20261209T001058Z",
    "backtest_hsi_r3_20261209T001100Z",
)

spec = importlib.util.spec_from_file_location("backtest", SCRIPT)
bt = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bt)

PRICES = [100.0, 110.0, 88.0, 66.0, 99.0, 89.1]
SPREADS = [2.0, 6.0, 9.0, 7.5, 3.0, 3.0]
DATES = ["2000-01-31", "2000-02-29", "2000-03-31", "2000-04-28", "2000-05-31", "2000-06-30"]


def scenario(**over):
    sc = json.loads(SCENARIO.read_text(encoding="utf-8"))
    sc.update(over)
    return sc


def v14(borrow=0, cash=0, **over):
    """참가자 9명(v1.4) 시나리오에 가상 자료 시험용 금리를 넣는다."""
    sc = json.loads(SCENARIO_V14.read_text(encoding="utf-8"))
    sc.update(borrow_rate=borrow, cash_rate=cash, **over)
    return sc


def months(prices=PRICES, spreads=SPREADS, dates=None):
    dates = dates or [f"{2000 + i // 12}-{i % 12 + 1:02d}-28" for i in range(len(prices))]
    return [{"date": d, "price": p, "spread": s} for d, p, s in zip(dates, prices, spreads)]


def by(records, who):
    return [r for r in records if r["participant"] == who]


# 손계산 기대값: (주식, 현금, 부채, 순자산, 매수, 매도) — 매월 리밸런싱 후
HAND = {
    "성실": [(200, 0, 0, 200, 200, 0), (420, 0, 0, 420, 200, 0), (536, 0, 0, 536, 200, 0),
           (602, 0, 0, 602, 200, 0), (1103, 0, 0, 1103, 200, 0), (1192.7, 0, 0, 1192.7, 200, 0)],
    "용기": [(260, 0, 60, 200, 260, 0), (553.8, 0, 127.8, 426, 267.8, 0),
           (669.812, 0, 154.572, 515.24, 226.772, 0), (712.1231, 0, 164.3361, 547.787, 209.7641, 0),
           (1435.003115, 0, 331.154565, 1103.84855, 366.818465, 0),
           (1508.45271005, 0, 348.10447155, 1160.3482385, 216.94990655, 0)],
    "신중": [(140, 60, 0, 200, 140, 0), (289.8, 124.2, 0, 414, 135.8, 0),
           (389.228, 166.812, 0, 556.04, 157.388, 0), (461.1131, 197.6199, 0, 658.733, 169.1921, 0),
           (762.502685, 326.786865, 0, 1089.28955, 70.833035, 0),
           (849.12749705, 363.91178445, 0, 1213.0392815, 162.87508055, 0)],
    "절제B": [(140, 60, 0, 200, 140, 0), (414, 0, 0, 414, 260, 0), (690.56, 0, 159.36, 531.2, 359.36, 0),
            (642.344, 0, 83.784, 558.56, 124.424, 0), (755.8124, 323.9196, 0, 1079.732, 0, 207.7036),
            (842.905532, 361.245228, 0, 1204.15076, 162.674372, 0)],
    "인내B": [(140, 60, 0, 200, 140, 0), (414, 0, 0, 414, 260, 0), (690.56, 0, 159.36, 531.2, 359.36, 0),
            (642.344, 0, 83.784, 558.56, 124.424, 0), (963.516, 116.216, 0, 1079.732, 0, 0),
            (867.1644, 316.216, 0, 1183.3804, 0, 0)],
    "절제S": [(140, 60, 0, 200, 140, 0), (289.8, 124.2, 0, 414, 135.8, 0),
            (611.644, 0, 55.604, 556.04, 379.804, 0), (784.0677, 0, 180.9387, 603.129, 325.3347, 0),
            (1075.646565, 119.516285, 0, 1195.16285, 0, 100.454985),
            (1390.60604898, 0, 103.00785548, 1287.5981935, 422.52414048, 0)],
    "인내S": [(140, 60, 0, 200, 140, 0), (289.8, 124.2, 0, 414, 135.8, 0),
            (611.644, 0, 55.604, 556.04, 379.804, 0), (784.0677, 0, 180.9387, 603.129, 325.3347, 0),
            (1176.10155, 19.0613, 0, 1195.16285, 0, 0),
            (1379.7569106, 0, 102.2042156, 1277.552695, 321.2655156, 0)],
}
TARGET_B = [0.3, 0.0, -0.3, -0.15, 0.3, 0.3]
TARGET_S = [0.3, 0.3, -0.1, -0.3, 0.1, -0.08]


class TestTargetRR(unittest.TestCase):
    def setUp(self):
        sc = scenario()
        self.p = {p["short"]: p for p in sc["participants"]}

    def test_fixed(self):
        for who, rr in (("성실", 0.0), ("용기", -0.3), ("신중", 0.3)):
            self.assertEqual(bt.target_rr(self.p[who]["signal"], {"spread": 5, "drawdown": -0.1}), rr)

    def test_junk_spread_interpolation_and_bounds(self):
        sig = self.p["절제B"]["signal"]
        cases = [(1.0, 0.3), (2.999, 0.3), (3.0, 0.3), (4.5, 0.15), (6.0, 0.0), (7.5, -0.15),
                 (9.0, -0.3), (9.001, -0.3), (20.0, -0.3), (3.6, 0.24)]
        for s, rr in cases:
            self.assertAlmostEqual(bt.target_rr(sig, {"spread": s, "drawdown": 0}), rr, places=12, msg=s)
        self.assertEqual(bt.target_rr(sig, {"spread": 6.0, "drawdown": 0}), 0.0)  # 정확히 0

    def test_drawdown_interpolation_and_bounds(self):
        sig = self.p["절제S"]["signal"]
        cases = [(0.0, 0.3), (-0.05, 0.2), (-0.15, 0.0), (-0.2, -0.1), (-0.3, -0.3), (-0.31, -0.3), (-0.9, -0.3)]
        for d, rr in cases:
            self.assertAlmostEqual(bt.target_rr(sig, {"spread": 5, "drawdown": d}), rr, places=12, msg=d)

    def test_same_target_for_restrained_and_patient(self):
        for a, b in (("절제B", "인내B"), ("절제S", "인내S")):
            self.assertEqual(self.p[a]["signal"], self.p[b]["signal"])
            self.assertEqual((self.p[a]["style"], self.p[b]["style"]), ("restrained", "patient"))

    def test_peak_tracked_from_first_month(self):
        ms = bt.add_drawdowns(months([100, 90, 120, 60, 130], [5] * 5))
        self.assertEqual([round(m["drawdown"], 12) for m in ms], [0.0, -0.1, 0.0, -0.5, 0.0])

    def test_sp500_quadratic_boundaries_and_intermediate_values(self):
        signal = WAITER["signal"]
        for drawdown, expected in ((0, 0.30), (-0.10, 0.268), (-0.25, 0.10), (-0.375, -0.15),
                                   (-0.49, -0.46832), (-0.50, -0.50), (-0.70, -0.50)):
            with self.subTest(drawdown=drawdown):
                self.assertAlmostEqual(bt.target_rr(signal, {"sp500_drawdown": drawdown}), expected, places=12)
        self.assertEqual(bt.target_rr(dict(signal, floor_rr=-0.25), {"sp500_drawdown": -0.50}), -0.25)

    def test_sp500_quadratic_rejects_invalid_computed_target(self):
        signal = WAITER["signal"]
        cases = (
            (dict(signal, coeff=1e308, base_rr=-1e308, floor_rr=-1e308, max_mdd=2), -1.0),
            (dict(signal, max_mdd=1e200), -1e175),
            (dict(signal, base_rr=1.0), 0.0),
            (signal, float("nan")),
        )
        for sig, drawdown in cases:
            with self.subTest(signal=sig, drawdown=drawdown), self.assertRaises(bt.InputError):
                bt.target_rr(sig, {"sp500_drawdown": drawdown})


class TestNunchi(unittest.TestCase):
    def test_junk_spread_boundaries_and_linear_formula(self):
        signal = NUNCHI["signal"]
        for spread, expected in ((2, -0.50), (3, -0.50), (6, -0.10), (6.75, 0.0), (9, 0.30), (11, 0.30)):
            with self.subTest(spread=spread):
                actual = bt.target_rr(signal, {"spread": spread})
                if 3 < spread < 9:
                    self.assertAlmostEqual(actual, expected, places=15)
                else:
                    self.assertEqual(actual, expected)

        for spread in (3.17, 4.37, 5.91, 7.23, 8.88):
            with self.subTest(spread=spread):
                actual = bt.target_rr(signal, {"spread": spread})
                self.assertAlmostEqual(actual, -0.50 + (40 / 3) * (spread / 100 - 0.03), places=15)

    def test_buys_at_150_percent_and_sells_down_to_70_percent(self):
        sc = v14(participant_rules_version="v1.6", participants=[NUNCHI])
        rows = months(prices=(100, 150, 120), spreads=(3, 9, 3))
        records, _ = bt.run(bt.validate_scenario(sc), rows)

        # 둘째 달에는 주식 450, 부채 100에 소득 200을 더해 순자산이 550이다.
        # 주식을 385로 줄인 뒤 셋째 달에는 주식 308과 현금 165에 소득 200을 더한다.
        fields = ("net_worth_before_income", "net_worth", "stock", "cash", "debt", "buy", "sell")
        expected = ((0, 200, 300, 0, 100, 300, 0),
                    (350, 550, 385, 165, 0, 0, 65),
                    (473, 673, 1009.5, 0, 336.5, 701.5, 0))
        self.assertEqual(len(records), len(expected))
        for record, values, target in zip(records, expected, (-0.50, 0.30, -0.50)):
            with self.subTest(month=record["date"]):
                for field, value in zip(fields, values):
                    self.assertAlmostEqual(record[field], value, places=12, msg=field)
                self.assertEqual(record["target_rr"], target)
                self.assertAlmostEqual(record["actual_rr"], target, places=15)


class TestHandCalculation(unittest.TestCase):
    """가상 6개월, 7명 모두 손계산과 비교."""

    @classmethod
    def setUpClass(cls):
        cls.records, cls.summary = bt.run(scenario(), months(dates=DATES))

    def test_monthly_states_match_hand_calculation(self):
        for who, rows in HAND.items():
            recs = by(self.records, who)
            self.assertEqual(len(recs), 6)
            for m, (rec, exp) in enumerate(zip(recs, rows), start=1):
                got = (rec["stock"], rec["cash"], rec["debt"], rec["net_worth"], rec["buy"], rec["sell"])
                for g, e, col in zip(got, exp, ("주식", "현금", "부채", "순자산", "매수", "매도")):
                    self.assertAlmostEqual(g, e, places=6, msg=f"{who} M{m} {col}")

    def test_targets_and_actual_rr(self):
        for who in ("절제B", "인내B"):
            for rec, t in zip(by(self.records, who), TARGET_B):
                self.assertAlmostEqual(rec["target_rr"], t, places=12)
        for who in ("절제S", "인내S"):
            for rec, t in zip(by(self.records, who), TARGET_S):
                self.assertAlmostEqual(rec["target_rr"], t, places=12)
        # 인내형은 매도가 필요한 달에 실제 RR이 목표와 다르다(손계산값)
        self.assertAlmostEqual(by(self.records, "인내B")[4]["actual_rr"], 116.216 / 1079.732, places=12)
        self.assertAlmostEqual(by(self.records, "인내B")[5]["actual_rr"], 316.216 / 1183.3804, places=12)
        self.assertAlmostEqual(by(self.records, "인내S")[4]["actual_rr"], 19.0613 / 1195.16285, places=12)
        for who in ("성실", "용기", "신중", "절제B", "절제S"):
            for rec in by(self.records, who):
                self.assertAlmostEqual(rec["actual_rr"], rec["target_rr"], places=12)

    def test_first_investment_month(self):
        for rec in self.records[:7]:
            self.assertEqual(rec["date"], DATES[0])
            self.assertEqual(rec["net_worth_before_income"], 0.0)
            self.assertEqual(rec["cum_income"], 200.0)
            self.assertEqual(rec["net_worth"], 200.0)
        # 첫 달 비중은 2월 수익률(+10%)부터 적용: 성실 220, 용기 286−60=226, 신중 154+60=214
        feb = {r["participant"]: r["net_worth_before_income"] for r in self.records[7:14]}
        self.assertAlmostEqual(feb["성실"], 220)
        self.assertAlmostEqual(feb["용기"], 226)
        self.assertAlmostEqual(feb["신중"], 214)

    def test_summary_rank_irr_mdd(self):
        order = [s["participant"] for s in self.summary]
        self.assertEqual(order, ["절제S", "인내S", "신중", "절제B", "성실", "인내B", "용기"])
        self.assertEqual([s["rank"] for s in self.summary], [1, 2, 3, 4, 5, 6, 7])
        s = {x["participant"]: x for x in self.summary}
        self.assertAlmostEqual(s["성실"]["mdd"], 0.4, places=12)
        self.assertAlmostEqual(s["용기"]["mdd"], 0.5005, places=12)
        self.assertAlmostEqual(s["신중"]["mdd"], 0.2905, places=12)
        self.assertAlmostEqual(s["절제S"]["mdd"], 0.3765, places=12)
        self.assertAlmostEqual(s["인내S"]["mdd"], 0.3765, places=12)
        self.assertAlmostEqual(s["절제B"]["mdd"], 0.46, places=12)
        self.assertAlmostEqual(s["인내B"]["mdd"], 0.46, places=12)
        self.assertAlmostEqual(s["용기"]["max_debt"], 348.10447155, places=6)
        self.assertEqual(s["성실"]["max_debt"], 0.0)
        for x in self.summary:
            self.assertEqual(x["cum_income"], 1200.0)
            self.assertEqual(x["status"], "alive")
            self.assertIsNotNone(x["irr_annual"])


class TestRebalanceRules(unittest.TestCase):
    def test_patient_never_sells_income_repays_debt_first(self):
        # 주식 1300, 부채 300, 소득 200, 목표 RR 0% → 절제형은 100 매도, 인내형은 부채 상환
        st = {"stock": 1300.0, "cash": 0.0, "debt": 300.0, "cum_income": 0.0}
        _, r = bt.month_step(st, 1.0, 200.0, 0.0, "restrained", first=False)
        self.assertEqual((r["stock"], r["cash"], r["debt"], r["sell"]), (1200.0, 0.0, 0.0, 100.0))
        _, r = bt.month_step(st, 1.0, 200.0, 0.0, "patient", first=False)
        self.assertEqual((r["stock"], r["cash"], r["debt"], r["sell"], r["buy"]), (1300.0, 0.0, 100.0, 0.0, 0.0))
        self.assertAlmostEqual(r["actual_rr"], -100 / 1200)

    def test_patient_income_beyond_debt_becomes_cash(self):
        st = {"stock": 1000.0, "cash": 0.0, "debt": 50.0, "cum_income": 0.0}
        _, r = bt.month_step(st, 1.0, 200.0, 0.3, "patient", first=False)
        self.assertEqual((r["stock"], r["cash"], r["debt"]), (1000.0, 150.0, 0.0))

    def test_patient_buys_like_restrained_including_borrowing(self):
        st = {"stock": 700.0, "cash": 300.0, "debt": 0.0, "cum_income": 0.0}
        _, a = bt.month_step(st, 1.0, 200.0, -0.3, "restrained", first=False)
        _, b = bt.month_step(st, 1.0, 200.0, -0.3, "patient", first=False)
        self.assertEqual(a, b)
        self.assertAlmostEqual(a["stock"], 1560)
        self.assertAlmostEqual(a["debt"], 360)
        self.assertAlmostEqual(a["buy"], 860)

    def test_patient_rr_can_fall_below_minus_30(self):
        # 목표 −30%로 꽉 찬 상태에서 주가 하락 → 팔지 않으므로 차입 비중 증가
        st = {"stock": 1300.0, "cash": 0.0, "debt": 300.0, "cum_income": 0.0}
        _, r = bt.month_step(st, 0.9, 10.0, -0.3, "patient", first=False)
        self.assertEqual(r["sell"], 0.0)
        self.assertLess(r["actual_rr"], -0.3)

    def test_bankruptcy_at_zero_or_below_before_income(self):
        st = {"stock": 60.0, "cash": 0.0, "debt": 60.0, "cum_income": 200.0}
        new, r = bt.month_step(st, 1.0, 200.0, 0.0, "restrained", first=False)  # 정확히 0
        self.assertIsNone(new)
        self.assertEqual(r["status"], "bankrupt")
        self.assertIsNone(r["target_rr"])
        self.assertIsNone(r["actual_rr"])
        self.assertEqual(r["cum_income"], 200.0)  # 그 달 소득은 넣지 않음
        # 첫 달(초기 자산 0)은 파산 판정하지 않음
        new, r = bt.month_step({"stock": 0.0, "cash": 0.0, "debt": 0.0, "cum_income": 0.0},
                               None, 200.0, 0.0, "restrained", first=True)
        self.assertEqual(r["status"], "alive")


class TestBankruptcy(unittest.TestCase):
    def test_participant_ends_others_continue(self):
        # 2번째 달 −77%: 용기 = 260×0.23 − 60 = −0.2 ≤ 0 → 소득을 넣으면 양수가 되지만 파산
        recs, summ = bt.run(scenario(), months([100, 23, 30, 40], [5] * 4))
        yong = by(recs, "용기")
        self.assertEqual(len(yong), 2)
        self.assertEqual(yong[-1]["status"], "bankrupt")
        self.assertAlmostEqual(yong[-1]["net_worth_before_income"], -0.2, places=9)
        for who in ("성실", "신중", "절제B", "절제S", "인내B", "인내S"):
            self.assertEqual(len(by(recs, who)), 4)
            self.assertTrue(all(r["status"] == "alive" for r in by(recs, who)))
        s = {x["participant"]: x for x in summ}
        self.assertEqual(s["용기"]["status"], "bankrupt")
        self.assertEqual(s["용기"]["bankrupt_date"], yong[-1]["date"])
        self.assertIsNone(s["용기"]["irr_annual"])
        self.assertEqual(s["용기"]["cum_income"], 200.0)
        self.assertEqual(s["용기"]["rank"], 7)
        self.assertEqual(summ[-1]["participant"], "용기")

    def test_rank_bankrupt_below_survivors_later_bankrupt_higher(self):
        rows = [
            {"participant": "A", "status": "bankrupt", "final_net_worth": -5.0, "bankrupt_date": "2008-10-31"},
            {"participant": "B", "status": "alive", "final_net_worth": 10.0, "bankrupt_date": ""},
            {"participant": "C", "status": "bankrupt", "final_net_worth": -1.0, "bankrupt_date": "2002-07-31"},
            {"participant": "D", "status": "alive", "final_net_worth": 1e9, "bankrupt_date": ""},
            {"participant": "E", "status": "bankrupt", "final_net_worth": -9.0, "bankrupt_date": "2008-10-31"},
        ]
        out = bt.rank_participants(rows)
        self.assertEqual([(r["participant"], r["rank"]) for r in out],
                         [("D", 1), ("B", 2), ("A", 3), ("E", 3), ("C", 5)])


class TestMetrics(unittest.TestCase):
    def test_irr_constant_growth(self):
        prices = [100 * 1.01 ** k for k in range(36)]
        recs, summ = bt.run(scenario(), months(prices, [5] * 36))
        s = {x["participant"]: x for x in summ}
        self.assertAlmostEqual(s["성실"]["irr_annual"], 1.01 ** 12 - 1, places=9)
        self.assertAlmostEqual(s["용기"]["irr_annual"], 1.013 ** 12 - 1, places=9)
        self.assertAlmostEqual(s["신중"]["irr_annual"], 1.007 ** 12 - 1, places=9)
        self.assertEqual(s["성실"]["mdd"], 0.0)

    def test_irr_zero_return(self):
        self.assertAlmostEqual(bt.annual_irr(12, 200, 2400), 0.0, places=12)
        self.assertIsNone(bt.annual_irr(1, 200, 200))

    def test_irr_above_100_percent_monthly(self):
        # 리뷰 지적: 월 IRR +200% 사례가 고정 상한 +100% 때문에 빈칸이 됐다 → 상한 확장
        self.assertAlmostEqual(bt.annual_irr(2, 200, 800) / (3.0 ** 12 - 1), 1.0, places=12)
        # 월 IRR 정확히 100%(상한 경계): 200 + 400 = 600
        self.assertAlmostEqual(bt.annual_irr(2, 200, 600) / (2.0 ** 12 - 1), 1.0, places=12)
        # 월 IRR 900%: 200·(1 + 10 + 100) = 22200
        self.assertAlmostEqual(bt.annual_irr(3, 200, 22200) / (10.0 ** 12 - 1), 1.0, places=9)

    def test_irr_none_cases_are_safe(self):
        self.assertIsNone(bt.annual_irr(12, 200, 0))
        self.assertIsNone(bt.annual_irr(12, 200, -5))
        self.assertIsNone(bt.annual_irr(12, 200, 100))          # 월 IRR < −99.9999%
        self.assertIsNone(bt.annual_irr(2, 200, 1e300))         # 월 IRR > IRR_MAX_MONTHLY

    def test_irr_long_paths_when_upper_bound_overflows(self):
        # 2차 리뷰 지적: 상한 평가의 미래가치 합이 실수 범위를 넘으면 유한한 해가 있어도 빈칸이었다
        def flows(n, g):
            return 200 * sum(g ** k for k in range(n))
        # 600개월 월 1% 성장, 월 200 투입 → 이론값 1.01**12 − 1
        self.assertAlmostEqual(bt.annual_irr(600, 200, flows(600, 1.01)), 1.01 ** 12 - 1, places=12)
        # 1100개월 월 1%: fv(1.0) 자체가 실수 범위를 넘는다(2**1099)
        with self.assertRaises(OverflowError):
            2.0 ** 1099
        self.assertAlmostEqual(bt.annual_irr(1100, 200, flows(1100, 1.01)) / (1.01 ** 12 - 1), 1.0, places=9)
        # 600개월 월 210%: 상한이 1 → 2 → 4 로 넓어지며 fv(4) 가 실수 범위를 넘는다
        self.assertAlmostEqual(bt.annual_irr(600, 200, flows(600, 3.1)) / (3.1 ** 12 - 1), 1.0, places=9)
        # 예전에 빈칸이던 사례(600개월, 최종 1e300)도 해를 찾고, 그 해가 현금흐름을 맞춘다
        annual = bt.annual_irr(600, 200, 1e300)
        self.assertIsNotNone(annual)
        g = (1.0 + annual) ** (1 / 12)
        self.assertAlmostEqual(flows(600, g) / 1e300, 1.0, places=6)

    def test_irr_upper_bound_never_exceeds_max(self):
        # 2차 리뷰 지적: 상한을 2배씩 늘리다 IRR_MAX_MONTHLY(1e6)를 넘는 해를 반환했다
        self.assertEqual(bt.IRR_MAX_MONTHLY, 1e6)
        r = 1.04e6                                               # 2**20 > r > 1e6
        self.assertIsNone(bt.annual_irr(2, 200, 200 * (1 + (1 + r))))
        r = 8e5                                                  # 상한 안쪽(2**19 < r < 1e6)은 정상 계산
        self.assertAlmostEqual(bt.annual_irr(2, 200, 200 * (1 + (1 + r))) / ((1 + r) ** 12 - 1), 1.0, places=9)
        r = 1e6                                                  # 상한과 같은 해는 경계값 그대로 찾는다
        self.assertAlmostEqual(bt.annual_irr(2, 200, 200 * (1 + (1 + r))) / ((1 + r) ** 12 - 1), 1.0, places=9)

    def test_irr_unchanged_when_monthly_irr_at_most_100_percent(self):
        # fv(1.0) ≤ 0 이면 v1.0 구현(고정 구간 [−0.999999, 1.0])과 비트 단위로 같다
        def irr_v10(n, income, final):
            def fv(r):
                return final - income * sum((1.0 + r) ** k for k in range(n))
            lo, hi = -0.999999, 1.0
            if fv(lo) < 0 or fv(hi) > 0:
                return None
            for _ in range(200):
                mid = (lo + hi) / 2
                if fv(mid) > 0:
                    lo = mid
                else:
                    hi = mid
            return (1.0 + (lo + hi) / 2) ** 12 - 1.0

        rng = random.Random(3)
        same = wider = 0
        for _ in range(300):
            n = rng.randint(2, 400)
            final = 200 * n * rng.uniform(0.01, 30)
            old, new = irr_v10(n, 200.0, final), bt.annual_irr(n, 200.0, final)
            with self.subTest(n=n, final=final):
                if old is not None:
                    self.assertEqual(new, old)                       # 비트 단위 동일
                    same += 1
                elif final >= 200 * n * 0.5:                         # v1.0 빈칸 = 월 IRR > 100%
                    self.assertGreater(new, 2.0 ** 12 - 1)
                    wider += 1
        self.assertGreater(same, 200)
        self.assertGreater(wider, 0)

    def test_mdd_removes_income_effect(self):
        # 성실의 순자산은 200 → 1192.7 로 매달 늘지만, 수익률 기준 최대낙폭은 주가와 같은 40%
        recs, summ = bt.run(scenario(), months(dates=DATES))
        nws = [r["net_worth"] for r in by(recs, "성실")]
        self.assertEqual(nws, sorted(nws))
        self.assertAlmostEqual({x["participant"]: x for x in summ}["성실"]["mdd"], 0.4, places=12)


class TestNonFiniteGuards(unittest.TestCase):
    """2차 리뷰 지적: 유한한 입력에서도 inf·nan 이 결과에 남던 경계 사례를 InputError 로 막는다."""

    def test_clamped_linear_extreme_finite_signal(self):
        # (x − x_low)·(x_high − x_low) 가 모두 실수 범위를 넘어 t = inf/inf = nan
        with self.assertRaisesRegex(bt.InputError, "목표 RR 계산 중 유한하지 않은 값 발생"):
            bt.clamped_linear(1e308, -1e308, -0.3, 1.5e308, 0.3)
        with self.assertRaisesRegex(bt.InputError, "목표 RR 계산 중 유한하지 않은 값 발생"):
            bt.clamped_linear(1.6e308, -0.9e308, 0.3, 1.7e308, -0.3)
        # 보통 범위는 그대로
        self.assertEqual(bt.clamped_linear(6.0, 3.0, 0.3, 9.0, -0.3), 0.3 * 0.5 + -0.3 * 0.5)

    def test_engine_stops_on_extreme_signal(self):
        sc = scenario()
        for p in sc["participants"]:
            if p["short"] == "인내B":
                p["signal"] = dict(p["signal"], x_low=-1e308, x_high=1.5e308)
        bt.validate_scenario(sc)                                 # 각 값은 유한하므로 검증은 통과
        with self.assertRaises(bt.InputError):
            bt.run(sc, months(PRICES, [1e308] * len(PRICES)))

    def test_max_drawdown_bankrupt_month_overflow(self):
        # 전월 순자산이 극히 작고 파산 달 순자산이 크게 음수 → 월 수익률 −inf
        recs = [
            {"status": "alive", "net_worth_before_income": 0.0, "net_worth": 1e-300},
            {"status": "bankrupt", "net_worth_before_income": -1e10, "net_worth": -1e10},
        ]
        with self.assertRaisesRegex(bt.InputError, "최대낙폭 계산 중 유한하지 않은 값 발생"):
            bt.max_drawdown(recs)
        # 보통 파산(유한한 수익률)은 100% 이상의 유한한 값
        recs[0]["net_worth"] = 100.0
        recs[1]["net_worth_before_income"] = -50.0
        self.assertAlmostEqual(bt.max_drawdown(recs), 1.5, places=12)

    def test_fmt_rejects_non_finite(self):
        for val in (math.inf, -math.inf, math.nan):
            with self.subTest(val=val), self.assertRaisesRegex(bt.InputError, "출력할 수치가 유한하지 않음"):
                bt.fmt(val)
        self.assertEqual(bt.fmt(None), "")
        self.assertEqual(bt.fmt(-0.0), "0.0")
        self.assertEqual(bt.fmt(0.1), "0.1")


class TestNoLookahead(unittest.TestCase):
    def test_truncation_and_future_changes_do_not_change_past(self):
        rng = random.Random(7)
        n = 60
        prices = [100.0]
        for _ in range(n - 1):
            prices.append(prices[-1] * (1 + rng.uniform(-0.15, 0.12)))
        spreads = [rng.uniform(2, 11) for _ in range(n)]
        full, _ = bt.run(scenario(), months(prices, spreads))
        for k in (1, 2, 17, 40):
            part, _ = bt.run(scenario(), months(prices[:k], spreads[:k]))
            self.assertEqual(part, [r for r in full if r["date"] <= months(prices, spreads)[k - 1]["date"]])
            # 미래 자료를 바꿔도 k개월까지의 기록은 같다
            p2 = prices[:k] + [x * 3 for x in prices[k:]]
            s2 = spreads[:k] + [20.0] * (n - k)
            changed, _ = bt.run(scenario(), months(p2, s2))
            self.assertEqual(changed[:len(part)], part)


class InvariantMixin:
    def check(self, records, income=200.0):
        prev = {}
        for r in records:
            who = r["participant"]
            self.assertTrue(r["cash"] >= 0 and r["debt"] >= 0)
            self.assertFalse(r["cash"] > 0 and r["debt"] > 0, "현금과 부채 동시 보유")
            if r["status"] == "alive":
                tol = 1e-9 * max(1.0, abs(r["net_worth"]))
                self.assertAlmostEqual(r["stock"] + r["cash"] - r["debt"], r["net_worth"], delta=tol)
                self.assertAlmostEqual(r["net_worth"], r["net_worth_before_income"] + income, delta=tol)
                self.assertFalse(r["buy"] > 0 and r["sell"] > 0)
                self.assertGreater(r["net_worth_before_income"] if who in prev else 1, 0)
            if who in prev:
                self.assertNotEqual(prev[who]["status"], "bankrupt", "파산 뒤 기록 있음")
            prev[who] = r
        return prev


class TestAccountingInvariants(InvariantMixin, unittest.TestCase):
    def test_random_paths(self):
        rng = random.Random(11)
        sc = scenario()
        styles = {p["short"]: p["style"] for p in sc["participants"]}
        bankrupt_seen = 0
        for trial in range(40):
            n = rng.randint(2, 120)
            prices = [rng.uniform(50, 150)]
            for _ in range(n - 1):
                shock = rng.choice([rng.uniform(-0.2, 0.15)] * 9 + [rng.uniform(-0.85, -0.5)])
                prices.append(prices[-1] * (1 + shock))
            spreads = [rng.uniform(1, 15) for _ in range(n)]
            recs, summ = bt.run(sc, months(prices, spreads))
            self.check(recs)
            for r in recs:
                if styles[r["participant"]] == "patient":
                    self.assertEqual(r["sell"], 0.0)
            bankrupt_seen += sum(1 for s in summ if s["status"] == "bankrupt")
            alive = [s for s in summ if s["status"] == "alive"]
            dead = [s for s in summ if s["status"] == "bankrupt"]
            if alive and dead:
                self.assertLess(max(s["rank"] for s in alive), min(s["rank"] for s in dead))
        self.assertGreater(bankrupt_seen, 0, "무작위 시험에서 파산 사례가 생기지 않음")

    def test_patient_stock_never_decreases_except_by_returns(self):
        rng = random.Random(5)
        prices = [100.0]
        for _ in range(80):
            prices.append(prices[-1] * (1 + rng.uniform(-0.12, 0.12)))
        spreads = [rng.uniform(1, 12) for _ in prices]
        recs, _ = bt.run(scenario(), months(prices, spreads))
        for who in ("인내B", "인내S"):
            rs = by(recs, who)
            for i in range(1, len(rs)):
                after_return = rs[i - 1]["stock"] * prices[i] / prices[i - 1]
                self.assertGreaterEqual(rs[i]["stock"], after_return * (1 - 1e-12))


class TestScenarioValidation(unittest.TestCase):
    def test_v1_scenario_is_valid(self):
        sc = bt.load_scenario(SCENARIO)
        self.assertEqual([p["short"] for p in sc["participants"]],
                         ["성실", "용기", "신중", "절제B", "절제S", "인내B", "인내S"])
        self.assertEqual(sc["data_run_id"], "20261128T050030Z")

    def test_unsupported_conditions_rejected(self):
        bad_rates = [(key, val) for key in ("borrow_rate", "cash_rate")
                     for val in (-0.01, -1e-9, float("nan"), float("inf"), float("-inf"), True, False,
                                 "0.05", None)]
        for key, val in bad_rates + [("transaction_cost", 0.001), ("tax", 0.1), ("initial_assets", 100),
                                     ("monthly_income", 0), ("start_month", "1997-13")]:
            with self.subTest(key=key, val=val), self.assertRaises(bt.InputError):
                bt.validate_scenario(scenario(**{key: val}))
        sc = scenario()
        sc["participants"][1]["short"] = "성실"
        with self.assertRaises(bt.InputError):
            bt.validate_scenario(sc)

    def test_unsupported_asset_lists_supported_assets(self):
        for asset in ("NASDAQ", None, ["NIKKEI225"]):
            with self.subTest(asset=asset), self.assertRaisesRegex(bt.InputError, r"SP500TR.*NIKKEI225"):
                bt.validate_scenario(scenario(asset=asset))

    def test_zero_and_positive_rates_accepted(self):
        for key in ("borrow_rate", "cash_rate"):
            for val in (0, 0.0, 0.01, 0.05, 0.1, 1, 2.5):
                with self.subTest(key=key, val=val):
                    bt.validate_scenario(scenario(**{key: val}))

    def test_finite_number_rejects_types_and_overflowing_int(self):
        # 리뷰(2026-12-04) 지적: 실수 범위를 넘는 정수 금리가 OverflowError 를 냈다
        for val in (10 ** 400, -10 ** 400, True, None, "1", [0.1], {"r": 0.1}, float("nan"), float("inf")):
            with self.subTest(val=val), self.assertRaises(bt.InputError):
                bt._finite_number(val, "x")
        self.assertEqual(bt._finite_number(3, "x"), 3.0)
        self.assertIsInstance(bt._finite_number(3, "x"), float)
        for key in ("borrow_rate", "cash_rate", "monthly_income"):
            with self.subTest(key=key), self.assertRaises(bt.InputError):
                bt.validate_scenario(scenario(**{key: 10 ** 400}))

    def test_malformed_structure_raises_input_error(self):
        # 리뷰 지적: 잘못된 JSON 구조가 TypeError·AttributeError 를 냈다 → 모두 InputError
        bad = [("start_month", None), ("start_month", 199701), ("start_month", ["1997-01"]),
               ("start_month", "1997-1"), ("end_month", 202610), ("end_month", "2026-13"),
               ("end_month", "1996-12"), ("participants", {}), ("participants", [])]
        for key, val in bad:
            with self.subTest(key=key, val=val), self.assertRaises(bt.InputError):
                bt.validate_scenario(scenario(**{key: val}))
        base = scenario()["participants"]
        for broken in ("성실", 3, None, ["short"]):
            with self.subTest(participant=broken), self.assertRaises(bt.InputError):
                bt.validate_scenario(scenario(participants=[broken] + base[1:]))
        for field, val in (("signal", ["fixed", 0]), ("signal", None), ("signal", "fixed"),
                           ("short", ["성실"]), ("short", 7), ("style", ["patient"])):
            p = dict(base[0], **{field: val})
            with self.subTest(field=field, val=val), self.assertRaises(bt.InputError):
                bt.validate_scenario(scenario(participants=[p] + base[1:]))
        p = {k: v for k, v in base[0].items() if k != "signal"}
        with self.assertRaises(bt.InputError):
            bt.validate_scenario(scenario(participants=[p] + base[1:]))
        # end_month 를 null 로 두거나 생략하면 정상
        bt.validate_scenario(scenario(end_month=None))
        bt.validate_scenario(scenario(end_month="2026-10"))

    def test_string_fields_must_be_strings(self):
        # 2차 리뷰 지적: name 에 비어 있지 않은 배열을 넣어도 검증을 통과했다
        base = scenario()["participants"]
        for val in (["bad"], {"n": 1}, 7, True, "", None):
            p = dict(base[0], name=val)
            with self.subTest(name=val), self.assertRaises(bt.InputError):
                bt.validate_scenario(scenario(participants=[p] + base[1:]))
        p = {k: v for k, v in base[0].items() if k != "name"}
        with self.assertRaises(bt.InputError):
            bt.validate_scenario(scenario(participants=[p] + base[1:]))
        for key in ("scenario_id", "participant_rules_version", "data_run_id", "asset"):
            for val in (["v1.0"], ["20261128T050030Z"], 1.0, None, {"a": 1}):
                with self.subTest(key=key, val=val), self.assertRaises(bt.InputError):
                    bt.validate_scenario(scenario(**{key: val}))

    def test_sp500_signal_schema(self):
        valid_signal = waiter_with_alignment("same_session")["signal"]
        bad_values = [
            ("coeff", -0.01), ("max_mdd", 0), ("max_mdd", -0.1),
            ("base_rr", 1.0), ("floor_rr", 1.0), ("floor_rr", 0.31),
            ("sp500_data_run_id", None), ("sp500_data_run_id", 20261128),
            ("sp500_data_run_id", "20261128T05003Z"), ("sp500_data_run_id", SP500_RUN_ID + "\n"),
            ("sp500_start_month", None), ("sp500_start_month", 199701),
            ("sp500_start_month", "1997-1"), ("sp500_start_month", "1997-13"),
        ]
        bad_values += [(key, value) for key in ("base_rr", "coeff", "max_mdd", "floor_rr")
                       for value in (None, True, "0.5", float("nan"), float("inf"), 10 ** 400)]
        for key, value in bad_values:
            with self.subTest(key=key, value=value), self.assertRaisesRegex(bt.InputError, key):
                bt.validate_scenario(v14(participants=[dict(WAITER, signal=dict(valid_signal, **{key: value}))]))
        for key in ("base_rr", "coeff", "max_mdd", "floor_rr", "sp500_data_run_id"):
            with self.subTest(missing=key), self.assertRaisesRegex(bt.InputError, key):
                signal = {k: v for k, v in valid_signal.items() if k != key}
                bt.validate_scenario(v14(participants=[dict(WAITER, signal=signal)]))
        bt.validate_scenario(v14(participants=[dict(WAITER, signal=dict(valid_signal, coeff=0, floor_rr=0.30))]))

    def test_sp500_signal_participants_must_share_one_source(self):
        for source, valid in (({"sp500_start_month": "1997-01"}, True),
                              ({"sp500_start_month": "1997-02"}, False),
                              ({"sp500_data_run_id": "20261128T031147Z"}, False),
                              ({"sp500_alignment": "same_session"}, False)):
            second = dict(WAITER, short="둘째", signal=dict(WAITER["signal"], **source))
            sc = v14(participant_rules_version="v1.6", participants=[WAITER, second])
            with self.subTest(source=source):
                if valid:
                    bt.validate_scenario(sc, for_reproduce=True)
                else:
                    with self.assertRaisesRegex(bt.InputError, "신호 참가자들의 .* 다름"):
                        bt.validate_scenario(sc, for_reproduce=True)

    def test_sp500_alignment_must_match_battlefield(self):
        for asset, alignment in (("SP500TR", "same_session"), ("AMZN", "same_session"),
                                 ("NIKKEI225", "prior_nyse_close"), ("HSI", "prior_nyse_close"),
                                 ("KOSPI", "prior_nyse_close"), ("GOLD", "prior_nyse_close")):
            wrong = "prior_nyse_close" if alignment == "same_session" else "same_session"
            for invalid in (wrong, "unknown", [], None):
                with self.subTest(asset=asset, invalid=invalid), self.assertRaisesRegex(bt.InputError, "sp500_alignment"):
                    bt.validate_scenario(v14(asset=asset, participant_rules_version="v1.7",
                                             participants=[waiter_with_alignment(invalid)]))
            bt.validate_scenario(v14(asset=asset, participant_rules_version="v1.7",
                                     participants=[waiter_with_alignment(alignment)]))

    def test_missing_sp500_alignment_is_only_allowed_for_legacy_reproduction(self):
        for version in ("v1.5", "v1.6", "v1.7", "v1.10", "v2.0"):
            sc = v14(participant_rules_version=version, participants=[WAITER])
            with self.subTest(version=version), self.assertRaisesRegex(bt.InputError, "sp500_alignment"):
                bt.validate_scenario(sc)
            if version in ("v1.5", "v1.6"):
                bt.validate_scenario(sc, for_reproduce=True)
            else:
                with self.subTest(version=version), self.assertRaisesRegex(bt.InputError, "sp500_alignment"):
                    bt.validate_scenario(sc, for_reproduce=True)


class CliEnv:
    """가상 데이터 버전과 매니페스트를 가진 임시 저장소."""

    RUN = "20000101T000000Z"

    def __init__(self, prices=PRICES, spreads=SPREADS, dates=DATES, base=None):
        self.dir = Path(tempfile.mkdtemp(prefix="rr_bt_test_"))
        (self.dir / "scripts").mkdir()
        shutil.copy2(SCRIPT, self.dir / "scripts" / "backtest.py")
        (self.dir / "results").mkdir()
        sc = dict(base or scenario(), data_run_id=self.RUN, start_month=dates[0][:7], scenario_id="test")
        self.monthly_rel, self.monthly, self.manifest = self.write_monthly(sc["asset"], self.RUN, dates, prices, spreads)
        self.scenario = self.dir / "scenario_test.json"
        self.scenario.write_text(json.dumps(sc, ensure_ascii=False))

    def write_monthly(self, asset, run_id, dates, prices, spreads):
        config = bt.ASSETS[asset]
        monthly_rel = config["monthly_rel"].format(run_id=run_id)
        monthly = self.dir / monthly_rel
        monthly.parent.mkdir(parents=True, exist_ok=True)
        price_col = config["price_col"]
        body = f"date,{price_col},junk_spread\n" + "".join(
            f"{d},{p:.2f},{s:.2f}\n" for d, p, s in zip(dates, prices, spreads))
        monthly.write_text(body)
        man = {"run_id": run_id, "outputs": {monthly_rel: {"sha256": hashlib.sha256(body.encode()).hexdigest()}}}
        manifest = self.dir / config["manifest_rel"].format(run_id=run_id)
        manifest.parent.mkdir(parents=True, exist_ok=True)
        manifest.write_text(json.dumps(man))
        return monthly_rel, monthly, manifest

    def write_sp500_daily(self, rows):
        config = bt.ASSETS["SP500TR"]
        rel = config["daily_rel"].format(run_id=SP500_RUN_ID)
        path = self.dir / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        body = "date,sp500tr\n" + "".join(f"{d},{p}\n" for d, p in rows)
        path.write_text(body, encoding="utf-8")
        manifest = self.dir / config["manifest_rel"].format(run_id=SP500_RUN_ID)
        manifest.parent.mkdir(parents=True, exist_ok=True)
        man = json.loads(manifest.read_text()) if manifest.is_file() else {"run_id": SP500_RUN_ID, "outputs": {}}
        man["outputs"][rel] = hashlib.sha256(body.encode()).hexdigest()
        manifest.write_text(json.dumps(man))
        return rel, path, manifest

    def run(self, *args, cwd=None):
        return subprocess.run([sys.executable, "-B", str(self.dir / "scripts" / "backtest.py"), *args],
                              cwd=self.dir if cwd is None else cwd, capture_output=True, text=True)

    def close(self):
        shutil.rmtree(self.dir, ignore_errors=True)


class TestCli(unittest.TestCase):
    def setUp(self):
        self.env = CliEnv()

    def tearDown(self):
        self.env.close()

    def test_run_twice_same_outputs_and_reproduce(self):
        a = self.env.run("--scenario", str(self.env.scenario), "--run-id", "20261129T000001Z")
        b = self.env.run("--scenario", str(self.env.scenario), "--run-id", "20261129T000002Z")
        self.assertEqual((a.returncode, b.returncode), (0, 0), a.stderr + b.stderr)
        da = self.env.dir / "results" / "backtest_test_20261129T000001Z"
        db = self.env.dir / "results" / "backtest_test_20261129T000002Z"
        for name in ("monthly_records.csv", "summary.csv", "scenario.json"):
            self.assertEqual((da / name).read_bytes(), (db / name).read_bytes(), name)
        ra, rb = (json.loads((d / "run.json").read_text()) for d in (da, db))
        self.assertEqual(ra["outputs"], rb["outputs"])
        self.assertEqual(ra["input"]["months"], 6)
        r = self.env.run("--reproduce", str(da))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("재현 성공", r.stdout)
        # 손계산 결과와 CSV 값 일치(인내S 6월 순자산)
        rows = list(csv.DictReader(io.StringIO((da / "monthly_records.csv").read_text())))
        self.assertEqual(len(rows), 42)
        last = [x for x in rows if x["participant"] == "인내S"][-1]
        self.assertAlmostEqual(float(last["net_worth"]), 1277.552695, places=6)
        self.assertEqual(list(rows[0].keys()), bt.RECORD_COLUMNS)
        # 결과 파일에는 지수·스프레드 열이 없다
        for name in ("monthly_records.csv", "summary.csv"):
            header = (da / name).read_text().splitlines()[0]
            self.assertNotIn("sp500tr", header)
            self.assertNotIn("spread", header)

    def test_no_overwrite(self):
        args = ("--scenario", str(self.env.scenario), "--run-id", "20261129T000001Z")
        self.assertEqual(self.env.run(*args).returncode, 0)
        out = self.env.dir / "results" / "backtest_test_20261129T000001Z" / "summary.csv"
        before = out.read_bytes()
        r = self.env.run(*args)
        self.assertEqual(r.returncode, 1)
        self.assertIn("덮어쓰지 않음", r.stderr)
        self.assertEqual(out.read_bytes(), before)

    def test_input_hash_mismatch_stops(self):
        p = self.env.monthly
        p.write_text(p.read_text().replace("110.00", "111.00"))
        r = self.env.run("--scenario", str(self.env.scenario), "--run-id", "20261129T000001Z")
        self.assertEqual(r.returncode, 1)
        self.assertIn("SHA-256", r.stderr)
        self.assertEqual([x.name for x in (self.env.dir / "results").iterdir()], [])

    def test_reproduce_detects_tampered_result(self):
        self.env.run("--scenario", str(self.env.scenario), "--run-id", "20261129T000001Z")
        d = self.env.dir / "results" / "backtest_test_20261129T000001Z"
        p = d / "summary.csv"
        p.write_text(p.read_text().replace("절제S", "XX", 1))
        r = self.env.run("--reproduce", str(d))
        self.assertEqual(r.returncode, 1)
        self.assertIn("재현 실패", r.stdout)

    def test_reproduce_checks_recorded_input_hash(self):
        # 리뷰 지적: 출력이 같으면 원래 입력 해시가 달라도 재현 성공이었다 → run.json 의 입력 해시도 대조
        self.env.run("--scenario", str(self.env.scenario), "--run-id", "20261129T000001Z")
        d = self.env.dir / "results" / "backtest_test_20261129T000001Z"
        r = self.env.run("--reproduce", str(d))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("monthly.csv: 기록과 일치", r.stdout)
        original = (d / "run.json").read_text(encoding="utf-8")
        info = json.loads(original)
        for change in ("0" * 64, None, "drop"):
            with self.subTest(change=change):
                bad = copy.deepcopy(info)
                if change == "drop":
                    del bad["input"]
                else:
                    bad["input"]["data_sha256"] = change
                (d / "run.json").write_text(json.dumps(bad, ensure_ascii=False))
                r = self.env.run("--reproduce", str(d))
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertIn("monthly.csv: 기록과 불일치", r.stdout)
                self.assertIn("재현 실패", r.stdout)
        (d / "run.json").write_text(original, encoding="utf-8")

    def test_unsupported_scenario_stops(self):
        original = json.loads(self.env.scenario.read_text())
        for key, val in (("transaction_cost", 0.001), ("borrow_rate", -0.01), ("cash_rate", -0.01)):
            with self.subTest(key=key):
                self.env.scenario.write_text(json.dumps(dict(original, **{key: val})))
                r = self.env.run("--scenario", str(self.env.scenario), "--run-id", "20261129T000001Z")
                self.assertEqual(r.returncode, 1)
                self.assertIn(key, r.stderr)
                self.assertEqual(list((self.env.dir / "results").iterdir()), [])


@unittest.skipUnless((REPO / "data" / "manifests" / "20261128T050030Z.json").is_file()
                     and (REPO / "data" / "processed" / "versions" / "20261128T050030Z" / "monthly.csv").is_file(),
                     "확정 데이터가 이 컴퓨터에 없음")
class TestFixedRealData(InvariantMixin, unittest.TestCase):
    """확정 데이터(읽기 전용)로 입력 확인·불변식·미래 자료 차단만 확인한다. 결과 값은 출력하지 않는다."""

    def test_real_data(self):
        sc = bt.load_scenario(SCENARIO)
        rows, sha, rel = bt.load_monthly(REPO, sc["data_run_id"])
        man = json.loads((REPO / "data" / "manifests" / "20261128T050030Z.json").read_text())
        self.assertEqual(sha, man["outputs"][rel]["sha256"])
        ms = bt.select_period(rows, sc["start_month"], sc.get("end_month"))
        self.assertEqual((len(ms), ms[0]["date"], ms[-1]["date"]), (358, "1997-01-31", "2026-10-30"))
        recs, summ = bt.run(sc, ms)
        self.check(recs)
        part, _ = bt.run(sc, ms[:200])
        self.assertEqual(part, [r for r in recs if r["date"] <= ms[199]["date"]])
        self.assertEqual(len(summ), 7)


# ================================================================ v1.4: 참가자 9명, 이자. 모두 가상 자료

NINE = ["성실", "용기", "신중", "절제JS", "절제MDD", "인내JS", "인내MDD", "유연JS", "유연MDD"]
RENAMED_V10_PARTICIPANTS = {"절제B": "절제JS", "절제S": "절제MDD", "인내B": "인내JS", "인내S": "인내MDD"}
# (차입 연이율, 저축 연이율). 문자열은 분수 계산에 그대로, 엔진에는 float 로 넣는다.
RATE_CASES = [("0", "0"), ("0.01", "0.01"), ("0.05", "0.05"), ("0.10", "0.10"), ("0.10", "0.01"), ("0.01", "0.10")]


def random_prices(rng, n, crash=False):
    prices = [rng.uniform(50, 150)]
    for _ in range(n - 1):
        shock = rng.uniform(-0.2, 0.15)
        if crash and rng.random() < 0.1:
            shock = rng.uniform(-0.85, -0.5)
        prices.append(prices[-1] * (1 + shock))
    return prices


def reference_run(sc, prices, spreads, borrow, cash_rate, income=200):
    """엔진 함수를 쓰지 않는 분수(Fraction) 독립 계산. 반환: {참가자: [월별 dict]}"""
    prices = [Fraction(str(p)) for p in prices]
    spreads = [Fraction(str(s)) for s in spreads]
    cash_factor = 1 + Fraction(cash_rate) / 12
    debt_factor = 1 + Fraction(borrow) / 12
    drawdowns = [p / max(prices[:i + 1]) - 1 for i, p in enumerate(prices)]
    out = {}
    for p in sc["participants"]:
        sig = p["signal"]
        stock = cash = debt = cum = Fraction(0)
        rows = out[p["short"]] = []
        for i, price in enumerate(prices):
            if sig["type"] == "fixed":
                target = Fraction(str(sig["rr"]))
            else:
                x = spreads[i] if sig["type"] == "junk_spread" else drawdowns[i]
                x0, y0, x1, y1 = (Fraction(str(sig[k])) for k in ("x_low", "rr_at_low", "x_high", "rr_at_high"))
                target = y0 + (y1 - y0) * (min(max(x, x0), x1) - x0) / (x1 - x0)
            if i > 0:
                stock *= price / prices[i - 1]
                cash *= cash_factor
                debt *= debt_factor
            before = stock + cash - debt
            if i > 0 and before <= 0:
                rows.append({"status": "bankrupt", "net_worth_before_income": before, "stock": stock,
                             "cash": cash, "debt": debt, "net_worth": before, "cum_income": cum,
                             "target_rr": None, "actual_rr": None, "buy": 0, "sell": 0})
                break
            nw = before + income
            cum += income
            new = nw * (1 - target)
            if p["style"] == "patient":
                new = max(stock, new)
            buy, sell = max(new - stock, 0), max(stock - new, 0)
            stock, cash, debt = new, max(nw - new, 0), max(new - nw, 0)
            rows.append({"status": "alive", "net_worth_before_income": before, "stock": stock,
                         "cash": cash, "debt": debt, "net_worth": nw, "cum_income": cum,
                         "target_rr": target, "actual_rr": (cash - debt) / nw, "buy": buy, "sell": sell})
    return out


class TestV14ParticipantRules(unittest.TestCase):
    def setUp(self):
        self.p = {p["short"]: p for p in v14()["participants"]}

    def test_styles(self):
        self.assertEqual(list(self.p), NINE)
        for who in ("성실", "용기", "인내JS", "인내MDD"):
            self.assertEqual(self.p[who]["style"], "patient", who)
        for who in ("신중", "절제JS", "절제MDD", "유연JS", "유연MDD"):
            self.assertEqual(self.p[who]["style"], "restrained", who)
        self.assertEqual(self.p["성실"]["signal"], {"type": "fixed", "rr": 0.0})
        self.assertEqual(self.p["용기"]["signal"], {"type": "fixed", "rr": -0.3})

    def test_trend_followers_are_exact_opposite_of_restrained(self):
        cases = [{"spread": k / 8, "drawdown": 0.0} for k in range(0, 161)]
        cases += [{"spread": 5.0, "drawdown": -k / 200} for k in range(0, 121)]
        for a, b, kind in (("유연JS", "절제JS", "junk_spread"), ("유연MDD", "절제MDD", "drawdown")):
            self.assertEqual((self.p[a]["signal"]["type"], self.p[b]["signal"]["type"]), (kind, kind))
            for m in cases:
                self.assertEqual(bt.target_rr(self.p[a]["signal"], m), -bt.target_rr(self.p[b]["signal"], m),
                                 msg=f"{a} {m}")
        self.assertEqual(bt.target_rr(self.p["유연JS"]["signal"], {"spread": 3.0}), -0.3)
        self.assertEqual(bt.target_rr(self.p["유연JS"]["signal"], {"spread": 9.0}), 0.3)
        self.assertEqual(bt.target_rr(self.p["유연MDD"]["signal"], {"drawdown": 0.0}), -0.3)
        self.assertEqual(bt.target_rr(self.p["유연MDD"]["signal"], {"drawdown": -0.3}), 0.3)

    def test_trend_followers_may_sell(self):
        for b, c in ((0.0, 0.0), (0.05, 0.05)):
            # 유연JS: 스프레드 2 → 9 이면 목표 −30% → +30%, 유연MDD: 하락률 0 → −40% 이면 목표 −30% → +30%
            recs, _ = bt.run(v14(b, c), months([100, 100, 100, 60], [2, 2, 2, 9]))
            for who in ("유연JS", "유연MDD"):
                last = by(recs, who)[-1]
                self.assertGreater(last["sell"], 0.0, who)
                self.assertAlmostEqual(last["target_rr"], 0.3, places=12)
                self.assertAlmostEqual(last["actual_rr"], 0.3, places=12)

    def test_leverage_participant_never_sells_in_crash(self):
        data = months([100] * 24 + [60], [5] * 25)
        for b in (0.0, 0.01, 0.05, 0.10):
            with self.subTest(borrow=b):
                new = by(bt.run(v14(b, b), data)[0], "용기")
                old = by(bt.run(scenario(borrow_rate=b, cash_rate=b), data)[0], "용기")
                self.assertTrue(all(r["sell"] == 0.0 for r in new))
                self.assertLess(new[-1]["actual_rr"], -0.3)
                self.assertEqual(new[-1]["target_rr"], -0.3)
                # v1.0(절제형)은 같은 달에 팔아 −30%를 지킨다
                self.assertGreater(old[-1]["sell"], 0.0)
                self.assertAlmostEqual(old[-1]["actual_rr"], -0.3, places=12)

    def test_steady_participant_never_sells_and_equals_v10(self):
        rng = random.Random(23)
        for trial in range(10):
            n = rng.randint(2, 80)
            data = months(random_prices(rng, n), [rng.uniform(1, 12) for _ in range(n)])
            base = by(bt.run(scenario(), data)[0], "성실")
            for b, c in RATE_CASES:
                new = by(bt.run(v14(float(b), float(c)), data)[0], "성실")
                old = by(bt.run(scenario(borrow_rate=float(b), cash_rate=float(c)), data)[0], "성실")
                self.assertTrue(all(r["sell"] == 0.0 and r["cash"] == 0.0 and r["debt"] == 0.0 for r in new))
                self.assertEqual(new, old, (trial, b, c))
                self.assertEqual(new, base, (trial, b, c))  # 현금·부채가 없어 이율과 무관

    def test_zero_rate_identical_to_v10_for_unchanged_participants(self):
        rng = random.Random(31)
        data = months(random_prices(rng, 120), [rng.uniform(1, 12) for _ in range(120)])
        old, _ = bt.run(scenario(), data)
        new, _ = bt.run(v14(0, 0), data)
        participants = {"성실": "성실", "신중": "신중", **RENAMED_V10_PARTICIPANTS}
        for old_short, new_short in participants.items():
            expected = [dict(row, participant=new_short) for row in by(old, old_short)]
            self.assertEqual(by(new, new_short), expected, new_short)
        st = {"stock": 1234.5, "cash": 0.0, "debt": 321.7, "cum_income": 400.0}
        for style in ("restrained", "patient"):
            self.assertEqual(bt.month_step(st, 0.93, 200.0, -0.2, style, False),
                             bt.month_step(st, 0.93, 200.0, -0.2, style, False, borrow_rate=0.0, cash_rate=0.0))


# 보고서 reports/2026-12-04_backtest_engine_v1.2_and_us_rates.md 5-3장(R3, 연 10%, 넷째 자리 반올림).
# 월별 (현금 이자, 부채 이자, 소득 투입 전 순자산, 매수, 매도, 주식, 현금, 부채, 순자산)
R3_M1_70 = (0, 0, 0, 140, 0, 140, 60, 0, 200)
R3_M1_130 = (0, 0, 0, 260, 0, 260, 0, 60, 200)
R3_MDD_HEAD = [R3_M1_70,
             (0.5, 0, 214.5, 136.15, 0, 290.15, 124.35, 0, 414.5),
             (1.0362, 0, 357.5063, 381.1369, 0, 613.2569, 0, 55.7506, 557.5063),
             (0, 0.4646, 403.7274, 324.903, 0, 784.8457, 0, 181.1182, 603.7274)]
R3_JS_HEAD = [R3_M1_70,
             (0.5, 0, 214.5, 260.5, 0, 414.5, 0, 0, 414.5),
             (0, 0, 331.6, 359.48, 0, 691.08, 0, 159.48, 531.6),
             (0, 1.329, 357.501, 122.8161, 0, 641.1262, 0, 83.6252, 557.501)]
R3_TABLE = {
    "성실": [(0, 0, 0, 200, 0, 200, 0, 0, 200), (0, 0, 220, 200, 0, 420, 0, 0, 420),
           (0, 0, 336, 200, 0, 536, 0, 0, 536), (0, 0, 402, 200, 0, 602, 0, 0, 602),
           (0, 0, 903, 200, 0, 1103, 0, 0, 1103), (0, 0, 992.7, 200, 0, 1192.7, 0, 0, 1192.7)],
    "용기": [R3_M1_130, (0, 0.5, 225.5, 267.15, 0, 553.15, 0, 127.65, 425.5),
           (0, 1.0637, 313.8062, 225.4281, 0, 667.9481, 0, 154.1419, 513.8062),
           (0, 1.2845, 345.5347, 208.234, 0, 709.1951, 0, 163.6604, 545.5347),
           (0, 1.3638, 898.7684, 364.6063, 0, 1428.399, 0, 329.6305, 1098.7684),
           (0, 2.7469, 953.1816, 213.577, 0, 1499.1361, 0, 345.9545, 1153.1816)],
    "신중": [R3_M1_70, (0.5, 0, 214.5, 136.15, 0, 290.15, 124.35, 0, 414.5),
           (1.0362, 0, 357.5063, 158.1344, 0, 390.2544, 167.2519, 0, 557.5063),
           (1.3938, 0, 461.3364, 170.2447, 0, 462.9355, 198.4009, 0, 661.3364),
           (1.6533, 0, 894.4575, 71.717, 0, 766.1203, 328.3373, 0, 1094.4575),
           (2.7361, 0, 1020.5816, 164.8989, 0, 854.4071, 366.1745, 0, 1220.5816)],
    "절제JS": R3_JS_HEAD + [(0, 0.6969, 877.3672, 0, 207.5322, 754.157, 323.2102, 0, 1077.3672),
                        (2.6934, 0, 1004.6449, 164.5101, 0, 843.2514, 361.3935, 0, 1204.6449)],
    "절제MDD": R3_MDD_HEAD + [(0, 1.5093, 994.641, 0, 102.0916, 1075.1769, 119.4641, 0, 1194.641),
                        (0.9955, 0, 1088.1188, 423.5091, 0, 1391.1683, 0, 103.0495, 1288.1188)],
    "인내JS": R3_JS_HEAD + [(0, 0.6969, 877.3672, 0, 0, 961.6892, 115.678, 0, 1077.3672),
                        (0.964, 0, 982.1623, 0, 0, 865.5203, 316.642, 0, 1182.1623)],
    "인내MDD": R3_MDD_HEAD + [(0, 1.5093, 994.641, 0, 0, 1177.2685, 17.3724, 0, 1194.641),
                        (0.1448, 0, 1077.0589, 319.6819, 0, 1379.2236, 0, 102.1647, 1277.0589)],
    "유연JS": [R3_M1_130, (0, 0.5, 225.5, 139.5, 0, 425.5, 0, 0, 425.5),
            (0, 0, 340.4, 37.88, 0, 378.28, 162.12, 0, 540.4),
            (1.351, 0, 447.181, 266.3938, 0, 550.1038, 97.0772, 0, 647.181),
            (0.809, 0, 923.0419, 634.7987, 0, 1459.9545, 0, 336.9126, 1123.0419),
            (0, 2.8076, 974.2388, 212.5515, 0, 1526.5105, 0, 352.2717, 1174.2388)],
    "유연MDD": [R3_M1_130, (0, 0.5, 225.5, 267.15, 0, 553.15, 0, 127.65, 425.5),
            (0, 1.0637, 313.8062, 19.9056, 0, 462.4256, 51.3806, 0, 513.8062),
            (0.4282, 0, 398.628, 72.2204, 0, 419.0396, 179.5884, 0, 598.628),
            (1.4966, 0, 809.6444, 482.0494, 0, 1110.6088, 0, 100.9644, 1009.6444),
            (0, 0.8414, 897.7421, 10.3748, 0, 1009.9228, 87.8194, 0, 1097.7421)],
}
# 5-4장 최종 순자산: (R1 1%, R2 5%, R3 10%)
FINAL_BY_RATE = {
    "성실": (1192.7, 1192.7, 1192.7), "용기": (1159.6294, 1156.7589, 1153.1816),
    "신중": (1213.7913, 1216.8042, 1220.5816), "절제JS": (1204.2007, 1204.3994, 1204.6449),
    "절제MDD": (1287.6505, 1287.8591, 1288.1188), "인내JS": (1183.259, 1182.7725, 1182.1623),
    "인내MDD": (1277.5048, 1277.3098, 1277.0589), "유연JS": (1174.9936, 1174.6593, 1174.2388),
    "유연MDD": (1098.0394, 1097.9077, 1097.7421),
}
# 5-5장 R3 최종 평가: (참가자, 연환산 IRR %, 최대낙폭 %, 최대 차입금) 순위순
R3_SUMMARY = [("절제MDD", 39.7508, 37.54, 181.1182), ("인내MDD", 34.2491, 37.54, 181.1182),
              ("신중", 8.4704, 28.63, 0), ("절제JS", 1.87, 46.2, 159.48), ("성실", -2.8905, 40, 0),
              ("인내JS", -6.9599, 46.2, 159.48), ("유연JS", -9.9405, 33.8, 352.2717),
              ("용기", -17.538, 50.4, 345.9545), ("유연MDD", -35.3891, 42.78, 127.65)]
ROUND4 = 5.1e-5  # 넷째 자리 반올림 표의 허용 오차


class TestV14HandCalculation(unittest.TestCase):
    """가상 6개월, 9명, 연 1%·5%·10%."""

    def test_r3_monthly_table(self):
        recs, _ = bt.run(v14(0.10, 0.10), months(dates=DATES))
        for who, rows in R3_TABLE.items():
            got = by(recs, who)
            self.assertEqual(len(got), 6)
            prev = {"cash": 0.0, "debt": 0.0}
            for m, (rec, exp) in enumerate(zip(got, rows), start=1):
                values = (prev["cash"] * 0.10 / 12, prev["debt"] * 0.10 / 12, rec["net_worth_before_income"],
                          rec["buy"], rec["sell"], rec["stock"], rec["cash"], rec["debt"], rec["net_worth"])
                names = ("현금이자", "부채이자", "투입전", "매수", "매도", "주식", "현금", "부채", "순자산")
                for g, e, col in zip(values, exp, names):
                    self.assertAlmostEqual(g, e, delta=ROUND4, msg=f"{who} M{m} {col}")
                prev = rec
        self.assertAlmostEqual(by(recs, "인내JS")[4]["actual_rr"], 0.107371, delta=6e-7)
        self.assertAlmostEqual(by(recs, "인내JS")[5]["actual_rr"], 0.26785, delta=6e-6)
        self.assertAlmostEqual(by(recs, "인내MDD")[4]["actual_rr"], 0.014542, delta=6e-7)

    def test_r3_summary_table(self):
        _, summ = bt.run(v14(0.10, 0.10), months(dates=DATES))
        self.assertEqual([s["participant"] for s in summ], [x[0] for x in R3_SUMMARY])
        self.assertEqual([s["rank"] for s in summ], list(range(1, 10)))
        for s, (who, irr, mdd, max_debt) in zip(summ, R3_SUMMARY):
            self.assertAlmostEqual(s["irr_annual"] * 100, irr, delta=6e-5, msg=who)
            self.assertAlmostEqual(s["mdd"] * 100, mdd, delta=5.1e-3, msg=who)
            self.assertAlmostEqual(s["max_debt"], max_debt, delta=ROUND4, msg=who)
            self.assertEqual((s["status"], s["cum_income"]), ("alive", 1200.0))

    def test_final_net_worth_at_r1_r2_r3(self):
        rows = [dict(row, sp500_drawdown=row["drawdown"]) for row in bt.add_drawdowns(months(dates=DATES))]
        for index, name in enumerate(("us_r1", "us_r2", "us_r3")):
            with self.subTest(scenario=name):
                sc = bt.load_scenario(REPO / "scenarios" / f"{name}.json")
                _, summ = bt.run(sc, rows)
                got = {s["participant"]: s["final_net_worth"] for s in summ}
                for who, values in FINAL_BY_RATE.items():
                    self.assertAlmostEqual(got[who], values[index], delta=ROUND4, msg=who)

    def check_against_reference(self, prices, spreads, borrow, cash_rate):
        sc = v14(float(borrow), float(cash_rate))
        ref = reference_run(sc, prices, spreads, borrow, cash_rate)
        recs, _ = bt.run(sc, months(prices, spreads))
        for who in NINE:
            got = by(recs, who)
            self.assertEqual(len(got), len(ref[who]), who)
            for m, (g, e) in enumerate(zip(got, ref[who]), start=1):
                for col, exp in e.items():
                    msg = f"{borrow}/{cash_rate} {who} M{m} {col}"
                    if exp is None or col == "status":
                        self.assertEqual(g[col], exp, msg)
                    else:
                        self.assertAlmostEqual(g[col], float(exp), delta=1e-9 * max(1.0, abs(float(exp))), msg=msg)
        return ref

    def test_matches_exact_fraction_calculation(self):
        rng = random.Random(41)
        prices = [100]
        for i in range(1, 36):
            # 20번째 달에 82% 폭락(파산 사례 포함)
            factor = 0.18 if i == 20 else rng.uniform(0.85, 1.14)
            prices.append(round(prices[-1] * factor, 2))
        spreads = [round(rng.uniform(1, 12), 2) for _ in prices]
        for borrow, cash_rate in RATE_CASES:
            with self.subTest(borrow=borrow, cash=cash_rate):
                self.check_against_reference(PRICES, SPREADS, borrow, cash_rate)
                ref = self.check_against_reference(prices, spreads, borrow, cash_rate)
                self.assertTrue(any(rows[-1]["status"] == "bankrupt" for rows in ref.values()))


class TestInterest(unittest.TestCase):
    def test_cash_compounds_monthly(self):
        # 현금만 보유(목표 RR 100%), 소득 0 → 원금 × (1 + 연이율/12)^n
        for rate in (0.01, 0.05, 0.10):
            st = {"stock": 0.0, "cash": 1000.0, "debt": 0.0, "cum_income": 0.0}
            for n in range(1, 121):
                st, rec = bt.month_step(st, 1.0, 0.0, 1.0, "restrained", False, borrow_rate=0.5, cash_rate=rate)
                self.assertAlmostEqual(rec["cash"], 1000.0 * (1 + rate / 12) ** n, delta=1e-8)
                self.assertEqual((rec["stock"], rec["debt"]), (0.0, 0.0))

    def test_cash_interest_in_engine_with_flat_prices(self):
        for rate in (0.01, 0.05, 0.10):
            recs, _ = bt.run(v14(0.5, rate), months([100] * 36, [5] * 36))
            rs = by(recs, "신중")
            for prev, rec in zip(rs, rs[1:]):
                self.assertAlmostEqual(rec["net_worth_before_income"] - prev["stock"],
                                       prev["cash"] * (1 + rate / 12), delta=1e-8)
                self.assertEqual(rec["debt"], 0.0)

    def test_extreme_finite_rate_stops_instead_of_inf_records(self):
        # 리뷰 지적: cash_rate=1e308 이 검증을 통과해 inf 가 든 생존 기록을 만들었다 → 계산 중 멈춤
        for kw in ({"cash": 1e308}, {"borrow": 1e308}, {"borrow": 1e308, "cash": 1e308}):
            with self.subTest(**kw):
                sc = v14(**kw)
                bt.validate_scenario(sc)                 # 유한한 값이라 검증은 통과
                with self.assertRaises(bt.InputError) as cm:
                    bt.run(sc, months(dates=DATES))
                self.assertIn("유한하지 않은 값", str(cm.exception))
        st = {"stock": 0.0, "cash": 1e300, "debt": 0.0, "cum_income": 0.0}
        with self.assertRaises(bt.InputError):
            bt.month_step(st, 1.0, 200.0, 0.3, "restrained", False, cash_rate=1e10)
        st = {"stock": 1e308, "cash": 0.0, "debt": 0.0, "cum_income": 0.0}
        with self.assertRaises(bt.InputError):                     # 수익률 반영 후 주식이 inf
            bt.month_step(st, 10.0, 200.0, 0.0, "patient", False)

    def test_large_but_finite_rate_still_runs(self):
        recs, summ = bt.run(v14(5.0, 5.0), months(dates=DATES))   # 연 500%: 유한하면 그대로 계산
        self.assertEqual(len(recs), 54)
        for r in recs:
            for k in ("stock", "cash", "debt", "net_worth", "net_worth_before_income", "buy", "sell"):
                self.assertTrue(math.isfinite(r[k]), (r["participant"], k))

    def test_debt_compounds_monthly(self):
        # 인내형이 팔지 않고 소득도 0 → 부채 × (1 + 연이율/12)^n, 주식은 그대로
        for rate in (0.01, 0.05, 0.10):
            st = {"stock": 10000.0, "cash": 0.0, "debt": 1000.0, "cum_income": 0.0}
            for n in range(1, 121):
                st, rec = bt.month_step(st, 1.0, 0.0, 0.0, "patient", False, borrow_rate=rate, cash_rate=0.5)
                self.assertAlmostEqual(rec["debt"], 1000.0 * (1 + rate / 12) ** n, delta=1e-8)
                self.assertEqual((rec["stock"], rec["cash"], rec["buy"], rec["sell"]), (10000.0, 0.0, 0.0, 0.0))

    def test_patient_repays_debt_with_interest_from_income_first(self):
        b, c = 0.10, 0.01
        crash_flat = [100] * 24 + [60] * 13       # 용기·인내JS 가 팔지 않는 구간
        crash_recover = [100] * 24 + [60] + [100] * 12   # 인내MDD 가 팔지 않는 구간
        for who, prices, spreads in (("용기", crash_flat, [5] * 37),
                                     ("인내JS", crash_flat, [9] * 24 + [2] * 13),
                                     ("인내MDD", crash_recover, [5] * 37)):
            with self.subTest(who=who):
                rs = by(bt.run(v14(b, c), months(prices, spreads))[0], who)
                partial = paid_off = 0
                for i in range(1, len(rs)):
                    prev, rec = rs[i - 1], rs[i]
                    self.assertEqual(rec["sell"], 0.0)
                    if prev["debt"] > 0 and rec["buy"] == 0.0:
                        rest = prev["debt"] * (1 + b / 12) - 200.0
                        self.assertAlmostEqual(rec["stock"], prev["stock"] * prices[i] / prices[i - 1], delta=1e-8)
                        self.assertAlmostEqual(rec["debt"], max(rest, 0.0), delta=1e-8)
                        self.assertAlmostEqual(rec["cash"], max(-rest, 0.0), delta=1e-8)
                        partial += rest > 0
                        paid_off += rest <= 0
                self.assertGreater(partial, 0, "일부 상환 달이 없음")
                if who != "용기":  # 용기는 목표가 −30%라 빚을 다 갚기 전에 다시 매수한다
                    self.assertGreater(paid_off, 0, "완납 달이 없음")

    def test_no_interest_in_first_month(self):
        st = {"stock": 0.0, "cash": 100.0, "debt": 0.0, "cum_income": 0.0}
        _, rec = bt.month_step(st, None, 200.0, 1.0, "restrained", True, borrow_rate=0.5, cash_rate=0.5)
        self.assertEqual((rec["net_worth_before_income"], rec["cash"]), (100.0, 300.0))
        st = {"stock": 500.0, "cash": 0.0, "debt": 100.0, "cum_income": 0.0}
        _, rec = bt.month_step(st, None, 0.0, 0.0, "patient", True, borrow_rate=0.5, cash_rate=0.5)
        self.assertEqual((rec["net_worth_before_income"], rec["debt"]), (400.0, 100.0))

        zero = bt.run(v14(0, 0), months(dates=DATES))[0]
        high = bt.run(v14(0.10, 0.10), months(dates=DATES))[0]
        self.assertEqual(zero[:9], high[:9])
        z = {r["participant"]: r["net_worth_before_income"] for r in zero[9:18]}
        h = {r["participant"]: r["net_worth_before_income"] for r in high[9:18]}
        for first in zero[:9]:  # 둘째 달부터: 첫 달 말 현금·부채의 한 달 치 이자
            who = first["participant"]
            self.assertAlmostEqual(h[who] - z[who], (first["cash"] - first["debt"]) * 0.10 / 12, delta=1e-9)

    def test_asymmetric_rates_apply_separately(self):
        data = months(dates=DATES)
        base = bt.run(v14(0.05, 0.05), data)[0]
        other_cash = bt.run(v14(0.05, 0.50), data)[0]
        other_borrow = bt.run(v14(0.50, 0.05), data)[0]
        # 늘 빚만 있는 용기는 저축금리와 무관, 늘 현금만 있는 신중은 차입금리와 무관
        self.assertEqual(by(base, "용기"), by(other_cash, "용기"))
        self.assertNotEqual(by(base, "용기"), by(other_borrow, "용기"))
        self.assertEqual(by(base, "신중"), by(other_borrow, "신중"))
        self.assertNotEqual(by(base, "신중"), by(other_cash, "신중"))
        recs = bt.run(v14(0.12, 0.03), data)[0]
        self.assertAlmostEqual(by(recs, "용기")[1]["net_worth_before_income"], 286 - 60 * 1.01, places=9)
        self.assertAlmostEqual(by(recs, "신중")[1]["net_worth_before_income"], 154 + 60 * 1.0025, places=9)

    def test_interest_induced_bankruptcy_boundary(self):
        # 연 75% → 월 6.25%(이진수로 정확): 부채 160 → 170
        def step(stock, rate):
            st = {"stock": stock, "cash": 0.0, "debt": 160.0, "cum_income": 400.0}
            return bt.month_step(st, 1.0, 200.0, 0.0, "restrained", False, borrow_rate=rate)

        new, rec = step(170.0, 0.75)  # 정확히 0 → 파산
        self.assertIsNone(new)
        self.assertEqual((rec["status"], rec["net_worth_before_income"], rec["net_worth"]), ("bankrupt", 0.0, 0.0))
        self.assertEqual((rec["stock"], rec["cash"], rec["debt"]), (170.0, 0.0, 170.0))  # 이자 반영 후 부채
        self.assertEqual(rec["cum_income"], 400.0)  # 그 달 소득 미포함
        self.assertEqual((rec["target_rr"], rec["actual_rr"], rec["buy"], rec["sell"]), (None, None, 0.0, 0.0))
        new, rec = step(170.5, 0.75)
        self.assertEqual((rec["status"], rec["net_worth_before_income"]), ("alive", 0.5))
        new, rec = step(170.0, 0.0)  # 이자가 없으면 생존
        self.assertEqual((rec["status"], rec["net_worth_before_income"]), ("alive", 10.0))
        # 보고서 3장 예: 주식 100.5, 부채 100, 연 12%
        st = {"stock": 100.5, "cash": 0.0, "debt": 100.0, "cum_income": 200.0}
        new, rec = bt.month_step(st, 1.0, 200.0, 0.0, "patient", False, borrow_rate=0.12)
        self.assertIsNone(new)
        self.assertAlmostEqual(rec["net_worth_before_income"], -0.5, places=9)
        self.assertAlmostEqual(rec["debt"], 101.0, places=9)

    def test_interest_induced_bankruptcy_in_engine(self):
        # M1 말 용기·유연MDD: 주식 260, 부채 60. M2 주식 60.3 → 이자 없으면 +0.3, 연 12%면 −0.3
        data = months([100, 100 * 60.3 / 260, 30, 40], [5] * 4)
        free = bt.run(v14(0, 0), data)[0]
        recs, summ = bt.run(v14(0.12, 0.12), data)
        s = {x["participant"]: x for x in summ}
        for who in ("용기", "유연MDD"):
            self.assertEqual(by(free, who)[1]["status"], "alive")
            rs = by(recs, who)
            self.assertEqual(len(rs), 2)
            self.assertEqual(rs[1]["status"], "bankrupt")
            self.assertAlmostEqual(rs[1]["net_worth_before_income"], -0.3, places=9)
            self.assertAlmostEqual(rs[1]["debt"], 60.6, places=9)
            self.assertEqual(rs[1]["cum_income"], 200.0)
            x = s[who]
            self.assertEqual((x["status"], x["bankrupt_date"], x["cum_income"], x["irr_annual"], x["rank"]),
                             ("bankrupt", rs[1]["date"], 200.0, None, 8))
            self.assertAlmostEqual(x["max_debt"], 60.6, places=9)
            self.assertAlmostEqual(x["mdd"], 1 + 0.3 / 200, places=9)
        for who in NINE:
            if who not in ("용기", "유연MDD"):
                self.assertEqual(s[who]["status"], "alive", who)
                self.assertEqual(len(by(recs, who)), 4, who)

    def test_mdd_includes_interest(self):
        n = 24
        flat = months([100] * n, [5] * n)
        zero = {x["participant"]: x for x in bt.run(v14(0, 0), flat)[1]}
        rated = {x["participant"]: x for x in bt.run(v14(0.12, 0.06), flat)[1]}
        self.assertEqual(zero["용기"]["mdd"], 0.0)
        # 주가가 그대로여도 차입 이자만큼 월 수익률 −0.3 × 0.12/12
        self.assertAlmostEqual(rated["용기"]["mdd"], 1 - (1 - 0.3 * 0.01) ** (n - 1), places=12)
        self.assertEqual(rated["신중"]["mdd"], 0.0)

        falling = months([100 * 0.98 ** k for k in range(n)], [5] * n)
        for b, c in ((0.0, 0.0), (0.12, 0.06)):
            # 절제형 비교를 위해 v1.0 구성(용기 = 절제형)을 쓴다
            s = {x["participant"]: x for x in bt.run(scenario(borrow_rate=b, cash_rate=c), falling)[1]}
            self.assertAlmostEqual(s["신중"]["mdd"], 1 - (0.7 * 0.98 + 0.3 * (1 + c / 12)) ** (n - 1), places=12)
            self.assertAlmostEqual(s["용기"]["mdd"], 1 - (1.3 * 0.98 - 0.3 * (1 + b / 12)) ** (n - 1), places=12)

    def test_irr_includes_interest(self):
        n = 36
        for b, c in ((0.01, 0.01), (0.05, 0.05), (0.10, 0.10), (0.10, 0.01), (0.01, 0.10)):
            for g in (0.01, 0.0):
                data = months([100 * (1 + g) ** k for k in range(n)], [5] * n)
                # 절제형 용기(v1.0 구성)와 v1.4 구성을 함께 확인
                old = {x["participant"]: x for x in bt.run(scenario(borrow_rate=b, cash_rate=c), data)[1]}
                new = {x["participant"]: x for x in bt.run(v14(b, c), data)[1]}
                expected = {"성실": g, "신중": 0.7 * g + 0.3 * c / 12, "용기": 1.3 * g - 0.3 * b / 12}
                for who, monthly in expected.items():
                    annual = (1 + monthly) ** 12 - 1
                    self.assertAlmostEqual(old[who]["irr_annual"], annual, places=9, msg=(who, b, c, g))
                    if who != "용기" or g > b / 12:  # 인내형 용기는 팔 일이 없을 때만 같다
                        self.assertAlmostEqual(new[who]["irr_annual"], annual, places=9, msg=(who, b, c, g))


class TestV14InvariantsAndNoLookahead(InvariantMixin, unittest.TestCase):
    def check_interest(self, records, data, sc):
        """이율이 있어도: 투입 전 순자산 = 전월 주식×수익률 + 현금×(1+저축/12) − 부채×(1+차입/12)."""
        styles = {p["short"]: p["style"] for p in sc["participants"]}
        index = {m["date"]: i for i, m in enumerate(data)}
        b, c = sc["borrow_rate"], sc["cash_rate"]
        prev = {}
        for r in records:
            who, i = r["participant"], index[r["date"]]
            if styles[who] == "patient":
                self.assertEqual(r["sell"], 0.0)
            if r["status"] == "alive":
                if styles[who] == "restrained":
                    self.assertAlmostEqual(r["actual_rr"], r["target_rr"], delta=1e-9)
            else:
                self.assertLessEqual(r["net_worth_before_income"], 0)
            if who in prev:
                p = prev[who]
                after = p["stock"] * data[i]["price"] / data[i - 1]["price"]
                expected = after + p["cash"] * (1 + c / 12) - p["debt"] * (1 + b / 12)
                tol = 1e-9 * max(1.0, p["stock"] + p["cash"] + p["debt"])
                self.assertAlmostEqual(r["net_worth_before_income"], expected, delta=tol)
                if r["status"] == "alive":
                    target_stock = r["net_worth"] * (1 - r["target_rr"])
                    new = max(after, target_stock) if styles[who] == "patient" else target_stock
                    self.assertAlmostEqual(r["stock"], new, delta=tol)
                    self.assertAlmostEqual(r["buy"] - r["sell"], r["stock"] - after, delta=tol)
            prev[who] = r

    def test_random_paths_with_rates(self):
        for b, c in RATE_CASES:
            rng = random.Random(13)
            sc = v14(float(b), float(c))
            bankrupt = 0
            for trial in range(20):
                with self.subTest(borrow=b, cash=c, trial=trial):
                    n = rng.randint(2, 120)
                    data = months(random_prices(rng, n, crash=True), [rng.uniform(1, 15) for _ in range(n)])
                    recs, summ = bt.run(sc, data)
                    self.check(recs)
                    self.check_interest(recs, data, sc)
                    self.assertEqual(len(summ), 9)
                    bankrupt += sum(s["status"] == "bankrupt" for s in summ)
                    alive = [s["rank"] for s in summ if s["status"] == "alive"]
                    dead = [s["rank"] for s in summ if s["status"] == "bankrupt"]
                    if alive and dead:
                        self.assertLess(max(alive), min(dead))
            self.assertGreater(bankrupt, 0, "무작위 시험에서 파산 사례가 생기지 않음")

    def test_future_data_does_not_change_past(self):
        rng = random.Random(17)
        n = 60
        prices = random_prices(rng, n)
        spreads = [rng.uniform(2, 11) for _ in range(n)]
        data = months(prices, spreads)
        for b, c in RATE_CASES:
            sc = v14(float(b), float(c))
            full, _ = bt.run(sc, data)
            for k in (1, 2, 17, 40):
                with self.subTest(borrow=b, cash=c, k=k):
                    part, _ = bt.run(sc, data[:k])
                    self.assertEqual(part, [r for r in full if r["date"] <= data[k - 1]["date"]])
                    changed, _ = bt.run(sc, months(prices[:k] + [x * 3 for x in prices[k:]],
                                                   spreads[:k] + [20.0] * (n - k)))
                    self.assertEqual(changed[:len(part)], part)


class TestV14ScenarioFiles(unittest.TestCase):
    """역사적 9명 기준선과 미국 공식 시나리오를 점검한다."""

    RATES = {"v1.2": 0, "v1.4": 0}

    def setUp(self):
        self.sc = {name: bt.load_scenario(REPO / "scenarios" / f"{name}.json") for name in self.RATES}

    def test_ids_rates_and_fixed_conditions(self):
        for name, rate in self.RATES.items():
            sc = self.sc[name]
            with self.subTest(name=name):
                self.assertEqual(sc["scenario_id"], name)
                self.assertEqual((sc["borrow_rate"], sc["cash_rate"]), (rate, rate))
                self.assertEqual(sc["data_run_id"], "20261128T050030Z")
                self.assertEqual(sc["participant_rules_version"], "v1.4")
                self.assertEqual((sc["asset"], sc["start_month"], sc["end_month"]), ("SP500TR", "1997-01", None))
                self.assertEqual((sc["initial_assets"], sc["monthly_income"], sc["transaction_cost"], sc["tax"]),
                                 (0, 200, 0, 0))

    def test_participants_identical_and_other_keys_equal(self):
        base = self.sc["v1.4"]
        self.assertEqual([p["short"] for p in base["participants"]], NINE)
        differing = {"scenario_id", "description", "borrow_rate", "cash_rate"}
        for name, sc in self.sc.items():
            with self.subTest(name=name):
                self.assertEqual(sc["participants"], base["participants"])
                self.assertEqual(set(sc), set(base))
                for key in set(base) - differing:
                    self.assertEqual(sc[key], base[key], key)

    def test_official_us_scenarios_match_v17(self):
        base = self.sc["v1.4"]
        for number, rate in enumerate((0.01, 0.05, 0.10), start=1):
            name = f"us_r{number}"
            with self.subTest(name=name):
                sc = bt.load_scenario(REPO / "scenarios" / f"{name}.json")
                description = sc["description"]
                self.assertEqual(sc, dict(base, scenario_id=name, description=description,
                                          participant_rules_version="v1.7", borrow_rate=rate, cash_rate=rate,
                                          participants=base["participants"] + [waiter_with_alignment("same_session"), NUNCHI]))
                for phrase in (*V17_DESCRIPTION_PHRASES, "기다려전문가", "SP500TR", "1997-01", "same_session", "이차함수"):
                    self.assertIn(phrase, description)

    def test_signals_and_names_follow_v10(self):
        old = {p["short"]: p for p in scenario()["participants"]}
        new = {p["short"]: p for p in self.sc["v1.4"]["participants"]}
        for old_short, p in old.items():
            short = RENAMED_V10_PARTICIPANTS.get(old_short, old_short)
            self.assertEqual(new[short]["name"], p["name"].replace(f"({old_short})", f"({short})"))
            self.assertEqual(new[short]["signal"], p["signal"], short)
        self.assertEqual(new["유연JS"]["name"], "채권추세맨(유연JS)")
        self.assertEqual(new["유연MDD"]["name"], "주식추세맨(유연MDD)")
        for p in new.values():
            self.assertTrue(all(math.isfinite(v) for k, v in p["signal"].items() if k != "type"))

    def test_descriptions_use_v14_labels_and_explain_drawdown_signal(self):
        for name, sc in self.sc.items():
            with self.subTest(name=name):
                self.assertIn("참가자 규칙 v1.4", sc["description"])
                for old_short in (*RENAMED_V10_PARTICIPANTS, "유연B", "유연S"):
                    self.assertNotIn(old_short, sc["description"])
        description = self.sc["v1.4"]["description"]
        for phrase in ("전장 자체 지수", "시작 월(1997-01) 말", "월말 역사적 고점 대비 하락률", "같은 종가에 체결"):
            self.assertIn(phrase, description)


class TestNikkeiScenarioFiles(unittest.TestCase):
    def test_scenarios_match_v17_and_us_rates(self):
        for number, rate in enumerate((0.01, 0.05, 0.10), start=1):
            name = f"nk225_r{number}"
            with self.subTest(name=name):
                sc = bt.load_scenario(REPO / "scenarios" / f"{name}.json")
                us = bt.load_scenario(REPO / "scenarios" / f"us_r{number}.json")
                self.assertEqual(set(sc), set(us))
                self.assertEqual(sc["scenario_id"], name)
                self.assertEqual((sc["asset"], sc["data_run_id"]), ("NIKKEI225", NIKKEI_RUN_ID))
                self.assertEqual((sc["start_month"], sc["end_month"]), ("1997-01", None))
                self.assertEqual((sc["borrow_rate"], sc["cash_rate"]), (rate, rate))
                self.assertEqual(sc["participant_rules_version"], "v1.7")
                self.assertEqual((sc["initial_assets"], sc["monthly_income"], sc["transaction_cost"], sc["tax"]),
                                 (0, 200, 0, 0))
                self.assertEqual([p["short"] for p in sc["participants"]], NINE + [WAITER["short"], NUNCHI["short"]])
                self.assertEqual(sc["participants"], us["participants"][:-2] + [
                    waiter_with_alignment("prior_nyse_close"), NUNCHI])
                for phrase in ("무력감의 시대(니케이225)", f"R{number}", f"({rate:.0%})", "공식 니케이225 가격 지수",
                               "JPY, 배당 미포함", "1997-01 ~ 확정 데이터의 마지막 월", "MDD 계열은 1989년 고점을 제외",
                               "1997-01 월말부터", "월말 고점 대비 하락률", "JS 계열", "TSE) 월말 거래일 이전",
                               "최신 미국 정크 스프레드 관측값", "기다려전문가", "SP500TR", "이차함수",
                               "리밸런싱일 이전 마지막 NYSE 종가(prior_nyse_close)", *V17_DESCRIPTION_PHRASES):
                    self.assertIn(phrase, sc["description"])


@unittest.skipUnless((REPO / f"data/manifests/nikkei225/{NIKKEI_RUN_ID}.json").is_file()
                     and (REPO / f"data/processed/nikkei225/versions/{NIKKEI_RUN_ID}/monthly.csv").is_file(),
                     "니케이225 확정 데이터가 이 컴퓨터에 없음")
class TestFixedNikkeiData(unittest.TestCase):
    def test_load_and_select_official_input(self):
        rows, _, _ = bt.load_monthly(REPO, NIKKEI_RUN_ID, asset="NIKKEI225")
        selected = bt.select_period(rows, "1997-01")
        self.assertEqual((len(selected), selected[0]["date"], selected[-1]["date"]),
                         (358, "1997-01-31", "2026-10-30"))


class TestAmznScenarioFiles(unittest.TestCase):
    def test_scenarios_match_nikkei_participants_and_amzn_manifest(self):
        for number, (rate, label) in enumerate(((0.01, "저금리"), (0.05, "중금리"), (0.10, "고금리")), start=1):
            name = f"amzn_r{number}"
            with self.subTest(name=name):
                sc = bt.load_scenario(REPO / "scenarios" / f"{name}.json")
                nikkei = bt.load_scenario(REPO / "scenarios" / f"nk225_r{number}.json")
                self.assertEqual(set(sc), set(nikkei))
                self.assertEqual((sc["scenario_id"], sc["asset"], sc["participant_rules_version"]),
                                 (name, "AMZN", "v1.7"))
                self.assertEqual((sc["start_month"], sc["end_month"]), ("1997-05", None))
                self.assertEqual((sc["borrow_rate"], sc["cash_rate"]), (rate, rate))
                self.assertEqual((sc["initial_assets"], sc["monthly_income"], sc["transaction_cost"], sc["tax"]),
                                 (0, 200, 0, 0))
                self.assertEqual(sc["participants"], nikkei["participants"][:-2] + [
                    waiter_with_alignment("same_session"), NUNCHI])
                self.assertIn("「베조스의 시대(아마존)」", sc["description"])
                self.assertIn(f"{rate:.0%} {label} 금리환경", sc["description"])
                for phrase in (*V17_DESCRIPTION_PHRASES, "기다려전문가", "SP500TR", "1997-05", "same_session", "이차함수"):
                    self.assertIn(phrase, sc["description"])
                manifest = json.loads((REPO / f"data/manifests/amzn/{sc['data_run_id']}.json").read_text())
                self.assertEqual(sc["data_run_id"], manifest["run_id"])
                self.assertEqual(manifest["checks"]["start_date"], "1997-05-30")

    def test_amzn_period_and_assumptions_use_may_start(self):
        rows = months(prices=(100, 80, 90), spreads=(2, 2, 2),
                      dates=("1997-04-30", "1997-05-30", "1997-06-30"))
        selected = bt.select_period(rows, "1997-05")
        self.assertEqual([row["date"] for row in selected], ["1997-05-30", "1997-06-30"])
        self.assertEqual(bt.assumptions_for("1997-01"), bt.ASSUMPTIONS)
        may = bt.assumptions_for("1997-05")
        self.assertEqual(may[1], bt.ASSUMPTIONS[1].replace("시작 월(1997-01) 말", "시작 월(1997-05) 말"))
        self.assertEqual(may[:1] + may[2:], bt.ASSUMPTIONS[:1] + bt.ASSUMPTIONS[2:])

    def test_loads_amzn_from_its_manifest_and_checks_hash(self):
        run_id = "20261206T030000Z"
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            rel = f"data/processed/amzn/versions/{run_id}/monthly.csv"
            csv_path = root / rel
            csv_path.parent.mkdir(parents=True)
            data = b"date,amzn,junk_spread\n1997-05-30,0.098765,3.5\n"
            csv_path.write_bytes(data)
            path = root / "data/manifests/amzn" / f"{run_id}.json"
            path.parent.mkdir(parents=True)
            digest = hashlib.sha256(data).hexdigest()
            path.write_text(json.dumps({"run_id": run_id, "outputs": {rel: digest}}))
            self.assertEqual(bt.load_monthly(root, run_id, "AMZN"),
                             ([{"date": "1997-05-30", "price": 0.098765, "spread": 3.5}], digest, rel))
            csv_path.write_bytes(data + b"\n")
            with self.assertRaisesRegex(bt.InputError, "SHA-256"):
                bt.load_monthly(root, run_id, "AMZN")

    def test_loads_full_amzn_period_when_local_data_exists(self):
        sc = bt.load_scenario(REPO / "scenarios" / "amzn_r1.json")
        run_id = sc["data_run_id"]
        if not (REPO / f"data/processed/amzn/versions/{run_id}/monthly.csv").is_file():
            self.skipTest("AMZN 확정 데이터가 이 컴퓨터에 없음")
        rows, _, _ = bt.load_monthly(REPO, run_id, sc["asset"])
        selected = bt.select_period(rows, sc["start_month"], sc["end_month"])
        self.assertEqual((len(selected), selected[0]["date"], selected[-1]["date"]),
                         (354, "1997-05-30", "2026-10-30"))


class TestHsiScenarioFiles(unittest.TestCase):
    def test_scenarios_match_us_participants_and_confirmed_manifest(self):
        manifest_path = REPO / f"data/manifests/hsi/{HSI_RUN_ID}.json"
        manifest = json.loads(manifest_path.read_bytes())
        self.assertEqual((manifest["run_id"], manifest["metadata"]["index_basis"]), (HSI_RUN_ID, "price"))
        for number, rate in enumerate((0.01, 0.05, 0.10), start=1):
            name = f"hsi_r{number}"
            with self.subTest(name=name):
                scenario = bt.load_scenario(REPO / "scenarios" / f"{name}.json")
                us = bt.load_scenario(REPO / "scenarios" / f"us_r{number}.json")
                self.assertEqual(scenario["scenario_id"], name)
                self.assertEqual((scenario["asset"], scenario["data_run_id"]), ("HSI", HSI_RUN_ID))
                self.assertEqual((scenario["start_month"], scenario["end_month"]), ("1997-01", None))
                self.assertEqual((scenario["borrow_rate"], scenario["cash_rate"]), (rate, rate))
                changed = {"scenario_id", "asset", "data_run_id", "description", "participants"}
                self.assertEqual({key: value for key, value in scenario.items() if key not in changed},
                                 {key: value for key, value in us.items() if key not in changed})
                self.assertEqual(scenario["participants"], us["participants"][:-2] + [
                    waiter_with_alignment("prior_nyse_close"), NUNCHI])
                for text in (*V17_DESCRIPTION_PHRASES, "공회전의 시대(항셍)", "가격지수", "HKD", "배당 미포함",
                             "1997-01~2026-10", "16:00 HKT", "HKEX", "SP500TR",
                             "리밸런싱일 이전 마지막 NYSE 종가(prior_nyse_close)"):
                    self.assertIn(text, scenario["description"])

    def test_load_confirmed_hsi_period_and_hash(self):
        rel = f"data/processed/hsi/versions/{HSI_RUN_ID}/monthly.csv"
        if not (REPO / rel).is_file():
            self.skipTest("HSI 확정 데이터가 이 컴퓨터에 없음")
        rows, digest, actual_path = bt.load_monthly(REPO, HSI_RUN_ID, "HSI")
        manifest = json.loads((REPO / f"data/manifests/hsi/{HSI_RUN_ID}.json").read_bytes())
        self.assertEqual((actual_path, digest), (rel, manifest["outputs"][rel]))
        self.assertEqual((len(rows), rows[0]["date"], rows[-1]["date"]), (358, "1997-01-31", "2026-10-30"))

    def test_synthetic_hsi_cli_reproduce_and_signal_assumptions(self):
        scenario = bt.load_scenario(REPO / "scenarios" / "hsi_r1.json")
        hsi_dates = ("1997-01-30", "1997-02-27", "1997-03-27")
        env = CliEnv(prices=(100, 100, 150), spreads=(3, 6, 9), dates=hsi_dates, base=scenario)
        self.addCleanup(env.close)
        rel, daily, _ = env.write_sp500_daily([
            ("1997-01-29", 100), ("1997-01-30", 150), ("1997-02-26", 75),
            ("1997-02-27", 125), ("1997-03-26", 100), ("1997-03-27", 175),
        ])
        run_id = "20261209T000001Z"
        command = env.run("--scenario", str(env.scenario), "--run-id", run_id)
        self.assertEqual(command.returncode, 0, command.stderr)
        result = env.dir / "results" / f"backtest_test_{run_id}"
        metadata = json.loads((result / "run.json").read_bytes())
        self.assertEqual((metadata["asset"], metadata["engine_version"]), ("HSI", "1.7"))
        self.assertEqual(metadata["input"]["sp500_signal_sha256"], hashlib.sha256(daily.read_bytes()).hexdigest())
        self.assertEqual(metadata["input"]["sp500_signal_file"], rel)
        self.assertEqual(metadata["input"]["sp500_alignment"], "prior_nyse_close")
        for text in ("16:00 HKT", "최신 비공백 미국 정크 스프레드", "prior_nyse_close",
                     "이미 마감된 직전 NYSE 종가만 사용해 미래 정보를 쓰지 않는다"):
            self.assertIn(text, " ".join(metadata["assumptions"]))
        self.assertNotIn("아직 알 수 없었던", " ".join(metadata["assumptions"]))
        with (result / "monthly_records.csv").open(encoding="utf-8") as f:
            records = list(csv.DictReader(f))
        waiter = by(records, WAITER["short"])
        self.assertEqual([row["date"] for row in waiter], list(hsi_dates))
        for row, expected in zip(waiter, (0.30, 0.10, 0.30), strict=True):
            self.assertAlmostEqual(float(row["target_rr"]), expected, places=12)
        reproduced = env.run("--reproduce", str(result))
        self.assertEqual(reproduced.returncode, 0, reproduced.stderr)
        self.assertIn("재현 성공", reproduced.stdout)


class TestKospiScenarioFiles(unittest.TestCase):
    def test_official_scenarios_match_nikkei_hsi_participants_and_manifest(self):
        directory = REPO / "scenarios"
        manifest = json.loads((REPO / f"data/manifests/kospi/{KOSPI_RUN_ID}.json").read_bytes())
        self.assertEqual(manifest["run_id"], KOSPI_RUN_ID)
        metadata = manifest["metadata"]
        self.assertEqual((metadata["index_basis"], metadata["currency"], metadata["dividends_included"]),
                         ("price", "KRW", False))
        for number, rate in enumerate((0.01, 0.05, 0.10), start=1):
            name = f"kospi_r{number}"
            with self.subTest(scenario=name):
                sc = bt.load_scenario(directory / f"{name}.json")
                self.assertEqual((sc["scenario_id"], sc["asset"], sc["data_run_id"]), (name, "KOSPI", KOSPI_RUN_ID))
                self.assertEqual((sc["start_month"], sc["end_month"]), ("1997-01", None))
                self.assertEqual((sc["borrow_rate"], sc["cash_rate"]), (rate, rate))
                self.assertEqual((sc["participant_rules_version"], len(sc["participants"])), ("v1.7", 11))
                for prefix in ("nk225", "hsi"):
                    other = bt.load_scenario(directory / f"{prefix}_r{number}.json")
                    self.assertEqual(sc["participants"], other["participants"])
                for phrase in (*V17_DESCRIPTION_PHRASES, "한국의 시대(코스피)", "가격지수", "KRW", "배당 미포함",
                               "1997-01~2026-10", "KRX", "15:30 KST", "prior_nyse_close", "NYSE"):
                    self.assertIn(phrase, sc["description"])

    def test_load_confirmed_kospi_period_and_hash(self):
        rel = f"data/processed/kospi/versions/{KOSPI_RUN_ID}/monthly.csv"
        if not (REPO / rel).is_file():
            self.skipTest("KOSPI 확정 데이터가 이 컴퓨터에 없음")
        rows, digest, path = bt.load_monthly(REPO, KOSPI_RUN_ID, "KOSPI")
        manifest = json.loads((REPO / f"data/manifests/kospi/{KOSPI_RUN_ID}.json").read_bytes())
        self.assertEqual((path, digest), (rel, manifest["outputs"][rel]))
        self.assertEqual((len(rows), rows[0]["date"], rows[-1]["date"]), (358, "1997-01-31", "2026-10-30"))

    def test_synthetic_kospi_cli_and_reproduce(self):
        scenario = bt.load_scenario(REPO / "scenarios" / "kospi_r1.json")
        days = ("1997-01-31", "1997-02-28", "1997-03-29")
        env = CliEnv(prices=(100, 100, 150), spreads=(3, 6, 9), dates=days, base=scenario)
        self.addCleanup(env.close)
        signal_rel, daily, _ = env.write_sp500_daily([
            ("1997-01-30", 100), ("1997-01-31", 140), ("1997-02-27", 75),
            ("1997-02-28", 140), ("1997-03-28", 100),
        ])
        run_id = "20261209T000001Z"
        command = env.run("--scenario", str(env.scenario), "--run-id", run_id)
        self.assertEqual(command.returncode, 0, command.stderr)
        result = env.dir / "results" / f"backtest_test_{run_id}"
        metadata = json.loads((result / "run.json").read_bytes())
        self.assertEqual((metadata["asset"], metadata["engine_version"]), ("KOSPI", "1.7"))
        self.assertEqual(metadata["input"]["sp500_signal_sha256"], hashlib.sha256(daily.read_bytes()).hexdigest())
        self.assertEqual(metadata["input"]["sp500_signal_file"], signal_rel)
        self.assertEqual(metadata["input"]["sp500_alignment"], "prior_nyse_close")
        for phrase in ("KRX", "15:30 KST", "같은 날짜 NYSE 마감보다 이르다", "최신 비공백 미국 정크 스프레드",
                       "prior_nyse_close"):
            self.assertIn(phrase, " ".join(metadata["assumptions"]))
        with (result / "monthly_records.csv").open(encoding="utf-8") as file:
            waiter = by(list(csv.DictReader(file)), WAITER["short"])
        self.assertEqual([row["date"] for row in waiter], list(days))
        for row, expected in zip(waiter, (0.30, 0.10, 0.30), strict=True):
            self.assertAlmostEqual(float(row["target_rr"]), expected, places=12)
        reproduced = env.run("--reproduce", str(result))
        self.assertEqual(reproduced.returncode, 0, reproduced.stderr)
        self.assertIn("재현 성공", reproduced.stdout)
        env.monthly.write_bytes(env.monthly.read_bytes() + b"\n")
        rejected = env.run("--reproduce", str(result))
        self.assertEqual(rejected.returncode, 1)
        self.assertIn("입력 파일 SHA-256 이 매니페스트와 다름", rejected.stderr)


class TestGoldScenarioFiles(unittest.TestCase):
    def test_scenarios_match_kospi_participants_and_confirmed_manifest(self):
        directory = REPO / "scenarios"
        manifest_path = REPO / bt.ASSETS["GOLD"]["manifest_rel"].format(run_id=GOLD_RUN_ID)
        manifest = json.loads(manifest_path.read_bytes())
        self.assertEqual(manifest["run_id"], GOLD_RUN_ID)
        self.assertEqual(manifest["checks"]["spot_merge"]["overlap"]["count"], 6609)
        self.assertEqual(manifest["checks"]["excluded_weekend_bars"],
                         {"cnbc_xau": 81, "cnbc_xau_prefix": 7, "cnbc_gc": 4})
        for number, rate in enumerate((0.01, 0.05, 0.10), start=1):
            name = f"gold_r{number}"
            with self.subTest(scenario=name):
                scenario = bt.load_scenario(directory / f"{name}.json")
                kospi = bt.load_scenario(directory / f"kospi_r{number}.json")
                self.assertEqual((scenario["scenario_id"], scenario["asset"], scenario["data_run_id"]),
                                 (name, "GOLD", GOLD_RUN_ID))
                self.assertEqual((scenario["start_month"], scenario["end_month"]), ("1997-01", None))
                self.assertEqual((scenario["borrow_rate"], scenario["cash_rate"]), (rate, rate))
                self.assertEqual((scenario["participant_rules_version"], len(scenario["participants"])), ("v1.7", 11))
                self.assertEqual(scenario["participants"], kospi["participants"])
                for phrase in (*V17_DESCRIPTION_PHRASES, "XAU/USD", "USD/oz", "CNBC/Refinitiv",
                               "XAU=를 1999-12-21부터", "XAU=X", "마지막 월~금 관측일",
                               "latest_before", "prior_nyse_close", "16:00 ET"):
                    self.assertIn(phrase, scenario["description"])

    def test_gold_cli_and_reproduce(self):
        scenario = bt.load_scenario(REPO / "scenarios" / "gold_r1.json")
        days = ("1997-01-31", "1997-02-28", "1997-03-31")
        env = CliEnv(prices=(100, 100, 150), spreads=(3, 6, 9), dates=days, base=scenario)
        self.addCleanup(env.close)
        env.write_sp500_daily([
            ("1997-01-30", 100), ("1997-01-31", 140), ("1997-02-27", 75),
            ("1997-02-28", 140), ("1997-03-28", 100), ("1997-03-31", 180),
        ])
        run_id = "20261209T000001Z"
        command = env.run("--scenario", str(env.scenario), "--run-id", run_id)
        self.assertEqual(command.returncode, 0, command.stderr)
        result = env.dir / "results" / f"backtest_test_{run_id}"
        metadata = json.loads((result / "run.json").read_bytes())
        self.assertEqual((metadata["asset"], metadata["engine_version"]), ("GOLD", "1.7"))
        self.assertEqual(metadata["input"]["sp500_alignment"], "prior_nyse_close")
        for phrase in ("장외 현물", "XAU/USD", "USD/oz", "배당·이자가 없는", "CNBC/Refinitiv",
                       "XAU=를 1999-12-21부터", "XAU=X", "마지막 월~금 관측일", "D_t",
                       "16:00 ET", "latest_before", "prior_nyse_close"):
            self.assertIn(phrase, " ".join(metadata["assumptions"]))
        with (result / "monthly_records.csv").open(encoding="utf-8") as file:
            waiter = by(list(csv.DictReader(file)), WAITER["short"])
        for row, expected in zip(waiter, (0.30, 0.10, 0.30), strict=True):
            self.assertAlmostEqual(float(row["target_rr"]), expected, places=12)
        reproduced = env.run("--reproduce", str(result))
        self.assertEqual(reproduced.returncode, 0, reproduced.stdout + reproduced.stderr)
        self.assertIn("재현 성공", reproduced.stdout)

    def test_confirmed_gold_latest_before_and_prior_nyse_close_across_all_358_months(self):
        from datetime import date
        from scripts import prepare_gold_data as gold

        files = gold.output_paths(GOLD_RUN_ID)
        if any(not (REPO / path).is_file() for path in (*files.values(), gold.US_DAILY, gold.common.US_JUNK)):
            self.skipTest("GOLD 또는 미국 확정 자료가 이 컴퓨터에 없음")
        manifest = json.loads((REPO / gold.MANIFESTS / f"{GOLD_RUN_ID}.json").read_bytes())
        monthly, digest, path = bt.load_monthly(REPO, GOLD_RUN_ID, "GOLD")
        self.assertEqual((path, digest), (files["monthly.csv"], manifest["outputs"][files["monthly.csv"]]))
        self.assertEqual((monthly[0]["date"], monthly[-1]["date"]), ("1997-01-31", "2026-10-30"))
        audit_path = files["monthly_audit.csv"]
        audit_data = gold.common.checked_bytes(REPO, audit_path, manifest["outputs"][audit_path])
        audit = list(csv.DictReader(io.StringIO(audit_data.decode())))
        nyse, _, _ = bt.load_sp500_daily(REPO, SP500_RUN_ID)
        junk_bytes = gold.common.checked_bytes(REPO, gold.common.US_JUNK, manifest["inputs"][gold.common.US_JUNK])
        junk = {row["date"]: float(row["junk_spread"])
                for row in csv.DictReader(io.StringIO(junk_bytes.decode())) if row["junk_spread"]}
        alignment = bt.ASSETS["GOLD"]["sp500_alignment"]
        matched = bt.align_sp500_drawdowns(monthly, nyse, alignment)
        self.assertEqual(len(matched), 358)
        self.assertEqual(len(audit), 358)
        for result, row in zip(matched, audit, strict=True):
            day = row["date"]
            with self.subTest(date=day):
                self.assertEqual(result["date"], day)
                self.assertLess(date.fromisoformat(day).weekday(), 5)
                expected_nyse = max(observed for observed, _ in nyse if observed < day)
                expected_junk = max(observed for observed in junk if observed < day)
                self.assertLess(result["sp500_signal_date"], day)
                self.assertLess(row["junk_observed_date"], day)
                self.assertEqual(result["sp500_signal_date"], expected_nyse)
                self.assertEqual(row["sp500_observed_date"], expected_nyse)
                self.assertEqual(row["junk_observed_date"], expected_junk)
                self.assertEqual(result["spread"], junk[expected_junk])


class TestNikkeiCli(unittest.TestCase):
    """니케이225 로더와 CLI를 임시 폴더의 합성 데이터로 검증한다."""

    def setUp(self):
        self.env = CliEnv(base=v14(0.05, 0.05, asset="NIKKEI225"))
        self.addCleanup(self.env.close)

    def assert_cli_rejected(self, message):
        r = self.env.run("--scenario", str(self.env.scenario), "--run-id", "20261205T000001Z")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn(message, r.stderr)
        self.assertEqual(list((self.env.dir / "results").iterdir()), [])

    def test_run_and_reproduce_with_both_manifest_hash_formats(self):
        man = json.loads(self.env.manifest.read_text())
        sha = man["outputs"][self.env.monthly_rel]["sha256"]
        for number, entry in enumerate(({"sha256": sha}, sha), start=1):
            with self.subTest(hash_type=type(entry).__name__):
                manifest = {"outputs": {self.env.monthly_rel: entry}}
                if isinstance(entry, dict):
                    manifest["run_id"] = self.env.RUN
                self.env.manifest.write_text(json.dumps(manifest))
                run_id = f"20261205T00000{number}Z"
                r = self.env.run("--scenario", str(self.env.scenario), "--run-id", run_id)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                directory = self.env.dir / "results" / f"backtest_test_{run_id}"
                info = json.loads((directory / "run.json").read_text(encoding="utf-8"))
                self.assertEqual(info["asset"], "NIKKEI225")
                self.assertEqual(info["input"]["data_file"], self.env.monthly_rel)
                self.assertEqual(info["input"]["data_sha256"], sha)
                self.assertEqual(info["input"]["months"], len(DATES))
                r = self.env.run("--reproduce", str(directory))
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertIn("재현 성공", r.stdout)

    def test_manifest_rejects_invalid_hashes_and_valid_but_mismatched_hash(self):
        man = json.loads(self.env.manifest.read_text())
        invalid = ("a" * 63, "a" * 65, "g" * 64, "A" * 64, "a" * 64 + "\n",
                   {"sha256": 1}, {"sha256": "a" * 63}, {}, None)
        for entry in invalid:
            with self.subTest(entry=entry):
                man["outputs"][self.env.monthly_rel] = entry
                self.env.manifest.write_text(json.dumps(man))
                self.assert_cli_rejected("SHA-256 형식 오류")
        man["outputs"][self.env.monthly_rel] = "0" * 64
        self.env.manifest.write_text(json.dumps(man))
        self.assert_cli_rejected("SHA-256 이 매니페스트와 다름")

    def test_manifest_rejects_wrong_run_id(self):
        man = json.loads(self.env.manifest.read_text())
        for run_id in ("20000102T000000Z", None):
            with self.subTest(run_id=run_id):
                man["run_id"] = run_id
                self.env.manifest.write_text(json.dumps(man))
                self.assert_cli_rejected("run_id 가 요청과 다름")

    def test_rejects_sp500tr_header_for_nikkei(self):
        raw = self.env.monthly.read_bytes().replace(b"nikkei225", b"sp500tr", 1)
        self.env.monthly.write_bytes(raw)
        man = json.loads(self.env.manifest.read_text())
        man["outputs"][self.env.monthly_rel] = hashlib.sha256(raw).hexdigest()
        self.env.manifest.write_text(json.dumps(man))
        self.assert_cli_rejected("monthly.csv 열 이름이 기대와 다름")

    def test_rejects_unregistered_asset(self):
        with self.assertRaisesRegex(bt.InputError, r"SP500TR.*NIKKEI225"):
            bt.load_monthly(self.env.dir, self.env.RUN, asset="NASDAQ")
        sc = json.loads(self.env.scenario.read_text())
        sc["asset"] = "NASDAQ"
        self.env.scenario.write_text(json.dumps(sc))
        self.assert_cli_rejected("지원 자산: SP500TR, NIKKEI225")


class TestCliV14(unittest.TestCase):
    """가상 자료 + 참가자 규칙 v1.4의 금리 5% 시나리오."""

    def setUp(self):
        self.env = CliEnv(base=v14(0.05, 0.05))

    def tearDown(self):
        self.env.close()

    def test_summary_status_column_aligns_with_js_and_mdd_labels(self):
        r = self.env.run("--scenario", str(self.env.scenario), "--run-id", "20261204T000001Z")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        header, *rows = r.stdout.splitlines()[1:]
        self.assertEqual(len(rows), len(NINE))

        def status_column(line, label):
            prefix = line[:line.index(label)]
            return len(prefix) + sum("가" <= char <= "힣" for char in prefix)

        for row in rows:
            self.assertEqual(status_column(row, "생존"), status_column(header, "상태"), row)
        self.assertEqual({row.split()[1] for row in rows}, set(NINE))

    def test_run_twice_same_outputs_and_reproduce(self):
        dirs = []
        for run_id in ("20261204T000001Z", "20261204T000002Z"):
            r = self.env.run("--scenario", str(self.env.scenario), "--run-id", run_id)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            dirs.append(self.env.dir / "results" / f"backtest_test_{run_id}")
        da, db = dirs
        for name in ("monthly_records.csv", "summary.csv", "scenario.json"):
            self.assertEqual((da / name).read_bytes(), (db / name).read_bytes(), name)
        ra, rb = (json.loads((d / "run.json").read_text(encoding="utf-8")) for d in dirs)
        self.assertEqual(ra["outputs"], rb["outputs"])
        self.assertEqual((ra["engine_version"], ra["participant_rules_version"]), ("1.7", "v1.4"))
        self.assertNotIn("sp500_signal_sha256", ra["input"])
        self.assertNotIn("sp500_signal_file", ra["input"])
        self.assertEqual(ra["asset"], "SP500TR")
        self.assertEqual(ra["assumptions"], bt.assumptions_for("2000-01"))
        js = next(a for a in ra["assumptions"] if a.startswith("JS 계열"))
        for phrase in ("미국 정크 스프레드", "앞선 날짜 중 최신 관측값", "장 마감 전에 공개"):
            self.assertIn(phrase, js)
        mdd = next(a for a in ra["assumptions"] if a.startswith("MDD 계열"))
        for phrase in ("각 전장 자체 지수", "시작 월(2000-01) 말", "월말 역사적 고점 대비 하락률", "같은 종가에 체결"):
            self.assertIn(phrase, mdd)
        self.assertTrue(any("이자" in a for a in ra["assumptions"]))
        rows = list(csv.DictReader(io.StringIO((da / "monthly_records.csv").read_text(encoding="utf-8"))))
        self.assertEqual(len(rows), 54)
        final = {x["participant"]: float(x["net_worth"]) for x in rows[-9:]}
        for who, values in FINAL_BY_RATE.items():
            self.assertAlmostEqual(final[who], values[1], delta=ROUND4, msg=who)
        for d in dirs:
            r = self.env.run("--reproduce", str(d))
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("재현 성공", r.stdout)

    def test_reproduce_detects_changed_rate(self):
        r = self.env.run("--scenario", str(self.env.scenario), "--run-id", "20261204T000001Z")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        d = self.env.dir / "results" / "backtest_test_20261204T000001Z"
        sc = json.loads((d / "scenario.json").read_text(encoding="utf-8"))
        sc["borrow_rate"] = 0.10
        (d / "scenario.json").write_text(json.dumps(sc, ensure_ascii=False))
        r = self.env.run("--reproduce", str(d))
        self.assertEqual(r.returncode, 1)
        self.assertIn("재현 실패", r.stdout)

    def test_reproduce_rejects_unexpected_sp500_signal_hash(self):
        run_id = "20261204T000001Z"
        result = self.env.run("--scenario", str(self.env.scenario), "--run-id", run_id)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        directory = self.env.dir / "results" / f"backtest_test_{run_id}"
        run_json = directory / "run.json"
        metadata = json.loads(run_json.read_text())
        metadata["input"]["sp500_signal_sha256"] = metadata["input"]["data_sha256"]
        run_json.write_text(json.dumps(metadata))
        result = self.env.run("--reproduce", str(directory))
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("SP500TR 신호 SHA-256: 기록과 불일치", result.stdout)

    def test_extreme_rate_stops_without_result_folder(self):
        env = CliEnv(base=v14(0, 1e308))
        try:
            r = env.run("--scenario", str(env.scenario), "--run-id", "20261204T000003Z")
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertIn("유한하지 않은 값", r.stderr)
            self.assertEqual(list((env.dir / "results").iterdir()), [])
        finally:
            env.close()


class TestSp500Quadratic(unittest.TestCase):
    """v1.5·v1.6의 월별 신호 재현 경로."""
    SP500_DATES = ("1997-01-31", "1997-02-28", "1997-03-31", "1997-04-30", "1997-05-30", "1997-06-30")
    SP500_PRICES = (100, 95, 100, 50, 100, 75)
    TARGET_DATES = ("1997-03-28", "1997-04-29", "1997-05-29", "1997-06-27")

    def fixture(self, asset, spreads=SPREADS):
        base = v14(0.05, 0.05, asset=asset, participant_rules_version="v1.5")
        base["participants"].append(WAITER)
        env = CliEnv(prices=(100, 105, 60, 112), spreads=spreads, dates=self.TARGET_DATES, base=base)
        self.addCleanup(env.close)
        source = env.write_monthly("SP500TR", SP500_RUN_ID, self.SP500_DATES, self.SP500_PRICES, (5,) * 6)
        return env, json.loads(env.scenario.read_text()), source

    def test_waiter_never_sells_on_recovery(self):
        sc = v14(participants=[WAITER])
        rows = months((100, 100, 300), (5, 5, 5))
        for row, drawdown in zip(rows, (0.0, -0.5, 0.0)):
            row["sp500_drawdown"] = drawdown
        records, _ = bt.run(sc, rows)
        self.assertEqual([rec["sell"] for rec in records], [0, 0, 0])
        self.assertEqual([rec["target_rr"] for rec in records], [0.30, -0.50, 0.30])
        self.assertEqual([rec["debt"] for rec in records], [0, 200, 0])
        self.assertEqual(records[-1]["stock"], records[-2]["stock"] * 3)
        self.assertLess(records[-1]["actual_rr"], records[-1]["target_rr"])
        del rows[-1]["sp500_drawdown"]
        with self.assertRaisesRegex(bt.InputError, "SP500TR 신호 자료에 대상 월"):
            bt.run(sc, rows)

    def test_non_us_uses_sp500_drawdown_in_the_same_calendar_month(self):
        for asset in ("NIKKEI225", "AMZN"):
            with self.subTest(asset=asset):
                env, sc, (rel, path, _) = self.fixture(asset)
                outputs, info, _ = bt.compute(env.dir, sc, for_reproduce=True)
                records = list(csv.DictReader(io.StringIO(outputs["monthly_records.csv"].decode())))
                waiter = by(records, WAITER["short"])
                self.assertEqual([row["date"] for row in waiter], list(self.TARGET_DATES))
                for row, expected in zip(waiter, (0.30, -0.50, 0.30, 0.10)):
                    self.assertAlmostEqual(float(row["target_rr"]), expected, places=12)
                local = by(records, "절제MDD")
                self.assertEqual(float(local[1]["target_rr"]), 0.30)
                self.assertEqual(float(local[2]["target_rr"]), -0.30)
                self.assertEqual(info["sp500_signal_file"], rel)
                self.assertEqual(info["sp500_signal_sha256"], hashlib.sha256(path.read_bytes()).hexdigest())

    def test_sp500_uses_the_same_drawdown_on_its_own_battlefield(self):
        env, sc, _ = self.fixture("SP500TR")
        sc.update(data_run_id=SP500_RUN_ID, start_month="1997-01")
        outputs, info, _ = bt.compute(env.dir, sc, for_reproduce=True)
        records = list(csv.DictReader(io.StringIO(outputs["monthly_records.csv"].decode())))
        rows, _, _ = bt.load_monthly(env.dir, SP500_RUN_ID)
        self.assertEqual(info["data_sha256"], info["sp500_signal_sha256"])
        self.assertEqual(
            [float(row["target_rr"]) for row in by(records, WAITER["short"])],
            [bt.target_rr(WAITER["signal"], {"sp500_drawdown": row["drawdown"]})
             for row in bt.add_drawdowns(rows)],
        )

    def test_reference_lookback_precedes_trading_period_and_can_be_set(self):
        env, sc, _ = self.fixture("AMZN")
        sc["start_month"] = "1997-04"
        sc["end_month"] = "1997-04"
        for start, expected in ((None, -0.50), ("1997-04", 0.30)):
            with self.subTest(start=start):
                signal = dict(WAITER["signal"])
                if start is not None:
                    signal["sp500_start_month"] = start
                sc["participants"] = [dict(WAITER, signal=signal)]
                outputs, _, _ = bt.compute(env.dir, sc, for_reproduce=True)
                records = list(csv.DictReader(io.StringIO(outputs["monthly_records.csv"].decode())))
                self.assertEqual(len(records), 1)
                self.assertEqual(float(records[0]["target_rr"]), expected)
        for start in ("1997-01", "1997-04"):
            assumptions = bt.assumptions_for("1997-05", sp500_start_month=start)
            self.assertEqual(assumptions[:-1], bt.assumptions_for("1997-05"))
            self.assertIn(f"{start} 월말", assumptions[-1])

    def test_rejects_signal_manifest_sha256_mismatch(self):
        env, sc, (rel, _, manifest) = self.fixture("AMZN")
        manifest.write_text(json.dumps({"run_id": SP500_RUN_ID, "outputs": {rel: "0" * 64}}))
        with self.assertRaisesRegex(bt.InputError, "SHA-256 이 매니페스트와 다름"):
            bt.compute(env.dir, sc, for_reproduce=True)

    def test_legacy_signal_cannot_be_used_for_a_new_run(self):
        env, _, _ = self.fixture("AMZN")
        result = env.run("--scenario", str(env.scenario))
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("sp500_alignment", result.stderr)
        self.assertEqual(list((env.dir / "results").iterdir()), [])

    def test_rejects_missing_signal_month_instead_of_truncating_or_filling(self):
        env, sc, _ = self.fixture("NIKKEI225")
        for indices, message in (((0, 1, 2, 3, 4), "끝 월 1997-06"),
                                 ((0, 1, 2, 4, 5), "월이 연속되지 않음")):
            with self.subTest(indices=indices):
                env.write_monthly("SP500TR", SP500_RUN_ID, [self.SP500_DATES[i] for i in indices],
                                  [self.SP500_PRICES[i] for i in indices], (5,) * len(indices))
                with self.assertRaisesRegex(bt.InputError, message):
                    bt.compute(env.dir, sc, for_reproduce=True)
        sc["participants"] = [dict(WAITER, signal=dict(WAITER["signal"], sp500_start_month="1997-04"))]
        env.write_monthly("SP500TR", SP500_RUN_ID, self.SP500_DATES, self.SP500_PRICES, (5,) * 6)
        with self.assertRaisesRegex(bt.InputError, "SP500TR 신호 자료에 대상 월 1997-03"):
            bt.compute(env.dir, sc, for_reproduce=True)

    def test_v16_preserves_v14_and_v15_participants_at_all_official_rates(self):
        for prefix, asset in (("us", "SP500TR"), ("nk225", "NIKKEI225"), ("amzn", "AMZN")):
            env, sc, _ = self.fixture(asset, spreads=(2, 6.75, 9, 4.25))
            for number in (1, 2, 3):
                with self.subTest(battlefield=prefix, rate=number):
                    filename = next(name for name in OFFICIAL_RESULTS[-12:] if name.startswith(f"backtest_{prefix}_r{number}_"))
                    official = json.loads((REPO / "results" / filename / "scenario.json").read_text())
                    new_scenario = dict(official, data_run_id=sc["data_run_id"], start_month=sc["start_month"])
                    outputs, _, new_summary = bt.compute(env.dir, new_scenario, for_reproduce=True)
                    self.assertCountEqual([p["participant"] for p in new_summary], NINE + [WAITER["short"], NUNCHI["short"]])
                    new_records = outputs["monthly_records.csv"].splitlines(keepends=True)

                    nine = v14(official["borrow_rate"], official["cash_rate"], asset=asset,
                               data_run_id=sc["data_run_id"], start_month=sc["start_month"])
                    ten = dict(nine, participant_rules_version="v1.5", participants=nine["participants"] + [WAITER])
                    for baseline in (nine, ten):
                        with self.subTest(baseline=baseline["participant_rules_version"]):
                            old_outputs, _, old_summary = bt.compute(env.dir, baseline, for_reproduce=True)
                            existing = {p["short"] for p in baseline["participants"]}
                            names = {name.encode() for name in existing}
                            legacy_rows = b"".join(row for row in new_records[1:] if row.split(b",", 2)[1] in names)
                            self.assertEqual(old_outputs["monthly_records.csv"], new_records[0] + legacy_rows)
                            # 기존 참가자끼리의 순위를 복원한 뒤 IRR·MDD를 포함한 모든 필드를 비교한다.
                            original = [dict(p) for p in new_summary if p["participant"] in existing]
                            self.assertEqual(old_summary, bt.rank_participants(original))


class TestDailySp500Signal(unittest.TestCase):
    def fixture(self, asset, dates, daily_rows):
        alignment = "prior_nyse_close" if asset in ("NIKKEI225", "HSI") else "same_session"
        sc = v14(asset=asset, participant_rules_version="v1.7", participants=[waiter_with_alignment(alignment)])
        env = CliEnv(prices=[100] * len(dates), spreads=[5] * len(dates), dates=dates, base=sc)
        self.addCleanup(env.close)
        source = env.write_sp500_daily(daily_rows)
        return env, bt.load_scenario(env.scenario), source

    def check_observations(self, asset, dates, daily_rows, observation_dates, drawdowns, targets):
        env, sc, _ = self.fixture(asset, dates, daily_rows)
        rows, _, _ = bt.load_monthly(env.dir, sc["data_run_id"], asset)
        daily, _, _ = bt.load_sp500_daily(env.dir, SP500_RUN_ID)
        alignment = sc["participants"][0]["signal"]["sp500_alignment"]
        matched = bt.align_sp500_drawdowns(rows, daily, alignment)
        self.assertEqual([row["sp500_signal_date"] for row in matched], observation_dates)
        for row, expected in zip(matched, drawdowns, strict=True):
            self.assertAlmostEqual(row["sp500_drawdown"], expected, places=12)

        output, info, _ = bt.compute(env.dir, sc)
        reader = csv.DictReader(io.StringIO(output["monthly_records.csv"].decode()))
        self.assertEqual(reader.fieldnames, bt.RECORD_COLUMNS)
        self.assertNotIn("sp500_signal_date", reader.fieldnames)
        for row, expected in zip(reader, targets, strict=True):
            self.assertAlmostEqual(float(row["target_rr"]), expected, places=12)
        self.assertEqual(info["sp500_alignment"], alignment)

    def test_asian_rebalance_excludes_us_close_on_same_day(self):
        self.check_observations(
            "NIKKEI225", ("2003-09-30", "2003-10-31"),
            [("2003-09-29", 100), ("2003-10-30", 75), ("2003-10-31", 125)],
            ["2003-09-29", "2003-10-30"], [0, -0.25], [0.30, 0.10],
        )

    def test_asian_rebalance_looks_back_past_us_holiday(self):
        # 1997-11-27은 미국 추수감사절이다.
        self.check_observations(
            "HSI", ("1997-10-31", "1997-11-28"),
            [("1997-10-30", 100), ("1997-11-26", 50), ("1997-11-28", 130)],
            ["1997-10-30", "1997-11-26"], [0, -0.50], [0.30, -0.50],
        )

    def test_asian_month_end_precedes_us_month_end(self):
        self.check_observations(
            "HSI", ("2003-09-30", "2003-10-30"),
            [("2003-09-29", 100), ("2003-10-29", 80), ("2003-10-30", 85), ("2003-10-31", 120)],
            ["2003-09-29", "2003-10-29"], [0, -0.20], [0.30, 0.172],
        )

    def test_us_signal_uses_month_end_close_and_only_monthly_observations_for_peak(self):
        self.check_observations(
            "SP500TR", ("2003-09-30", "2003-10-31"),
            [("2003-08-29", 150), ("2003-09-30", 100), ("2003-10-30", 180), ("2003-10-31", 75)],
            ["2003-09-30", "2003-10-31"], [0, -0.25], [0.30, 0.10],
        )

    def test_same_session_uses_previous_close_when_date_is_missing(self):
        self.check_observations(
            "AMZN", ("2003-09-30", "2003-10-31"),
            [("2003-09-29", 100), ("2003-10-30", 75)],
            ["2003-09-29", "2003-10-30"], [0, -0.25], [0.30, 0.10],
        )

    def test_no_eligible_nyse_date_stops_calculation(self):
        for asset, first_nyse in (("HSI", "2003-10-30"), ("SP500TR", "2003-10-31")):
            with self.subTest(asset=asset):
                env, sc, _ = self.fixture(asset, ("2003-10-30",), [(first_nyse, 100)])
                with self.assertRaisesRegex(bt.InputError, "사용 가능한 NYSE 거래일이 없음"):
                    bt.compute(env.dir, sc)

    def test_repeated_nyse_observation_stops_calculation(self):
        env, sc, _ = self.fixture("HSI", ("2003-09-30", "2003-10-31"), [("2003-09-29", 100)])
        with self.assertRaisesRegex(bt.InputError, "신호 거래일이 증가하지 않음"):
            bt.compute(env.dir, sc)

    def test_daily_manifest_hash_mismatch_stops_new_run(self):
        env, _, (rel, path, _) = self.fixture("AMZN", ("2003-09-30",), [("2003-09-30", 100)])
        path.write_bytes(path.read_bytes() + b"\n")
        result = env.run("--scenario", str(env.scenario))
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(f"SHA-256 이 매니페스트와 다름: {rel}", result.stderr)
        self.assertEqual(list((env.dir / "results").iterdir()), [])

    def test_daily_loader_rejects_invalid_dates_prices_and_order(self):
        env, _, _ = self.fixture("SP500TR", ("2003-09-30",), [("2003-09-30", 100)])
        cases = [
            ([], "비어 있음"),
            ([("20030930", 100)], "날짜 또는 열 형식 오류"),
            ([("2003-09-31", 100)], "날짜 또는 종가 형식 오류"),
            ([("2003-09-30", 100), ("2003-09-30", 101)], "오름차순"),
            ([("2003-09-30", 100), ("2003-09-29", 101)], "오름차순"),
        ]
        cases.extend(([("2003-09-30", price)], "유한한 양수") for price in ("nan", "inf", 0, -1))
        for rows, error in cases:
            with self.subTest(rows=rows), self.assertRaisesRegex(bt.InputError, error):
                env.write_sp500_daily(rows)
                bt.load_sp500_daily(env.dir, SP500_RUN_ID)

    def test_reproduce_checks_daily_signal_metadata_even_when_outputs_match(self):
        env, _, _ = self.fixture("SP500TR", ("2003-09-30",), [("2003-09-30", 100)])
        run_id = "20261209T000001Z"
        result = env.run("--scenario", str(env.scenario), "--run-id", run_id)
        self.assertEqual(result.returncode, 0, result.stderr)
        directory = env.dir / "results" / f"backtest_test_{run_id}"
        run_json = directory / "run.json"
        saved = run_json.read_text()
        expected = (("sp500_signal_sha256", "0" * 64, "SHA-256"),
                    ("sp500_signal_file", "monthly.csv", "파일"),
                    ("sp500_alignment", "prior_nyse_close", "정렬 방식"))
        result = env.run("--reproduce", str(directory))
        self.assertEqual(result.returncode, 0, result.stderr)
        for key, wrong, label in expected:
            self.assertIn(f"SP500TR 신호 {label}: 기록과 일치", result.stdout)
            for action in ("remove", "replace"):
                with self.subTest(key=key, action=action):
                    metadata = json.loads(saved)
                    if action == "remove":
                        del metadata["input"][key]
                    else:
                        metadata["input"][key] = wrong
                    run_json.write_text(json.dumps(metadata))
                    reproduced = env.run("--reproduce", str(directory))
                    self.assertEqual(reproduced.returncode, 1, reproduced.stderr)
                    self.assertIn(f"SP500TR 신호 {label}: 기록과 불일치", reproduced.stdout)
                    for name in ("monthly_records.csv", "summary.csv"):
                        self.assertIn(f"{name}: 재계산=일치, 저장본=일치", reproduced.stdout)
        self.assertIn("같은 종가에 체결한다고 가정한다", json.loads(saved)["assumptions"][-1])


class TestRateSchedule(unittest.TestCase):
    @staticmethod
    def segment(start, end, borrow=0.01, cash=0.05):
        return {"from": start, "to": end, "borrow_rate": borrow, "cash_rate": cash}

    def setUp(self):
        self.sc = v14(None, None, start_month="2006-11", rate_schedule=[
            self.segment("2006-10", "2006-12", 0.12, 0.24),
            self.segment("2007-01", None, 1.2, 0.6),
        ])

    def test_hand_calculated_cash_and_debt_across_both_duel_boundaries(self):
        # 주가 고정. 절제형은 순자산의 절반을 현금으로, 인내형은 순자산만큼을 부채로 보유한다.
        # 현금 이자는 12월 2%, 1·2월 5%, 부채 이자는 각각 1%, 10%를 전월 말 잔고에 적용한다.
        expectations = {
            "현금": ("restrained", 0.5, [Fraction(x) for x in ("200", "402", "612.05", "827.35125")]),
            "부채": ("patient", -1, [Fraction(x) for x in ("200", "398", "558.2", "702.38")]),
        }
        participants = [{"short": name, "name": name, "style": style, "signal": {"type": "fixed", "rr": rr}}
                        for name, (style, rr, _) in expectations.items()]
        for year in (2006, 2016):
            with self.subTest(year=year):
                dates = [f"{year}-11-30", f"{year}-12-31", f"{year + 1}-01-31", f"{year + 1}-02-28"]
                sc = dict(self.sc, start_month=dates[0][:7], participants=participants, rate_schedule=[
                    self.segment(f"{year}-10", f"{year}-12", 0.12, 0.24),
                    self.segment(f"{year + 1}-01", None, 1.2, 0.6),
                ])
                records, _ = bt.run(bt.validate_scenario(sc), months([100] * 4, [5] * 4, dates))
                for name, (_, rr, net_worths) in expectations.items():
                    rows = by(records, name)
                    self.assertEqual([row["date"] for row in rows], dates)
                    for row, net_worth in zip(rows, net_worths):
                        self.assertEqual(row["status"], "alive")
                        self.assertAlmostEqual(row["net_worth_before_income"], float(net_worth - 200), places=9)
                        self.assertAlmostEqual(row["net_worth"], float(net_worth), places=9)
                        self.assertAlmostEqual(row["stock"], float(net_worth * (1 - rr)), places=9)
                        self.assertAlmostEqual(row["cash"], float(net_worth / 2) if rr > 0 else 0, places=9)
                        self.assertAlmostEqual(row["debt"], float(net_worth) if rr < 0 else 0, places=9)

    def test_rate_jump_bankrupts_before_income_on_first_month_of_segment(self):
        # 12월 주식 400·부채 200. 1월 연 1800% → 월 150%로 부채 500, 순자산 −100.
        # 1월에 소득 200을 넣으면 살 수 있지만, 그 전에 파산한다. 현금 보유자는 계속 계산한다.
        participants = [p for p in self.sc["participants"] if p["short"] in ("신중", "용기")]
        investor = next(p for p in participants if p["short"] == "용기")
        investor["signal"]["rr"] = -1
        sc = dict(self.sc, start_month="2006-12", participants=participants, rate_schedule=[
            self.segment("2006-12", "2006-12", 0, 0),
            self.segment("2007-01", None, 18, 0),
        ])
        dates = ["2006-12-29", "2007-01-31", "2007-02-28"]
        records, summary = bt.run(bt.validate_scenario(sc), months([100] * 3, [5] * 3, dates))
        first, failed = by(records, "용기")
        self.assertEqual((first["stock"], first["debt"], first["net_worth"]), (400, 200, 200))
        self.assertEqual((failed["date"], failed["status"], failed["cum_income"]), (dates[1], "bankrupt", 200))
        self.assertEqual((failed["stock"], failed["debt"], failed["net_worth_before_income"]), (400, 500, -100))
        self.assertEqual((failed["target_rr"], failed["actual_rr"]), (None, None))
        self.assertEqual([r["date"] for r in by(records, "신중")], dates)
        self.assertEqual(summary[-1]["bankrupt_date"], dates[1])

    def test_constant_schedules_match_scalar_csv_bytes_and_sha256(self):
        for rate in (0, 0.01, 0.05, 0.10):
            with self.subTest(rate=rate):
                fixed = v14(rate, rate, start_month="2000-01", end_month="2000-06")
                scheduled = dict(fixed, borrow_rate=None, cash_rate=None, rate_schedule=[
                    self.segment("2000-01", "2000-02", rate, rate),
                    self.segment("2000-03", "2000-04", rate, rate),
                    self.segment("2000-05", "2000-06", rate, rate),
                ])
                baseline = bt.run(bt.validate_scenario(fixed), months(dates=DATES))
                for sc in (scheduled, dict(fixed, rate_schedule=None)):
                    actual = bt.run(bt.validate_scenario(sc), months(dates=DATES))
                    for to_csv, previous, current in zip((bt.records_csv, bt.summary_csv), baseline, actual):
                        expected, result = to_csv(previous), to_csv(current)
                        self.assertEqual(result, expected)
                        self.assertEqual(bt.sha256_bytes(result), bt.sha256_bytes(expected))

    def test_invalid_schedule_shapes_and_conflicting_rates_rejected(self):
        for schedule in ([], {}, "rate", [None], ["segment"]):
            with self.subTest(schedule=schedule), self.assertRaises(bt.InputError):
                bt.validate_scenario(dict(self.sc, rate_schedule=schedule))
        first, last = self.sc["rate_schedule"]
        for key in first:
            segment = {k: v for k, v in first.items() if k != key}
            with self.subTest(missing_key=key), self.assertRaises(bt.InputError):
                bt.validate_scenario(dict(self.sc, rate_schedule=[segment, last]))
        for borrow, cash in ((0, 0), (0, None), (None, 0)):
            with self.subTest(borrow=borrow, cash=cash), self.assertRaises(bt.InputError):
                bt.validate_scenario(dict(self.sc, borrow_rate=borrow, cash_rate=cash))
        for scalar in (v14(None, None), v14(None, None, rate_schedule=None)):
            with self.assertRaises(bt.InputError):
                bt.validate_scenario(scalar)

    def test_invalid_segment_periods_rejected(self):
        first, last = self.sc["rate_schedule"]
        invalid = {
            "overlap": [first, dict(last, **{"from": "2006-12"})],
            "gap": [first, dict(last, **{"from": "2007-02"})],
            "out of order": [dict(first, to="2007-03"), dict(last, **{"from": "2006-09"})],
            "from after to": [dict(first, to="2006-09"), last],
            "open middle": [dict(first, to=None), last],
            "starts too late": [dict(first, **{"from": "2006-12"}), last],
            "bad from month": [first, dict(last, **{"from": "2007-13"})],
            "bad to month": [dict(first, to="2006-13"), last],
            "non-string from": [dict(first, **{"from": None}), last],
            "non-string to": [dict(first, to=200612), last],
        }
        for case, schedule in invalid.items():
            with self.subTest(case=case), self.assertRaises(bt.InputError):
                bt.validate_scenario(dict(self.sc, rate_schedule=schedule))
        with self.assertRaises(bt.InputError):
            bt.validate_scenario(dict(self.sc, end_month="2007-02", rate_schedule=[first, dict(last, to="2007-01")]))

    def test_invalid_segment_rates_rejected(self):
        for key in ("borrow_rate", "cash_rate"):
            for value in (-0.01, float("nan"), float("inf"), float("-inf"), True, False, None, "0.01", 10 ** 400):
                with self.subTest(key=key, value=value), self.assertRaises(bt.InputError):
                    segment = dict(self.sc["rate_schedule"][0], **{key: value})
                    bt.validate_scenario(dict(self.sc, rate_schedule=[segment, self.sc["rate_schedule"][1]]))

    def test_runtime_requires_schedule_coverage_even_for_first_month(self):
        first, last = self.sc["rate_schedule"]
        sc = bt.validate_scenario(dict(self.sc, end_month=None, rate_schedule=[first, dict(last, to="2007-01")]))
        for dates, uncovered in ((["2006-09-29"], "2006-09"), (["2007-02-28"], "2007-02"),
                                 (["2007-01-31", "2007-02-28"], "2007-02")):
            with self.subTest(dates=dates), self.assertRaisesRegex(bt.InputError, uncovered):
                bt.run(sc, months(dates=dates))

    def test_cli_custom_results_dir_assumptions_and_reproduce(self):
        dates = ["2006-11-30", "2006-12-29", "2007-01-31", "2007-02-28"]
        env = CliEnv(dates=dates, base=self.sc)
        self.addCleanup(env.close)
        run_id = "20261207T000001Z"
        folder = f"backtest_test_{run_id}"
        with tempfile.TemporaryDirectory() as temp:
            outside = Path(temp)
            for option, output_dir in (("results/duel", env.dir / "results/duel"),
                                       (str(outside / "output"), outside / "output")):
                with self.subTest(results_dir=option):
                    args = ("--scenario", str(env.scenario), "--run-id", run_id, "--results-dir", option)
                    result = env.run(*args, cwd=outside)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertIn(str(Path(option) / folder), result.stdout)
                    directory = output_dir / folder
                    self.assertEqual(list(output_dir.iterdir()), [directory])
                    run = json.loads((directory / "run.json").read_text(encoding="utf-8"))
                    *base_assumptions, interest = run["assumptions"]
                    self.assertEqual(base_assumptions, bt.assumptions_for("2006-11"))
                    for phrase in ("rate_schedule", "월 t", "1-b", "연이율 ÷ 12", "전월 말", "첫 달"):
                        self.assertIn(phrase, interest)
                    result = env.run("--reproduce", str(directory), cwd=outside)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertIn("재현 성공", result.stdout)
                    result = env.run(*args, cwd=outside)
                    self.assertEqual(result.returncode, 1)
                    self.assertIn("결과 폴더가 이미 있음", result.stderr)

    def test_all_generated_duel_scenarios_validate_and_match_game_codes(self):
        from scripts import build_game

        directory = REPO / "scenarios" / "duel"
        paths = {p.stem: p for p in directory.glob("*.json")}
        battlefields = ("us", "nk225", "amzn", "hsi", "kospi", "gold")
        self.assertEqual(len(paths), 162)
        self.assertEqual(set(paths), {f"duel_{bf}_{combo}" for bf in battlefields
                                      for combo in build_game.COMBOS})
        changed = {"scenario_id", "description", "borrow_rate", "cash_rate", "rate_schedule"}
        rates = {"L": 0.01, "M": 0.05, "H": 0.10}
        for bf in battlefields:
            base = bt.load_scenario(directory.parent / f"{bf}_r1.json")
            periods = ((base["start_month"], "2006-12"), ("2007-01", "2016-12"), ("2017-01", None))
            for combo in build_game.COMBOS:
                scenario_id = f"duel_{bf}_{combo}"
                with self.subTest(scenario_id=scenario_id):
                    sc = bt.load_scenario(paths[scenario_id])
                    self.assertEqual(sc["scenario_id"], scenario_id)
                    self.assertEqual(sc["participant_rules_version"], "v1.7")
                    self.assertEqual([p["short"] for p in sc["participants"]], NINE + [WAITER["short"], NUNCHI["short"]])
                    self.assertEqual(sc["participants"][-1], NUNCHI)
                    alignment = "prior_nyse_close" if bf in ("nk225", "hsi", "kospi", "gold") else "same_session"
                    self.assertEqual(sc["participants"][-2], waiter_with_alignment(alignment))
                    for phrase in (*V17_DESCRIPTION_PHRASES, alignment):
                        self.assertIn(phrase, sc["description"])
                    self.assertEqual(sc["rate_schedule"], [self.segment(start, end, rates[code], rates[code])
                                                           for (start, end), code in zip(periods, combo)])
                    self.assertEqual(build_game.schedule_code(sc, scenario_id), combo)
                    self.assertEqual({k: v for k, v in sc.items() if k not in changed},
                                     {k: v for k, v in base.items() if k not in changed})


class TestV17ConfirmedData(unittest.TestCase):
    def load_confirmed_scenario(self, path):
        sc = bt.load_scenario(path)
        config = bt.ASSETS[sc["asset"]]
        monthly = config["monthly_rel"].format(run_id=sc["data_run_id"])
        sp500 = bt.ASSETS["SP500TR"]
        daily = sp500["daily_rel"].format(run_id=SP500_RUN_ID)
        if not all((REPO / rel).is_file() for rel in (monthly, daily)):
            self.skipTest("전장 월별 자료 또는 SP500TR 일별 확정 데이터가 이 컴퓨터에 없음")
        return sc

    def test_signal_date_on_every_confirmed_rebalance(self):
        cases = (("us", 358, "same_session"), ("amzn", 354, "same_session"),
                 ("nk225", 358, "prior_nyse_close"), ("hsi", 358, "prior_nyse_close"),
                 ("kospi", 358, "prior_nyse_close"))
        for prefix, count, alignment in cases:
            with self.subTest(battlefield=prefix):
                sc = self.load_confirmed_scenario(REPO / "scenarios" / f"{prefix}_r1.json")
                self.assertEqual(sc["participants"][-2], waiter_with_alignment(alignment))
                daily, _, _ = bt.load_sp500_daily(REPO, SP500_RUN_ID)
                monthly, _, _ = bt.load_monthly(REPO, sc["data_run_id"], sc["asset"])
                monthly = bt.select_period(monthly, sc["start_month"], sc["end_month"])
                rows = bt.align_sp500_drawdowns(monthly, daily, alignment)
                self.assertEqual(len(rows), count)
                for row in rows:
                    if alignment == "same_session":
                        self.assertEqual(row["sp500_signal_date"], row["date"])
                    else:
                        self.assertLess(row["sp500_signal_date"], row["date"])
                if prefix == "kospi":
                    nyse_dates = [day for day, _ in daily]
                    self.assertEqual([row["sp500_signal_date"] for row in rows],
                                     [nyse_dates[bisect_left(nyse_dates, row["date"]) - 1] for row in monthly])

    def compare_outputs(self, paths, results):
        v16 = {}
        for directory in results:
            metadata = json.loads((directory / "run.json").read_text())
            if metadata["participant_rules_version"] == "v1.6":
                v16[metadata["scenario_id"]] = directory

        waiter = WAITER["short"]
        for path in paths:
            with self.subTest(scenario=path.stem):
                sc = self.load_confirmed_scenario(path)
                baseline = v16[path.stem]
                if not (baseline / "monthly_records.csv").is_file():
                    self.skipTest("비교할 v1.6 월별 기록이 이 컴퓨터에 없음")
                outputs, info, _ = bt.compute(REPO, sc)
                for filename, after in outputs.items():
                    before = (baseline / filename).read_bytes()
                    if info["sp500_alignment"] == "same_session":
                        self.assertEqual(bt.sha256_bytes(after), bt.sha256_bytes(before), filename)
                    elif filename == "monthly_records.csv":
                        def without_waiter(data):
                            header, *rows = data.splitlines(keepends=True)
                            return header + b"".join(row for row in rows if row.split(b",", 2)[1] != waiter.encode())

                        self.assertEqual(bt.sha256_bytes(without_waiter(after)),
                                         bt.sha256_bytes(without_waiter(before)), filename)
                    else:
                        def participant_metrics(data):
                            rows = csv.DictReader(io.StringIO(data.decode()))
                            # 기다려전문가의 순위 이동에 따라 다른 참가자의 순위도 달라질 수 있다.
                            return {row["participant"]: {k: v for k, v in row.items() if k != "rank"}
                                    for row in rows if row["participant"] != waiter}

                        self.assertTrue(participant_metrics(after) == participant_metrics(before), filename)

    def test_official_outputs_match_v16_where_required(self):
        paths = [REPO / "scenarios" / f"{prefix}_r{rate}.json"
                 for prefix in ("us", "nk225", "amzn", "hsi") for rate in range(1, 4)]
        self.compare_outputs(paths, (REPO / "results").glob("backtest_*"))

    def test_duel_outputs_match_v16_where_required(self):
        directory = REPO / "scenarios" / "duel"
        paths = sorted(path for prefix in ("us", "nk225", "amzn", "hsi")
                       for path in directory.glob(f"duel_{prefix}_*.json"))
        self.assertEqual(len(paths), 108)
        self.compare_outputs(paths, (REPO / "results" / "duel").glob("backtest_*"))


class TestOfficialReproduce(unittest.TestCase):
    """기존 공식 결과 31건을 재현하고 각 파일의 해시를 비교한다."""

    def test_reproduce_official_results(self):
        def snapshot(directory):
            return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in directory.iterdir()}

        results = REPO / "results"
        for name in OFFICIAL_RESULTS:
            with self.subTest(result=name):
                directory = results / name
                if not (directory / "monthly_records.csv").is_file():
                    self.skipTest(f"{name}의 로컬 월별 기록이 없음")
                metadata = json.loads((directory / "run.json").read_text(encoding="utf-8"))
                recorded_input = metadata["input"]
                for key in ("data_file", "sp500_signal_file"):
                    if key in recorded_input and not (REPO / recorded_input[key]).is_file():
                        self.skipTest(f"{name}의 확정 데이터가 이 컴퓨터에 없음")
                before = snapshot(directory)
                listing = sorted(p.name for p in results.iterdir())
                r = subprocess.run([sys.executable, "-B", str(SCRIPT), "--reproduce", str(directory)],
                                   cwd=REPO, capture_output=True, text=True)
                self.assertEqual(snapshot(directory), before)
                self.assertEqual(sorted(p.name for p in results.iterdir()), listing)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertIn("재현 성공", r.stdout)
                self.assertIn(f"{recorded_input['data_file']}: 기록과 일치", r.stdout)
                if metadata["participant_rules_version"] in ("v1.5", "v1.6"):
                    self.assertIn("SP500TR 신호 SHA-256: 기록과 일치", r.stdout)
                    self.assertIn("SP500TR 신호 파일: 기록과 일치", r.stdout)
                    self.assertNotIn("SP500TR 신호 정렬 방식", r.stdout)
                else:
                    self.assertNotIn("SP500TR 신호 SHA-256", r.stdout)


if __name__ == "__main__":
    unittest.main()
