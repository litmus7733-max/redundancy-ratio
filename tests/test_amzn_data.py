"""AMZN 데이터 준비는 임시 디렉터리와 합성 입력으로 검증한다."""

from contextlib import redirect_stderr, redirect_stdout
import csv
from datetime import date, datetime, time, timezone
from decimal import Decimal
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import prepare_amzn_data as amzn


D = date.fromisoformat
RUN_ID = "20261206T030000Z"
CREATED = datetime(2026, 12, 6, 3, tzinfo=timezone.utc)
DATES = tuple(map(D, ("1997-05-15", "1997-05-30", "1997-06-02", "1997-06-30", "1997-07-31", "1997-08-29")))
PRICES = (0.083333334, 0.09876543, 0.100000001, 0.105555, 0.070000, 0.110000)
SPLIT = DATES[2]


def stamp(day):
    return int(datetime.combine(day, time(14, 30), timezone.utc).timestamp())


def yahoo_blob(prices=PRICES, adjusted=None, *, dates=DATES, dividends=None):
    event_stamp = stamp(SPLIT)
    events = {"splits": {str(event_stamp): {
        "date": event_stamp, "numerator": 2.0, "denominator": 1.0, "splitRatio": "2:1",
    }}}
    if dividends is not None:
        events["dividends"] = dividends
    return amzn.common.json_bytes({"chart": {"error": None, "result": [{
        "meta": {"symbol": "AMZN", "currency": "USD", "exchangeTimezoneName": "America/New_York",
                 "instrumentType": "EQUITY"},
        "timestamp": [stamp(day) for day in dates],
        "indicators": {"quote": [{"close": list(prices)}],
                       "adjclose": [{"adjclose": list(prices if adjusted is None else adjusted)}]},
        "events": events,
    }]}})


def nasdaq_blob(dates=DATES, prices=PRICES):
    rows = [{"date": day.strftime("%m/%d/%Y"), "close": f"${price:.6f}"}
            for day, price in reversed(list(zip(dates, prices, strict=True)))]
    return amzn.common.json_bytes({
        "status": {"rCode": 200},
        "data": {"symbol": "AMZN", "totalRecords": len(rows), "tradesTable": {"rows": rows}},
    })


class TestAmznData(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        inputs = {
            amzn.US_DAILY: amzn.common.make_csv(("date", "sp500tr"), ((day, 100) for day in DATES)),
            amzn.common.US_MONTHLY: amzn.common.make_csv(
                ("date", "sp500tr", "junk_spread"), ((day, 100, "3.50") for day in (DATES[1], *DATES[3:]))),
            amzn.common.US_JUNK: amzn.common.make_csv(("date", "junk_spread"), (
                ("1997-05-28", "3.5"), ("1997-05-29", ""), ("1997-05-30", "9"),
                ("1997-06-29", "3.5"), ("1997-06-30", "9"), ("1997-07-30", "3.50"),
                ("1997-08-28", "3.50"),
            )),
        }
        manifest = amzn.common.json_bytes({
            "run_id": amzn.US_RUN, "outputs": {
                path: {"sha256": amzn.common.sha256(blob)} for path, blob in inputs.items()
            },
        })
        for path, blob in {**inputs, amzn.US_MANIFEST: manifest}.items():
            output = self.root / path
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_bytes(blob)
        self.enterContext(patch.multiple(
            amzn, END=DATES[-1], MONTHS=4, EXPECTED_SPLITS={SPLIT: (2, 1)},
            ROOT=self.root, US_MANIFEST_SHA256=amzn.common.sha256(manifest),
        ))
        self.sources = {
            "yahoo": yahoo_blob(),
            "stooq": b"<!doctype html><html><body>Browser verification</body></html>",
            "nasdaq": nasdaq_blob(),
            "split_history": b"<table><tr><td>1997-06-02</td><td>2:1</td></tr></table>",
            "nasdaq_dividends": amzn.common.json_bytes({
                "status": {"rCode": 200}, "data": {
                    "exDividendDate": "N/A", "annualizedDividend": "N/A", "dividends": {"rows": None},
                },
            }),
        }
        self.enterContext(patch.object(amzn, "fetch", side_effect=self.fetch))

    def fetch(self, url):
        name = next(name for name, (source, _) in amzn.SOURCES.items() if source == url)
        return amzn.common.Response(200, self.sources[name])

    def prepare(self):
        return amzn.prepare(self.root, RUN_ID, CREATED)

    def run_cli(self, *args, result=0, message=None):
        io_log = io.StringIO()
        with redirect_stdout(io_log), redirect_stderr(io_log):
            self.assertEqual(amzn.main(list(args)), result, io_log.getvalue())
        if message:
            self.assertIn(message, io_log.getvalue())

    def test_prepare_prefers_available_nasdaq_and_builds_audit(self):
        manifest = self.prepare()
        stats = manifest["checks"]
        self.assertEqual(manifest["sources"]["independent"], "nasdaq")
        self.assertEqual(manifest["sources"]["attempts"]["stooq"]["status"], "blocked")
        self.assertIn(amzn.source_path("stooq", RUN_ID), manifest["inputs"])
        self.assertEqual((stats["months"], stats["trading_days"], stats["junk_values_matching"]), (4, 6, 4))
        self.assertEqual(stats["cross_validation"]["overlap_monthly_returns"], 3)
        self.assertEqual(stats["corporate_actions"]["splits"][0]["prior_trading_date"], "1997-05-30")
        self.assertEqual(stats["monthly_returns"]["analyzed_returns"], 3)
        monthly_path = self.root / amzn.VERSIONS / RUN_ID / "monthly.csv"
        with monthly_path.open() as file:
            self.assertEqual(next(csv.DictReader(file)), {
                "date": "1997-05-30", "amzn": "0.098765", "junk_spread": "3.5",
            })
        with monthly_path.with_name("monthly_audit.csv").open() as file:
            audit = list(csv.DictReader(file))
        self.assertEqual(audit[0]["junk_obs_date"], "1997-05-28")
        self.assertEqual(audit[1]["junk_obs_date"], "1997-06-29")
        self.assertEqual(audit[0]["monthly_return"], "")
        self.assertAlmostEqual(float(audit[1]["monthly_return"]), 0.105555 / 0.098765 - 1, places=11)
        self.assertEqual(stats["drawdown"]["episodes"][0]["recovery_date"], "1997-08-29")

    def test_uses_stooq_when_nasdaq_has_no_rows(self):
        self.sources["stooq"] = amzn.common.make_csv(("Date", "Close"), zip(DATES, PRICES, strict=True))
        self.sources["nasdaq"] = nasdaq_blob((), ())
        manifest = self.prepare()
        self.assertEqual(manifest["sources"]["independent"], "stooq")
        self.assertEqual(manifest["sources"]["attempts"]["nasdaq"]["status"], "invalid_data")

    def test_missing_transaction_day_stops_publication(self):
        self.sources["yahoo"] = yahoo_blob(PRICES[1:], dates=DATES[1:])
        with self.assertRaisesRegex(amzn.DataError, "거래일 불일치"):
            self.prepare()
        self.assertFalse((self.root / amzn.MANIFESTS / f"{RUN_ID}.json").exists())
        self.assertTrue((self.root / amzn.LOCAL / RUN_ID / "checks_detail.json").is_file())

    def test_rejects_signals_that_do_not_match_us_monthly(self):
        blobs = amzn.verified_us_inputs(self.root)
        blobs[amzn.common.US_JUNK] = blobs[amzn.common.US_JUNK].replace(b"1997-06-29,3.5", b"1997-06-29,4.0")
        prices, _ = amzn.yahoo_prices(self.sources["yahoo"])
        with self.assertRaisesRegex(amzn.DataError, "직전 정크 스프레드"):
            amzn.us_matches(prices, blobs)

    def test_split_discontinuity_is_rejected(self):
        self.sources["yahoo"] = yahoo_blob((*PRICES[:2], 0.05, *PRICES[3:]))
        with self.assertRaisesRegex(amzn.DataError, "액면분할 전후"):
            self.prepare()

    def test_rejects_unexpected_adjustment_or_dividend(self):
        for blob in (yahoo_blob(adjusted=(*PRICES[:-1], 0.12)), yahoo_blob(dividends={"event": {}})):
            with self.subTest(blob=blob):
                with self.assertRaises(amzn.DataError):
                    amzn.yahoo_prices(blob)

    def test_rejects_cross_source_discrepancy(self):
        self.sources["nasdaq"] = nasdaq_blob(prices=(*PRICES[:-1], 0.25))
        with self.assertRaisesRegex(amzn.DataError, "허용 범위를 초과"):
            self.prepare()

    def test_rejects_gap_inside_independent_coverage(self):
        self.sources["nasdaq"] = nasdaq_blob((*DATES[:3], *DATES[4:]), (*PRICES[:3], *PRICES[4:]))
        with self.assertRaisesRegex(amzn.DataError, "거래일 누락"):
            self.prepare()

    def test_verify_and_rebuild_validate_saved_files_and_statistics(self):
        self.prepare()
        self.run_cli("--verify", message="저장된 입력·출력 SHA-256 일치")
        self.run_cli("--rebuild", RUN_ID, message="가공 CSV 3개 재생성 SHA-256 및 통계 일치")
        manifest_path = self.root / amzn.MANIFESTS / f"{RUN_ID}.json"
        manifest = json.loads(manifest_path.read_bytes())
        manifest["checks"]["months"] += 1
        manifest_path.write_bytes(amzn.public_manifest_bytes(manifest))
        self.run_cli("--rebuild", RUN_ID, result=1, message="재계산 통계")
        raw_path = self.root / amzn.source_path("yahoo", RUN_ID)
        raw_path.write_bytes(raw_path.read_bytes() + b" ")
        self.run_cli("--verify", result=1, message="SHA-256 불일치")

    def test_us_manifest_and_inputs_are_both_pinned(self):
        daily_path = self.root / amzn.US_DAILY
        original = daily_path.read_bytes()
        daily_path.write_bytes(original + b"\n")
        with self.assertRaisesRegex(amzn.DataError, "sp500tr.csv"):
            amzn.verified_us_inputs(self.root)
        daily_path.write_bytes(original)
        manifest_path = self.root / amzn.US_MANIFEST
        manifest_path.write_bytes(manifest_path.read_bytes() + b" ")
        with self.assertRaisesRegex(amzn.DataError, amzn.US_RUN):
            amzn.verified_us_inputs(self.root)

    def test_public_manifest_accepts_large_derived_figures_and_blocks_levels(self):
        allowed = {"checks": {"growth": {"cumulative_multiple": 3204.667, "cagr_pct": 31.576},
                              "monthly_returns": {"highest": {"return_pct": 126.38}}}}
        self.assertIn(b"3204.667", amzn.public_manifest_bytes(allowed))
        for entry in (
            {"close": 0.098765}, {"junk_spread": 3}, {"raw_price_pct": 125.5},
            {"raw": "0.098765"}, {"date": "2026-10-30 240.350000"},
            {"episodes": [0.098765]}, {"cagr_pct": "31.576"},
        ):
            with self.subTest(entry=entry), self.assertRaises(amzn.DataError):
                amzn.public_manifest_bytes({"checks": entry})

    def test_drawdowns_preserve_tie_and_unrecovered_episode(self):
        prices = dict(zip(DATES, map(Decimal, ("1", "2", "2", "1.2", "1.4", "1.9")), strict=True))
        changes, new_peaks, maximum, episodes = amzn.drawdowns(prices)
        self.assertFalse(new_peaks[DATES[2]])
        self.assertEqual(changes[DATES[2]], 0)
        self.assertEqual(maximum, (DATES[2], DATES[3], None, Decimal("-0.4")))
        self.assertEqual(len(episodes), 1)
        episode = amzn.episode_stats(maximum, monthly=True)
        amzn.public_manifest_bytes({"checks": {"drawdown": {"episodes": [episode]}}})


if __name__ == "__main__":
    unittest.main()
