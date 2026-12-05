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

NODE = shutil.which("node")
DOM_CHECK = ROOT / "tests" / "dashboard_dom_check.js"


def data_block(html):
    m = re.search(r'<script type="application/json" id="rr-data">([\s\S]*?)</script>', html)
    if not m:
        raise AssertionError("내장 자료 블록(rr-data)이 없다")
    return m.group(1)


def run_dom_check(path, broken=False):
    """tests/dashboard_dom_check.js 로 대시보드 스크립트를 실제로 실행해 점검 결과(JSON)를 받는다."""
    cmd = [NODE, str(DOM_CHECK), str(path)] + (["broken"] if broken else [])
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


class BuildDashboardTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "results").mkdir()
        (self.tmp / "reports").mkdir()
        scen = json.loads((ROOT / "scenarios" / "nk225_r2.json").read_text(encoding="utf-8"))
        records, summary = backtest.run(scen, fake_months())
        self.summary = summary
        d = self.tmp / "results" / "backtest_test_20990101T000000Z"
        d.mkdir()
        (d / "scenario.json").write_text(json.dumps(scen, ensure_ascii=False), encoding="utf-8")
        (d / "run.json").write_text(json.dumps({
            "run_id": "20990101T000000Z", "engine_version": "test", "scenario_id": "test",
            "participant_rules_version": "v1.4", "asset": scen["asset"], "created_utc": "2099-01-01T00:00:00Z",
            "input": {"first_month": "2000-01-28", "last_month": "2003-12-28", "months": 48}}), encoding="utf-8")
        summary_bytes, records_bytes = backtest.summary_csv(summary), backtest.records_csv(records)
        (d / "summary.csv").write_bytes(summary_bytes)
        (d / "monthly_records.csv").write_bytes(records_bytes)
        run_path = d / "run.json"
        run_info = json.loads(run_path.read_text(encoding="utf-8"))
        run_info["outputs"] = {"monthly_records.csv": hashlib.sha256(records_bytes).hexdigest(),
                               "summary.csv": hashlib.sha256(summary_bytes).hexdigest()}
        run_path.write_text(json.dumps(run_info), encoding="utf-8")
        self.result_dir = d
        (self.tmp / "reports" / "2099-01-01_nikkei225_pre_simulation_predictions.md").write_text(
            "# 「무력감의 시대(니케이225)」 사전 예측\n\n## 3. PM 사전 예측\n- **R2 (5%):** 용기 1위 라운드\n"
            "- **관전 포인트:** 용기 파산 주시\n\n## 4. Planner(네온) 사전 예측\n- **R1 (1%):** 다른 금리\n",
            encoding="utf-8")
        self._root = build_dashboard.ROOT
        build_dashboard.ROOT = self.tmp

    def tearDown(self):
        build_dashboard.ROOT = self._root
        shutil.rmtree(self.tmp)

    def build(self):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = build_dashboard.main(["--out", "docs/index.html"])
        return code, err.getvalue()

    def embedded(self):
        html = (self.tmp / "docs" / "index.html").read_text(encoding="utf-8")
        return html, json.loads(data_block(html))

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
        self.assertEqual(res["runs"][0]["legend"], 9)

    @unittest.skipUnless(NODE, "node 가 없어 스크립트 실행 점검을 건너뜀")
    def test_dom_broken_data_shows_error_not_loading(self):
        code, err = self.build()
        self.assertEqual(code, 0, err)
        res = run_dom_check(self.tmp / "docs" / "index.html", broken=True)
        self.assertEqual(res["errors"], [])
        self.assertFalse(res["statusHidden"])
        self.assertIn("표시하지 못했다", res["statusText"])
        self.assertNotIn("준비하는 중", res["statusText"])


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
        json.loads(data_block(self.html))

    @unittest.skipUnless(NODE, "node 가 없어 스크립트 실행 점검을 건너뜀")
    def test_script_runs_every_battlefield_and_rate(self):
        res = run_dom_check(self.PATH)
        self.assertEqual(res["errors"], [])
        data = json.loads(data_block(self.html))
        self.assertEqual(len(res["runs"]), len(data["runs"]))


if __name__ == "__main__":
    unittest.main()
