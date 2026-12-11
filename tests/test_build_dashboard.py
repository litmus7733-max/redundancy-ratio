"""대시보드 빌드 시험(scripts/build_dashboard.py).

실제 results/·data/ 는 건드리지 않는다. 임시 폴더에 엔진(scripts/backtest.py)으로 만든
가상 결과(가짜 지수, 파산자 포함)를 두고 빌드한다. 지수·스프레드 실제 값은 쓰지 않는다.
"""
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
import backtest  # noqa: E402
import build_dashboard  # noqa: E402
import season2  # noqa: E402
import season2_research  # noqa: E402

NODE = shutil.which("node")
DOM_CHECK = ROOT / "tests" / "dashboard_dom_check.js"


def data_block(html):
    m = re.search(r'<script type="application/json" id="rr-data">([\s\S]*?)</script>', html)
    if not m:
        raise AssertionError("내장 자료 블록(rr-data)이 없다")
    return m.group(1)


def run_dom_check(path, broken=False, mode=None):
    """tests/dashboard_dom_check.js 로 대시보드 스크립트를 실제로 실행해 점검 결과(JSON)를 받는다.
    mode: None(정상) / "nostorage"(localStorage 접근이 처음부터 막힌 브라우저)."""
    cmd = [NODE, str(DOM_CHECK), str(path)] + (["broken"] if broken else []) + ([mode] if mode else [])
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    if not p.stdout.strip():
        raise AssertionError(f"점검 스크립트 출력 없음(종료 {p.returncode}): {p.stderr[-2000:]}")
    return json.loads(p.stdout.strip().splitlines()[-1])


def fake_months(n=48):
    """오르다가 한 번 크게 빠지는 가상 지수(월말). 용기(−30%·매도 없음)가 파산하도록 급락을 넣는다."""
    price, out = 100.0, []
    for i in range(n):
        if i:
            price *= 0.15 if i == 20 else 1.02
        y, m = 2000 + i // 12, i % 12 + 1
        out.append({"date": f"{y}-{m:02d}-28", "price": price, "spread": 3.0 + (i % 10) * 0.7})
    return out


def load_scenario(name):
    return json.loads((ROOT / "scenarios" / name).read_text(encoding="utf-8"))


class DashboardFixture(unittest.TestCase):
    """임시 폴더에 가상 결과를 두고 빌드하는 공통 준비(시험 없음)."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "results").mkdir()
        (self.tmp / "reports").mkdir()
        self.result_dir = self.add_result(load_scenario("nk225_r2.json"), "test", "20990101T000000Z")
        (self.tmp / "reports" / "2099-01-01_nikkei225_pre_simulation_predictions.md").write_text(
            "# 「무력감의 시대(니케이225)」 사전 예측\n\n## 3. PM 사전 예측\n- **R2 (5%):** 용기 1위 라운드\n"
            "- **관전 포인트:** 용기 파산 주시\n\n## 4. Planner(네온) 사전 예측\n- **R1 (1%):** 다른 금리\n",
            encoding="utf-8")
        self._root = build_dashboard.ROOT
        build_dashboard.ROOT = self.tmp

    def tearDown(self):
        build_dashboard.ROOT = self._root
        shutil.rmtree(self.tmp)

    def add_result(self, scen, scenario_id, run_id):
        """엔진으로 가상 결과 폴더(run.json·scenario.json·summary.csv·monthly_records.csv)를 만든다."""
        months = [dict(row, sp500_drawdown=row["drawdown"]) for row in backtest.add_drawdowns(fake_months())]
        records, summary = backtest.run(scen, months)
        d = self.tmp / "results" / f"backtest_{scenario_id}_{run_id}"
        d.mkdir()
        (d / "scenario.json").write_text(json.dumps(scen, ensure_ascii=False), encoding="utf-8")
        summary_bytes, records_bytes = backtest.summary_csv(summary), backtest.records_csv(records)
        (d / "summary.csv").write_bytes(summary_bytes)
        (d / "monthly_records.csv").write_bytes(records_bytes)
        (d / "run.json").write_text(json.dumps({
            "run_id": run_id, "engine_version": "test", "scenario_id": scenario_id,
            "participant_rules_version": scen.get("participant_rules_version", "v1.4"),
            "asset": scen.get("asset", "SP500TR"), "created_utc": "2099-01-01T00:00:00Z",
            "input": {"first_month": "2000-01-28", "last_month": "2003-12-28", "months": 48},
            "outputs": {"monthly_records.csv": hashlib.sha256(records_bytes).hexdigest(),
                        "summary.csv": hashlib.sha256(summary_bytes).hexdigest()}}), encoding="utf-8")
        return d

    def add_decum_result(self, name="s2r_nk225_r2.json", run_id="20990101T000000Z"):
        """거치식 엔진(scripts/season2.py)으로 가상 거치식 연구용 결과 폴더를 만든다(11명, 가짜 지수)."""
        scen = season2_research.make_scenarios(ROOT)[name]
        months = [dict(row, sp500_drawdown=row["drawdown"]) for row in backtest.add_drawdowns(fake_months())]
        records, summary = season2.run(scen, months)
        d = self.tmp / "results" / "season2_research" / f"backtest_{scen['scenario_id']}_{run_id}"
        d.mkdir(parents=True)
        (d / "scenario.json").write_text(json.dumps(scen, ensure_ascii=False), encoding="utf-8")
        summary_bytes, records_bytes = season2.summary_csv(summary), season2.records_csv(records)
        (d / "summary.csv").write_bytes(summary_bytes)
        (d / "monthly_records.csv").write_bytes(records_bytes)
        (d / "run.json").write_text(json.dumps({
            "run_id": run_id, "season": 2, "research_version": "s2r-1.0", "engine_version": "s2-1.0",
            "scenario_id": scen["scenario_id"], "season2_rules_version": "season2-B", "participant_rules_version": "v1.7",
            "asset": scen["asset"], "created_utc": "2099-01-01T00:00:00Z",
            "input": {"first_month": "2000-01-28", "last_month": "2003-12-28", "months": 48},
            "outputs": {"monthly_records.csv": hashlib.sha256(records_bytes).hexdigest(),
                        "summary.csv": hashlib.sha256(summary_bytes).hexdigest()}}), encoding="utf-8")
        return d, summary

    def write_reflections(self, obj_or_text):
        p = self.tmp / "docs" / "reflections.json"
        p.parent.mkdir(exist_ok=True)
        p.write_text(obj_or_text if isinstance(obj_or_text, str) else json.dumps(obj_or_text, ensure_ascii=False),
                     encoding="utf-8")
        return p

    def build(self):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = build_dashboard.main(["--out", "docs/index.html"])
        self.stdout = out.getvalue()
        return code, err.getvalue()

    def embedded(self):
        html = (self.tmp / "docs" / "index.html").read_text(encoding="utf-8")
        return html, json.loads(data_block(html))


class BuildDashboardTest(DashboardFixture):

    def test_builds_with_monthly_and_bankruptcy(self):
        code, err = self.build()
        self.assertEqual(code, 0, err)
        html, data = self.embedded()
        self.assertEqual(len(data["runs"]), 1)
        run = data["runs"][0]
        self.assertEqual(run["asset"], "NIKKEI225")
        self.assertEqual(run["rate_label"], "5% 중금리")
        self.assertEqual(data["battlefields"][0]["title"], "2전장 니케이225")
        self.assertIsNotNone(run["monthly"])
        dead = [r for r in run["ranking"] if r["status"] != "alive"]
        self.assertTrue(dead, "가상 급락에서 파산자가 나와야 한다")
        for r in run["ranking"]:
            self.assertIsNotNone(r["avg_rr"] if r["status"] == "alive" else 0)
            series = run["monthly"]["series"][r["short"]]
            self.assertEqual(len(series["nw"]), len(run["monthly"]["dates"]))
        # 파산자의 순자산 선은 파산 달에서 끝난다
        for r in dead:
            nw = run["monthly"]["series"][r["short"]]["nw"]
            last = max(i for i, v in enumerate(nw) if v is not None)
            self.assertLessEqual(nw[last], 0)
            self.assertTrue(all(v is None for v in nw[last + 1:]))
        # 예측: 5% 항목과 같은 보고서의 관전 포인트만 붙고, 1% 항목은 붙지 않는다. '라운드'는 화면에 안 나온다.
        texts = [p["text"] for p in run["predictions"]]
        self.assertEqual(len(texts), 2, texts)
        self.assertNotIn("라운드", html)
        if NODE:   # 파산자(순자산 0 이하 값)가 있어도 선형·로그 차트가 오류 없이 그려진다
            self.assertEqual(run_dom_check(self.tmp / "docs" / "index.html")["errors"], [])

    def test_mismatch_with_summary_fails(self):
        # SHA-256 기록이 없는 결과에서도 월별 기록과 순위표의 값 대조로 잡아낸다
        rp = self.result_dir / "run.json"
        info = json.loads(rp.read_text(encoding="utf-8"))
        info.pop("outputs")
        rp.write_text(json.dumps(info), encoding="utf-8")
        p = self.result_dir / "summary.csv"
        rows = list(csv.reader(p.read_text(encoding="utf-8").splitlines()))
        rows[1][5] = str(float(rows[1][5]) + 1.0) if rows[1][5] else rows[1][5]
        p.write_text("\n".join(",".join(r) for r in rows) + "\n", encoding="utf-8")
        code, err = self.build()
        self.assertEqual(code, 1)
        self.assertIn("불일치", err)

    def test_without_monthly_records(self):
        (self.result_dir / "monthly_records.csv").unlink()
        code, err = self.build()
        self.assertEqual(code, 0, err)
        _, data = self.embedded()
        run = data["runs"][0]
        self.assertIsNone(run["monthly"])
        self.assertTrue(all(r["avg_rr"] is None and r["cagr"] is None for r in run["ranking"]))
        if NODE:   # 월별 기록이 없어도 화면이 멈추지 않고 안내를 보인다
            self.assertEqual(run_dom_check(self.tmp / "docs" / "index.html")["errors"], [])

    # ------------------------------------------------ 검산(run.json SHA-256·개월 수)

    def test_tampered_monthly_records_fails(self):
        p = self.result_dir / "monthly_records.csv"
        p.write_bytes(p.read_bytes() + b"\n")
        code, err = self.build()
        self.assertEqual(code, 1)
        self.assertIn("SHA-256", err)

    def test_month_count_mismatch_fails(self):
        p = self.result_dir / "run.json"
        info = json.loads(p.read_text(encoding="utf-8"))
        info["input"]["months"] = 47
        p.write_text(json.dumps(info), encoding="utf-8")
        code, err = self.build()
        self.assertEqual(code, 1)
        self.assertIn("개월", err)

    # ------------------------------------------------ 오프라인·외부 자원 없음

    def test_no_external_resources(self):
        code, err = self.build()
        self.assertEqual(code, 0, err)
        html, _ = self.embedded()
        self.assertNotRegex(html, r"<script[^>]*\bsrc\s*=")
        self.assertNotRegex(html, r"(?i)<link[^>]*\bhref\s*=")
        self.assertNotIn("cdn.", html)
        self.assertNotIn("fonts.googleapis", html)
        self.assertNotIn("new Chart(", html)        # Chart.js 같은 외부 라이브러리에 의존하지 않는다
        self.assertIsNone(build_dashboard.EXTERNAL_REF.search(html))
        self.assertNotIn("Round", html)

    def test_external_reference_pattern(self):
        bad = ['<script src="https://cdn.jsdelivr.net/npm/chart.js"></script>',
               "<link href='//fonts.googleapis.com/css2' rel=stylesheet>",
               "<style>@import url(https://x.example/a.css);</style>",
               '<img src=http://x.example/a.png>',
               "<div style=\"background:url('https://x.example/a.png')\">"]
        for s in bad:
            self.assertIsNotNone(build_dashboard.EXTERNAL_REF.search(s), s)
        for s in ['<button data-field="SP500TR">', "<canvas></canvas>", 'ctx.lineJoin = "round";']:
            self.assertIsNone(build_dashboard.EXTERNAL_REF.search(s), s)

    def test_script_breakout_in_text_is_escaped(self):
        nasty = "</script><!--<script>alert(1)</script> & 'q'"
        f = self.tmp / "reports" / "2099-01-01_nikkei225_pre_simulation_predictions.md"
        f.write_text(f.read_text(encoding="utf-8").replace("용기 파산 주시", nasty), encoding="utf-8")
        code, err = self.build()
        self.assertEqual(code, 0, err)
        html, data = self.embedded()
        block = data_block(html)
        for raw in ("</", "<!--", "<script"):
            self.assertNotIn(raw, block)
        enc = build_dashboard.embed_json({"t": "a\u2028b\u2029c</script>"})
        self.assertFalse(any(ch in enc for ch in ("\u2028", "\u2029", "<")))
        self.assertEqual(json.loads(enc)["t"], "a\u2028b\u2029c</script>")
        self.assertTrue(any(nasty in p["text"] for p in data["runs"][0]["predictions"]))
        self.assertEqual(html.count("</script>"), 4)   # 안전장치·자료·본문·최종 점검 스크립트 네 개뿐
        if NODE:
            self.assertEqual(run_dom_check(self.tmp / "docs" / "index.html")["errors"], [])

    # ------------------------------------------------ 브라우저 동작(Node.js로 실제 스크립트 실행)

    @unittest.skipUnless(NODE, "node 가 없어 스크립트 실행 점검을 건너뜀")
    def test_dom_render_all_controls(self):
        code, err = self.build()
        self.assertEqual(code, 0, err)
        res = run_dom_check(self.tmp / "docs" / "index.html")
        self.assertEqual(res["errors"], [])
        self.assertTrue(res["ok"])
        self.assertTrue(res["statusHidden"], res["statusText"])
        self.assertEqual(len(res["runs"]), 1)
        self.assertEqual(res["runs"][0]["months"], 48)
        self.assertEqual(res["runs"][0]["legend"], 11)
        self.assertTrue(res["runs"][0]["reflect"], "전장 소감 카드가 그려져야 한다")

    @unittest.skipUnless(NODE, "node 가 없어 스크립트 실행 점검을 건너뜀")
    def test_dom_broken_data_shows_error_not_loading(self):
        code, err = self.build()
        self.assertEqual(code, 0, err)
        res = run_dom_check(self.tmp / "docs" / "index.html", broken=True)
        self.assertEqual(res["errors"], [])
        self.assertFalse(res["statusHidden"])
        self.assertIn("표시하지 못했다", res["statusText"])
        self.assertNotIn("준비하는 중", res["statusText"])

    @unittest.skipUnless(NODE, "node 가 없어 스크립트 실행 점검을 건너뜀")
    def test_dom_without_local_storage(self):
        # localStorage 접근이 처음부터 막힌 브라우저에서도 오류 없이 그리고, 소감은 이 창에서 유지된다
        self.write_reflections({"NIKKEI225:5%": "기본 소감"})
        code, err = self.build()
        self.assertEqual(code, 0, err)
        res = run_dom_check(self.tmp / "docs" / "index.html", mode="nostorage")
        self.assertEqual(res["errors"], [])
        self.assertTrue(res["statusHidden"], res["statusText"])
        self.assertEqual(res["store"], 0)

    # ------------------------------------------------ 금리 0%·v1.0 제외

    def test_zero_rate_and_v1_0_results_excluded(self):
        self.add_result(load_scenario("v1.0.json"), "v1.0", "20990102T000000Z")          # 옛 v1.0 기록
        zero = load_scenario("nk225_r2.json")
        zero["scenario_id"], zero["borrow_rate"], zero["cash_rate"] = "nk225_r0", 0, 0   # 이름과 상관없이 금리 0%
        self.add_result(zero, "nk225_r0", "20990103T000000Z")
        code, err = self.build()
        self.assertEqual(code, 0, err)
        html, data = self.embedded()
        self.assertEqual([r["folder"] for r in data["runs"]], ["backtest_test_20990101T000000Z"])
        self.assertTrue(all(r["borrow_rate"] > 0 for r in data["runs"]))
        self.assertEqual([b["code"] for b in data["battlefields"]], ["NIKKEI225"])   # v1.0 만 있던 미국 전장 탭도 없다
        self.assertNotIn("무이자", html)
        self.assertNotIn("v1.0 기록", html)
        self.assertIn("제외: backtest_v1.0_20990102T000000Z", self.stdout)
        self.assertIn("제외: backtest_nk225_r0_20990103T000000Z", self.stdout)
        if NODE:
            self.assertEqual(run_dom_check(self.tmp / "docs" / "index.html")["errors"], [])

    def test_only_zero_rate_results_fails(self):
        shutil.rmtree(self.result_dir)
        self.add_result(load_scenario("v1.0.json"), "v1.0", "20990102T000000Z")
        code, err = self.build()
        self.assertEqual(code, 1)
        self.assertIn("공식 결과", err)

    def test_build_data_rejects_zero_rate(self):
        runs = build_dashboard.load_runs(self.tmp / "results")
        runs[0]["borrow_rate"] = runs[0]["cash_rate"] = 0.0
        with self.assertRaises(build_dashboard.BuildError):
            build_dashboard.build_data(runs, [])

    # ------------------------------------------------ 4전장 항셍

    def test_hsi_is_fourth_battlefield(self):
        self.add_result(load_scenario("hsi_r2.json"), "hsi_r2", "20990104T000000Z")
        (self.tmp / "reports" / "2099-01-02_hsi_pre_simulation_predictions.md").write_text(
            "# 「공회전의 시대(항셍)」 사전 예측\n\n## 3. PM 사전 예측\n- **R2 (5%):** 신중 1위\n", encoding="utf-8")
        code, err = self.build()
        self.assertEqual(code, 0, err)
        _, data = self.embedded()
        self.assertEqual([(b["code"], b["title"], b["era"]) for b in data["battlefields"]],
                         [("NIKKEI225", "2전장 니케이225", "무력감의 시대"), ("HSI", "4전장 항셍", "공회전의 시대")])
        hsi = next(r for r in data["runs"] if r["asset"] == "HSI")
        self.assertEqual([p["text"] for p in hsi["predictions"]], ["신중 1위"])
        if NODE:
            res = run_dom_check(self.tmp / "docs" / "index.html")
            self.assertEqual(res["errors"], [])
            self.assertEqual(len(res["runs"]), 2)

    def test_kospi_is_fifth_battlefield(self):
        bf = build_dashboard.BATTLEFIELDS
        self.assertEqual((bf["KOSPI"]["order"], bf["KOSPI"]["label"], bf["KOSPI"]["era"]), (5, "코스피", "역동의 시대"))
        orders = [v["order"] for v in bf.values()]
        self.assertEqual(len(orders), len(set(orders)))
        self.assertEqual(sorted(bf, key=lambda c: bf[c]["order"])[:5],
                         ["SP500TR", "NIKKEI225", "AMZN", "HSI", "KOSPI"])

    def test_gold_is_sixth_battlefield(self):
        bf = build_dashboard.BATTLEFIELDS
        self.assertEqual((bf["GOLD"]["order"], bf["GOLD"]["label"], bf["GOLD"]["era"]), (6, "황금", "연금술의 시대"))
        self.assertEqual(bf["GOLD"]["keywords"], ["황금", "금(", "GOLD", "XAU", "연금술"])
        self.assertEqual([bf[c]["order"] for c in ("KOSDAQ", "OIL", "NASDAQ100")], [7, 8, 9])
        self.assertEqual(sorted(bf, key=lambda c: bf[c]["order"]),
                         ["SP500TR", "NIKKEI225", "AMZN", "HSI", "KOSPI", "GOLD", "KOSDAQ", "OIL", "NASDAQ100"])
        # 앞 전장의 사전 예측 제목이 황금 전장으로 잘못 잡히지 않는다
        self.assertEqual(build_dashboard.detect_asset("# 「한국의 시대(코스피)」 사전 예측"), "KOSPI")
        self.assertEqual(build_dashboard.detect_asset("# 「역동의 시대」 사전 예측"), "KOSPI")
        self.assertEqual(build_dashboard.detect_asset("# 6전장 「연금술의 시대(황금, XAU/USD)」 사전 예측"), "GOLD")

    def test_field_tabs_layout_six_battlefields(self):
        """전장 탭: 넓은 화면은 전장 수만큼 한 줄, 900px 이하 3칸, 600px 이하 2칸(6전장 = 3×2, 2×3)."""
        tpl = (ROOT / "scripts" / "dashboard_template.html").read_text(encoding="utf-8")
        self.assertIn("#fieldTabs { display: grid; grid-auto-flow: column; grid-auto-columns: minmax(0, 1fr);", tpl)
        self.assertIn("@media (max-width: 900px) { #fieldTabs { grid-auto-flow: row; grid-template-columns: repeat(3, minmax(0, 1fr)); } }", tpl)
        self.assertIn("@media (max-width: 600px) { #fieldTabs { grid-template-columns: repeat(2, minmax(0, 1fr));", tpl)

    # ------------------------------------------------ 구역 순서·전장 소감

    def test_section_order(self):
        code, err = self.build()
        self.assertEqual(code, 0, err)
        html, _ = self.embedded()
        idx = [html.index(f'id="{i}"') for i in ("predSection", "preds", "chartSection", "nwBox", "ddBox",
                                                 "rankSection", "rankTable")]
        self.assertEqual(idx, sorted(idx), "예측 vs 실제 → 순자산·낙폭 차트 → 최종 순위표 순서여야 한다")

    def test_reflection_key_format(self):
        k = build_dashboard.reflection_key
        self.assertEqual(k("SP500TR", 0.01, 0.01), "SP500TR:1%")
        self.assertEqual(k("NIKKEI225", 0.05, 0.05), "NIKKEI225:5%")
        self.assertEqual(k("SP500TR", 0.10, 0.10), "SP500TR:10%")
        self.assertEqual(k("SP500TR", 0.05, 0.01), "SP500TR:5%/1%")

    def test_reflections_missing_is_empty(self):
        code, err = self.build()
        self.assertEqual(code, 0, err)
        _, data = self.embedded()
        self.assertEqual(data["reflections"], {})
        self.assertEqual(data["runs"][0]["reflection_key"], "NIKKEI225:5%")

    def test_reflections_default_embedded(self):
        text = "기본 소감 <b>\n주소 https://example.com/x 도 안전하게"
        self.write_reflections({"NIKKEI225:5%": text, "SP500TR:0%": "맞는 결과 없음"})
        code, err = self.build()
        self.assertEqual(code, 0, err)
        self.assertIn("SP500TR:0%", err)                    # 맞는 전장·금리환경이 없는 키는 경고만
        html, data = self.embedded()
        self.assertEqual(data["reflections"], {"NIKKEI225:5%": text})
        self.assertNotRegex(html, r"(?i)https?://")          # 소감 속 주소도 파일에 주소 문자열로 남지 않는다
        if NODE:
            self.assertEqual(run_dom_check(self.tmp / "docs" / "index.html")["errors"], [])

    def test_reflections_invalid_fails(self):
        for bad, why in [("{not json", "JSON"), ('["a"]', "객체"), ('{"NIKKEI225:5%": 3}', "문자열"),
                         ('{"NIKKEI225:5%": "라운드 소감"}', "금지 표현")]:
            with self.subTest(why=why):
                self.write_reflections(bad)
                code, err = self.build()
                self.assertEqual(code, 1)
                self.assertIn("reflections.json", err)
                self.assertIn(why, err)


class DecumDashboardTest(DashboardFixture):
    """v2.0: 거치식 연구용 11명 자료(내장 자료의 "decum")와 「적립식 / 거치식」 전환, --reskin."""

    def test_decum_attached_after_accum(self):
        d, summary = self.add_decum_result()
        self.write_reflections({"NIKKEI225:5%": "적립식 소감", "거치식:NIKKEI225:5%": "거치식 소감"})
        code, err = self.build()
        self.assertEqual(code, 0, err)
        self.assertNotIn("경고", err)
        html, data = self.embedded()
        self.assertEqual(list(data), ["generated_utc", "battlefields", "runs", "reflections", "has_monthly",
                                      "rename_note", "decum"])
        self.assertEqual(data["reflections"], {"NIKKEI225:5%": "적립식 소감"})
        dec = data["decum"]
        self.assertEqual(dec["label"], "거치식")
        self.assertEqual(dec["settings"], {"initial_wealth": 100000.0, "withdrawal_rate": 0.03, "monthly_withdrawal": 250.0,
                                           "bucket_months": 60, "bucket": 15000.0, "drained_below": 20000.0})
        self.assertEqual(dec["reflections"], {"거치식:NIKKEI225:5%": "거치식 소감"})
        self.assertEqual(len(dec["runs"]), 1)
        run = dec["runs"][0]
        self.assertEqual((run["asset"], run["borrow_rate"], run["reflection_key"]), ("NIKKEI225", 0.05, "거치식:NIKKEI225:5%"))
        self.assertEqual(run["folder"], f"season2_research/{d.name}")
        self.assertEqual([r["raw"] for r in run["ranking"]], [s["participant"] for s in summary])
        self.assertEqual(len(run["ranking"]), 11)
        self.assertEqual(len(run["monthly"]["dates"]), 48)
        for row in run["ranking"]:
            self.assertIn("final_bucket", row)
            self.assertIn("total_paid", row)
            self.assertIsInstance(row["drained"], bool)
        self.assertIn("v2.0", html)
        if NODE:
            res = run_dom_check(self.tmp / "docs" / "index.html")
            self.assertEqual(res["errors"], [])
            self.assertEqual(len(res["decumRuns"]), 1)
            self.assertEqual(res["decumRuns"][0]["legend"], 11)
            self.assertEqual(run_dom_check(self.tmp / "docs" / "index.html", mode="nostorage")["errors"], [])

    def test_accum_part_is_same_with_or_without_decum(self):
        code, err = self.build()
        self.assertEqual(code, 0, err)
        before = json.loads(data_block(self.embedded()[0]))
        self.assertNotIn("decum", before)
        self.add_decum_result()
        code, err = self.build()
        self.assertEqual(code, 0, err)
        after = self.embedded()[1]
        after.pop("decum")
        before.pop("generated_utc"); after.pop("generated_utc")
        self.assertEqual(before, after)

    def test_reskin_keeps_accum_bytes(self):
        code, err = self.build()
        self.assertEqual(code, 0, err)
        old = data_block(self.embedded()[0])
        # 적립식 결과가 바뀌거나 월별 기록이 없어도 --reskin 은 기존 파일의 적립식 자료를 글자 그대로 둔다
        (self.result_dir / "monthly_records.csv").unlink()
        self.add_decum_result()
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = build_dashboard.main(["--reskin", "docs/index.html"])
        self.assertEqual(code, 0, err.getvalue())
        new = data_block(self.embedded()[0])
        self.assertTrue(new.startswith(old[:-1] + ',"decum":'))
        self.assertEqual(len(json.loads(new)["decum"]["runs"]), 1)
        # 다시 입혀도 적립식 부분은 그대로(거치식 항목만 바뀐다)
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(build_dashboard.main(["--reskin", "docs/index.html"]), 0)
        self.assertTrue(data_block(self.embedded()[0]).startswith(old[:-1] + ',"decum":'))

    def test_tampered_decum_summary_fails(self):
        d, _ = self.add_decum_result()
        p = d / "summary.csv"
        p.write_bytes(p.read_bytes().replace(b",alive,", b",alive ,", 1))
        code, err = self.build()
        self.assertEqual(code, 1)
        self.assertIn("SHA-256", err)

    def test_decum_participant_count_checked(self):
        d, _ = self.add_decum_result()
        lines = (d / "summary.csv").read_bytes().splitlines(keepends=True)
        (d / "summary.csv").write_bytes(b"".join(lines[:-1]))
        run = json.loads((d / "run.json").read_text(encoding="utf-8"))
        run["outputs"]["summary.csv"] = hashlib.sha256((d / "summary.csv").read_bytes()).hexdigest()
        (d / "run.json").write_text(json.dumps(run), encoding="utf-8")
        code, err = self.build()
        self.assertEqual(code, 1)
        self.assertIn("11명", err)


# main 의 v1.7 대시보드(docs/index.html, 2026-12-10 생성)에 내장된 적립식 자료 전체(JSON 글자 그대로)의 SHA-256.
# v2.0 은 이 글자 뒤에 "decum" 항목 하나만 덧붙인다(적립식 11명 수치 100% 유지).
ACCUM_PAYLOAD_SHA256 = "937e10ce21fcdeb423a7cdc676779b6d83acfedb1bc2da36c4e20251fed68053"


class PublishedDashboardTest(unittest.TestCase):
    """저장소에 올라가는 docs/index.html 자체 점검(외부 자원 없음, 스크립트 실행 정상)."""
    PATH = ROOT / "docs" / "index.html"

    def setUp(self):
        if not self.PATH.exists():
            self.skipTest("docs/index.html 없음")
        self.html = self.PATH.read_text(encoding="utf-8")

    def test_offline_and_wording(self):
        self.assertIsNone(build_dashboard.EXTERNAL_REF.search(self.html))
        self.assertNotRegex(self.html, r"<script[^>]*\bsrc\s*=")
        for w in ("라운드", "Round"):
            self.assertNotIn(w, self.html)
        self.assertNotRegex(self.html, r"(?i)https?://")
        # '무이자'는 화면 틀에 없어야 한다(봉인된 사전 예측 원문 속 낱말은 원문 그대로 둔다)
        self.assertNotIn("무이자", self.html.replace(data_block(self.html), ""))
        json.loads(data_block(self.html))

    def test_only_rate_environments_1_5_10(self):
        # 금리 0%·v1.0 결과는 없고, 실린 전장은 각각 1%·5%·10% 세 금리환경이 모두 있다.
        # 4전장 항셍은 Orchestrator 가 다시 빌드하기 전의 3전장 파일도 통과한다.
        data = json.loads(data_block(self.html))
        for r in data["runs"]:
            self.assertGreater(r["borrow_rate"], 0, r["folder"])
            self.assertNotEqual(r["rules"], "v1.0", r["folder"])
            self.assertNotIn("v1.0", r["folder"])
            self.assertNotIn("무이자", r["rate_label"])
        titles = [b["title"] for b in data["battlefields"]]
        self.assertEqual(titles, ["1전장 미국", "2전장 니케이225", "3전장 아마존", "4전장 항셍", "5전장 코스피", "6전장 황금"])
        self.assertEqual(data["battlefields"][5]["era"], "연금술의 시대")
        self.assertEqual(len(data["runs"]), 18)                  # 6전장 × 3금리환경
        self.assertTrue(all(r["rules"] == "v1.7" and r["monthly"] for r in data["runs"]))
        for asset in [b["code"] for b in data["battlefields"]]:
            rates = sorted(r["borrow_rate"] for r in data["runs"] if r["asset"] == asset)
            self.assertEqual(rates, [0.01, 0.05, 0.10], asset)
        for r in data["runs"]:
            if r["asset"] == "AMZN":
                self.assertEqual([p["who"] for p in r["predictions"]],
                                 ["PM(사용자)", "Planner(제미나이)"])
        self.assertIsInstance(data["reflections"], dict)

    def test_v2_title_and_mode_labels(self):
        self.assertIn("<title>Redundancy Ratio: 열한 용사 v2.0</title>", self.html)
        self.assertIn('<span class="ver">v2.0</span>', self.html)
        self.assertIn('accum: { label: "적립식"', self.html)
        self.assertIn('decum: { label: "거치식"', self.html)
        for w in ("시즌1", "시즌2", "사회초년생", "은퇴자"):
            self.assertNotIn(w, self.html.replace(data_block(self.html), ""))

    def test_accum_payload_unchanged_from_v17(self):
        block = data_block(self.html)
        i = block.index(',"decum":')
        self.assertEqual(hashlib.sha256((block[:i] + "}").encode("utf-8")).hexdigest(), ACCUM_PAYLOAD_SHA256)
        self.assertEqual(json.loads(block)["generated_utc"], "2026-12-10T00:02:04Z")

    def test_decum_eleven_heroes_match_dot_table(self):
        data = json.loads(data_block(self.html))
        dec = data["decum"]
        fixture = json.loads((ROOT / season2_research.MATRIX_FIXTURE).read_text(encoding="utf-8"))
        self.assertEqual([b["title"] for b in dec["battlefields"]], [b["title"] for b in data["battlefields"]])
        self.assertEqual(len(dec["runs"]), 18)
        self.assertEqual(sorted(r["scenario_id"] for r in dec["runs"]), sorted(fixture["matrix"]))
        cells = 0
        for r in dec["runs"]:
            exp = fixture["matrix"][r["scenario_id"]]
            self.assertEqual(r["rules"], "v1.7")
            self.assertEqual(r["season2_rules"], "season2-B")
            self.assertTrue(r["reflection_key"].startswith("거치식:"))
            for row in r["ranking"]:
                cell = ("×" + row["bankrupt_date"][:7] if row["status"] == "bankrupt"
                        else ("~" if row["drained"] else "") + str(int(round(row["final_nw"]))))
                self.assertEqual(cell, exp["cells"][row["raw"]], f"{r['scenario_id']} {row['raw']}")
                cells += 1
            self.assertEqual([row["raw"] for row in r["ranking"] if row["rank"] == 1], exp["winner"])
        self.assertEqual(cells, 198)

    @unittest.skipUnless(NODE, "node 가 없어 스크립트 실행 점검을 건너뜀")
    def test_script_runs_every_battlefield_and_rate(self):
        res = run_dom_check(self.PATH)
        self.assertEqual(res["errors"], [])
        data = json.loads(data_block(self.html))
        self.assertEqual(len(res["runs"]), len(data["runs"]))
        self.assertEqual(len(res["decumRuns"]), len(data["decum"]["runs"]))
        self.assertTrue(all(r["reflect"] for r in res["runs"]))
        self.assertEqual(run_dom_check(self.PATH, mode="nostorage")["errors"], [])


if __name__ == "__main__":
    unittest.main()
