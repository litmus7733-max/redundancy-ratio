"""황금 데이터 준비·재현을 합성 스냅샷과 임시 저장소에서 검증한다."""

from contextlib import redirect_stdout
from copy import deepcopy
import csv
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from http.client import RemoteDisconnected
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from scripts import prepare_gold_data as gold

RUN_ID = "20261209T000001Z"
CREATED = datetime(2026, 12, 9, 0, 0, 1, tzinfo=timezone.utc)
CHALLENGE = b"<html>Check: /__verify; SHA-256</html>"


def cnbc_blob(rows, symbol="XAU="):
    return gold.common.json_bytes({
        "requestDetails": {"symbol": symbol},
        "barData": {"priceBars": [{"tradeTime": f"{day:%Y%m%d}000000", "close": str(close)}
                                  for day, close in rows]},
    })


def yahoo_blob(rows, symbol, instrument):
    meta = dict(symbol=symbol, currency="USD", exchangeTimezoneName="America/New_York", instrumentType=instrument)
    entry = {
        "meta": meta,
        "timestamp": [int(datetime.combine(day, time(15), timezone.utc).timestamp()) for day, _ in rows],
        "indicators": {"quote": [{"close": [close for _, close in rows]}]},
    }
    return gold.common.json_bytes({"chart": {"error": None, "result": [entry]}})


def sample_inputs():
    days = [date.fromisoformat(f"{month}-20") for month in gold.MONTHS]
    days = [day - timedelta(days=max(0, day.weekday() - 4)) for day in days]
    days[gold.MONTHS.index("1999-12")] = gold.SEAM_DATES[-1]
    days[-1] = gold.LAST_SESSION
    prices = [100 + i + (i % 4) * 7 for i in range(len(days))]
    monthly = list(zip(days, prices))
    seam_price = prices[gold.MONTHS.index("1999-12")]
    prefix = [(gold.FIRST_SESSION, prices[0]), *[(day, close) for day, close in monthly if day < gold.SPOT_SWITCH],
              (date(1999, 12, 20), seam_price)]
    primary = sorted([*((day, seam_price) for day in gold.SEAM_DATES[:-1]),
                      *((day, close) for day, close in monthly if day >= gold.SPOT_SWITCH),
                      (date(2026, 10, 31), 1)])
    history = sorted([*prefix, (date(1997, 1, 4), 1),
                      *((day, close) for day, close in primary if day in gold.SEAM_DATES),
                      (date(2000, 1, 20), 1)])
    averages = [(month, Decimal(price)) for month, price in zip(gold.MONTHS, prices)]
    us_days = sorted({day - timedelta(days=1) for day in days} | set(days) | {date(2026, 11, 2)})
    blobs = {
        "cnbc_xau": cnbc_blob(primary),
        "cnbc_xau_prefix": cnbc_blob(history, "XAU=X"),
        "cnbc_gc": cnbc_blob([(day, close * 2) for day, close in monthly], "@GC.1"),
        "yahoo_gc": yahoo_blob([(day, close * 2) for day, close in monthly if str(day)[:7] >= gold.GC_FIRST_MONTH],
                              "GC=F", "FUTURE"),
        "yahoo_gld": yahoo_blob([(day, close / 10) for day, close in monthly if str(day)[:7] >= gold.GLD_FIRST_MONTH],
                               "GLD", "ETF"),
        "datahub": gold.common.make_csv(("Date", "Price"), averages),
        "stooq": CHALLENGE,
        gold.common.US_JUNK: gold.common.make_csv(
            ("date", "junk_spread", "source"), ((day, "5.25" if day in days else "4.25", "test") for day in us_days)
        ),
        gold.US_DAILY: gold.common.make_csv(("date", "sp500tr"), ((day, 100) for day in us_days)),
    }
    return blobs


class TestGoldSources(unittest.TestCase):
    def test_cnbc_keeps_provider_date_and_precision_for_in_range_weekdays(self):
        day = date(1997, 1, 3)
        rows = [(date(1996, 12, 31), "1"), (day, "354.1250"), (date(1997, 1, 4), "2"),
                (date(2026, 11, 1), "3")]
        data, excluded = gold.cnbc_prices(cnbc_blob(rows), "XAU=")
        self.assertEqual(data, {day: Decimal("354.1250")})
        self.assertEqual(str(data[day]), "354.1250")
        self.assertEqual(excluded, 1)

    def test_cnbc_rejects_invalid_prices_and_duplicate_or_reversed_dates(self):
        day = date(1997, 1, 2)
        next_day = day + timedelta(days=1)
        for value in ("-1.00", "0", "NaN", "Infinity", "", "x"):
            with self.subTest(value=value), self.assertRaises(gold.DataError):
                gold.cnbc_prices(cnbc_blob([(day, value)]), "XAU=")
        for rows in ([(day, 100), (day, 101)], [(next_day, 100), (day, 101)]):
            with self.subTest(rows=rows), self.assertRaisesRegex(gold.DataError, "중복 또는 순서"):
                gold.cnbc_prices(cnbc_blob(rows), "XAU=")

    def test_cnbc_rejects_wrong_instrument(self):
        blob = cnbc_blob([(gold.FIRST_DAY, 100)], "XAU=X")
        with self.assertRaisesRegex(gold.DataError, "종목 불일치"):
            gold.cnbc_prices(blob, "XAU=")

    def test_cnbc_reports_transport_and_http_failures(self):
        error = RemoteDisconnected("test disconnect")
        with patch.object(gold, "urlopen", side_effect=error) as opener:
            response = gold.fetch("cnbc_xau")
        opener.assert_called_once()
        self.assertIn("RemoteDisconnected", response.error)
        error = HTTPError(gold.SOURCES["cnbc_xau"][0], 403, "blocked", {}, io.BytesIO(b"blocked"))
        with patch.object(gold, "urlopen", side_effect=error) as opener:
            self.assertEqual(gold.fetch("cnbc_xau").status, 403)
        opener.assert_called_once()

    def test_stooq_is_one_probe_and_does_not_follow_redirects(self):
        class Reply(io.BytesIO):
            status = 200
            headers = {"Content-Type": "text/html"}

        with patch.object(gold, "build_opener") as opener, patch.object(gold, "urlopen") as normal:
            opener.return_value.open.return_value = Reply(CHALLENGE)
            response = gold.fetch("stooq")
        normal.assert_not_called()
        opener.return_value.open.assert_called_once()
        request = opener.return_value.open.call_args.args[0]
        self.assertEqual(request.full_url, gold.SOURCES["stooq"][0])
        handler = opener.call_args.args[0]
        self.assertIsNone(handler.redirect_request(request, None, 302, None, None, "https://stooq.com/__verify"))
        probe = gold.source_status("stooq", response.status, response.body)
        self.assertEqual((probe["reason"], probe["evidence"]), (gold.STOOQ_CHALLENGE, ["/__verify", "SHA-256"]))
        self.assertEqual(gold.source_status("stooq", 200, b"ordinary response")["reason"], "probe_response")

    def test_yahoo_keeps_nonblank_only_and_validates_metadata(self):
        day = date(2000, 8, 30)
        blob = yahoo_blob([(day, 410.125), (day + timedelta(days=1), None)], "GC=F", "FUTURE")
        self.assertEqual(gold.yahoo_prices(blob, "GC=F", "FUTURE"), {day: Decimal("410.125")})
        with self.assertRaisesRegex(gold.DataError, "종목·통화·시간대"):
            gold.yahoo_prices(blob, "GLD", "ETF")


class TestGoldOutputs(unittest.TestCase):
    def test_cross_checks_calendar_and_both_signal_dates(self):
        outputs, checks = gold.make_outputs(sample_inputs())
        self.assertEqual((checks["months"], checks["missing_months"]), (358, 0))
        self.assertEqual(checks["calendar"]["weekend_month_ends"], 0)
        self.assertEqual(checks["calendar"]["weekend_observations"], 0)
        self.assertEqual(checks["excluded_weekend_bars"], {"cnbc_xau": 1, "cnbc_xau_prefix": 1, "cnbc_gc": 0})
        self.assertEqual(checks["junk_observed_strictly_prior_months"], 358)
        self.assertEqual(checks["sp500_observed_strictly_prior_months"], 358)
        audit = list(csv.DictReader(io.StringIO(outputs["monthly_audit.csv"].decode())))
        self.assertEqual(len(audit), 358)
        self.assertTrue(all(row["junk_observed_date"] < row["date"] and row["sp500_observed_date"] < row["date"]
                            for row in audit))
        self.assertEqual((audit[0]["junk_spread"], audit[-1]["date"]), ("4.25", "2026-10-30"))
        merge = checks["spot_merge"]
        self.assertEqual((merge["overlap"]["count"], merge["overlap"]["exact_match_count"]), (10, 9))
        daily = {row["date"]: row["gold"]
                 for row in csv.DictReader(io.StringIO(outputs["gold_daily.csv"].decode()))}
        self.assertIn("1999-12-20", daily)
        self.assertNotEqual(daily["2000-01-20"], "1")
        stats = checks["cross_verification"]
        self.assertEqual(stats["datahub_monthly_means"]["count"], 358)
        self.assertEqual(stats["datahub_pre_gc_monthly_means"]["count"], 43)
        self.assertEqual(stats["gc_daily"]["median_abs_diff_pct"], 50)
        self.assertEqual(stats["gc_month_ends"]["count"], 315)
        self.assertEqual(stats["gc_month_ends"]["monthly_return_correlation_pct"], 100)
        self.assertEqual(stats["cnbc_gc_daily"]["count"], 358)
        self.assertEqual(stats["cnbc_gc_month_ends"]["monthly_return_count"], 357)
        self.assertEqual(stats["cnbc_gc_pre_yahoo_daily"]["count"], 43)
        self.assertEqual(stats["cnbc_gc_pre_yahoo_month_ends"]["count"], 43)
        self.assertEqual(stats["cnbc_gc_pre_yahoo_month_ends"]["monthly_return_correlation_pct"], 100)
        self.assertEqual(stats["gld_month_ends"]["monthly_return_count"], 263)
        self.assertEqual(stats["gld_month_ends"]["monthly_return_correlation_pct"], 100)

    def test_missing_primary_or_datahub_month_is_rejected(self):
        blobs = sample_inputs()
        for name, edited in (
            ("cnbc_xau", blobs["cnbc_xau"].replace(b"20050520000000", b"20050421000000")),
            ("datahub", blobs["datahub"].replace(b"2005-05,", b"2005-04,")),
        ):
            with self.subTest(name=name), self.assertRaises(gold.DataError):
                gold.make_outputs(dict(blobs, **{name: edited}))

    def test_spot_merge_rejects_missing_or_different_seam_close(self):
        blobs = sample_inputs()
        primary, _ = gold.cnbc_prices(blobs["cnbc_xau"], "XAU=")
        history, _ = gold.cnbc_prices(blobs["cnbc_xau_prefix"], "XAU=X")
        day = date(1999, 12, 27)
        missing = {key: close for key, close in history.items() if key != day}
        different = {**history, day: history[day] + 1}
        for changed in (missing, different):
            with self.assertRaisesRegex(gold.DataError, "병합 경계"):
                gold.merge_spot(primary, changed)

    def test_extreme_move_compares_identical_dates_in_gc(self):
        before, after = date(2001, 3, 5), date(2001, 3, 6)
        prices = {before: Decimal(110), after: Decimal(88)}
        gc = {before: Decimal(100), after: Decimal(81)}
        move, = gold.extreme_moves(prices, gc, gc, {})
        self.assertEqual((move["spot_return_pct"], move["gc_return_pct"], move["cnbc_gc_return_pct"]), (-20, -19, -19))
        averages = {"2001-02": Decimal(125), "2001-03": Decimal(115)}
        missing_gc, = gold.extreme_moves(prices, {}, {}, averages)
        self.assertIsNone(missing_gc["gc_return_pct"])
        self.assertEqual(missing_gc["datahub_monthly_average_return_pct"], -8)

    def test_episode_drawdown_and_large_returns_are_safe_to_publish(self):
        prices = dict(zip((date(2020, 1, day) for day in (2, 3, 6, 7)), map(Decimal, (100, 290, 200, 499))))
        metrics = gold.episode_metrics(prices, (2020, 2020))
        self.assertEqual(metrics["period_return_pct"], 399)
        self.assertEqual((metrics["peak_date"], metrics["trough_date"]), ("2020-01-03", "2020-01-06"))
        self.assertAlmostEqual(metrics["drawdown_pct"], -31.034483)
        self.assertIs(type(gold.public_pct(Decimal("99.999999999"))), int)
        self.assertIs(type(gold.public_pct(Decimal("-105.333"))), int)
        gold.common.public_manifest_bytes(metrics)


class TestGoldRun(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.blobs = sample_inputs()
        manifest = gold.common.json_bytes({
            "run_id": gold.common.US_RUN,
            "outputs": {rel: {"sha256": gold.common.sha256(self.blobs[rel])} for rel in (gold.common.US_JUNK, gold.US_DAILY)},
        })
        self.blobs[gold.common.US_MANIFEST] = manifest
        for rel in gold.US_INPUTS:
            path = self.root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(self.blobs[rel])
        sha = patch.object(gold, "US_MANIFEST_SHA256", gold.common.sha256(manifest))
        sha.start()
        self.addCleanup(sha.stop)

    def prepare(self, *, primary_down=False):
        def fetch(name):
            if primary_down and name == "cnbc_xau":
                return gold.common.Response(None, None, error="RemoteDisconnected")
            return gold.common.Response(200, self.blobs[name])

        with patch.object(gold, "fetch", side_effect=fetch):
            return gold.prepare(self.root, RUN_ID, CREATED)

    def test_prepare_verify_and_rebuild_without_network(self):
        manifest = self.prepare()
        self.assertEqual(manifest["sources"]["stooq"]["reason"], gold.STOOQ_CHALLENGE)
        published = (self.root / gold.MANIFESTS / f"{RUN_ID}.json").read_bytes()
        self.assertIsNone(gold.common.RAW_LEVEL_RE.search(published.decode()))
        self.assertEqual(tuple(manifest["outputs"]), tuple(gold.output_paths(RUN_ID).values()))
        with patch.object(gold, "ROOT", self.root), patch.object(gold, "fetch") as network, redirect_stdout(io.StringIO()):
            self.assertEqual(gold.main(["--verify"]), 0)
            self.assertEqual(gold.main(["--rebuild", RUN_ID]), 0)
        network.assert_not_called()
        with self.assertRaisesRegex(gold.DataError, "이미 존재"):
            self.prepare()

    def test_failed_primary_keeps_private_probe_and_publishes_no_manifest(self):
        with self.assertRaisesRegex(gold.DataError, "cnbc_xau"):
            self.prepare(primary_down=True)
        self.assertFalse((self.root / gold.VERSIONS / RUN_ID).exists())
        self.assertFalse((self.root / gold.MANIFESTS / f"{RUN_ID}.json").exists())
        failure = json.loads((self.root / gold.LOCAL / RUN_ID / "failure.json").read_bytes())
        self.assertEqual(failure["requests"]["stooq"]["reason"], gold.STOOQ_CHALLENGE)
        raw_probe = self.root / gold.raw_path("stooq", RUN_ID)
        self.assertFalse(raw_probe.exists())
        self.assertEqual((self.root / gold.LOCAL / RUN_ID / "raw" / raw_probe.name).read_bytes(), CHALLENGE)

    def test_verify_rejects_tampering_of_us_source_raw_and_outputs(self):
        self.prepare()
        for rel in (*gold.US_INPUTS, gold.raw_path("cnbc_xau", RUN_ID), gold.output_paths(RUN_ID)["monthly.csv"]):
            with self.subTest(rel=rel):
                path = self.root / rel
                original = path.read_bytes()
                path.write_bytes(original + b"\n")
                with self.assertRaisesRegex(gold.DataError, "SHA-256"):
                    gold.load_run(self.root, RUN_ID)
                path.write_bytes(original)

    def test_public_manifest_rejects_raw_fields_and_three_digit_decimal(self):
        manifest = self.prepare()
        for key, value in (("median_abs_diff_pct", 432.126), ("junk_spread", 4.25), ("gold", 432)):
            with self.subTest(key=key, value=value):
                altered = deepcopy(manifest)
                altered["checks"]["cross_verification"]["gc_daily"][key] = value
                with self.assertRaises(gold.DataError):
                    gold.public_manifest_bytes(altered)


if __name__ == "__main__":
    unittest.main()
