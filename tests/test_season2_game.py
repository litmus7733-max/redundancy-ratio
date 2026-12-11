"""게임 페이지의 시즌2(은퇴자) 자료(scripts/season2_game.py, scripts/build_game.py) 시험.

- 공개된 docs/game.html: 시즌1 자료 뒤에 season2 항목 하나만 덧붙었는지, 공개 범위 검사를 통과하는지.
- 공개 범위 검사(check_public)가 원래 값·잘못된 표시를 막는지.
- 결과 폴더 읽기(load_results): 실제 엔진으로 임시 폴더에 만든 결과를 읽고, SHA-256 이 다르면 막는지.
임시 결과는 이 시험 안에서만 쓰고 저장소에는 남기지 않는다.
"""
import calendar
import copy
import io
import json
import random
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import build_game as bg  # noqa: E402
import season2 as s2  # noqa: E402
import season2_game as s2g  # noqa: E402
import season2_prices as sp  # noqa: E402

GAME = ROOT / "docs" / "game.html"


def _page_payload():
    html = GAME.read_text(encoding="utf-8")
    return html, bg.GAME_RE.search(html).group(1)


class TestPublishedPage(unittest.TestCase):

    def test_season2_is_appended_last_and_season1_untouched(self):
        _, raw = _page_payload()
        game = json.loads(raw)
        self.assertEqual(list(game), ["generated_utc", "approx", "battlefields", "season2"])
        season1 = {k: v for k, v in game.items() if k != "season2"}
        compact = bg.bd.embed_json(season1)
        # 시즌1 자료의 글자는 그대로이고, 그 뒤에 season2 항목 하나만 붙는다.
        self.assertTrue(raw.startswith(compact[:-1] + ',"season2":'))

    def test_season2_public_shape(self):
        _, raw = _page_payload()
        season = json.loads(raw)["season2"]
        s2g.check_public(season, bg.assign_ranks)
        self.assertFalse(season["approx"])
        self.assertEqual(season["settings"], s2g.SETTINGS)
        self.assertEqual([f["code"] for f in season["battlefields"]],
                         ["SP500TR", "NIKKEI225", "AMZN", "HSI", "KOSPI", "GOLD"])
        for f in season["battlefields"]:
            self.assertEqual(sorted(f["combos"]), sorted(bg.COMBOS))

    def test_no_forbidden_words_or_urls(self):
        html, _ = _page_payload()
        for word in ("라운드", "Round", "http://", "https://", "monthly_records", "final_net_worth", "junk_spread"):
            self.assertNotIn(word, html, word)


class TestCheckPublic(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.season = json.loads(_page_payload()[1])["season2"]

    def _bad(self, mutate):
        s = copy.deepcopy(self.season)
        mutate(s)
        with self.assertRaises(s2g.Season2GameError):
            s2g.check_public(s, bg.assign_ranks)

    def test_rejects_raw_values(self):
        self._bad(lambda s: s["battlefields"][0]["combos"]["LLL"].__setitem__("stock", {}))
        self._bad(lambda s: s.__setitem__("records", []))
        self._bad(lambda s: s["battlefields"][0]["combos"]["LLL"]["ranking"][0].__setitem__("cash", 1))

    def test_rejects_wrong_settings_and_marks(self):
        self._bad(lambda s: s["settings"].__setitem__("monthly_withdrawal", 300))

        def drained_rich(s):
            r = s["battlefields"][0]["combos"]["LLL"]["ranking"][0]
            r["drained"] = True                                   # 최종 2백만인데 고갈 표시
        self._bad(drained_rich)

        def cause_on_alive(s):
            r = next(x for x in s["battlefields"][0]["combos"]["LLL"]["ranking"] if x["status"] == "alive")
            r["cause"] = "pre"
        self._bad(cause_on_alive)

        def wrong_rank(s):
            rk = s["battlefields"][0]["combos"]["LLL"]["ranking"]
            rk[0]["rank"], rk[1]["rank"] = rk[1]["rank"], rk[0]["rank"]
        self._bad(wrong_rank)

        def float_nw(s):
            c = s["battlefields"][0]["combos"]["LLL"]
            c["nw"]["신중"][3] = 1.5
        self._bad(float_nw)

        def bad_wd(s):
            c = s["battlefields"][0]["combos"]["LLL"]
            c["wd"]["신중"] = "z" + c["wd"]["신중"][1:]
        self._bad(bad_wd)

    def test_attach_keeps_season1_order(self):
        game = {"generated_utc": "x", "approx": False, "battlefields": [1], "season2": {"old": 1}}
        out = bg.attach_season2(game, {"new": 1})
        self.assertEqual(list(out), ["generated_utc", "approx", "battlefields", "season2"])
        self.assertEqual(out["season2"], {"new": 1})
        self.assertEqual(list(bg.attach_season2(game, None)), ["generated_utc", "approx", "battlefields"])


class TestLoadResults(unittest.TestCase):

    def _months(self, n):
        out, y, m = [], 1997, 1
        for _ in range(n):
            out.append(f"{y:04d}-{m:02d}-{calendar.monthrange(y, m)[1]:02d}")
            m += 1
            if m == 13:
                y, m = y + 1, 1
        return out

    def _make(self, root):
        sc = s2.make_scenarios()["duel/s2_duel_gold_LMH.json"]
        rnd, p, lines = random.Random(3), 100.0, []
        for d in self._months(30):
            p *= 1 + rnd.uniform(-0.1, 0.1)
            lines.append(f"{d},{p!r}\n")
        pdir = Path(root) / "prices"
        pdir.mkdir()
        (pdir / "GOLD.csv").write_text("date,gold\n" + "".join(lines), encoding="utf-8")
        with redirect_stdout(io.StringIO()):
            final, _ = s2.write_result(root, s2.scenario_bytes(sc), sc, "20261211T000000Z",
                                       results_dir="results/season2/duel", prices_dir="prices")
        return Path(final)

    def test_reads_engine_output(self):
        with tempfile.TemporaryDirectory() as d:
            self._make(d)
            found = s2g.load_results(Path(d) / "results" / "season2" / "duel", bg.schedule_code, bg.bd.sha256_file)
            self.assertEqual(list(found), ["GOLD"])
            self.assertEqual(list(found["GOLD"]), ["LMH"])
            got = found["GOLD"]["LMH"]
            self.assertEqual(len(got["dates"]), 30)
            self.assertEqual(len(got["summary"]), 6)
            combo = s2g.combo_from(got["records"], got["summary"], got["dates"], bg.assign_ranks)
            self.assertEqual(set(combo), s2g.COMBO_KEYS)
            self.assertEqual(combo["nw"]["신중"][0], 99750)       # 첫 달 신중 총순자산

    def test_rejects_changed_summary(self):
        with tempfile.TemporaryDirectory() as d:
            final = self._make(d)
            p = final / "summary.csv"
            p.write_text(p.read_text(encoding="utf-8") + "\n", encoding="utf-8")
            with self.assertRaises(s2g.Season2GameError):
                s2g.load_results(Path(d) / "results" / "season2" / "duel", bg.schedule_code, bg.bd.sha256_file)

    def test_missing_dir_is_empty(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(s2g.load_results(Path(d) / "none", bg.schedule_code, bg.bd.sha256_file), {})
            self.assertIsNone(s2g.build([], {}, bg.COMBOS, bg.assign_ranks, bg.segment_of))


def _have_local_records():
    duel = ROOT / "results" / "season2" / "duel"
    dirs = list(duel.glob("backtest_*")) if duel.is_dir() else []
    return bool(dirs) and all((d / "monthly_records.csv").is_file() for d in dirs)


@unittest.skipUnless(_have_local_records(), "시즌2 월별 기록(monthly_records.csv, Git 비추적)이 이 컴퓨터에 없음")
class TestPageMatchesResults(unittest.TestCase):
    """저장소의 시즌2 대결 결과로 다시 만든 season2 항목이 공개된 docs/game.html 의 것과 같다."""

    def test_rebuild_equals_page(self):
        game = json.loads(_page_payload()[1])
        rebuilt = bg.season2_from_results(ROOT, {k: v for k, v in game.items() if k != "season2"})
        self.assertEqual(rebuilt, game["season2"])


if __name__ == "__main__":
    unittest.main()
