"""Nikkei data preparation tests using synthetic fixtures and temporary paths."""

from contextlib import redirect_stderr, redirect_stdout
import csv
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
import io
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import prepare_nikkei225_data as prepare


D = date.fromisoformat
RUN_ID = "20261205T030000Z"
CREATED = datetime(2026, 12, 5, 3, tzinfo=timezone.utc)
JAN_END, FEB_END, MAR_END = map(D, ("1997-01-31", "1997-02-27", "1997-03-31"))
HOLIDAYS = (
    "国民の祝日・休日月日,国民の祝日・休日名称\n"
    "1996/12/23,祝日\n1997/1/1,元日\n1997/2/11,祝日\n"
    "1997/2/28,試験用休日\n1997/4/29,祝日\n"
).encode("cp932")


def fred_blob(closes):
    return prepare.make_csv(("observation_date", "NIKKEI225"), sorted(closes.items()))


def yahoo_blob(closes):
    days = sorted(closes)
    result = {
        "meta": {"symbol": "^N225", "currency": "JPY", "exchangeTimezoneName": "Asia/Tokyo", "instrumentType": "INDEX"},
        "timestamp": [int(datetime.combine(day, time(9), prepare.JPY).timestamp()) for day in days],
        "indicators": {"quote": [{"close": [closes[day] for day in days]}]},
    }
    return prepare.json_bytes({"chart": {"result": [result]}})


def read_csv(blob):
    return list(csv.DictReader(io.StringIO(blob.decode())))


class NikkeiDataTests(unittest.TestCase):
    def setUp(self):
        period = patch.multiple(prepare, START=D("1997-01-01"), END=D("1997-03-31"))
        period.start()
        self.addCleanup(period.stop)
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.sessions = prepare.trading_sessions(HOLIDAYS)
        self.closes = dict.fromkeys(self.sessions, 90)
        self.closes.update({JAN_END: 100, FEB_END: 80, MAR_END: 110, D("1997-01-30"): 150})
        days = [D("1997-01-25") + timedelta(days=offset) for offset in range(68)]
        self.spreads = dict.fromkeys(days, "5.00")
        self.spreads.update({
            D("1997-01-29"): "4.50", D("1997-01-30"): "5.20", JAN_END: "8.70",
            D("1997-02-26"): "5.20", FEB_END: "5.40", D("1997-03-30"): "5.70", MAR_END: "7.40",
        })
        self.us_monthly = prepare.make_csv(("date", "sp500tr", "junk_spread"), [
            (JAN_END, "1000.00", "5.20"),
            ("1997-02-28", "1000.00", "5.40"),
            (MAR_END, "1000.00", "5.70"),
        ])

    def junk_blob(self):
        return prepare.make_csv(("date", "junk_spread", "source"), (
            (day, value, "synthetic") for day, value in sorted(self.spreads.items())
        ))

    def make_outputs(self):
        return prepare.make_outputs({
            "tse_holidays": HOLIDAYS, "fred_price": fred_blob(self.closes),
            "yahoo_price": yahoo_blob(self.closes), prepare.US_JUNK: self.junk_blob(),
            prepare.US_MONTHLY: self.us_monthly,
        }, "price")

    def install_us_inputs(self):
        blobs = {prepare.US_JUNK: self.junk_blob(), prepare.US_MONTHLY: self.us_monthly}
        blobs[prepare.US_MANIFEST] = prepare.json_bytes({
            "run_id": prepare.US_RUN, "outputs": {
                path: {"sha256": prepare.sha256(blob)} for path, blob in blobs.items()
            },
        })
        for relative, blob in blobs.items():
            destination = self.root / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(blob)

    def fake_responses(self):
        sources = {**prepare.TR_SOURCES, "tse_holidays": prepare.CALENDAR_SOURCE, **prepare.price_sources()}
        tr_daily = b"Date of Data,Close\n1997/3/31,105.10\n"
        tr_monthly = b"Date of Data,Close\n1997/3/1,105.10\n"
        responses = {
            "nikkei_tr_daily": prepare.Response(200, tr_daily, "text/csv"),
            "nikkei_tr_monthly": prepare.Response(200, tr_monthly, "text/csv"),
            "yahoo_n225tr": prepare.Response(404, b'{"not_found": true}', "application/json"),
            "fred_n225tr": prepare.Response(404, b"not found", "text/html"),
            "fred_catalog": prepare.Response(200, b"<html>search</html>", "text/html"),
            "stooq_nk225tr": prepare.Response(200, b"<html>javascript</html>", "text/html"),
            "tse_holidays": prepare.Response(200, HOLIDAYS, "text/csv"),
            "fred_price": prepare.Response(200, fred_blob(self.closes), "text/csv"),
            "yahoo_price": prepare.Response(200, yahoo_blob(self.closes), "application/json"),
        }
        return {sources[name][0]: response for name, response in responses.items()}

    def prepare_run(self):
        self.install_us_inputs()
        with patch.object(prepare, "fetch", side_effect=self.fake_responses().__getitem__):
            return prepare.prepare(self.root, RUN_ID, CREATED)

    def test_extracts_tse_month_ends_and_cross_checks(self):
        outputs, checks = self.make_outputs()
        rows = read_csv(outputs["monthly.csv"])
        self.assertEqual([row["date"] for row in rows], [d.isoformat() for d in (JAN_END, FEB_END, MAR_END)])
        self.assertEqual(checks["price_cross_check"]["monthly_exact"], 3)
        self.assertEqual(checks["trading_days"], len(self.sessions))
        self.assertNotIn(D("1997-02-11"), self.sessions)
        audit = read_csv(outputs["monthly_audit.csv"])
        self.assertEqual(audit[1]["tse_vs_nyse_days"], "-1")
        self.assertEqual(audit[1]["junk_spread_tse_minus_nyse_pp"], "-0.20")

    def test_mdd_ignores_1989_peak_and_january_intramonth_peak(self):
        closes = {D("1989-12-29"): Decimal(500), **{day: Decimal(close) for day, close in self.closes.items()}}
        rows, checks = prepare.prepare_months(closes, {}, self.junk_blob(), self.us_monthly)
        self.assertEqual([row["drawdown_from_1997_01"] for row in rows], [Decimal(0), Decimal("-0.2"), Decimal(0)])
        self.assertEqual([row["is_new_peak"] for row in rows], [True, False, True])
        self.assertEqual(checks["mdd_from_1997_01"]["first_drawdown_pct"], 0.0)
        self.assertEqual(checks["mdd_from_1997_01"]["deepest_drawdown_pct"], -20.0)

    def test_spread_is_strictly_prior_and_nonblank(self):
        self.spreads[D("1997-01-28")] = ""
        outputs, checks = self.make_outputs()
        monthly = read_csv(outputs["monthly.csv"])
        audit = read_csv(outputs["monthly_audit.csv"])
        self.assertEqual(monthly[0]["junk_spread"], "5.20")
        self.assertEqual(audit[0]["junk_obs_date"], "1997-01-30")
        self.assertEqual(audit[2]["junk_obs_date"], "1997-03-30")
        self.assertEqual(checks["junk_signal"]["months_strictly_before_tse_date"], 3)
        self.assertEqual(checks["junk_signal"]["weekend_observation_months"], 1)
        spreads = prepare.oas_series(self.junk_blob())
        day, _ = prepare.latest_before(spreads, sorted(spreads), D("1997-01-29"))
        self.assertEqual(day, D("1997-01-27"))
        with self.assertRaisesRegex(prepare.DataError, "이전 비공백"):
            prepare.latest_before(spreads, sorted(spreads), min(spreads))

    def test_unexplained_missing_close_stops_even_with_second_source(self):
        for day in (JAN_END, D("1997-01-30")):
            with self.subTest(day=day), self.assertRaisesRegex(prepare.DataError, "TSE 날짜 차이"):
                prepare.reconcile_price(fred_blob(self.closes), yahoo_blob({**self.closes, day: None}), self.sessions)

    def test_nonfinite_negative_and_excess_difference_stop(self):
        for value in ("NaN", "Infinity", "-12", "0", "not a number"):
            with self.subTest(value=value), self.assertRaises(prepare.DataError):
                prepare.reconcile_price(fred_blob({**self.closes, JAN_END: value}), yahoo_blob(self.closes), self.sessions)
        with self.assertRaisesRegex(prepare.DataError, "허용 오차 초과"):
            prepare.reconcile_price(fred_blob(self.closes), yahoo_blob({**self.closes, JAN_END: 101}), self.sessions)
        for value in ("NaN", "Infinity", "-0.1"):
            self.spreads[D("1997-01-30")] = value
            with self.subTest(spread=value), self.assertRaises(prepare.DataError):
                self.make_outputs()

    def test_public_manifest_rejects_potential_raw_values(self):
        for payload in (
            {"note": "종가: 12345.67"}, {"note": "종가: 12,345.67"}, {"junk_spread": "4.20"},
            {"monthly_index_level": 99.01}, {"metric_pct": 1234.56}, {"junk_spread": 4},
        ):
            with self.subTest(payload=payload), self.assertRaises(prepare.DataError):
                prepare.public_manifest_bytes(payload)
        prepare.public_manifest_bytes({"checks": {"close_difference_pct": 0.00042, "months": 358}})

    def test_historic_tokyo_closing_times(self):
        with patch.object(prepare, "EASTERN", None):
            examples = {
                "1997-03-31": "1997-03-31T01:00:00-05:00",
                "1997-04-30": "1997-04-30T02:00:00-04:00",
                "2008-12-30": "2008-12-29T21:00:00-05:00",
                "2009-12-30": "2009-12-30T01:00:00-05:00",
                "2024-10-31": "2024-10-31T02:00:00-04:00",
                "2024-11-29": "2024-11-29T01:30:00-05:00",
                "2026-10-30": "2026-10-30T02:30:00-04:00",
            }
            for day, expected in examples.items():
                with self.subTest(day=day):
                    self.assertEqual(prepare.close_times(D(day))[1], expected)

    def test_verify_and_rebuild_from_saved_bytes_without_writes_or_network(self):
        manifest = self.prepare_run()
        self.assertEqual(manifest["index_type"], "price")
        self.assertEqual(manifest["tr_probes"]["yahoo_n225tr"]["http_status"], 404)
        self.assertEqual(manifest["tr_probes"]["nikkei_tr_monthly"]["available_from"], "1997-03-01")
        paths = [p for p in self.root.rglob("*") if p.is_file()]
        before = {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in paths}
        with patch.object(prepare, "ROOT", self.root), patch.object(prepare, "fetch", side_effect=AssertionError):
            with redirect_stdout(io.StringIO()):
                self.assertEqual(prepare.main(["--verify"]), 0)
                self.assertEqual(prepare.main(["--rebuild", RUN_ID]), 0)
        self.assertEqual({p: (p.stat().st_mtime_ns, p.read_bytes()) for p in self.root.rglob("*") if p.is_file()}, before)
        with self.assertRaises(prepare.DataError):
            prepare.prepare(self.root, RUN_ID, CREATED)

    def test_verify_and_rebuild_reject_tampered_input_and_output(self):
        manifest = self.prepare_run()
        raw = next(path for path in manifest["inputs"] if path.startswith("data/raw/"))
        result = str(prepare.VERSIONS / RUN_ID / "monthly.csv")
        with patch.object(prepare, "ROOT", self.root), redirect_stderr(io.StringIO()):
            for path in (raw, prepare.US_JUNK, prepare.US_MONTHLY, result):
                original = (self.root / path).read_bytes()
                (self.root / path).write_bytes(original + b"\n")
                with self.subTest(path=path):
                    self.assertEqual(prepare.main(["--verify"]), 1)
                    self.assertEqual(prepare.main(["--rebuild", RUN_ID]), 1)
                (self.root / path).write_bytes(original)

    def test_prepare_checks_pinned_junk_hash_before_network(self):
        self.install_us_inputs()
        (self.root / prepare.US_JUNK).write_bytes(self.junk_blob() + b"\n")
        with patch.object(prepare, "fetch", side_effect=AssertionError):
            with self.assertRaisesRegex(prepare.DataError, "SHA-256 불일치"):
                prepare.prepare(self.root, RUN_ID, CREATED)
        self.assertFalse((self.root / prepare.MANIFESTS / f"{RUN_ID}.json").exists())


if __name__ == "__main__":
    unittest.main()
