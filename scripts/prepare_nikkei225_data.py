#!/usr/bin/env python3
"""Prepare the fixed Nikkei 225 research input, with no backtest execution."""

from __future__ import annotations

import argparse
from bisect import bisect_left
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import csv
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import io
import json
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


ROOT = Path(__file__).resolve().parents[1]
START, END = date(1997, 1, 1), date(2026, 10, 31)
US_RUN = "20261128T050030Z"
US_MANIFEST = f"data/manifests/{US_RUN}.json"
US_JUNK = f"data/processed/versions/{US_RUN}/junk_spread_daily.csv"
US_MONTHLY = f"data/processed/versions/{US_RUN}/monthly.csv"
RAW = Path("data/raw/nikkei225")
VERSIONS = Path("data/processed/nikkei225/versions")
MANIFESTS = Path("data/manifests/nikkei225")
LOCAL = Path("data/local/nikkei225")
OUTPUT_NAMES = ("nikkei225_daily.csv", "monthly.csv", "monthly_audit.csv")
RULES_VERSION = 1
RUN_ID_RE = re.compile(r"[0-9]{8}T[0-9]{6}Z")
RAW_LEVEL_RE = re.compile(r"(?<![\w.])(?:\d{3,}|\d{1,3}(?:,\d{3})+)\.\d+")
JPY = timezone(timedelta(hours=9))
try:
    EASTERN = ZoneInfo("America/New_York")
except ZoneInfoNotFoundError:
    EASTERN = None
PRICE_TOLERANCE_PCT = Decimal("0.001")
CENT = Decimal("0.01")
HUNDRED = Decimal(100)

JPX_CALENDAR = "https://www.jpx.co.jp/english/corporate/about-jpx/calendar/index.html"
JPX_HOURS = "https://www.jpx.co.jp/equities/trading/domestic/tvdivq0000006blj-att/tradinghours_jp.pdf"
JPX_HALT = "https://www.jpx.co.jp/english/corporate/news/news-releases/0060/b5b4pj000003r769-att/trading_system.pdf"
NIKKEI_HALT = "https://indexes.nikkei.co.jp/nkave/archives/news/20201001E_1.pdf"
TR_FAQ = "https://indexes.nikkei.co.jp/nkave/archives/faq/faq_nikkei_225_total_return_index_en.pdf"
OAS_SOURCE = "https://fred.stlouisfed.org/series/BAMLH0A0HYM2"
TSE_HALT = date(2020, 10, 1)
# Only the date lists below are accepted source gaps. Every month-end must be
# present in both feeds, and every expected trading day must be present in one.
KNOWN_YAHOO_GAPS = {date.fromisoformat(d) for d in ("2009-09-01", "2010-07-20", "2010-09-15")}
KNOWN_FRED_GAPS = {date(2007, 12, 25), date(2008, 12, 25)}
KNOWN_YAHOO_NON_SESSIONS = {date(1997, 2, 11), date(2018, 7, 16)}
KNOWN_FRED_NON_SESSIONS = {TSE_HALT}

NIKKEI_HISTORY = "https://indexes.nikkei.co.jp/nkave/historical/"
YAHOO_CHART = "https://query1.finance.yahoo.com/v8/finance/chart/"
FRED_CSV = "https://fred.stlouisfed.org/graph/fredgraph.csv?id="
TR_SOURCES = {
    "nikkei_tr_daily": (NIKKEI_HISTORY + "nikkei_225_total_return_index_daily_en.csv", "csv"),
    "nikkei_tr_monthly": (NIKKEI_HISTORY + "nikkei_225_total_return_index_monthly_en.csv", "csv"),
    "yahoo_n225tr": (YAHOO_CHART + "%5EN225TR?range=max&interval=1d", "json"),
    "fred_n225tr": (FRED_CSV + "N225TR", "csv"),
    "fred_catalog": ("https://fred.stlouisfed.org/searchresults/?st=Nikkei%20225%20Total%20Return", "html"),
    "stooq_nk225tr": ("https://stooq.com/q/d/l/?s=%5Enk225tr&i=m", "csv"),
}
CALENDAR_SOURCE = ("https://www8.cao.go.jp/chosei/shukujitsu/syukujitsu.csv", "csv")
BASE_LIMITATIONS = [
    "정크 스프레드는 미국 종가 기준 ICE BofA US High Yield OAS다. "
    "도쿄 월말의 날짜보다 앞선 비공백 관측만 쓰며, TSE 마감 전 실제 게시 시각과 당시 공개값은 "
    "전체 기간에 대해 검증하지 못했다. 전일 미국 관측값도 도쿄 장 마감 시점에는 아직 미공개였을 수 있다.",
    "도쿄 정규 마감은 2024-11-05 전 JST 15:00(미 동부 표준시 01:00, 서머타임 02:00), "
    "그날부터 JST 15:30(미 동부 표준시 01:30, 서머타임 02:30)이다. "
    "2008년까지 연말 마지막 세션은 JST 11:00(미 동부 전날 21:00) 반일장이었다.",
    "JS 지연 민감도에서 1~2영업일은 선택된 관측보다 앞선 비공백 미국 평일 OAS 관측 1~2개를 뜻한다. "
    "기본 매칭에는 날짜 조건을 만족하는 ICE 주말 관측도 쓸 수 있다.",
]
PRICE_LIMITATIONS = [
    "공식 니케이225 가격 지수(Price Index)를 사용한다. 배당과 배당 재투자 수익이 제외된다.",
    "월말은 358개월 모두 FRED/Yahoo 양쪽으로 확인했다. 일별 자료는 TSE 거래일 중 표기한 "
    "기존 공급처 누락일에 한해 상대 공급처의 관측 종가를 사용했다.",
]


class DataError(Exception):
    """An input, reconciliation, or integrity check failed."""


@dataclass(frozen=True)
class Response:
    status: int | None
    body: bytes | None
    content_type: str | None = None
    error: str | None = None


def price_sources():
    start = int(datetime.combine(START, time(), JPY).timestamp())
    end = int(datetime.combine(END + timedelta(days=1), time(), JPY).timestamp())
    return {
        "fred_price": (FRED_CSV + "NIKKEI225", "csv"),
        "yahoo_price": (YAHOO_CHART + f"%5EN225?period1={start}&period2={end}&interval=1d&events=history", "json"),
    }


def fetch(url):
    request = Request(url, headers={"User-Agent": "Mozilla/5.0"})
    for attempt in range(2):
        try:
            with urlopen(request, timeout=20) as reply:
                return Response(reply.status, reply.read(), reply.headers.get("Content-Type"))
        except HTTPError as exc:
            with exc:
                result = Response(exc.code, exc.read(), exc.headers.get("Content-Type"))
            if exc.code not in {429, 500, 502, 503, 504}:
                return result
        except (URLError, OSError) as exc:
            result = Response(None, None, error=str(exc))
        if attempt:
            return result


def sha256(blob):
    return hashlib.sha256(blob).hexdigest()


def json_bytes(value):
    return (json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode()


def public_manifest_bytes(manifest):
    def check(value):
        if isinstance(value, dict):
            for key, item in value.items():
                if key in {"value", "close", "junk_spread", "nikkei225", "sp500tr", "price", "index_level"}:
                    raise DataError("공개 매니페스트에 원값 필드가 있습니다")
                if isinstance(item, float) and not key.endswith(("_pct", "_pp")):
                    raise DataError("공개 매니페스트의 소수는 비율·차이 통계 필드만 허용합니다")
                check(item)
        elif isinstance(value, list):
            for item in value:
                if isinstance(item, float):
                    raise DataError("공개 매니페스트에 이름 없는 소수가 있습니다")
                check(item)

    check(manifest)
    blob = json_bytes(manifest)
    if RAW_LEVEL_RE.search(blob.decode()):
        raise DataError("공개 매니페스트에 지수 원값 형태의 숫자가 있습니다")
    return blob


def checked_bytes(root, rel, expected):
    blob = (root / rel).read_bytes()
    if sha256(blob) != expected:
        raise DataError(f"SHA-256 불일치: {rel}")
    return blob


def csv_records(blob, required):
    rows = csv.DictReader(io.StringIO(blob.decode("utf-8-sig"), newline=""), strict=True)
    if rows.fieldnames is None or not set(required).issubset(rows.fieldnames):
        raise DataError(f"필수 CSV 열 없음: {', '.join(required)}")
    for row in rows:
        if None in row or any(row[name] is None for name in required):
            raise DataError("CSV 행의 열 개수 오류")
        yield row


def csv_date(value):
    parsed = date.fromisoformat(value)
    if parsed.isoformat() != value:
        raise DataError("CSV 날짜 형식 오류")
    return parsed


def jp_date(value):
    if not re.fullmatch(r"\d{4}/\d{1,2}/\d{1,2}", value):
        raise DataError("일본 자료 날짜 형식 오류")
    return date(*map(int, value.split("/")))


def number(value, label, day, *, allow_zero=False):
    try:
        parsed = Decimal(str(value))
    except InvalidOperation:
        raise DataError(f"{label} {day}: 숫자 또는 필수 값 오류") from None
    if not parsed.is_finite() or parsed < 0 or (parsed == 0 and not allow_zero):
        raise DataError(f"{label} {day}: 유한한 범위 밖의 값")
    return parsed


def ordered_series(dates_and_values):
    result = {}
    for day, value in dates_and_values:
        if result and day <= next(reversed(result)):
            raise DataError(f"날짜 중복 또는 순서 오류: {day}")
        result[day] = value
    if not result:
        raise DataError("날짜가 있는 관측 자료가 비어 있습니다")
    return result


def yahoo_series(blob, symbol):
    result, = json.loads(blob)["chart"]["result"]
    meta = result["meta"]
    if (meta["symbol"], meta["currency"], meta["exchangeTimezoneName"], meta["instrumentType"]) != (
        symbol, "JPY", "Asia/Tokyo", "INDEX"
    ):
        raise DataError("Yahoo 종목·통화·시간대·유형 불일치")
    quotes, = result["indicators"]["quote"]
    dates_and_values = zip(result["timestamp"], quotes["close"], strict=True)
    return ordered_series(
        (datetime.fromtimestamp(stamp, JPY).date(), close)
        for stamp, close in dates_and_values
    )


def fred_series(blob, series):
    return ordered_series(
        (csv_date(row["observation_date"]), row[series])
        for row in csv_records(blob, ("observation_date", series))
    )


def official_tr_series(blob):
    rows = csv.reader(io.StringIO(blob.decode("cp932"), newline=""), strict=True)
    header = next(rows, [])
    if header[:2] != ["Date of Data", "Close"]:
        raise DataError("공식 총수익 CSV 헤더 오류")
    dates_and_closes = []
    for row in rows:
        if not row or (len(row) == 1 and row[0].startswith(("This material", "Monthly index values"))):
            continue
        if len(row) != len(header):
            raise DataError("공식 총수익 CSV 행의 열 개수 오류")
        dates_and_closes.append((jp_date(row[0]), row[1]))
    return ordered_series(dates_and_closes)


def positive_closes(series, label):
    # FRED represents scheduled closures with an empty cell or dot. Yahoo
    # can include null placeholders. The TSE session check handles both.
    return {
        day: number(value, label, day)
        for day, value in series.items()
        if START <= day <= END and value not in (None, "", ".")
    }


def trading_sessions(holiday_blob):
    rows = csv.reader(io.StringIO(holiday_blob.decode("cp932"), newline=""), strict=True)
    if next(rows, []) != ["国民の祝日・休日月日", "国民の祝日・休日名称"]:
        raise DataError("일본 내각부 휴일 CSV 헤더 오류")
    holidays = ordered_series((jp_date(day), name) for day, name in rows)
    if min(holidays) > START or max(holidays) < END:
        raise DataError("일본 내각부 휴일 CSV가 작업 기간을 모두 포함하지 않습니다")
    return {
        day for offset in range((END - START).days + 1)
        if (day := START + timedelta(days=offset)).weekday() < 5
        and day not in holidays and (day.month, day.day) not in {(1, 2), (1, 3), (12, 31)}
        and day != TSE_HALT
    }


def months_in_scope():
    months = []
    cursor = START
    while cursor <= END:
        months.append(cursor.isoformat()[:7])
        cursor = date(cursor.year + (cursor.month == 12), cursor.month % 12 + 1, 1)
    return months


def month_ends(series):
    return {day.isoformat()[:7]: day for day in sorted(series) if START <= day <= END}


def reconcile_price(fred_blob, yahoo_blob, sessions):
    fred = positive_closes(fred_series(fred_blob, "NIKKEI225"), "FRED")
    yahoo_raw = positive_closes(yahoo_series(yahoo_blob, "^N225"), "Yahoo")
    yahoo = {day: close.quantize(CENT) for day, close in yahoo_raw.items()}
    month_days = set(month_ends(sessions).values())
    for label, series, allowed_gaps, allowed_extras in (
        ("FRED", fred, KNOWN_FRED_GAPS, KNOWN_FRED_NON_SESSIONS),
        ("Yahoo", yahoo, KNOWN_YAHOO_GAPS, KNOWN_YAHOO_NON_SESSIONS),
    ):
        missing, extra = sessions - series.keys(), series.keys() - sessions
        unexplained = (missing - allowed_gaps) | (extra - allowed_extras) | (missing & month_days)
        if unexplained:
            dates = ", ".join(day.isoformat() for day in sorted(unexplained)[:8])
            raise DataError(f"{label}: 설명되지 않은 TSE 날짜 차이 ({len(unexplained)}건, {dates})")
    dates = sorted(sessions)
    if uncovered := sessions - (fred.keys() | yahoo.keys()):
        raise DataError(f"양 출처에 TSE 종가 누락: {min(uncovered)}")
    overlap = sessions & fred.keys() & yahoo.keys()
    if not overlap:
        raise DataError("가격 지수 교차검증 겹치는 거래일 없음")
    diffs = {day: abs(yahoo[day] - fred[day]) / fred[day] * HUNDRED for day in overlap}
    worst = max(diffs, key=lambda day: (diffs[day], -day.toordinal()))
    if diffs[worst] > PRICE_TOLERANCE_PCT:
        raise DataError(f"가격 지수 교차검증 허용 오차 초과: {worst}")
    closes = {day: fred[day] if day in fred else yahoo[day] for day in dates}
    stats = {
        "tolerance_pct": float(PRICE_TOLERANCE_PCT),
        "daily_compared": len(overlap),
        "daily_exact": sum(not diff for diff in diffs.values()),
        "daily_max_abs_diff_pct": rounded(diffs[worst]),
        "daily_max_diff_date": worst.isoformat(),
        "days_over_tolerance": 0,
        "monthly_compared": len(month_days),
        "monthly_exact": sum(not diffs[day] for day in month_days),
        "monthly_max_abs_diff_pct": rounded(max(diffs[day] for day in month_days)),
        "fred_only_session_dates": sorted(day.isoformat() for day in sessions & (fred.keys() - yahoo.keys())),
        "yahoo_only_session_dates": sorted(day.isoformat() for day in sessions & (yahoo.keys() - fred.keys())),
        "fred_non_session_dates_excluded": sorted(day.isoformat() for day in fred.keys() - sessions),
        "yahoo_non_session_dates_excluded": sorted(day.isoformat() for day in yahoo.keys() - sessions),
    }
    return closes, diffs, stats


def rounded(value):
    return round(float(value), 10)


def oas_series(blob):
    series = ordered_series(
        (csv_date(row["date"]), row["junk_spread"]) for row in csv_records(blob, ("date", "junk_spread"))
    )
    return {
        day: number(value, "OAS", day, allow_zero=True) for day, value in series.items() if value != ""
    }


def latest_before(series, dates, cutoff, steps=1):
    position = bisect_left(dates, cutoff) - steps
    if position < 0:
        raise DataError(f"{cutoff}: 이전 비공백 정크 스프레드 관측 부족")
    day = dates[position]
    return day, series[day]


def target_rr(spread):
    # JS contrarian (절제JS/인내JS); trend (유연JS) has the opposite sign.
    return max(Decimal(-30), min(Decimal(30), 60 - spread * 10))


def difference_stats(differences):
    magnitudes = {month: abs(diff) for month, diff in differences.items()}
    return {
        "months_compared": len(magnitudes),
        "months_changed": sum(bool(diff) for diff in magnitudes.values()),
        "mean_abs_difference_pp": rounded(sum(magnitudes.values()) / len(magnitudes)) if magnitudes else None,
        "max_abs_difference_pp": rounded(max(magnitudes.values())) if magnitudes else None,
        "max_difference_month": max(magnitudes, key=magnitudes.get) if any(magnitudes.values()) else None,
    }


def close_times(day):
    closing = time(15, 30) if day >= date(2024, 11, 5) else time(15)
    if day.month == 12 and day.year <= 2008:
        closing = time(11)
    jst = datetime.combine(day, closing, JPY)
    return jst.isoformat(), jst.astimezone(eastern_timezone(jst)).isoformat()


def eastern_timezone(moment):
    if EASTERN is not None:
        return EASTERN
    # US Eastern DST rules within the 1997–2026 input interval, for systems
    # without an installed IANA time zone database.
    utc = moment.astimezone(timezone.utc)
    if utc.year >= 2007:
        march = date(utc.year, 3, 8)
        november = date(utc.year, 11, 1)
        spring = march + timedelta(days=(6 - march.weekday()) % 7)
        autumn = november + timedelta(days=(6 - november.weekday()) % 7)
    else:
        april = date(utc.year, 4, 1)
        october = date(utc.year, 10, 31)
        spring = april + timedelta(days=(6 - april.weekday()) % 7)
        autumn = october - timedelta(days=(october.weekday() - 6) % 7)
    start = datetime.combine(spring, time(7), timezone.utc)
    end = datetime.combine(autumn, time(6), timezone.utc)
    return timezone(timedelta(hours=-4 if start <= utc < end else -5))


def distribution(values):
    return {str(key): count for key, count in sorted(Counter(values).items())}


def month_comparison(rows):
    return {
        "months": len(rows),
        "tse_vs_nyse_days": distribution((row["date"] - row["sp500_date"]).days for row in rows),
        "months_observation_date_changed": sum(row["junk_obs_date"] != row["sp500_junk_obs_date"] for row in rows),
        "spread_difference": difference_stats({row["month"]: row["spread_delta"] for row in rows}),
    }


def prepare_months(closes, diffs, junk_blob, us_monthly_blob):
    ends = month_ends(closes)
    months = months_in_scope()
    if list(ends) != months:
        raise DataError("TSE 월말 자료의 월 개수 또는 범위 오류")
    junk = oas_series(junk_blob)
    dates = sorted(junk)
    weekdays = [day for day in dates if day.weekday() < 5]
    us = ordered_series(
        (csv_date(row["date"]), row["junk_spread"])
        for row in csv_records(us_monthly_blob, ("date", "junk_spread"))
    )
    if list(month_ends(us)) != months or len(us) != len(months):
        raise DataError("미국 확정 월말 자료의 월 개수 또는 범위 오류")

    rows = []
    peak = None
    rr_differences = ({}, {})
    for month, us_day in zip(months, us, strict=True):
        day = ends[month]
        close = closes[day]
        new_peak = peak is None or close > peak
        if new_peak:
            peak = close
        obs, spread = latest_before(junk, dates, day)
        us_obs, us_spread = latest_before(junk, dates, us_day)
        if us_spread != number(us[us_day], "미국 확정 월말 OAS", us_day, allow_zero=True):
            raise DataError(f"{month}: 미국 확정 월말 정크 스프레드 재계산 불일치")
        jst, et = close_times(day)
        rows.append({
            "month": month, "date": day, "nikkei225": close, "junk_spread": spread,
            "junk_obs_date": obs, "junk_lag_days": (day - obs).days,
            "sp500_date": us_day, "tse_vs_nyse_days": (day - us_day).days,
            "sp500_junk_obs_date": us_obs, "spread_delta": spread - us_spread,
            "drawdown_from_1997_01": close / peak - 1, "is_new_peak": new_peak,
            "cross_source_diff_pct": diffs.get(day),
            "tse_close_jst": jst, "tse_close_us_eastern": et,
        })
        for lag, differences in enumerate(rr_differences, 1):
            _, earlier_spread = latest_before(junk, weekdays, obs, lag)
            differences[month] = target_rr(earlier_spread) - target_rr(spread)

    first, last = rows[0], rows[-1]
    worst = min(rows, key=lambda row: row["drawdown_from_1997_01"])
    different_days = [row for row in rows if row["tse_vs_nyse_days"]]
    stats = {
        "months": len(rows), "first_month": first["month"], "last_month": last["month"],
        "first_tse_month_end": first["date"].isoformat(), "last_tse_month_end": last["date"].isoformat(),
        "junk_signal": {
            "months_strictly_before_tse_date": sum(row["junk_obs_date"] < row["date"] for row in rows),
            "junk_lag_days": distribution(row["junk_lag_days"] for row in rows),
            "weekend_observation_months": sum(row["junk_obs_date"].weekday() >= 5 for row in rows),
            "us_monthly_matches_recomputed": len(rows),
            "all_months_vs_us": month_comparison(rows),
            "different_month_end_dates": month_comparison(different_days),
            "december_different_month_end_dates": month_comparison(
                [row for row in different_days if row["date"].month == 12]
            ),
            "js_lag_sensitivity": {
                f"{lag}_business_day_lag": difference_stats(differences)
                for lag, differences in enumerate(rr_differences, 1)
            },
        },
        "mdd_from_1997_01": {
            "start_date": first["date"].isoformat(),
            "first_drawdown_pct": rounded(first["drawdown_from_1997_01"] * HUNDRED),
            "months_below_peak": sum(row["drawdown_from_1997_01"] < 0 for row in rows),
            "new_peak_months_including_start": sum(row["is_new_peak"] for row in rows),
            "deepest_drawdown_pct": rounded(worst["drawdown_from_1997_01"] * HUNDRED),
            "deepest_drawdown_date": worst["date"].isoformat(),
        },
    }
    return rows, stats


def make_csv(header, rows):
    out = io.StringIO(newline="")
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(header)
    writer.writerows(rows)
    return out.getvalue().encode()


def make_outputs(blobs, index_type):
    sessions = trading_sessions(blobs["tse_holidays"])
    if index_type == "total_return":
        closes = official_total_return(blobs["nikkei_tr_daily"], sessions)
        cross_stats = None
        diffs = {}
    else:
        closes, diffs, cross_stats = reconcile_price(blobs["fred_price"], blobs["yahoo_price"], sessions)
    rows, stats = prepare_months(closes, diffs, blobs[US_JUNK], blobs[US_MONTHLY])
    stats["trading_days"] = len(closes)
    stats["price_cross_check"] = cross_stats
    daily_columns = ("date", "nikkei225")
    monthly_columns = ("date", "nikkei225", "junk_spread")
    audit_columns = (
        "month", "date", "junk_obs_date", "junk_lag_days", "sp500_date", "tse_vs_nyse_days",
        "sp500_junk_obs_date", "drawdown_from_1997_01", "is_new_peak", "cross_source_diff_pct",
        "tse_close_jst", "tse_close_us_eastern", "junk_spread_tse_minus_nyse_pp",
    )

    audit_rows = [
        {**row, "drawdown_from_1997_01": format(row["drawdown_from_1997_01"], ".12f"),
         "is_new_peak": int(row["is_new_peak"]),
         "junk_spread_tse_minus_nyse_pp": row["spread_delta"],
         "cross_source_diff_pct": format(row["cross_source_diff_pct"], ".12f")
         if row["cross_source_diff_pct"] is not None else ""}
        for row in rows
    ]
    outputs = {
        "nikkei225_daily.csv": make_csv(daily_columns, sorted(closes.items())),
        "monthly.csv": make_csv(monthly_columns, ([row[key] for key in monthly_columns] for row in rows)),
        "monthly_audit.csv": make_csv(audit_columns, ([row[key] for key in audit_columns] for row in audit_rows)),
    }
    return outputs, stats


def official_total_return(blob, sessions):
    closes = positive_closes(official_tr_series(blob), "Nikkei TR")
    if set(closes) != sessions:
        raise DataError("공식 총수익 지수 일별 자료가 전체 TSE 거래일과 일치하지 않습니다")
    return closes


def probe_tr(name, url, response):
    obs = {
        "url": url, "http_status": response.status, "available_from": None, "available_to": None,
        "rows": 0, "covers_all_target_months": False,
    }
    if response.status != 200:
        if response.status == 404:
            obs["result"] = "요청한 종목·시계열 엔드포인트에 자료 없음 (HTTP 404)"
        else:
            obs["result"] = "HTTP 오류" if response.status is not None else "네트워크 오류로 기간 미확인"
        return obs
    if name == "fred_catalog":
        obs["result"] = "검색 응답은 HTML이며 공식 니케이225 TR 시계열을 확보하지 못함"
        return obs
    try:
        if name.startswith("nikkei_tr_"):
            series = official_tr_series(response.body)
        elif name == "yahoo_n225tr":
            series = yahoo_series(response.body, "^N225TR")
        elif name == "fred_n225tr":
            series = fred_series(response.body, "N225TR")
        else:
            series = ordered_series(
                (csv_date(row["Date"]), row["Close"])
                for row in csv_records(response.body, ("Date", "Close"))
            )
    except (DataError, ValueError, KeyError, TypeError, csv.Error):
        obs["result"] = "요청한 총수익 시계열을 응답에서 확인하지 못함"
        if (response.content_type or "").startswith("text/html"):
            obs["result"] = "CSV 대신 HTML 응답으로 종목 및 기간 미확인"
        return obs
    valid = [day for day, value in series.items() if value not in (None, "", ".")]
    if valid:
        available_months = {day.isoformat()[:7] for day in valid}
        obs["covers_all_target_months"] = set(months_in_scope()) <= available_months
        obs.update(available_from=valid[0].isoformat(), available_to=valid[-1].isoformat(), rows=len(valid))
    obs["result"] = (
        "대상 월 범위 포함" if obs["covers_all_target_months"] else "공개 응답의 관측 기간이 대상 범위에 미달"
    )
    return obs


def source_path(name, ext, run_id):
    return RAW / f"{name}_{run_id}.{ext}"


def download(root, run_id, sources, inputs, diagnostics):
    with ThreadPoolExecutor(max_workers=6) as pool:
        responses = dict(zip(sources, pool.map(fetch, (url for url, _ in sources.values())), strict=True))
    for name, (url, ext) in sources.items():
        response = responses[name]
        diagnostics[name] = {
            "url": url, "http_status": response.status, "content_type": response.content_type,
            "transport_error": response.error,
        }
        if response.body is not None:
            path = source_path(name, ext, run_id)
            write_new(root / path, response.body)
            inputs[path.as_posix()] = sha256(response.body)
            diagnostics[name]["snapshot"] = path.as_posix()
    return responses


def us_inputs(root):
    manifest_blob = (root / US_MANIFEST).read_bytes()
    manifest = json.loads(manifest_blob)
    if manifest["run_id"] != US_RUN:
        raise DataError("미국 확정 매니페스트 실행 ID 불일치")
    return {
        US_MANIFEST: manifest_blob,
        **{rel: checked_bytes(root, rel, manifest["outputs"][rel]["sha256"]) for rel in (US_JUNK, US_MONTHLY)},
    }


def write_new(path, blob):
    with path.open("xb") as dst:
        dst.write(blob)


def publish_manifest(path, blob):
    with TemporaryDirectory(dir=path.parent, prefix=".nikkei225-") as temp:
        temp_path = Path(temp) / path.name
        write_new(temp_path, blob)
        # prepare() has already reserved this run ID by creating its local directory.
        if path.exists():
            raise DataError(f"기존 매니페스트: {path.name}")
        temp_path.rename(path)


def prepare(root, run_id, created):
    for directory in (RAW, VERSIONS, MANIFESTS, LOCAL):
        (root / directory).mkdir(parents=True, exist_ok=True)
    local = root / LOCAL / run_id
    version = root / VERSIONS / run_id
    manifest_path = root / MANIFESTS / f"{run_id}.json"
    if version.exists() or manifest_path.exists():
        raise DataError(f"기존 실행 ID: {run_id}")
    local.mkdir()
    detail_path = local / "checks_detail.json"
    detail = {"run_id": run_id, "requests": {}}
    try:
        blobs = us_inputs(root)
        inputs = {key: sha256(blob) for key, blob in blobs.items()}
        tr_responses = download(root, run_id, TR_SOURCES, inputs, detail["requests"])
        probes = {name: probe_tr(name, url, tr_responses[name]) for name, (url, _) in TR_SOURCES.items()}
        detail["tr_probes"] = probes
        index_type = "price"
        if probes["nikkei_tr_daily"]["covers_all_target_months"]:
            index_type = "total_return"
        elif any(probe["covers_all_target_months"] for probe in probes.values()):
            raise DataError("전체 월 구간의 TR 후보 확보: 일별 종가·출처를 확인해야 확정할 수 있습니다")

        sources = {"tse_holidays": CALENDAR_SOURCE}
        if index_type == "price":
            sources.update(price_sources())
        responses = download(root, run_id, sources, inputs, detail["requests"])
        for name, response in responses.items():
            if response.status != 200:
                raise DataError(f"{name} 내려받기 실패 (HTTP {response.status})")
            blobs[name] = response.body
        if index_type == "total_return":
            blobs["nikkei_tr_daily"] = tr_responses["nikkei_tr_daily"].body

        outputs, stats = make_outputs(blobs, index_type)
        limitations = BASE_LIMITATIONS + (PRICE_LIMITATIONS if index_type == "price" else [])
        detail["checks"] = stats
        detail["limitations"] = limitations
        detail_blob = json_bytes(detail)
        output_hashes = {(VERSIONS / run_id / name).as_posix(): sha256(blob) for name, blob in outputs.items()}
        output_hashes[detail_path.relative_to(root).as_posix()] = sha256(detail_blob)
        manifest = {
            "run_id": run_id, "created_utc": created.isoformat(), "rules_version": RULES_VERSION,
            "script_sha256": sha256(Path(__file__).read_bytes()),
            "index_type": index_type, "currency": "JPY", "us_run_id": US_RUN,
            "sources": {
                "definitions": {
                    "nikkei_tr_full_history_policy": TR_FAQ, "tse_trading_days": JPX_CALENDAR,
                    "tse_trading_hours": JPX_HOURS, "tse_full_day_halt": JPX_HALT,
                    "nikkei_halt_carry_forward": NIKKEI_HALT, "ice_oas": OAS_SOURCE,
                },
                "downloads": {name: url for name, (url, _) in sources.items()},
                "primary": "FRED NIKKEI225 (Nikkei Industry Research Institute)" if index_type == "price"
                else "Nikkei Indexes official daily total return CSV",
                "cross_check": "Yahoo Finance ^N225" if index_type == "price" else None,
            },
            "tr_probes": probes, "limitations": limitations,
            "inputs": inputs, "outputs": output_hashes, "checks": stats,
        }
        manifest_blob = public_manifest_bytes(manifest)
        write_new(detail_path, detail_blob)
        with TemporaryDirectory(dir=version.parent, prefix=".staging-") as staged:
            staged_version = Path(staged) / run_id
            staged_version.mkdir()
            for name, blob in outputs.items():
                write_new(staged_version / name, blob)
            staged_version.rename(version)
        publish_manifest(manifest_path, manifest_blob)
    except (OSError, DataError, ValueError, KeyError, TypeError, csv.Error) as exc:
        detail["failure"] = str(exc)
        if not detail_path.exists():
            write_new(detail_path, json_bytes(detail))
        raise
    return manifest


def load_run(root, run_id):
    if not RUN_ID_RE.fullmatch(run_id):
        raise DataError(f"실행 ID 형식 오류: {run_id}")
    manifest = json.loads((root / MANIFESTS / f"{run_id}.json").read_bytes())
    public_manifest_bytes(manifest)
    if manifest["run_id"] != run_id or manifest["us_run_id"] != US_RUN or manifest["rules_version"] != RULES_VERSION:
        raise DataError(f"매니페스트 실행 ID, 미국 입력 또는 규칙 버전 불일치: {run_id}")
    index_type = manifest["index_type"]
    if index_type not in {"price", "total_return"}:
        raise DataError("지수 유형 오류")
    if set(manifest["tr_probes"]) != set(TR_SOURCES):
        raise DataError("매니페스트 TR 탐색 기록 목록 불일치")
    raw_sources = {"tse_holidays": CALENDAR_SOURCE}
    if index_type == "price":
        raw_sources.update(price_sources())
    raw_sources.update({
        name: source for name, source in TR_SOURCES.items()
        if manifest["tr_probes"][name]["http_status"] is not None or (index_type == "total_return" and name == "nikkei_tr_daily")
    })
    source_paths = {name: source_path(name, ext, run_id).as_posix() for name, (_, ext) in raw_sources.items()}
    required_inputs = set(source_paths.values()) | {US_MANIFEST, US_JUNK, US_MONTHLY}
    output_paths = {(VERSIONS / run_id / name).as_posix() for name in OUTPUT_NAMES}
    output_paths.add((LOCAL / run_id / "checks_detail.json").as_posix())
    if manifest["inputs"].keys() != required_inputs or manifest["outputs"].keys() != output_paths:
        raise DataError(f"매니페스트 입력·출력 목록 불일치: {run_id}")
    blobs = us_inputs(root)
    for rel, expected in manifest["inputs"].items():
        if rel in blobs:
            if sha256(blobs[rel]) != expected:
                raise DataError(f"미국 입력 SHA-256 불일치: {rel}")
        else:
            blobs[rel] = checked_bytes(root, rel, expected)
    for rel, expected in manifest["outputs"].items():
        checked_bytes(root, rel, expected)
    return manifest, {**blobs, **{name: blobs[path] for name, path in source_paths.items()}}


def rebuild(root, run_id):
    manifest, blobs = load_run(root, run_id)
    outputs, stats = make_outputs(blobs, manifest["index_type"])
    for name, blob in outputs.items():
        path = (VERSIONS / run_id / name).as_posix()
        if sha256(blob) != manifest["outputs"][path]:
            raise DataError(f"재생성 SHA-256 불일치: {path}")
    if stats != manifest["checks"]:
        raise DataError("재계산 정합성 통계 불일치")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--rebuild", metavar="RUN_ID", help="원본에서 가공 파일을 다시 계산하여 해시 검증")
    mode.add_argument("--verify", action="store_true", help="모든 확정 실행의 저장된 입력과 출력 해시 검증")
    args = parser.parse_args(argv)
    try:
        if args.rebuild:
            rebuild(ROOT, args.rebuild)
            print(f"{args.rebuild}: 가공 CSV 3개 재생성 SHA-256 일치")
        elif args.verify:
            manifests = sorted((ROOT / MANIFESTS).glob("*.json"))
            if not manifests:
                raise DataError("확정 니케이225 매니페스트가 없습니다")
            for path in manifests:
                load_run(ROOT, path.stem)
                print(f"{path.stem}: 저장된 입력·출력 SHA-256 일치")
            print(f"니케이225 확정 실행 {len(manifests)}건 검증")
        else:
            now = datetime.now(timezone.utc).replace(microsecond=0)
            run_id = now.strftime("%Y%m%dT%H%M%SZ")
            manifest = prepare(ROOT, run_id, now)
            summary = manifest["checks"]
            print(f"{run_id}: 니케이225 {manifest['index_type']}, {summary['months']}개월, {summary['trading_days']}거래일")
            print(f"주 출처: {manifest['sources']['primary']}")
            if manifest["index_type"] == "price":
                print(f"교차검증: {manifest['sources']['cross_check']}")
                print(PRICE_LIMITATIONS[0])
            print(f"정크 스프레드 시차(일): {summary['junk_signal']['junk_lag_days']}")
            print(f"매니페스트: {MANIFESTS / (run_id + '.json')}")
    except (DataError, OSError, ValueError, KeyError, TypeError, csv.Error) as exc:
        print(f"니케이225 준비·검증 실패: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
