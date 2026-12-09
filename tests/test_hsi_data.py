"""합성 원본과 읽기 전용 확정본으로 HSI 데이터 준비를 검증한다."""

from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
import csv
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import prepare_hsi_data as hsi


RUN_ID = "20261209T000001Z"
CREATED = datetime(2026, 12, 9, 0, 0, 1, tzinfo=timezone.utc)


def yahoo_snapshot(days, closes):
    entry = {
        "meta": {"symbol": "^HSI", "currency": "HKD", "exchangeTimezoneName": "Asia/Hong_Kong", "instrumentType": "INDEX"},
        "timestamp": [int(datetime(day.year, day.month, day.day, 9, tzinfo=hsi.HKT).timestamp()) for day in days],
        "indicators": {"quote": [{"close": list(closes)}]},
    }
    return hsi.common.json_bytes({"chart": {"error": None, "result": [entry]}})


def eastmoney_snapshot(prices):
    rows = [f"{day},0.00,{value:.2f},0.00,0.00,0,0,0,0,0,0" for day, value in prices.items()]
    return hsi.common.json_bytes({
        "rc": 0,
        "data": {"market": 100, "code": "HSI", "name": "恒生指数", "decimal": 2, "klines": rows},
    })


def month_prices():
    days = [date.fromisoformat(f"{month}-02") for month in hsi.MONTHS]
    days = [day + timedelta(days=(7 - day.weekday()) if day.weekday() > 4 else 0) for day in days]
    days[-1] = hsi.LAST_SESSION
    return {day: Decimal(100 + i % 12) for i, day in enumerate(days)}


class TestParsingAndCrossChecks(unittest.TestCase):
    def test_yahoo_uses_hong_kong_dates_and_rejects_invalid_values(self):
        dates = (date(1997, 1, 2), date(1997, 1, 3))
        blob = yahoo_snapshot(dates, (100.15625, None))
        self.assertEqual(hsi.yahoo_prices(blob), {dates[0]: Decimal("100.16"), dates[1]: None})
        # 00:30 HKT는 UTC 달력에서 전날이다.
        payload = json.loads(blob)
        payload["chart"]["result"][0]["timestamp"][0] = int(datetime(1997, 1, 1, 16, 30, tzinfo=timezone.utc).timestamp())
        self.assertEqual(next(iter(hsi.yahoo_prices(hsi.common.json_bytes(payload)))), dates[0])
        for bad in (0, -1, "NaN", "Infinity", "invalid"):
            with self.subTest(close=bad), self.assertRaises(hsi.DataError):
                hsi.yahoo_prices(yahoo_snapshot(dates, (100, bad)))
        for key, wrong in (("symbol", "HSI"), ("currency", "USD"), ("exchangeTimezoneName", "UTC"), ("instrumentType", "EQUITY")):
            with self.subTest(key=key), self.assertRaisesRegex(hsi.DataError, "종목"):
                modified = json.loads(blob)
                modified["chart"]["result"][0]["meta"][key] = wrong
                hsi.yahoo_prices(hsi.common.json_bytes(modified))
        with self.assertRaises(ValueError):
            hsi.yahoo_prices(yahoo_snapshot(dates, (100,)))

    def test_eastmoney_rejects_nonpositive_duplicate_and_malformed_rows(self):
        day = date(1997, 1, 2)
        prices = {day: Decimal("101.55")}
        snapshot = eastmoney_snapshot(prices)
        self.assertEqual(hsi.eastmoney_prices(snapshot), prices)
        for close in (Decimal("0"), Decimal("-1"), Decimal("NaN")):
            with self.subTest(close=close), self.assertRaises(hsi.DataError):
                hsi.eastmoney_prices(eastmoney_snapshot({day: close}))
        data = json.loads(snapshot)
        data["data"]["klines"] *= 2
        with self.assertRaisesRegex(hsi.DataError, "날짜 중복"):
            hsi.eastmoney_prices(hsi.common.json_bytes(data))

    def test_known_differences_need_independent_evidence(self):
        expected = month_prices()
        first = next(iter(expected))
        yahoo, eastmoney = dict(expected), dict(expected)
        eastmoney[first] += 5
        with self.assertRaisesRegex(hsi.DataError, "일별 종가 불일치"):
            hsi.reconcile(yahoo, eastmoney, {})
        with self.assertRaisesRegex(hsi.DataError, "둘 모두|모두 독립"):
            hsi.reconcile(yahoo, eastmoney, {first: Decimal(125)})
        prices, _, checks, _ = hsi.reconcile(yahoo, eastmoney, {first: expected[first]})
        self.assertEqual(prices, expected)
        self.assertEqual(checks["adjudicated_close_differences"], 1)

        del eastmoney[first]
        with self.assertRaisesRegex(hsi.DataError, "일별 거래일 불일치"):
            hsi.reconcile(yahoo, eastmoney, {})

    def test_missing_month_and_tighter_month_end_tolerance(self):
        yahoo = month_prices()
        first = next(iter(yahoo))
        eastmoney = dict(yahoo)
        eastmoney[first] += Decimal("0.005")
        with self.assertRaisesRegex(hsi.DataError, "월말 종가 불일치"):
            hsi.reconcile(yahoo, eastmoney, {})
        del yahoo[first]
        del eastmoney[first]
        with self.assertRaisesRegex(hsi.DataError, "대상 월 누락"):
            hsi.reconcile(yahoo, eastmoney, {})

    def test_hkex_fact_book_and_countryeconomy_reference_parsers(self):
        cells = ["10000.00"] * 12
        text = "Hang Seng Index, daily closing (2000)\n23 " + " ".join(cells)
        self.assertEqual(hsi.hkex_table(text, 2000), {23: cells})
        with self.assertRaises(hsi.DataError):
            hsi.hkex_table(text.replace("23 ", "22 "), 2000)
        day = date(2024, 7, 25)
        html = b'<td class="fecha" data-value="2024-07-25">07/25/2024</td><td class="numero" data-value="10000.10">'
        self.assertEqual(hsi.countryeconomy_close(html, day), Decimal("10000.10"))

    def test_total_return_probe_fails_closed_for_new_data_response(self):
        with self.assertRaisesRegex(hsi.DataError, "공식 TR 자료 응답 변경"):
            hsi.attempt_reason("tri_gross_chart", 200, b'{"data":[]}')
        self.assertEqual(hsi.attempt_reason("stooq", 200, b"<!DOCTYPE html><html>captcha</html>"),
                         "browser_challenge")
        self.assertEqual(hsi.attempt_reason("tri_gross_chart", 401, b""), "access_restricted")


class TestHsiPipeline(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.prices = month_prices()
        self.responses = {name: hsi.common.Response(200, b"source fixture") for name in hsi.SOURCES}
        self.responses.update({name: hsi.common.Response(401, b"restricted fixture") for name in hsi.TR_DATA_PROBES})
        self.responses["stooq"] = hsi.common.Response(200, b"<html>captcha fixture</html>")
        self.responses["yahoo"] = hsi.common.Response(200, yahoo_snapshot(self.prices, map(int, self.prices.values())))
        self.responses["eastmoney"] = hsi.common.Response(200, eastmoney_snapshot(self.prices))
        hkma = [{"end_of_month": str(day)[:7], "eq_mkt_hs_index": int(value)}
                for day, value in list(self.prices.items())[-14:]]
        self.responses["hkma"] = hsi.common.Response(200, hsi.common.json_bytes({
            "header": {"err_code": "0000"}, "result": {"records": hkma},
        }))

        junk_rows = []
        for day in self.prices:
            junk_rows.extend(((day - timedelta(days=2), "3.25"), (day - timedelta(days=1), ""), (day, "9.99")))
        files = {
            hsi.common.US_JUNK: hsi.common.make_csv(("date", "junk_spread"), junk_rows),
            hsi.common.US_MONTHLY: hsi.common.make_csv(("date", "sp500tr", "junk_spread"),
                                                     ((day, 100, "4.00") for day in self.prices)),
        }
        files[hsi.US_MANIFEST] = hsi.common.json_bytes({
            "run_id": hsi.US_RUN,
            "outputs": {rel: {"sha256": hsi.common.sha256(blob)} for rel, blob in files.items()},
        })
        for rel, blob in files.items():
            path = self.root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(blob)
        self.enterContext(patch.object(hsi, "US_MANIFEST_SHA256", hsi.common.sha256(files[hsi.US_MANIFEST])))
        self.enterContext(patch.object(hsi, "reference_closes", return_value={}))
        self.enterContext(patch.object(hsi, "ROOT", self.root))

    def prepare(self):
        responses_by_url = {hsi.SOURCES[name][0]: reply for name, reply in self.responses.items()}
        with patch.object(hsi, "fetch", side_effect=responses_by_url.__getitem__) as fetch:
            manifest = hsi.prepare(self.root, RUN_ID, CREATED)
        self.assertEqual(fetch.call_count, len(hsi.SOURCES))
        first_stage_urls = {call.args[0] for call in fetch.call_args_list[:len(hsi.TR_SOURCES)]}
        self.assertEqual(first_stage_urls, {url for url, _ in hsi.TR_SOURCES.values()})
        return manifest

    def cli(self, *args):
        with redirect_stdout(io.StringIO()) as stdout, redirect_stderr(io.StringIO()) as stderr:
            code = hsi.main(list(args))
        return code, stdout.getvalue(), stderr.getvalue()

    def test_prepare_and_offline_verify_rebuild(self):
        manifest = self.prepare()
        self.assertEqual(manifest["checks"]["months"], 358)
        self.assertEqual(manifest["checks"]["sp500_month_end_after_hkex"], 358)
        paths = hsi.output_paths(RUN_ID)
        with (self.root / paths["monthly.csv"]).open(encoding="utf-8") as f:
            reader = csv.DictReader(f)
            self.assertEqual(reader.fieldnames, ["date", "hsi", "junk_spread"])
            self.assertTrue(all(row["junk_spread"] == "3.25" for row in reader))
        with patch.object(hsi, "fetch", side_effect=AssertionError("재현 중 네트워크 호출")):
            self.assertEqual(self.cli("--verify")[0], 0)
            self.assertEqual(self.cli("--rebuild", RUN_ID)[0], 0)
        with self.assertRaises(hsi.DataError):
            hsi.prepare(self.root, RUN_ID, CREATED)

        output = self.root / paths["monthly_audit.csv"]
        output.write_bytes(output.read_bytes() + b"\n")
        for args in (("--verify",), ("--rebuild", RUN_ID)):
            self.assertEqual(self.cli(*args)[0], 1)

    def test_raw_tamper_and_pinned_us_manifest_block_verification(self):
        self.prepare()
        raw = self.root / hsi.raw_path("tri_gross_chart", RUN_ID)
        original = raw.read_bytes()
        raw.write_bytes(original + b"\n")
        self.assertEqual(self.cli("--rebuild", RUN_ID)[0], 1)
        raw.write_bytes(original)
        us_manifest = self.root / hsi.US_MANIFEST
        us_manifest.write_bytes(us_manifest.read_bytes() + b"\n")
        self.assertEqual(self.cli("--verify")[0], 1)

    def test_public_manifest_rejects_raw_values_and_unapproved_fields(self):
        manifest = self.prepare()
        public = hsi.public_manifest_bytes(manifest).decode()
        self.assertIsNone(hsi.RAW_LEVEL_RE.search(public))
        self.assertNotIn("3.25", public)
        for key, value in (("hsi", 12345.67), ("junk_spread", 3.25), ("unexpected", {"date": "1997-01-02"})):
            with self.subTest(key=key), self.assertRaises(hsi.DataError):
                invalid = deepcopy(manifest)
                invalid["checks"][key] = value
                hsi.public_manifest_bytes(invalid)
        with self.assertRaises(hsi.DataError):
            invalid = deepcopy(manifest)
            invalid["sources"]["tri_gross_chart"]["reason"] = "12345.67"
            hsi.public_manifest_bytes(invalid)
        metadata = dict(hsi.METADATA, limitations=["1,234.56"])
        with patch.object(hsi, "METADATA", metadata), self.assertRaisesRegex(hsi.DataError, "원값 패턴"):
            hsi.public_manifest_bytes(dict(manifest, metadata=metadata))

    def test_failed_reconcile_never_publishes_and_cli_omits_failure_values(self):
        prices = dict(self.prices)
        prices[next(iter(prices))] += Decimal(5)
        self.responses["eastmoney"] = hsi.common.Response(200, eastmoney_snapshot(prices))
        with self.assertRaisesRegex(hsi.DataError, "일별 종가 불일치"):
            self.prepare()
        self.assertFalse((self.root / hsi.MANIFESTS / f"{RUN_ID}.json").exists())
        self.assertFalse((self.root / hsi.VERSIONS / RUN_ID).exists())
        self.assertTrue((self.root / hsi.LOCAL / RUN_ID / "failure.json").is_file())
        with patch.object(hsi, "prepare", side_effect=hsi.DataError("12345.67 3.25")):
            code, stdout, stderr = self.cli()
        self.assertEqual(code, 1)
        self.assertNotIn("12345.67", stdout + stderr)
        self.assertNotIn("3.25", stdout + stderr)
