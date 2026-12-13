"""게임 「여섯 용사의 대결」 빌드(scripts/build_game.py) 시험.

실제 대결 결과(results/duel/)가 아직 없으므로 임시 폴더에 가짜 결과를 만들어 읽기·검산·조립을 확인한다.
가짜 결과는 이 시험 안에서만 쓰고 저장소에는 남기지 않는다.
"""
import base64
import csv
import hashlib
import io
import json
import re
import shutil
import subprocess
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
        # 게임 6명만, 화면 이름으로, 6명 안에서 다시 매긴 순위. 공식 11명의 가짜 최종 순자산은
        # 눈치가백단 11000 > 기다려전문가 10000 > 유연MDD 9000 > 유연JS 8000 > … > 절제MDD 5000 > … > 신중 3000 > 성실 1000.
        # 뺀 5명(JS 3명·기다려전문가·눈치가백단)이 앞에 있어도 6명 안에서는 유연(MDD)이 1위다.
        self.assertEqual(hhh, {"유연": 1, "절제": 2, "신중": 3, "성실": 4, "인내": 5, "용기": 6})   # 인내(MDD)가 용기보다 늦게 파산
        self.assertEqual(sorted(f["combos"]["LLL"]["nw"]), sorted(bg.GAME_HEROES.values()))
        # 화면의 유연은 유연MDD(주식추세맨)의 자료다: 가짜 결과에서 유연MDD 최종 순자산 9000, 유연JS 8000
        lll = {r["hero"]: r["final_nw"] for r in f["combos"]["LLL"]["ranking"]}
        self.assertEqual(lll["유연"], 9000.0)
        html = (self.tmp / "docs" / "game.html").read_text(encoding="utf-8")
        for name in bg.EXCLUDED_HEROES:
            self.assertNotIn(name, html)

    def test_six_hero_roster(self):
        """자체 신호 순혈 6용사: 고정 비중 3명 + 전장 자체 낙폭(*MDD) 3명. 전장 밖 신호(JS·S&P 500)를 보는 5명은 뺀다."""
        self.assertEqual(bg.GAME_HEROES, {"성실": "성실", "신중": "신중", "용기": "용기",
                                          "인내MDD": "인내", "절제MDD": "절제", "유연MDD": "유연"})
        self.assertEqual(sorted(bg.EXCLUDED_HEROES), sorted(set(HEROES) - set(bg.GAME_HEROES)))
        template = (ROOT / "scripts" / "game_template.html").read_text(encoding="utf-8")
        ids = re.findall(r'\{ id: "([^"]+)"', template)
        self.assertEqual(sorted(ids), sorted(bg.GAME_HEROES.values()))
        self.assertNotRegex(template, r"(?<![A-Za-z])(?:JS|MDD)(?![A-Za-z])")   # 화면에는 JS·MDD 꼬리표가 없다(JSON 은 제외)
        for word in ("S&P", "정크", "스프레드", "채권시장", "여덟", *bg.EXCLUDED_HEROES):
            self.assertNotIn(word, template)
        self.assertIn(".heroes { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr));", template)

    def test_check_public_rejects_wrong_roster_and_ranks(self):
        for c in bg.COMBOS:
            write_fake_run(self.duel, "SP500TR", c)
        dash = bg.read_dashboard_data(self.tmp / "docs" / "index.html")
        game = bg.build_game(dash, bg.load_official(self.duel))
        lll = game["battlefields"][0]["combos"]["LLL"]
        lll["ranking"][0]["rank"] = 2                                # 6명 안의 순위 규칙과 다름
        with self.assertRaises(bg.GameBuildError):
            bg.render(game)
        lll["ranking"][0]["rank"] = 1
        bg.render(game)
        lll["ranking"].append({"hero": "기다려전문가", "rank": 7, "status": "alive", "final_nw": 1.0, "bankrupt": None})
        with self.assertRaises(bg.GameBuildError):
            bg.render(game)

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
                  ("KOSPI", "5전장 코스피", "역동의 시대"), ("GOLD", "6전장 황금", "연금술의 시대")]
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
        self.assertIn("@media (max-width: 900px) { .fields { grid-template-columns: repeat(3, minmax(0, 1fr)); }", html)
        self.assertIn(".fields { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 6px; }", html)
        self.assertNotIn("repeat(5, minmax(0, 1fr))", html)
        # 전장 뽑기는 내장된 전장 목록 전체에서 고른다(전장 코드를 따로 적지 않음). 시즌2를 고르면 시즌2 전장 목록에서 고른다.
        self.assertIn("var all = FIELDS(), list = all.filter(", html)
        self.assertIn("function FIELDS() { return isS2() ? S2.battlefields : DATA.battlefields; }", html)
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
                # 공식 11명 순위에서 게임 6명의 앞뒤 순서가 그대로 유지되는지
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


def latest_duel_runs(duel_dir):
    """(전장, 조합) → 가장 최근 공식 대결 결과 폴더(build_game.load_official 과 같은 선택 규칙)."""
    latest = {}
    for d in sorted(duel_dir.glob("backtest_*")):
        if not (d / "summary.csv").exists():
            continue
        run = json.loads((d / "run.json").read_text(encoding="utf-8"))
        scen = json.loads((d / "scenario.json").read_text(encoding="utf-8"))
        key = (scen.get("asset") or run.get("asset"), bg.schedule_code(scen, d.name))
        if key not in latest or (run.get("run_id") or "") >= latest[key][0]:
            latest[key] = (run.get("run_id") or "", d)
    return {k: v[1] for k, v in latest.items()}


class PublishedGameTest(unittest.TestCase):
    """저장소의 docs/game.html(기본 빌드) 전수 점검: 6전장 × 27경로 × 6명 = 972쌍, 347,328 참가자-개월.

    - 순위(ranking)는 언제나 공개된 순위표(results/duel/*/summary.csv)와 대조한다.
    - 월별 순자산(nw)·대략 포지션(act·mix)은 월별 기록(monthly_records.csv, 업로드 안 함)이 있는 작업 컴퓨터에서만 대조한다
      (없으면 그 시험만 건너뛴다). 대조 계산은 build_game.py 를 거치지 않고 이 시험 안에서 따로 한다.
    """
    PATH = ROOT / "docs" / "game.html"
    DUEL = ROOT / "results" / "duel"
    FIELDS = [("SP500TR", "1전장 미국"), ("NIKKEI225", "2전장 니케이225"), ("AMZN", "3전장 아마존"),
              ("HSI", "4전장 항셍"), ("KOSPI", "5전장 코스피"), ("GOLD", "6전장 황금")]
    HERO_MAP = {"성실": "성실", "신중": "신중", "용기": "용기", "인내MDD": "인내", "절제MDD": "절제", "유연MDD": "유연"}

    @staticmethod
    def raw(row):
        return bg.bd.DISPLAY_NAME.get(row["participant"], row["participant"])   # 옛 이름(유연S 등)도 새 이름으로

    @classmethod
    def setUpClass(cls):
        cls.html = cls.PATH.read_text(encoding="utf-8")
        cls.data = json.loads(bg.GAME_RE.search(cls.html).group(1))
        cls.runs = latest_duel_runs(cls.DUEL)

    def test_six_battlefields_972_pairs(self):
        self.assertFalse(self.data["approx"])
        self.assertEqual([(f["code"], f["title"]) for f in self.data["battlefields"]], self.FIELDS)
        self.assertEqual(sum(len(f["combos"]) for f in self.data["battlefields"]), 162)
        heroes = sorted(self.HERO_MAP.values())
        pairs = months = 0
        for f in self.data["battlefields"]:
            self.assertEqual(sorted(f["combos"]), sorted(bg.COMBOS), f["code"])
            for code, c in f["combos"].items():
                for key in ("nw", "act", "mix"):
                    self.assertEqual(sorted(c[key]), heroes, f"{f['code']} {code} {key}")
                self.assertEqual(sorted(r["hero"] for r in c["ranking"]), heroes)
                pairs += len(c["nw"])
                months += sum(len(v) for v in c["nw"].values())
        self.assertEqual(pairs, 972)
        self.assertEqual(months, 347328)
        bg.check_public(self.data)                                 # 공개 항목 외 원래 값이 섞이지 않음, 6명 안 순위 규칙

    def test_ranking_matches_official_summaries(self):
        bad = []
        for f in self.data["battlefields"]:
            for code, c in f["combos"].items():
                d = self.runs[(f["code"], code)]
                with (d / "summary.csv").open(encoding="utf-8", newline="") as fh:
                    rows = [r for r in csv.DictReader(fh) if self.raw(r) in self.HERO_MAP]
                # 6명 안의 순위: 생존자는 최종 순자산 내림차순, 파산자는 늦게 파산한 순, 같으면 같은 순위
                alive = sorted((r for r in rows if r["status"] == "alive"), key=lambda r: -round(float(r["final_net_worth"]), 2))
                dead = sorted((r for r in rows if r["status"] != "alive"), key=lambda r: r["bankrupt_date"], reverse=True)
                want, prev, rank = {}, None, 0
                for i, r in enumerate(alive + dead, 1):
                    k = (r["status"], round(float(r["final_net_worth"]), 2) if r["status"] == "alive" else r["bankrupt_date"][:7])
                    rank = i if k != prev else rank
                    prev = k
                    want[self.HERO_MAP[self.raw(r)]] = (rank, r["status"], round(float(r["final_net_worth"]), 2),
                                                             (r["bankrupt_date"] or "")[:7] or None)
                got = {r["hero"]: (r["rank"], r["status"], r["final_nw"], r["bankrupt"]) for r in c["ranking"]}
                if got != want:
                    bad.append(f"{f['code']} {code}")
                ranks = sorted(v[0] for v in got.values())
                if ranks[0] != 1 or ranks[-1] > 6:
                    bad.append(f"{f['code']} {code} 순위 범위")
        self.assertEqual(bad, [])

    def test_positions_match_monthly_records(self):
        paths = {k: d / "monthly_records.csv" for k, d in self.runs.items()}
        if not all(p.exists() for p in paths.values()):
            self.skipTest("월별 기록(monthly_records.csv)은 작업 컴퓨터에만 있다")
        bad, checked = [], 0
        for f in self.data["battlefields"]:
            n = len(f["dates"])
            for code, c in f["combos"].items():
                by = {}
                with paths[(f["code"], code)].open(encoding="utf-8", newline="") as fh:
                    for r in csv.DictReader(fh):
                        if self.raw(r) in self.HERO_MAP:
                            by.setdefault(self.HERO_MAP[self.raw(r)], []).append(r)
                for hero, rows in by.items():
                    if [r["date"][:7] for r in rows] != f["dates"][:len(rows)]:
                        bad.append(f"{f['code']} {code} {hero} 날짜"); continue
                    nw, act, mix, prev_debt = [], [], [], 0.0
                    for i, r in enumerate(rows):
                        nw.append(int(round(round(float(r["net_worth"]), 2))))
                        if r["status"] == "bankrupt":
                            act.append("-"); mix.append("."); continue
                        stock, debt, total = float(r["stock"]), float(r["debt"]), float(r["net_worth"])
                        buy, sell = float(r["buy"] or 0), float(r["sell"] or 0)
                        act.append("h" if i == 0 else "s" if sell > 0 else "b" if buy > 200 * 1.001
                                   else "r" if buy == 0 and prev_debt > 0 else "h")
                        mix.append(chr(48 + max(0, min(40, int(round(stock / total * 10)) if total > 0 else 0))))
                        prev_debt = debt
                    pad = n - len(rows)
                    nw += [None] * pad; act += ["-"] * pad; mix += ["."] * pad
                    checked += n
                    for key, want in (("nw", nw), ("act", "".join(act)), ("mix", "".join(mix))):
                        if c[key][hero] != want:
                            bad.append(f"{f['code']} {code} {hero} {key}")
        self.assertEqual(bad, [])
        self.assertEqual(checked, 347328)

    def test_offline_and_wording(self):
        self.assertIsNone(bg.bd.EXTERNAL_REF.search(self.html))
        self.assertNotRegex(self.html, r"(?i)https?://")
        for w in ("라운드", "Round", *bg.EXCLUDED_HEROES):
            self.assertNotIn(w, self.html, w)
        text = re.sub(r"data:image/png;base64,[A-Za-z0-9+/=]+", "", self.html)   # 그림 자료(base64) 글자는 빼고 본다
        m = re.search(r"(?<![A-Za-z])(?:JS|MDD)(?![A-Za-z])", text)
        self.assertIsNone(m, m and text[max(0, m.start() - 40):m.end() + 40])



# main 의 v1.1 게임(docs/game.html)에 내장된 게임 자료(rr-game, 적립식 + 거치식 순혈 6용사)의 SHA-256.
# v2.2 게임 내장 자료는 v2.0과 같다.
GAME_PAYLOAD_SHA256 = "e1628fe03f9fcea75de8b47e27e0db592f9c0acc1dd1832e098caa51031dc924"


def _visible(src):
    """주석을 뺀 템플릿(화면에 나올 수 있는 글자와 코드)."""
    src = re.sub(r"/\*[\s\S]*?\*/", "", src)
    src = re.sub(r"<!--[\s\S]*?-->", "", src)
    return re.sub(r"(?m)^\s*//.*$|\s//\s.*$", "", src)


class GameV2NamingTest(unittest.TestCase):
    """v2.5: 화면 명칭 적립식·거치식, 버전 v2.5. 게임 수치는 main 과 같다."""
    TEMPLATE = ROOT / "scripts" / "game_template.html"
    PAGE = ROOT / "docs" / "game.html"

    def test_template_names_and_version(self):
        src = self.TEMPLATE.read_text(encoding="utf-8")
        self.assertIn("<title>Redundancy Ratio: 여섯 용사의 대결 v2.5</title>", src)
        self.assertIn('<span class="ver">v2.5</span>', src)
        self.assertNotIn("v1.1", src)
        self.assertIn('[[1, "적립식"], [2, "거치식"]]', src)
        self.assertIn('<span class="sbadge">거치식</span>', src)
        vis = _visible(src)
        for w in ("시즌1", "시즌2", "사회초년생", "은퇴자"):
            self.assertNotIn(w, vis)
        self.assertNotIn("시즌", re.sub(r"[A-Za-z_]*[Ss]eason[A-Za-z_0-9]*", "", vis))

    def test_courage_hurt2_embedded(self):
        png = (ROOT / "scripts/game_assets/hero_courage_hurt2.png").read_bytes()
        self.assertEqual(png[16:24], (120).to_bytes(4, "big") * 2)
        html = self.PAGE.read_text(encoding="utf-8")
        self.assertRegex(html, r'id: "용기", [^\n]*?img2: "data:image/png;base64,' +
                         re.escape(base64.b64encode(png).decode("ascii")) + '"')

    def test_published_page(self):
        if not self.PAGE.exists():
            self.skipTest("docs/game.html 없음")
        html = self.PAGE.read_text(encoding="utf-8")
        m = re.search(r'<script type="application/json" id="rr-game">([\s\S]*?)</script>', html)
        self.assertEqual(hashlib.sha256(m.group(1).encode("utf-8")).hexdigest(), GAME_PAYLOAD_SHA256)
        self.assertIn("v2.5", html)
        self.assertNotIn("v1.1", html)
        for w in ("라운드", "Round", "사회초년생", "은퇴자"):
            self.assertNotIn(w, html)
        self.assertNotRegex(html, r"(?i)https?://")
        self.assertNotRegex(html, r"<script[^>]*\bsrc\s*=")
        game = json.loads(m.group(1))
        self.assertEqual(sorted({r["hero"] for r in game["season2"]["battlefields"][0]["combos"]["LLL"]["ranking"]}),
                         sorted(["성실", "신중", "용기", "인내", "절제", "유연"]))


@unittest.skipUnless(shutil.which("node"), "경주 화면 검증에 Node.js 필요")
class GameLiveTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        proc = subprocess.run(["node", "tests/game_live_check.js"], cwd=ROOT, text=True,
                              capture_output=True, timeout=90)
        if proc.returncode:
            raise AssertionError(proc.stderr)
        cls.data = json.loads(proc.stdout)

    def test_field_start_before_collapsed_rules(self):
        self.assertEqual([mode["start"] for mode in self.data["prep"]],
                         ["시작 자산 0 · 매달 월급 200", "은퇴 자금 100,000 · 매달 생활비 250"])

    def test_pick_button_follows_selection(self):
        for mode in self.data["prep"]:
            self.assertEqual(mode["labels"], ["성실로 결정", "용기로 결정", "신중으로 결정",
                                               "인내로 결정", "절제로 결정", "유연으로 결정"])

    def test_talk_plan_all_pairs(self):
        self.assertEqual([(x["pairs"], x["up"], x["down"], x["max"]) for x in self.data["result"]],
                         [(4860, 23403, 16379, 22), (4860, 22031, 17836, 22)])

    def test_live_share_all_pairs(self):
        # 두 방식에서 한쪽과 양쪽이 파산한 달을 각각 검사했다.
        self.assertEqual([(x["one"], x["both"]) for x in self.data["result"]],
                         [(134028, 16686), (243220, 26460)])

    def test_rank_strip_quiet_draws(self):
        # 출발 때 공동 1위가 풀리면 나열 순서가 같아도 한 번 갱신한다.
        self.assertEqual(self.data["strips"], [33, 21])

    def test_pass_news_one_line_and_reason(self):
        ux = self.data["ux"]
        self.assertEqual(ux["news"], ["2000년 6월 — <b>유연</b> 1위 역전 · 용기보다 덜 하락"])
        self.assertEqual(ux["reasons"], ["<b>용기</b> 역전 · 유연보다 더 상승",
                                         "<b>유연</b> 역전 · 보합 · 용기 하락", "", ""])

    def test_both_bankrupt_reason_and_tie(self):
        win, draw = self.data["ux"]["verdicts"]
        self.assertIn("인내 승리 · 더 오래 생존", win)
        self.assertIn("용기 2009년 2월 파산 · 인내 2020년 3월 파산", win)
        self.assertIn("같은 달 파산 · 무승부", draw)
        self.assertNotIn("승리", draw)

    def test_courage_frame_only_on_normal_pose(self):
        ux = self.data["ux"]
        self.assertEqual(ux["portraits"], [[hero == "용기", False, False] for hero in ux["ids"]])

    def test_news_priority_and_bankruptcy(self):
        self.assertEqual(self.data["quotes"], ["H", "H", "down", "L", "L", "down", "dead", "H", "up"])

    def test_replay_switch_and_reset(self):
        self.assertTrue(self.data["replay"])

    def test_hero_lines_all_paths(self):
        # v2.3: 용사 선은 양수이고 파산 전 달에서 끝난다. 비교 눈금 세로 폭(자릿수)은 지수만보다 조금 넓다.
        # v2.3.1: 두 선만 볼 때(duel) 눈금은 두 용사 선에만 맞춘다.
        self.assertEqual(self.data["chart"]["lines"], [
            {"paths": 972, "stops": 54, "pairs": 4860, "idx": 3.56, "duel": 3.98},
            {"paths": 972, "stops": 157, "pairs": 4860, "idx": 3.56, "duel": 4.01}])

    def test_chart_draws_and_mode_switch(self):
        d = self.data["chart"]["draws"]
        # 지수 한 선과 용사 두 선 순서. 아마존 LLL 용기·인내는 둘 다 파산한다.
        self.assertEqual((d["1"]["dashes"], d["1"]["arcs"], d["1"]["bj"], d["1"]["mult"]),
                         ([0, 2], [2, 0], [43, 45], [1, 0]))
        self.assertEqual(d["1"]["ticksTop"], ["500k", "20k"])
        # 항셍 MHL 인내·신중은 한 명만 파산하고 가장 낮은 값 1.19가 눈금에 들어온다.
        self.assertEqual((d["2"]["dashes"], d["2"]["arcs"], d["2"]["bj"], d["2"]["low"]),
                         ([0, 1], [2, 1], [309, -1], 1.19))
        self.assertEqual(d["2"]["ticks"][0], "1")
        self.assertEqual(d["toggle"], [["idx", "두 용사 비교", 1], ["cmp", "전장 지수 보기", 2],
                                        ["idx", "두 용사 비교", 1]])
        self.assertEqual(d["stored"], 0)

    def test_index_only_view_unchanged(self):
        # v2.3.1: 「지수만」 그리기 호출 144번의 SHA-256이 v2.3 템플릿(main 1cc9a63)에서 잰 값과 같다.
        self.assertEqual(self.data["chart"]["idxPrint"],
                         {"draws": 144, "sha256": "7ca0a8109da9a917840668d9ed94908bfacf5098c9f4cda4c1c244d9f3dfab2f"})

    def test_skulls_stay_and_labels_fit(self):
        k = self.data["chart"]["skulls"]
        # 닷 QA(v2.3 fix1): 아마존 LLL 용기·인내, 첫 10년 직후 인내 해골이 자기 점선 끝, 이름표는 바로 위
        self.assertEqual(k["case1"], {"i": 115, "skullOnEnd": True, "labelGap": 14})
        # 375px 거치식 니케이225 LLL 용기·유연 2026-04: 이름표 윗변이 차트 안(지수만·두 선)
        self.assertEqual(len(k["case2"]), 2)
        self.assertTrue(all(y >= 0 for y in k["case2"]), k["case2"])
        # 두 방식·전 전장·LLL/HHH/LMH·30쌍·두 시점·두 보기
        self.assertEqual((k["draws"], k["pairSkulls"]), (4323, 374))
        self.assertEqual((k["off"], k["out"], k["overlap"], k["onSkull"]), (0, 0, 0, 0))
        # v2.3.1: 지수가 꺼져 있으면 나·컴퓨터 해골만(다른 용사 해골 0)
        self.assertEqual((k["duelSkulls"], k["duelOthers"]), (374, 0))

    def test_retiree_steady_talk(self):
        t = self.data["chart"]["talk2"]
        self.assertEqual(t["replaced"], ["H", "down", "idle", "top", "up"])
        self.assertEqual(t["s1Bad"], 8)


class GameV23TemplateTest(unittest.TestCase):
    """v2.4.1: 차트 전환은 저장·타이머·화면 효과를 늘리지 않고, 안 쓰는 코드는 지웠다."""
    SRC = (ROOT / "scripts" / "game_template.html").read_text(encoding="utf-8")

    def test_removed_unused_code(self):
        for w in (".speaker", ".roller.big", ".flash-L", "@keyframes party", ".dcard.stress", "hitAt"):
            self.assertNotIn(w, self.SRC)

    def test_chart_mode_is_not_saved(self):
        self.assertIn('var CHART_MODE = "idx";', self.SRC)
        self.assertEqual(self.SRC.count('id="chartToggle"'), 1)
        self.assertNotIn("SHOW_IDX", self.SRC)
        self.assertNotIn("cmIdx", self.SRC)
        self.assertIn('id="chartHead"', self.SRC)
        self.assertEqual(len(re.findall(r"setStored\(", self.SRC)), 5)   # v2.2와 같음(정의 1 + 저장·소리·방식 4)
        body = self.SRC.split("function drawChart(i) {")[1].split("function speak(")[0]
        for w in ("setTimeout", "setInterval", "later(", "every(", "flash(", "shake(", "setStored", "S."+"stage"):
            self.assertNotIn(w, body)
        head = self.SRC.split("var CHART_MODE")[1].split("function tugHTML(")[0]
        for w in ("setTimeout", "setInterval", "later(", "every(", "setStored", "localStorage"):
            self.assertNotIn(w, head)


class GameV25MobileRetireeCardTest(unittest.TestCase):
    """v2.5: 560px 이하 거치식 카드는 위 세 줄을 적립식 카드와 같게 두고, 비상금 게이지와 생활비 줄을 카드 폭 한 줄로 압축한다."""
    SRC = (ROOT / "scripts" / "game_template.html").read_text(encoding="utf-8")

    def _block(self, width):
        start = self.SRC.index("@media (max-width: %dpx) {" % width)
        depth, i = 0, self.SRC.index("{", start)
        while True:
            c = self.SRC[i]
            depth += c == "{"
            depth -= c == "}"
            if depth == 0:
                return self.SRC[start:i + 1]
            i += 1

    def test_card_markup_groups_bucket_and_source(self):
        shell = self.SRC.split("function cardShell(id, who) {")[1].split("var cards = {")[0]
        self.assertIn('<div class="dfoot"><div class="dbk"><span class="bkl">🛟<span class="bkt"> 비상금</span></span>', shell)
        self.assertIn('<b class="bkv">0</b></div><div class="dwd"></div></div>', shell)
        self.assertEqual(shell.count("isS2()"), 1)     # 적립식 카드에는 묶음이 없다

    def test_wide_screens_unchanged(self):
        # 넓은 화면·561~850px: 묶음은 상자를 만들지 않고, 게이지 높이·카드 간격은 v2.4.4 그대로
        self.assertIn("  .dfoot { display: contents; }", self.SRC)
        self.assertIn("  .bkbar i { width: 7px; height: 10px; background: #26304a; }", self.SRC)
        self.assertIn("  .s2 .duel { row-gap: 18px; margin-bottom: 24px; }", self.SRC)
        mid = self._block(850)
        self.assertIn(".s2 .duel { row-gap: 22px; }", mid)
        self.assertNotIn("dfoot", mid)
        self.assertNotIn("body.s2 .dcard", mid)

    def test_mobile_retiree_card_compact(self):
        m = self._block(560)
        for rule in ("body.s2 .duel { row-gap: 12px; margin-bottom: 0; }",
                     "body.s2 .dcard { display: grid; grid-template-columns: 64px minmax(0, 1fr); column-gap: 11px; row-gap: 2px;",
                     "body.s2 .dinfo { display: contents; }",
                     "body.s2 .dpor { grid-column: 1; grid-row: 1 / span 3;",
                     "body.s2 .dtop, body.s2 .wealth, body.s2 .dsub { grid-column: 2; }",
                     "body.s2 .dfoot { grid-column: 1 / -1; display: flex;",
                     "body.s2 .bkbar i { height: 6px; }",
                     "body.s2 .dwd { flex: 1 1 0; min-width: 0; margin-top: 0; white-space: normal; }",
                     "body.s2 .event-badge { transform: translate(-50%, 50%);"):
            self.assertIn(rule, m)
        # 비상금 글자는 화면에서만 숨기고(읽기 도구에는 남김), 비상금 액수는 그대로 보인다(PM 결정 29번)
        self.assertIn("body.s2 .bkt { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%);", m)
        self.assertNotIn(".bkv", m)
        # 적립식 카드 규칙(초상화 64px·글자 크기)은 그대로다
        mid = self._block(850)
        self.assertIn(".dcard .dpor .por.lg { width: 64px; height: 64px; }", mid)
        self.assertIn(".dnw { font-size: 1.36rem; }", mid)
        # 화면 효과·저장·타이머를 늘리지 않는다
        for w in ("animation", "transition", "setStored", "localStorage"):
            self.assertNotIn(w, m.split("v2.5 거치식 카드 압축")[1].split(".roller {")[0])


if __name__ == "__main__":
    unittest.main()
