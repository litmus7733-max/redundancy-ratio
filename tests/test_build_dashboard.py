"""대시보드 빌드 시험(scripts/build_dashboard.py).

실제 results/·data/ 는 건드리지 않는다. 임시 폴더에 엔진(scripts/backtest.py)으로 만든
가상 결과(가짜 지수, 파산자 포함)를 두고 빌드한다. 지수·스프레드 실제 값은 쓰지 않는다.
"""
import csv
import io
import json
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import backtest  # noqa: E402
import build_dashboard  # noqa: E402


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
        (d / "summary.csv").write_bytes(backtest.summary_csv(summary))
        (d / "monthly_records.csv").write_bytes(backtest.records_csv(records))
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
        start = html.index("const DATA = ") + len("const DATA = ")
        end = html.index(";\n", start)
        return html, json.loads(html[start:end])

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

    def test_mismatch_with_summary_fails(self):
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


if __name__ == "__main__":
    unittest.main()
