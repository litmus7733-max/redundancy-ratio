#!/usr/bin/env python3
"""한국의 시대(KOSPI)의 1997-01~2026-10 입력을 확정하고 검증한다."""

from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import csv
from datetime import date, datetime, timedelta, timezone
from decimal import DecimalException
import json
import math
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET

if __package__:
    from . import prepare_nikkei225_data as common
else:
    import prepare_nikkei225_data as common

DataError = common.DataError
ROOT = Path(__file__).resolve().parents[1]
RAW = Path("data/raw/kospi")
VERSIONS = Path("data/processed/kospi/versions")
MANIFESTS = Path("data/manifests/kospi")
LOCAL = Path("data/local/kospi")
RULES_VERSION = 1
US_MANIFEST_SHA256 = "28845f72e9895bbf574ad557b2cf7381a7dcaf896705c8ef17f0192536b7c382"
RAW_LEVEL_RE = common.RAW_LEVEL_RE
OUTPUT_NAMES = ("kospi_daily.csv", "monthly.csv", "monthly_audit.csv")
INPUT_ERRORS = (DataError, OSError, ValueError, KeyError, TypeError, IndexError,
                OverflowError, DecimalException, ET.ParseError, csv.Error)

FIRST_DAY = date(1997, 1, 1)
LAST_DAY = date(2026, 10, 31)
FIRST_SESSION = date(1997, 1, 3)
LAST_SESSION = date(2026, 10, 30)
KST = timezone(timedelta(hours=9))
MONTHS = tuple(f"{year:04d}-{month:02d}" for year in range(FIRST_DAY.year, LAST_DAY.year + 1)
               for month in range(1, 13) if (year, month) <= (LAST_DAY.year, LAST_DAY.month))
EPISODES = {
    "imf_crisis": (1997, 1998),
    "global_financial_crisis": (2007, 2008),
    "covid_crash": (2020, 2020),
    "recent_volatility": (2025, 2026),
}

TR_SOURCES = {
    "tri_krx_index": (
        "https://index.krx.co.kr/contents/MKD/03/0306/03060600/MKD03060600.jsp", "html"),
    "tri_krx_marketplace": ("https://data.krx.co.kr/", "html"),
    "tri_krx_daily_search": (
        "https://data.krx.co.kr/contents/MDC/MDI/mdiLoader/index.cmd?menuId=MDC0201010101", "html"),
    "tri_krx_api_catalog": ("https://openapi.krx.co.kr/contents/OPP/INFO/service/OPPINFO004.cmd", "html"),
    "tri_krx_api_spec": (
        "https://openapi.krx.co.kr/contents/OPP/USES/service/OPPUSES001_S2.cmd?BO_ID=EREKZauXnMmxyIlqzeDN", "html"),
    "tri_launch_coverage": ("https://www.yna.co.kr/view/AKR20181211059100008", "html"),
    "tri_base_date_report": ("https://file.mk.co.kr/imss/write/20190107150921__00.pdf", "pdf"),
}
TR_EVIDENCE = {
    "tri_krx_index": ("index_catalog_no_history", "코스피 TR", "총수익지수"),
    "tri_krx_marketplace": ("portal_redirect_no_series", "location"),
    "tri_krx_daily_search": ("login_required", "로그인 또는 회원가입이 필요합니다"),
    "tri_krx_api_catalog": ("api_coverage_starts_2010", "KOSPI 시리즈 일별시세정보", "10년01월04일"),
    "tri_krx_api_spec": ("api_key_required", "kospi_dd_trd", "API 인증키 발급이 필요한 기능"),
    "tri_launch_coverage": ("launch_and_2011_back_history_only", "코스피 TR", "2011~2017"),
    "tri_base_date_report": ("report_documents_2011_base_date", "%PDF-"),
}

START_CODE = FIRST_DAY.strftime("%Y%m%d")
END_CODE = LAST_DAY.strftime("%Y%m%d")
YAHOO_QUERY = urlencode({
    "period1": int(datetime.combine(FIRST_DAY, datetime.min.time(), timezone.utc).timestamp()),
    "period2": int(datetime.combine(LAST_DAY + timedelta(days=1), datetime.min.time(), timezone.utc).timestamp()),
    "interval": "1d",
})
PRICE_SOURCES = {
    "yahoo": (f"https://query1.finance.yahoo.com/v8/finance/chart/%5EKS11?{YAHOO_QUERY}", "json"),
    "naver": ("https://fchart.stock.naver.com/sise.nhn?symbol=KOSPI&timeframe=day"
              f"&startTime={START_CODE}&endTime={END_CODE}&requestType=1", "xml"),
    "eastmoney": (
        "https://push2his.eastmoney.com/api/qt/stock/kline/get?secid=100.KS11&klt=101&fqt=0"
        f"&beg={START_CODE}&end={END_CODE}&lmt=10000&fields1=f1%2Cf2%2Cf3&fields2=f51%2Cf52%2Cf53",
        "json"),
    "ecos_mirror": ("https://cashlogy.kr/kospi.csv", "csv"),
}
REFERENCE_SOURCES = {
    "ecos_mirror_provenance": ("https://cashlogy.kr/en/kospi", "html"),
    "krx_saturday_closure": ("https://kind.krx.co.kr/external/2012/08/29/000456/20120829001267/11012.htm", "html"),
    "labour_day_2000": ("https://www.tolfin.com/wp-content/uploads/2024/01/000508B.pdf", "pdf"),
    "world_cup_holiday_2002": (
        "https://theme.archives.go.kr/next/chronology/archiveDetail.do?evntId=0051146951&flag=1&page=96&sort=", "html"),
}
SOURCES = {**TR_SOURCES, **PRICE_SOURCES, **REFERENCE_SOURCES}
# 단일 제공처에만 종가가 있는 것으로 확인된 KRX 휴장일.
# 식목일, 월드컵 임시공휴일, 제헌절, 선거일, 개천절, 광복절, 삼일절, 추석, 어린이날.
EASTMONEY_HOLIDAYS = frozenset(map(date.fromisoformat, (
    "2000-04-05", "2002-07-01", "2002-07-17", "2002-12-19", "2003-10-03", "2005-04-05",
    "2006-08-15", "2007-03-01", "2007-12-19", "2008-04-09", "2009-10-02", "2010-05-05",
)))
SATURDAY_CLOSURE = date(1998, 12, 7)
LABOUR_DAY_2000 = date(2000, 5, 1)

METADATA = {
    "asset": "KOSPI",
    "index_name": "KOSPI Composite Index",
    "index_basis": "price",
    "symbol": "^KS11",
    "currency": "KRW",
    "dividends_included": False,
    "publisher": "Korea Exchange (KRX)",
    "primary_source": "Yahoo Finance",
    "independent_daily_sources": ["Naver Finance", "Bank of Korea ECOS via cashlogy.kr"],
    "additional_daily_source": "Eastmoney when accessible",
    "first_month": "1997-01",
    "last_month": "2026-10",
    "limitations": [
        "공식 KOSPI TR의 알려진 기준일은 2011-01-03이다. 대상 전 기간의 공개 총수익 시계열을 확보하지 못해 "
        "배당 미포함 가격지수를 채택했다.",
        "Yahoo 종가를 소수 둘째 자리로 정규화한다. 거래일과 종가를 복수 출처에서 대조하고 불일치는 "
        "독립 자료의 일치로 판정한다. 모든 출처에서 동시에 빠진 거래일은 식별할 수 없다.",
        "KRX 정규장 마감(15:30 KST, 2016-08-01 이전 통상 15:00 KST)은 같은 날짜 NYSE 마감보다 이르다. "
        "미국 정크 스프레드는 KRX 월말 거래일보다 앞선 최신 비공백 관측값이 서울 마감 전 공개됐다고 가정한다.",
        "역사 구간의 최대낙폭은 일별 종가로 계산한다. 최근 구간 수익률은 첫 거래일 종가 대비 "
        "마지막 거래일 종가의 수익률을 정수 퍼센트로 반올림한다.",
    ],
}
COUNT_FIELDS = {
    "trading_days", "months", "missing_months", "nonfinite_closes", "negative_closes", "zero_closes",
    "yahoo_month_ends_agreed", "monthly_matches_naver", "yahoo_closes_accepted",
    "yahoo_closes_corrected", "yahoo_sessions_filled", "yahoo_blank_non_sessions",
    "saturday_sessions", "known_non_session_rows_excluded",
}
DATE_FIELDS = {"first_session", "last_session", "first_month_end", "last_month_end"}
REASONS = {entry[0] for entry in TR_EVIDENCE.values()} | {
    "access_restricted", "http_error", "transport_error", "validation_source", "reference_document",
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


def price(value, source, day):
    return common.number(value, source, day).quantize(common.CENT)


def published_price(value, source, day):
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]{1,2})?", value):
        raise DataError(f"{source} {day}: 종가 형식 오류")
    return price(value, source, day)


def yahoo_prices(blob):
    chart = json.loads(blob)["chart"]
    if chart["error"] is not None or len(chart["result"]) != 1:
        raise DataError("Yahoo KOSPI 차트 응답 오류")
    entry = chart["result"][0]
    fields = ("symbol", "currency", "exchangeTimezoneName", "instrumentType")
    if tuple(entry["meta"][field] for field in fields) != ("^KS11", "KRW", "Asia/Seoul", "INDEX"):
        raise DataError("Yahoo KOSPI 종목·통화·시간대 불일치")
    rows = []
    for stamp, close in zip(entry["timestamp"], entry["indicators"]["quote"][0]["close"], strict=True):
        if type(stamp) is not int or (close is not None and type(close) not in (float, int)):
            raise DataError("Yahoo KOSPI 시각 또는 종가 형식 오류")
        day = datetime.fromtimestamp(stamp, KST).date()
        value = None if close is None else price(close, "Yahoo KOSPI", day)
        if value == 0:
            raise DataError(f"Yahoo KOSPI {day}: 소수 둘째 자리 종가가 0")
        rows.append((day, value))
    return common.ordered_series(rows)


def naver_prices(blob):
    chart = ET.fromstring(blob.decode("euc-kr")).find("chartdata")
    if chart is None or tuple(chart.get(field) for field in ("symbol", "timeframe", "precision")) != (
        "KOSPI", "day", "2"
    ):
        raise DataError("네이버 KOSPI 종목·주기·정밀도 불일치")
    rows = []
    for row in chart:
        stamp, _, _, _, close, _ = row.attrib["data"].split("|")
        if row.tag != "item" or not re.fullmatch(r"[0-9]{8}", stamp):
            raise DataError("네이버 KOSPI 일별 행 형식 오류")
        day = datetime.strptime(stamp, "%Y%m%d").date()
        rows.append((day, published_price(close, "Naver KOSPI", day)))
    if len(rows) != int(chart.attrib["count"]):
        raise DataError("네이버 KOSPI 행 수 불일치")
    return common.ordered_series(rows)


def eastmoney_prices(blob):
    payload = json.loads(blob)
    data = payload["data"]
    if payload["rc"] != 0 or (data["market"], data["code"], data["name"]) != (100, "KS11", "韩国KOSPI"):
        raise DataError("Eastmoney KOSPI 종목 불일치")
    rows = []
    for line in data["klines"]:
        stamp, _, close = line.split(",")
        day = common.csv_date(stamp)
        rows.append((day, published_price(close, "Eastmoney KOSPI", day)))
    return common.ordered_series(rows)


def ecos_prices(blob):
    rows = []
    for row in common.csv_records(blob, ("date", "kospi")):
        day = common.csv_date(row["date"])
        if FIRST_DAY <= day <= LAST_DAY:
            rows.append((day, published_price(row["kospi"], "ECOS KOSPI", day)))
    return common.ordered_series(rows)


def month_ends(prices):
    ends = {day.isoformat()[:7]: day for day in sorted(prices)}
    if tuple(ends) != MONTHS:
        raise DataError("KOSPI 대상 월 누락 또는 범위 불일치")
    return ends


def known_non_session(day, observed):
    if day == LABOUR_DAY_2000:
        return observed.keys() == {"naver"}
    if day in EASTMONEY_HOLIDAYS:
        return observed.keys() == {"eastmoney"}
    if day >= SATURDAY_CLOSURE and day.weekday() == 5:
        return observed.keys() == {"ecos_mirror"}
    return False


def reconcile(yahoo, naver, ecos_mirror, eastmoney=None):
    sources = dict(yahoo=yahoo, naver=naver, ecos_mirror=ecos_mirror)
    if eastmoney is not None:
        sources["eastmoney"] = eastmoney
    for name, rows in sources.items():
        if not rows or min(rows) != FIRST_SESSION or max(rows) != LAST_SESSION:
            raise DataError(f"{name}: 첫 거래일 또는 마지막 거래일 불일치")
        month_ends({day: value for day, value in rows.items() if value is not None})
    prices, differences = {}, []
    stats = Counter()
    for day in sorted(set().union(*sources.values())):
        observed = {name: rows[day] for name, rows in sources.items() if rows.get(day) is not None}
        if not observed:
            stats["yahoo_blank_non_sessions"] += 1
            continue
        if known_non_session(day, observed):
            stats["known_non_session_rows_excluded"] += 1
            differences.append({"date": str(day), "excluded": list(observed)})
            continue
        if (day in EASTMONEY_HOLIDAYS or day == LABOUR_DAY_2000 or day.weekday() == 6
                or (day.weekday() == 5 and day >= SATURDAY_CLOSURE)):
            raise DataError(f"{day}: 검증된 KRX 휴장일의 출처 불일치")
        # 네이버 거래일과 종가를 항상 대조하고, 단일 출처나 동수 대립은 확정하지 않는다.
        close, votes = Counter(observed.values()).most_common(1)[0]
        if naver.get(day) != close or votes < 2 or votes * 2 <= len(observed):
            raise DataError(f"{day}: KOSPI 거래일 또는 종가 대조 실패")
        prices[day] = close
        yahoo_close = yahoo.get(day)
        if yahoo_close == close:
            stats["yahoo_closes_accepted"] += 1
        else:
            key = "yahoo_sessions_filled" if yahoo_close is None else "yahoo_closes_corrected"
            stats[key] += 1
        if day.weekday() == 5:
            stats["saturday_sessions"] += 1
        if len(observed) != len(sources) or votes != len(sources):
            differences.append({
                "date": str(day), "agreed": [name for name, value in observed.items() if value == close],
                "disagreed": [name for name, value in observed.items() if value != close],
                "missing": sorted(sources.keys() - observed.keys()),
            })
    months = month_ends(prices)
    naver_months = month_ends({day: value for day, value in naver.items() if day != LABOUR_DAY_2000})
    if months != naver_months or any(prices[day] != naver[day] for day in months.values()):
        raise DataError("KOSPI 월말 날짜 또는 종가 대조 실패")
    yahoo_months = month_ends({day: value for day, value in yahoo.items() if value is not None})
    stats["monthly_matches_naver"] = len(months)
    stats["yahoo_month_ends_agreed"] = sum(yahoo_months[month] == day and yahoo[day] == prices[day]
                                          for month, day in months.items())
    return prices, months, stats, differences


def episode_metrics(prices, years, *, include_return=False):
    window = [(day, close) for day, close in prices.items() if years[0] <= day.year <= years[1]]
    high = worst = 0
    peak = trough = None
    for day, close in window:
        if close > high:
            high_day, high = day, close
        drawdown = close / high - 1
        if drawdown < worst:
            peak, trough, worst = high_day, day, drawdown
    if peak is None:
        raise DataError("KOSPI 역사 구간 낙폭 검증 실패")
    stats = {"peak_date": str(peak), "trough_date": str(trough), "drawdown_pct": float(round(worst * 100, 6))}
    if include_return:
        first_day, first_close = window[0]
        last_day, last_close = window[-1]
        stats.update(first_date=str(first_day), last_date=str(last_day),
                     period_return_pct=round((last_close / first_close - 1) * 100))
    return stats


def make_outputs(blobs, attempts):
    eastmoney = (eastmoney_prices(blobs["eastmoney"])
                 if attempts["eastmoney"]["reason"] == "validation_source" else None)
    prices, months, stats, differences = reconcile(
        yahoo_prices(blobs["yahoo"]), naver_prices(blobs["naver"]), ecos_prices(blobs["ecos_mirror"]), eastmoney,
    )
    junk = common.oas_series(blobs[common.US_JUNK])
    junk_dates = tuple(junk)
    if not junk_dates or junk_dates[-1] < LAST_SESSION:
        raise DataError("미국 확정 정크 스프레드의 대상 기간 끝 자료 부족")
    monthly, audit = [], []
    for day in months.values():
        observed, spread = common.latest_before(junk, junk_dates, day)
        row = (day, prices[day], spread)
        monthly.append(row)
        audit.append((*row, observed, (day - observed).days))
    checks = {key: stats[key] for key in sorted(COUNT_FIELDS)}
    checks.update(
        months=len(monthly), trading_days=len(prices), first_session=str(next(iter(prices))),
        last_session=str(next(reversed(prices))), first_month_end=str(monthly[0][0]),
        last_month_end=str(monthly[-1][0]),
        historical_drawdowns={
            name: episode_metrics(prices, years, include_return=name == "recent_volatility")
            for name, years in EPISODES.items()
        },
    )
    columns = ("date", "kospi", "junk_spread")
    outputs = {
        "kospi_daily.csv": common.make_csv(("date", "kospi"), prices.items()),
        "monthly.csv": common.make_csv(columns, monthly),
        "monthly_audit.csv": common.make_csv((*columns, "junk_observed_date", "junk_days_before"), audit),
        "checks_detail.json": common.json_bytes({"source_disagreements": differences}),
    }
    return outputs, checks


def source_reason(name, status, body):
    if status is None:
        return "transport_error"
    if status in {401, 403, 429}:
        return "access_restricted"
    if status != 200:
        return "http_error"
    if name in TR_EVIDENCE:
        reason, *markers = TR_EVIDENCE[name]
        if not all(marker.encode() in body for marker in markers):
            raise DataError("KOSPI TR 탐색 응답 변경: 자료 범위 확인 필요")
        # 알려진 안내 페이지가 다운로드나 접근 상태를 바꿨는지 검토한 후에만 가격지수로 확정한다.
        return reason
    if name in REFERENCE_SOURCES:
        return "reference_document"
    return "validation_source"


def raw_path(name, run_id):
    return (RAW / f"{name}_{run_id}.{SOURCES[name][1]}").as_posix()


def output_paths(run_id):
    return {
        **{name: (VERSIONS / run_id / name).as_posix() for name in OUTPUT_NAMES},
        "checks_detail.json": (LOCAL / run_id / "checks_detail.json").as_posix(),
    }


def require_fields(obj, fields):
    if not isinstance(obj, dict) or obj.keys() != set(fields):
        raise DataError("공개 매니페스트 허용 필드 불일치")


def validate_checks(checks):
    require_fields(checks, COUNT_FIELDS | DATE_FIELDS | {"historical_drawdowns"})
    for key in COUNT_FIELDS:
        if type(checks[key]) is not int or not 0 <= checks[key] <= (LAST_DAY - FIRST_DAY).days + 1:
            raise DataError("공개 매니페스트 건수 범위 오류")
    zero_counts = ("missing_months", "nonfinite_closes", "negative_closes", "zero_closes")
    if (any(checks[key] != 0 for key in zero_counts)
            or checks["months"] != len(MONTHS) or checks["monthly_matches_naver"] != len(MONTHS)
            or checks["yahoo_month_ends_agreed"] > len(MONTHS)
            or not 0 < checks["saturday_sessions"] <= checks["yahoo_sessions_filled"]
            or checks["trading_days"] != sum(checks[key] for key in (
                "yahoo_closes_accepted", "yahoo_closes_corrected", "yahoo_sessions_filled"))):
        raise DataError("공개 매니페스트 검증 건수 불일치")
    session, end_session, first_end, last_end = (
        common.csv_date(checks[key]) for key in ("first_session", "last_session", "first_month_end", "last_month_end")
    )
    if (session, end_session, last_end) != (FIRST_SESSION, LAST_SESSION, LAST_SESSION) or not (
        FIRST_SESSION <= first_end < date(1997, 2, 1)
    ):
        raise DataError("공개 매니페스트 거래일 범위 불일치")
    episodes = checks["historical_drawdowns"]
    require_fields(episodes, EPISODES)
    for name, episode in episodes.items():
        fields = {"peak_date", "trough_date", "drawdown_pct"}
        recent = name == "recent_volatility"
        require_fields(episode, fields | ({"first_date", "last_date", "period_return_pct"} if recent else set()))
        peak = common.csv_date(episode["peak_date"])
        trough = common.csv_date(episode["trough_date"])
        year_from, year_to = EPISODES[name]
        drawdown = episode["drawdown_pct"]
        if (not year_from <= peak.year <= trough.year <= year_to or not FIRST_SESSION <= peak < trough <= LAST_SESSION
                or type(drawdown) not in (int, float) or not -100 < drawdown < 0 or not math.isfinite(drawdown)):
            raise DataError("공개 매니페스트 역사 구간 낙폭 통계 오류")
        if recent:
            first = common.csv_date(episode["first_date"])
            last = common.csv_date(episode["last_date"])
            change = episode["period_return_pct"]
            if first.year != year_from or last != LAST_SESSION or not first <= peak < trough <= last or (
                type(change) is not int or not -100 <= change <= 1000
            ):
                raise DataError("공개 매니페스트 최근 구간 수익률 통계 오류")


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
            or type(manifest["rules_version"]) is not int or manifest["rules_version"] != RULES_VERSION):
        raise DataError("공개 매니페스트 생성 시간·미국 입력·규칙 버전 오류")
    if common.json_bytes(manifest["metadata"]) != common.json_bytes(METADATA):
        raise DataError("공개 매니페스트 메타데이터 오류")
    sources = manifest["sources"]
    require_fields(sources, SOURCES)
    paths = {common.US_MANIFEST, common.US_JUNK}
    for name, (url, _) in SOURCES.items():
        attempt = sources[name]
        require_fields(attempt, {"url", "http_status", "reason"})
        status, reason = attempt["http_status"], attempt["reason"]
        if (attempt["url"] != url or not isinstance(reason, str) or reason not in REASONS
                or (status is not None and (type(status) is not int or not 100 <= status <= 599))
                or (status is None) != (reason == "transport_error")):
            raise DataError("공개 매니페스트 출처 상태 오류")
        if status is not None:
            paths.add(raw_path(name, run_id))
    require_fields(manifest["inputs"], paths)
    require_fields(manifest["outputs"], output_paths(run_id).values())
    hashes = (manifest["script_sha256"], *manifest["inputs"].values(), *manifest["outputs"].values())
    if any(not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value) for value in hashes):
        raise DataError("공개 매니페스트 SHA-256 형식 오류")
    if manifest["inputs"][common.US_MANIFEST] != US_MANIFEST_SHA256:
        raise DataError("공개 매니페스트 미국 확정본 SHA-256 불일치")
    # 필드·형식 검증과 별개로 직렬화된 전체 JSON에서 지수 수준값 형태를 차단한다.
    blob = common.json_bytes(manifest)
    if RAW_LEVEL_RE.search(blob.decode()):
        raise DataError("공개 매니페스트 지수 원값 패턴 검출")
    validate_checks(manifest["checks"])
    return blob


def verified_us_inputs(root):
    blob = common.checked_bytes(root, common.US_MANIFEST, US_MANIFEST_SHA256)
    manifest = json.loads(blob)
    if manifest["run_id"] != common.US_RUN:
        raise DataError("미국 확정 입력 실행 ID 불일치")
    junk = common.checked_bytes(root, common.US_JUNK, manifest["outputs"][common.US_JUNK]["sha256"])
    return {common.US_MANIFEST: blob, common.US_JUNK: junk}


def collect(root, run_id, sources, inputs, attempts, detail):
    with ThreadPoolExecutor(max_workers=6) as pool:
        responses = list(pool.map(fetch, (url for url, _ in sources.values())))
    blobs = {}
    for (name, (url, _)), response in zip(sources.items(), responses, strict=True):
        detail[name] = {"url": url, "http_status": response.status,
                        "content_type": response.content_type, "transport_error": response.error}
        if response.body is not None:
            path = raw_path(name, run_id)
            common.write_new(root / path, response.body)
            inputs[path] = common.sha256(response.body)
        blobs[name] = response.body
    for name, body in blobs.items():
        status = detail[name]["http_status"]
        attempts[name] = {"url": sources[name][0], "http_status": status,
                          "reason": source_reason(name, status, body)}
    return blobs


def check_tr_sources(attempts):
    required = ("tri_krx_index", "tri_krx_api_catalog", "tri_base_date_report", "tri_launch_coverage")
    if any(attempts[name]["reason"] != TR_EVIDENCE[name][0] for name in required):
        raise DataError("KOSPI TR 공식 정의·공개 범위 확인 실패")
    if all(attempts[name]["http_status"] is None for name in TR_SOURCES.keys() - set(required)):
        raise DataError("KOSPI TR 공개 일별 자료 탐색 응답 미확보")


def check_price_sources(attempts):
    required = ("yahoo", "naver", "ecos_mirror")
    if any(attempts[name]["reason"] != "validation_source" for name in required):
        raise DataError("KOSPI 가격지수 필수 대조 출처 미확보")


def prepare(root, run_id, created):
    if not common.RUN_ID_RE.fullmatch(run_id):
        raise DataError("실행 ID 형식 오류")
    for directory in (RAW, VERSIONS, MANIFESTS, LOCAL):
        (root / directory).mkdir(parents=True, exist_ok=True)
    local = root / LOCAL / run_id
    version = root / VERSIONS / run_id
    manifest_path = root / MANIFESTS / f"{run_id}.json"
    if version.exists() or manifest_path.exists():
        raise DataError("이미 존재하는 KOSPI 실행 ID")
    local.mkdir()
    requests, attempts = {}, {}
    try:
        blobs = verified_us_inputs(root)
        inputs = {rel: common.sha256(blob) for rel, blob in blobs.items()}
        collect(root, run_id, TR_SOURCES, inputs, attempts, requests)
        check_tr_sources(attempts)
        blobs.update(collect(root, run_id, PRICE_SOURCES, inputs, attempts, requests))
        collect(root, run_id, REFERENCE_SOURCES, inputs, attempts, requests)
        check_price_sources(attempts)
        outputs, checks = make_outputs(blobs, attempts)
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
        common.write_new(root / paths["checks_detail.json"], outputs["checks_detail.json"])
        with TemporaryDirectory(dir=version.parent, prefix=".staging-") as staging:
            staged = Path(staging) / run_id
            staged.mkdir()
            for name in OUTPUT_NAMES:
                common.write_new(staged / name, outputs[name])
            staged.rename(version)
        common.publish_manifest(manifest_path, manifest_blob)
    except INPUT_ERRORS as exc:
        common.write_new(local / "failure.json", common.json_bytes({
            "requests": requests, "attempts": attempts, "failure": str(exc),
        }))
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
    attempts = manifest["sources"]
    for name, attempt in attempts.items():
        status = attempt["http_status"]
        if status is not None:
            rel = raw_path(name, run_id)
            blobs[name] = common.checked_bytes(root, rel, manifest["inputs"][rel])
        if attempt["reason"] != source_reason(name, status, blobs.get(name)):
            raise DataError("저장된 출처 상태와 매니페스트 불일치")
    check_tr_sources(attempts)
    check_price_sources(attempts)
    for rel, digest in manifest["outputs"].items():
        common.checked_bytes(root, rel, digest)
    return manifest, blobs


def rebuild(root, run_id):
    manifest, blobs = load_run(root, run_id)
    outputs, checks = make_outputs(blobs, manifest["sources"])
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
            rebuild(ROOT, args.rebuild)
            print(f"{args.rebuild}: CSV 3개·진단 재생성 SHA-256 및 통계 일치")
        elif args.verify:
            manifests = sorted((ROOT / MANIFESTS).glob("*.json"))
            if not manifests:
                raise DataError("확정 KOSPI 실행 없음")
            for path in manifests:
                load_run(ROOT, path.stem)
                print(f"{path.stem}: 저장된 입력·출력 SHA-256 일치")
        else:
            now = datetime.now(timezone.utc)
            run_id = now.strftime("%Y%m%dT%H%M%SZ")
            print(f"{run_id}: KOSPI 데이터 준비 시작", flush=True)
            checks = prepare(ROOT, run_id, now)["checks"]
            print(f"{run_id}: KOSPI {checks['months']}개월, {checks['trading_days']}거래일 확정")
    except INPUT_ERRORS:
        print("KOSPI 준비 또는 검증 실패. 준비 실패 상세는 data/local/kospi/에 보관합니다.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
