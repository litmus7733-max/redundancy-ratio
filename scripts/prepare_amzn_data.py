#!/usr/bin/env python3
"""베조스의 시대(AMZN) 확정 입력을 수집·대조한다."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import csv
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, DecimalException, localcontext
import json
import math
from pathlib import Path
import re
from statistics import mean, median, pstdev
import sys
from tempfile import TemporaryDirectory
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

if __package__:
    from . import prepare_nikkei225_data as common
else:
    import prepare_nikkei225_data as common

DataError = common.DataError
ROOT = Path(__file__).resolve().parents[1]
START = date(1997, 5, 15)
FIRST_MONTH_END = date(1997, 5, 30)
END = date(2026, 10, 30)
MONTHS = 354
US_RUN = common.US_RUN
US_MANIFEST = common.US_MANIFEST
US_MANIFEST_SHA256 = "28845f72e9895bbf574ad557b2cf7381a7dcaf896705c8ef17f0192536b7c382"
US_DAILY = f"data/processed/versions/{US_RUN}/sp500tr.csv"
US_FILES = (US_DAILY, common.US_MONTHLY, common.US_JUNK)
RAW = Path("data/raw/amzn")
VERSIONS = Path("data/processed/amzn/versions")
MANIFESTS = Path("data/manifests/amzn")
LOCAL = Path("data/local/amzn")
OUTPUT_NAMES = ("amzn_daily.csv", "monthly.csv", "monthly_audit.csv")
RULES_VERSION = 1

EXPECTED_SPLITS = {
    date(1998, 6, 2): (2, 1),
    date(1999, 1, 5): (3, 1),
    date(1999, 9, 2): (2, 1),
    date(2022, 6, 6): (20, 1),
}
PRICE_PRECISION = Decimal("0.000001")
DAILY_TOLERANCE_PCT = Decimal("0.1")
MONTHLY_TOLERANCE_PCT = Decimal("0.01")
RETURN_TOLERANCE_PP = Decimal("0.01")
DAILY_DIAGNOSTIC_PCT = Decimal("0.001")
SPLIT_LIMIT_PCT = Decimal(30)
EPISODE_LIMIT = Decimal("-0.30")
YAHOO_START = int(datetime.combine(START, time(4, tzinfo=timezone.utc)).timestamp())
YAHOO_STOP = int(datetime.combine(END + timedelta(days=1), time(4, tzinfo=timezone.utc)).timestamp())
YAHOO_QUERY = f"period1={YAHOO_START}&period2={YAHOO_STOP}&interval=1d&events=div,split"
SOURCES = {
    "yahoo": (f"https://query1.finance.yahoo.com/v8/finance/chart/AMZN?{YAHOO_QUERY}", "json"),
    "stooq": ("https://stooq.com/q/d/l/?s=amzn.us&i=d&d1=19970515&d2=20261030", "csv"),
    "nasdaq": ("https://api.nasdaq.com/api/quote/AMZN/historical"
               "?assetclass=stocks&fromdate=1997-05-15&todate=2026-10-30&limit=8000", "json"),
    "split_history": ("https://companiesmarketcap.com/amazon/stock-splits/", "html"),
    "nasdaq_dividends": ("https://api.nasdaq.com/api/quote/AMZN/dividends?assetclass=stocks", "json"),
}
# 날짜·해시·경로·정해진 범주의 문자열과 이름이 지정된 파생 수치만 공개한다.
COUNT_FIELDS = frozenset("""
    rules_version http_status months trading_days trading_days_matching month_ends_matching
    junk_values_matching adjusted_close_matches dividend_events split_events recovery_months
    peak_to_recovery_months analyzed_returns up_months down_months flat_months new_peak_months
    below_peak_months below_threshold_months longest_without_new_peak_months overlap_daily_days
    overlap_month_ends overlap_monthly_returns daily_over_tolerance monthly_over_tolerance
    returns_over_tolerance daily_over_diagnostic missing_initial_days missing_final_days
    price_decimal_places
""".split())
METRIC_FIELDS = frozenset("""
    daily_return_pct daily_tolerance_pct monthly_tolerance_pct return_tolerance_pp
    daily_diagnostic_pct max_daily_diff_pct max_monthly_diff_pct max_monthly_return_diff_pp
    average_pct median_pct population_stddev_pct return_pct cagr_pct calendar_cagr_pct
    cumulative_multiple cumulative_split_multiple drawdown_pct average_drawdown_pct
    last_drawdown_pct split_continuity_tolerance_pct
""".split())
DATE_FIELDS = frozenset("""
    date start_date end_date ipo_date peak_date trough_date recovery_date
    prior_trading_date longest_without_new_peak_start longest_without_new_peak_end
    first_date last_date junk_last_observation_date
""".split())
OBJECT_FIELDS = frozenset("""
    sources inputs outputs checks attempts cross_validation corporate_actions splits
    monthly_returns highest lowest growth drawdown monthly_max daily_max episodes
""".split())
STATUSES = frozenset({"usable", "blocked", "http_error", "transport_error", "invalid_data"})


def public_manifest_bytes(manifest):
    def allowed(key, value):
        if key in COUNT_FIELDS:
            nullable = {"http_status", "recovery_months", "peak_to_recovery_months"}
            return (key in nullable and value is None) or (type(value) is int and value >= 0)
        if key in METRIC_FIELDS:
            return type(value) in (int, float) and math.isfinite(value)
        if key in DATE_FIELDS:
            if value is None:
                return key in {"recovery_date", "longest_without_new_peak_start", "longest_without_new_peak_end"}
            return isinstance(value, str) and bool(re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value))
        if key in {"run_id", "us_run_id"}:
            return isinstance(value, str) and bool(common.RUN_ID_RE.fullmatch(value))
        if key == "created_utc":
            return isinstance(value, str) and bool(re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", value))
        if key == "script_sha256" or key.startswith("data/"):
            return isinstance(value, str) and bool(re.fullmatch(r"[0-9a-f]{64}", value))
        if key == "ratio":
            return value in ("2:1", "3:1", "20:1")
        if key == "primary":
            return value == "yahoo"
        if key == "independent":
            return value in ("stooq", "nasdaq")
        if key == "status":
            return isinstance(value, str) and value in STATUSES
        if key == "url":
            return value in [url for url, _ in SOURCES.values()]
        return False

    def validate(obj, parent=None):
        for key, value in obj.items():
            if parent in {"inputs", "outputs"}:
                if not re.fullmatch(r"data/(?:raw|processed|manifests|local)/[a-zA-Z0-9_./-]+", key) or not allowed(key, value):
                    raise DataError("공개 매니페스트 파일 경로 또는 해시 오류")
            elif key in {"splits", "episodes"} and isinstance(value, list):
                for item in value:
                    if not isinstance(item, dict):
                        raise DataError("공개 매니페스트 목록은 이름이 있는 항목만 허용합니다")
                    validate(item, key)
            elif isinstance(value, dict) and (key in OBJECT_FIELDS or (parent == "attempts" and key in SOURCES)):
                validate(value, key)
            elif key.startswith("data/") or not allowed(key, value):
                raise DataError(f"공개 매니페스트에 허용되지 않는 필드 또는 값: {key}")

    validate(manifest)
    return common.json_bytes(manifest)


def source_path(name, run_id):
    return (RAW / f"{name}_{run_id}.{SOURCES[name][1]}").as_posix()


def fetch(url):
    request = Request(url, headers={
        "User-Agent": "Mozilla/5.0",
        "Accept": "application/json,text/csv,text/html,*/*",
        **({"Referer": "https://www.nasdaq.com/"} if url.startswith("https://api.nasdaq.com/") else {}),
    })
    for attempt in range(2):
        try:
            with urlopen(request, timeout=20) as reply:
                return common.Response(reply.status, reply.read(), reply.headers.get("Content-Type"))
        except HTTPError as exc:
            with exc:
                response = common.Response(exc.code, exc.read(), exc.headers.get("Content-Type"))
            if response.status not in {429, 500, 502, 503, 504}:
                return response
        except (URLError, OSError) as exc:
            response = common.Response(None, None, error=str(exc))
        if attempt:
            return response


def verified_us_inputs(root):
    manifest_blob = common.checked_bytes(root, US_MANIFEST, US_MANIFEST_SHA256)
    manifest = json.loads(manifest_blob)
    if manifest["run_id"] != US_RUN:
        raise DataError("미국 확정 실행 ID 불일치")
    return {
        US_MANIFEST: manifest_blob,
        **{rel: common.checked_bytes(root, rel, manifest["outputs"][rel]["sha256"]) for rel in US_FILES},
    }


def yahoo_date(timestamp):
    if type(timestamp) is not int:
        raise DataError("Yahoo 시각 값의 형식 오류")
    moment = datetime.fromtimestamp(timestamp, timezone.utc)
    return moment.astimezone(common.eastern_timezone(moment)).date()


def yahoo_prices(blob):
    chart = json.loads(blob, parse_float=Decimal)["chart"]
    if chart["error"] is not None:
        raise DataError("Yahoo 차트 응답 오류")
    result, = chart["result"]
    meta = result["meta"]
    if (meta["symbol"], meta["currency"], meta["exchangeTimezoneName"], meta["instrumentType"]) != (
        "AMZN", "USD", "America/New_York", "EQUITY"
    ):
        raise DataError("Yahoo 종목·통화·시간대·유형 불일치")
    quotes, = result["indicators"]["quote"]
    adjusted, = result["indicators"]["adjclose"]
    sessions = common.ordered_series(
        (yahoo_date(stamp), (close, adj))
        for stamp, close, adj in zip(result["timestamp"], quotes["close"], adjusted["adjclose"], strict=True)
    )
    events = result["events"]
    dividends = events.get("dividends", {})
    if not isinstance(dividends, dict) or dividends or events.get("capitalGains"):
        raise DataError("Yahoo에서 예상과 다른 배당 또는 자본이득 행사가 발견됐습니다")
    prices = {}
    for day, (close_value, adj_value) in sessions.items():
        close = common.number(close_value, "Yahoo 종가", day)
        adj = common.number(adj_value, "Yahoo 수정주가", day)
        if close != adj:
            raise DataError(f"{day}: 배당이 없는 AMZN의 종가와 수정주가가 일치하지 않습니다")
        prices[day] = adj.quantize(PRICE_PRECISION)
        if prices[day] <= 0:
            raise DataError(f"{day}: 저장 정밀도에서 수정주가가 0 이하입니다")
    splits = {}
    for stamp, event in events["splits"].items():
        day = yahoo_date(event["date"])
        parts = (event["numerator"], event["denominator"])
        if not all(type(n) in (int, Decimal) and n > 0 and n == int(n) for n in parts):
            raise DataError(f"{day}: Yahoo 액면분할 비율 형식 오류")
        num, den = map(int, parts)
        if stamp != str(event["date"]) or day in splits or event["splitRatio"] != f"{num}:{den}":
            raise DataError(f"{day}: Yahoo 액면분할 이벤트 형식 또는 중복 오류")
        splits[day] = (num, den)
    return prices, splits


def listed_splits(blob):
    entries = re.findall(
        r"<tr>\s*<td>([0-9]{4}-[0-9]{2}-[0-9]{2})</td>\s*<td>([0-9]+):([0-9]+)</td>",
        blob.decode(), re.IGNORECASE,
    )
    return common.ordered_series(
        (common.csv_date(day), (int(num), int(den))) for day, num, den in sorted(entries)
    )


def nasdaq_data(blob):
    response = json.loads(blob)
    if response["status"]["rCode"] != 200:
        raise DataError("Nasdaq API 응답 오류")
    return response["data"]


def nasdaq_dividend_count(blob):
    data = nasdaq_data(blob)
    rows = data["dividends"]["rows"]
    if rows is not None and not isinstance(rows, list):
        raise DataError("Nasdaq 배당 자료 형식 오류")
    if rows or data["exDividendDate"] != "N/A" or data["annualizedDividend"] != "N/A":
        raise DataError("Nasdaq에서 예상과 다른 배당 자료가 발견됐습니다")
    return 0


def nasdaq_prices(blob):
    data = nasdaq_data(blob)
    rows = data["tradesTable"]["rows"]
    if data["symbol"] != "AMZN" or not rows or len(rows) != data["totalRecords"]:
        raise DataError("Nasdaq 종목·자료 범위·행 개수 오류")
    prices = []
    for row in reversed(rows):
        day = datetime.strptime(row["date"], "%m/%d/%Y").date()
        close = row["close"]
        if not re.fullmatch(r"\$[0-9,]+(?:\.[0-9]+)?", close):
            raise DataError(f"{day}: Nasdaq 종가 또는 통화 형식 오류")
        prices.append((day, common.number(close[1:].replace(",", ""), "Nasdaq 종가", day)))
    return common.ordered_series(prices)


def stooq_prices(blob):
    return common.ordered_series(
        (day, common.number(row["Close"], "Stooq 종가", day))
        for row in common.csv_records(blob, ("Date", "Close"))
        if START <= (day := common.csv_date(row["Date"])) <= END
    )


def month_ends(days):
    return {day.isoformat()[:7]: day for day in days}


def pct(change):
    return float((change * 100).quantize(Decimal("0.0000000001")))


def split_checks(prices, splits, independent_splits, dividend_count):
    if splits != EXPECTED_SPLITS or independent_splits != EXPECTED_SPLITS:
        raise DataError("액면분할 날짜 또는 비율이 알려진 거래일 기준 4건과 일치하지 않습니다")
    sessions = list(prices)
    multiple = Decimal(1)
    entries = []
    for day, (num, den) in EXPECTED_SPLITS.items():
        if day not in prices or day == sessions[0]:
            raise DataError(f"{day}: 액면분할 전후 거래일 자료 부족")
        prior = sessions[sessions.index(day) - 1]
        move = prices[day] / prices[prior] - 1
        if abs(move * 100) > SPLIT_LIMIT_PCT:
            raise DataError(f"{day}: 액면분할 전후 수정주가 수익률이 연속성 허용 범위를 벗어났습니다")
        multiple *= Decimal(num) / den
        entries.append({
            "date": day.isoformat(), "prior_trading_date": prior.isoformat(), "ratio": f"{num}:{den}",
            "cumulative_split_multiple": int(multiple), "daily_return_pct": pct(move),
        })
    return {
        "split_events": len(entries), "splits": entries, "cumulative_split_multiple": int(multiple),
        "dividend_events": dividend_count, "adjusted_close_matches": len(prices),
        "split_continuity_tolerance_pct": float(SPLIT_LIMIT_PCT),
    }


def us_matches(prices, blobs):
    sessions = common.ordered_series(
        (day, None)
        for row in common.csv_records(blobs[US_DAILY], ("date", "sp500tr"))
        if START <= (day := common.csv_date(row["date"])) <= END
    )
    if list(prices) != list(sessions) or next(iter(prices)) != START or next(reversed(prices)) != END:
        missing = sorted(set(sessions) - set(prices))
        extra = sorted(set(prices) - set(sessions))
        raise DataError(f"AMZN 거래일 불일치. 누락 {missing}, 추가 {extra}")
    months = month_ends(prices)
    us_monthly = common.ordered_series(
        (day, common.number(row["junk_spread"], "미국 월말 정크 스프레드", day, allow_zero=True))
        for row in common.csv_records(blobs[common.US_MONTHLY], ("date", "sp500tr", "junk_spread"))
        if FIRST_MONTH_END <= (day := common.csv_date(row["date"])) <= END
    )
    expected_months = [
        f"{year:04d}-{month:02d}"
        for year in range(START.year, END.year + 1)
        for month in range(1, 13)
        if START.replace(day=1) <= date(year, month, 1) <= END
    ]
    if (list(months) != expected_months or list(months.values()) != list(us_monthly)
            or len(months) != MONTHS or next(iter(us_monthly)) != FIRST_MONTH_END):
        raise DataError("AMZN 월말 거래일이 미국 확정 월말 거래일과 일치하지 않습니다")
    junk = common.oas_series(blobs[common.US_JUNK])
    observations = list(junk)
    signals = {}
    for day, expected in us_monthly.items():
        obs_date, spread = common.latest_before(junk, observations, day)
        if spread != expected:
            raise DataError(f"{day}: 직전 정크 스프레드가 미국 확정 월말 값과 다릅니다")
        signals[day] = (obs_date, spread)
    return months, signals, observations[-1]


def reconcile(prices, independent, months, detail):
    first, last = next(iter(independent)), next(reversed(independent))
    expected = [day for day in prices if first <= day <= last]
    if list(independent) != expected:
        raise DataError("독립 출처의 제공 구간에 거래일 누락 또는 추가 관측이 있습니다")
    daily = {day: abs(independent[day] / prices[day] - 1) for day in independent}
    month_days = list(months.values())
    monthly = {day: daily[day] for day in month_days if day in daily}
    returns = {
        day: abs(independent[day] / independent[prev] - prices[day] / prices[prev])
        for prev, day in zip(month_days, month_days[1:]) if prev in daily and day in daily
    }
    if not returns:
        raise DataError("독립 출처에서 월별 수익률을 비교할 연속 월말 자료가 부족합니다")
    exceeding = {
        key: {day.isoformat(): pct(diff) for day, diff in changes.items() if diff * 100 > tolerance}
        for key, changes, tolerance in (
            ("daily", daily, DAILY_TOLERANCE_PCT), ("monthly", monthly, MONTHLY_TOLERANCE_PCT),
            ("returns", returns, RETURN_TOLERANCE_PP), ("daily_diagnostic", daily, DAILY_DIAGNOSTIC_PCT),
        )
    }
    detail["cross_source_exceedances"] = exceeding
    checks = {
        "first_date": first.isoformat(), "last_date": last.isoformat(),
        "overlap_daily_days": len(daily), "overlap_month_ends": len(monthly),
        "overlap_monthly_returns": len(returns),
        "missing_initial_days": sum(day < first for day in prices),
        "missing_final_days": sum(day > last for day in prices),
        "daily_tolerance_pct": float(DAILY_TOLERANCE_PCT), "monthly_tolerance_pct": float(MONTHLY_TOLERANCE_PCT),
        "return_tolerance_pp": float(RETURN_TOLERANCE_PP), "daily_diagnostic_pct": float(DAILY_DIAGNOSTIC_PCT),
        "daily_over_tolerance": len(exceeding["daily"]), "monthly_over_tolerance": len(exceeding["monthly"]),
        "returns_over_tolerance": len(exceeding["returns"]),
        "daily_over_diagnostic": len(exceeding["daily_diagnostic"]),
        "max_daily_diff_pct": pct(max(daily.values())), "max_monthly_diff_pct": pct(max(monthly.values())),
        "max_monthly_return_diff_pp": pct(max(returns.values())),
    }
    detail["cross_validation"] = checks
    if any(exceeding[key] for key in ("daily", "monthly", "returns")):
        raise DataError("독립 출처와의 일별·월말 가격 또는 월별 수익률 차이가 허용 범위를 초과했습니다")
    return monthly, checks


def month_distance(start, end):
    return (end.year - start.year) * 12 + end.month - start.month


def drawdowns(prices):
    """동률은 회복으로 처리하고, 신고가는 최초 또는 엄격히 높은 값으로 센다."""
    peak_day = trough_day = next(iter(prices))
    peak = prices[peak_day]
    trough = Decimal(0)
    maximum = (peak_day, peak_day, peak_day, trough)
    episodes = []
    changes = {}
    new_peaks = {}
    for day, price in prices.items():
        new_peaks[day] = day == peak_day or price > peak
        if price >= peak:
            if trough < 0:
                episodes.append((peak_day, trough_day, day, trough))
            peak_day = trough_day = day
            peak, trough = price, Decimal(0)
        decline = price / peak - 1
        changes[day] = decline
        if decline < trough:
            trough_day, trough = day, decline
    if trough < 0:
        episodes.append((peak_day, trough_day, None, trough))
    if episodes:
        maximum = min(episodes, key=lambda episode: episode[-1])
    return changes, new_peaks, maximum, episodes


def episode_stats(episode, *, monthly):
    peak, trough, recovery, decline = episode
    result = {"peak_date": peak.isoformat(), "trough_date": trough.isoformat(), "drawdown_pct": pct(decline)}
    if monthly:
        result.update(
            recovery_date=recovery.isoformat() if recovery else None,
            recovery_months=month_distance(trough, recovery) if recovery else None,
            peak_to_recovery_months=month_distance(peak, recovery) if recovery else None,
        )
    return result


def describe_drawdowns(changes, new_peaks, maximum, episodes, daily_maximum):
    longest_first = longest_last = current_start = None
    longest = 0
    for day, is_new in new_peaks.items():
        if is_new:
            current_start = None
            continue
        if current_start is None:
            current_start = day
        length = month_distance(current_start, day) + 1
        if length > longest:
            longest_first, longest_last, longest = current_start, day, length
    return {
        "monthly_max": episode_stats(maximum, monthly=True),
        "daily_max": episode_stats(daily_maximum, monthly=False),
        "episodes": [episode_stats(e, monthly=True) for e in episodes if e[-1] <= EPISODE_LIMIT],
        "new_peak_months": sum(new_peaks.values()), "below_peak_months": sum(d < 0 for d in changes.values()),
        "below_threshold_months": sum(d <= EPISODE_LIMIT for d in changes.values()),
        "longest_without_new_peak_start": longest_first.isoformat() if longest_first else None,
        "longest_without_new_peak_end": longest_last.isoformat() if longest_last else None,
        "longest_without_new_peak_months": longest,
        "average_drawdown_pct": pct(mean(changes.values())),
        "last_drawdown_pct": pct(changes[next(reversed(changes))]),
    }


def return_stats(monthly, returns):
    values = list(returns.values())
    first, last = next(iter(monthly)), next(reversed(monthly))
    multiple = monthly[last] / monthly[first]
    calendar_days = Decimal((last - first).days)

    def extreme(order):
        day = order(returns, key=returns.get)
        return {"date": day.isoformat(), "return_pct": pct(returns[day])}

    return {
        "analyzed_returns": len(values), "average_pct": pct(mean(values)), "median_pct": pct(median(values)),
        "population_stddev_pct": pct(pstdev(values)), "highest": extreme(max), "lowest": extreme(min),
        "up_months": sum(v > 0 for v in values), "down_months": sum(v < 0 for v in values),
        "flat_months": sum(v == 0 for v in values),
    }, {
        "cumulative_multiple": float(multiple.quantize(Decimal("0.0000000001"))),
        "cagr_pct": pct(multiple ** (Decimal(12) / len(values)) - 1),
        "calendar_cagr_pct": pct(multiple ** (Decimal("365.2425") / calendar_days) - 1),
    }


def make_outputs(blobs, independent, detail):
    with localcontext() as arithmetic:
        arithmetic.prec = 40
        prices, splits = yahoo_prices(blobs["yahoo"])
        corporate = split_checks(prices, splits, listed_splits(blobs["split_history"]),
                                 nasdaq_dividend_count(blobs["nasdaq_dividends"]))
        months, signals, last_observation = us_matches(prices, blobs)
        secondary = PARSERS[independent](blobs[independent])
        diffs, cross = reconcile(prices, secondary, months, detail)
        monthly = {day: prices[day] for day in months.values()}
        returns = {day: monthly[day] / monthly[prior] - 1 for prior, day in zip(monthly, list(monthly)[1:])}
        changes, new_peaks, maximum, episodes = drawdowns(monthly)
        _, _, daily_maximum, _ = drawdowns(prices)
        returns_summary, growth = return_stats(monthly, returns)
        checks = {
            "ipo_date": START.isoformat(), "start_date": FIRST_MONTH_END.isoformat(), "end_date": END.isoformat(),
            "months": len(months), "trading_days": len(prices), "trading_days_matching": len(prices),
            "month_ends_matching": len(months), "junk_values_matching": len(signals), "price_decimal_places": 6,
            "junk_last_observation_date": last_observation.isoformat(),
            "corporate_actions": corporate, "cross_validation": cross, "monthly_returns": returns_summary,
            "growth": growth, "drawdown": describe_drawdowns(changes, new_peaks, maximum, episodes, daily_maximum),
        }
        audit = []
        for month, day in months.items():
            obs, _ = signals[day]
            audit.append((
                month, day, f"{returns[day]:.12f}" if day in returns else "", f"{changes[day]:.12f}",
                int(new_peaks[day]), obs, (day - obs).days, day, 0,
                f"{pct(diffs[day]):.10f}" if day in diffs else "",
            ))
        outputs = {
            "amzn_daily.csv": common.make_csv(("date", "amzn"), prices.items()),
            "monthly.csv": common.make_csv(("date", "amzn", "junk_spread"),
                                           ((day, price, signals[day][1]) for day, price in monthly.items())),
            "monthly_audit.csv": common.make_csv((
                "month", "date", "monthly_return", "drawdown_from_1997_05", "is_new_peak", "junk_obs_date",
                "junk_lag_days", "sp500_date", "amzn_vs_sp500_days", "cross_source_diff_pct",
            ), audit),
        }
        return outputs, checks


PARSERS = {
    "yahoo": yahoo_prices, "stooq": stooq_prices, "nasdaq": nasdaq_prices,
    "split_history": listed_splits, "nasdaq_dividends": nasdaq_dividend_count,
}
REQUIRED_SOURCES = ("yahoo", "split_history", "nasdaq_dividends")
INDEPENDENT_SOURCES = ("stooq", "nasdaq")
INPUT_ERRORS = (DataError, OSError, ValueError, KeyError, TypeError, csv.Error, DecimalException)


def collect(root, run_id, inputs, detail):
    with ThreadPoolExecutor(max_workers=len(SOURCES)) as pool:
        responses = list(pool.map(fetch, (url for url, _ in SOURCES.values())))
    statuses = {}
    blobs = {}
    coverage = {}
    for name, response in zip(SOURCES, responses, strict=True):
        status = {"url": SOURCES[name][0], "http_status": response.status}
        request = detail["requests"][name] = {**status, "content_type": response.content_type}
        statuses[name] = status
        if response.body is not None:
            rel = source_path(name, run_id)
            common.write_new(root / rel, response.body)
            inputs[rel] = common.sha256(response.body)
            request["snapshot"] = rel
        if response.status is None:
            status["status"] = "transport_error"
            request["error"] = response.error
        elif response.status != 200:
            status["status"] = "http_error"
        elif name == "stooq" and b"<html" in response.body[:200].lower():
            status["status"] = "blocked"
            request["error"] = "CSV 대신 HTML 브라우저 확인 응답"
        else:
            try:
                parsed = PARSERS[name](response.body)
            except INPUT_ERRORS as exc:
                status["status"] = "invalid_data"
                request["error"] = str(exc)
            else:
                status["status"] = "usable"
                blobs[name] = response.body
                if name in INDEPENDENT_SOURCES:
                    coverage[name] = len(parsed)
                    request["first_date"] = next(iter(parsed)).isoformat()
                    request["last_date"] = next(reversed(parsed)).isoformat()
                    request["observations"] = len(parsed)
        request["status"] = status["status"]
    missing = set(REQUIRED_SOURCES) - blobs.keys()
    if missing:
        raise DataError(f"필수 출처에서 유효한 응답을 확보하지 못했습니다: {', '.join(sorted(missing))}")
    if not coverage:
        raise DataError("Stooq와 Nasdaq에서 유효한 독립 일별 자료를 확보하지 못했습니다")
    return blobs, statuses, max(coverage, key=coverage.get)


def output_paths(run_id):
    return {
        **{name: (VERSIONS / run_id / name).as_posix() for name in OUTPUT_NAMES},
        "checks_detail.json": (LOCAL / run_id / "checks_detail.json").as_posix(),
    }


def prepare(root, run_id, created):
    if not common.RUN_ID_RE.fullmatch(run_id):
        raise DataError("실행 ID 형식 오류")
    for directory in (RAW, VERSIONS, MANIFESTS, LOCAL):
        (root / directory).mkdir(parents=True, exist_ok=True)
    local = root / LOCAL / run_id
    version = root / VERSIONS / run_id
    manifest_path = root / MANIFESTS / f"{run_id}.json"
    if version.exists() or manifest_path.exists():
        raise DataError(f"이미 존재하는 실행 ID: {run_id}")
    local.mkdir()
    paths = output_paths(run_id)
    detail_path = root / paths["checks_detail.json"]
    detail = {"run_id": run_id, "requests": {}}
    try:
        blobs = verified_us_inputs(root)
        inputs = {rel: common.sha256(blob) for rel, blob in blobs.items()}
        downloaded, attempts, independent = collect(root, run_id, inputs, detail)
        detail["independent"] = independent
        outputs, checks = make_outputs({**blobs, **downloaded}, independent, detail)
        detail["checks"] = checks
        detail_blob = common.json_bytes(detail)
        manifest = {
            "run_id": run_id, "created_utc": created.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "rules_version": RULES_VERSION, "script_sha256": common.sha256(Path(__file__).read_bytes()),
            "us_run_id": US_RUN, "sources": {"primary": "yahoo", "independent": independent, "attempts": attempts},
            "inputs": inputs, "outputs": {
                paths[name]: common.sha256(blob) for name, blob in {**outputs, "checks_detail.json": detail_blob}.items()
            },
            "checks": checks,
        }
        manifest_blob = public_manifest_bytes(manifest)
        common.write_new(detail_path, detail_blob)
        with TemporaryDirectory(dir=version.parent, prefix=".staging-") as staging:
            staged = Path(staging) / run_id
            staged.mkdir()
            for name, blob in outputs.items():
                common.write_new(staged / name, blob)
            staged.rename(version)
        common.publish_manifest(manifest_path, manifest_blob)
    except INPUT_ERRORS as exc:
        if not detail_path.exists():
            detail["failure"] = str(exc)
            common.write_new(detail_path, common.json_bytes(detail))
        raise
    return manifest


def load_run(root, run_id):
    if not common.RUN_ID_RE.fullmatch(run_id):
        raise DataError("실행 ID 형식 오류")
    manifest = json.loads((root / MANIFESTS / f"{run_id}.json").read_bytes())
    public_manifest_bytes(manifest)
    if (manifest["run_id"], manifest["us_run_id"], manifest["rules_version"]) != (run_id, US_RUN, RULES_VERSION):
        raise DataError("매니페스트 실행 ID, 미국 입력 또는 규칙 버전 불일치")
    sources = manifest["sources"]
    independent = sources["independent"]
    attempts = sources["attempts"]
    if sources["primary"] != "yahoo" or set(attempts) != set(SOURCES):
        raise DataError("매니페스트 출처 목록 불일치")
    for name, (url, _) in SOURCES.items():
        attempt = attempts[name]
        if attempt["url"] != url or (attempt["http_status"] is None) != (attempt["status"] == "transport_error"):
            raise DataError("매니페스트 요청 상태 불일치")
    selected = (*REQUIRED_SOURCES, independent)
    if any(attempts[name]["status"] != "usable" or attempts[name]["http_status"] != 200 for name in selected):
        raise DataError("매니페스트 필수 출처의 요청 상태 불일치")
    raw_paths = {name: source_path(name, run_id) for name, entry in attempts.items() if entry["http_status"] is not None}
    if (manifest["inputs"].keys() != set(raw_paths.values()) | {US_MANIFEST, *US_FILES}
            or manifest["outputs"].keys() != set(output_paths(run_id).values())):
        raise DataError("매니페스트 입력·출력 목록 불일치")
    blobs = verified_us_inputs(root)
    for rel, expected in manifest["inputs"].items():
        if rel in blobs:
            if common.sha256(blobs[rel]) != expected:
                raise DataError(f"미국 확정 입력 SHA-256 불일치: {rel}")
        else:
            blobs[rel] = common.checked_bytes(root, rel, expected)
    for rel, expected in manifest["outputs"].items():
        common.checked_bytes(root, rel, expected)
    return manifest, {**blobs, **{name: blobs[raw_paths[name]] for name in selected}}


def rebuild(root, run_id):
    manifest, blobs = load_run(root, run_id)
    outputs, checks = make_outputs(blobs, manifest["sources"]["independent"], {})
    for name, blob in outputs.items():
        path = output_paths(run_id)[name]
        if common.sha256(blob) != manifest["outputs"][path]:
            raise DataError(f"재생성 SHA-256 불일치: {path}")
    if checks != manifest["checks"]:
        raise DataError("재계산 통계가 매니페스트와 일치하지 않습니다")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--verify", action="store_true", help="확정 실행의 저장된 입출력 해시 검증")
    mode.add_argument("--rebuild", metavar="RUN_ID", help="저장 원본에서 CSV와 통계를 재생성하여 검증")
    args = parser.parse_args(argv)
    try:
        if args.rebuild:
            rebuild(ROOT, args.rebuild)
            print(f"{args.rebuild}: 가공 CSV 3개 재생성 SHA-256 및 통계 일치")
        elif args.verify:
            runs = sorted((ROOT / MANIFESTS).glob("*.json"))
            if not runs:
                raise DataError("AMZN 확정 실행이 없습니다")
            for path in runs:
                load_run(ROOT, path.stem)
                print(f"{path.stem}: 저장된 입력·출력 SHA-256 일치")
        else:
            now = datetime.now(timezone.utc).replace(microsecond=0)
            run_id = now.strftime("%Y%m%dT%H%M%SZ")
            manifest = prepare(ROOT, run_id, now)
            checks = manifest["checks"]
            print(f"{run_id}: AMZN {checks['months']}개월, {checks['trading_days']}거래일 확정")
    except INPUT_ERRORS as exc:
        print(f"AMZN 준비·검증 실패: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
