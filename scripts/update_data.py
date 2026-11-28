#!/usr/bin/env python3
"""여분비율(Redundancy Ratio, RR) 데이터 갱신 스크립트.

작업지시서 4~6번 단계를 한 번에 실행한다.
  4. 정크 스프레드(ICE BofA US High Yield OAS, FRED: BAMLH0A0HYM2) 최신화
  5. S&P 500 총수익 지수(Yahoo Finance ^SP500TR) 수집
  6. 두 데이터를 월말 기준으로 맞춘 monthly.csv 생성

사용법
  python3 scripts/update_data.py                  # 내려받기 + 가공 (평소 "데이터 갱신")
  python3 scripts/update_data.py --rebuild RUN_ID # 저장된 원본만으로 다시 만들어 당시 결과와 비교
  python3 scripts/update_data.py --rebuild all    # 성공한 모든 실행을 재현 확인
  python3 scripts/update_data.py --verify         # 저장된 원본·버전·기록 점검만

종료 코드
  0 성공 / 1 오류(저장 실패, 재현 실패, 훼손 발견 등) / 2 PM 확인이 필요해서 멈춤 /
  3 다른 갱신이 실행 중

원칙
  - 원본(data/raw) 파일은 수정하지 않는다. 새로 받은 파일은 새 이름으로 저장한다.
  - 가공 결과는 준비 폴더(data/processed/.staging)에서 모두 만들고 검증한 뒤에 확정한다.
    확정 표시는 매니페스트(data/manifests/RUN_ID.json)다. 매니페스트가 없는 실행은 미완료다.
  - 확정 순서: FRED 스냅샷 → 버전 폴더 → 매니페스트(확정) → 업데이트 로그.
    최신 자료는 가장 최근 매니페스트의 버전 폴더에서 읽는다.
    중간에 끊기면 다음 실행이 처음에 미완료 흔적을 data/local/incomplete 로 옮기고,
    쓰이지 않은 FRED 스냅샷은 data/raw/fred_rejected 로 옮긴 뒤 진행한다(복구 기록 남김).
  - 매 실행 전 모든 확정 실행의 입력·출력 파일을 매니페스트의 SHA-256과 대조한다.
    빠지거나 달라진 파일이 있으면 경로를 알리고 멈춘다.
  - 결측/오류는 임의로 보정하지 않는다. 결측은 빈 칸 그대로 둔다.
  - 업로드되는 기록(매니페스트, 업데이트 로그)에는 지수·스프레드 값을 쓰지 않는다.
    값이 들어간 상세 내용은 data/local/runs/RUN_ID/ (업로드 안 함)에 둔다.

표준 라이브러리만 사용한다(추가 설치 불필요).
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import decimal
import fcntl
import hashlib
import html
import io
import json
import math
import os
import re
import shutil
import sys
import time
import traceback
import urllib.request
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path

# ---------------------------------------------------------------------------
# 경로와 설정
# ---------------------------------------------------------------------------
ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "data" / "raw"
HISTORY_FILE = RAW / "BAMLH0A0HYM2_history.csv"
# PM이 제공한 원본(1996-12-31 ~ 2026-04-02)의 SHA-256. 원본이 바뀌면 멈춘다.
HISTORY_SHA256 = "51b546aaa3718ef0d477d57467c80e307e1294102f59cad808e8cd224c6fb1b3"

FRED_DIR = RAW / "fred"                    # 확정 실행에 쓰인 FRED 스냅샷
FRED_PENDING_DIR = RAW / "fred_pending"    # 이번 실행 중인 FRED 스냅샷(확정 전 임시 위치)
FRED_REJECTED_DIR = RAW / "fred_rejected"  # 쓰이지 않은 FRED 스냅샷(대조 실패·멈춤·오류, 검토용)
YAHOO_DIR = RAW / "yahoo"
DAMODARAN_DIR = RAW / "damodaran"

PROCESSED = ROOT / "data" / "processed"
VERSIONS = PROCESSED / "versions"
STAGING = PROCESSED / ".staging"           # 확정 전 준비 위치
MANIFESTS = ROOT / "data" / "manifests"
UPDATE_LOG = ROOT / "data" / "update_log.csv"

LOCAL = ROOT / "data" / "local"            # 업로드하지 않는 로컬 전용 기록
LOCAL_RUNS = LOCAL / "runs"                # 멈춤·오류 상세(값 포함 가능)
INCOMPLETE = LOCAL / "incomplete"          # 끊긴 실행의 흔적 보관
LOCK_FILE = LOCAL / "update.lock"

FRED_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=BAMLH0A0HYM2"
YAHOO_URL = ("https://query1.finance.yahoo.com/v8/finance/chart/{sym}"
             "?period1=0&period2={p2}&interval=1d&events=history")
DAMODARAN_URL = ("https://pages.stern.nyu.edu/~adamodar/New_Home_Page/"
                 "datafile/histretSP.html")

JUNK_TOLERANCE = Decimal("0.05")  # 겹치는 구간 허용 차이(%p). 초과 시 멈추고 PM에게 질문(정확한 소수 비교)
SP_REVISION_TOLERANCE = 1e-9 # S&P 과거값이 이전 버전과 달라지면 멈춤(소수 2자리 기준 동일해야 함)
START_MONTH = (1997, 1)      # monthly.csv 시작 월
EXPECTED_SP_FIRST = dt.date(1988, 1, 4)  # Yahoo ^SP500TR 첫 거래일. 바뀌면 멈춤
YAHOO_DAILY_CUTOFF = dt.time(18)  # 미국 동부 시각, 마감 후 자료 반영 유예 포함
JUNK_MAX_LAG_DAYS = 5        # 월말 신호에 쓴 정크 스프레드 관측일이 이보다 오래되면 경고
DAILY_MOVE_WARN = 0.15       # S&P TR 하루 변동이 ±15%를 넘으면 경고
DAMODARAN_WARN_PP = 1.0      # 연간 수익률이 Damodaran과 1%p 넘게 다르면 경고(공식 자료로 확인할 것)
DAMODARAN_FIRST_YEAR = 1989  # 비교가 시작되는 해(Yahoo 1988-01-04 시작 → 1988년 말 대비 1989년부터)

# FRED 숫자 형식: 유한한 일반 소수만 허용(NaN, inf, 지수 표기 거부)
FRED_NUMBER_RE = re.compile(r"-?\d+(\.\d+)?")
# 업로드되는 기록에 지수 값처럼 보이는 숫자(정수부 3자리 이상 + 소수부)가 있으면 막는다.
# S&P 500 TR은 1988년 이후 모두 100 이상이고 소수 2자리로 표기된다.
PUBLIC_NUMBER_RE = re.compile(r"(?<![\w.])\d{3,}\.\d+")

# 가공 규칙 버전. 규칙을 바꾸면 올리고, 옛 실행은 --rebuild 때 당시 규칙으로 재현한다.
#   1: 최초(2026-11-28)
#   2: S&P TR의 가장 최근 거래일은 잠정치로 보고 제외(다음 거래일 자료가 생기면 포함).
#      Yahoo가 장 마감 몇 시간 뒤에도 마지막 날 값을 고치는 경우가 있었음(2026-11-27).
# (2026-11-28 리뷰 반영 수정은 점검·멈춤 조건과 저장 방식만 바꿨고, 정상 자료의 출력은
#  바꾸지 않으므로 규칙 버전을 올리지 않았다. 옛 실행 재현으로 확인함.)
RULES_VERSION = 2

_sleep = time.sleep  # 시험에서 바꿔 끼울 수 있게 분리


class StopForPM(Exception):
    """PM 판단이 필요해서 멈춰야 하는 상황.

    public: 업로드되는 로그에 남겨도 되는 설명(날짜·건수·종류만, 값 없음)
    detail: 값이 들어갈 수 있는 상세(로컬 파일과 화면에만)
    """

    def __init__(self, code: str, public: str, detail: str = ""):
        super().__init__(public)
        self.code, self.public, self.detail = code, public, detail


class LockBusy(Exception):
    """다른 갱신이 실행 중."""


def checkpoint(name: str):
    """저장 단계 표시. 평소에는 아무 일도 하지 않는다.
    시험(tests/)에서 이 함수를 바꿔 끼워 특정 단계의 저장 실패를 흉내 낸다."""


# ---------------------------------------------------------------------------
# 공용 도우미
# ---------------------------------------------------------------------------
def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def sha256_file(p: Path) -> str:
    return sha256_bytes(p.read_bytes())


def rel(p: Path) -> str:
    return Path(os.path.abspath(p)).relative_to(ROOT).as_posix()


def utc_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0)


def to_us_eastern(utc: dt.datetime) -> dt.datetime:
    """UTC → 미국 동부 현지 시각(naive). tzdata가 없는 환경을 위해 DST 규칙(2007~)을 직접 계산."""
    utc = utc.replace(tzinfo=None)
    y = utc.year

    def nth_sunday(month: int, n: int) -> dt.date:
        d = dt.date(y, month, 1)
        d += dt.timedelta(days=(6 - d.weekday()) % 7)
        return d + dt.timedelta(weeks=n - 1)

    dst_start_utc = dt.datetime.combine(nth_sunday(3, 2), dt.time(7))  # 02:00 EST
    dst_end_utc = dt.datetime.combine(nth_sunday(11, 1), dt.time(6))   # 02:00 EDT
    offset = -4 if dst_start_utc <= utc < dst_end_utc else -5
    return utc + dt.timedelta(hours=offset)


def fetch(url: str, user_agent: str | None, tries: int = 3) -> bytes:
    headers = {"User-Agent": user_agent} if user_agent else {}
    last = None
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers),
                                        timeout=60) as r:
                if r.status != 200:
                    raise RuntimeError(f"HTTP {r.status}")
                return r.read()
        except Exception as e:  # 네트워크 오류 재시도
            last = e
            _sleep(3 * (i + 1))
    raise RuntimeError(f"내려받기 실패: {url} ({last})")


def last_weekday_of_month(y: int, m: int) -> dt.date:
    d = (dt.date(y + (m == 12), m % 12 + 1, 1) - dt.timedelta(days=1))
    while d.weekday() > 4:
        d -= dt.timedelta(days=1)
    return d


def month_end(y: int, m: int) -> dt.date:
    return dt.date(y + (m == 12), m % 12 + 1, 1) - dt.timedelta(days=1)


def easter(y: int) -> dt.date:
    a, b, c = y % 19, y // 100, y % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    day = ((h + l - 7 * m + 114) % 31) + 1
    return dt.date(y, month, day)


# ---------------------------------------------------------------------------
# 독립 거래소 달력(NYSE). Yahoo 자료와 별개로 규칙에서 계산한다.
# ---------------------------------------------------------------------------
# 정기 휴일 규칙 밖의 임시 휴장(1988년 이후). 새 임시 휴장이 생기면 자료와 맞지 않아 멈추므로,
# 원인을 확인한 뒤 여기에 추가한다.
NYSE_SPECIAL_CLOSURES = {
    dt.date(1994, 4, 27): "Nixon 전 대통령 장례",
    dt.date(2001, 9, 11): "9·11", dt.date(2001, 9, 12): "9·11",
    dt.date(2001, 9, 13): "9·11", dt.date(2001, 9, 14): "9·11",
    dt.date(2004, 6, 11): "Reagan 전 대통령 장례",
    dt.date(2007, 1, 2): "Ford 전 대통령 장례",
    dt.date(2012, 10, 29): "허리케인 샌디", dt.date(2012, 10, 30): "허리케인 샌디",
    dt.date(2018, 12, 5): "G.H.W. Bush 전 대통령 장례",
    dt.date(2025, 1, 9): "Carter 전 대통령 장례",
}


def _nth_weekday(y: int, m: int, wd: int, n: int) -> dt.date:
    d = dt.date(y, m, 1)
    d += dt.timedelta(days=(wd - d.weekday()) % 7)
    return d + dt.timedelta(weeks=n - 1)


def _last_weekday_named(y: int, m: int, wd: int) -> dt.date:
    d = month_end(y, m)
    while d.weekday() != wd:
        d -= dt.timedelta(days=1)
    return d


def _observed(d: dt.date, saturday_to_friday: bool = True) -> dt.date | None:
    if d.weekday() == 5:
        return d - dt.timedelta(days=1) if saturday_to_friday else None
    if d.weekday() == 6:
        return d + dt.timedelta(days=1)
    return d


def nyse_holidays(y: int) -> dict[dt.date, str]:
    """NYSE 정기 휴일(평일에 쉬는 날). 신정이 토요일이면 전날 금요일은 쉬지 않는다."""
    h = {
        _observed(dt.date(y, 1, 1), saturday_to_friday=False): "New Year's Day",
        _nth_weekday(y, 2, 0, 3): "Washington's Birthday",
        easter(y) - dt.timedelta(days=2): "Good Friday",
        _last_weekday_named(y, 5, 0): "Memorial Day",
        _observed(dt.date(y, 7, 4)): "Independence Day",
        _nth_weekday(y, 9, 0, 1): "Labor Day",
        _nth_weekday(y, 11, 3, 4): "Thanksgiving",
        _observed(dt.date(y, 12, 25)): "Christmas",
    }
    if y >= 1998:
        h[_nth_weekday(y, 1, 0, 3)] = "Martin Luther King Jr. Day"
    if y >= 2022:
        h[_observed(dt.date(y, 6, 19))] = "Juneteenth"
    h.pop(None, None)
    return h


def nyse_closed_reason(d: dt.date) -> str | None:
    if d.weekday() > 4:
        return "주말"
    return nyse_holidays(d.year).get(d) or NYSE_SPECIAL_CLOSURES.get(d)


def nyse_trading_days(lo: dt.date, hi: dt.date) -> list[dt.date]:
    out, d = [], lo
    while d <= hi:
        if nyse_closed_reason(d) is None:
            out.append(d)
        d += dt.timedelta(days=1)
    return out


def latest_expected_session(as_of: dt.datetime) -> dt.date:
    day = as_of.date()
    if as_of.time() < YAHOO_DAILY_CUTOFF:
        day -= dt.timedelta(days=1)
    while nyse_closed_reason(day) is not None:
        day -= dt.timedelta(days=1)
    return day


def write_csv_bytes(header: list[str], rows: list[list[str]]) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(header)
    w.writerows(rows)
    return buf.getvalue().encode("utf-8")


def redact_public(text: str) -> str:
    """업로드되는 기록에 들어갈 문장에서 지수 값처럼 보이는 숫자를 가린다."""
    return PUBLIC_NUMBER_RE.sub("[값 생략]", text)


# ---------------------------------------------------------------------------
# 정크 스프레드
# ---------------------------------------------------------------------------
def parse_fred_csv(b: bytes, name: str) -> dict[dt.date, str]:
    try:
        text = b.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise StopForPM("fred_format", f"{name}: UTF-8 텍스트가 아님")
    rows = list(csv.reader(io.StringIO(text)))
    if not rows:
        raise StopForPM("fred_empty", f"{name}: 빈 파일")
    if [c.strip() for c in rows[0]] != ["observation_date", "BAMLH0A0HYM2"]:
        raise StopForPM("fred_format", f"{name}: 머리글이 예상과 다름",
                        f"머리글: {rows[0][:5]}")
    out: dict[dt.date, str] = {}
    for i, r in enumerate(rows[1:], start=2):
        if not r:
            continue
        if len(r) != 2:
            raise StopForPM("fred_format", f"{name}: {i}번째 줄 형식이 이상함(열 {len(r)}개)",
                            f"{i}번째 줄: {r}")
        try:
            d = dt.date.fromisoformat(r[0].strip())
        except ValueError:
            raise StopForPM("fred_format", f"{name}: {i}번째 줄 날짜를 읽을 수 없음",
                            f"{i}번째 줄 날짜: {r[0]!r}")
        v = r[1].strip()
        if v == ".":       # FRED 구형 결측 표기
            v = ""
        if v and not FRED_NUMBER_RE.fullmatch(v):
            raise StopForPM("fred_format", f"{name}: {d} 값이 일반 소수가 아님(NaN·무한대 등)",
                            f"{d} 값: {v!r}")
        if d in out:
            raise StopForPM("fred_format", f"{name}: 날짜 중복 {d}")
        out[d] = v
    if not out:
        raise StopForPM("fred_empty", f"{name}: 자료 행이 없음")
    return out


def merge_junk(history: dict[dt.date, str],
               snapshots: list[tuple[str, dict[dt.date, str]]]):
    """history 위에 FRED 스냅샷을 시간순으로 이어 붙인다.

    - 겹치는 날짜는 기존 값(먼저 들어온 값)을 유지하고, 새 값과 대조만 한다.
    - 차이 > 0.05%p(정확한 소수 비교), 빈 값 불일치, 겹치는 구간 안의 날짜 불일치,
      이어지는 틈이 있으면 멈춘다.
    """
    merged = {d: (v, "history") for d, v in history.items()}
    checks = []
    for name, snap in snapshots:
        if not snap:
            raise StopForPM("fred_empty", f"{name}: 자료 행이 없음")
        base_max = max(merged)
        overlap = sorted(d for d in snap if d in merged)
        snap_in_range = [d for d in snap if d <= base_max]
        info = {"snapshot": name, "snapshot_first": str(min(snap)), "snapshot_last": str(max(snap)),
                "overlap_days": len(overlap)}
        if not overlap:
            raise StopForPM("fred_gap", f"{name}: 기존 데이터(~{base_max})와 겹치는 날짜가 없음. "
                            "틈이 생길 수 있어 멈춤")
        o_first = overlap[0]
        base_dates_in_range = [d for d in merged if o_first <= d <= base_max]
        only_base = sorted(set(base_dates_in_range) - set(snap))
        only_snap = sorted(set(snap_in_range) - set(merged))
        diffs, blank_mismatch = [], []
        n_both = 0
        for d in overlap:
            a, b = merged[d][0], snap[d]
            if a and b:
                n_both += 1
                diff = Decimal(b) - Decimal(a)
                if diff != 0:
                    diffs.append((d, a, b, diff))
            elif bool(a) != bool(b):
                blank_mismatch.append((d, a, b))
        over = [x for x in diffs if abs(x[3]) > JUNK_TOLERANCE]
        info.update({
            "overlap_first": str(o_first), "overlap_last": str(overlap[-1]),
            "overlap_both_valued": n_both,
            "days_with_any_difference": len(diffs),
            "max_abs_difference_pp": float(max((abs(x[3]) for x in diffs), default=Decimal(0))),
            "days_over_tolerance": len(over),
            "blank_mismatch_days": len(blank_mismatch),
            "dates_only_in_existing": len(only_base),
            "dates_only_in_snapshot": len(only_snap),
        })
        checks.append(info)
        public, detail = [], []
        if over:
            public.append(f"0.05%p 초과 차이 {len(over)}일(첫 날 {over[0][0]})")
            detail.append("0.05%p 초과 차이: " + ", ".join(
                f"{d} 기존 {a} / 새 {b} (차이 {x:+})" for d, a, b, x in over[:20]))
        if blank_mismatch:
            public.append(f"한쪽만 빈 값 {len(blank_mismatch)}일: "
                          f"{[str(x[0]) for x in blank_mismatch[:10]]}")
            detail.append("한쪽만 빈 값: " + ", ".join(
                f"{d} 기존 {a!r} / 새 {b!r}" for d, a, b in blank_mismatch[:20]))
        if only_base or only_snap:
            msg = (f"겹치는 구간의 날짜 목록 불일치: 기존에만 {[str(x) for x in only_base[:10]]}, "
                   f"새 자료에만 {[str(x) for x in only_snap[:10]]}")
            public.append(msg)
            detail.append(msg)
        if public:
            raise StopForPM("fred_mismatch", f"{name} 대조 실패 - " + "; ".join(public),
                            "\n".join(detail))
        for d in sorted(snap):
            if d > base_max:
                merged[d] = (snap[d], f"fred:{name}")
    return merged, checks


# ---------------------------------------------------------------------------
# S&P 500 총수익 지수
# ---------------------------------------------------------------------------
def parse_yahoo(b: bytes, name: str, cutoff: dt.datetime,
                expect_symbol: str) -> tuple[dict[dt.date, float], dict]:
    """Yahoo chart JSON → {날짜: 종가}. cutoff(미국 동부 시각) 이후 끝나지 않은 날은 제외.

    종목 기호·통화·시간대, 값의 형식, 끝난 거래일의 빈 종가를 확인하고 이상하면 멈춘다.
    """
    try:
        j = json.loads(b)
    except (ValueError, UnicodeDecodeError):
        raise StopForPM("yahoo_format", f"{name}: JSON 형식이 아님")
    chart = j.get("chart") if isinstance(j, dict) else None
    if not isinstance(chart, dict):
        raise StopForPM("yahoo_format", f"{name}: chart 항목이 없음")
    if chart.get("error"):
        raise StopForPM("yahoo_error", f"{name}: Yahoo가 오류를 돌려줌",
                        f"Yahoo 오류: {chart['error']}")
    try:
        res = chart["result"][0]
        meta = res["meta"]
        ts = res.get("timestamp") or []
        closes = res["indicators"]["quote"][0]["close"]
    except (KeyError, IndexError, TypeError):
        raise StopForPM("yahoo_format", f"{name}: 응답 구조가 예상과 다름")
    sym = meta.get("symbol")
    if sym != expect_symbol:
        raise StopForPM("yahoo_symbol", f"{name}: 종목 기호가 {expect_symbol}이 아님",
                        f"응답의 종목 기호: {sym!r}")
    if meta.get("currency") != "USD" or meta.get("exchangeTimezoneName") != "America/New_York":
        raise StopForPM("yahoo_meta", f"{name}: 통화/시간대가 예상(USD, America/New_York)과 다름",
                        f"응답의 통화/시간대: {meta.get('currency')!r}, {meta.get('exchangeTimezoneName')!r}")
    if not isinstance(closes, list) or len(ts) != len(closes):
        raise StopForPM("yahoo_format", f"{name}: 날짜 수와 값 수가 다름")
    out: dict[dt.date, float] = {}
    nulls, dropped_live = [], []
    for t, c in zip(ts, closes):
        if not isinstance(t, int):
            raise StopForPM("yahoo_format", f"{name}: 시각 값이 정수가 아님")
        # 일봉 타임스탬프는 개장 시각(09:30 ET = 13:30/14:30 UTC) → UTC-5로 바꿔도 날짜는 같다
        d = (dt.datetime.fromtimestamp(t, dt.timezone.utc) - dt.timedelta(hours=5)).date()
        # 장 마감(16:00 ET) 후 여유를 두어 18:00 ET 전인 날은 미확정으로 보고 제외
        if dt.datetime.combine(d, YAHOO_DAILY_CUTOFF) > cutoff:
            dropped_live.append(str(d))
            continue
        if c is None:
            nulls.append(str(d))
            continue
        if isinstance(c, bool) or not isinstance(c, (int, float)) or not math.isfinite(c):
            raise StopForPM("yahoo_format", f"{name}: {d} 종가가 숫자가 아님")
        if c <= 0:
            raise StopForPM("yahoo_value", f"{name}: {d} 종가가 0 이하", f"{d} 종가 {c}")
        if d in out and abs(out[d] - c) > 1e-6:
            raise StopForPM("yahoo_value", f"{name}: 같은 날짜에 다른 값 {d}")
        out[d] = c
    if nulls:
        # 끝난 거래일의 종가가 비어 있으면 월말 날짜가 앞당겨질 수 있다 → 보정하지 않고 멈춘다
        raise StopForPM("yahoo_null", f"{name}: 끝난 거래일 {len(nulls)}일의 종가가 비어 있음: "
                        f"{nulls[:10]}")
    if not out:
        raise StopForPM("yahoo_empty", f"{name}: 끝난 거래일 자료가 없음")
    meta_out = {"symbol": sym, "rows": len(out), "null_close_days": nulls,
                "dropped_unfinished_days": dropped_live}
    return out, meta_out


def parse_damodaran(b: bytes) -> dict[int, float]:
    t = b.decode("latin-1")
    out = {}
    for row in re.findall(r"<tr.*?</tr>", t, flags=re.S | re.I):
        cells = [re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", c))).strip()
                 for c in re.findall(r"<t[dh].*?</t[dh]>", row, flags=re.S | re.I)]
        if len(cells) > 1 and re.fullmatch(r"\d{4}", cells[0]):
            try:
                out[int(cells[0])] = float(cells[1].replace("%", ""))
            except ValueError:
                pass
    return out


# ---------------------------------------------------------------------------
# 가공 본체 (내려받기와 분리: --rebuild 로 그대로 재현 가능)
# ---------------------------------------------------------------------------
def build(as_of: dt.datetime, fred_snapshots: list[Path], yahoo_raw: Path,
          gspc_raw: Path | None, damodaran_raw: Path | None, rules_version: int = RULES_VERSION,
          *, check_freshness: bool = False):
    """출력 파일 내용(bytes)과 요약을 만든다. 파일은 쓰지 않는다.

    warnings 는 업로드되는 매니페스트에 들어가므로 날짜·건수만 쓴다(값 없음).
    값이 필요한 상세는 checks_detail.json(업로드 제외)에 남긴다.
    """
    warnings: list[str] = []
    info: dict = {}      # 매니페스트(업로드됨)에 들어갈 요약: 날짜·개수·통계만, 지수값 없음
    detail: dict = {}    # 데이터 값이 들어간 상세 점검 결과(업로드 제외)

    # 4. 정크 스프레드 -----------------------------------------------------
    history = parse_fred_csv(HISTORY_FILE.read_bytes(), HISTORY_FILE.name)
    snaps = [(p.name, parse_fred_csv(p.read_bytes(), p.name)) for p in fred_snapshots]
    merged, junk_checks = merge_junk(history, snaps)
    junk_dates = sorted(merged)
    junk_rows = [[str(d), merged[d][0], merged[d][1]] for d in junk_dates]
    info["junk_overlap_checks"] = junk_checks

    # 5. S&P 500 TR ---------------------------------------------------------
    sp_raw, sp_meta = parse_yahoo(yahoo_raw.read_bytes(), yahoo_raw.name, as_of, "^SP500TR")
    if check_freshness:
        expected = latest_expected_session(as_of)
        received = max(sp_raw)
        if received != expected:
            raise StopForPM("sp_latest_date", f"S&P TR 최신 거래일이 기대 날짜와 다름: "
                            f"기대 {expected}, 자료 {received}. 제공 지연 또는 휴장 여부 확인 필요")
    # Yahoo는 float32 근삿값을 준다(소수 2자리 값 뒤에 긴 꼬리가 붙음). 공식 지수는 소수 2자리이므로 반올림.
    sp = {d: round(v, 2) for d, v in sp_raw.items()}
    max_round = max(abs(sp_raw[d] - sp[d]) / sp[d] for d in sp)
    sp_dates = sorted(sp)
    if rules_version >= 2:
        # 가장 최근 거래일은 잠정치 → 제외(원본 스냅샷에는 그대로 남아 있음)
        last = sp_dates.pop()
        del sp[last]
        sp_meta["provisional_last_day_excluded"] = str(last)
    if not sp_dates:
        raise StopForPM("yahoo_empty", f"{yahoo_raw.name}: 확정된 거래일 자료가 없음")
    if sp_dates[0] != EXPECTED_SP_FIRST:
        raise StopForPM("sp_start", f"{yahoo_raw.name}: 첫 거래일이 {EXPECTED_SP_FIRST}가 아니라 "
                        f"{sp_dates[0]}임")
    info["rules_version"] = rules_version
    info["sp500tr_source_rows"] = sp_meta
    info["sp500tr_max_rounding_rel_error"] = max_round
    if max_round > 1e-6:
        warnings.append(f"S&P TR 반올림 상대오차가 큼: {max_round:.2e}")

    # 품질 점검: 큰 하루 변동, 긴 공백
    big_moves, long_gaps = [], []
    for a, b in zip(sp_dates, sp_dates[1:]):
        r = sp[b] / sp[a] - 1
        if abs(r) > DAILY_MOVE_WARN:
            big_moves.append({"date": str(b), "return_pct": round(r * 100, 2)})
        if (b - a).days > 4:
            long_gaps.append(f"{a}→{b}")
    info["sp500tr_gaps_over_4_days"] = long_gaps
    if big_moves:
        detail["sp500tr_daily_moves_over_threshold"] = big_moves
        warnings.append(f"S&P TR 하루 변동 ±{DAILY_MOVE_WARN:.0%} 초과 {len(big_moves)}일: "
                        f"{[x['date'] for x in big_moves[:20]]} (변동률은 checks_detail.json)")

    # 새 갱신에서는 잠정일을 포함한 수신 목록을 대조해 그 직전 거래일 누락도 찾는다.
    # 과거 실행 재현 시에는 당시 점검 범위를 유지한다.
    s = set(sp_dates)
    received_days = set(sp_raw) if check_freshness else s
    cal_end = max(received_days)
    cal = set(nyse_trading_days(sp_dates[0], cal_end))
    cal_missing, cal_extra = sorted(cal - received_days), sorted(received_days - cal)
    info["trading_calendar_check"] = {
        "range": [str(sp_dates[0]), str(cal_end)], "expected_days": len(cal),
        "missing_in_sp500tr": [str(d) for d in cal_missing],
        "not_in_calendar": [str(d) for d in cal_extra]}
    if cal_missing or cal_extra:
        raise StopForPM(
            "calendar_mismatch",
            f"S&P TR 거래일이 거래소 달력과 다름: 달력에는 있는데 자료에 없는 날 {len(cal_missing)}일 "
            f"{[str(d) for d in cal_missing[:10]]}, 자료에는 있는데 달력에 없는 날 {len(cal_extra)}일 "
            f"{[str(d) for d in cal_extra[:10]]}. 자료 누락인지, 새 임시 휴장/개장인지 확인 필요")

    # 교차점검 2: ^GSPC(가격지수)와 거래일 목록 비교. 겹치는 범위에서 다르면 멈춘다.
    if gspc_raw and gspc_raw.exists():
        gspc, _ = parse_yahoo(gspc_raw.read_bytes(), gspc_raw.name, as_of, "^GSPC")
        g_dates = sorted(gspc)
        if rules_version >= 2 and g_dates:
            g_dates = g_dates[:-1]   # ^GSPC도 마지막 날은 잠정치로 본다(비교 범위에서만)
        lo, hi = sp_dates[0], sp_dates[-1]
        # ^GSPC가 하루 늦게 갱신된 경우에도 잘못 멈추지 않도록 두 자료가 모두 있는 범위에서 비교
        hi_cmp = min(hi, g_dates[-1]) if g_dates else hi
        g = {d for d in g_dates if lo <= d <= hi_cmp}
        s_cmp = {d for d in s if d <= hi_cmp}
        g_after = [str(d) for d in g_dates if d > hi]
        info["gspc_trading_day_check"] = {
            "missing_in_sp500tr": sorted(map(str, g - s_cmp)),
            "missing_in_gspc": sorted(map(str, s_cmp - g)),
            "compared_range": [str(lo), str(hi_cmp)],
            "gspc_first": str(g_dates[0]) if g_dates else None,
            "gspc_days_after_sp500tr_last": g_after,
        }
        if g != s_cmp:
            raise StopForPM("gspc_mismatch", f"^SP500TR 과 ^GSPC 거래일 불일치: "
                            f"{json.dumps(info['gspc_trading_day_check'], ensure_ascii=False)[:400]}")
        if not g_dates or g_dates[0] > lo:
            warnings.append("^GSPC 자료가 S&P TR 첫 거래일까지 거슬러 올라가지 않음")
        if g_dates and g_dates[-1] < hi:
            warnings.append(f"^GSPC 자료가 S&P TR 마지막 확정 거래일({hi})까지 없음"
                            f"(^GSPC 마지막 비교일 {g_dates[-1]}, 거래소 달력 점검은 통과)")
        if g_after:
            warnings.append(f"^GSPC에는 있는데 S&P TR에는 아직 없는 확정 거래일: {g_after[:10]}")
    else:
        warnings.append("^GSPC 거래일 교차점검을 하지 못함(자료 없음)")

    # 교차점검 3: Damodaran 연간 수익률(배당 포함)과 비교. 이상 징후를 찾는 보조 자료이며,
    # 1%p 넘는 차이나 주요 연도는 S&P DJI 또는 공식 지수를 인용한 공시로 확인한다.
    year_end = {}
    for d in sp_dates:
        year_end[d.year] = sp[d]
    if damodaran_raw and damodaran_raw.exists():
        dam = parse_damodaran(damodaran_raw.read_bytes())
        comp = []
        for y in sorted(year_end):
            if y - 1 in year_end and y in dam and dt.date(y, 12, 31) <= as_of.date() and \
                    sp_dates[-1] >= last_weekday_of_month(y, 12) - dt.timedelta(days=3):
                ours = (year_end[y] / year_end[y - 1] - 1) * 100
                comp.append({"year": y, "yahoo_pct": round(ours, 2), "damodaran_pct": dam[y],
                             "diff_pp": round(ours - dam[y], 2)})
        # 기대 비교 연도: 1989년부터, Yahoo 자료로 1년이 다 끝난 해 중 Damodaran 표의 마지막 해까지
        full_years = [y for y in sorted(year_end) if y >= DAMODARAN_FIRST_YEAR and
                      dt.date(y, 12, 31) <= as_of.date() and
                      sp_dates[-1] >= last_weekday_of_month(y, 12) - dt.timedelta(days=3)]
        dam_last = max(dam) if dam else None
        expected = [y for y in full_years if dam_last is not None and y <= dam_last]
        got = {c["year"] for c in comp}
        missing_years = [y for y in expected if y not in got]
        info["damodaran_annual_check"] = {
            "years": len(comp),
            "first_year": comp[0]["year"] if comp else None,
            "last_year": comp[-1]["year"] if comp else None,
            "max_abs_diff_pp": max((abs(c["diff_pp"]) for c in comp), default=None),
            "mean_diff_pp": round(sum(c["diff_pp"] for c in comp) / len(comp), 3) if comp else None,
            "expected_years": len(expected),
            "missing_years": missing_years,
            "damodaran_table_last_year": dam_last,
            "years_over_warn": [c["year"] for c in comp if abs(c["diff_pp"]) > DAMODARAN_WARN_PP],
        }
        # 연도별 수치는 데이터에 해당하므로 업로드되지 않는 checks_detail.json 에만 남긴다
        detail["damodaran_annual_comparison"] = comp
        if not dam:
            warnings.append("Damodaran 표에서 연간 수익률을 하나도 읽지 못함(형식 변경 가능성)")
        elif missing_years:
            warnings.append(f"Damodaran 비교 연도가 기대보다 적음: 기대 {len(expected)}년, "
                            f"비교 {len(comp)}년, 빠진 해 {missing_years[:20]}")
        if full_years and (dam_last is None or dam_last < full_years[-1]) and \
                (as_of.month >= 3 or (full_years[-1] < as_of.year - 1)):
            # Damodaran은 보통 1월에 전년도 값을 올린다. 3월이 지나도 없으면 알린다.
            warnings.append(f"Damodaran 표가 {full_years[-1]}년 값을 아직 포함하지 않음")
        bad = info["damodaran_annual_check"]["years_over_warn"]
        if bad:
            warnings.append(f"Damodaran 연간 수익률과 {DAMODARAN_WARN_PP}%p 넘게 다른 해: {bad} "
                            "(공식 자료로 확인 필요, 수치는 checks_detail.json)")
    else:
        warnings.append("Damodaran 연간 수익률 교차점검을 하지 못함(자료 없음)")

    # 주식사이클맨 초기 고점용 과거 자료(1997년 이전) 정보
    pre = [d for d in sp_dates if d < dt.date(1997, 1, 1)]
    if pre:
        peak_d = max(pre, key=lambda d: sp[d])
        me = {}
        for d in pre:
            me[(d.year, d.month)] = d
        peak_me = max(me.values(), key=lambda d: sp[d])
        info["pre1997_history"] = {"first_date": str(pre[0]), "days": len(pre),
                                   "peak_daily_close_date": str(peak_d),
                                   "peak_month_end_date": str(peak_me)}

    sp_rows = [[str(d), f"{sp[d]:.2f}"] for d in sp_dates]

    # 6. 월말 정렬 ----------------------------------------------------------
    by_month: dict[tuple[int, int], list[dt.date]] = {}
    for d in sp_dates:
        by_month.setdefault((d.year, d.month), []).append(d)
    junk_valued = [d for d in junk_dates if merged[d][0]]
    junk_last_row = junk_dates[-1]

    monthly, audit, excluded, lags, not_last_weekday = [], [], [], [], []
    me_kind = {"calendar_month_end": 0, "weekend_to_last_weekday": 0,
               "last_weekday_closed": 0}
    months = sorted(m for m in by_month if m >= START_MONTH)
    # 월 연속성: 시작 월부터 자료 마지막 월까지 빠진 달이 없어야 한다
    if months:
        want, (y, m) = [], months[0]
        while (y, m) <= months[-1]:
            want.append((y, m))
            y, m = (y + (m == 12), m % 12 + 1)
        gap = [f"{a:04d}-{b:02d}" for a, b in want if (a, b) not in by_month]
        if months[0] != START_MONTH or gap:
            raise StopForPM("month_gap", f"S&P TR 월 자료가 이어지지 않음: 시작 월 "
                            f"{months[0][0]:04d}-{months[0][1]:02d}, 빠진 달 {gap[:10]}")
    for (y, m) in months:
        T = by_month[(y, m)][-1]          # 그 달 마지막 거래일(리밸런싱 시점)
        later = sp_dates[-1] > month_end(y, m)
        if not later or as_of.date() <= month_end(y, m):
            excluded.append(f"{y:04d}-{m:02d}: 미완료 월(다음 달 S&P 자료가 아직 없음)")
            continue
        idx = sp_dates.index(T)
        T_prev = sp_dates[idx - 1]
        if junk_last_row < T_prev:
            if check_freshness:
                raise StopForPM("fred_stale", f"{y:04d}-{m:02d}: 월말 신호에 필요한 정크 스프레드가 "
                                f"{T_prev}까지 갱신되지 않음(마지막 날짜 {junk_last_row})")
            excluded.append(f"{y:04d}-{m:02d}: 정크 스프레드가 {T_prev}까지 갱신되지 않음")
            continue
        # 발표 시차 가정: ICE 종가 기준 OAS는 당일 장 마감 후 산출된다고 보고,
        # 리밸런싱일(T) 당일 값은 쓰지 않고 T보다 앞선 날짜 중 가장 최근 값을 쓴다.
        # 이 값이 T의 장 마감 전에 실제로 공개됐는지는 전체 기간에 대해 검증하지 못했다(한계).
        cands = [d for d in junk_valued if d < T]
        if not cands:
            excluded.append(f"{y:04d}-{m:02d}: {T} 이전 정크 스프레드 값이 없음")
            continue
        obs = cands[-1]
        lag = (T - obs).days
        lags.append(lag)
        if lag > JUNK_MAX_LAG_DAYS:
            warnings.append(f"{y:04d}-{m:02d}: 정크 스프레드 관측일 {obs}가 리밸런싱일 {T}보다 "
                            f"{lag}일 앞섬")
        lw = last_weekday_of_month(y, m)
        me_d = month_end(y, m)
        if T == me_d:
            me_kind["calendar_month_end"] += 1
        elif T == lw:
            me_kind["weekend_to_last_weekday"] += 1
        else:
            me_kind["last_weekday_closed"] += 1
        if T != lw:
            why = nyse_closed_reason(lw)
            not_last_weekday.append(f"{y:04d}-{m:02d}: 마지막 평일 {lw} 대신 {T} ({why or '설명 안 됨'})")
            if why is None:
                warnings.append(f"{y:04d}-{m:02d}: 마지막 평일 {lw}에 S&P 값이 없고 알려진 휴장일도 아님")
        same_day = merged.get(T, ("", ""))[0]
        monthly.append([str(T), f"{sp[T]:.2f}", merged[obs][0]])
        audit.append([f"{y:04d}-{m:02d}", str(T), f"{sp[T]:.2f}", str(T_prev), f"{sp[T_prev]:.2f}",
                      merged[obs][0], str(obs), str(lag), same_day, str(lw)])

    info["monthly_excluded"] = excluded
    # 리밸런싱일과 달력상 월말의 관계: 같음 / 월말이 주말이라 마지막 평일 / 마지막 평일도 휴장
    info["monthly_date_vs_calendar_month_end"] = {
        **me_kind, "moved_from_calendar_month_end": me_kind["weekend_to_last_weekday"] +
        me_kind["last_weekday_closed"]}
    info["monthly_last_trading_day_not_last_weekday"] = not_last_weekday
    info["junk_signal_lag_days"] = {str(k): lags.count(k) for k in sorted(set(lags))}

    outputs = {
        "junk_spread_daily.csv": write_csv_bytes(["date", "junk_spread", "source"], junk_rows),
        "sp500tr.csv": write_csv_bytes(["date", "sp500tr"], sp_rows),
        "monthly.csv": write_csv_bytes(["date", "sp500tr", "junk_spread"], monthly),
        "monthly_audit.csv": write_csv_bytes(
            ["month", "date", "sp500tr", "prev_trading_date", "sp500tr_prev_trading_date",
             "junk_spread", "junk_spread_obs_date", "junk_spread_lag_days",
             "junk_spread_same_day_reference", "last_weekday_of_month"], audit),
    }
    stats = {
        "junk_spread_daily.csv": {"rows": len(junk_rows), "first": junk_rows[0][0],
                                  "last": junk_rows[-1][0],
                                  "blank": sum(1 for r in junk_rows if not r[1]),
                                  "from_history": sum(1 for r in junk_rows if r[2] == "history")},
        "sp500tr.csv": {"rows": len(sp_rows), "first": sp_rows[0][0], "last": sp_rows[-1][0],
                        "blank": 0},
        "monthly.csv": {"rows": len(monthly), "first": monthly[0][0] if monthly else None,
                        "last": monthly[-1][0] if monthly else None,
                        "blank_sp500tr": sum(1 for r in monthly if not r[1]),
                        "blank_junk_spread": sum(1 for r in monthly if not r[2])},
    }
    stats["monthly_audit.csv"] = {"rows": len(audit)}
    outputs["checks_detail.json"] = (json.dumps(detail, ensure_ascii=False, indent=1,
                                                sort_keys=True) + "\n").encode("utf-8")
    stats["checks_detail.json"] = {}
    return outputs, stats, info, warnings


# ---------------------------------------------------------------------------
# 파일 저장 도우미 (끊겨도 반쯤 쓴 파일이 최종 이름으로 남지 않게)
# ---------------------------------------------------------------------------
def _fsync_dir(d: Path):
    fd = os.open(d, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_write(path: Path, b: bytes, readonly: bool = False, overwrite: bool = False):
    """임시 파일에 다 쓰고 확인한 뒤 한 번에 이름을 바꾼다."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and not overwrite:
        raise FileExistsError(f"이미 있는 파일은 덮어쓰지 않음: {rel(path)}")
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    with open(tmp, "wb") as f:
        f.write(b)
        f.flush()
        os.fsync(f.fileno())
    if sha256_file(tmp) != sha256_bytes(b):
        raise OSError(f"쓴 내용이 다름: {rel(tmp)}")
    if readonly:
        tmp.chmod(0o444)
    os.replace(tmp, path)
    _fsync_dir(path.parent)


def move_file_no_clobber(src: Path, dst: Path):
    """원본 파일을 내용 그대로 다른 폴더로 옮긴다. 같은 이름이 있으면 내용이 같을 때만 정리."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        if sha256_file(dst) == sha256_file(src):
            src.unlink()
            return
        raise StopForPM("move_conflict", f"옮길 곳에 내용이 다른 같은 이름 파일이 있음: {rel(dst)}")
    os.replace(src, dst)
    _fsync_dir(dst.parent)
    _fsync_dir(src.parent)


def unique_dir(base: Path) -> Path:
    p, i = base, 1
    while p.exists():
        p = base.with_name(f"{base.name}_{i}")
        i += 1
    return p


def save_local_detail(run_id: str, name: str, text: str):
    try:
        d = LOCAL_RUNS / run_id
        d.mkdir(parents=True, exist_ok=True)
        (d / name).write_text(text, encoding="utf-8")
    except OSError:
        pass


# ---------------------------------------------------------------------------
# 기록(매니페스트, 업데이트 로그)
# ---------------------------------------------------------------------------
LOG_HEADER = ["run_id", "mode", "as_of_us_eastern", "status", "junk_last", "sp500tr_last",
              "monthly_first", "monthly_last", "monthly_rows", "warnings", "note"]


def log_parts() -> tuple[bytes, bytes]:
    """줄 끝까지 쓰인 기록과 끊긴 마지막 행을 구분한다."""
    try:
        data = UPDATE_LOG.read_bytes()
    except FileNotFoundError:
        return b"", b""
    end = data.rfind(b"\n") + 1
    return data[:end], data[end:]


def parse_log(data: bytes) -> list[dict]:
    if not data:
        return []
    try:
        header, *rows = csv.reader(io.StringIO(data.decode("utf-8"), newline=""), strict=True)
        if header != LOG_HEADER or any(len(row) != len(header) for row in rows):
            raise ValueError("열 목록 또는 행 길이가 예상과 다름")
        return [dict(zip(header, row)) for row in rows]
    except (ValueError, csv.Error) as e:
        raise StopForPM("log_broken", f"갱신 로그 형식 오류: {rel(UPDATE_LOG)}", str(e))


def append_log(row: dict):
    """기존 기록을 유지하고, 다음 행까지 모두 준비된 뒤 파일을 교체한다."""
    data, tail = log_parts()
    if tail:
        raise StopForPM("log_partial", f"갱신 로그 마지막 행이 끊김: {rel(UPDATE_LOG)}")
    row = dict(row)
    row["note"] = redact_public(str(row.get("note", "")))[:500]
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=LOG_HEADER, lineterminator="\n")
    if not data:
        w.writeheader()
    w.writerow({k: row.get(k, "") for k in LOG_HEADER})
    atomic_write(UPDATE_LOG, data + buf.getvalue().encode("utf-8"), overwrite=True)


def read_log() -> list[dict]:
    data, tail = log_parts()
    if tail:
        raise StopForPM("log_partial", f"갱신 로그 마지막 행이 끊김: {rel(UPDATE_LOG)}")
    return parse_log(data)


def missing_logged_manifests(rows: list[dict], manifests: dict[str, dict]) -> list[str]:
    recorded = {row["run_id"] for row in rows if row["status"] in ("ok", "failed_after_commit")}
    return [f"확정 기록의 매니페스트 없음: {rel(MANIFESTS)}/{rid}.json"
            for rid in sorted(recorded - manifests.keys())]


def load_manifests() -> dict[str, dict]:
    """확정된 실행 = data/manifests 의 매니페스트. 실행 ID 순서(=시간 순서)로 돌려준다."""
    out = {}
    if not MANIFESTS.exists():
        return out
    for p in sorted(MANIFESTS.glob("*.json")):
        try:
            m = json.loads(p.read_text(encoding="utf-8"))
            if not isinstance(m, dict) or m.get("run_id") != p.stem or not isinstance(m.get("inputs"), dict) or \
                    not isinstance(m.get("outputs"), dict):
                raise ValueError("필수 항목 없음")
        except (ValueError, OSError) as e:
            raise StopForPM("manifest_broken", f"매니페스트를 읽을 수 없음(훼손 가능성): {rel(p)}",
                            str(e))
        out[p.stem] = m
    return dict(sorted(out.items()))


def output_name(key: str) -> str:
    return key.rsplit("/", 1)[-1]


def verify_run(rid: str, m: dict) -> list[str]:
    """한 실행의 입력·출력 파일을 매니페스트 기준으로 확인. 문제 목록(경로 포함)을 돌려준다."""
    problems = []
    for p, h in m["inputs"].items():
        f = ROOT / p
        if not f.is_file():
            problems.append(f"입력 파일 없음: {p}")
        elif sha256_file(f) != h:
            problems.append(f"입력 파일이 기록과 다름: {p}")
    for name in m.get("fred_snapshots_used", []):
        if f"data/raw/fred/{name}" not in m["inputs"]:
            problems.append(f"매니페스트 불일치: {name} 이 inputs 에 없음({rid})")
    vdir = VERSIONS / rid
    expected = set()
    for key, o in m["outputs"].items():
        expected.add(output_name(key))
        f = ROOT / key
        if not f.is_file():
            problems.append(f"결과 파일 없음: {key}")
        elif sha256_file(f) != o.get("sha256"):
            problems.append(f"결과 파일이 기록과 다름: {key}")
    if vdir.is_dir():
        extra = sorted(p.name for p in vdir.iterdir() if p.name not in expected)
        if extra:
            problems.append(f"버전 폴더에 기록에 없는 파일: {rel(vdir)} {extra}")
    else:
        problems.append(f"버전 폴더 없음: {rel(vdir)}")
    return problems


def verify_all(manifests: dict[str, dict], *, allow_uncommitted: bool = False) -> list[str]:
    problems = []
    if not HISTORY_FILE.is_file():
        problems.append(f"원본 파일 없음: {rel(HISTORY_FILE)}")
    elif sha256_file(HISTORY_FILE) != HISTORY_SHA256:
        problems.append(f"원본 파일이 바뀜(SHA-256 불일치): {rel(HISTORY_FILE)}")
    for rid, m in manifests.items():
        problems += verify_run(rid, m)
    used = {n for m in manifests.values() for n in m.get("fred_snapshots_used", [])}
    if not allow_uncommitted and FRED_DIR.exists():
        orphan = sorted(p.name for p in FRED_DIR.glob("*.csv") if p.name not in used)
        if orphan:
            problems.append(f"어떤 확정 실행에도 기록되지 않은 FRED 스냅샷: {orphan}")
    return problems


def check_sp_revisions(outputs: dict, info: dict, manifests: dict[str, dict]):
    """S&P 과거값이 직전 확정 실행의 결과와 달라졌는지 확인(과거 결과 재현성 보호)."""
    if not manifests:
        return
    prev, pm = list(manifests.items())[-1]
    prev_sp = VERSIONS / prev / "sp500tr.csv"
    with prev_sp.open(encoding="utf-8") as f:
        old = {r["date"]: r["sp500tr"] for r in csv.DictReader(f)}
    skipped = []
    if pm.get("rules_version", 1) < 2 and old:
        # 규칙 1로 만든 버전의 마지막 날은 잠정치였으므로 비교에서 뺀다
        last = max(old)
        skipped.append(last)
        del old[last]
    new = {r["date"]: r["sp500tr"] for r in
           csv.DictReader(io.StringIO(outputs["sp500tr.csv"].decode()))}
    missing = [d for d in old if d not in new]
    changed = [(d, old[d], new[d]) for d in old if d in new and
               abs(float(old[d]) - float(new[d])) > SP_REVISION_TOLERANCE]
    info["sp500tr_vs_previous_version"] = {"previous_run": prev, "compared_days": len(old),
                                           "skipped_provisional": skipped,
                                           "missing_now": len(missing), "changed": len(changed)}
    if missing or changed:
        raise StopForPM(
            "sp_revision",
            f"Yahoo S&P TR 과거값이 이전 버전({prev})과 다름: 사라진 날 {len(missing)}일 "
            f"{missing[:10]}, 바뀐 날 {len(changed)}일 {[c[0] for c in changed[:10]]}",
            f"바뀐 값(날짜, 이전, 새): {changed[:20]}")


# ---------------------------------------------------------------------------
# 잠금과 복구
# ---------------------------------------------------------------------------
@contextmanager
def acquire_lock():
    """잠근 파일을 열어 둔 동안 다른 갱신을 즉시 차단한다."""
    LOCAL.mkdir(parents=True, exist_ok=True)
    with LOCK_FILE.open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise LockBusy("다른 갱신이 실행 중입니다. 끝난 뒤 다시 실행하세요.") from None
        # 닫을 때 커널이 잠금을 풀며 같은 파일을 다음 실행도 사용한다.
        yield


def run_id_taken(rid: str) -> bool:
    if (MANIFESTS / f"{rid}.json").exists() or (VERSIONS / rid).exists() or \
            (STAGING / rid).exists() or (INCOMPLETE / rid).exists() or (LOCAL_RUNS / rid).exists():
        return True
    for d in (FRED_DIR, FRED_PENDING_DIR, FRED_REJECTED_DIR, YAHOO_DIR, DAMODARAN_DIR):
        if d.exists() and any(d.glob(f"*_{rid}.*")):
            return True
    data, tail = log_parts()
    return tail.startswith(rid.encode("ascii")) or any(r["run_id"] == rid for r in parse_log(data))


def new_run_id() -> tuple[str, dt.datetime]:
    """이미 쓰인 실행 ID와 겹치지 않는 새 ID(필요하면 1초씩 기다림)."""
    for _ in range(10):
        now = utc_now()
        rid = now.strftime("%Y%m%dT%H%M%SZ")
        if not run_id_taken(rid):
            return rid, now
        _sleep(1)
    raise RuntimeError("새 실행 ID를 정하지 못했습니다(같은 ID가 계속 겹침)")


def recover(manifests: dict[str, dict]) -> list[tuple[str, str]]:
    """끊긴 실행의 흔적을 정리한다. 확정 표시(매니페스트)가 없는 것만 옮기고, 지우지 않는다.

    돌려주는 값: (실행 ID, 한 일) 목록. 모두 업데이트 로그에 '복구'로 남긴다.
    """
    acts: list[tuple[str, str]] = []
    used = {n for m in manifests.values() for n in m.get("fred_snapshots_used", [])}
    orphan_versions = [d for d in sorted(VERSIONS.iterdir())
                       if d.is_dir() and d.name not in manifests] if VERSIONS.exists() else []
    for d in orphan_versions:
        prepared = [STAGING / d.name, *(INCOMPLETE / d.name).glob("staging*")]
        if not any((stage / "manifest.json").is_file() for stage in prepared):
            raise StopForPM("manifest_missing", f"확정 여부를 확인할 수 없는 버전: {rel(d)}. "
                            f"매니페스트 확인 필요: {rel(MANIFESTS / (d.name + '.json'))}")

    def rid_of(name: str) -> str:
        m = re.search(r"(\d{8}T\d{6}Z)", name)
        return m.group(1) if m else "unknown"

    # 1. 준비 폴더(확정 전) → 보관
    if STAGING.exists():
        for d in sorted(STAGING.iterdir()):
            rid = d.name
            if rid in manifests:   # 매니페스트까지 옮긴 뒤 빈 폴더만 남은 경우
                shutil.rmtree(d)
                continue
            dst = unique_dir(INCOMPLETE / rid / "staging")
            dst.parent.mkdir(parents=True, exist_ok=True)
            os.replace(d, dst)
            acts.append((rid, f"미완료 준비 폴더를 {rel(dst)} 로 옮김"))
    # 2. 매니페스트 없는 버전 폴더 → 보관
    for d in orphan_versions:
        dst = unique_dir(INCOMPLETE / d.name / "version")
        dst.parent.mkdir(parents=True, exist_ok=True)
        os.replace(d, dst)
        acts.append((d.name, f"확정되지 않은 버전 폴더를 {rel(dst)} 로 옮김"))
    # 3. 확정 전 FRED 스냅샷 → 사용 안 됨(fred_rejected)
    if FRED_PENDING_DIR.exists():
        for p in sorted(FRED_PENDING_DIR.glob("*.csv")):
            move_file_no_clobber(p, FRED_REJECTED_DIR / p.name)
            acts.append((rid_of(p.name), f"확정되지 않은 FRED 스냅샷 {p.name} 을 fred_rejected/ 로 옮김"))
    # 4. fred/ 에 있지만 어떤 확정 실행에도 기록되지 않은 스냅샷 → fred_rejected
    if FRED_DIR.exists():
        for p in sorted(FRED_DIR.glob("*.csv")):
            if p.name not in used:
                move_file_no_clobber(p, FRED_REJECTED_DIR / p.name)
                acts.append((rid_of(p.name), f"확정 실행에 기록되지 않은 FRED 스냅샷 {p.name} 을 "
                             "fred_rejected/ 로 옮김"))
    # 5. 끊긴 원자적 쓰기의 임시 파일 → 보관
    work_dirs = (FRED_DIR, FRED_PENDING_DIR, FRED_REJECTED_DIR, YAHOO_DIR, DAMODARAN_DIR,
                 PROCESSED, MANIFESTS)
    temp_files = [p for directory in work_dirs for p in directory.glob(".*.tmp-*")]
    temp_files.extend(UPDATE_LOG.parent.glob(f".{UPDATE_LOG.name}.tmp-*"))
    for p in sorted(temp_files):
        dst = INCOMPLETE / rid_of(p.name) / "tmp" / p.name
        dst.parent.mkdir(parents=True, exist_ok=True)
        os.replace(p, unique_dir(dst))
        acts.append((rid_of(p.name), f"쓰다 만 임시 파일 {rel(p)} 를 보관 폴더로 옮김"))
    # 6. 확정됐는데 로그에 성공 줄이 없는 실행 → 로그 보충
    logged_ok = {r["run_id"] for r in read_log() if r.get("status") == "ok"}
    for rid, m in manifests.items():
        if rid not in logged_ok:
            ms = m["outputs"].get(f"data/processed/versions/{rid}/monthly.csv", {})
            sp = m["outputs"].get(f"data/processed/versions/{rid}/sp500tr.csv", {})
            jk = m["outputs"].get(f"data/processed/versions/{rid}/junk_spread_daily.csv", {})
            append_log({"run_id": rid, "mode": m.get("mode", "update"),
                        "as_of_us_eastern": m.get("as_of_us_eastern", ""), "status": "ok",
                        "junk_last": jk.get("last", ""), "sp500tr_last": sp.get("last", ""),
                        "monthly_first": ms.get("first", ""), "monthly_last": ms.get("last", ""),
                        "monthly_rows": ms.get("rows", ""), "warnings": len(m.get("warnings", [])),
                        "note": "복구: 확정된 실행의 로그 줄이 빠져 있어 다음 실행에서 보충함"})
    return acts


def archive_legacy_latest(manifests: dict[str, dict]):
    """예전 위치의 복사본은 한 번 옮겨 이후 갱신 때 낡은 자료로 남지 않게 한다."""
    names = {output_name(key) for m in manifests.values() for key in m["outputs"]}
    for name in sorted(names):
        old = PROCESSED / name
        if old.is_file():
            dst = unique_dir(LOCAL / "legacy_latest" / name)
            dst.parent.mkdir(parents=True, exist_ok=True)
            os.replace(old, dst)


# ---------------------------------------------------------------------------
# 실행
# ---------------------------------------------------------------------------
def run_update(run_id: str, now_utc: dt.datetime) -> int:
    as_of = to_us_eastern(now_utc)
    print(f"[실행 {run_id}] 기준 시각(미국 동부) {as_of:%Y-%m-%d %H:%M}")
    # 0. 확정 실행을 검증한 뒤에만 미완료 파일을 정리한다.
    data, tail = log_parts()
    rows = parse_log(data)
    manifests = load_manifests()
    problems = missing_logged_manifests(rows, manifests) + verify_all(manifests, allow_uncommitted=True)
    if problems:
        raise StopForPM("integrity", f"저장된 파일 {len(problems)}건이 기록과 다르거나 없음: "
                        + "; ".join(problems[:10]), "\n".join(problems))
    if tail:
        saved = INCOMPLETE / run_id / "update_log_tail"
        atomic_write(saved, tail)
        atomic_write(UPDATE_LOG, data, overwrite=True)
        print(f"  복구: 잘린 로그 행을 {rel(saved)}에 보관함")
        append_log({"run_id": run_id, "mode": "recovery", "status": "recovered",
                    "note": "잘린 로그 마지막 행 보관"})
    for rid, act in recover(manifests):
        print(f"  복구: [{rid}] {act}")
        append_log({"run_id": rid, "mode": "recovery", "status": "recovered",
                    "note": "미완료 실행 파일을 로컬에 보관"})
    archive_legacy_latest(manifests)
    print(f"  확정 실행 {len(manifests)}건의 원본·결과 파일 확인 완료")

    # 1. 내려받기 (FRED는 기본 User-Agent에만 응답, Yahoo는 브라우저형 User-Agent 필요)
    p2 = int(now_utc.timestamp()) + 86400
    print("  FRED BAMLH0A0HYM2 내려받는 중...")
    fred_b = fetch(FRED_URL, None)
    print("  Yahoo ^SP500TR 내려받는 중...")
    yahoo_b = fetch(YAHOO_URL.format(sym="%5ESP500TR", p2=p2), "Mozilla/5.0")
    gspc_b = dam_b = None
    try:
        print("  Yahoo ^GSPC(거래일 교차점검용) 내려받는 중...")
        gspc_b = fetch(YAHOO_URL.format(sym="%5EGSPC", p2=p2), "Mozilla/5.0")
    except Exception:
        print("  경고: ^GSPC 다운로드 실패")
        save_local_detail(run_id, "gspc_download.txt", traceback.format_exc())
    try:
        print("  Damodaran 연간 수익률(교차점검용) 내려받는 중...")
        dam_b = fetch(DAMODARAN_URL, "Mozilla/5.0")
    except Exception:
        print("  경고: Damodaran 다운로드 실패")
        save_local_detail(run_id, "damodaran_download.txt", traceback.format_exc())

    # 2. 원본 스냅샷 저장(새 이름, 덮어쓰지 않음, 읽기 전용). FRED는 확정 전까지 fred_pending/.
    fred_pending = FRED_PENDING_DIR / f"BAMLH0A0HYM2_{run_id}.csv"
    fred_final = FRED_DIR / fred_pending.name
    yahoo_new = YAHOO_DIR / f"SP500TR_{run_id}.json"
    gspc_new = YAHOO_DIR / f"GSPC_{run_id}.json" if gspc_b else None
    dam_new = DAMODARAN_DIR / f"histretSP_{run_id}.html" if dam_b else None
    atomic_write(fred_pending, fred_b, readonly=True)
    atomic_write(yahoo_new, yahoo_b, readonly=True)
    if gspc_new:
        atomic_write(gspc_new, gspc_b, readonly=True)
    if dam_new:
        atomic_write(dam_new, dam_b, readonly=True)
    checkpoint("raw_saved")

    # 3. 가공(메모리에서). 이전 FRED 스냅샷 목록은 확정 매니페스트에서 가져온다.
    prior_names = sorted({n for m in manifests.values() for n in m.get("fred_snapshots_used", [])})
    prior_fred = [FRED_DIR / n for n in prior_names]
    outputs, stats, info, warnings = build(as_of, prior_fred + [fred_pending], yahoo_new,
                                          gspc_new, dam_new, check_freshness=True)
    # build 안의 스냅샷 이름은 파일 이름만 쓰므로 위치(pending/fred)와 무관하다
    check_sp_revisions(outputs, info, manifests)

    # 4. 준비 폴더에 모두 쓰고 다시 읽어 확인
    used_fred = prior_fred + [fred_final]
    inputs = {rel(HISTORY_FILE): HISTORY_SHA256}
    for p in prior_fred:
        inputs[rel(p)] = sha256_file(p)
    inputs[rel(fred_final)] = sha256_bytes(fred_b)
    inputs[rel(yahoo_new)] = sha256_file(yahoo_new)
    for p in (gspc_new, dam_new):
        if p:
            inputs[rel(p)] = sha256_file(p)
    manifest = {
        "run_id": run_id,
        "mode": "update",
        "rules_version": RULES_VERSION,
        "created_utc": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "as_of_us_eastern": as_of.strftime("%Y-%m-%dT%H:%M:%S"),
        "script_sha256": sha256_file(Path(__file__)),
        "python": sys.version.split()[0],
        "sources": {"junk_spread": FRED_URL,
                    "sp500tr": YAHOO_URL.format(sym="%5ESP500TR", p2="<run time>"),
                    "gspc_check": YAHOO_URL.format(sym="%5EGSPC", p2="<run time>"),
                    "damodaran_check": DAMODARAN_URL},
        "inputs": inputs,
        "fred_snapshots_used": [p.name for p in used_fred],
        "outputs": {f"data/processed/versions/{run_id}/{n}": {"sha256": sha256_bytes(b),
                                                              **stats[n]}
                    for n, b in outputs.items()},
        "checks": info,
        "warnings": warnings,
    }
    manifest_b = (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    leaked = PUBLIC_NUMBER_RE.findall(manifest_b.decode("utf-8"))
    if leaked:
        # 업로드되는 매니페스트에 지수 값처럼 보이는 숫자가 들어가면 확정하지 않는다
        raise RuntimeError(f"매니페스트에 지수 값으로 보이는 숫자 {len(leaked)}개가 있어 저장하지 않음")

    stage = STAGING / run_id
    stage_v = stage / "version"
    stage_v.mkdir(parents=True)
    for name, b in outputs.items():
        atomic_write(stage_v / name, b)
        checkpoint(f"staged_file:{name}")
    atomic_write(stage / "manifest.json", manifest_b)
    for name, b in outputs.items():
        if sha256_file(stage_v / name) != sha256_bytes(b):
            raise OSError(f"준비 폴더 파일 확인 실패: {rel(stage_v / name)}")
    if json.loads((stage / "manifest.json").read_text(encoding="utf-8")) != \
            json.loads(manifest_b.decode("utf-8")):
        raise OSError("준비 폴더 매니페스트 확인 실패")
    checkpoint("staged")

    # 5. 확정: FRED 스냅샷 → 버전 폴더 → 매니페스트(여기서 확정) → 로그
    FRED_DIR.mkdir(parents=True, exist_ok=True)
    if fred_final.exists():
        raise FileExistsError(f"이미 있는 FRED 스냅샷: {rel(fred_final)}")
    os.replace(fred_pending, fred_final)
    _fsync_dir(FRED_DIR)
    _fsync_dir(FRED_PENDING_DIR)
    checkpoint("fred_moved")
    VERSIONS.mkdir(parents=True, exist_ok=True)
    vdir = VERSIONS / run_id
    if vdir.exists():
        raise FileExistsError(f"이미 있는 버전 폴더: {rel(vdir)}")
    os.rename(stage_v, vdir)
    _fsync_dir(VERSIONS)
    _fsync_dir(stage)
    checkpoint("version_moved")
    MANIFESTS.mkdir(parents=True, exist_ok=True)
    mpath = MANIFESTS / f"{run_id}.json"
    if mpath.exists():
        raise FileExistsError(f"이미 있는 매니페스트: {rel(mpath)}")
    os.replace(stage / "manifest.json", mpath)
    _fsync_dir(MANIFESTS)
    checkpoint("manifest_written")       # ← 이 시점부터 이 실행은 확정
    shutil.rmtree(stage, ignore_errors=True)

    ms = stats["monthly.csv"]
    append_log({"run_id": run_id, "mode": "update",
                "as_of_us_eastern": manifest["as_of_us_eastern"], "status": "ok",
                "junk_last": stats["junk_spread_daily.csv"]["last"],
                "sp500tr_last": stats["sp500tr.csv"]["last"],
                "monthly_first": ms["first"], "monthly_last": ms["last"],
                "monthly_rows": ms["rows"], "warnings": len(warnings)})
    checkpoint("logged")

    print_summary(run_id, stats, info, warnings)
    return 0


def cleanup_failed_run(run_id: str) -> list[str]:
    """확정되지 않은 이번 실행의 흔적을 정리(지우지 않고 옮김). 실패하면 다음 실행의 복구가 맡는다."""
    acts = []
    if (MANIFESTS / f"{run_id}.json").exists():
        return acts
    name = f"BAMLH0A0HYM2_{run_id}.csv"
    for src in (FRED_PENDING_DIR / name, FRED_DIR / name):
        try:
            if src.exists():
                move_file_no_clobber(src, FRED_REJECTED_DIR / name)
                acts.append(f"FRED 스냅샷을 fred_rejected/ 로 옮김({rel(src)})")
        except Exception as e:
            acts.append(f"FRED 스냅샷 정리 실패({type(e).__name__}) - 다음 실행에서 복구")
    for src, kind in ((STAGING / run_id, "staging"), (VERSIONS / run_id, "version")):
        try:
            if src.exists():
                dst = unique_dir(INCOMPLETE / run_id / kind)
                dst.parent.mkdir(parents=True, exist_ok=True)
                os.replace(src, dst)
                acts.append(f"{kind} 폴더를 {rel(dst)} 로 옮김")
        except Exception as e:
            acts.append(f"{kind} 폴더 정리 실패({type(e).__name__}) - 다음 실행에서 복구")
    return acts


def print_summary(run_id, stats, info, warnings):
    print(f"\n완료: data/processed/versions/{run_id}/")
    for n, s in stats.items():
        print(f"  {n}: {s}")
    for c in info["junk_overlap_checks"]:
        print(f"  정크 스프레드 대조 [{c['snapshot']}]: 겹친 {c['overlap_days']}일, "
              f"차이 있는 날 {c['days_with_any_difference']}, 최대 차이 {c['max_abs_difference_pp']}%p, "
              f"허용치 초과 {c['days_over_tolerance']}")
    print(f"  제외된 월: {info['monthly_excluded']}")
    print(f"  리밸런싱일과 달력상 월말: {info['monthly_date_vs_calendar_month_end']}")
    print(f"  정크 스프레드 신호 시차(일:개월수): {info['junk_signal_lag_days']}")
    if warnings:
        print(f"\n경고 {len(warnings)}건:")
        for w in warnings:
            print(f"  - {w}")
    else:
        print("\n경고 없음")
    print(f"기록: data/manifests/{run_id}.json, data/update_log.csv")


def _input_path(m: dict, prefix: str) -> Path | None:
    hits = [p for p in m["inputs"] if p.startswith(prefix)]
    return ROOT / hits[0] if len(hits) == 1 else None


def run_rebuild(run_id: str) -> int:
    """저장된 원본만으로 다시 만들어, 다시 만든 결과·저장된 버전 파일·매니페스트 해시가
    모두 같은지 확인한다(아무것도 쓰지 않음)."""
    rows = read_log()
    manifests = load_manifests()
    missing = missing_logged_manifests(rows, manifests)
    if missing:
        for problem in missing:
            print(f"  문제: {problem}")
        return 1
    targets = list(manifests) if run_id == "all" else [run_id]
    if not targets:
        print("확정된 실행이 없습니다.")
        return 1
    all_ok = True
    for rid in targets:
        print(f"[재현 확인 {rid}]")
        m = manifests.get(rid)
        if m is None:
            print(f"  매니페스트가 없습니다: data/manifests/{rid}.json")
            all_ok = False
            continue
        problems = verify_run(rid, m)
        for p in problems:
            print(f"  문제: {p}")
        missing_inputs = [p for p in m["inputs"] if not (ROOT / p).is_file()]
        if missing_inputs or any("입력 파일이 기록과 다름" in p for p in problems):
            print("  입력이 기록과 달라 다시 만들 수 없습니다 → 재현 실패")
            all_ok = False
            continue
        if sha256_file(HISTORY_FILE) != HISTORY_SHA256:
            print("  PM 원본이 바뀌었습니다 → 재현 실패")
            all_ok = False
            continue
        yahoo = _input_path(m, "data/raw/yahoo/SP500TR_")
        if yahoo is None:
            print("  매니페스트에서 S&P TR 원본을 찾지 못했습니다 → 재현 실패")
            all_ok = False
            continue
        as_of = dt.datetime.fromisoformat(m["as_of_us_eastern"])
        fred = [FRED_DIR / n for n in m["fred_snapshots_used"]]
        outputs, _, _, _ = build(as_of, fred, yahoo, _input_path(m, "data/raw/yahoo/GSPC_"),
                                 _input_path(m, "data/raw/damodaran/histretSP_"),
                                 rules_version=m.get("rules_version", 1))
        ok = not problems
        want_names = {output_name(k) for k in m["outputs"]}
        if set(outputs) != want_names:
            print(f"  출력 파일 목록이 다름: 기록 {sorted(want_names)}, 재생성 {sorted(outputs)}")
            ok = False
        for n, b in outputs.items():
            key = f"data/processed/versions/{rid}/{n}"
            want = m["outputs"].get(key, {}).get("sha256")
            f = ROOT / key
            stored = sha256_file(f) if f.is_file() else None
            regen = sha256_bytes(b)
            same = regen == want == stored
            ok &= same
            print(f"  {n}: 재생성={'일치' if regen == want else '불일치'}, "
                  f"저장본={'일치' if stored == want else ('없음' if stored is None else '불일치')}")
        print("  재현 성공" if ok else "  재현 실패")
        all_ok &= ok
    if len(targets) > 1:
        print("\n전체 재현 성공" if all_ok else "\n재현 실패한 실행이 있습니다")
    return 0 if all_ok else 1


def run_verify() -> int:
    """저장된 원본·버전·기록 상태를 점검한다(아무것도 쓰지 않음)."""
    rows = read_log()
    manifests = load_manifests()
    problems = missing_logged_manifests(rows, manifests) + verify_all(manifests)
    logged_ok = {row["run_id"] for row in rows if row["status"] == "ok"}
    problems += [f"확정 실행의 성공 로그 없음: {rid}" for rid in sorted(manifests.keys() - logged_ok)]
    problems += [f"매니페스트 없는 버전 폴더: {rel(p)}" for p in sorted(VERSIONS.glob("*"))
                 if p.is_dir() and p.name not in manifests]
    if STAGING.exists() and any(STAGING.iterdir()):
        problems.append(f"미완료 준비 폴더가 남아 있음(다음 갱신 때 정리됨): {rel(STAGING)}")
    if FRED_PENDING_DIR.exists() and any(FRED_PENDING_DIR.glob("*.csv")):
        problems.append(f"확정 전 FRED 스냅샷이 남아 있음(다음 갱신 때 정리됨): {rel(FRED_PENDING_DIR)}")
    print(f"확정 실행 {len(manifests)}건 점검")
    for p in problems:
        print(f"  문제: {p}")
    print("이상 없음" if not problems else f"문제 {len(problems)}건")
    return 0 if not problems else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--rebuild", metavar="RUN_ID", help="저장된 원본으로 재현 확인만 한다(all = 전부)")
    g.add_argument("--verify", action="store_true", help="저장된 파일이 기록과 같은지 점검만 한다")
    a = ap.parse_args(argv)

    if a.verify or a.rebuild:
        try:
            return run_verify() if a.verify else run_rebuild(a.rebuild)
        except StopForPM as e:
            print(f"\n[멈춤] {e.public}", file=sys.stderr)
            return 2

    try:
        with acquire_lock():
            return update_locked()
    except LockBusy as e:
        print(f"[실행 안 함] {e}", file=sys.stderr)
        return 3
    except OSError as e:
        print(f"[실행 안 함] 잠금 오류 {type(e).__name__}: {e}", file=sys.stderr)
        return 1


def update_locked() -> int:
    run_id = None
    try:
        run_id, now_utc = new_run_id()
        return run_update(run_id, now_utc)
    except StopForPM as e:
        if run_id is None:
            print(f"[멈춤] {e.public}", file=sys.stderr)
            return 2
        sys.stdout.flush()
        acts = cleanup_failed_run(run_id)
        save_local_detail(run_id, "stop_detail.txt",
                          f"[{e.code}] {e.public}\n\n{e.detail}\n\n정리: {acts}\n")
        print(f"\n[멈춤] {e.public}"
              f"\n처리 결과는 저장하지 않았습니다. PM 확인이 필요합니다."
              f"\n상세 기록(업로드 안 함): data/local/runs/{run_id}/stop_detail.txt",
              file=sys.stderr)
        try:
            append_log({"run_id": run_id, "mode": "update", "status": "stopped",
                        "note": f"[{e.code}] PM 확인 필요"})
        except Exception:
            pass
        return 2
    except Exception as e:
        if run_id is None:
            print(f"[실행 안 함] 시작 준비 중 오류 {type(e).__name__}: {e}", file=sys.stderr)
            return 1
        sys.stdout.flush()
        committed = (MANIFESTS / f"{run_id}.json").exists()
        acts = [] if committed else cleanup_failed_run(run_id)
        tb = traceback.format_exc()
        save_local_detail(run_id, "error.txt", f"{tb}\n정리: {acts}\n")
        if committed:
            status = "failed_after_commit"
            msg = ("결과는 확정됐지만 이후 단계에서 실패했습니다. "
                   "다음 실행이 시작할 때 빠진 성공 로그를 보충합니다.")
        else:
            status = "failed"
            msg = "저장 중 실패해서 이번 결과는 확정하지 않았습니다. 기존 결과는 그대로입니다."
        print(f"\n[오류] {type(e).__name__}\n{msg}"
              f"\n상세 기록(업로드 안 함): data/local/runs/{run_id}/error.txt", file=sys.stderr)
        try:
            append_log({"run_id": run_id, "mode": "update", "status": status,
                        "note": f"오류 상세는 로컬 기록에 보관 / 정리 {len(acts)}건"})
        except Exception:
            pass
        return 1


if __name__ == "__main__":
    sys.exit(main())
