"""거치식 연구용 11명(v2.0, scripts/season2_research.py) 시험.

- 저장소에 올라간 것만으로 도는 시험: 시나리오 18건이 거치식 공식 조건 + 적립식 공식 11명 정의와 같은지,
  results/season2_research/ 최신 18건이 Dot [SPEC-APPROVED] 기준표(tests/fixtures/season2_research_matrix.json)와
  198칸·1위 18건 모두 같은지, run.json 기록(SHA-256·버전)이 맞는지.
- 완전판 입력(data/local/v2_inputs/, Git 비추적)이 이 컴퓨터에 있을 때만 도는 시험: 18건 재계산이 저장된 summary.csv 와
  바이트까지 같은지, 11명 중 순혈 6용사만 꺼내 다시 순위를 매기면 거치식 공식 결과(results/season2)와 바이트까지 같은지,
  적립식 공식 18건(198행)을 이 입력으로 다시 계산해도 summary.csv 전 열이 같은지.
"""
import csv
import hashlib
import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import season2 as s2  # noqa: E402
import season2_research as sr  # noqa: E402

RESEARCH = ROOT / "results" / "season2_research"
ID_RE = re.compile(r"s2r_(?:us|nk225|amzn|hsi|kospi|gold)_r[123]")
ASSETS = ("SP500TR", "NIKKEI225", "AMZN", "HSI", "KOSPI", "GOLD")


def have_inputs():
    return all((ROOT / sr.INPUT_DIR / f"{a}.csv").is_file() for a in ASSETS)


class ResearchScenarioTest(unittest.TestCase):
    def test_eighteen_scenarios_match_generator(self):
        expected = sr.make_scenarios(ROOT)
        self.assertEqual(len(expected), 18)
        files = sorted(p.name for p in (ROOT / sr.SCENARIO_DIR).glob("*.json"))
        self.assertEqual(files, sorted(expected))
        for name, sc in expected.items():
            raw = (ROOT / sr.SCENARIO_DIR / name).read_bytes()
            self.assertEqual(raw, sr.scenario_bytes(sc), name)
            sr.validate_research(ROOT, json.loads(raw.decode("utf-8")))

    def test_conditions_are_official_decum_and_heroes_are_official_eleven(self):
        official = s2.make_scenarios()
        for name, sc in sr.make_scenarios(ROOT).items():
            base = official[name.replace("s2r_", "s2_")]
            for k, v in base.items():
                if k in ("scenario_id", "description", "participants"):
                    continue
                self.assertEqual(sc[k], v, f"{name} {k}")
            self.assertEqual((sc["initial_wealth"], sc["withdrawal_rate"], sc["bucket_months"]), (100000, 0.03, 60))
            s1 = json.loads((ROOT / "scenarios" / (name.replace("s2r_", "")))
                            .read_text(encoding="utf-8"))
            self.assertEqual(sc["participants"], s1["participants"], name)
            self.assertEqual([p["short"] for p in sc["participants"]], list(sr.RESEARCH_HEROES))

    def test_tampered_scenario_rejected(self):
        sc = sr.make_scenarios(ROOT)["s2r_us_r1.json"]
        bad = json.loads(json.dumps(sc))
        bad["withdrawal_rate"] = 0.04
        with self.assertRaises(sr.InputError):
            sr.validate_research(ROOT, bad)
        bad = json.loads(json.dumps(sc))
        bad["participants"] = bad["participants"][:6]
        with self.assertRaises(sr.InputError):
            sr.validate_research(ROOT, bad)


class ResearchResultsTest(unittest.TestCase):
    def setUp(self):
        self.latest = sr.latest_runs(RESEARCH, ID_RE)
        if not self.latest:
            self.skipTest("results/season2_research/ 결과 없음")

    def test_matches_dot_spec_table(self):
        fixture = json.loads((ROOT / sr.MATRIX_FIXTURE).read_text(encoding="utf-8"))
        self.assertEqual(len(fixture["matrix"]), 18)
        self.assertEqual(sum(len(v["cells"]) for v in fixture["matrix"].values()), 198)
        self.assertEqual(fixture["participants"], list(sr.RESEARCH_HEROES))
        self.assertEqual(sr.compare_matrix(sr.matrix_from_results(ROOT), fixture), [])

    def test_compare_matrix_reports_a_changed_cell(self):
        fixture = json.loads((ROOT / sr.MATRIX_FIXTURE).read_text(encoding="utf-8"))
        got = json.loads(json.dumps(sr.matrix_from_results(ROOT)))
        got["s2r_us_r1"]["cells"]["성실"] = "1"
        self.assertEqual(len(sr.compare_matrix(got, fixture)), 1)

    def test_run_records(self):
        self.assertEqual(sorted(self.latest), sorted(k[:-5] for k in sr.make_scenarios(ROOT)))
        for sid, d in self.latest.items():
            run = json.loads((d / "run.json").read_text(encoding="utf-8"))
            self.assertEqual((run["season"], run["research_version"], run["engine_version"]), (2, "s2r-1.0", s2.ENGINE_VERSION))
            self.assertEqual(run["season2_rules_version"], "season2-B")
            self.assertEqual(run["participant_rules_version"], "v1.7")
            self.assertEqual(run["input"]["data_source"], "v2_inputs_csv")
            summary = (d / "summary.csv").read_bytes()
            self.assertEqual(hashlib.sha256(summary).hexdigest(), run["outputs"]["summary.csv"], sid)
            self.assertEqual(hashlib.sha256((d / "scenario.json").read_bytes()).hexdigest(), run["scenario_sha256"])
            with (d / "summary.csv").open(encoding="utf-8", newline="") as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(sorted(r["participant"] for r in rows), sorted(sr.RESEARCH_HEROES))
            self.assertEqual(list(rows[0]), s2.SUMMARY_COLUMNS)

    def test_monthly_records_not_tracked(self):
        ignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
        self.assertIn("results/season2_research/backtest_*/monthly_records.csv", ignore)
        self.assertIn("data/local/", ignore)


@unittest.skipUnless(have_inputs(), "완전판 입력(data/local/v2_inputs/, Git 비추적)이 이 컴퓨터에 없음")
class ResearchReproduceTest(unittest.TestCase):
    def setUp(self):
        self.inputs = sr.Inputs(ROOT)
        self.latest = sr.latest_runs(RESEARCH, ID_RE)

    def test_recompute_matches_saved_summary(self):
        for sid, d in self.latest.items():
            sc = json.loads((d / "scenario.json").read_text(encoding="utf-8"))
            outputs, info, _ = sr.compute(ROOT, sc, self.inputs)
            self.assertEqual(outputs["summary.csv"], (d / "summary.csv").read_bytes(), sid)
            run = json.loads((d / "run.json").read_text(encoding="utf-8"))
            self.assertEqual(hashlib.sha256(outputs["monthly_records.csv"]).hexdigest(),
                             run["outputs"]["monthly_records.csv"], sid)
            self.assertEqual(info["data_sha256"], run["input"]["data_sha256"], sid)

    def test_six_pure_heroes_equal_official_decum_results(self):
        official = sr.latest_runs(ROOT / "results" / "season2", re.compile(r"s2_(?:us|nk225|amzn|hsi|kospi|gold)_r[123]"))
        self.assertEqual(len(official), 18)
        for sid, d in self.latest.items():
            sc = json.loads((d / "scenario.json").read_text(encoding="utf-8"))
            _, _, summary = sr.compute(ROOT, sc, self.inputs)
            six = s2.summary_csv(sr.six_hero_summary(summary))
            self.assertEqual(six, (official[sid.replace("s2r_", "s2_")] / "summary.csv").read_bytes(), sid)

    def test_accum_official_eleven_unchanged(self):
        n_runs, n_rows, diffs = sr.check_season1(ROOT, "results", self.inputs)
        self.assertEqual((n_runs, n_rows, diffs), (18, 198, []))


if __name__ == "__main__":
    unittest.main()
