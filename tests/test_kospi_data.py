"""코스피 데이터 경로를 합성 자료와 임시 저장소에서 검증한다."""

from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
import csv
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import prepare_kospi_data as kospi

RUN_ID = "20261209T000001Z"
CREATED = datetime(2026, 12, 9, 0, 0, 1, tzinfo=timezone.utc)
SATURDAY = date(1997, 1, 4)


def yahoo_blob(rows, **meta_override):
    meta = dict(symbol="^KS11", currency="KRW", exchangeTimezoneName="Asia/Seoul", instrumentType="INDEX")
    meta.update(meta_override)
    result = {
        "meta": meta,
        "timestamp": [int(datetime.combine(day, time(0, 30), kospi.KST).timestamp()) for day in rows],
        "indicators": {"quote": [{"close": list(rows.values())}]},
    }
    return kospi.common.json_bytes({"chart": {"error": None, "result": [result]}})


def naver_blob(rows):
    items = "".join(f'<item data="{day:%Y%m%d}|1|1|1|{value}|0" />' for day, value in rows.items())
    return (f'<?xml version="1.0" encoding="euc-kr"?>'
            f'<protocol><chartdata symbol="KOSPI" name="코스피" timeframe="day" precision="2" count="{len(rows)}">'
            f'{items}</chartdata></protocol>').encode("euc-kr")


def eastmoney_blob(rows):
    return kospi.common.json_bytes({"rc": 0, "data": {
        "code": "KS11", "market": 100, "name": "韩国KOSPI",
        "klines": [f"{day},1.00,{value:.2f}" for day, value in rows.items()],
    }})


def sample_closes():
    prices = {kospi.FIRST_SESSION: 45, SATURDAY: 44}
    for month_label in kospi.MONTHS:
        year, month = map(int, month_label.split("-"))
        day = date(year, month, 20)
        while day.weekday() > 4:
            day -= timedelta(days=1)
        prices[day] = 50 + 9 * (month % 3)
    prices[kospi.LAST_SESSION] = 91
    return prices


class TestKospiSources(unittest.TestCase):
    def test_parse_price_sources_and_kst_date(self):
        day = kospi.FIRST_SESSION
        self.assertEqual(kospi.yahoo_prices(yahoo_blob({day: 45.129999})), {day: Decimal("45.13")})
        self.assertEqual(kospi.yahoo_prices(yahoo_blob({day: None})), {day: None})
        self.assertEqual(kospi.naver_prices(naver_blob({day: "45.13"})), {day: Decimal("45.13")})
        self.assertEqual(kospi.eastmoney_prices(eastmoney_blob({day: Decimal("45.13")})),
                         {day: Decimal("45.13")})
        csv_blob = kospi.common.make_csv(("date", "kospi"), [("1996-12-31", "44.55"), (day, "45.13")])
        self.assertEqual(kospi.ecos_prices(csv_blob), {day: Decimal("45.13")})

    def test_reject_wrong_instrument_and_invalid_closes(self):
        day = kospi.FIRST_SESSION
        with self.assertRaisesRegex(kospi.DataError, "종목·통화·시간대"):
            kospi.yahoo_prices(yahoo_blob({day: 45}, currency="USD"))
        for value in ("NaN", "Infinity", "-1.00", "0.00", "0.001"):
            with self.subTest(value=value), self.assertRaises(kospi.DataError):
                kospi.naver_prices(naver_blob({day: value}))
        for value in (-1, 0, 0.001):
            with self.subTest(value=value), self.assertRaises(kospi.DataError):
                kospi.yahoo_prices(yahoo_blob({day: value}))
        for value in (float("nan"), float("inf")):
            message = json.loads(yahoo_blob({day: 45}))
            message["chart"]["result"][0]["indicators"]["quote"][0]["close"] = [value]
            with self.subTest(value=value), self.assertRaises(kospi.DataError):
                kospi.yahoo_prices(json.dumps(message).encode())

    def test_reject_duplicate_or_unordered_source_rows(self):
        rows = {kospi.LAST_SESSION: 60, kospi.FIRST_SESSION: 45}
        with self.assertRaisesRegex(kospi.DataError, "날짜 중복 또는 순서"):
            kospi.naver_prices(naver_blob(rows))
        duplicate = kospi.common.make_csv(("date", "kospi"), [(kospi.FIRST_SESSION, 45)] * 2)
        with self.assertRaisesRegex(kospi.DataError, "날짜 중복 또는 순서"):
            kospi.ecos_prices(duplicate)

    def test_classify_total_return_probes_and_reject_changed_endpoint(self):
        self.assertEqual(kospi.source_reason("tri_krx_daily_search", 200, "로그인 또는 회원가입이 필요합니다".encode()),
                         "login_required")
        self.assertEqual(kospi.source_reason("tri_krx_daily_search", 403, b""), "access_restricted")
        self.assertEqual(kospi.source_reason("tri_krx_daily_search", None, None), "transport_error")
        with self.assertRaisesRegex(kospi.DataError, "TR 탐색 응답 변경"):
            kospi.source_reason("tri_krx_daily_search", 200, b"date,kospi_tr")


class TestKospiReconciliation(unittest.TestCase):
    def test_saturday_coverage_and_correction_require_independent_agreement(self):
        reference = sample_closes()
        yahoo = dict(reference)
        yahoo.pop(SATURDAY)
        yahoo[kospi.FIRST_SESSION] = 75
        prices, ends, counts, _ = kospi.reconcile(yahoo, reference, reference)
        self.assertEqual(prices, reference)
        self.assertEqual((len(ends), counts["saturday_sessions"], counts["yahoo_sessions_filled"],
                          counts["yahoo_closes_corrected"]), (358, 1, 1, 1))

    def test_reject_unresolved_daily_close_and_single_source_session(self):
        naver = sample_closes()
        yahoo, ecos = dict(naver), dict(naver)
        yahoo[kospi.FIRST_SESSION] = 45
        ecos[kospi.FIRST_SESSION] = 27
        naver[kospi.FIRST_SESSION] = 39
        with self.assertRaisesRegex(kospi.DataError, "거래일 또는 종가 대조 실패"):
            kospi.reconcile(yahoo, naver, ecos)
        naver[kospi.FIRST_SESSION] = ecos[kospi.FIRST_SESSION] = 45
        yahoo.pop(SATURDAY)
        ecos.pop(SATURDAY)
        with self.assertRaisesRegex(kospi.DataError, "거래일 또는 종가 대조 실패"):
            kospi.reconcile(yahoo, naver, ecos)

    def test_reject_ties_and_later_saturday_with_multiple_reports(self):
        naver = sample_closes()
        yahoo = dict(naver)
        yahoo[kospi.FIRST_SESSION] = 75
        with self.assertRaisesRegex(kospi.DataError, "거래일 또는 종가 대조 실패"):
            kospi.reconcile(yahoo, naver, naver, yahoo)
        naver[date(2000, 1, 8)] = 55
        with self.assertRaisesRegex(kospi.DataError, "휴장일"):
            kospi.reconcile(naver, naver, naver)

    def test_reject_missing_month_even_when_all_sources_agree(self):
        prices = {day: price for day, price in sample_closes().items() if (day.year, day.month) != (2011, 8)}
        with self.assertRaisesRegex(kospi.DataError, "대상 월 누락"):
            kospi.reconcile(prices, prices, prices)


class TestKospiPipeline(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.prices = sample_closes()
        us_manifest = self.root / kospi.common.US_MANIFEST
        us_junk = self.root / kospi.common.US_JUNK
        us_manifest.parent.mkdir(parents=True)
        us_junk.parent.mkdir(parents=True)
        junk = kospi.common.make_csv(("date", "junk_spread"), [
            ("1996-12-31", "3.15"), ("1997-01-18", "3.42"), ("1997-01-19", ""),
            ("1997-01-20", "6.21"), ("2026-10-30", "4.71"),
        ])
        us_junk.write_bytes(junk)
        manifest = kospi.common.json_bytes({
            "run_id": kospi.common.US_RUN, "outputs": {kospi.common.US_JUNK: {"sha256": kospi.common.sha256(junk)}},
        })
        us_manifest.write_bytes(manifest)
        usd_pin = patch.object(kospi, "US_MANIFEST_SHA256", kospi.common.sha256(manifest))
        self.addCleanup(usd_pin.stop)
        usd_pin.start()
        self.manifest_path = self.root / kospi.MANIFESTS / f"{RUN_ID}.json"
        self._responses = {}
        for name, (_, *markers) in kospi.TR_EVIDENCE.items():
            self._responses[name] = kospi.common.Response(200, " ".join(markers).encode(), None)
        for name in kospi.REFERENCE_SOURCES:
            self._responses[name] = kospi.common.Response(200, b"reference document", None)
        yahoo = {day: value for day, value in self.prices.items() if day != SATURDAY}
        for name, blob in {
            "yahoo": yahoo_blob(yahoo),
            "naver": naver_blob(self.prices),
            "eastmoney": eastmoney_blob(self.prices),
            "ecos_mirror": kospi.common.make_csv(("date", "kospi"), self.prices.items()),
        }.items():
            self._responses[name] = kospi.common.Response(200, blob, None)

    def prepare(self):
        responses = {kospi.SOURCES[name][0]: response for name, response in self._responses.items()}
        with patch.object(kospi, "fetch", side_effect=responses.__getitem__):
            return kospi.prepare(self.root, RUN_ID, CREATED)

    def run_cli(self, *args):
        out = io.StringIO()
        err = io.StringIO()
        with patch.object(kospi, "ROOT", self.root), redirect_stdout(out), redirect_stderr(err):
            result = kospi.main(args)
        return result, out.getvalue(), err.getvalue()

    def test_prepare_verify_rebuild_and_prior_nonblank_junk(self):
        manifest = self.prepare()
        self.assertEqual(self.manifest_path.read_bytes(), kospi.public_manifest_bytes(manifest))
        self.assertEqual(manifest["checks"]["months"], 358)
        self.assertEqual(manifest["checks"]["monthly_matches_naver"], 358)
        self.assertEqual(set(manifest["sources"]), set(kospi.SOURCES))
        self.assertFalse(kospi.RAW_LEVEL_RE.search(self.manifest_path.read_text()))
        path = self.root / kospi.VERSIONS / RUN_ID / "monthly_audit.csv"
        with path.open(newline="", encoding="utf-8") as file:
            audit = list(csv.DictReader(file))
        self.assertEqual((audit[0]["date"], audit[0]["junk_observed_date"], audit[0]["junk_spread"]),
                         ("1997-01-20", "1997-01-18", "3.42"))
        self.assertTrue(all(row["junk_observed_date"] < row["date"] for row in audit))
        self.assertEqual(audit[-1]["junk_observed_date"], "1997-01-20")
        with patch.object(kospi, "fetch", side_effect=AssertionError("검증은 저장된 원본만 사용해야 함")):
            self.assertEqual(self.run_cli("--verify")[0], 0)
            self.assertEqual(self.run_cli("--rebuild", RUN_ID)[0], 0)

    def test_transport_error_in_optional_source_is_recorded_without_affecting_rebuild(self):
        self._responses["eastmoney"] = kospi.common.Response(None, None, error="disconnected")
        manifest = self.prepare()
        self.assertEqual(manifest["sources"]["eastmoney"], {
            "url": kospi.PRICE_SOURCES["eastmoney"][0], "http_status": None, "reason": "transport_error",
        })
        self.assertNotIn(kospi.raw_path("eastmoney", RUN_ID), manifest["inputs"])
        self.assertEqual(self.run_cli("--rebuild", RUN_ID)[0], 0)

    def test_public_manifest_blocks_unapproved_fields_and_index_level_patterns(self):
        manifest = self.prepare()
        invalid = deepcopy(manifest)
        invalid["checks"]["junk_spread"] = 3.15
        with self.assertRaisesRegex(kospi.DataError, "허용 필드"):
            kospi.public_manifest_bytes(invalid)
        invalid = deepcopy(manifest)
        invalid["checks"]["historical_drawdowns"]["recent_volatility"]["period_return_pct"] = 3123.45
        with self.assertRaisesRegex(kospi.DataError, "원값 패턴"):
            kospi.public_manifest_bytes(invalid)
        invalid = deepcopy(manifest)
        invalid["sources"]["yahoo"]["reason"] = "spread=3.15"
        with self.assertRaisesRegex(kospi.DataError, "출처 상태"):
            kospi.public_manifest_bytes(invalid)
        raw = self.manifest_path.read_bytes()
        self.manifest_path.write_bytes(raw.replace(b'"months": 358', b'"months": 3.15, "months": 358'))
        self.assertEqual(self.run_cli("--verify")[0], 1)

    def test_verify_refuses_changed_pinned_us_manifest_or_raw_snapshot(self):
        self.prepare()
        us_manifest = self.root / kospi.common.US_MANIFEST
        us_manifest_bytes = us_manifest.read_bytes()
        us_manifest.write_bytes(us_manifest_bytes + b"\n")
        self.assertEqual(self.run_cli("--verify")[0], 1)
        us_manifest.write_bytes(us_manifest_bytes)
        path = self.root / kospi.raw_path("yahoo", RUN_ID)
        path.write_bytes(path.read_bytes() + b"\n")
        self.assertEqual(self.run_cli("--rebuild", RUN_ID)[0], 1)

    def test_rebuild_detects_non_reproducible_output_with_valid_saved_hash(self):
        manifest = self.prepare()
        rel = kospi.output_paths(RUN_ID)["monthly.csv"]
        path = self.root / rel
        tampered = path.read_bytes() + b"\n"
        path.write_bytes(tampered)
        manifest["outputs"][rel] = kospi.common.sha256(tampered)
        self.manifest_path.write_bytes(kospi.public_manifest_bytes(manifest))
        self.assertEqual(self.run_cli("--verify")[0], 0)
        self.assertEqual(self.run_cli("--rebuild", RUN_ID)[0], 1)

    def test_reconciliation_failure_does_not_publish(self):
        altered = dict(self.prices)
        altered[kospi.FIRST_SESSION] = 61
        self._responses["naver"] = kospi.common.Response(200, naver_blob(altered), None)
        with self.assertRaisesRegex(kospi.DataError, "거래일 또는 종가 대조 실패"):
            self.prepare()
        self.assertFalse(self.manifest_path.exists())
        self.assertFalse((self.root / kospi.VERSIONS / RUN_ID).exists())
        self.assertTrue((self.root / kospi.LOCAL / RUN_ID / "failure.json").is_file())


if __name__ == "__main__":
    unittest.main()
