#!/usr/bin/env python3
"""여분 비율(yeobun-ratio) 데이터 갱신 스크립트.

작업지시서 4~6번 단계를 한 번에 실행한다.
  4. 정크 스프레드(ICE BofA US High Yield OAS, FRED: BAMLH0A0HYM2) 최신화
  5. S&P 500 총수익 지수(Yahoo Finance ^SP500TR) 수집
  6. 두 데이터를 월말 기준으로 맞춘 monthly.csv 생성

사용법
  python3 scripts/update_data.py                # 내려받기 + 가공 (평소 "데이터 갱신")
  python3 scripts/update_data.py --rebuild RUN_ID
        # 내려받지 않고, 해당 실행 때 저장된 원본(raw) 스냅샷만으로 다시 만들어서
        # 당시 결과(data/processed/versions/RUN_ID)와 SHA-256이 같은지 확인한다.

원칙
  - 원본(data/raw) 파일은 수정하지 않는다. 새로 받은 파일은 새 이름으로 저장한다.
  - 가공 결과는 data/processed/versions/RUN_ID/ 에 버전별로 남기고,
    data/processed/*.csv 에는 최신본 복사본을 둔다. 이전 버전은 지우지 않는다.
  - 결측/오류는 임의로 보정하지 않는다. 결측은 빈 칸 그대로 둔다.
  - 대조 실패 등 판단이 필요한 상황이면 아무것도 덮어쓰지 않고 멈춘다(종료 코드 2).

표준 라이브러리만 사용한다(추가 설치 불필요).
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import html
import io
import json
import re
import shutil
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

# ---------------------------------------------------------------------------
# 경로와 설정
# ---------------------------------------------------------------------------
ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "data" / "raw"
HISTORY_FILE = RAW / "BAMLH0A0HYM2_history.csv"
# PM이 제공한 원본(1996-12-31 ~ 2026-04-02)의 SHA-256. 원본이 바뀌면 멈춘다.
HISTORY_SHA256 = "51b546aaa3718ef0d477d57467c80e307e1294102f59cad808e8cd224c6fb1b3"

FRED_DIR = RAW / "fred"                  # 대조를 통과한 FRED 스냅샷
FRED_REJECTED_DIR = RAW / "fred_rejected"  # 대조에 실패한 FRED 스냅샷(검토용)
YAHOO_DIR = RAW / "yahoo"
DAMODARAN_DIR = RAW / "damodaran"

PROCESSED = ROOT / "data" / "processed"
VERSIONS = PROCESSED / "versions"
MANIFESTS = ROOT / "data" / "manifests"
UPDATE_LOG = ROOT / "data" / "update_log.csv"

FRED_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=BAMLH0A0HYM2"
YAHOO_URL = ("https://query1.finance.yahoo.com/v8/finance/chart/{sym}"
             "?period1=0&period2={p2}&interval=1d&events=history")
DAMODARAN_URL = ("https://pages.stern.nyu.edu/~adamodar/New_Home_Page/"
                 "datafile/histretSP.html")

JUNK_TOLERANCE = 0.05        # 겹치는 구간 허용 차이(%p). 초과 시 멈추고 PM에게 질문
SP_REVISION_TOLERANCE = 1e-9 # S&P 과거값이 이전 버전과 달라지면 멈춤(소수 2자리 기준 동일해야 함)
START_MONTH = (1997, 1)      # monthly.csv 시작 월
JUNK_MAX_LAG_DAYS = 5        # 월말 신호에 쓴 정크 스프레드 관측일이 이보다 오래되면 경고
DAILY_MOVE_WARN = 0.15       # S&P TR 하루 변동이 ±15%를 넘으면 경고
DAMODARAN_WARN_PP = 1.0      # 연간 수익률이 Damodaran과 1%p 넘게 다르면 경고

# 가공 규칙 버전. 규칙을 바꾸면 올리고, 옛 실행은 --rebuild 때 당시 규칙으로 재현한다.
#   1: 최초(2026-11-28)
#   2: S&P TR의 가장 최근 거래일은 잠정치로 보고 제외(다음 거래일 자료가 생기면 포함).
#      Yahoo가 장 마감 몇 시간 뒤에도 마지막 날 값을 고치는 경우가 있었음(2026-11-27).
RULES_VERSION = 2


class StopForPM(Exception):
    """PM 판단이 필요해서 멈춰야 하는 상황."""


# ---------------------------------------------------------------------------
# 공용 도우미
# ---------------------------------------------------------------------------
def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def sha256_file(p: Path) -> str:
    return sha256_bytes(p.read_bytes())


def rel(p: Path) -> str:
    return str(p.resolve().relative_to(ROOT))


def us_eastern_now() -> dt.datetime:
    """미국 동부 현지 시각(naive). tzdata가 없는 환경을 위해 DST 규칙(2007~)을 직접 계산."""
    utc = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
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
            time.sleep(3 * (i + 1))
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


def explain_missing_last_weekday(d: dt.date) -> str | None:
    """월의 마지막 평일에 S&P 값이 없을 때, 알려진 미국 증시 휴장일이면 이름을 돌려준다."""
    if d == easter(d.year) - dt.timedelta(days=2):
        return "Good Friday"
    if d.month == 5 and d.weekday() == 0 and d.day >= 25:
        return "Memorial Day"
    return None


def write_csv_bytes(header: list[str], rows: list[list[str]]) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(header)
    w.writerows(rows)
    return buf.getvalue().encode("utf-8")


# ---------------------------------------------------------------------------
# 정크 스프레드
# ---------------------------------------------------------------------------
def parse_fred_csv(b: bytes, name: str) -> dict[dt.date, str]:
    text = b.decode("utf-8-sig")
    rows = list(csv.reader(io.StringIO(text)))
    if not rows or [c.strip() for c in rows[0]] != ["observation_date", "BAMLH0A0HYM2"]:
        raise StopForPM(f"{name}: 머리글이 예상과 다릅니다: {rows[:1]}")
    out: dict[dt.date, str] = {}
    for r in rows[1:]:
        if not r:
            continue
        if len(r) != 2:
            raise StopForPM(f"{name}: 형식이 이상한 줄: {r}")
        d = dt.date.fromisoformat(r[0].strip())
        v = r[1].strip()
        if v == ".":       # FRED 구형 결측 표기
            v = ""
        if v:
            try:
                float(v)
            except ValueError:
                raise StopForPM(f"{name}: 숫자가 아닌 값 {d} {v!r}")
        if d in out:
            raise StopForPM(f"{name}: 날짜 중복 {d}")
        out[d] = v
    return out


def merge_junk(history: dict[dt.date, str],
               snapshots: list[tuple[str, dict[dt.date, str]]]):
    """history 위에 FRED 스냅샷을 시간순으로 이어 붙인다.

    - 겹치는 날짜는 기존 값(먼저 들어온 값)을 유지하고, 새 값과 대조만 한다.
    - 차이 > 0.05%p, 빈 값 불일치, 겹치는 구간 안의 날짜 불일치, 이어지는 틈이 있으면 멈춘다.
    """
    merged = {d: (v, "history") for d, v in history.items()}
    checks = []
    for name, snap in snapshots:
        base_max = max(merged)
        overlap = sorted(d for d in snap if d in merged)
        snap_in_range = [d for d in snap if d <= base_max]
        info = {"snapshot": name, "snapshot_first": str(min(snap)), "snapshot_last": str(max(snap)),
                "overlap_days": len(overlap)}
        if not overlap:
            raise StopForPM(f"{name}: 기존 데이터(~{base_max})와 겹치는 날짜가 없습니다. "
                            "틈이 생길 수 있어 멈춥니다.")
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
                diff = round(float(b) - float(a), 6)
                if diff != 0:
                    diffs.append((d, a, b, diff))
            elif bool(a) != bool(b):
                blank_mismatch.append((d, a, b))
        over = [x for x in diffs if abs(x[3]) > JUNK_TOLERANCE + 1e-12]
        info.update({
            "overlap_first": str(o_first), "overlap_last": str(overlap[-1]),
            "overlap_both_valued": n_both,
            "days_with_any_difference": len(diffs),
            "max_abs_difference_pp": max((abs(x[3]) for x in diffs), default=0.0),
            "days_over_tolerance": len(over),
            "blank_mismatch_days": len(blank_mismatch),
            "dates_only_in_existing": len(only_base),
            "dates_only_in_snapshot": len(only_snap),
        })
        checks.append(info)
        problems = []
        if over:
            problems.append("0.05%p 초과 차이: " + ", ".join(
                f"{d} 기존 {a} / 새 {b} (차이 {x:+.2f})" for d, a, b, x in over[:20]))
        if blank_mismatch:
            problems.append("한쪽만 빈 값: " + ", ".join(
                f"{d} 기존 {a!r} / 새 {b!r}" for d, a, b in blank_mismatch[:20]))
        if only_base or only_snap:
            problems.append(f"겹치는 구간의 날짜 목록 불일치: 기존에만 {only_base[:10]}, "
                            f"새 자료에만 {only_snap[:10]}")
        if problems:
            raise StopForPM(f"{name} 대조 실패 → PM 확인 필요\n  - " + "\n  - ".join(problems))
        for d in sorted(snap):
            if d > base_max:
                merged[d] = (snap[d], f"fred:{name}")
    return merged, checks


# ---------------------------------------------------------------------------
# S&P 500 총수익 지수
# ---------------------------------------------------------------------------
def parse_yahoo(b: bytes, name: str, cutoff: dt.datetime) -> tuple[dict[dt.date, float], dict]:
    """Yahoo chart JSON → {날짜: 종가}. cutoff(미국 동부 시각) 이후 끝나지 않은 날은 제외."""
    j = json.loads(b)
    if j.get("chart", {}).get("error"):
        raise StopForPM(f"{name}: Yahoo 오류 {j['chart']['error']}")
    res = j["chart"]["result"][0]
    ts = res.get("timestamp") or []
    closes = res["indicators"]["quote"][0]["close"]
    if len(ts) != len(closes):
        raise StopForPM(f"{name}: 날짜 수와 값 수가 다릅니다")
    out: dict[dt.date, float] = {}
    nulls, dropped_live = [], []
    for t, c in zip(ts, closes):
        # 일봉 타임스탬프는 개장 시각(09:30 ET = 13:30/14:30 UTC) → UTC-5로 바꿔도 날짜는 같다
        d = (dt.datetime.fromtimestamp(t, dt.timezone.utc) - dt.timedelta(hours=5)).date()
        # 장 마감(16:00 ET) 후 여유를 두어 18:00 ET 전인 날은 미확정으로 보고 제외
        if dt.datetime.combine(d, dt.time(18)) > cutoff:
            dropped_live.append(str(d))
            continue
        if c is None:
            nulls.append(str(d))
            continue
        if c <= 0:
            raise StopForPM(f"{name}: 0 이하 값 {d} {c}")
        if d in out and abs(out[d] - c) > 1e-6:
            raise StopForPM(f"{name}: 같은 날짜에 다른 값 {d}")
        out[d] = c
    meta = {"symbol": res["meta"].get("symbol"), "rows": len(out), "null_close_days": nulls,
            "dropped_unfinished_days": dropped_live}
    return out, meta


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
          gspc_raw: Path | None, damodaran_raw: Path | None, rules_version: int = RULES_VERSION):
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
    sp_raw, sp_meta = parse_yahoo(yahoo_raw.read_bytes(), yahoo_raw.name, as_of)
    if sp_meta["null_close_days"]:
        warnings.append(f"S&P TR 값이 비어 있는 날(제외하지 않고 결측으로 둠): "
                        f"{sp_meta['null_close_days']}")
    # Yahoo는 float32 근삿값을 준다(예: [값 생략]). 공식 지수는 소수 2자리이므로 반올림.
    sp = {d: round(v, 2) for d, v in sp_raw.items()}
    max_round = max(abs(sp_raw[d] - sp[d]) / sp[d] for d in sp)
    sp_dates = sorted(sp)
    if rules_version >= 2:
        # 가장 최근 거래일은 잠정치 → 제외(원본 스냅샷에는 그대로 남아 있음)
        last = sp_dates.pop()
        del sp[last]
        sp_meta["provisional_last_day_excluded"] = str(last)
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
            big_moves.append(f"{b} {r:+.1%}")
        if (b - a).days > 4:
            long_gaps.append(f"{a}→{b}")
    info["sp500tr_gaps_over_4_days"] = long_gaps
    if big_moves:
        warnings.append(f"S&P TR 하루 변동 ±{DAILY_MOVE_WARN:.0%} 초과: {big_moves}")

    # 교차점검 1: ^GSPC(가격지수)와 거래일 목록 비교
    if gspc_raw and gspc_raw.exists():
        gspc, _ = parse_yahoo(gspc_raw.read_bytes(), gspc_raw.name, as_of)
        lo, hi = sp_dates[0], sp_dates[-1]
        g = {d for d in gspc if lo <= d <= hi}
        s = set(sp_dates)
        info["gspc_trading_day_check"] = {
            "missing_in_sp500tr": sorted(map(str, g - s)),
            "missing_in_gspc": sorted(map(str, s - g)),
        }
        if g != s:
            warnings.append(f"^SP500TR 과 ^GSPC 거래일 불일치: "
                            f"{info['gspc_trading_day_check']}")
    else:
        warnings.append("^GSPC 거래일 교차점검을 하지 못함(자료 없음)")

    # 교차점검 2: Damodaran 연간 수익률(배당 포함)과 비교 (독립 출처, 근사 계산이라 소폭 차이는 정상)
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
        info["damodaran_annual_check"] = {
            "years": len(comp),
            "first_year": comp[0]["year"] if comp else None,
            "last_year": comp[-1]["year"] if comp else None,
            "max_abs_diff_pp": max((abs(c["diff_pp"]) for c in comp), default=None),
            "mean_diff_pp": round(sum(c["diff_pp"] for c in comp) / len(comp), 3) if comp else None,
        }
        # 연도별 수치는 데이터에 해당하므로 업로드되지 않는 checks_detail.json 에만 남긴다
        detail["damodaran_annual_comparison"] = comp
        bad = [c for c in comp if abs(c["diff_pp"]) > DAMODARAN_WARN_PP]
        if bad:
            warnings.append(f"Damodaran 연간 수익률과 {DAMODARAN_WARN_PP}%p 넘게 다른 해: {bad}")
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
    months = sorted(m for m in by_month if m >= START_MONTH)
    for (y, m) in months:
        T = by_month[(y, m)][-1]          # 그 달 마지막 거래일(리밸런싱 시점)
        later = sp_dates[-1] > month_end(y, m)
        if not later or as_of.date() <= month_end(y, m):
            excluded.append(f"{y:04d}-{m:02d}: 미완료 월(다음 달 S&P 자료가 아직 없음)")
            continue
        idx = sp_dates.index(T)
        T_prev = sp_dates[idx - 1]
        if junk_last_row < T_prev:
            excluded.append(f"{y:04d}-{m:02d}: 정크 스프레드가 {T_prev}까지 갱신되지 않음")
            continue
        # 발표 시차: ICE 종가 기준 OAS는 당일 장 마감 후 산출되고 FRED에는 다음 날 올라온다.
        # → 리밸런싱일(T) 당일 값은 쓰지 않고, T보다 앞선 날짜 중 가장 최근 값을 쓴다.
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
        if T != lw:
            why = explain_missing_last_weekday(lw)
            not_last_weekday.append(f"{y:04d}-{m:02d}: 마지막 평일 {lw} 대신 {T} ({why or '설명 안 됨'})")
            if why is None:
                warnings.append(f"{y:04d}-{m:02d}: 마지막 평일 {lw}에 S&P 값이 없고 알려진 휴장일도 아님")
        same_day = merged.get(T, ("", ""))[0]
        monthly.append([str(T), f"{sp[T]:.2f}", merged[obs][0]])
        audit.append([f"{y:04d}-{m:02d}", str(T), f"{sp[T]:.2f}", str(T_prev), f"{sp[T_prev]:.2f}",
                      merged[obs][0], str(obs), str(lag), same_day, str(lw)])

    info["monthly_excluded"] = excluded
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
# 실행
# ---------------------------------------------------------------------------
def append_log(row: dict):
    header = ["run_id", "mode", "as_of_us_eastern", "status", "junk_last", "sp500tr_last",
              "monthly_first", "monthly_last", "monthly_rows", "warnings", "note"]
    new = not UPDATE_LOG.exists()
    with UPDATE_LOG.open("a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=header, lineterminator="\n")
        if new:
            w.writeheader()
        w.writerow({k: row.get(k, "") for k in header})


def check_history():
    if not HISTORY_FILE.exists():
        raise StopForPM(f"원본 파일이 없습니다: {rel(HISTORY_FILE)}")
    h = sha256_file(HISTORY_FILE)
    if h != HISTORY_SHA256:
        raise StopForPM(f"원본 파일이 바뀌었습니다(SHA-256 불일치): {rel(HISTORY_FILE)}")


def verify_saved_snapshots(paths: list[Path]):
    """이전에 저장한 원본 스냅샷이 당시 매니페스트의 SHA-256과 같은지 확인(원본 수정 감지)."""
    for p in paths:
        rid = p.stem.split("_")[-1]
        mf = MANIFESTS / f"{rid}.json"
        if not mf.exists():
            raise StopForPM(f"{rel(p)}: 이 스냅샷을 기록한 매니페스트({rel(mf)})가 없습니다")
        want = json.loads(mf.read_text(encoding="utf-8"))["inputs"].get(rel(p))
        if want != sha256_file(p):
            raise StopForPM(f"{rel(p)}: 저장된 원본 스냅샷이 기록과 다릅니다(수정됨)")


def save_readonly(p: Path, b: bytes):
    p.write_bytes(b)
    p.chmod(0o444)


def check_sp_revisions(outputs: dict, info: dict):
    """S&P 과거값이 직전 성공 실행의 결과와 달라졌는지 확인(과거 결과 재현성 보호)."""
    runs = sorted(d.name for d in VERSIONS.glob("*") if d.is_dir()) if VERSIONS.exists() else []
    if not runs:
        return
    prev = runs[-1]
    prev_sp = VERSIONS / prev / "sp500tr.csv"
    pm = json.loads((MANIFESTS / f"{prev}.json").read_text(encoding="utf-8"))
    old = {r["date"]: r["sp500tr"] for r in csv.DictReader(prev_sp.open(encoding="utf-8"))}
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
        raise StopForPM(f"Yahoo S&P TR 과거값이 이전 버전({prev})과 다릅니다. "
                        f"사라진 날 {missing[:10]}, 바뀐 값 {changed[:10]} → PM 확인 필요")


def run_update(run_id: str, now_utc: dt.datetime) -> int:
    check_history()
    as_of = us_eastern_now()
    if (VERSIONS / run_id).exists():
        raise SystemExit("같은 RUN_ID가 이미 있습니다. 잠시 후 다시 실행하세요.")
    print(f"[실행 {run_id}] 기준 시각(미국 동부) {as_of:%Y-%m-%d %H:%M}")

    # 내려받기 (FRED는 기본 User-Agent에만 응답, Yahoo는 브라우저형 User-Agent 필요)
    p2 = int(now_utc.timestamp()) + 86400
    print("  FRED BAMLH0A0HYM2 내려받는 중...")
    fred_b = fetch(FRED_URL, None)
    print("  Yahoo ^SP500TR 내려받는 중...")
    yahoo_b = fetch(YAHOO_URL.format(sym="%5ESP500TR", p2=p2), "Mozilla/5.0")
    gspc_b = dam_b = None
    try:
        print("  Yahoo ^GSPC(거래일 교차점검용) 내려받는 중...")
        gspc_b = fetch(YAHOO_URL.format(sym="%5EGSPC", p2=p2), "Mozilla/5.0")
    except Exception as e:
        print(f"  경고: ^GSPC 실패 {e}")
    try:
        print("  Damodaran 연간 수익률(교차점검용) 내려받는 중...")
        dam_b = fetch(DAMODARAN_URL, "Mozilla/5.0")
    except Exception as e:
        print(f"  경고: Damodaran 실패 {e}")

    # 원본 스냅샷 저장(새 이름, 덮어쓰지 않음)
    for d in (FRED_DIR, YAHOO_DIR, DAMODARAN_DIR):
        d.mkdir(parents=True, exist_ok=True)
    fred_new = FRED_DIR / f"BAMLH0A0HYM2_{run_id}.csv"
    yahoo_new = YAHOO_DIR / f"SP500TR_{run_id}.json"
    gspc_new = YAHOO_DIR / f"GSPC_{run_id}.json" if gspc_b else None
    dam_new = DAMODARAN_DIR / f"histretSP_{run_id}.html" if dam_b else None
    save_readonly(yahoo_new, yahoo_b)
    if gspc_new:
        save_readonly(gspc_new, gspc_b)
    if dam_new:
        save_readonly(dam_new, dam_b)

    # FRED 스냅샷은 대조를 통과해야 fred/ 에 들어간다. 일단 임시로 둔 뒤 build.
    prior_fred = sorted(FRED_DIR.glob("BAMLH0A0HYM2_*.csv"))
    verify_saved_snapshots(prior_fred)
    with tempfile.TemporaryDirectory() as td:
        tmp_fred = Path(td) / fred_new.name
        tmp_fred.write_bytes(fred_b)
        try:
            outputs, stats, info, warnings = build(as_of, prior_fred + [tmp_fred], yahoo_new,
                                                   gspc_new, dam_new)
            check_sp_revisions(outputs, info)
        except StopForPM:
            # 어느 단계에서 멈추든 새 FRED 스냅샷은 '사용됨(fred/)'에 넣지 않는다
            FRED_REJECTED_DIR.mkdir(parents=True, exist_ok=True)
            save_readonly(FRED_REJECTED_DIR / fred_new.name, fred_b)
            raise
    save_readonly(fred_new, fred_b)

    # 결과 저장: 버전 폴더(영구 보존) + 최신본 복사
    vdir = VERSIONS / run_id
    vdir.mkdir(parents=True)
    for name, b in outputs.items():
        (vdir / name).write_bytes(b)
        shutil.copyfile(vdir / name, PROCESSED / name)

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
        "inputs": {rel(p): sha256_file(p) for p in
                   [HISTORY_FILE] + sorted(FRED_DIR.glob("BAMLH0A0HYM2_*.csv")) +
                   [yahoo_new] + [x for x in (gspc_new, dam_new) if x]},
        "fred_snapshots_used": [p.name for p in sorted(FRED_DIR.glob("BAMLH0A0HYM2_*.csv"))],
        "outputs": {f"data/processed/versions/{run_id}/{n}": {"sha256": sha256_bytes(b),
                                                              **stats[n]}
                    for n, b in outputs.items()},
        "checks": info,
        "warnings": warnings,
    }
    MANIFESTS.mkdir(parents=True, exist_ok=True)
    (MANIFESTS / f"{run_id}.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    ms = stats["monthly.csv"]
    append_log({"run_id": run_id, "mode": "update",
                "as_of_us_eastern": manifest["as_of_us_eastern"], "status": "ok",
                "junk_last": stats["junk_spread_daily.csv"]["last"],
                "sp500tr_last": stats["sp500tr.csv"]["last"],
                "monthly_first": ms["first"], "monthly_last": ms["last"],
                "monthly_rows": ms["rows"], "warnings": len(warnings)})

    print_summary(run_id, stats, info, warnings)
    return 0


def print_summary(run_id, stats, info, warnings):
    print(f"\n완료: data/processed/versions/{run_id}/ (최신본은 data/processed/)")
    for n, s in stats.items():
        print(f"  {n}: {s}")
    for c in info["junk_overlap_checks"]:
        print(f"  정크 스프레드 대조 [{c['snapshot']}]: 겹친 {c['overlap_days']}일, "
              f"차이 있는 날 {c['days_with_any_difference']}, 최대 차이 {c['max_abs_difference_pp']}%p, "
              f"허용치 초과 {c['days_over_tolerance']}")
    print(f"  제외된 월: {info['monthly_excluded']}")
    print(f"  정크 스프레드 신호 시차(일:개월수): {info['junk_signal_lag_days']}")
    if warnings:
        print(f"\n경고 {len(warnings)}건:")
        for w in warnings:
            print(f"  - {w}")
    else:
        print("\n경고 없음")
    print(f"기록: data/manifests/{run_id}.json, data/update_log.csv")


def run_rebuild(run_id: str) -> int:
    """저장된 원본만으로 다시 만들어 당시 결과와 같은지 확인(아무것도 덮어쓰지 않음)."""
    check_history()
    m = json.loads((MANIFESTS / f"{run_id}.json").read_text(encoding="utf-8"))
    for p, h in m["inputs"].items():
        if sha256_file(ROOT / p) != h:
            print(f"원본 스냅샷이 달라졌습니다: {p}")
            return 1
    as_of = dt.datetime.fromisoformat(m["as_of_us_eastern"])
    fred = [FRED_DIR / n for n in m["fred_snapshots_used"]]
    gspc = YAHOO_DIR / f"GSPC_{run_id}.json"
    dam = DAMODARAN_DIR / f"histretSP_{run_id}.html"
    outputs, _, _, _ = build(as_of, fred, YAHOO_DIR / f"SP500TR_{run_id}.json",
                             gspc if gspc.exists() else None, dam if dam.exists() else None,
                             rules_version=m.get("rules_version", 1))
    ok = True
    for n, b in outputs.items():
        want = m["outputs"][f"data/processed/versions/{run_id}/{n}"]["sha256"]
        same = sha256_bytes(b) == want
        ok &= same
        print(f"  {n}: {'일치' if same else '불일치'}")
    print("재현 성공" if ok else "재현 실패")
    return 0 if ok else 1


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--rebuild", metavar="RUN_ID", help="저장된 원본으로 재현 확인만 한다")
    a = ap.parse_args()
    now_utc = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
    run_id = now_utc.strftime("%Y%m%dT%H%M%SZ")
    try:
        return run_rebuild(a.rebuild) if a.rebuild else run_update(run_id, now_utc)
    except StopForPM as e:
        sys.stdout.flush()
        print(f"\n[멈춤] {e}\n처리 결과는 저장하지 않았습니다. PM 확인이 필요합니다.", file=sys.stderr)
        if not a.rebuild:
            append_log({"run_id": run_id, "mode": "update", "status": "stopped",
                        "note": str(e)[:500]})
        return 2


if __name__ == "__main__":
    sys.exit(main())
