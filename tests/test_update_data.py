"""scripts/update_data.py 시험(표준 라이브러리 unittest).

실행:  python3 -m unittest discover -s tests -v

- 실제 data/ 는 건드리지 않는다. 시험마다 스크립트와 data/ 를 임시 폴더에 복사해서 돌린다.
- 인터넷에 접속하지 않는다. 내려받기는 저장된 원본 스냅샷(BASE_RUN)으로 바꿔 끼운다.
- 저장 실패는 스크립트의 checkpoint(단계 표시)를 바꿔 끼워 흉내 낸다.
- 이 컴퓨터에만 있는 데이터가 없으면(예: GitHub에서 받은 복사본) 데이터가 필요한 시험은 건너뛴다.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import importlib.util
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "scripts" / "update_data.py"
BASE_RUN = "20261128T050030Z"      # 가장 최근 확정 실행(규칙 2)
FIRST_RUN = "20261128T031147Z"     # 첫 확정 실행(규칙 1)
ORIGINAL_LOG_RUNS = {FIRST_RUN, "20261128T045912Z", BASE_RUN}
PUBLIC_NUMBER_RE = re.compile(r"(?<![\w.])\d{3,}\.\d+")


def have_data() -> bool:
    return (REPO / "data" / "manifests" / f"{BASE_RUN}.json").exists() and \
        (REPO / "data" / "raw" / "yahoo" / f"SP500TR_{BASE_RUN}.json").exists()


_counter = 0


def load_module(path: Path):
    global _counter
    _counter += 1
    spec = importlib.util.spec_from_file_location(f"update_data_t{_counter}", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Injected(OSError):
    """흉내 낸 디스크 오류(처리되는 오류)."""


class HardCrash(BaseException):
    """흉내 낸 강제 종료(전원 차단처럼 정리 코드가 돌지 않음)."""


class Env:
    """임시 복사본 하나."""

    def __init__(self):
        self.dir = Path(tempfile.mkdtemp(prefix="rr_test_"))
        (self.dir / "scripts").mkdir()
        shutil.copy2(SCRIPT, self.dir / "scripts" / "update_data.py")
        shutil.copytree(REPO / "data", self.dir / "data",
                        ignore=shutil.ignore_patterns("local"))
        self.m = load_module(self.dir / "scripts" / "update_data.py")
        self.clock = dt.datetime(2026, 11, 28, 6, 0, 0, tzinfo=dt.timezone.utc)
        self.fixed_clock: list[dt.datetime] = []
        self.m.utc_now = self._now
        self.m._sleep = lambda s: None
        raw = self.dir / "data" / "raw"
        self.payload: dict[str, object] = {
            "fred": (raw / "fred" / f"BAMLH0A0HYM2_{BASE_RUN}.csv").read_bytes(),
            "sp": (raw / "yahoo" / f"SP500TR_{BASE_RUN}.json").read_bytes(),
            "gspc": (raw / "yahoo" / f"GSPC_{BASE_RUN}.json").read_bytes(),
            "dam": (raw / "damodaran" / f"histretSP_{BASE_RUN}.html").read_bytes(),
        }
        self.m.fetch = self._fetch
        self.fault: tuple[str, type] | None = None
        self.m.checkpoint = self._checkpoint
        self.out = ""

    # --- 바꿔 끼우는 함수들 ---
    def _now(self):
        if self.fixed_clock:
            return self.fixed_clock.pop(0)
        t = self.clock
        self.clock += dt.timedelta(seconds=7)
        return t

    def _fetch(self, url, ua, tries=3):
        key = ("fred" if "fredgraph" in url else "sp" if "%5ESP500TR" in url else
               "gspc" if "%5EGSPC" in url else "dam" if "adamodar" in url else None)
        v = self.payload[key]
        if isinstance(v, Exception):
            raise v
        return v

    def _checkpoint(self, name):
        if self.fault and self.fault[0] == name:
            exc = self.fault[1]
            self.fault = None
            raise exc(28, f"흉내 낸 저장 실패({name})") if exc is Injected else exc(name)

    # --- 실행 ---
    def run(self, *args) -> int:
        o, e = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(o), contextlib.redirect_stderr(e):
            code = self.m.main(list(args))
        self.out = o.getvalue() + e.getvalue()
        return code

    # --- 자료 바꾸기 ---
    def yahoo(self, key):
        return json.loads(self.payload[key])

    def set_yahoo(self, key, j):
        self.payload[key] = json.dumps(j).encode()

    def advance_data(self):
        """새 거래일(2026-11-30)과 새 FRED 행(2026-11-27)을 가짜로 붙이고 시각을 12-01로 옮긴다.
        규칙 2 때문에 11-30은 잠정치로 빠지고, 11-27이 새로 들어가 결과가 이전 버전과 달라진다."""
        self.add_yahoo_day(dt.date(2026, 11, 30))
        fred = self.payload["fred"].decode()
        last_val = fred.strip().splitlines()[-1].split(",")[1]
        self.payload["fred"] = (fred + f"2026-11-27,{last_val}\n").encode()
        self.clock = dt.datetime(2026, 12, 1, 0, 0, 0, tzinfo=dt.timezone.utc)

    def add_yahoo_day(self, day):
        t = int(dt.datetime.combine(day, dt.time(14, 30), tzinfo=dt.timezone.utc).timestamp())
        for key in ("sp", "gspc"):
            j = self.yahoo(key)
            r = j["chart"]["result"][0]
            r["timestamp"].append(t)
            for arr in (r["indicators"]["quote"][0], r["indicators"]["adjclose"][0]):
                for k, v in arr.items():
                    v.append(v[-1])
            self.set_yahoo(key, j)

    def drop_dates(self, key, pred):
        j = self.yahoo(key)
        r = j["chart"]["result"][0]
        keep = [i for i, t in enumerate(r["timestamp"]) if not pred(
            (dt.datetime.fromtimestamp(t, dt.timezone.utc) - dt.timedelta(hours=5)).date())]
        r["timestamp"] = [r["timestamp"][i] for i in keep]
        for arr in (r["indicators"]["quote"][0], r["indicators"]["adjclose"][0]):
            for k in arr:
                arr[k] = [arr[k][i] for i in keep]
        self.set_yahoo(key, j)

    def set_close(self, key, day: dt.date, fn):
        j = self.yahoo(key)
        r = j["chart"]["result"][0]
        for i, t in enumerate(r["timestamp"]):
            if (dt.datetime.fromtimestamp(t, dt.timezone.utc) - dt.timedelta(hours=5)).date() == day:
                r["indicators"]["quote"][0]["close"][i] = fn(r["indicators"]["quote"][0]["close"][i])
        self.set_yahoo(key, j)

    def set_fred_value(self, day: str, value: str):
        lines = self.payload["fred"].decode().splitlines()
        hit = [i for i, l in enumerate(lines) if l.startswith(day + ",")]
        assert len(hit) == 1
        lines[hit[0]] = f"{day},{value}"
        self.payload["fred"] = ("\n".join(lines) + "\n").encode()

    def fred_value(self, day: str) -> str:
        for l in self.payload["fred"].decode().splitlines():
            if l.startswith(day + ","):
                return l.split(",")[1]
        raise KeyError(day)

    # --- 상태 읽기 ---
    def p(self, *parts) -> Path:
        return self.dir.joinpath(*parts)

    def manifests(self) -> list[str]:
        return sorted(x.stem for x in self.p("data", "manifests").glob("*.json"))

    def log(self) -> list[dict]:
        import csv
        with self.p("data", "update_log.csv").open(encoding="utf-8") as f:
            return list(csv.DictReader(f))

    def new_log(self) -> list[dict]:
        return [r for r in self.log() if r["run_id"] not in ORIGINAL_LOG_RUNS]

    def files(self, *parts) -> list[str]:
        d = self.p(*parts)
        return sorted(x.name for x in d.iterdir()) if d.exists() else []

    def latest_ok(self) -> bool:
        manifests = self.m.load_manifests()
        rid = max(manifests)
        return not self.m.verify_run(rid, manifests[rid])

    def close(self):
        for root, dirs, files in os.walk(self.dir):
            for n in dirs + files:
                p = os.path.join(root, n)
                try:
                    os.chmod(p, os.stat(p).st_mode | stat.S_IWUSR)
                except OSError:
                    pass
        shutil.rmtree(self.dir, ignore_errors=True)


@unittest.skipUnless(have_data(), "이 컴퓨터의 data/ 가 필요함")
class Base(unittest.TestCase):
    def setUp(self):
        self.env = Env()
        self.base_manifests = self.env.manifests()

    def tearDown(self):
        self.env.close()

    # 공통 확인
    def assert_public_clean(self):
        """업로드되는 기록(새 매니페스트, 새 로그 줄)에 지수 값처럼 보이는 숫자가 없어야 한다."""
        e = self.env
        for rid in e.manifests():
            if rid in self.base_manifests:
                continue
            text = e.p("data", "manifests", f"{rid}.json").read_text(encoding="utf-8")
            self.assertEqual(PUBLIC_NUMBER_RE.findall(text), [], rid)
        for r in e.new_log():
            self.assertEqual(PUBLIC_NUMBER_RE.findall(json.dumps(r, ensure_ascii=False)), [], r)

    def assert_consistent(self):
        """검증·전체 재현이 통과하고, 남은 준비 흔적이 없어야 한다."""
        e = self.env
        self.assertEqual(e.run("--verify"), 0, e.out)
        self.assertEqual(e.run("--rebuild", "all"), 0, e.out)
        self.assertEqual(e.files("data", "processed", ".staging"), [])
        self.assertEqual([x for x in e.files("data", "raw", "fred_pending") if x.endswith(".csv")], [])
        self.assertTrue(e.latest_ok())
        self.assert_public_clean()

    def assert_unchanged_from_base(self):
        """기존 확정 실행과 최신본이 그대로인지."""
        e = self.env
        self.assertEqual(e.manifests(), self.base_manifests)
        self.assertTrue(e.latest_ok())
        self.assertEqual(sorted(e.files("data", "raw", "fred")),
                         [f"BAMLH0A0HYM2_{FIRST_RUN}.csv", f"BAMLH0A0HYM2_{BASE_RUN}.csv"])

    def last_status(self) -> str:
        return self.env.new_log()[-1]["status"]


# ---------------------------------------------------------------------------
# 1. 정상 실행과 재현
# ---------------------------------------------------------------------------
class TestNormal(Base):
    def test_old_runs_reproduce_with_new_code(self):
        self.assertEqual(self.env.run("--rebuild", FIRST_RUN), 0, self.env.out)
        self.assertEqual(self.env.run("--rebuild", BASE_RUN), 0, self.env.out)
        self.assertEqual(self.env.run("--verify"), 0, self.env.out)

    def test_update_same_data(self):
        e = self.env
        self.assertEqual(e.run(), 0, e.out)
        new = [x for x in e.manifests() if x not in self.base_manifests]
        self.assertEqual(len(new), 1)
        rid = new[0]
        # 같은 원본 → 월말 자료는 이전 버전과 바이트 단위로 같아야 한다
        self.assertEqual(e.p("data/processed/versions", rid, "monthly.csv").read_bytes(),
                         e.p("data/processed/versions", BASE_RUN, "monthly.csv").read_bytes())
        m = json.loads(e.p("data/manifests", f"{rid}.json").read_text(encoding="utf-8"))
        self.assertEqual(m["warnings"], [])
        self.assertEqual(m["checks"]["monthly_date_vs_calendar_month_end"],
                         {"calendar_month_end": 251, "weekend_to_last_weekday": 99,
                          "last_weekday_closed": 8, "moved_from_calendar_month_end": 107})
        self.assertIn(f"BAMLH0A0HYM2_{rid}.csv", e.files("data/raw/fred"))
        self.assertEqual(self.last_status(), "ok")
        self.assertTrue(e.p("data/local/update.lock").is_file())
        self.assert_consistent()

    def test_update_with_new_data(self):
        e = self.env
        e.advance_data()
        self.assertEqual(e.run(), 0, e.out)
        rid = e.manifests()[-1]
        m = json.loads(e.p("data/manifests", f"{rid}.json").read_text(encoding="utf-8"))
        self.assertEqual(m["outputs"][f"data/processed/versions/{rid}/sp500tr.csv"]["last"],
                         "2026-11-27")
        self.assertEqual(m["outputs"][f"data/processed/versions/{rid}/junk_spread_daily.csv"]["last"],
                         "2026-11-27")
        self.assert_consistent()
        # 한 번 더(재실행): 이번에는 겹치는 날이 하나 늘어난 채로 정상 통과
        self.assertEqual(e.run(), 0, e.out)
        self.assert_consistent()


# ---------------------------------------------------------------------------
# 2. 데이터 훼손·누락
# ---------------------------------------------------------------------------
class TestCorruption(Base):
    def test_version_file_extra_newline(self):
        e = self.env
        f = e.p("data/processed/versions", BASE_RUN, "monthly.csv")
        f.write_bytes(f.read_bytes() + b"\n")
        self.assertEqual(e.run("--rebuild", BASE_RUN), 1, e.out)
        self.assertIn(f"data/processed/versions/{BASE_RUN}/monthly.csv", e.out)
        self.assertEqual(e.run("--verify"), 1, e.out)
        self.assertEqual(e.run(), 2, e.out)
        self.assertEqual(self.last_status(), "stopped")
        self.assertIn("monthly.csv", e.out)
        self.assertEqual(e.manifests(), self.base_manifests)
        self.assert_public_clean()

    def test_old_fred_snapshot_removed(self):
        e = self.env
        src = e.p("data/raw/fred", f"BAMLH0A0HYM2_{FIRST_RUN}.csv")
        shutil.move(src, e.dir / "moved_away.csv")
        self.assertEqual(e.run(), 2, e.out)
        self.assertIn(f"data/raw/fred/BAMLH0A0HYM2_{FIRST_RUN}.csv", e.out)
        self.assertEqual(e.manifests(), self.base_manifests)   # 새 실행이 성공하면 안 된다
        self.assertEqual(e.run("--rebuild", FIRST_RUN), 1, e.out)
        self.assertEqual(e.run("--rebuild", BASE_RUN), 1, e.out)
        # 파일을 되돌리면 다시 정상
        shutil.move(e.dir / "moved_away.csv", src)
        self.assertEqual(e.run(), 0, e.out)
        self.assert_consistent()

    def test_raw_yahoo_modified(self):
        e = self.env
        f = e.p("data/raw/yahoo", f"SP500TR_{FIRST_RUN}.json")
        f.chmod(0o644)
        f.write_bytes(f.read_bytes() + b" ")
        self.assertEqual(e.run(), 2, e.out)
        self.assertEqual(e.run("--rebuild", FIRST_RUN), 1, e.out)
        self.assertEqual(e.manifests(), self.base_manifests)

    def test_manifest_broken(self):
        e = self.env
        e.p("data/manifests", f"{BASE_RUN}.json").write_text("{", encoding="utf-8")
        self.assertEqual(e.run(), 2, e.out)
        self.assertIn("manifest_broken", e.new_log()[-1]["note"])
        self.assertEqual(e.run("--verify"), 2, e.out)

    def test_history_changed(self):
        e = self.env
        f = e.p("data/raw/BAMLH0A0HYM2_history.csv")
        f.chmod(0o644)
        f.write_bytes(f.read_bytes() + b"\n")
        self.assertEqual(e.run(), 2, e.out)
        self.assertEqual(e.run("--rebuild", BASE_RUN), 1, e.out)

    def test_missing_committed_manifest_stops_before_recovery(self):
        e = self.env
        manifest = e.p("data/manifests", f"{BASE_RUN}.json")
        manifest.rename(e.dir / "saved_manifest.json")
        version = e.p("data/processed/versions", BASE_RUN)
        fred = e.p("data/raw/fred", f"BAMLH0A0HYM2_{BASE_RUN}.csv")
        self.assertEqual(e.run("--verify"), 1, e.out)
        self.assertIn(manifest.name, e.out)
        self.assertEqual(e.run("--rebuild", "all"), 1, e.out)
        self.assertEqual(e.run(), 2, e.out)
        self.assertIn(manifest.name, e.out)
        self.assertTrue(version.is_dir())
        self.assertTrue(fred.is_file())
        self.assertEqual(e.manifests(), [FIRST_RUN])

    def test_missing_manifest_without_success_log_stops(self):
        e = self.env
        e.p("data/manifests", f"{BASE_RUN}.json").rename(e.dir / "saved_manifest.json")
        log = e.p("data/update_log.csv")
        log.write_bytes(b"".join(row for row in log.read_bytes().splitlines(keepends=True)
                                 if not row.startswith(BASE_RUN.encode())))
        self.assertEqual(e.run(), 2, e.out)
        self.assertIn(f"{BASE_RUN}.json", e.out)
        self.assertTrue(e.p("data/processed/versions", BASE_RUN).is_dir())
        self.assertTrue(e.p("data/raw/fred", f"BAMLH0A0HYM2_{BASE_RUN}.csv").is_file())

    def test_version_reader_ignores_legacy_copies_and_update_archives_them(self):
        e = self.env
        legacy = e.p("data/processed/monthly_audit.csv")
        legacy.write_bytes(b"broken\n")
        analysis = e.p("scripts/junk_lag_sensitivity.py")
        shutil.copy2(REPO / "scripts" / analysis.name, analysis)
        result = subprocess.run([sys.executable, "-B", str(analysis)], cwd=e.dir,
                                capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        output, = e.p("results").glob("*.json")
        actual = json.loads(output.read_bytes())
        expected = json.loads((REPO / "results/junk_lag_sensitivity_20261128T055000Z.json").read_bytes())
        for key in ("input_run_id", "input_sha256", "months", "alternatives"):
            self.assertEqual(actual[key], expected[key])
        self.assertEqual(e.run("--verify"), 0, e.out)
        self.assertEqual(e.run(), 0, e.out)
        self.assertFalse(legacy.exists())
        self.assertEqual(e.p("data/local/legacy_latest", legacy.name).read_bytes(), b"broken\n")
        self.assert_consistent()

    def test_extra_file_in_version_folder(self):
        e = self.env
        e.p("data/processed/versions", BASE_RUN, "extra.csv").write_text("x\n")
        self.assertEqual(e.run("--rebuild", BASE_RUN), 1, e.out)
        self.assertEqual(e.run(), 2, e.out)


# ---------------------------------------------------------------------------
# 3. 입력 자료 이상
# ---------------------------------------------------------------------------
class TestInputs(Base):
    DAY = "2026-06-01"   # 기존 자료와 겹치는, 값이 있는 날

    def _stopped(self, code_word: str):
        e = self.env
        self.assertEqual(e.run(), 2, e.out)
        self.assertEqual(self.last_status(), "stopped")
        self.assertIn(code_word, e.new_log()[-1]["note"])
        rid = e.new_log()[-1]["run_id"]
        # 새 FRED 스냅샷은 사용 안 됨 폴더에만 있어야 한다
        self.assertIn(f"BAMLH0A0HYM2_{rid}.csv", e.files("data/raw/fred_rejected"))
        self.assertTrue(e.p("data/local/runs", rid, "stop_detail.txt").exists())
        self.assert_unchanged_from_base()
        self.assert_public_clean()
        return rid

    def test_fred_diff_over_tolerance_then_rerun(self):
        e = self.env
        v = Decimal(e.fred_value(self.DAY))
        e.set_fred_value(self.DAY, str(v + Decimal("0.06")))
        rid = self._stopped("fred_mismatch")
        detail = e.p("data/local/runs", rid, "stop_detail.txt").read_text(encoding="utf-8")
        self.assertIn(str(v + Decimal("0.06")), detail)              # 값은 로컬 상세에만
        self.assertNotIn(str(v + Decimal("0.06")), e.new_log()[-1]["note"])
        # 원래 자료로 다시 실행하면 정상
        e.payload["fred"] = e.p("data/raw/fred", f"BAMLH0A0HYM2_{BASE_RUN}.csv").read_bytes()
        self.assertEqual(e.run(), 0, e.out)
        self.assert_consistent()

    def test_fred_diff_exactly_tolerance_passes(self):
        e = self.env
        e.set_fred_value(self.DAY, str(Decimal(e.fred_value(self.DAY)) + Decimal("0.05")))
        self.assertEqual(e.run(), 0, e.out)
        self.assert_consistent()

    def test_fred_diff_just_over_tolerance(self):
        e = self.env
        e.set_fred_value(self.DAY, str(Decimal(e.fred_value(self.DAY)) + Decimal("0.0500001")))
        self._stopped("fred_mismatch")

    def test_fred_nan(self):
        self.env.set_fred_value(self.DAY, "NaN")
        self._stopped("fred_format")

    def test_fred_empty_file(self):
        self.env.payload["fred"] = b""
        self._stopped("fred_empty")

    def test_fred_bad_date(self):
        e = self.env
        e.payload["fred"] = e.payload["fred"].replace(b"2026-06-01,", b"2026-13-01,")
        self._stopped("fred_format")

    def test_sp_revision_hides_values(self):
        e = self.env
        e.set_close("sp", dt.date(2020, 5, 5), lambda c: c + 1.0)
        rid = self._stopped("sp_revision")
        self.assertIn("2020-05-05", e.out)

    def test_sp_wrong_symbol(self):
        e = self.env
        j = e.yahoo("sp")
        marker = "3.14159265359"
        j["chart"]["result"][0]["meta"]["symbol"] = marker
        e.set_yahoo("sp", j)
        rid = self._stopped("yahoo_symbol")
        self.assertNotIn(marker, e.new_log()[-1]["note"])
        self.assertNotIn(marker, e.out)
        self.assertIn(marker, e.p("data/local/runs", rid, "stop_detail.txt").read_text())

    def test_sp_null_close(self):
        self.env.set_close("sp", dt.date(2015, 6, 15), lambda c: None)
        self._stopped("yahoo_null")

    def test_sp_missing_interior_day(self):
        self.env.drop_dates("sp", lambda d: d == dt.date(2026, 10, 30))   # 10월 마지막 거래일
        self._stopped("calendar_mismatch")

    def test_whole_month_missing_in_both(self):
        e = self.env
        for key in ("sp", "gspc"):
            e.drop_dates(key, lambda d: (d.year, d.month) == (2025, 7))
        self._stopped("calendar_mismatch")

    def test_stale_yahoo_responses_stop_even_when_both_agree(self):
        e = self.env
        e.clock = dt.datetime(2026, 12, 10, 23, tzinfo=dt.timezone.utc)
        self._stopped("sp_latest_date")
        self.assertIn("2026-12-10", e.out)

    def test_yahoo_before_cutoff_can_use_previous_session(self):
        self.env.clock = dt.datetime(2026, 11, 30, 22, 59, tzinfo=dt.timezone.utc)
        self.assertEqual(self.env.run(), 0, self.env.out)

    def test_missing_session_immediately_before_provisional_day_stops(self):
        e = self.env
        e.add_yahoo_day(dt.date(2026, 12, 1))
        e.clock = dt.datetime(2026, 12, 2, tzinfo=dt.timezone.utc)
        self._stopped("calendar_mismatch")
        self.assertIn("2026-11-30", e.out)

    def test_completed_month_waits_for_fred_and_is_included_after_retry(self):
        e = self.env
        old_fred = e.payload["fred"]
        e.advance_data()
        fresh_fred = e.payload["fred"]
        e.payload["fred"] = old_fred
        e.add_yahoo_day(dt.date(2026, 12, 1))
        e.add_yahoo_day(dt.date(2026, 12, 2))
        e.clock = dt.datetime(2026, 12, 3, tzinfo=dt.timezone.utc)
        self._stopped("fred_stale")
        e.payload["fred"] = fresh_fred
        self.assertEqual(e.run(), 0, e.out)
        rid = e.manifests()[-1]
        monthly = e.m.load_manifests()[rid]["outputs"][f"data/processed/versions/{rid}/monthly.csv"]
        self.assertEqual(monthly["last"], "2026-11-30")
        self.assertEqual(monthly["rows"], 359)

    def test_sp_start_changed(self):
        self.env.drop_dates("sp", lambda d: d.year == 1988 and d.month == 1)
        self._stopped("sp_start")

    def test_gspc_mismatch(self):
        self.env.drop_dates("gspc", lambda d: d == dt.date(2010, 3, 3))
        self._stopped("gspc_mismatch")

    def test_damodaran_format_changed_warns(self):
        e = self.env
        e.payload["dam"] = b"<html><body>new layout</body></html>"
        self.assertEqual(e.run(), 0, e.out)
        m = json.loads(e.p("data/manifests", f"{e.manifests()[-1]}.json").read_text(encoding="utf-8"))
        self.assertTrue(any("Damodaran" in w and "읽지 못함" in w for w in m["warnings"]), m["warnings"])
        self.assert_consistent()

    def test_gspc_download_failure_warns(self):
        e = self.env
        e.payload["gspc"] = RuntimeError("network")
        self.assertEqual(e.run(), 0, e.out)
        m = json.loads(e.p("data/manifests", f"{e.manifests()[-1]}.json").read_text(encoding="utf-8"))
        self.assertTrue(any("^GSPC" in w for w in m["warnings"]))
        self.assert_consistent()

    def test_required_download_failure(self):
        e = self.env
        marker = "3.14159265359"
        e.payload["sp"] = RuntimeError(f"network down: {marker}")
        self.assertEqual(e.run(), 1, e.out)
        self.assertEqual(self.last_status(), "failed")
        row = e.new_log()[-1]
        self.assertNotIn(marker, row["note"])
        self.assertNotIn(marker, e.out)
        self.assertIn(marker, e.p("data/local/runs", row["run_id"], "error.txt").read_text())
        self.assert_unchanged_from_base()
        e.payload["sp"] = e.p("data/raw/yahoo", f"SP500TR_{BASE_RUN}.json").read_bytes()
        self.assertEqual(e.run(), 0, e.out)
        self.assert_consistent()


# ---------------------------------------------------------------------------
# 4. 저장 실패와 재실행
# ---------------------------------------------------------------------------
PRE_COMMIT = ["raw_saved", "staged_file:junk_spread_daily.csv", "staged_file:monthly.csv",
              "staged", "fred_moved", "version_moved"]
POST_COMMIT = ["manifest_written", "logged"]


class TestStorageFailure(Base):
    def _then_rerun_ok(self):
        e = self.env
        self.assertEqual(e.run(), 0, e.out)
        self.assert_consistent()

    def test_handled_failure_before_commit(self):
        for step in PRE_COMMIT:
            with self.subTest(step=step):
                self.env.close()
                self.env = Env()
                e = self.env
                e.advance_data()
                e.fault = (step, Injected)
                self.assertEqual(e.run(), 1, e.out)
                self.assertEqual(self.last_status(), "failed")
                rid = e.new_log()[-1]["run_id"]
                self.assert_unchanged_from_base()     # 기존 결과·최신본 그대로
                self.assertIn(f"BAMLH0A0HYM2_{rid}.csv", e.files("data/raw/fred_rejected"))
                self.assertEqual(e.run("--verify"), 0, e.out)
                self._then_rerun_ok()

    def test_hard_crash_before_commit(self):
        for step in PRE_COMMIT:
            with self.subTest(step=step):
                self.env.close()
                self.env = Env()
                e = self.env
                e.advance_data()
                e.fault = (step, HardCrash)
                with self.assertRaises(HardCrash):
                    e.run()
                # 정리 코드가 돌지 않은 상태: 최신본과 확정 실행은 그대로여야 한다
                self.assertEqual(e.manifests(), self.base_manifests)
                self.assertTrue(e.latest_ok())
                self._then_rerun_ok()
                statuses = [r["status"] for r in e.new_log()]
                self.assertIn("recovered", statuses)
                crashed = e.new_log()[0]["run_id"]
                self.assertIn(f"BAMLH0A0HYM2_{crashed}.csv", e.files("data/raw/fred_rejected"))

    def test_failure_after_commit(self):
        for exc in (Injected, HardCrash):
            for step in POST_COMMIT:
                with self.subTest(step=step, kind=exc.__name__):
                    self.env.close()
                    self.env = Env()
                    e = self.env
                    e.advance_data()
                    e.fault = (step, exc)
                    if exc is HardCrash:
                        with self.assertRaises(HardCrash):
                            e.run()
                    else:
                        self.assertEqual(e.run(), 1, e.out)
                        self.assertEqual(self.last_status(), "failed_after_commit")
                    self.assertEqual(len(e.manifests()), len(self.base_manifests) + 1)
                    committed = e.manifests()[-1]
                    self.assertTrue(e.latest_ok())
                    self.assertFalse(e.p("data/processed/junk_spread_daily.csv").exists())
                    self.assertFalse(e.p("data/processed/sp500tr.csv").exists())
                    self._then_rerun_ok()
                    ok_rows = [r for r in e.log() if r["run_id"] == committed and r["status"] == "ok"]
                    self.assertEqual(len(ok_rows), 1)

    def test_torn_log_row_is_archived_and_recovered(self):
        e = self.env
        path = e.p("data/update_log.csv")
        prefix = b"".join(path.read_bytes().splitlines(keepends=True)[:-1])
        tail = f"{BASE_RUN},update,,o".encode()
        path.write_bytes(prefix + tail)
        self.assertEqual(e.run("--verify"), 2, e.out)
        self.assertEqual(path.read_bytes(), prefix + tail)
        self.assertEqual(e.run(), 0, e.out)
        self.assertTrue(path.read_bytes().startswith(prefix))
        saved, = e.p("data/local/incomplete").glob("*/update_log_tail")
        self.assertEqual(saved.read_bytes(), tail)
        ok_rows = [r for r in e.log() if r["run_id"] == BASE_RUN and r["status"] == "ok"]
        self.assertEqual(len(ok_rows), 1)
        self.assert_consistent()

    def test_failed_log_replace_keeps_previous_log(self):
        e = self.env
        log = e.p("data/update_log.csv")
        old_log = log.read_bytes()
        replace = os.replace

        def fail_log_replace(source, dest):
            if dest == log:
                raise HardCrash("log replacement interrupted")
            return replace(source, dest)

        with patch.object(e.m.os, "replace", fail_log_replace):
            with self.assertRaises(HardCrash):
                e.run()
        self.assertEqual(log.read_bytes(), old_log)
        self.assertTrue(e.latest_ok())
        self.assertEqual(e.run("--verify"), 1, e.out)
        self.assertIn("성공 로그 없음", e.out)
        self._then_rerun_ok()
        self.assertEqual(list(log.parent.glob(".update_log.csv.tmp-*")), [])

    def test_disk_error_while_saving_raw(self):
        e = self.env
        real = e.m.atomic_write
        calls = {"n": 0}

        def flaky(path, b, readonly=False, overwrite=False):
            calls["n"] += 1
            if calls["n"] == 2:       # 두 번째 원본(S&P TR) 저장 중 실패
                raise Injected(28, "disk full")
            return real(path, b, readonly, overwrite)
        e.m.atomic_write = flaky
        self.assertEqual(e.run(), 1, e.out)
        e.m.atomic_write = real
        self.assert_unchanged_from_base()
        self._then_rerun_ok()


# ---------------------------------------------------------------------------
# 5. 잠금과 실행 ID
# ---------------------------------------------------------------------------
class TestLockAndRunId(Base):
    def test_live_lock_blocks(self):
        e = self.env
        child = """import sys, update_data
def no_network(*args):
    raise AssertionError("concurrent update reached download")
update_data.fetch = no_network
sys.exit(update_data.main())
"""
        with e.m.acquire_lock():
            result = subprocess.run([sys.executable, "-B", "-c", child], cwd=e.p("scripts"),
                                    capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertEqual(e.manifests(), self.base_manifests)

    def test_process_exit_releases_lock_without_deleting_file(self):
        e = self.env
        child = """import os, update_data
with update_data.acquire_lock():
    os._exit(0)
"""
        result = subprocess.run([sys.executable, "-B", "-c", child], cwd=e.p("scripts"),
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(e.p("data/local/update.lock").is_file())
        self.assertEqual(e.run(), 0, e.out)
        self.assert_consistent()

    def test_same_second_runs_get_distinct_ids(self):
        e = self.env
        t = dt.datetime(2026, 11, 28, 7, 0, 0, tzinfo=dt.timezone.utc)
        e.fixed_clock = [t, t, t, t, t + dt.timedelta(seconds=1)]
        self.assertEqual(e.run(), 0, e.out)
        self.assertEqual(e.run(), 0, e.out)
        new = [x for x in e.manifests() if x not in self.base_manifests]
        self.assertEqual(len(new), 2)
        self.assertEqual(len(set(new)), 2)
        self.assert_consistent()


# ---------------------------------------------------------------------------
# 6. 함수 단위(데이터 없이도 실행)
# ---------------------------------------------------------------------------
class TestUnits(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.m = load_module(SCRIPT)

    def fred(self, rows: str) -> bytes:
        return ("observation_date,BAMLH0A0HYM2\n" + rows).encode()

    def merge(self, snap_rows: str):
        h = self.m.parse_fred_csv(self.fred("2026-01-02,3.00\n2026-01-05,3.10\n2026-01-06,\n"), "h")
        s = self.m.parse_fred_csv(self.fred(snap_rows), "s")
        return self.m.merge_junk(h, [("s", s)])

    def test_tolerance_boundaries(self):
        ok = "2026-01-02,3.00\n2026-01-05,{}\n2026-01-06,\n2026-01-07,3.20\n"
        merged, checks = self.merge(ok.format("3.15"))
        self.assertEqual(checks[0]["days_over_tolerance"], 0)
        self.assertEqual(merged[dt.date(2026, 1, 5)][0], "3.10")   # 기존 값 유지
        for bad in ("3.1500001", "3.16", "3.0499999"):
            with self.assertRaises(self.m.StopForPM) as cm:
                self.merge(ok.format(bad))
            self.assertNotIn(bad, cm.exception.public)             # 공개 문구에 값 없음
            self.assertIn(bad, cm.exception.detail)

    def test_non_finite_and_bad_numbers(self):
        for v in ("NaN", "nan", "inf", "-Infinity", "1e1", "3,1", "abc", "0x10"):
            with self.subTest(v=v), self.assertRaises(self.m.StopForPM):
                self.m.parse_fred_csv(self.fred(f'2026-01-02,"{v}"\n'), "x")

    def test_empty_and_bad_files(self):
        for b in (b"", b"observation_date,BAMLH0A0HYM2\n", b"date,value\n2026-01-02,3\n",
                  self.fred("2026/01/02,3.00\n"), self.fred("2026-01-02,3.00,1\n"),
                  self.fred("2026-01-02,3.00\n2026-01-02,3.00\n"), b"\xff\xfe\x00"):
            with self.subTest(b=b[:30]), self.assertRaises(self.m.StopForPM):
                self.m.parse_fred_csv(b, "x")

    def test_blank_and_date_mismatch(self):
        for rows in ("2026-01-02,3.00\n2026-01-05,\n2026-01-06,\n",        # 새 쪽만 빈 값
                     "2026-01-02,3.00\n2026-01-05,3.10\n2026-01-06,3.2\n",  # 기존 쪽만 빈 값
                     "2026-01-02,3.00\n2026-01-06,\n2026-01-07,3.2\n",      # 겹치는 구간 날짜 누락
                     "2026-01-03,3.00\n2026-01-05,3.10\n2026-01-06,\n",     # 새 쪽에만 있는 날
                     "2026-02-01,3.00\n"):                                # 겹침 없음(틈)
            with self.subTest(rows=rows), self.assertRaises(self.m.StopForPM):
                self.merge(rows)

    def test_calendar(self):
        m = self.m
        self.assertEqual(m.nyse_closed_reason(dt.date(2024, 3, 29)), "Good Friday")
        self.assertEqual(m.nyse_closed_reason(dt.date(2021, 5, 31)), "Memorial Day")
        self.assertEqual(m.nyse_closed_reason(dt.date(2022, 6, 20)), "Juneteenth")
        self.assertIsNotNone(m.nyse_closed_reason(dt.date(2025, 1, 9)))
        self.assertIsNone(m.nyse_closed_reason(dt.date(2021, 12, 31)))   # 신정이 토요일인 해
        self.assertIsNone(m.nyse_closed_reason(dt.date(2026, 11, 27)))   # 추수감사절 다음 날(조기 마감)

    def test_redact(self):
        self.assertEqual(self.m.redact_public("값 12345.67 → 12345.68, 0.05%p, 2026-11-27"),
                         "값 [값 생략] → [값 생략], 0.05%p, 2026-11-27")


if __name__ == "__main__":
    unittest.main()
