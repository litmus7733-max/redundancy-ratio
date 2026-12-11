"""시즌2(은퇴자·인출기, 기획안 B) 엔진 scripts/season2.py 단위 테스트.

- 합성 가격으로 한 달 계산 순서(첫 달 인출, 손실 월 버킷 우선, 투자계좌 청산, 파산 원인, 미지급, 이자, 인내형 전략 매도 0)를 확인한다.
- 첫 달 신중 검산치(S = 59,325, C = 25,425, D = 0, B = 15,000, N = 99,750)를 확인한다.
- scenarios/season2/ 180건이 make_scenarios() 와 바이트까지 같은지 확인한다.
- Dot 기획안 B 18경기 매트릭스(tests/fixtures/season2_b_matrix.json)와의 완전 일치는 확정 데이터가 있는 작업 컴퓨터에서만 돌린다.
"""
import io
import json
import math
import random
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))
import backtest as bt  # noqa: E402
import season2 as s2  # noqa: E402
import season2_prices as sp  # noqa: E402

FIXTURE = json.loads((REPO / "tests" / "fixtures" / "season2_b_matrix.json").read_text(encoding="utf-8"))
BY_SHORT = {p["short"]: p for p in s2.PARTICIPANTS}
PATIENT = [p["short"] for p in s2.PARTICIPANTS if p["style"] == "patient"]


def months_from(prices, start="1997-01"):
    y, m = int(start[:4]), int(start[5:7])
    out = []
    for p in prices:
        out.append({"date": f"{y:04d}-{m:02d}-28", "price": float(p), "spread": 0.0})
        m += 1
        if m > 12:
            y, m = y + 1, 1
    return out


def scenario(rate=0.05, participants=None):
    sc = s2.make_scenarios()["s2_us_r1.json"]
    sc = json.loads(json.dumps(sc))
    sc["borrow_rate"] = sc["cash_rate"] = rate
    if participants is not None:
        sc["participants"] = [BY_SHORT[s] for s in participants]
    return s2.validate_scenario(sc)


def state(stock=0.0, cash=0.0, debt=0.0, bucket=0.0, account_prev=None, paid=0.0):
    if account_prev is None:
        account_prev = stock + cash - debt
    return {"stock": stock, "cash": cash, "debt": debt, "bucket": bucket, "account_prev": account_prev, "paid": paid}


class TestSetupAndFirstMonth(unittest.TestCase):
    def test_setup_values(self):
        w0, w, b0 = s2.setup(scenario())
        self.assertEqual((w0, w, b0), (100000.0, 250.0, 15000.0))

    def test_prudence_first_month_step(self):
        w0, w, b0 = s2.setup(scenario())
        start = state(cash=w0 - b0, bucket=b0)
        new, rec = s2.season2_step(start, None, 0.3, "restrained", True, 0.05, w)
        exp = FIXTURE["first_month_prudence"]
        self.assertAlmostEqual(new["stock"], exp["stock"], places=6)
        self.assertAlmostEqual(new["cash"], exp["cash"], places=6)
        self.assertEqual(new["debt"], exp["debt"])
        self.assertEqual(new["bucket"], exp["bucket"])
        self.assertAlmostEqual(rec["net_worth"], exp["net_worth"], places=6)
        self.assertEqual((rec["paid_account"], rec["paid_bucket"], rec["living_sell"]), (250.0, 0.0, 0.0))
        self.assertFalse(rec["loss_month"])

    def test_prudence_first_month_via_run(self):
        """첫 달은 수익률·이자가 없다: 첫 달 가격과 금리가 무엇이든 같은 값."""
        for rate in (0.01, 0.10):
            records, _ = s2.run(scenario(rate, ["신중"]), months_from([123.0, 130.0]))
            r = records[0]
            self.assertAlmostEqual(r["stock"], 59325, places=6)
            self.assertAlmostEqual(r["cash"], 25425, places=6)
            self.assertEqual((r["debt"], r["bucket"]), (0.0, 15000.0))
            self.assertAlmostEqual(r["net_worth"], 99750, places=6)

    def test_first_month_all_heroes(self):
        records, summary = s2.run(scenario(0.05), months_from([100.0]))
        by = {r["participant"]: r for r in records}
        for short, ratio in (("성실", 1.0), ("신중", 0.7), ("용기", 1.3)):
            self.assertAlmostEqual(by[short]["stock"], 84750 * ratio, places=6)
        for short in ("성실", "용기"):
            self.assertAlmostEqual(by[short]["paid_account"], 250.0)
        # 첫 달 낙폭 0: MDD 계열은 고점(낙폭 0) 쪽 목표. 인내·절제 = 주식 70%, 유연 = 130%
        self.assertAlmostEqual(by["인내MDD"]["stock"], 84750 * 0.7, places=6)
        self.assertAlmostEqual(by["절제MDD"]["stock"], 84750 * 0.7, places=6)
        self.assertAlmostEqual(by["유연MDD"]["stock"], 84750 * 1.3, places=6)
        for r in records:
            self.assertEqual(r["bucket"], 15000.0)
            self.assertAlmostEqual(r["net_worth"], 99750, places=6)
        self.assertEqual({s["status"] for s in summary}, {"alive"})


class TestMonthOrder(unittest.TestCase):
    def test_returns_and_interest(self):
        st = state(stock=1000, cash=500, bucket=2000)
        new, rec = s2.season2_step(st, 1.1, 0.0, "patient", False, 0.12, 0.0)
        self.assertAlmostEqual(rec["account_before"], 1100 + 505)
        self.assertAlmostEqual(rec["net_worth_before"], 1100 + 505 + 2020)
        st = state(stock=1000, debt=300, bucket=0)
        _, rec = s2.season2_step(st, 1.0, 0.0, "patient", False, 0.12, 0.0)
        self.assertAlmostEqual(rec["account_before"], 1000 - 303)

    def test_normal_month_account_first_cash_then_stock(self):
        st = state(stock=1000, cash=100, bucket=500, account_prev=1000)
        new, rec = s2.season2_step(st, 1.0, 0.0, "patient", False, 0.0, 250.0)
        self.assertFalse(rec["loss_month"])
        self.assertEqual((rec["paid_account"], rec["paid_bucket"]), (250.0, 0.0))
        self.assertAlmostEqual(rec["living_sell"], 150.0)                      # 현금 100 먼저, 나머지 150만 매도
        self.assertEqual(new["bucket"], 500.0)

    def test_loss_month_bucket_first(self):
        st = state(stock=1000, cash=100, bucket=500, account_prev=1100)
        new, rec = s2.season2_step(st, 0.9, 0.3, "restrained", False, 0.0, 250.0)
        self.assertTrue(rec["loss_month"])
        self.assertEqual((rec["paid_account"], rec["paid_bucket"]), (0.0, 250.0))
        self.assertEqual(new["bucket"], 250.0)
        self.assertEqual(rec["living_sell"], 0.0)

    def test_loss_month_bucket_short_then_account(self):
        st = state(stock=1000, cash=0, bucket=100, account_prev=1100)
        new, rec = s2.season2_step(st, 0.9, 0.0, "patient", False, 0.0, 250.0)
        self.assertEqual((rec["paid_bucket"], rec["paid_account"]), (100.0, 150.0))
        self.assertAlmostEqual(rec["living_sell"], 150.0)
        self.assertEqual(new["bucket"], 0.0)

    def test_normal_month_account_short_then_bucket(self):
        """투자계좌에서는 순자산 한도까지만(생활비 목적 신규 차입 없음) 쓰고 나머지는 버킷."""
        st = state(stock=500, debt=400, bucket=1000, account_prev=50)
        new, rec = s2.season2_step(st, 1.0, -0.3, "patient", False, 0.0, 250.0)
        self.assertFalse(rec["loss_month"])
        self.assertAlmostEqual(rec["paid_account"], 100.0)
        self.assertAlmostEqual(rec["paid_bucket"], 150.0)
        self.assertAlmostEqual(new["bucket"], 850.0)

    def test_account_liquidation_repays_from_bucket(self):
        st = state(stock=100, debt=150, bucket=1000, account_prev=0)
        new, rec = s2.season2_step(st, 1.0, -0.3, "patient", False, 0.0, 250.0)
        self.assertIsNotNone(new)
        self.assertEqual(rec["liquidation_sell"], 100.0)
        self.assertEqual(rec["liquidation_repay"], 50.0)
        self.assertTrue(rec["loss_month"])
        self.assertEqual((rec["paid_bucket"], rec["paid_account"]), (250.0, 0.0))
        self.assertEqual((new["stock"], new["cash"], new["debt"]), (0.0, 0.0, 0.0))
        self.assertEqual(new["bucket"], 700.0)
        self.assertEqual(rec["net_worth"], 700.0)

    def test_bankrupt_before_withdrawal(self):
        st = state(stock=100, debt=2000, bucket=500)
        new, rec = s2.season2_step(st, 1.0, 0.0, "patient", False, 0.0, 250.0)
        self.assertIsNone(new)
        self.assertEqual((rec["status"], rec["cause"]), ("bankrupt", "pre_withdrawal"))
        self.assertEqual(rec["paid_account"] + rec["paid_bucket"], 0.0)

    def test_bankrupt_at_exactly_zero_after_withdrawal(self):
        st = state(cash=100, bucket=150)
        new, rec = s2.season2_step(st, 1.0, 0.3, "restrained", False, 0.0, 250.0)
        self.assertIsNone(new)
        self.assertEqual((rec["cause"], rec["net_worth"], rec["unpaid"]), ("after_withdrawal", 0.0, 0.0))

    def test_unpaid_living_cost(self):
        st = state(cash=50, bucket=150)
        new, rec = s2.season2_step(st, 1.0, 0.3, "restrained", False, 0.0, 250.0)
        self.assertIsNone(new)
        self.assertEqual((rec["cause"], rec["unpaid"]), ("after_withdrawal", 50.0))

    def test_patient_keeps_stock_restrained_sells(self):
        st = state(stock=1000, cash=0, bucket=0, account_prev=900)
        _, pat = s2.season2_step(st, 1.0, 0.3, "patient", False, 0.0, 0.0)
        _, res = s2.season2_step(st, 1.0, 0.3, "restrained", False, 0.0, 0.0)
        self.assertEqual(pat["strategy_sell"], 0.0)
        self.assertAlmostEqual(res["strategy_sell"], 300.0)
        self.assertAlmostEqual(res["stock"], 700.0)

    def test_bucket_excluded_from_rebalance(self):
        st = state(stock=0, cash=1000, bucket=50000)
        new, rec = s2.season2_step(st, 1.0, 0.3, "restrained", False, 0.0, 0.0)
        self.assertAlmostEqual(new["stock"], 700.0)
        self.assertAlmostEqual(rec["actual_rr"], 0.3)


class TestRunInvariants(unittest.TestCase):
    def paths(self):
        rnd = random.Random(7)
        out = []
        for vol in (0.04, 0.09, 0.16):
            p, prices = 100.0, []
            for _ in range(240):
                prices.append(p)
                p *= math.exp(rnd.gauss(0.004, vol))
            out.append(prices)
        crash = [100.0] * 3 + [100 * 0.8 ** k for k in range(1, 15)] + [5.0] * 40
        out.append(crash)
        return out

    def test_invariants(self):
        for prices in self.paths():
            for rate in (0.01, 0.05, 0.10):
                sc = scenario(rate)
                records, summary = s2.run(sc, months_from(prices))
                per = {}
                for r in records:
                    per.setdefault(r["participant"], []).append(r)
                for short, rows in per.items():
                    for k, r in enumerate(rows):
                        if r["status"] == "bankrupt":
                            self.assertEqual(k, len(rows) - 1)
                            self.assertIn(r["cause"], s2.CAUSES)
                            continue
                        self.assertGreater(r["net_worth"], 0)
                        self.assertEqual(r["unpaid"], 0.0)
                        self.assertAlmostEqual(r["paid_account"] + r["paid_bucket"], 250.0, places=9)
                        self.assertFalse(r["cash"] > 0 and r["debt"] > 0)
                        self.assertAlmostEqual(r["account"] + r["bucket"], r["net_worth"], places=6)
                        if short in PATIENT:
                            self.assertEqual(r["strategy_sell"], 0.0)
                        if short == "용기":
                            self.assertEqual(r["strategy_sell"], 0.0)
                        if k > 0:                                              # 버킷 리필 없음(이자만 붙는다)
                            prev = rows[k - 1]["bucket"]
                            self.assertLessEqual(r["bucket"], prev * (1 + rate / 12) + 1e-9)
                for s in summary:
                    alive = s["status"] == "alive"
                    self.assertEqual(s["drained"], alive and 0 < s["final_net_worth"] < 20000)
                    self.assertEqual(bool(s["bankrupt_date"]), not alive)
                    self.assertEqual(s["unpaid_living"] > 0, s["bankrupt_cause"] == "after_withdrawal" and s["unpaid_living"] > 0)
                ranks = [s["rank"] for s in summary]
                self.assertEqual(ranks, sorted(ranks))

    def test_bankrupt_ranked_below_survivors_and_cell_format(self):
        crash = [100.0] * 3 + [1.0] * 12                                        # 한 달에 99% 폭락: 130% 용기는 인출 전에 바닥
        _, summary = s2.run(scenario(0.10), months_from(crash))
        by = {s["participant"]: s for s in summary}
        self.assertEqual((by["용기"]["status"], by["용기"]["bankrupt_cause"], by["용기"]["bankrupt_date"][:7]),
                         ("bankrupt", "pre_withdrawal", "1997-04"))
        self.assertEqual(by["신중"]["status"], "alive")                          # 현금 30% + 비상금으로 버틴다
        statuses = [s["status"] for s in summary]
        self.assertEqual(statuses, sorted(statuses, key=lambda x: x != "alive"))
        cells = {s["participant"]: s2.matrix_cell(s) for s in summary}
        self.assertTrue(str(cells["용기"]).startswith("×"))
        for s in summary:
            c = s2.matrix_cell(s)
            if s["status"] == "alive" and s["drained"]:
                self.assertTrue(c.startswith("~"))
            elif s["status"] == "alive":
                self.assertIsInstance(c, int)

    def test_csv_outputs(self):
        records, summary = s2.run(scenario(0.05), months_from([100, 90, 95, 120]))
        rec = s2.records_csv(records).decode("utf-8").splitlines()
        self.assertEqual(rec[0].split(","), s2.RECORD_COLUMNS)
        self.assertEqual(len(rec), 1 + 4 * 6)
        summ = s2.summary_csv(summary).decode("utf-8").splitlines()
        self.assertEqual(summ[0].split(","), s2.SUMMARY_COLUMNS)


class TestScenarios(unittest.TestCase):
    def test_files_match_generator(self):
        made = s2.make_scenarios()
        self.assertEqual(len(made), 180)
        self.assertEqual(sum(1 for k in made if k.startswith("duel/")), 162)
        base = REPO / "scenarios" / "season2"
        on_disk = sorted(str(p.relative_to(base)) for p in base.rglob("*.json"))
        self.assertEqual(on_disk, sorted(made))
        for rel, sc in made.items():
            self.assertEqual((base / rel).read_bytes(), s2.scenario_bytes(sc), rel)
            s2.validate_scenario(json.loads((base / rel).read_text(encoding="utf-8")))

    def test_same_data_runs_and_start_months_as_season1(self):
        for asset, prefix, run_id, start, _ in s2.FIELDS:
            s1 = REPO / "scenarios" / "duel" / f"duel_{prefix}_LLL.json"
            if not s1.is_file():
                continue
            sc1 = json.loads(s1.read_text(encoding="utf-8"))
            self.assertEqual((sc1["asset"], sc1["data_run_id"], sc1["start_month"]), (asset, run_id, start))
            sc2 = s2.make_scenarios()[f"duel/s2_duel_{prefix}_LLL.json"]
            self.assertEqual(sc2["rate_schedule"], sc1["rate_schedule"])

    def test_participants_are_six_pure_heroes(self):
        self.assertEqual([p["short"] for p in s2.PARTICIPANTS], list(s2.SEASON2_HEROES))
        s1 = json.loads((REPO / "scenarios" / "duel" / "duel_us_LLL.json").read_text(encoding="utf-8"))
        s1p = {p["short"]: p for p in s1["participants"]}
        for p in s2.PARTICIPANTS:
            self.assertEqual((p["style"], p["signal"]), (s1p[p["short"]]["style"], s1p[p["short"]]["signal"]), p["short"])

    def test_validation_rejects(self):
        good = s2.make_scenarios()["s2_us_r2.json"]
        bad_cases = []
        c = json.loads(json.dumps(good)); del c["season"]; bad_cases.append(c)
        c = json.loads(json.dumps(good)); c["borrow_rate"] = 0.10; bad_cases.append(c)
        c = json.loads(json.dumps(good)); c["participants"][0]["signal"] = {"type": "junk_spread"}; bad_cases.append(c)
        c = json.loads(json.dumps(good)); c["transaction_cost"] = 0.001; bad_cases.append(c)
        c = json.loads(json.dumps(good)); c["bucket_months"] = 500; bad_cases.append(c)
        c = json.loads(json.dumps(good)); c["season2_rules_version"] = "season2-A"; bad_cases.append(c)
        for c in bad_cases:
            with self.assertRaises(s2.InputError):
                s2.validate_scenario(c)

    def test_generate_writes_only_season2_folder(self):
        with tempfile.TemporaryDirectory() as d:
            n = s2.generate_scenarios(d)
            self.assertEqual(n, 180)
            tops = {p.relative_to(d).parts[:2] for p in Path(d).rglob("*") if p.is_file()}
            self.assertEqual(tops, {("scenarios", "season2")})

    def test_season1_scenarios_rejected(self):
        sc1 = json.loads((REPO / "scenarios" / "us_r1.json").read_text(encoding="utf-8"))
        with self.assertRaises(s2.InputError):
            s2.validate_scenario(sc1)


class TestFixture(unittest.TestCase):
    def test_fixture_shape_and_totals(self):
        games = FIXTURE["games"]
        self.assertEqual(len(games), 18)
        self.assertEqual({(g["asset"], g["rate"]) for g in games}, {(f[0], r) for f in s2.FIELDS for r in s2.RATES})
        surv = {h: 0 for h in FIXTURE["heroes"]}
        wins = {}
        for g in games:
            self.assertEqual(sorted(g["cells"]), sorted(FIXTURE["heroes"]))
            alive = {h: (int(v[1:]) if isinstance(v, str) and v.startswith("~") else v)
                     for h, v in g["cells"].items() if not (isinstance(v, str) and v.startswith("×"))}
            for h in alive:
                surv[h] += 1
            self.assertEqual(g["winner"], max(alive, key=alive.get))
            wins[g["winner"]] = wins.get(g["winner"], 0) + 1
        self.assertEqual(surv, {"성실": 18, "신중": 18, "용기": 8, "인내MDD": 13, "절제MDD": 17, "유연MDD": 17})
        self.assertEqual(wins, {"신중": 7, "인내MDD": 5, "용기": 3, "유연MDD": 3})


def _have_pinned_data():
    """6전장 확정 monthly.csv 가 모두 있어야 한다(매니페스트는 저장소에 있고, SHA-256 대조는 load_monthly 가 한다)."""
    return all((REPO / bt.ASSETS[asset]["monthly_rel"].format(run_id=run_id)).is_file()
               for asset, _, run_id, _, _ in s2.FIELDS)


def _have_price_csvs():
    """Dot 이 시즌1과 대조해 둔 6전장 가격 CSV(data/local/season2_prices/, Git 비추적)가 모두 있는가."""
    return all(sp.price_path(REPO, sp.DEFAULT_DIR, f[0]).is_file() for f in s2.FIELDS)


def _real_sources():
    """돌릴 수 있는 실데이터 경로: [(이름, prices_dir)] — 확정 monthly.csv 는 None."""
    out = []
    if _have_pinned_data():
        out.append(("monthly", None))
    if _have_price_csvs():
        out.append(("price_csv", sp.DEFAULT_DIR))
    return out


def _load_rows(sc, prices_dir):
    if prices_dir:
        rows, _, _ = sp.load_price_csv(REPO, prices_dir, sc["asset"])
    else:
        rows, _, _ = bt.load_monthly(REPO, sc["data_run_id"], asset=sc["asset"])
    return rows


@unittest.skipUnless(_real_sources(), "실데이터(확정 monthly.csv 또는 data/local/season2_prices/ 가격 CSV)가 이 컴퓨터에 없음")
class TestDotBMatrixRealData(unittest.TestCase):
    """공식 18경기(6전장 × 고정 금리 3)를 실데이터로 돌려 Dot 기획안 B 매트릭스와 칸마다 완전히 같은지 본다.
    확정 monthly.csv 와 검증된 가격 CSV 중 이 컴퓨터에 있는 것 모두로 확인한다."""

    def test_matrix(self):
        for name, prices_dir in _real_sources():
            with self.subTest(source=name):
                self._check_matrix(prices_dir)

    def _check_matrix(self, prices_dir):
        made = s2.make_scenarios()
        prefix = {f[0]: f[1] for f in s2.FIELDS}
        diffs = []
        for g in FIXTURE["games"]:
            sc = made[f"s2_{prefix[g['asset']]}_{g['rate']}.json"]
            with redirect_stdout(io.StringIO()):
                _, _, summary = s2.compute(REPO, sc, prices_dir=prices_dir)
            got = {s["participant"]: s2.matrix_cell(s) for s in summary}
            for hero, want in g["cells"].items():
                if got[hero] != want:
                    diffs.append(f"{g['asset']} {g['rate']} {hero}: {got[hero]} ≠ {want}")
            winner = next(s["participant"] for s in summary if s["rank"] == 1)
            if winner != g["winner"]:
                diffs.append(f"{g['asset']} {g['rate']} 승자: {winner} ≠ {g['winner']}")
        self.assertEqual(diffs, [])

    def test_first_month_prudence_real(self):
        sc = s2.make_scenarios()["s2_us_r1.json"]
        for name, prices_dir in _real_sources():
            with self.subTest(source=name):
                months = bt.select_period(_load_rows(sc, prices_dir), sc["start_month"], sc.get("end_month"))
                records, _ = s2.run(sc, months)
                r = next(x for x in records if x["participant"] == "신중" and x["date"] == months[0]["date"])
                self.assertAlmostEqual(r["stock"], 59325, places=6)
                self.assertAlmostEqual(r["cash"], 25425, places=6)
                self.assertAlmostEqual(r["debt"], 0, places=6)
                self.assertAlmostEqual(r["bucket"], 15000, places=6)
                self.assertAlmostEqual(r["net_worth"], 99750, places=6)


class TestPriceCsv(unittest.TestCase):
    """scripts/season2_prices.py: 가격 CSV 읽기 검사와 시즌2 엔진 연결(가짜 파일, 임시 폴더)."""

    def _write(self, root, asset, text):
        p = Path(root) / "prices" / f"{asset}.csv"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")

    def _months(self, n, start=(1997, 1)):
        import calendar
        y, m = start
        out = []
        for _ in range(n):
            out.append(f"{y:04d}-{m:02d}-{calendar.monthrange(y, m)[1]:02d}")
            m += 1
            if m == 13:
                y, m = y + 1, 1
        return out

    def test_load_ok(self):
        with tempfile.TemporaryDirectory() as d:
            ds = self._months(4)
            self._write(d, "SP500TR", "date,sp500tr\n" + "".join(f"{x},{100 + i}\n" for i, x in enumerate(ds)))
            rows, sha, rel = sp.load_price_csv(d, "prices", "SP500TR")
            self.assertEqual(len(rows), 4)
            self.assertEqual(rows[0]["price"], 100.0)
            self.assertTrue(all(r["spread"] == 0.0 for r in rows))
            self.assertEqual(len(sha), 64)
            self.assertEqual(rel, "prices/SP500TR.csv")

    def test_rejects_bad_files(self):
        ds = self._months(3)
        bad = {
            "헤더": "date,price\n" + "".join(f"{x},1\n" for x in ds),
            "음수": "date,gold\n" + f"{ds[0]},1\n{ds[1]},-2\n{ds[2]},3\n",
            "숫자": "date,gold\n" + f"{ds[0]},1\n{ds[1]},x\n{ds[2]},3\n",
            "nan": "date,gold\n" + f"{ds[0]},1\n{ds[1]},nan\n{ds[2]},3\n",
            "빠진 달": "date,gold\n" + f"{ds[0]},1\n{ds[2]},3\n",
        }
        for why, text in bad.items():
            with self.subTest(why=why), tempfile.TemporaryDirectory() as d:
                self._write(d, "GOLD", text)
                with self.assertRaises(bt.InputError):
                    sp.load_price_csv(d, "prices", "GOLD")
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(bt.InputError):
                sp.load_price_csv(d, "prices", "GOLD")             # 파일 없음
            with self.assertRaises(bt.InputError):
                sp.load_price_csv(d, "prices", "BTC")              # 모르는 전장

    def test_compute_records_price_source(self):
        """가격 CSV 로 돌린 결과는 run.json 에 data_source=price_csv 로 남고, 그대로 재현된다."""
        sc = s2.make_scenarios()["s2_gold_r2.json"]
        with tempfile.TemporaryDirectory() as d:
            ds = self._months(40)
            rnd = random.Random(7)
            p, lines = 100.0, []
            for x in ds:
                p *= 1 + rnd.uniform(-0.08, 0.08)
                lines.append(f"{x},{p!r}\n")
            self._write(d, "GOLD", "date,gold\n" + "".join(lines))
            outputs, info, summary = s2.compute(d, sc, prices_dir="prices")
            self.assertEqual(info["data_source"], "price_csv")
            self.assertEqual(info["data_file"], "prices/GOLD.csv")
            self.assertEqual(len(summary), 6)
            with redirect_stdout(io.StringIO()):
                final, _ = s2.write_result(d, s2.scenario_bytes(sc), sc, "20261211T000000Z",
                                           results_dir="out", prices_dir="prices")
                self.assertTrue(s2.reproduce(d, final))
            head = (Path(final) / "summary.csv").read_text(encoding="utf-8").splitlines()[1]
            self.assertTrue(head.startswith("1,"))                 # 순위는 시즌1처럼 정수 글자


@unittest.skipUnless(_have_price_csvs(), "검증된 6전장 가격 CSV(data/local/season2_prices/)가 이 컴퓨터에 없음")
class TestSeason1UnchangedWithPriceCsv(unittest.TestCase):
    """가격 CSV 로 시즌1 6용사를 다시 계산하면 공식 18건 × 6 = 108행, 대결 162건 × 6 = 972행이 글자까지 같다."""

    def test_official_and_duel(self):
        with redirect_stdout(io.StringIO()):
            off = sp.check_dir(REPO, sp.DEFAULT_DIR, "results")
            duel = sp.check_dir(REPO, sp.DEFAULT_DIR, "results/duel")
        self.assertEqual(off, (18, 108, []))
        self.assertEqual(duel, (162, 972, []))


if __name__ == "__main__":
    unittest.main()
