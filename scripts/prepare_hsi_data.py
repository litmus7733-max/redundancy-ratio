#!/usr/bin/env python3
"""공회전의 시대(HSI) 입력을 확정한다. HKEX 원본 PDF 읽기에는 pypdf가 필요하다."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import csv
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, DecimalException
from io import BytesIO
import json
import logging
import math
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

if __package__:
    from . import prepare_nikkei225_data as common
else:
    import prepare_nikkei225_data as common

DataError = common.DataError
ROOT = Path(__file__).resolve().parents[1]
RAW = Path("data/raw/hsi")
VERSIONS = Path("data/processed/hsi/versions")
MANIFESTS = Path("data/manifests/hsi")
LOCAL = Path("data/local/hsi")
RULES_VERSION = 1
OUTPUT_NAMES = ("hsi_daily.csv", "monthly.csv", "monthly_audit.csv")
US_RUN = common.US_RUN
US_MANIFEST = common.US_MANIFEST
US_MANIFEST_SHA256 = "28845f72e9895bbf574ad557b2cf7381a7dcaf896705c8ef17f0192536b7c382"
US_FILES = (common.US_JUNK, common.US_MONTHLY)
RAW_LEVEL_RE = common.RAW_LEVEL_RE
INPUT_ERRORS = (DataError, OSError, ValueError, KeyError, TypeError, OverflowError, csv.Error, DecimalException)

FIRST_DAY = date(1997, 1, 1)
LAST_DAY = date(2026, 10, 31)
FIRST_SESSION = date(1997, 1, 2)
LAST_SESSION = date(2026, 10, 30)
HKT = timezone(timedelta(hours=8))
MONTHS = tuple(f"{year:04d}-{month:02d}" for year in range(FIRST_DAY.year, LAST_DAY.year + 1)
               for month in range(1, 13) if f"{year:04d}-{month:02d}" <= "2026-10")
DAILY_TOLERANCE_PCT = Decimal("0.01")
MONTHLY_TOLERANCE_PCT = Decimal("0.001")
EPISODES = {
    "asian_financial_crisis": (1997, 1998),
    "global_financial_crisis": (2007, 2008),
    "long_decline": (2021, 2024),
}

HSIL = "https://www.hsi.com.hk"
TR_PAGE = f"{HSIL}/index-resources/total-return-index-series/"
TR_PDF = f"{HSIL}/content/dam/wpb/hsil/index/brochure/en_hk/totalreturn/totalreturn.pdf"
TR_INDEX360 = f"{HSIL}/api/wsit-hsi-ddoc-ea-index360-proxy/v1/product-data/indexes/metadata/v2"
TR_REPORTS = f"{HSIL}/api/wsit-hsi-ddoc-ea-public-website-proxy/v1/product-data/pub/series/metadata/v2"


def chart_query(index_type, interval="daily", start=FIRST_DAY):
    return urlencode({
        "data": "valueHistory", "language": "en_hk", "interval": interval,
        "startDate": start, "endDate": LAST_DAY, "indexCodes": "00001.00", "indexType": index_type,
    }).replace("00001.00", "00001%2E00")


TR_SOURCES = {
    "tri_landing": (TR_PAGE, "html"),
    "tri_brochure": (TR_PDF, "pdf"),
    "tri_availability": (f"{HSIL}/static/uploads/contents/en/products/data_subscription/pdf_eng.pdf", "pdf"),
    "tri_offerings": (f"{HSIL}/solutions/data-analytics/our-data-analytics-offerings/", "html"),
    "tri_index_details": (f"{HSIL}/en-hk/indexes/all-indexes/index-details/?seriesCode=hsi", "html"),
    "tri_history_order": (f"{HSIL}/en-hk/our-services/historical-data-order/order", "html"),
    "tri_public_reports": (TR_PAGE.rstrip("/") + ".model.json", "json"),
    "tri_daily_report_catalog": (f"{TR_REPORTS}?data=dailyReport&language=eng&seriesCode=hsi", "json"),
    "tri_gross_chart": (f"{TR_INDEX360}?{chart_query('TRI_Grs')}", "json"),
    "tri_net_chart": (f"{TR_INDEX360}?{chart_query('TRI_Net')}", "json"),
    "tri_gross_recent": (f"{TR_INDEX360}?{chart_query('TRI_Grs', 'pastMonth', date(2026, 10, 1))}", "json"),
    "tri_research_chart": (f"{HSIL}/static/uploads/contents/en/dl_centre/blog/20230713T000000.pdf", "pdf"),
}
TR_PAGE_REASONS = {
    "tri_landing": "individual_reports_no_full_download",
    "tri_brochure": "methodology_and_base_dates_only",
    "tri_availability": "subscription_catalog",
    "tri_offerings": "subscription_catalog",
    "tri_index_details": "index_profile_no_full_download",
    "tri_history_order": "subscription_catalog",
    "tri_public_reports": "report_page_model_only",
    "tri_research_chart": "research_chart_no_downloadable_series",
}
TR_DATA_PROBES = TR_SOURCES.keys() - TR_PAGE_REASONS.keys()

# HKEX Fact Book 판본별 항셍 일별 종가 표의 PDF 페이지(1부터 시작).
FACT_BOOKS = {2000: 19, 2001: 19, 2002: 21, 2011: 24, 2012: 24, 2015: 20}
HKEX_FACT_BOOK = (
    "https://www.hkex.com.hk/-/media/HKEX-Market/Market-Data/Statistics/"
    "Consolidated-Reports/HKEX-Fact-Book"
)
HKEX_AOI = "https://www.hkex.com.hk/Market-Data/Statistics/Consolidated-Reports/Securities-Statistics-Archive"
PUBLIC_MONTHLY = ("https://api.hkma.gov.hk/public/market-data-and-statistics/monthly-statistical-bulletin"
                  "/financial/capital-market-statistics?fields=end_of_month%2Ceq_mkt_hs_index&offset=0")
YAHOO_QUERY = urlencode({
    "period1": int(datetime.combine(FIRST_DAY, datetime.min.time(), timezone.utc).timestamp()),
    "period2": int(datetime.combine(LAST_DAY + timedelta(days=1), datetime.min.time(), timezone.utc).timestamp()),
    "interval": "1d",
})
PRICE_SOURCES = {
    "yahoo": (f"https://query1.finance.yahoo.com/v8/finance/chart/%5EHSI?{YAHOO_QUERY}", "json"),
    "eastmoney": (
        "https://push2his.eastmoney.com/api/qt/stock/kline/get?fields1=f1,f2,f3,f4,f5,f6"
        "&fields2=f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61"
        "&beg=19970101&end=20261031&klt=101&fqt=0&secid=100.HSI", "json"
    ),
    "stooq": ("https://stooq.com/q/d/l/?s=%5Ehsi&i=d&d1=19970101&d2=20261031", "csv"),
    "hkma": (PUBLIC_MONTHLY, "json"),
    "hkex_sessions_1998": (f"{HKEX_AOI}/All-Ordinaries-Index-%28AOI%29_daily-closing/1995_1999_item2?sc_lang=en", "html"),
    **{f"hkex_{year}": (f"{HKEX_FACT_BOOK}/HKEx-Fact-Book-{year}/fb_{year}.pdf", "pdf")
       for year in FACT_BOOKS},
    "countryeconomy_2023": ("https://countryeconomy.com/stock-exchange/hong-kong?dr=2023-08", "html"),
    "countryeconomy_2024": ("https://countryeconomy.com/stock-exchange/hong-kong?dr=2024-07", "html"),
}
SOURCES = {**TR_SOURCES, **PRICE_SOURCES}
REQUIRED_PRICE = PRICE_SOURCES.keys() - {"stooq"}

NON_SESSION = date(1998, 8, 17)
REFERENCE_DAYS = tuple(map(date.fromisoformat, (
    "2000-03-23", "2001-08-16", "2002-03-28", "2002-04-04", "2011-12-01",
    "2012-03-19", "2012-04-02", "2015-01-02", "2015-12-24", "2023-08-25", "2024-07-25",
)))
METADATA = {
    "asset": "HSI",
    "index_name": "Hang Seng Index Price Index",
    "index_basis": "price",
    "symbol": "^HSI",
    "currency": "HKD",
    "dividends_included": False,
    "publisher": "Hang Seng Indexes Company Limited",
    "primary_source": "Yahoo Finance",
    "independent_daily_source": "Eastmoney",
    "adjudication_sources": "HKEX Fact Books, HKEX securities statistics and CountryEconomy",
    "independent_additional_monthly_source": "Hong Kong Monetary Authority",
    "first_month": "1997-01",
    "last_month": "2026-10",
    "limitations": [
        "공개 경로에서 전체 대상 기간을 재현할 수 있는 공식 총수익지수 일별 자료를 확보하지 못했다.",
        "가격지수는 배당을 반영하지 않는다.",
        "두 일별 제공처가 일치하는 날을 사용하고 확인된 불일치는 별도 출처로 판정한다. "
        "두 제공처가 함께 누락한 거래일은 이 방식으로 식별할 수 없다.",
        "HKEX 연속매매 종료 기준은 16:00 HKT다. 반일장 및 마감 경매는 별도다. "
        "미국 정크 스프레드는 홍콩 거래일보다 앞선 관측값이 홍콩 마감 전에 공개됐다고 가정한다.",
        "미국 S&P 500 TR 낙폭은 같은 달 월말 자료를 매칭한다. "
        "NYSE 월말 종가가 홍콩 마감보다 늦은 달은 홍콩 마감 후 정보를 포함한다.",
    ],
}
COUNT_FIELDS = set("""
    months trading_days missing_months nonfinite_closes negative_closes zero_closes
    shared_daily_sessions direct_month_end_matches adjudicated_month_ends adjudicated_session_differences
    adjudicated_close_differences ignored_yahoo_blank_rows hkma_months sp500_month_end_after_hkex
""".split())
METRIC_FIELDS = {
    "daily_tolerance_pct", "monthly_tolerance_pct", "max_agreed_daily_diff_pct", "max_agreed_monthly_diff_pct",
}
DATE_FIELDS = {"first_session", "last_session", "first_month_end", "last_month_end"}
REASONS = frozenset(TR_PAGE_REASONS.values()) | {
    "access_restricted", "http_error", "transport_error", "validation_source", "browser_challenge",
    "no_downloadable_series",
}


def fetch(url):
    request = Request(url, headers={"User-Agent": "RR historical data verification/1.0"})
    try:
        with urlopen(request, timeout=30) as reply:
            return common.Response(reply.status, reply.read(), reply.headers.get("Content-Type"))
    except HTTPError as exc:
        with exc:
            return common.Response(exc.code, exc.read(), exc.headers.get("Content-Type"))
    except (URLError, OSError) as exc:
        return common.Response(None, None, error=str(exc))


def yahoo_prices(blob):
    chart = json.loads(blob, parse_float=Decimal)["chart"]
    if chart["error"] is not None or len(chart["result"]) != 1:
        raise DataError("Yahoo HSI 차트 응답 오류")
    entry = chart["result"][0]
    meta = entry["meta"]
    if tuple(meta[key] for key in ("symbol", "currency", "exchangeTimezoneName", "instrumentType")) != (
        "^HSI", "HKD", "Asia/Hong_Kong", "INDEX"
    ):
        raise DataError("Yahoo HSI 종목·통화·시간대 불일치")
    rows = []
    for stamp, close in zip(entry["timestamp"], entry["indicators"]["quote"][0]["close"], strict=True):
        if type(stamp) is not int:
            raise DataError("Yahoo HSI 시각 형식 오류")
        day = datetime.fromtimestamp(stamp, HKT).date()
        value = None if close is None else common.number(close, "Yahoo HSI", day).quantize(common.CENT)
        if value == 0:
            raise DataError(f"{day}: Yahoo HSI 종가 정밀도 오류")
        rows.append((day, value))
    return common.ordered_series(rows)


def eastmoney_prices(blob):
    payload = json.loads(blob)
    data = payload["data"]
    if payload["rc"] != 0 or (data["market"], data["code"], data["name"], data["decimal"]) != (100, "HSI", "恒生指数", 2):
        raise DataError("Eastmoney HSI 종목 또는 가격 단위 불일치")
    rows = []
    for line in data["klines"]:
        fields = line.split(",")
        if len(fields) != 11 or not re.fullmatch(r"[0-9]+\.[0-9]{2}", fields[2]):
            raise DataError("Eastmoney HSI 일별 행 형식 오류")
        day = common.csv_date(fields[0])
        rows.append((day, common.number(fields[2], "Eastmoney HSI", day)))
    return common.ordered_series(rows)


def month_ends(prices):
    ends = {day.isoformat()[:7]: day for day in sorted(prices)}
    if tuple(ends) != MONTHS:
        raise DataError("HSI 대상 월 누락 또는 범위 오류")
    return ends


def hkex_table(text, year):
    title = f"Hang Seng Index, daily closing ({year})"
    if title not in text:
        raise DataError(f"HKEX {year} 항셍 일별 종가 표 제목 오류")
    target_days = {day.day for day in REFERENCE_DAYS if day.year == year}
    rows = {}
    for line in text.split(title, 1)[1].splitlines():
        cells = line.split()[:13]
        if len(cells) != 13 or not cells[0].isdigit():
            continue
        day_of_month = int(cells[0])
        if day_of_month in target_days and all(re.fullmatch(r"(?:[0-9,]+\.[0-9]{2}|[-–—])", x) for x in cells[1:]):
            rows[day_of_month] = cells[1:]
            if rows.keys() == target_days:
                return rows
    raise DataError(f"HKEX {year} 항셍 일별 종가 표 행 누락")


def countryeconomy_close(blob, day):
    pattern = rf'<td class="fecha" data-value="{day}">[^<]+</td>\s*<td class="numero" data-value="([0-9]+\.[0-9]+)">'
    matches = re.findall(pattern, blob.decode())
    if len(matches) != 1:
        raise DataError(f"{day}: CountryEconomy 독립 종가 행 누락·중복")
    return common.number(matches[0], "CountryEconomy HSI", day)


def reference_closes(blobs):
    try:
        from pypdf import PdfReader
    except ImportError:
        raise DataError("HKEX 원본 PDF 확인에 pypdf가 필요합니다") from None
    tables = {}
    logger = logging.getLogger("pypdf")
    previous_level = logger.level
    logger.setLevel(logging.CRITICAL + 1)
    try:
        for year, page in FACT_BOOKS.items():
            try:
                text = PdfReader(BytesIO(blobs[f"hkex_{year}"])).pages[page - 1].extract_text(extraction_mode="layout")
            except Exception as exc:
                raise DataError(f"HKEX {year} PDF 파싱 오류") from exc
            tables[year] = hkex_table(text, year)
    finally:
        logger.setLevel(previous_level)
    aoi = blobs["hkex_sessions_1998"].decode()
    if "All Ordinaries Index" not in aoi or not all(s in aoi for s in ("1998/08/14", "1998/08/18")) or "1998/08/17" in aoi:
        raise DataError("HKEX 1998-08-17 휴장 근거 확인 오류")
    references = {NON_SESSION: None}
    for day in REFERENCE_DAYS:
        if day.year in tables:
            cell = tables[day.year][day.day][day.month - 1]
            references[day] = common.number(cell.replace(",", ""), "HKEX HSI", day)
        else:
            references[day] = countryeconomy_close(blobs[f"countryeconomy_{day.year}"], day)
    return references


def difference_pct(first, second):
    return abs(first / second - 1) * 100


def reconcile(yahoo_rows, eastmoney, references):
    yahoo = {day: price for day, price in yahoo_rows.items() if price is not None}
    absent = yahoo.keys() ^ eastmoney.keys()
    if absent - references.keys():
        raise DataError(f"독립 일별 거래일 불일치: {min(absent - references.keys())}")
    yahoo_months, eastmoney_months = month_ends(yahoo), month_ends(eastmoney)
    joint = yahoo.keys() & eastmoney.keys()
    daily_diff = {day: difference_pct(yahoo[day], eastmoney[day]) for day in sorted(joint)}
    unresolved = [day for day, gap in daily_diff.items() if gap > DAILY_TOLERANCE_PCT and day not in references]
    if unresolved:
        raise DataError(f"독립 일별 종가 불일치: {unresolved[0]}")
    merged = {**eastmoney, **yahoo}
    for day, reference in references.items():
        if reference is None:
            if day in eastmoney:
                raise DataError(f"{day}: HKEX 휴장일에 독립 출처 종가 존재")
            merged.pop(day, None)
        elif reference not in (yahoo.get(day), eastmoney.get(day)):
            raise DataError(f"{day}: 두 출처 모두 독립 기준 종가와 불일치")
        else:
            merged[day] = reference
    prices = dict(sorted(merged.items()))
    months = month_ends(prices)
    monthly_diff = []
    adjudicated_months = 0
    removed = {day for day, reference in references.items() if reference is None}
    for month, day in months.items():
        left, right = yahoo_months[month], eastmoney_months[month]
        if left == right == day:
            delta = daily_diff[day]
            if delta > MONTHLY_TOLERANCE_PCT and day not in references:
                raise DataError(f"독립 월말 종가 불일치: {day}")
            if day not in references:
                monthly_diff.append(delta)
        elif (day in references or {left, right} & removed) and all(
            end == day or end in removed or (end < day and day in absent) for end in (left, right)
        ):
            adjudicated_months += 1
        else:
            raise DataError(f"독립 월말 거래일 불일치: {month}")
    if (next(iter(prices)), next(reversed(prices))) != (FIRST_SESSION, LAST_SESSION):
        raise DataError("HSI 최초·최종 거래일 불일치")
    if any(day.weekday() > 4 or not FIRST_DAY <= day <= LAST_DAY for day in prices):
        raise DataError("HSI 대상 기간 밖 또는 주말 유효 종가")
    if any(not value.is_finite() or value <= 0 for value in prices.values()):
        raise DataError("HSI 유한 양수 종가 검증 실패")
    checks = {
        "shared_daily_sessions": len(joint),
        "direct_month_end_matches": len(months) - adjudicated_months,
        "adjudicated_month_ends": adjudicated_months,
        "adjudicated_session_differences": len(absent),
        "adjudicated_close_differences": sum(gap > DAILY_TOLERANCE_PCT for gap in daily_diff.values()),
        "ignored_yahoo_blank_rows": len(yahoo_rows) - len(yahoo),
        "daily_tolerance_pct": float(DAILY_TOLERANCE_PCT),
        "monthly_tolerance_pct": float(MONTHLY_TOLERANCE_PCT),
        "max_agreed_daily_diff_pct": round(float(max(gap for day, gap in daily_diff.items() if day not in references)), 8),
        "max_agreed_monthly_diff_pct": round(float(max(monthly_diff)), 8),
    }
    differences = {day.isoformat(): {
        "yahoo": str(yahoo[day]) if day in yahoo else None,
        "eastmoney": str(eastmoney[day]) if day in eastmoney else None,
        "adjudicated": str(reference) if reference is not None else None,
    } for day, reference in sorted(references.items())}
    return prices, months, checks, differences


def hkma_matches(blob, prices, months):
    payload = json.loads(blob, parse_float=Decimal)
    if payload["header"]["err_code"] != "0000":
        raise DataError("HKMA 항셍 월말 자료 오류")
    seen = set()
    for row in payload["result"]["records"]:
        month = row["end_of_month"]
        if month not in months:
            continue
        day = months[month]
        if month in seen or difference_pct(prices[day], common.number(row["eq_mkt_hs_index"], "HKMA HSI", day)) > MONTHLY_TOLERANCE_PCT:
            raise DataError(f"HKMA 항셍 월말 종가 불일치·중복: {month}")
        seen.add(month)
    if LAST_SESSION.isoformat()[:7] not in seen or len(seen) < 12:
        raise DataError("HKMA 항셍 최근 월말 자료 부족")
    return len(seen)


def episode_drawdown(prices, years):
    peak = trough = high_day = None
    high = worst = Decimal(0)
    for day, close in prices.items():
        if not years[0] <= day.year <= years[1]:
            continue
        if close > high:
            high_day, high = day, close
        drawdown = close / high - 1
        if drawdown < worst:
            peak, trough, worst = high_day, day, drawdown
    if peak is None:
        raise DataError("역사 구간 낙폭 검증 실패")
    return {"peak_date": peak.isoformat(), "trough_date": trough.isoformat(),
            "drawdown_pct": round(float(worst * 100), 6)}


def monthly_outputs(prices, months, junk_blob, us_monthly_blob):
    junk = common.oas_series(junk_blob)
    junk_dates = tuple(junk)
    if junk_dates[-1] < LAST_SESSION:
        raise DataError("미국 확정 정크 스프레드의 대상 기간 끝 자료 부족")
    us_months = {row["date"][:7]: common.csv_date(row["date"])
                 for row in common.csv_records(us_monthly_blob, ("date",))}
    if tuple(us_months) != MONTHS:
        raise DataError("미국 확정 월말 거래일 범위 불일치")
    monthly, audit = [], []
    for month, day in months.items():
        observed, spread = common.latest_before(junk, junk_dates, day)
        nyse = us_months[month]
        row = (day, prices[day], spread)
        monthly.append(row)
        audit.append((*row, observed, (day - observed).days, nyse, int(nyse >= day)))
    return monthly, audit


def make_outputs(blobs, attempts):
    prices, months, checks, differences = reconcile(
        yahoo_prices(blobs["yahoo"]), eastmoney_prices(blobs["eastmoney"]), reference_closes(blobs)
    )
    monthly, audit = monthly_outputs(prices, months, blobs[common.US_JUNK], blobs[common.US_MONTHLY])
    checks.update(
        months=len(months), trading_days=len(prices), missing_months=0, nonfinite_closes=0, negative_closes=0,
        zero_closes=0, first_session=str(next(iter(prices))), last_session=str(next(reversed(prices))),
        first_month_end=str(monthly[0][0]), last_month_end=str(monthly[-1][0]),
        hkma_months=hkma_matches(blobs["hkma"], prices, months),
        sp500_month_end_after_hkex=sum(row[-1] for row in audit),
        historical_drawdowns={name: episode_drawdown(prices, years) for name, years in EPISODES.items()},
    )
    monthly_columns = ("date", "hsi", "junk_spread")
    outputs = {
        "hsi_daily.csv": common.make_csv(("date", "hsi"), prices.items()),
        "monthly.csv": common.make_csv(monthly_columns, monthly),
        "monthly_audit.csv": common.make_csv(
            (*monthly_columns, "junk_observed_date", "junk_days_before", "nyse_month_end", "nyse_month_end_after_hkex"), audit
        ),
        "checks_detail.json": common.json_bytes({"request_attempts": attempts, "reconciled_rows": differences}),
    }
    return outputs, checks


def attempt_reason(name, status, body):
    if status is None:
        return "transport_error"
    if status in {401, 403, 429}:
        return "access_restricted"
    if status != 200:
        return "http_error"
    if name in TR_PAGE_REASONS:
        return TR_PAGE_REASONS[name]
    if name in TR_DATA_PROBES:
        # 공개 검색에서 숫자 자료를 받으면 가격지수로 자동 대체하지 않는다.
        # 범위나 스키마가 바뀐 응답은 검토한 뒤 규칙을 확정해야 한다.
        raise DataError("공식 TR 자료 응답 변경: 공개 이력 범위와 지수 기준 확인 필요")
    if name == "stooq":
        if body.lstrip().lower().startswith((b"<html", b"<!doctype html")):
            return "browser_challenge"
        if not body.startswith(b"Date,"):
            return "no_downloadable_series"
    return "validation_source"


def raw_path(name, run_id):
    return (RAW / f"{name}_{run_id}.{SOURCES[name][1]}").as_posix()


def output_paths(run_id):
    return {
        **{name: (VERSIONS / run_id / name).as_posix() for name in OUTPUT_NAMES},
        "checks_detail.json": (LOCAL / run_id / "checks_detail.json").as_posix(),
    }


def require_fields(obj, expected):
    if not isinstance(obj, dict) or obj.keys() != set(expected):
        raise DataError("공개 매니페스트 허용 필드 불일치")


def public_manifest_bytes(manifest):
    require_fields(manifest, {
        "run_id", "created_utc", "rules_version", "script_sha256", "us_run_id",
        "metadata", "sources", "inputs", "outputs", "checks",
    })
    run_id = manifest["run_id"]
    if not isinstance(run_id, str) or not common.RUN_ID_RE.fullmatch(run_id):
        raise DataError("공개 매니페스트 실행 ID 형식 오류")
    stamp = datetime.strptime(run_id, "%Y%m%dT%H%M%SZ").strftime("%Y-%m-%dT%H:%M:%SZ")
    if (manifest["created_utc"] != stamp or manifest["us_run_id"] != US_RUN
            or type(manifest["rules_version"]) is not int or manifest["rules_version"] != RULES_VERSION):
        raise DataError("공개 매니페스트 생성 시간·미국 입력·규칙 버전 오류")
    if common.json_bytes(manifest["metadata"]) != common.json_bytes(METADATA):
        raise DataError("공개 매니페스트 메타데이터 오류")
    sources = manifest["sources"]
    require_fields(sources, SOURCES)
    raw_paths = []
    for name, (url, _) in SOURCES.items():
        attempt = sources[name]
        require_fields(attempt, {"url", "http_status", "reason"})
        code = attempt["http_status"]
        if (attempt["url"] != url or attempt["reason"] not in REASONS
                or (code is not None and (type(code) is not int or not 100 <= code <= 599))
                or (code is None) != (attempt["reason"] == "transport_error")):
            raise DataError("공개 매니페스트 출처 상태 오류")
        if code is not None:
            raw_paths.append(raw_path(name, run_id))
    require_fields(manifest["inputs"], {US_MANIFEST, *US_FILES, *raw_paths})
    require_fields(manifest["outputs"], output_paths(run_id).values())
    hashes = (manifest["script_sha256"], *manifest["inputs"].values(), *manifest["outputs"].values())
    if any(not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value) for value in hashes):
        raise DataError("공개 매니페스트 SHA-256 형식 오류")
    if manifest["inputs"][US_MANIFEST] != US_MANIFEST_SHA256:
        raise DataError("공개 매니페스트 미국 확정본 SHA-256 불일치")
    checks = manifest["checks"]
    require_fields(checks, COUNT_FIELDS | METRIC_FIELDS | DATE_FIELDS | {"historical_drawdowns"})
    for key in COUNT_FIELDS:
        if type(checks[key]) is not int or not 0 <= checks[key] <= (LAST_DAY - FIRST_DAY).days + 1:
            raise DataError("공개 매니페스트 건수 범위 오류")
    for key in METRIC_FIELDS:
        if type(checks[key]) not in (float, int) or not math.isfinite(checks[key]) or not 0 <= checks[key] <= 1:
            raise DataError("공개 매니페스트 차이 통계 범위 오류")
    for key in DATE_FIELDS:
        common.csv_date(checks[key])
    episodes = checks["historical_drawdowns"]
    require_fields(episodes, EPISODES)
    for name, episode in episodes.items():
        require_fields(episode, {"peak_date", "trough_date", "drawdown_pct"})
        peak = common.csv_date(episode["peak_date"])
        trough = common.csv_date(episode["trough_date"])
        first_year, last_year = EPISODES[name]
        value = episode["drawdown_pct"]
        if (not first_year <= peak.year <= trough.year <= last_year or peak >= trough
                or type(value) not in (float, int) or not math.isfinite(value) or not -100 < value < 0):
            raise DataError("공개 매니페스트 역사 구간 낙폭 통계 오류")
    blob = common.json_bytes(manifest)
    if RAW_LEVEL_RE.search(blob.decode()):
        raise DataError("공개 매니페스트 지수 원값 패턴 검출")
    return blob


def verified_us_inputs(root):
    manifest_blob = common.checked_bytes(root, US_MANIFEST, US_MANIFEST_SHA256)
    manifest = json.loads(manifest_blob)
    if manifest["run_id"] != US_RUN:
        raise DataError("미국 확정 입력 실행 ID 불일치")
    return {
        US_MANIFEST: manifest_blob,
        **{rel: common.checked_bytes(root, rel, manifest["outputs"][rel]["sha256"]) for rel in US_FILES},
    }


def collect(root, run_id, sources, inputs, attempts, detail):
    with ThreadPoolExecutor(max_workers=6) as pool:
        responses = list(pool.map(fetch, (url for url, _ in sources.values())))
    blobs = {}
    # 모든 요청의 원본을 보관한 뒤 상태를 판정한다.
    for (name, (url, _)), response in zip(sources.items(), responses, strict=True):
        detail[name] = {"url": url, "http_status": response.status,
                        "content_type": response.content_type, "transport_error": response.error}
        if response.body is not None:
            rel = raw_path(name, run_id)
            common.write_new(root / rel, response.body)
            inputs[rel] = common.sha256(response.body)
        blobs[name] = response.body
    for name, blob in blobs.items():
        status = detail[name]["http_status"]
        attempts[name] = {"url": sources[name][0], "http_status": status,
                          "reason": attempt_reason(name, status, blob)}
    return blobs


def check_required_sources(attempts):
    if any(attempts[name]["http_status"] != 200 for name in ("tri_landing", "tri_brochure", "tri_offerings")):
        raise DataError("공식 HSI TR 안내 자료 확인 실패")
    if all(attempts[name]["reason"] == "transport_error" for name in TR_DATA_PROBES):
        raise DataError("공식 HSI TR 자료에 대한 응답 확인 실패")
    if any(attempts[name]["reason"] != "validation_source" for name in REQUIRED_PRICE):
        raise DataError("HSI 가격지수의 필수 독립 검증 출처 확보 실패")


def prepare(root, run_id, created):
    if not common.RUN_ID_RE.fullmatch(run_id):
        raise DataError("실행 ID 형식 오류")
    for directory in (RAW, VERSIONS, MANIFESTS, LOCAL):
        (root / directory).mkdir(parents=True, exist_ok=True)
    local = root / LOCAL / run_id
    version = root / VERSIONS / run_id
    manifest_path = root / MANIFESTS / f"{run_id}.json"
    if version.exists() or manifest_path.exists():
        raise DataError("이미 존재하는 HSI 실행 ID")
    local.mkdir()
    requests, attempts = {}, {}
    try:
        blobs = verified_us_inputs(root)
        inputs = {rel: common.sha256(blob) for rel, blob in blobs.items()}
        collect(root, run_id, TR_SOURCES, inputs, attempts, requests)
        blobs.update(collect(root, run_id, PRICE_SOURCES, inputs, attempts, requests))
        check_required_sources(attempts)
        outputs, checks = make_outputs(blobs, attempts)
        paths = output_paths(run_id)
        manifest = {
            "run_id": run_id, "created_utc": created.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "rules_version": RULES_VERSION, "us_run_id": US_RUN,
            "script_sha256": common.sha256(Path(__file__).read_bytes()),
            "metadata": METADATA, "sources": attempts, "inputs": inputs,
            "outputs": {paths[name]: common.sha256(blob) for name, blob in outputs.items()},
            "checks": checks,
        }
        manifest_blob = public_manifest_bytes(manifest)
        common.write_new(root / paths["checks_detail.json"], outputs["checks_detail.json"])
        with TemporaryDirectory(dir=version.parent, prefix=".staging-") as staging:
            staged = Path(staging) / run_id
            staged.mkdir()
            for name in OUTPUT_NAMES:
                common.write_new(staged / name, outputs[name])
            staged.rename(version)
        common.publish_manifest(manifest_path, manifest_blob)
    except INPUT_ERRORS as exc:
        common.write_new(local / "failure.json", common.json_bytes({"requests": requests, "failure": str(exc)}))
        raise
    return manifest


def load_run(root, run_id):
    if not common.RUN_ID_RE.fullmatch(run_id):
        raise DataError("실행 ID 형식 오류")
    manifest = json.loads((root / MANIFESTS / f"{run_id}.json").read_bytes())
    public_manifest_bytes(manifest)
    if manifest["run_id"] != run_id:
        raise DataError("매니페스트 실행 ID 불일치")
    attempt_entries = manifest["sources"]
    check_required_sources(attempt_entries)
    blobs = verified_us_inputs(root)
    for rel, blob in blobs.items():
        if common.sha256(blob) != manifest["inputs"][rel]:
            raise DataError("미국 확정 입력 SHA-256 불일치")
    for name, attempt in attempt_entries.items():
        status = attempt["http_status"]
        if status is not None:
            rel = raw_path(name, run_id)
            blobs[name] = common.checked_bytes(root, rel, manifest["inputs"][rel])
        if attempt["reason"] != attempt_reason(name, status, blobs.get(name)):
            raise DataError("저장된 출처 상태와 매니페스트 불일치")
    for rel, digest in manifest["outputs"].items():
        common.checked_bytes(root, rel, digest)
    return manifest, blobs


def rebuild(root, run_id):
    manifest, blobs = load_run(root, run_id)
    outputs, checks = make_outputs(blobs, manifest["sources"])
    for name, path in output_paths(run_id).items():
        if common.sha256(outputs[name]) != manifest["outputs"][path]:
            raise DataError("재생성 SHA-256 불일치")
    if checks != manifest["checks"]:
        raise DataError("재계산 통계와 매니페스트 불일치")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--verify", action="store_true", help="확정 실행의 저장 입출력 SHA-256 검증")
    modes.add_argument("--rebuild", metavar="RUN_ID", help="저장 원본으로 입출력과 통계 재현 검증")
    args = parser.parse_args(argv)
    try:
        if args.rebuild:
            rebuild(ROOT, args.rebuild)
            print(f"{args.rebuild}: CSV 3개·진단 재생성 SHA-256 및 통계 일치")
        elif args.verify:
            manifests = sorted((ROOT / MANIFESTS).glob("*.json"))
            if not manifests:
                raise DataError("확정 HSI 실행 없음")
            for path in manifests:
                load_run(ROOT, path.stem)
                print(f"{path.stem}: 저장된 입력·출력 SHA-256 일치")
        else:
            now = datetime.now(timezone.utc)
            run_id = now.strftime("%Y%m%dT%H%M%SZ")
            print(f"{run_id}: HSI 데이터 준비 시작")
            checks = prepare(ROOT, run_id, now)["checks"]
            print(f"{run_id}: HSI {checks['months']}개월, {checks['trading_days']}거래일 확정")
    except INPUT_ERRORS:
        print("HSI 준비 또는 검증 실패. 준비 실패 상세는 data/local/hsi/에 보관합니다.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
