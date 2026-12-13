"""게임 페이지의 시즌2(은퇴자) 자료(scripts/season2_game.py, scripts/build_game.py) 시험.

- 공개된 docs/game.html: 시즌1 자료 뒤에 season2 항목 하나만 덧붙었는지, 공개 범위 검사를 통과하는지.
- 공개 범위 검사(check_public)가 원래 값·잘못된 표시를 막는지.
- 결과 폴더 읽기(load_results): 실제 엔진으로 임시 폴더에 만든 결과를 읽고, SHA-256 이 다르면 막는지.
임시 결과는 이 시험 안에서만 쓰고 저장소에는 남기지 않는다.
"""
import calendar
import copy
import csv
import io
import json
import random
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import build_game as bg  # noqa: E402
import season2 as s2  # noqa: E402
import season2_game as s2g  # noqa: E402
import season2_prices as sp  # noqa: E402

GAME = ROOT / "docs" / "game.html"
TEMPLATE = ROOT / "scripts" / "game_template.html"
NODE = shutil.which("node")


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


def _func(src, name):
    """템플릿에서 function name(...) { ... } 한 덩어리(중괄호 짝 맞춤)를 꺼낸다."""
    i = src.index(f"function {name}(")
    j = src.index("{", i)
    depth = 0
    for k in range(j, len(src)):
        depth += {"{": 1, "}": -1}.get(src[k], 0)
        if depth == 0:
            return src[i:k + 1]
    raise AssertionError(name)


class TestTimerCancel(unittest.TestCase):
    """Dot QA-FAIL 1(2026-12-11): 시즌 전환·새 판·단계 이동 때 이전 화면의 지연 작업(컴퓨터 용사 뽑기·주사위·컷인)이
    새 상태를 바꾸면 안 된다. 타이머는 later()·every()만 쓰고, cancelPending()이 모두 무효로 만든다."""

    @classmethod
    def setUpClass(cls):
        cls.src = TEMPLATE.read_text(encoding="utf-8")

    def test_only_helpers_touch_raw_timers(self):
        raw = [m.start() for m in re.finditer(r"\bset(?:Timeout|Interval)\(", self.src)]
        allowed = (_func(self.src, "later"), _func(self.src, "every"))
        self.assertEqual(len(raw), 2)
        for pos in raw:
            self.assertTrue(any(self.src.find(a) <= pos < self.src.find(a) + len(a) for a in allowed), self.src[pos - 80:pos + 20])

    def test_delayed_work_uses_helpers_and_is_cancelled(self):
        self.assertIn("later(spin, ", _func(self.src, "cpuPick"))
        self.assertIn("every(function (stop)", _func(self.src, "roll"))
        self.assertTrue(_func(self.src, "go").split("\n")[1].strip().startswith("cancelPending();"))
        i = self.src.index('getElementById("seasonSw").addEventListener("click"')
        switch = self.src[i:self.src.index("});", i)]
        self.assertLess(switch.index("cancelPending()"), switch.index("loadState()"))
        self.assertIn("go(1)", _func(self.src, "newDuel"))        # 새 판도 go() 를 거쳐 취소된다

    @unittest.skipUnless(NODE, "node 가 없어 타이머 취소 실행 점검을 건너뜀")
    def test_cancel_blocks_pending_callbacks(self):
        helpers = "\n".join(_func(self.src, n) for n in ("dropTimer", "later", "every", "cancelPending"))
        script = r"""
const vm = require("vm");
let next = 1; const q = new Map();
const ctx = {
  setTimeout: (f, ms) => { const h = next++; q.set(h, { f, every: false }); return h; },
  setInterval: (f, ms) => { const h = next++; q.set(h, { f, every: true }); return h; },
  clearTimeout: h => q.delete(h), clearInterval: h => q.delete(h),
  fxLayer: () => ({ innerHTML: "x" }),
  document: { querySelector: () => ({ classList: { remove() {} } }) },
  hits: [],
};
vm.createContext(ctx);
vm.runInContext("var EPOCH = 0, TIMERS = [];\n" + HELPERS, ctx);
function flush(n) { for (let r = 0; r < n; r++) for (const [h, t] of [...q]) { if (!t.every) q.delete(h); t.f(); } }
const out = {};
// 1) 취소하지 않으면 실행된다
vm.runInContext("later(function () { hits.push('a'); }, 10); every(function (stop) { hits.push('i'); stop(); }, 10);", ctx);
flush(3); out.normal = ctx.hits.slice();
// 2) 걸어 둔 뒤 cancelPending() 이면 실행되지 않는다(타이머 목록도 비움)
ctx.hits.length = 0;
vm.runInContext("later(function () { hits.push('b'); }, 10); every(function () { hits.push('j'); }, 10); cancelPending();", ctx);
out.cancelled_left = q.size; flush(3); out.cancelled = ctx.hits.slice();
// 3) 이미 실행 순서에 들어간 콜백(지우기가 늦은 경우)도 EPOCH 가 다르면 아무것도 하지 않는다
ctx.hits.length = 0;
vm.runInContext("later(function () { hits.push('c'); }, 10); every(function () { hits.push('k'); }, 10);", ctx);
const stale = [...q.values()];
vm.runInContext("cancelPending();", ctx);
stale.forEach(t => t.f()); out.stale = ctx.hits.slice(); out.timers = vm.runInContext("TIMERS.length", ctx);
console.log(JSON.stringify(out));
""".replace("HELPERS", json.dumps(helpers))
        res = subprocess.run([NODE, "-e", script], capture_output=True, text=True, timeout=60)
        self.assertEqual(res.returncode, 0, res.stderr)
        out = json.loads(res.stdout)
        self.assertEqual(out["normal"], ["a", "i"])
        self.assertEqual((out["cancelled_left"], out["cancelled"]), (0, []))
        self.assertEqual((out["stale"], out["timers"]), ([], 0))


class TestSeason2Footer(unittest.TestCase):
    """Dot QA-FAIL 2(2026-12-11): 시즌2에는 투자계좌 청산이 있으므로 '강제청산 없음'을 쓰지 않는다. 시즌1 문구는 그대로."""

    def test_footers(self):
        src = TEMPLATE.read_text(encoding="utf-8")
        foot1 = re.search(r'var FOOT_COMMON = ("(?:[^"\\]|\\.)*" \+\s*"(?:[^"\\]|\\.)*");', src).group(1)
        foot2 = re.search(r'var FOOT_S2 = ((?:"(?:[^"\\]|\\.)*"(?: \+\s*)?)+);', src).group(1)
        self.assertIn("거래비용·세금 0, 강제청산 없음, 단위 없음.", foot1)
        self.assertNotIn("강제청산 없음", foot2)
        self.assertIn("청산", foot2)
        self.assertIn("비상금에서 갚는다", foot2)
        i = src.index("function renderSeason(")
        body = src[i:src.index("\n}\n", i)]
        self.assertIn("+ FOOT_S2", body)                       # 시즌2 아래쪽 설명
        self.assertIn(": (DATA.approx ? ", body)
        self.assertTrue(body.rstrip().endswith("+ FOOT_COMMON;"))  # 시즌1 아래쪽 설명은 그대로
        self.assertIn("투자계좌를 청산해 빚을 갚고", _func(src, "RULE2"))
        self.assertNotIn("청산", _func(src, "stage1"))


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


class TestKeepSeason2(unittest.TestCase):
    def test_reskin_without_monthly_files(self):
        with tempfile.TemporaryDirectory() as d:
            page = Path(d) / "game.html"
            shutil.copyfile(GAME, page)
            with mock.patch.object(bg, "season2_from_results", side_effect=AssertionError("결과 폴더 접근")):
                with redirect_stdout(io.StringIO()):
                    self.assertEqual(bg.main(["--reskin", page.name, "--keep-season2", "--out", page.name], root=d), 0)
            self.assertEqual(page.read_bytes(), GAME.read_bytes())

    def test_keep_exact_json_format_and_default_refresh(self):
        html, raw = _page_payload()
        original = html.replace(raw, "\r\n  " + raw + "\n")
        with tempfile.TemporaryDirectory() as d, redirect_stdout(io.StringIO()):
            page = Path(d) / "game.html"
            page.write_bytes(original.encode())
            args = ["--reskin", page.name, "--out", page.name]
            self.assertEqual(bg.main(args + ["--keep-season2"], root=d), 0)
            self.assertEqual(page.read_bytes(), original.encode())
            with mock.patch.object(bg, "season2_from_results", return_value=None) as load:
                self.assertEqual(bg.main(args, root=d), 0)
                load.assert_called_once()
            self.assertEqual(page.read_bytes(), GAME.read_bytes())

    def test_requires_reskin(self):
        with tempfile.TemporaryDirectory() as d, redirect_stderr(io.StringIO()):
            self.assertEqual(bg.main(["--keep-season2"], root=d), 1)
            self.assertEqual(list(Path(d).iterdir()), [])

    def test_no_screen_flash_or_private_keys(self):
        html, _ = _page_payload()
        for word in ("redflash", "flash(\"rgba(255,30", "unpaid_living", "total_paid", "final_bucket"):
            self.assertNotIn(word, html, word)
        for name in ("s2EventTrack", "showS2Event"):
            self.assertNotRegex(_func(html, name), r"\b(?:flash|shake)\(")
        self.assertIn("if (!quiet && st.events[i])", _func(html, "updateCard"))


@unittest.skipUnless(NODE, "Node.js 필요")
class TestGameV21(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.src = TEMPLATE.read_text(encoding="utf-8")

    def js(self, names, code, data=""):
        script = "\n".join(_func(self.src, n) for n in names.split()) + "\n" + code
        proc = subprocess.run([NODE, "-e", script], input=data, text=True, capture_output=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout)

    def test_event_track_all_paths(self):
        result = self.js("s2EventTrack", """
const s2 = JSON.parse(require('fs').readFileSync(0, 'utf8')).season2;
const counts = {paths:0, guard:0, empty:0, liq:0, low:0};
for (const field of s2.battlefields) for (const c of Object.values(field.combos)) {
  for (const id of Object.keys(c.nw)) {
    counts.paths++;
    let lows = 0;
    s2EventTrack(c.nw[id], c.bk[id], c.wd[id], c.act[id], s2.settings.drained_below).forEach((events,i)=>{
      if (!i || 'x-'.includes(c.wd[id][i])) throw Error('invalid month');
      for (const e of events) counts[e]++;
      if (events.includes('low') && ++lows > 1) throw Error('repeated warning');
    });
  }
}
console.log(JSON.stringify(counts));
""", _page_payload()[1])
        self.assertEqual(result, dict(paths=972, guard=49056, empty=705, liq=43, low=141))

    def test_event_priority_and_threshold(self):
        events = self.js("s2EventTrack", """
const track = s2EventTrack([20000,19999,21000,19500,0,null], [1,0,0,0,0,null], 'abamx-', 'hlhhll', 20000);
console.log(JSON.stringify([track[1], track[3], track[4], track[5]]));
""")
        self.assertEqual(events, [["liq", "empty", "low", "guard"], ["guard"], None, None])

    def test_badge_lifetime_sound_and_news(self):
        out = self.js("showS2Event", """
const S = {me:'A'}, f={dates:[]}, ym=()=>'', R={hold:()=>{}}, S2_EVENTS={empty:'E',low:'L',liq:'Q'};
const sounds=[], news=[], timers=[], SFX={play:k=>sounds.push(k)}, say=t=>news.push(t.slice(-1));
let lastGuard=-12, badge=null;
const document={createElement:()=>({remove(){if(badge===this) badge=null}})};
const el={appendChild:n=>{badge=n},querySelector:()=>badge};
function later(cb,ms){if(ms!==1200) throw Error('lifetime');timers.push(cb)}
showS2Event(el,'A',2,['guard']);
showS2Event(el,'A',13,['guard']);
showS2Event(el,'A',14,['guard']);
if (badge || timers.length || news.length) throw Error('unexpected guard notification');
showS2Event(el,'B',15,['empty']);
showS2Event(el,'B',16,['guard']);
if (badge.textContent!=='E' || timers.length!==1) throw Error('guard replaced the warning');
showS2Event(el,'A',16,['liq','low','guard']);
timers.slice(0,-1).forEach(cb=>cb());
const last=badge.textContent;
timers.at(-1)();
console.log(JSON.stringify([sounds, news, last, badge]));
""")
        self.assertEqual(out, [["guard", "guard", "alert"], ["E", "Q", "L"], "Q", None])

    def test_reports_match_all_duel_summaries(self):
        reports = self.js("s2Report rankOf", """
const s2 = JSON.parse(require('fs').readFileSync(0, 'utf8')).season2;
const reports = {};
for (const field of s2.battlefields) for (const [key,c] of Object.entries(field.combos)) {
  for (const id of Object.keys(c.nw)) {
    reports[[field.code,key,id].join('/')] = s2Report(c,id,field.dates.length);
  }
}
console.log(JSON.stringify(reports));
""", _page_payload()[1])
        self.assertEqual(len(reports), 972)
        counts = Counter()
        for path in sorted((ROOT / "results/season2/duel").glob("backtest_s2_duel_*/summary.csv")):
            scenario = json.loads(path.with_name("scenario.json").read_text(encoding="utf-8"))
            asset, code = scenario["asset"], bg.schedule_code(scenario, path.parent.name)
            with path.open(encoding="utf-8", newline="") as fh:
                for row in csv.DictReader(fh):
                    hero = s2g.GAME_HEROES[row["participant"]]
                    key = f"{asset}/{code}/{hero}"
                    report = reports.pop(key)
                    cause = row["bankrupt_cause"] or row["status"]
                    counts[cause] += 1
                    delta = float(row["total_paid"]) - report["paid"]
                    self.assertEqual(report["partial"], cause == "after_withdrawal", key)
                    if report["partial"]:
                        self.assertTrue(0 < delta < 250, key)
                    else:
                        self.assertEqual(delta, 0, key)
                    n = 354 if asset == "AMZN" else 358
                    self.assertEqual(report["interrupted"], 250 * n - report["paid"], key)
                    if cause == "alive":
                        self.assertAlmostEqual(report["total"], float(row["final_net_worth"]), delta=.5, msg=key)
                        self.assertAlmostEqual(report["bucket"], float(row["final_bucket"]), delta=.5, msg=key)
                        self.assertEqual(report["total"], report["account"] + report["bucket"], key)
                    else:
                        self.assertIsNone(report["total"], key)
        self.assertFalse(reports)
        self.assertEqual(counts, {"alive": 815, "pre_withdrawal": 102, "after_withdrawal": 55})

    def test_flip_preserves_match_and_separate_records(self):
        out = self.js("flipDuel fresh isS2 loadState save storeKey getStored setStored", """
let S2={}, SEASON=1, race={stop:()=>calls.push('stop')}, S=fresh(false);
const STORE_KEY='a', STORE_KEY2='b', SEASON_KEY='rr-season', mem={}, calls=[];
const cancelPending=()=>calls.push('cancel'), boot=()=>calls.push('boot');
Object.assign(S,{field:'NIKKEI225',me:'용기',cpu:'성실',lines:[2,0,1],dice:[6,1,5],stage:4,max:4,raced:3,counted:true});
S.record.w=4;
mem.b=JSON.stringify({record:{w:0,l:2,d:0},dice:[4],stage:3});
const original=JSON.stringify(S);
flipDuel();
console.log(JSON.stringify([calls,mem.a===original,mem.b===JSON.stringify(S),mem['rr-season'],race,S]));
""")
        calls, source, target, mode, race, state = out
        self.assertEqual((calls, source, target, mode, race), (["cancel", "stop", "boot"], True, True, "2", None))
        # v2.4.4: 주사위는 비워 두고 지난 판의 눈은 fix 에만 둔다. 그래서 새 방식에서도 구간마다 직접 던진다.
        self.assertEqual(state, dict(field="NIKKEI225", me="용기", cpu="성실", lines=[], dice=[],
                                     fix=dict(dice=[6, 1, 5], lines=[2, 0, 1]),
                                     stage=3, max=3, raced=0, counted=False, record=dict(w=0, l=2, d=0)))
        flip = _func(self.src, "flipDuel")
        self.assertLess(flip.index("cancelPending()"), flip.index("loadState()"))

    def test_manual_progress_controls(self):
        source = self.src
        pick = _func(source, "stage2")
        self.assertLess(pick.index('data-next="3"'), pick.index('id="heroes"'))
        self.assertNotIn("autoGo", source)
        self.assertNotIn("go(3)", _func(source, "cpuPick"))
        self.assertNotIn("go(4)", _func(source, "runSeg"))
        self.assertIn('data-next="4"', _func(source, "showRoller"))

    def test_flip_waits_for_each_roll_with_fixed_faces(self):
        """v2.4.4: 같은 전장·금리 도전은 주사위 버튼을 누를 때까지 기다리고, 누르면 지난 판의 눈과 대사가 나온다."""
        out = self.js("fixedFace roll nextSegment showRoller segRange codeOf faceCode", """
const el = {}, doc = id => (el[id] = el[id] || {hidden:false, innerHTML:'', disabled:false, textContent:''});
const document = {getElementById: doc, querySelector: () => doc('q')};
const f = {seg_end:[119,239,357], dates:Array.from({length:358},(_, i)=>String(1997+Math.floor(i/12))+'-01'), combos:{}};
const F = () => f, save = () => {}, SFX = {play(){}}, dieHTML = () => '', slotHTML = () => '', race = null;
const rateOf = () => ({lines:['a','b','c']}), rollerSay = () => {};
let ticks, shown = [], ran = [];
function every(fn){ ticks = fn; }
function rnd(){ return 0; }
function presentRate(k, cb){ shown.push(k); }
let S = {dice:[], lines:[], raced:0, max:3, fix:{dice:[6,1,5], lines:[2,0,1]}};
const log = [];
for (let k = 0; k < 3; k++) {
  nextSegment();
  log.push([shown.length, /rollBtn/.test(el.roller.innerHTML), /지난 판과 같은 금리/.test(el.roller.innerHTML)]);
  el.rollBtn = {disabled:false};
  roll(); let stop = false; while (!stop) ticks(() => { stop = true; });
  S.raced = k + 1;
}
const fixedLog = [S.dice, S.lines, shown];
S = {dice:[], lines:[], raced:0, max:3, fix:null}; shown = [];
nextSegment(); const plain = /지난 판과 같은 금리/.test(el.roller.innerHTML);
el.rollBtn = {disabled:false}; roll(); let stop2 = false; while (!stop2) ticks(() => { stop2 = true; });
console.log(JSON.stringify([log, fixedLog, plain, S.dice, S.lines]));
""")
        log, fixed, plain, dice, lines = out
        self.assertEqual(log, [[0, True, True], [1, True, True], [2, True, True]])
        self.assertEqual(fixed, [[6, 1, 5], [2, 0, 1], [0, 1, 2]])
        self.assertFalse(plain)
        self.assertEqual((dice, lines), ([1], [0]))
        again = self.src[self.src.index('act === "again"'):]
        self.assertIn("S.fix = null", again[:again.index("\n")])
        self.assertIn("S.fix = null", _func(self.src, "pickField"))

    def test_preloaded_and_ordinary_segments(self):
        out = self.js("runSeg nextSegment codeOf faceCode segRange", """
const F=()=>({combos:{},seg_end:[119,239,357]}), save=()=>{}, rollerSay=()=>{};
let S, log;
function play(dice,raced) {
  S={dice,raced}; log=[];
  nextSegment(); return log;
}
const race={setCombo(){},run(a,b,done){log.push([a,b]);done()}};
function showRoller(){log.push('roller')}
function presentRate(k,done){log.push(k);done()}
console.log(JSON.stringify([play([6,1,5],0),play([6],0),play([6,1,5],1),play([],0)]));
""")
        chain = [0, [0, 119], 1, [119, 239], 2, [239, 357], "roller"]
        self.assertEqual(out, [chain, [0, [0, 119], "roller"], chain[2:], ["roller"]])


if __name__ == "__main__":
    unittest.main()
