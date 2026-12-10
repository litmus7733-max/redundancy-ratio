#!/usr/bin/env python3
"""황금(XAU/USD)의 1997-01~2026-10 입력을 확정하고 검증한다."""

from __future__ import annotations

import argparse
from bisect import bisect_left
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
import csv
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, DecimalException
import json
from pathlib import Path
import re
from statistics import correlation, median
import sys
from tempfile import TemporaryDirectory
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen

if __package__:
    from . import prepare_nikkei225_data as common
else:
    import prepare_nikkei225_data as common

DataError = common.DataError
ROOT = Path(__file__).resolve().parents[1]
RAW = Path("data/raw/gold")
VERSIONS = Path("data/processed/gold/versions")
MANIFESTS = Path("data/manifests/gold")
LOCAL = Path("data/local/gold")
RULES_VERSION = 1
US_MANIFEST_SHA256 = "28845f72e9895bbf574ad557b2cf7381a7dcaf896705c8ef17f0192536b7c382"
US_DAILY = f"data/processed/versions/{common.US_RUN}/sp500tr.csv"
US_INPUTS = (common.US_MANIFEST, common.US_JUNK, US_DAILY)
OUTPUT_NAMES = ("gold_daily.csv", "monthly.csv", "monthly_audit.csv")
INPUT_ERRORS = (DataError, OSError, ValueError, KeyError, TypeError, IndexError, OverflowError,
                DecimalException, csv.Error)

FIRST_DAY, LAST_DAY = date(1997, 1, 1), date(2026, 10, 31)
FIRST_SESSION, LAST_SESSION = date(1997, 1, 2), date(2026, 10, 30)
SPOT_SWITCH = date(1999, 12, 21)
SEAM_DATES = tuple(date(1999, 12, day) for day in range(21, 32)
                   if date(1999, 12, day).weekday() < 5)
MONTHS = tuple(f"{year:04d}-{month:02d}" for year in range(FIRST_DAY.year, LAST_DAY.year + 1)
               for month in range(1, 13) if (year, month) <= (LAST_DAY.year, LAST_DAY.month))
GC_FIRST_MONTH = "2000-08"
GC_FIRST_MONTH_DAY = date.fromisoformat(GC_FIRST_MONTH + "-01")
GLD_FIRST_MONTH = "2004-11"
EPISODES = {
    "trough_1999_2001": (1999, 2001),
    "bull_2000_2011": (2000, 2011),
    "correction_2011_2015": (2011, 2015),
    "surge_2020_2026": (2020, 2026),
}
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
YAHOO_QUERY = urlencode({
    "period1": int(datetime.combine(FIRST_DAY, datetime.min.time(), timezone.utc).timestamp()),
    "period2": int(datetime.combine(LAST_DAY + timedelta(days=1), datetime.min.time(), timezone.utc).timestamp()),
    "interval": "1d",
})
CNBC_SYMBOLS = {"cnbc_xau": "XAU=", "cnbc_xau_prefix": "XAU=X", "cnbc_gc": "@GC.1"}
CNBC_BARS = "https://ts-api.cnbc.com/harmony/app/bars"
CNBC_START = f"{FIRST_DAY:%Y%m%d}000000"
CNBC_END = f"{LAST_DAY + timedelta(days=1):%Y%m%d}000000"
CNBC_HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Origin": "https://www.cnbc.com",
    "Referer": "https://www.cnbc.com/",
}
SOURCES = {
    **{name: (f"{CNBC_BARS}/{symbol.replace('=', '%3D')}/1D/{CNBC_START}/{CNBC_END}/adjusted/EST5EDT.json",
              "json") for name, symbol in CNBC_SYMBOLS.items()},
    "yahoo_gc": (f"https://query1.finance.yahoo.com/v8/finance/chart/GC%3DF?{YAHOO_QUERY}", "json"),
    "datahub": ("https://datahub.io/core/gold-prices/r/monthly.csv", "csv"),
    "yahoo_gld": (f"https://query1.finance.yahoo.com/v8/finance/chart/GLD?{YAHOO_QUERY}", "json"),
    "stooq": ("https://stooq.com/q/d/l/?s=xauusd&i=d", "html"),
}
REQUIRED_SOURCES = tuple(name for name in SOURCES if name != "stooq")
STOOQ_MARKERS = (b"/__verify", b"SHA-256")
STOOQ_CHALLENGE = "anti_bot_js_pow_challenge"
SOURCE_ROLES = {"cnbc_xau": "primary_source", "cnbc_xau_prefix": "historical_prefix",
                "stooq": "probe_response"}
METADATA = {
    "asset": "GOLD",
    "index_name": "International Gold Spot Price",
    "index_basis": "price",
    "symbol": "XAU/USD",
    "currency": "USD",
    "unit": "USD/oz",
    "market": "OTC",
    "dividends_included": False,
    "interest_included": False,
    "primary_source": "CNBC/Refinitiv XAU= (1999-12-21 이후), XAU=X (1999-12-21 이전)",
    "first_month": MONTHS[0],
    "last_month": MONTHS[-1],
    "rebalancing_calendar": "CNBC/Refinitiv 현물의 각 월 마지막 월~금 관측일 D_t",
    "sp500_alignment": "prior_nyse_close",
    "junk_alignment": "latest_before",
    "limitations": [
        "CNBC 일봉의 EST5EDT 공급자 날짜를 따른다. 토·일 관측은 제외한다. "
        "NYSE 비개장 평일은 휴일 비교 기준일 뿐 현물 휴장일을 뜻하지 않는다.",
        "현물 관측 시각이 같은 날짜 NYSE 16:00 ET 마감 이후인지 확인할 수 없어 "
        "리밸런싱일보다 앞선 마지막 NYSE 종가를 쓴다.",
        "ICE OAS는 리밸런싱일보다 앞선 최신 비공백 관측값을 쓰며 리밸런싱 전에 공개됐다고 가정한다.",
        "CNBC @GC.1과 Yahoo GC=F는 COMEX 금 선물로 현물과 마감 시각, 베이시스 및 롤 시점이 다를 수 있다. "
        "DataHub World Bank/LBMA 월평균은 현물 종가의 월 산술평균과 비교한다. "
        "Yahoo GLD는 비용을 반영하는 금 ETF로 월말 가격수익률만 비교한다.",
        "선물 일별 종가는 같은 날짜끼리, 월말 종가는 각 출처의 해당 월 마지막 비공백 종가끼리 대조한다.",
        "일별 극단 움직임은 같은 두 관측일의 선물 수익률로 대조한다. 선물이 없는 구간의 "
        "월평균 대조는 일별 움직임을 독립 확인하지 못한다.",
        "역사 구간 최대낙폭은 일별 종가, 기간 수익률은 구간 첫 종가 대비 마지막 종가로 계산한다. "
        "절댓값 100% 이상의 통계와 구간 수익률은 정수 퍼센트로 표시한다.",
    ],
}


class ProbeRedirectHandler(HTTPRedirectHandler):
    """Stooq's initial response is the only requested resource."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def fetch(name):
    url, _ = SOURCES[name]
    headers = CNBC_HEADERS if name in CNBC_SYMBOLS else {"User-Agent": "RR historical data verification/1.0"}
    request = Request(url, headers=headers)
    open_url = build_opener(ProbeRedirectHandler()).open if name == "stooq" else urlopen
    try:
        with open_url(request, timeout=30) as reply:
            return common.Response(reply.status, reply.read(), reply.headers.get("Content-Type"))
    except HTTPError as exc:
        with exc:
            return common.Response(exc.code, exc.read(), exc.headers.get("Content-Type"))
    except OSError as exc:
        cause = exc.reason if isinstance(exc, URLError) else exc
        return common.Response(None, None, error=f"{type(cause).__name__}: {cause}")


def source_status(name, status, body):
    evidence = []
    if status is None:
        reason = "transport_error"
    elif name == "stooq" and all(marker in body for marker in STOOQ_MARKERS):
        reason = STOOQ_CHALLENGE
        evidence = [marker.decode() for marker in STOOQ_MARKERS]
    elif status in (401, 403, 429):
        reason = "access_restricted"
    elif status != 200:
        reason = "http_error"
    else:
        reason = SOURCE_ROLES.get(name, "validation_source")
    return {"url": SOURCES[name][0], "http_status": status, "reason": reason, "evidence": evidence}


def cnbc_prices(blob, symbol):
    payload = json.loads(blob)
    request = payload["requestDetails"]
    if request["symbol"] != symbol:
        raise DataError("CNBC 종목 불일치")
    rows = []
    weekend_bars = 0
    for bar in payload["barData"]["priceBars"]:
        stamp = bar["tradeTime"]
        if not isinstance(stamp, str) or not re.fullmatch(r"[0-9]{8}000000", stamp):
            raise DataError(f"CNBC {symbol} 일봉 시각 형식 오류")
        day = common.csv_date(f"{stamp[:4]}-{stamp[4:6]}-{stamp[6:8]}")
        if FIRST_DAY <= day <= LAST_DAY:
            rows.append((day, common.number(bar["close"], symbol, day)))
            weekend_bars += day.weekday() >= 5
    in_range = common.ordered_series(rows)
    return {day: close for day, close in in_range.items() if day.weekday() < 5}, weekend_bars


def merge_spot(primary, history):
    prefix = {day: close for day, close in history.items() if day < SPOT_SWITCH}
    if (min(prefix, default=None) != FIRST_SESSION or max(prefix, default=None) != SPOT_SWITCH - timedelta(days=1)
            or min(primary, default=None) != SPOT_SWITCH or max(primary, default=None) != LAST_SESSION):
        raise DataError("CNBC 현물 병합 구간 시작·종료 불일치")
    if any(day not in primary or day not in history or primary[day] != history[day] for day in SEAM_DATES):
        raise DataError("CNBC 현물 병합 경계 종가 불일치 또는 누락")
    overlap = [day for day in primary if day in history]
    matches = sum(primary[day] == history[day] for day in overlap)
    return {**prefix, **primary}, {
        "switch_date": str(SPOT_SWITCH),
        "prefix_observations": len(prefix),
        "primary_observations": len(primary),
        "seam": {"first_date": str(SEAM_DATES[0]), "last_date": str(SEAM_DATES[-1]),
                 "exact_match_count": len(SEAM_DATES)},
        "overlap": {
            **relative_stats((primary[day], history[day]) for day in overlap),
            "first_date": str(overlap[0]), "last_date": str(overlap[-1]),
            "exact_match_count": matches, "different_close_count": len(overlap) - matches,
        },
    }


def yahoo_prices(blob, symbol, instrument):
    chart = json.loads(blob)["chart"]
    if chart["error"] is not None or len(chart["result"]) != 1:
        raise DataError(f"Yahoo {symbol} 차트 응답 오류")
    entry = chart["result"][0]
    fields = ("symbol", "currency", "exchangeTimezoneName", "instrumentType")
    if tuple(entry["meta"][field] for field in fields) != (symbol, "USD", "America/New_York", instrument):
        raise DataError(f"Yahoo {symbol} 종목·통화·시간대 불일치")
    rows = []
    for stamp, close in zip(entry["timestamp"], entry["indicators"]["quote"][0]["close"], strict=True):
        if type(stamp) is not int or (close is not None and type(close) not in (float, int)):
            raise DataError(f"Yahoo {symbol} 시각 또는 종가 형식 오류")
        moment = datetime.fromtimestamp(stamp, timezone.utc)
        day = moment.astimezone(common.eastern_timezone(moment)).date()
        if not FIRST_DAY <= day <= LAST_DAY:
            raise DataError(f"Yahoo {symbol} 관측 날짜 범위 오류")
        rows.append((day, None if close is None else common.number(close, symbol, day)))
    series = common.ordered_series(rows)
    return {day: value for day, value in series.items() if value is not None}


def datahub_averages(blob):
    rows = []
    for row in common.csv_records(blob, ("Date", "Price")):
        day = common.csv_date(row["Date"] + "-01")
        if FIRST_DAY <= day <= LAST_DAY:
            rows.append((day, common.number(row["Price"], "DataHub", day)))
    series = common.ordered_series(rows)
    averages = {day.isoformat()[:7]: value for day, value in series.items()}
    if tuple(averages) != MONTHS:
        raise DataError("DataHub 월평균 범위 또는 연속성 불일치")
    return averages


def month_ends(prices, first_month):
    ends = {day.isoformat()[:7]: day for day in prices}
    if tuple(ends) != tuple(month for month in MONTHS if month >= first_month):
        raise DataError(f"{first_month} 시작 월별 자료 누락 또는 범위 불일치")
    return ends


def public_pct(value):
    rounded = round(value, 6)
    return round(rounded) if abs(rounded) >= 100 else float(rounded)


def relative_stats(pairs):
    diffs = sorted(abs(actual / reference - 1) * 100 for actual, reference in pairs)
    if not diffs:
        raise DataError("교차 대조에 겹치는 관측값이 없음")
    return {
        "count": len(diffs),
        "median_abs_diff_pct": public_pct(median(diffs)),
        "p95_abs_diff_pct": public_pct(diffs[(95 * len(diffs) + 99) // 100 - 1]),
        "max_abs_diff_pct": public_pct(diffs[-1]),
    }


def return_pct(start, end):
    return (end / start - 1) * 100


def monthly_correlation(spot_ends, reference_ends, prices, reference):
    months = tuple(reference_ends)
    spot = [prices[spot_ends[month]] for month in months]
    other = list(reference[day] for day in reference_ends.values())
    spot_returns = [float(return_pct(a, b)) for a, b in zip(spot, spot[1:])]
    other_returns = [float(return_pct(a, b)) for a, b in zip(other, other[1:])]
    return {
        "monthly_return_count": len(spot_returns),
        "monthly_return_correlation_pct": public_pct(correlation(spot_returns, other_returns) * 100),
    }


def episode_metrics(prices, years):
    window = [(day, price) for day, price in prices.items() if years[0] <= day.year <= years[1]]
    first_day, first_price = window[0]
    last_day, last_price = window[-1]
    peak_day, peak = first_day, first_price
    worst_peak = trough = first_day
    drawdown = 0
    for day, close in window[1:]:
        if close > peak:
            peak_day, peak = day, close
        change = return_pct(peak, close)
        if change < drawdown:
            worst_peak, trough, drawdown = peak_day, day, change
    return {
        "first_date": str(first_day), "last_date": str(last_day),
        "peak_date": str(worst_peak), "trough_date": str(trough),
        "drawdown_pct": public_pct(drawdown), "period_return_pct": round(return_pct(first_price, last_price)),
    }


def futures_checks(prices, months, futures, futures_ends, before=LAST_DAY + timedelta(days=1)):
    ends = {month: day for month, day in futures_ends.items() if month < before.isoformat()[:7]}
    return (
        relative_stats((price, futures[day]) for day, price in prices.items() if day < before and day in futures),
        {
            **relative_stats((prices[months[month]], futures[day]) for month, day in ends.items()),
            "same_date_count": sum(months[month] == day for month, day in ends.items()),
            **monthly_correlation(months, ends, prices, futures),
        },
    )


def cross_checks(prices, months, gc, cnbc_gc, gld, averages):
    gc_daily, gc_ends = futures_checks(prices, months, gc, month_ends(gc, GC_FIRST_MONTH))
    cnbc_ends = month_ends(cnbc_gc, MONTHS[0])
    cnbc_daily, cnbc_monthly = futures_checks(prices, months, cnbc_gc, cnbc_ends)
    cnbc_pre_daily, cnbc_pre_monthly = futures_checks(prices, months, cnbc_gc, cnbc_ends, GC_FIRST_MONTH_DAY)
    gld_ends = month_ends(gld, GLD_FIRST_MONTH)
    monthly_prices = defaultdict(list)
    for day, price in prices.items():
        monthly_prices[day.isoformat()[:7]].append(price)
    average_pairs = {month: (sum(values) / len(values), averages[month])
                     for month, values in monthly_prices.items()}
    return {
        "gc_daily": gc_daily,
        "gc_month_ends": gc_ends,
        "cnbc_gc_daily": cnbc_daily,
        "cnbc_gc_month_ends": cnbc_monthly,
        "cnbc_gc_pre_yahoo_daily": cnbc_pre_daily,
        "cnbc_gc_pre_yahoo_month_ends": cnbc_pre_monthly,
        "datahub_monthly_means": relative_stats(average_pairs.values()),
        "datahub_pre_gc_monthly_means": relative_stats(
            pair for month, pair in average_pairs.items() if month < GC_FIRST_MONTH
        ),
        "gld_month_ends": {"count": len(gld_ends), **monthly_correlation(months, gld_ends, prices, gld)},
    }


def extreme_moves(prices, gc, cnbc_gc, averages):
    moves = []
    for before, day in zip(prices, tuple(prices)[1:]):
        change = return_pct(prices[before], prices[day])
        if abs(change) <= 10:
            continue
        move = {"previous_date": str(before), "date": str(day), "spot_return_pct": public_pct(change),
                "datahub_monthly_average_return_pct": None}
        for key, futures in (("gc_return_pct", gc), ("cnbc_gc_return_pct", cnbc_gc)):
            move[key] = public_pct(return_pct(futures[before], futures[day])) if before in futures and day in futures else None
        if move["gc_return_pct"] is None and move["cnbc_gc_return_pct"] is None:
            month_start = day.replace(day=1)
            previous_month = (month_start - timedelta(days=1)).isoformat()[:7]
            if previous_month in averages:
                move["datahub_monthly_average_return_pct"] = public_pct(
                    return_pct(averages[previous_month], averages[day.isoformat()[:7]])
                )
        moves.append(move)
    return moves


def calendar_checks(prices, months, nyse):
    counts = Counter(day.weekday() for day in prices)
    all_days = (FIRST_DAY + timedelta(days=offset) for offset in range((LAST_DAY - FIRST_DAY).days + 1))
    weekdays = {day for day in all_days if day.weekday() < 5}
    nyse_holidays = weekdays - nyse.keys()
    month_end_dates = tuple(months.values())
    return {
        "weekday_observations": {name: counts[index] for index, name in enumerate(WEEKDAYS)},
        "weekend_observations": counts[5] + counts[6],
        "weekend_month_ends": sum(day.weekday() >= 5 for day in month_end_dates),
        "calendar_month_end_observations": sum(
            (day + timedelta(days=1)).month != day.month for day in month_end_dates
        ),
        "weekdays_without_observations": len(weekdays - prices.keys()),
        "nyse_closed_weekdays_with_observations": len(nyse_holidays & prices.keys()),
        "nyse_closed_weekdays_without_observations": len(nyse_holidays - prices.keys()),
        "nyse_open_weekdays_without_observations": len((weekdays & nyse.keys()) - prices.keys()),
    }


def make_outputs(blobs):
    cnbc = {name: cnbc_prices(blobs[name], symbol) for name, symbol in CNBC_SYMBOLS.items()}
    prices, merge_checks = merge_spot(cnbc["cnbc_xau"][0], cnbc["cnbc_xau_prefix"][0])
    months = month_ends(prices, MONTHS[0])
    gc = yahoo_prices(blobs["yahoo_gc"], "GC=F", "FUTURE")
    cnbc_gc = cnbc["cnbc_gc"][0]
    gld = yahoo_prices(blobs["yahoo_gld"], "GLD", "ETF")
    averages = datahub_averages(blobs["datahub"])
    junk = common.oas_series(blobs[common.US_JUNK])
    nyse = common.ordered_series(
        (common.csv_date(row["date"]), common.number(row["sp500tr"], "SP500TR", row["date"]))
        for row in common.csv_records(blobs[US_DAILY], ("date", "sp500tr"))
    )
    junk_dates, nyse_dates = tuple(junk), tuple(nyse)
    if not junk_dates or junk_dates[-1] < months[MONTHS[-1]] or nyse_dates[-1] < months[MONTHS[-1]]:
        raise DataError("미국 확정 신호 자료의 대상 기간 끝 자료 부족")
    monthly, audit = [], []
    for day in months.values():
        junk_day, spread = common.latest_before(junk, junk_dates, day)
        index = bisect_left(nyse_dates, day) - 1
        if index < 0:
            raise DataError(f"{day}: 이전 NYSE 종가 부족")
        nyse_day = nyse_dates[index]
        row = (day, prices[day], spread)
        monthly.append(row)
        audit.append((*row, junk_day, (day - junk_day).days, nyse_day, (day - nyse_day).days))
    junk_prior = sum(row[3] < row[0] for row in audit)
    nyse_prior = sum(row[5] < row[0] for row in audit)
    if junk_prior != len(MONTHS) or nyse_prior != len(MONTHS):
        raise DataError("GOLD 신호 관측일이 리밸런싱일보다 앞서지 않음")

    stats = cross_checks(prices, months, gc, cnbc_gc, gld, averages)
    moves = extreme_moves(prices, gc, cnbc_gc, averages)
    checks = {
        "trading_days": len(prices), "months": len(monthly), "missing_months": 0,
        "nonfinite_closes": 0, "negative_closes": 0, "zero_closes": 0,
        "first_session": str(next(iter(prices))), "last_session": str(next(reversed(prices))),
        "first_month_end": str(monthly[0][0]), "last_month_end": str(monthly[-1][0]),
        "junk_observed_strictly_prior_months": junk_prior,
        "sp500_observed_strictly_prior_months": nyse_prior,
        "calendar": calendar_checks(prices, months, nyse),
        "excluded_weekend_bars": {name: weekend_bars for name, (_, weekend_bars) in cnbc.items()},
        "spot_merge": merge_checks,
        "cross_verification": stats,
        "extreme_daily_moves_over_10pct": len(moves),
        "extreme_moves": moves,
        "historical_drawdowns": {name: episode_metrics(prices, years) for name, years in EPISODES.items()},
    }
    columns = ("date", "gold", "junk_spread")
    return {
        "gold_daily.csv": common.make_csv(("date", "gold"), prices.items()),
        "monthly.csv": common.make_csv(columns, monthly),
        "monthly_audit.csv": common.make_csv(
            (*columns, "junk_observed_date", "junk_days_before", "sp500_observed_date", "sp500_days_before"), audit
        ),
    }, checks


def raw_path(name, run_id):
    return (RAW / f"{name}_{run_id}.{SOURCES[name][1]}").as_posix()


def output_paths(run_id):
    return {name: (VERSIONS / run_id / name).as_posix() for name in OUTPUT_NAMES}


def require_fields(record, fields):
    if not isinstance(record, dict) or record.keys() != set(fields):
        raise DataError("공개 매니페스트 허용 필드 불일치")


def validate_statistics(record, count_fields, pct_fields):
    require_fields(record, (*count_fields, *pct_fields))
    if any(type(record[key]) is not int or record[key] < 0 for key in count_fields):
        raise DataError("공개 매니페스트 건수 오류")
    if any(type(record[key]) not in (int, float) for key in pct_fields):
        raise DataError("공개 매니페스트 비율 오류")


def validate_checks(checks):
    dates = ("first_session", "last_session", "first_month_end", "last_month_end")
    prior = ("junk_observed_strictly_prior_months", "sp500_observed_strictly_prior_months")
    zeros = ("missing_months", "nonfinite_closes", "negative_closes", "zero_closes")
    require_fields(checks, (
        *dates, *prior, *zeros, "trading_days", "months", "calendar", "cross_verification",
        "excluded_weekend_bars", "spot_merge", "extreme_daily_moves_over_10pct", "extreme_moves",
        "historical_drawdowns",
    ))
    if any(type(checks[key]) is not int or checks[key] != expected
           for keys, expected in ((zeros, 0), ((*prior, "months"), len(MONTHS))) for key in keys):
        raise DataError("공개 매니페스트 월별 신호·자료 범위 건수 불일치")
    start, end, first_end, last_end = (common.csv_date(checks[key]) for key in dates)
    if not FIRST_SESSION == start <= first_end < last_end == end == LAST_SESSION or (
        (first_end.isoformat()[:7], last_end.isoformat()[:7]) != (MONTHS[0], MONTHS[-1])
    ):
        raise DataError("공개 매니페스트 관측 날짜 범위 불일치")

    calendar = checks["calendar"]
    calendar_counts = ("weekend_observations", "weekend_month_ends", "calendar_month_end_observations",
                       "weekdays_without_observations", "nyse_closed_weekdays_with_observations",
                       "nyse_closed_weekdays_without_observations", "nyse_open_weekdays_without_observations")
    require_fields(calendar, (*calendar_counts, "weekday_observations"))
    validate_statistics({key: calendar[key] for key in calendar_counts}, calendar_counts, ())
    validate_statistics(calendar["weekday_observations"], WEEKDAYS, ())
    if (type(checks["trading_days"]) is not int or checks["trading_days"] < len(MONTHS)
            or checks["trading_days"] != sum(calendar["weekday_observations"].values())
            or any(calendar[key] for key in ("weekend_observations", "weekend_month_ends"))
            or any(calendar["weekday_observations"][key] for key in ("sat", "sun"))
            or first_end.weekday() >= 5):
        raise DataError("공개 매니페스트 일별 관측수 불일치")
    validate_statistics(checks["excluded_weekend_bars"], CNBC_SYMBOLS, ())

    diffs = ("median_abs_diff_pct", "p95_abs_diff_pct", "max_abs_diff_pct")
    merge = checks["spot_merge"]
    require_fields(merge, ("switch_date", "prefix_observations", "primary_observations", "seam", "overlap"))
    counts = ("prefix_observations", "primary_observations")
    validate_statistics({key: merge[key] for key in counts}, counts, ())
    expected_seam = {"first_date": str(SEAM_DATES[0]), "last_date": str(SEAM_DATES[-1]),
                     "exact_match_count": len(SEAM_DATES)}
    overlap = merge["overlap"]
    require_fields(overlap, (*diffs, "count", "first_date", "last_date", "exact_match_count", "different_close_count"))
    overlap_counts = ("count", "exact_match_count", "different_close_count")
    require_fields(merge["seam"], expected_seam)
    validate_statistics({key: overlap[key] for key in (*overlap_counts, *diffs)}, overlap_counts, diffs)
    if (merge["switch_date"] != str(SPOT_SWITCH) or sum(merge[key] for key in counts) != checks["trading_days"]
            or type(merge["seam"]["exact_match_count"]) is not int or merge["seam"] != expected_seam
            or not SPOT_SWITCH == common.csv_date(overlap["first_date"])
                       <= SEAM_DATES[-1] <= common.csv_date(overlap["last_date"]) <= end
            or not len(SEAM_DATES) <= overlap["exact_match_count"] <= overlap["count"] <= merge["primary_observations"]
            or overlap["count"] != overlap["exact_match_count"] + overlap["different_close_count"]):
        raise DataError("공개 매니페스트 현물 병합 통계 불일치")

    stats = checks["cross_verification"]
    daily_keys = ("gc_daily", "cnbc_gc_daily", "cnbc_gc_pre_yahoo_daily",
                  "datahub_monthly_means", "datahub_pre_gc_monthly_means")
    monthly_keys = ("gc_month_ends", "cnbc_gc_month_ends", "cnbc_gc_pre_yahoo_month_ends")
    require_fields(stats, (*daily_keys, *monthly_keys, "gld_month_ends"))
    corr = "monthly_return_correlation_pct"
    for key in daily_keys:
        validate_statistics(stats[key], ("count",), diffs)
    for key in monthly_keys:
        validate_statistics(stats[key], ("count", "same_date_count", "monthly_return_count"), (*diffs, corr))
    validate_statistics(stats["gld_month_ends"], ("count", "monthly_return_count"), (corr,))
    pre_yahoo_months = MONTHS.index(GC_FIRST_MONTH)
    month_counts = {
        "gc_month_ends": len(MONTHS) - pre_yahoo_months,
        "cnbc_gc_month_ends": len(MONTHS), "cnbc_gc_pre_yahoo_month_ends": pre_yahoo_months,
        "datahub_monthly_means": len(MONTHS), "datahub_pre_gc_monthly_means": pre_yahoo_months,
        "gld_month_ends": len(MONTHS) - MONTHS.index(GLD_FIRST_MONTH),
    }
    if (any(stats[key]["count"] != count for key, count in month_counts.items())
            or any(stats[key]["monthly_return_count"] != month_counts[key] - 1
                   for key in (*monthly_keys, "gld_month_ends"))):
        raise DataError("공개 매니페스트 월별 대조 범위 불일치")

    moves = checks["extreme_moves"]
    if not isinstance(moves, list) or type(checks["extreme_daily_moves_over_10pct"]) is not int or (
        len(moves) != checks["extreme_daily_moves_over_10pct"]
    ):
        raise DataError("공개 매니페스트 극단 움직임 건수 불일치")
    returns = ("spot_return_pct", "gc_return_pct", "cnbc_gc_return_pct", "datahub_monthly_average_return_pct")
    for move in moves:
        require_fields(move, ("previous_date", "date", *returns))
        if not start <= common.csv_date(move["previous_date"]) < common.csv_date(move["date"]) <= end:
            raise DataError("공개 매니페스트 극단 움직임 날짜 불일치")
        for key in returns:
            if type(move[key]) not in (int, float) and (key == "spot_return_pct" or move[key] is not None):
                raise DataError("공개 매니페스트 극단 움직임 수익률 오류")

    episodes = checks["historical_drawdowns"]
    require_fields(episodes, EPISODES)
    for key, (start_year, end_year) in EPISODES.items():
        episode = episodes[key]
        episode_dates = ("first_date", "peak_date", "trough_date", "last_date")
        require_fields(episode, (*episode_dates, "drawdown_pct", "period_return_pct"))
        first, peak, trough, last = (common.csv_date(episode[field]) for field in episode_dates)
        if not (first.year == start_year and last.year == end_year and first <= peak <= trough <= last
                and type(episode["drawdown_pct"]) in (int, float) and -100 <= episode["drawdown_pct"] <= 0
                and type(episode["period_return_pct"]) is int):
            raise DataError("공개 매니페스트 역사 구간 통계 오류")


def check_sources(attempts):
    for name in REQUIRED_SOURCES:
        if attempts[name]["http_status"] != 200 or attempts[name]["reason"] != SOURCE_ROLES.get(name, "validation_source"):
            raise DataError(f"GOLD 필수 출처 미확보: {name}")


def public_manifest_bytes(manifest):
    require_fields(manifest, {
        "run_id", "created_utc", "rules_version", "script_sha256", "us_run_id",
        "metadata", "sources", "inputs", "outputs", "checks",
    })
    run_id = manifest["run_id"]
    if not isinstance(run_id, str) or not common.RUN_ID_RE.fullmatch(run_id):
        raise DataError("공개 매니페스트 실행 ID 형식 오류")
    stamp = datetime.strptime(run_id, "%Y%m%dT%H%M%SZ").strftime("%Y-%m-%dT%H:%M:%SZ")
    if (manifest["created_utc"] != stamp or manifest["us_run_id"] != common.US_RUN
            or type(manifest["rules_version"]) is not int or manifest["rules_version"] != RULES_VERSION
            or common.json_bytes(manifest["metadata"]) != common.json_bytes(METADATA)):
        raise DataError("공개 매니페스트 메타데이터 오류")

    sources = manifest["sources"]
    require_fields(sources, SOURCES)
    paths = set(US_INPUTS)
    for name, (url, _) in SOURCES.items():
        attempt = sources[name]
        require_fields(attempt, {"url", "http_status", "reason", "evidence"})
        status = attempt["http_status"]
        evidence = attempt["evidence"]
        if (attempt["url"] != url
                or (status is not None and (type(status) is not int or not 100 <= status <= 599))
                or attempt != source_status(name, status, " ".join(evidence).encode())):
            raise DataError("공개 매니페스트 출처 상태 오류")
        if status is not None:
            paths.add(raw_path(name, run_id))
    check_sources(sources)
    require_fields(manifest["inputs"], paths)
    require_fields(manifest["outputs"], output_paths(run_id).values())
    hashes = (manifest["script_sha256"], *manifest["inputs"].values(), *manifest["outputs"].values())
    if any(not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value) for value in hashes):
        raise DataError("공개 매니페스트 SHA-256 형식 오류")
    if manifest["inputs"][common.US_MANIFEST] != US_MANIFEST_SHA256:
        raise DataError("공개 매니페스트 미국 확정본 SHA-256 불일치")
    validate_checks(manifest["checks"])
    return common.public_manifest_bytes(manifest)


def verified_us_inputs(root):
    blob = common.checked_bytes(root, common.US_MANIFEST, US_MANIFEST_SHA256)
    manifest = json.loads(blob)
    if manifest["run_id"] != common.US_RUN:
        raise DataError("미국 확정 입력 실행 ID 불일치")
    return {
        common.US_MANIFEST: blob,
        **{rel: common.checked_bytes(root, rel, manifest["outputs"][rel]["sha256"])
           for rel in (common.US_JUNK, US_DAILY)},
    }


def collect(attempts, detail):
    with ThreadPoolExecutor(max_workers=len(SOURCES)) as pool:
        responses = pool.map(fetch, SOURCES)
        blobs = {}
        for name, response in zip(SOURCES, responses, strict=True):
            attempt = source_status(name, response.status, response.body)
            attempts[name] = attempt
            detail[name] = {**attempt, "content_type": response.content_type, "transport_error": response.error}
            if response.body is not None:
                blobs[name] = response.body
    return blobs


def prepare(root, run_id, created):
    if not common.RUN_ID_RE.fullmatch(run_id):
        raise DataError("실행 ID 형식 오류")
    for directory in (RAW, VERSIONS, MANIFESTS, LOCAL):
        (root / directory).mkdir(parents=True, exist_ok=True)
    local = root / LOCAL / run_id
    version = root / VERSIONS / run_id
    manifest_path = root / MANIFESTS / f"{run_id}.json"
    if version.exists() or manifest_path.exists():
        raise DataError("이미 존재하는 GOLD 실행 ID")
    local.mkdir()
    requests, attempts = {}, {}
    snapshots = {}
    try:
        blobs = verified_us_inputs(root)
        inputs = {rel: common.sha256(blob) for rel, blob in blobs.items()}
        snapshots = collect(attempts, requests)
        check_sources(attempts)
        outputs, checks = make_outputs({**blobs, **snapshots})
        inputs.update({raw_path(name, run_id): common.sha256(blob) for name, blob in snapshots.items()})
        paths = output_paths(run_id)
        manifest = {
            "run_id": run_id, "created_utc": created.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "rules_version": RULES_VERSION, "us_run_id": common.US_RUN,
            "script_sha256": common.sha256(Path(__file__).read_bytes()),
            "metadata": METADATA, "sources": attempts, "inputs": inputs,
            "outputs": {paths[name]: common.sha256(data) for name, data in outputs.items()},
            "checks": checks,
        }
        manifest_blob = public_manifest_bytes(manifest)
        common.write_new(local / "requests.json", common.json_bytes(requests))
        for name, blob in snapshots.items():
            common.write_new(root / raw_path(name, run_id), blob)
        with TemporaryDirectory(dir=version.parent, prefix=".staging-") as staging:
            staged = Path(staging) / run_id
            staged.mkdir()
            for name in OUTPUT_NAMES:
                common.write_new(staged / name, outputs[name])
            staged.rename(version)
        common.publish_manifest(manifest_path, manifest_blob)
    except INPUT_ERRORS as exc:
        common.write_new(local / "failure.json", common.json_bytes({
            "requests": requests, "failure": str(exc),
        }))
        if snapshots:
            rejected = local / "raw"
            rejected.mkdir()
            for name, blob in snapshots.items():
                common.write_new(rejected / Path(raw_path(name, run_id)).name, blob)
        raise
    return manifest


def load_run(root, run_id):
    if not common.RUN_ID_RE.fullmatch(run_id):
        raise DataError("실행 ID 형식 오류")
    raw = (root / MANIFESTS / f"{run_id}.json").read_bytes()
    manifest = json.loads(raw)
    if public_manifest_bytes(manifest) != raw or manifest["run_id"] != run_id:
        raise DataError("저장된 매니페스트 실행 ID 또는 직렬화 불일치")
    blobs = verified_us_inputs(root)
    for rel, blob in blobs.items():
        if common.sha256(blob) != manifest["inputs"][rel]:
            raise DataError("미국 확정 입력 SHA-256 불일치")
    for name, attempt in manifest["sources"].items():
        status = attempt["http_status"]
        if status is not None:
            rel = raw_path(name, run_id)
            blobs[name] = common.checked_bytes(root, rel, manifest["inputs"][rel])
        if attempt != source_status(name, status, blobs.get(name)):
            raise DataError("저장된 출처 상태와 매니페스트 불일치")
    for rel, digest in manifest["outputs"].items():
        common.checked_bytes(root, rel, digest)
    return manifest, blobs


def rebuild(root, run_id):
    manifest, blobs = load_run(root, run_id)
    outputs, checks = make_outputs(blobs)
    for name, rel in output_paths(run_id).items():
        if common.sha256(outputs[name]) != manifest["outputs"][rel]:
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
            if common.RUN_ID_RE.fullmatch(args.rebuild) and not (ROOT / MANIFESTS / f"{args.rebuild}.json").is_file():
                print(f"{args.rebuild}: 확정 GOLD 매니페스트 없음", file=sys.stderr)
                return 1
            rebuild(ROOT, args.rebuild)
            print(f"{args.rebuild}: CSV 3개 재생성 SHA-256 및 통계 일치")
        elif args.verify:
            manifests = sorted((ROOT / MANIFESTS).glob("*.json"))
            if not manifests:
                print("확정 GOLD 매니페스트 없음", file=sys.stderr)
                return 1
            for path in manifests:
                load_run(ROOT, path.stem)
                print(f"{path.stem}: 저장된 입력·출력 SHA-256 일치")
        else:
            now = datetime.now(timezone.utc)
            run_id = now.strftime("%Y%m%dT%H%M%SZ")
            print(f"{run_id}: GOLD 데이터 준비 시작", flush=True)
            checks = prepare(ROOT, run_id, now)["checks"]
            print(f"{run_id}: GOLD {checks['months']}개월, {checks['trading_days']}관측일 확정")
    except INPUT_ERRORS:
        print("GOLD 준비 또는 검증 실패. 준비 실패 상세는 data/local/gold/에 보관합니다.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
