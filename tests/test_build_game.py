"""게임 「여덟 용사의 대결」 빌드(scripts/build_game.py) 시험.

실제 대결 결과(results/duel/)가 아직 없으므로 임시 폴더에 가짜 결과를 만들어 읽기·검산·조립을 확인한다.
가짜 결과는 이 시험 안에서만 쓰고 저장소에는 남기지 않는다.
"""
import csv
import io
import json
import re
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import build_game as bg  # noqa: E402

HEROES = bg.HEROES
DATES = ["1997-01-31", "2006-12-29", "2007-01-31", "2016-12-30", "2017-01-31", "2026-10-30"]


def write_fake_run(duel_dir, asset, code, final=None, bankrupt=None):
    """조합 하나의 가짜 결과 폴더. final: {참가자: 최종 순자산}, bankrupt: {참가자: 파산 월말 날짜}."""
    d = duel_dir / f"backtest_duel_{asset.lower()}_{code}_20261207T000000Z"
    d.mkdir(parents=True)
    rates = [bg.CODE_RATE[c] for c in code]
    sched = [{"from": f, "to": t, "borrow_rate": r, "cash_rate": r} for f, t, r in
             zip(["1997-01", "2007-01", "2017-01"], bg.SEG_TO, rates)]
    (d / "scenario.json").write_text(json.dumps({"scenario_id": f"duel_{code}", "asset": asset,
                                                 "borrow_rate": None, "cash_rate": None, "rate_schedule": sched}), encoding="utf-8")
    (d / "run.json").write_text(json.dumps({"run_id": "20261207T000000Z", "asset": asset}), encoding="utf-8")
    final = final or {h: 1000.0 * (i + 1) for i, h in enumerate(HEROES)}
    bankrupt = bankrupt or {}
    rows, monthly = [], []
    for h in HEROES:
        bdate = bankrupt.get(h)
        nw_path = [200.0 + i for i in range(len(DATES))]
        status = "alive"
        if bdate:
            k = DATES.index(bdate)
            nw_path = nw_path[:k] + [-50.0]
            final[h] = -50.0
            status = "bankrupt"
        else:
            nw_path[-1] = final[h]
        for i, v in enumerate(nw_path):
            last = i == len(nw_path) - 1
            monthly.append({"date": DATES[i], "participant": h,
                            "status": "bankrupt" if (bdate and last) else "alive",
                            "net_worth_before_income": v if (bdate and last) or i == 0 else v - 200 if v > 200 else v,
                            "net_worth": v, "actual_rr": "" if (bdate and last) else "0.0"})
        rows.append({"participant": h, "name": h, "status": status, "last_date": bdate or DATES[-1],
                     "final_net_worth": final[h], "cum_income": 200 * len(nw_path), "irr_annual": "",
                     "mdd": None, "max_debt": 0.0, "bankrupt_date": bdate or ""})
    # 순위·최대낙폭은 대시보드 읽기 함수로 월별 기록에서 다시 계산한 값을 순위표에 넣는다(검산 통과용).
    with (d / "monthly_records.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(monthly[0]))
        w.writeheader(); w.writerows(monthly)
    _, _, stats = bg.bd.read_monthly(d / "monthly_records.csv")
    ranked = bg.assign_ranks([{"hero": r["participant"], "status": r["status"], "final_nw": r["final_net_worth"],
                               "bankrupt": (r["bankrupt_date"] or "")[:7] or None, "row": r} for r in rows])
    with (d / "summary.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["rank", "participant", "name", "status", "last_date", "final_net_worth",
                                          "cum_income", "irr_annual", "mdd", "max_debt", "bankrupt_date"])
        w.writeheader()
        for x in ranked:
            r = dict(x["row"]); r["rank"] = x["rank"]; r["mdd"] = repr(stats[r["participant"]]["mdd"])
            w.writerow(r)
    return d


class BuildGameTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "docs").mkdir()
        shutil.copy(ROOT / "docs" / "index.html", self.tmp / "docs" / "index.html")
        self.duel = self.tmp / "results" / "duel"
        self.duel.mkdir(parents=True)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def run_main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = bg.main(list(argv), root=self.tmp)
        return code, out.getvalue() + err.getvalue()

    def embedded(self, path):
        html = path.read_text(encoding="utf-8")
        return json.loads(bg.re.search(r'id="rr-game">(.*?)</script>', html, bg.re.S).group(1))

    def test_no_results_stops(self):
        code, msg = self.run_main()
        self.assertEqual(code, 1)
        self.assertIn("대결 결과가 없음", msg)
        self.assertFalse((self.tmp / "docs" / "game.html").exists())

    def test_official_full_set(self):
        for c in bg.COMBOS:
            write_fake_run(self.duel, "SP500TR", c,
                           bankrupt={"용기": "2007-01-31", "인내MDD": "2016-12-30"} if c == "HHH" else None)
        code, msg = self.run_main()
        self.assertEqual(code, 0, msg)
        data = self.embedded(self.tmp / "docs" / "game.html")
        self.assertFalse(data["approx"])
        self.assertEqual([f["code"] for f in data["battlefields"]], ["SP500TR"])
        f = data["battlefields"][0]
        self.assertEqual(sorted(f["combos"]), sorted(bg.COMBOS))
        self.assertEqual(f["seg_end"], [1, 3, 5])
        hhh = {r["hero"]: r["rank"] for r in f["combos"]["HHH"]["ranking"]}
        # 게임 8명만, 화면 이름으로, 8명 안에서 다시 매긴 순위(공식 11명의 가짜 최종 순자산: 눈치가백단 11000 > 기다려전문가 10000 > 유연JS 8000 > 절제MDD 5000 > 신중 3000 > 성실 1000)
        self.assertEqual(hhh, {"눈치가백단": 1, "기다려전문가": 2, "유연": 3, "절제": 4, "신중": 5, "성실": 6, "인내": 7, "용기": 8})   # 인내(MDD)가 용기보다 늦게 파산
        self.assertEqual(sorted(f["combos"]["LLL"]["nw"]), sorted(bg.GAME_HEROES.values()))

    def test_four_battlefields_include_hsi(self):
        """4전장 × 27경로 = 108건이 모두 실리고, 항셍 소개 문구가 화면 틀에 있다."""
        fields = [("SP500TR", "1전장 미국", "미국의 시대"), ("NIKKEI225", "2전장 니케이225", "무력감의 시대"),
                  ("AMZN", "3전장 아마존", "베조스의 시대"), ("HSI", "4전장 항셍", "공회전의 시대")]
        dash = {"generated_utc": "2099-01-01T00:00:00Z", "runs": [],
                "battlefields": [{"code": c, "order": i, "title": t, "era": e} for i, (c, t, e) in enumerate(fields, 1)]}
        (self.tmp / "docs" / "index.html").write_text(
            '<script type="application/json" id="rr-data">' + bg.bd.embed_json(dash) + "</script>", encoding="utf-8")
        for asset, _, _ in fields:
            for c in bg.COMBOS:
                write_fake_run(self.duel, asset, c)
        code, msg = self.run_main()
        self.assertEqual(code, 0, msg)
        page = self.tmp / "docs" / "game.html"
        data = self.embedded(page)
        self.assertEqual([f["code"] for f in data["battlefields"]], [c for c, _, _ in fields])
        self.assertEqual(sum(len(f["combos"]) for f in data["battlefields"]), 108)
        self.assertEqual(data["battlefields"][3]["title"], "4전장 항셍")
        html = page.read_text(encoding="utf-8")
        for asset, _, _ in fields:
            self.assertRegex(html, rf'\b{asset}: "')              # FIELD_DESC
            self.assertRegex(html, rf"\b{asset}: \{{ icon:")      # FIELD_THEME

    def test_six_battlefields_include_gold(self):
        """6전장 × 27경로 = 162건이 실리고, 코스피·황금 소개·테마와 6칸 배치가 화면 틀에 있다."""
        fields = [("SP500TR", "1전장 미국", "미국의 시대"), ("NIKKEI225", "2전장 니케이225", "무력감의 시대"),
                  ("AMZN", "3전장 아마존", "베조스의 시대"), ("HSI", "4전장 항셍", "공회전의 시대"),
                  ("KOSPI", "5전장 코스피", "한국의 시대"), ("GOLD", "6전장 황금", "연금술의 시대")]
        dash = {"generated_utc": "2099-01-01T00:00:00Z", "runs": [],
                "battlefields": [{"code": c, "order": i, "title": t, "era": e} for i, (c, t, e) in enumerate(fields, 1)]}
        (self.tmp / "docs" / "index.html").write_text(
            '<script type="application/json" id="rr-data">' + bg.bd.embed_json(dash) + "</script>", encoding="utf-8")
        for asset, _, _ in fields:
            for c in bg.COMBOS:
                write_fake_run(self.duel, asset, c)
        code, msg = self.run_main()
        self.assertEqual(code, 0, msg)
        page = self.tmp / "docs" / "game.html"
        data = self.embedded(page)
        self.assertEqual([f["code"] for f in data["battlefields"]], [c for c, _, _ in fields])
        self.assertEqual(sum(len(f["combos"]) for f in data["battlefields"]), 162)
        self.assertEqual(data["battlefields"][4]["title"], "5전장 코스피")
        self.assertEqual((data["battlefields"][5]["title"], data["battlefields"][5]["era"]), ("6전장 황금", "연금술의 시대"))
        html = page.read_text(encoding="utf-8")
        for asset, _, _ in fields:
            self.assertRegex(html, rf'\b{asset}: "')              # FIELD_DESC
            self.assertRegex(html, rf"\b{asset}: \{{ icon:")      # FIELD_THEME
        desc = re.search(r'\bGOLD: "([^"]+)"', html).group(1)
        for word in ("XAU/USD", "배당", "이자", "1999~2001", "2000~2011", "2011~2015", "2020~2026"):
            self.assertIn(word, desc)
        self.assertNotRegex(desc, r"\d{3,}(?:[.,]\d+)?\s*(?:달러|USD|\$)")   # 금 가격 원값 없음
        self.assertRegex(html, r'\bGOLD: \{ icon: "🪙", col: "#e5b82e" \}')
        # 6칸 배치: 넓은 화면 6칸, 900px 이하 3칸(3×2), 560px 이하 2칸(2×3). 옛 5칸 배치는 남지 않는다.
        self.assertIn(".fields { display: grid; grid-template-columns: repeat(6, minmax(0, 1fr));", html)
        self.assertIn("@media (max-width: 900px) { .fields { grid-template-columns: repeat(3, minmax(0, 1fr)); } }", html)
        self.assertIn(".fields { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 6px; }", html)
        self.assertNotIn("repeat(5, minmax(0, 1fr))", html)
        # 전장 뽑기는 내장된 전장 목록 전체에서 고른다(전장 코드를 따로 적지 않음)
        self.assertIn("var list = DATA.battlefields.filter(", html)
        self.assertNotIn("라운드", html)
        self.assertNotIn("Round", html)

    def test_reskin_keeps_data(self):
        for c in bg.COMBOS:
            write_fake_run(self.duel, "SP500TR", c)
        self.assertEqual(self.run_main()[0], 0)
        page = self.tmp / "docs" / "game.html"
        before = bg.GAME_RE.search(page.read_text(encoding="utf-8")).group(1)
        shutil.rmtree(self.duel)                                  # 결과 폴더가 없어도 화면만 다시 입힐 수 있어야 한다
        code, msg = self.run_main("--reskin", "docs/game.html")
        self.assertEqual(code, 0, msg)
        html = page.read_text(encoding="utf-8")
        self.assertEqual(bg.GAME_RE.search(html).group(1), before)
        self.assertNotIn("__ASSET_", html)

    def test_reskin_refuses_approx(self):
        out = self.tmp / "preview.html"
        self.assertEqual(self.run_main("--approx-preview", str(out))[0], 0)
        shutil.copy(out, self.tmp / "docs" / "game.html")
        code, msg = self.run_main("--reskin", "docs/game.html")
        self.assertEqual(code, 1)
        self.assertIn("근사", msg)

    def test_coarse_positions(self):
        """act·mix 는 정해진 규칙의 글자만 남기고 원래 값은 남기지 않는다."""
        path = self.tmp / "m.csv"
        rows = [  # 날짜, 상태, 주식, 부채, 순자산, 매수, 매도
            ("1997-01-31", "alive", 260.0, 60.0, 200.0, 260.0, 0.0),     # 첫 달 → h, 130%
            ("1997-02-28", "alive", 700.0, 160.0, 540.0, 400.0, 0.0),    # 월급(200)보다 많이 삼 → b
            ("1997-03-31", "alive", 650.0, 100.0, 550.0, 0.0, 0.0),      # 안 사고 빚이 있었음 → r
            ("1997-04-30", "alive", 400.0, 0.0, 570.0, 0.0, 120.0),      # 팖 → s, 70%
            ("1997-05-30", "alive", 570.0, 0.0, 570.0, 150.0, 0.0),      # 월급 이하로 삼 → h
            ("1997-06-30", "bankrupt", 1.0, 9.0, -8.0, 0.0, 0.0),        # 파산 → -, .
        ]
        with path.open("w", encoding="utf-8", newline="") as fh:
            w = csv.writer(fh); w.writerow(["date", "participant", "status", "stock", "cash", "debt", "net_worth", "buy", "sell"])
            for d, st, stock, debt, nw, buy, sell in rows:
                w.writerow([d, "용기", st, stock, max(nw - stock + debt, 0), debt, nw, buy, sell])
        pos = bg.coarse_positions(path, [r[0][:7] for r in rows])
        self.assertEqual(pos["act"]["용기"], "hbrsh-")
        self.assertEqual(pos["mix"]["용기"], chr(48 + 13) + chr(48 + 13) + chr(48 + 12) + chr(48 + 7) + chr(48 + 10) + ".")
        # 실제 엔진은 파산 월 이후 행을 쓰지 않는다: 파산 이후 달은 '-' / '.' 로 채워야 한다.
        pos_early = bg.coarse_positions(path, [r[0][:7] for r in rows] + ["1997-07", "1997-08"])
        self.assertEqual(pos_early["act"]["용기"], "hbrsh---")
        self.assertEqual(pos_early["mix"]["용기"], chr(48 + 13) + chr(48 + 13) + chr(48 + 12) + chr(48 + 7) + chr(48 + 10) + "...")
        # 생존 상태에서 개월 수가 부족하면 멈춰야 한다.
        path_short = self.tmp / "m_short.csv"
        with path_short.open("w", encoding="utf-8", newline="") as fh:
            w = csv.writer(fh); w.writerow(["date", "participant", "status", "stock", "cash", "debt", "net_worth", "buy", "sell"])
            for d, st, stock, debt, nw, buy, sell in rows[:-1]:
                w.writerow([d, "용기", st, stock, max(nw - stock + debt, 0), debt, nw, buy, sell])
        with self.assertRaises(bg.GameBuildError):
            bg.coarse_positions(path_short, [r[0][:7] for r in rows])
        # 첫 달 파산, 알 수 없는 상태, 파산 이후 중복 행은 멈춰야 한다.
        for bad_name, bad_rows, bad_dates in (
            ("m_first_bk.csv", [("1997-01-31", "bankrupt", 0.0, 1.0, -1.0, 0.0, 0.0)], ["1997-01"]),
            ("m_unknown.csv", [("1997-01-31", "other", 200.0, 0.0, 200.0, 200.0, 0.0)], ["1997-01"]),
            ("m_dup_bk.csv", rows + [("1997-07-31", "bankrupt", 1.0, 9.0, -8.0, 0.0, 0.0)], [r[0][:7] for r in rows] + ["1997-07"]),
        ):
            p = self.tmp / bad_name
            with p.open("w", encoding="utf-8", newline="") as fh:
                w = csv.writer(fh); w.writerow(["date", "participant", "status", "stock", "cash", "debt", "net_worth", "buy", "sell"])
                for d, st, stock, debt, nw, buy, sell in bad_rows:
                    w.writerow([d, "용기", st, stock, max(nw - stock + debt, 0), debt, nw, buy, sell])
            with self.assertRaises(bg.GameBuildError):
                bg.coarse_positions(p, bad_dates)

    def test_check_public_rejects_raw_values(self):
        for c in bg.COMBOS:
            write_fake_run(self.duel, "SP500TR", c)
        dash = bg.read_dashboard_data(self.tmp / "docs" / "index.html")
        game = bg.build_game(dash, bg.load_official(self.duel))
        lll = game["battlefields"][0]["combos"]["LLL"]
        lll["stock"] = {"성실": [1.0]}
        with self.assertRaises(bg.GameBuildError):
            bg.render(game)
        del lll["stock"]
        # ranking 내부 금지 필드·nw 비정수 원소 차단
        lll["ranking"][0]["debt"] = 12.3
        with self.assertRaises(bg.GameBuildError):
            bg.render(game)
        del lll["ranking"][0]["debt"]
        orig_nw0 = lll["nw"]["성실"][0]
        lll["nw"]["성실"][0] = {"stock": 1.0}
        with self.assertRaises(bg.GameBuildError):
            bg.render(game)
        lll["nw"]["성실"][0] = orig_nw0
        n = len(game["battlefields"][0]["dates"])
        heroes = list(bg.GAME_HEROES.values())
        for bad in ("1" * (n - 1), "z" * n, "1" * (n - 1) + "\n"):   # 길이·허용 문자·끝 줄바꿈
            lll["act"] = {h: "h" * n for h in heroes}
            lll["mix"] = {h: (bad if h == "성실" else ":" * n) for h in heroes}
            with self.assertRaises(bg.GameBuildError):
                bg.render(game)
        # act 와 mix 의 파산 표시 불일치·한쪽 누락 차단
        lll["act"] = {h: ("-" + "h" * (n - 1) if h == "성실" else "h" * n) for h in heroes}
        lll["mix"] = {h: ":" * n for h in heroes}
        with self.assertRaises(bg.GameBuildError):
            bg.render(game)
        del lll["act"]
        with self.assertRaises(bg.GameBuildError):
            bg.render(game)

    def test_missing_combo_stops(self):
        for c in bg.COMBOS[:-1]:
            write_fake_run(self.duel, "SP500TR", c)
        code, msg = self.run_main()
        self.assertEqual(code, 1)
        self.assertIn("1개 조합 없음", msg)

    def test_boundary_mismatch_stops(self):
        d = write_fake_run(self.duel, "SP500TR", "LMH")
        scen = json.loads((d / "scenario.json").read_text(encoding="utf-8"))
        scen["rate_schedule"][0]["to"] = "2007-06"
        (d / "scenario.json").write_text(json.dumps(scen), encoding="utf-8")
        code, msg = self.run_main()
        self.assertEqual(code, 1)
        self.assertIn("경계", msg)

    def test_summary_monthly_mismatch_stops(self):
        d = write_fake_run(self.duel, "SP500TR", "LLL")
        text = (d / "summary.csv").read_text(encoding="utf-8").replace(",9000.0,", ",9001.0,")
        (d / "summary.csv").write_text(text, encoding="utf-8")
        code, msg = self.run_main()
        self.assertEqual(code, 1)
        self.assertIn("불일치", msg)

    def test_approx_preview_never_in_docs(self):
        code, msg = self.run_main("--approx-preview", str(self.tmp / "docs" / "preview.html"))
        self.assertEqual(code, 1)
        self.assertFalse((self.tmp / "docs" / "preview.html").exists())

    def test_approx_preview_matches_fixed_rate_results(self):
        out = self.tmp / "preview.html"
        code, msg = self.run_main("--approx-preview", str(out))
        self.assertEqual(code, 0, msg)
        data = self.embedded(out)
        self.assertTrue(data["approx"])
        dash = bg.read_dashboard_data(self.tmp / "docs" / "index.html")
        for f in data["battlefields"]:
            for code_, rate in (("LLL", 0.01), ("MMM", 0.05), ("HHH", 0.10)):
                official = next(r for r in dash["runs"] if r["asset"] == f["code"] and r["borrow_rate"] == rate)
                # 공식 11명 순위에서 게임 8명의 앞뒤 순서가 그대로 유지되는지
                want = [bg.GAME_HEROES[x["short"]] for x in sorted(official["ranking"], key=lambda x: x["rank"])
                        if x["short"] in bg.GAME_HEROES]
                got = [x["hero"] for x in sorted(f["combos"][code_]["ranking"], key=lambda x: x["rank"])]
                self.assertEqual(got, want, f"{f['code']} {code_}")

    def test_assign_ranks_ties(self):
        rows = [{"hero": "a", "status": "alive", "final_nw": 5.0, "bankrupt": None},
                {"hero": "b", "status": "alive", "final_nw": 5.0, "bankrupt": None},
                {"hero": "c", "status": "bankrupt", "final_nw": -1.0, "bankrupt": "2001-02"},
                {"hero": "d", "status": "bankrupt", "final_nw": -9.0, "bankrupt": "2001-02"},
                {"hero": "e", "status": "bankrupt", "final_nw": -3.0, "bankrupt": "2000-12"}]
        ranks = {r["hero"]: r["rank"] for r in bg.assign_ranks(rows)}
        self.assertEqual(ranks, {"a": 1, "b": 1, "c": 3, "d": 3, "e": 5})


class PublishedGameTest(unittest.TestCase):
    """저장소의 docs/game.html(기본 빌드)이 6전장 × 27경로 = 162건과 대략 포지션을 모두 싣고 있는지."""
    PATH = ROOT / "docs" / "game.html"

    @classmethod
    def setUpClass(cls):
        cls.html = cls.PATH.read_text(encoding="utf-8")
        cls.data = json.loads(bg.GAME_RE.search(cls.html).group(1))

    def test_six_battlefields_162_official_runs(self):
        self.assertFalse(self.data["approx"])
        self.assertEqual([(f["code"], f["title"]) for f in self.data["battlefields"]],
                         [("SP500TR", "1전장 미국"), ("NIKKEI225", "2전장 니케이225"), ("AMZN", "3전장 아마존"),
                          ("HSI", "4전장 항셍"), ("KOSPI", "5전장 코스피"), ("GOLD", "6전장 황금")])
        self.assertEqual(sum(len(f["combos"]) for f in self.data["battlefields"]), 162)
        for f in self.data["battlefields"]:
            self.assertEqual(sorted(f["combos"]), sorted(bg.COMBOS), f["code"])
            for code, c in f["combos"].items():
                self.assertIn("act", c, f"{f['code']} {code}")
                self.assertIn("mix", c, f"{f['code']} {code}")
        bg.check_public(self.data)                                 # 공개 항목 외 원래 값이 섞이지 않음

    def test_offline_and_wording(self):
        self.assertIsNone(bg.bd.EXTERNAL_REF.search(self.html))
        self.assertNotRegex(self.html, r"(?i)https?://")
        for w in ("라운드", "Round"):
            self.assertNotIn(w, self.html)


if __name__ == "__main__":
    unittest.main()
