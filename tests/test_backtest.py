"""백테스트 엔진 v1.0 시험.

- 손계산 시험은 가상 자료 6개월(주가 100, 110, 88, 66, 99, 89.1 / 정크 스프레드 2, 6, 9, 7.5, 3, 3)로 한다.
  기대값은 계산기로 구한 값을 그대로 적었다(보고서 reports/2026-11-29_backtest_engine_v1.0.md 의 표와 같음).
- 실행(CLI) 시험은 임시 폴더에 가상 데이터 버전과 매니페스트를 만들어 한다. 실제 data/ 에는 쓰지 않는다.
- 실제 확정 데이터 시험은 읽기만 하고 결과 값은 출력하지 않는다(공식 실험은 Reviewer 검증 후).
"""

import copy
import csv
import hashlib
import importlib.util
import io
import json
import random
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "scripts" / "backtest.py"
SCENARIO = REPO / "scenarios" / "v1.0.json"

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

    def test_mdd_removes_income_effect(self):
        # 성실의 순자산은 200 → 1192.7 로 매달 늘지만, 수익률 기준 최대낙폭은 주가와 같은 40%
        recs, summ = bt.run(scenario(), months(dates=DATES))
        nws = [r["net_worth"] for r in by(recs, "성실")]
        self.assertEqual(nws, sorted(nws))
        self.assertAlmostEqual({x["participant"]: x for x in summ}["성실"]["mdd"], 0.4, places=12)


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
        for key, val in (("borrow_rate", 0.05), ("cash_rate", 0.01), ("transaction_cost", 0.001),
                         ("tax", 0.1), ("initial_assets", 100), ("asset", "NASDAQ"),
                         ("monthly_income", 0), ("start_month", "1997-13")):
            with self.assertRaises(bt.InputError, msg=key):
                bt.validate_scenario(scenario(**{key: val}))
        sc = scenario()
        sc["participants"][1]["short"] = "성실"
        with self.assertRaises(bt.InputError):
            bt.validate_scenario(sc)


class CliEnv:
    """가상 데이터 버전과 매니페스트를 가진 임시 저장소."""

    RUN = "20000101T000000Z"

    def __init__(self, prices=PRICES, spreads=SPREADS, dates=DATES):
        self.dir = Path(tempfile.mkdtemp(prefix="rr_bt_test_"))
        (self.dir / "scripts").mkdir()
        shutil.copy2(SCRIPT, self.dir / "scripts" / "backtest.py")
        (self.dir / "results").mkdir()
        vdir = self.dir / "data" / "processed" / "versions" / self.RUN
        vdir.mkdir(parents=True)
        body = "date,sp500tr,junk_spread\n" + "".join(
            f"{d},{p:.2f},{s:.2f}\n" for d, p, s in zip(dates, prices, spreads))
        (vdir / "monthly.csv").write_text(body)
        rel = f"data/processed/versions/{self.RUN}/monthly.csv"
        man = {"run_id": self.RUN, "outputs": {rel: {"sha256": hashlib.sha256(body.encode()).hexdigest()}}}
        (self.dir / "data" / "manifests").mkdir(parents=True)
        (self.dir / "data" / "manifests" / f"{self.RUN}.json").write_text(json.dumps(man))
        sc = scenario(data_run_id=self.RUN, start_month=dates[0][:7], scenario_id="test")
        self.scenario = self.dir / "scenario_test.json"
        self.scenario.write_text(json.dumps(sc, ensure_ascii=False))

    def run(self, *args):
        return subprocess.run([sys.executable, "-B", str(self.dir / "scripts" / "backtest.py"), *args],
                              cwd=self.dir, capture_output=True, text=True)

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
        p = self.env.dir / "data" / "processed" / "versions" / CliEnv.RUN / "monthly.csv"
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

    def test_unsupported_scenario_stops(self):
        sc = json.loads(self.env.scenario.read_text())
        sc["borrow_rate"] = 0.03
        self.env.scenario.write_text(json.dumps(sc))
        r = self.env.run("--scenario", str(self.env.scenario), "--run-id", "20261129T000001Z")
        self.assertEqual(r.returncode, 1)
        self.assertIn("borrow_rate", r.stderr)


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


if __name__ == "__main__":
    unittest.main()
