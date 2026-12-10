#!/usr/bin/env python3
"""여분비율(Redundancy Ratio, RR) 백테스트 엔진 v1.7.

시나리오(scenarios/*.json)에 적힌 조건과 참가자 규칙으로, 확정된 데이터 버전의 monthly.csv 를 읽어
참가자별 월별 재무 상태와 최종 평가를 계산한다. 계산 엔진(이 파일)과 시나리오(조건·참가자)는 분리돼 있다.

사용법
  python3 scripts/backtest.py --scenario scenarios/<시나리오>.json   # 실행 → results/backtest_<시나리오>_<RUN_ID>/
  python3 scripts/backtest.py --reproduce results/backtest_<시나리오>_<RUN_ID>   # 저장된 시나리오로 다시 계산해 SHA-256 비교

종료 코드: 0 = 성공(재현 확인 일치), 1 = 입력·시나리오 오류 또는 재현 불일치.

정의 (CLAUDE.md / AGENTS.md 1장)
  순자산 = 주식평가액 + 현금 − 부채,  RR = (현금 − 부채) / 순자산
  월별 순서: ① 기존 주식에 그 달 수익률 반영
            ①-b 전월 말 현금·부채에 이자 정산(월복리, 연이율 ÷ 12)
                현금 × (1 + cash_rate / 12), 부채 × (1 + borrow_rate / 12)
            ② 순자산 확인(파산 판정, 첫 달 제외) ③ 노동소득 투입
            ④ 그 달 말 신호로 목표 RR 계산 ⑤ 리밸런싱 ⑥ 기록
  첫 달(초기 자산 0)은 수익률 반영·이자 정산·파산 판정을 하지 않는다.
  목표 주식액 = 순자산 × (1 − 목표 RR)
  절제형(고정 RR 포함): 주식 = 목표 주식액 / 인내형: 주식 = max(현재 주식평가액, 목표 주식액)
  순자산 − 주식 > 0 이면 현금, < 0 이면 부채(현금과 부채를 동시에 갖지 않는다).

v1.2 변경(v1.0 대비): 시나리오의 borrow_rate(차입 연이율)·cash_rate(저축 연이율)를 0 이상의 유한한 숫자로 받아
위 ①-b 이자 정산을 한다. 두 값이 0이면 v1.0과 비트 단위로 같은 결과를 낸다(v1.0 결과의 --reproduce 일치).
v1.3은 SP500TR, NIKKEI225, AMZN 전장을 지원한다. v1.0의 핵심 시뮬레이션 수식과
v1.2에서 추가한 이자 정산 수식은 동일하다. 초기 자산·거래비용·세금은 0만 받는다.
v1.4는 해당 월의 연이율을 지정하는 rate_schedule 과 결과 위치를 지정하는 --results-dir 를 지원한다.
v1.5는 확정 SP500TR 월말 낙폭을 전장에 관계없이 같은 YYYY-MM에 맞춰 쓰는 기다려전문가 신호를 추가한다.
목표 RR은 낙폭의 이차함수로 계산하며, 재현 시 신호 자료의 SHA-256도 대조한다.
v1.6 공식 시나리오는 기존 junk_spread 신호와 매수·매도가 가능한 restrained 방식으로 눈치가백단을 추가한다.
미국 정크 스프레드 3% 이하에서 목표 RR은 −50%, 9% 이상에서 +30%다. 사이를 직선 보간하면
스프레드를 소수 비율 js_ratio 로 표기할 때 −0.50 + (40/3) × (js_ratio − 0.03)과 같다.
HSI 전장은 v1.6의 전장 로더를 사용하고 홍콩과 미국의 마감 시차를 실행 가정에 기록한다.
v1.7은 기다려전문가의 신호를 확정 SP500TR 일별 종가에서 고른다. 미국·아마존은 리밸런싱일
당일 또는 그 이전, 니케이225·항셍·코스피·황금은 리밸런싱일 이전 마지막 NYSE 종가를 사용한다.
시나리오 시작 월부터 선정한 월별 관측점으로 고점을 추적한다. 같은 YYYY-MM 매칭은 v1.5·v1.6 재현에만 쓴다.
황금(GOLD)은 배당·이자가 없는 CNBC/Refinitiv 장외 현물 가격(XAU/USD, USD/oz)이다.
1999-12-21부터 XAU=, 그 전에는 XAU=X를 사용하고 각 월 마지막 월~금 관측일에 리밸런싱한다.
기다려전문가는 prior_nyse_close, JS는 latest_before로 리밸런싱일 이전 신호를 고른다.
"""

import argparse
import csv
import hashlib
import io
import json
import math
import os
import re
import sys
from bisect import bisect_left, bisect_right
from datetime import date, datetime, timezone
from pathlib import Path
from unicodedata import east_asian_width

ENGINE_VERSION = "1.7"
ROOT = Path(__file__).resolve().parent.parent
RUN_ID_RE = re.compile(r"^\d{8}T\d{6}Z$")

ASSETS = {
    "SP500TR": {
        "manifest_rel": "data/manifests/{run_id}.json",
        "monthly_rel": "data/processed/versions/{run_id}/monthly.csv",
        "daily_rel": "data/processed/versions/{run_id}/sp500tr.csv",
        "price_col": "sp500tr",
        "sp500_alignment": "same_session",
    },
    "NIKKEI225": {
        "manifest_rel": "data/manifests/nikkei225/{run_id}.json",
        "monthly_rel": "data/processed/nikkei225/versions/{run_id}/monthly.csv",
        "price_col": "nikkei225",
        "sp500_alignment": "prior_nyse_close",
    },
    "AMZN": {
        "manifest_rel": "data/manifests/amzn/{run_id}.json",
        "monthly_rel": "data/processed/amzn/versions/{run_id}/monthly.csv",
        "price_col": "amzn",
        "sp500_alignment": "same_session",
    },
    "HSI": {
        "manifest_rel": "data/manifests/hsi/{run_id}.json",
        "monthly_rel": "data/processed/hsi/versions/{run_id}/monthly.csv",
        "price_col": "hsi",
        "sp500_alignment": "prior_nyse_close",
    },
    "KOSPI": {
        "manifest_rel": "data/manifests/kospi/{run_id}.json",
        "monthly_rel": "data/processed/kospi/versions/{run_id}/monthly.csv",
        "price_col": "kospi",
        "sp500_alignment": "prior_nyse_close",
    },
    "GOLD": {
        "manifest_rel": "data/manifests/gold/{run_id}.json",
        "monthly_rel": "data/processed/gold/versions/{run_id}/monthly.csv",
        "price_col": "gold",
        "sp500_alignment": "prior_nyse_close",
    },
}

STYLES = {"restrained": "절제형", "patient": "인내형"}
SIGNALS = ("fixed", "junk_spread", "drawdown", "sp500_mdd_quadratic")
SP500_START_MONTH = "1997-01"

RECORD_COLUMNS = [
    "date", "participant", "status", "cum_income", "net_worth_before_income",
    "stock", "cash", "debt", "net_worth", "target_rr", "actual_rr", "buy", "sell",
]
SUMMARY_COLUMNS = [
    "rank", "participant", "name", "status", "last_date", "final_net_worth", "cum_income",
    "irr_annual", "mdd", "max_debt", "bankrupt_date",
]

ASSUMPTIONS = [
    "JS 계열(채권순환맨·채권추세맨)은 미국 정크 스프레드의 리밸런싱일보다 앞선 날짜 중 최신 관측값을 쓴다. "
    "리밸런싱일 장 마감 전에 공개됐다고 가정한다(전체 기간 확인 안 됨).",
    "MDD 계열(주식순환맨·주식추세맨)은 각 전장 자체 지수의 시작 월(1997-01) 말부터 "
    "해당 월까지 추적한 월말 역사적 고점 대비 하락률을 쓴다. "
    "리밸런싱일 종가로 신호를 계산하고 같은 종가에 체결한다고 가정한다(실제로는 그대로 체결할 수 없음).",
    "새 비중은 리밸런싱 다음 달 수익률부터 적용한다.",
    "IRR은 매월 같은 간격의 현금흐름(매월 말 노동소득 투입, 마지막 달 말 최종 순자산 회수)으로 계산해 연환산한다.",
    "최대낙폭은 노동소득 효과를 뺀 월 수익률(소득 투입 전 순자산 / 전월 최종 순자산 − 1)의 누적 지수로 계산한다.",
    "현금·부채 이자는 매월 말 수익률 반영 직전 잔고(전월 말 현금·부채)에 월복리(연이율 ÷ 12)로 정산한 뒤 파산 판정·소득 투입·리밸런싱을 한다. "
    "첫 달은 정산하지 않는다. 최대낙폭의 월 수익률(소득 투입 전 순자산)에도 이자가 포함된다.",
]


def assumptions_for(start_month, has_rate_schedule=False, sp500_start_month=None, *,
                    asset=None, sp500_alignment=None):
    assumptions = [text.replace("시작 월(1997-01) 말", f"시작 월({start_month}) 말") for text in ASSUMPTIONS]
    if asset == "HSI":
        assumptions[0] = (
            "HSI는 HKEX 일반장의 연속매매 종료인 홍콩 시각 16:00 HKT를 시차 기준으로 삼는다. "
            "마감 경매가 있는 날에도 같은 날짜 NYSE 마감보다 이르다. "
            "JS 계열은 HKEX 월말 거래일보다 앞선 날짜의 최신 비공백 미국 정크 스프레드를 사용한다. "
            "홍콩 마감 전에 공개됐다고 가정한다(전체 기간 확인 안 됨)."
        )
    if asset == "KOSPI":
        assumptions[0] = (
            "KOSPI는 서울 KRX 정규장 마감(15:30 KST, 2016-08-01 이전 통상 15:00 KST)을 "
            "시차 기준으로 삼는다. KRX 마감은 같은 날짜 NYSE 마감보다 이르다. "
            "JS 계열은 KRX 월말 거래일보다 앞선 날짜의 최신 비공백 미국 정크 스프레드를 사용한다. "
            "서울 마감 전에 공개됐다고 가정한다(전체 기간 확인 안 됨)."
        )
    if asset == "GOLD":
        assumptions[0] = (
            "GOLD는 배당·이자가 없는 장외 현물 가격(XAU/USD, USD/oz)이다. "
            "CNBC/Refinitiv의 XAU=를 1999-12-21부터, XAU=X를 그 전까지 사용한다. "
            "각 월 마지막 월~금 관측일을 리밸런싱일 D_t로 쓴다. "
            "관측 시각이 NYSE 16:00 ET 마감 이후인지 확인할 수 없어 기다려전문가는 "
            "D_t 이전의 마지막 NYSE 종가(prior_nyse_close)를 사용한다. "
            "JS 계열은 D_t보다 앞선 최신 비공백 미국 정크 스프레드(latest_before)를 사용하며 "
            "리밸런싱 전에 공개됐다고 가정한다(전체 기간 확인 안 됨)."
        )
    if has_rate_schedule:
        assumptions.append(
            "구간별 금리(rate_schedule)는 월 t의 1-b 이자 정산에 월 t가 속한 구간의 연이율 ÷ 12를 사용한다. "
            "전월 말 현금·부채에 적용하며 첫 달은 정산하지 않는다."
        )
    if sp500_alignment is not None:
        if sp500_alignment == "prior_nyse_close":
            timing = (
                "리밸런싱일 이전 마지막 NYSE 종가(prior_nyse_close)를 사용한다. "
                "이미 마감된 직전 NYSE 종가만 사용해 미래 정보를 쓰지 않는다."
            )
        else:
            timing = (
                "리밸런싱일 당일 또는 그 이전 마지막 NYSE 종가(same_session)를 사용한다. "
                "당일 종가를 쓰는 경우 같은 종가에 체결한다고 가정한다."
            )
        assumptions.append(
            "기다려전문가는 미국 S&P 500 총수익 지수(SP500TR) 확정본의 일별 자료에서 "
            f"선택한 종가를 시작 월({start_month})부터 매월 한 점씩 쌓아 고점 대비 낙폭을 계산한다. "
            "목표 RR은 임계 낙폭 미만에서 base_rr − coeff × 낙폭², 임계 이상에서 floor_rr이다. "
            + timing
        )
    elif sp500_start_month is not None:
        timing = "두 전장의 월말 거래일과 마감 시각이 달라도 같은 달의 종가가 확정된 것으로 가정한다."
        if asset == "HSI":
            timing = (
                "NYSE 월말 종가가 HKEX 월말 마감 뒤에 확정되는 달에는 "
                "홍콩 종가 체결 시점에 아직 알 수 없었던 미국 월말 낙폭(sp500_mdd)을 사용하는 가정이다."
            )
        assumptions.append(
            f"기다려전문가는 미국 S&P 500 총수익 지수(SP500TR) 확정본의 {sp500_start_month} 월말부터 "
            "추적한 고점 대비 낙폭을 전장 자료와 YYYY-MM 기준으로 맞춘다. "
            "목표 RR은 임계 낙폭 미만에서 base_rr − coeff × 낙폭², 임계 이상에서 floor_rr이다. "
            + timing
        )
    return assumptions


class InputError(Exception):
    """시나리오나 입력 데이터가 기대와 다름(실행 중단)."""


# ---------------------------------------------------------------- 공통

def sha256_bytes(b):
    return hashlib.sha256(b).hexdigest()


def sha256_file(p):
    return sha256_bytes(Path(p).read_bytes())


def _finite_number(x, what):
    """JSON 숫자(int·float, bool 제외)를 유한한 float 로 바꾼다. 실수 범위를 넘는 정수도 거부한다."""
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        raise InputError(f"{what}: 유한한 숫자가 아님")
    try:
        val = float(x)
    except OverflowError:
        raise InputError(f"{what}: 유한한 숫자가 아님(실수 범위 초과)")
    if not math.isfinite(val):
        raise InputError(f"{what}: 유한한 숫자가 아님")
    return val


MONTH_RE = re.compile(r"\d{4}-(0[1-9]|1[0-2])")
NONFINITE_MSG = "계산 중 유한하지 않은 값 발생(이율 또는 입력 범위 초과)"


def _require_finite(*values):
    """계산 중간값이 모두 유한한지 확인한다(극단적 이율 등으로 inf·nan 이 생기면 결과를 만들지 않는다)."""
    for v in values:
        if not math.isfinite(v):
            raise InputError(NONFINITE_MSG)


def fmt(x):
    """CSV용 숫자 표기. 왕복 가능한 최단 표기(repr)를 쓰고 −0 은 0 으로 적는다."""
    if x is None:
        return ""
    x = float(x) + 0.0
    if not math.isfinite(x):            # 최종 방어선: inf·nan 을 결과 파일에 적지 않는다
        raise InputError("출력할 수치가 유한하지 않음")
    return repr(x)


# ---------------------------------------------------------------- 시나리오

def _month_index(ym):
    return int(ym[:4]) * 12 + int(ym[5:7])


def _validate_rates(sc):
    rate_keys = ("borrow_rate", "cash_rate")
    schedule = sc.get("rate_schedule")
    if schedule is None:
        for key in rate_keys:
            if _finite_number(sc[key], key) < 0:
                raise InputError(f"시나리오: {key} 는 0 이상이어야 함")
        return

    if any(sc[key] is not None for key in rate_keys):
        raise InputError("시나리오: rate_schedule 지정 시 borrow_rate·cash_rate 는 모두 null 이어야 함")
    if not isinstance(schedule, list) or not schedule:
        raise InputError("시나리오: rate_schedule 은 비어 있지 않은 배열이어야 함")

    previous_end = None
    for i, segment in enumerate(schedule):
        label = f"rate_schedule {i + 1}구간"
        if not isinstance(segment, dict) or not {"from", "to", *rate_keys}.issubset(segment):
            raise InputError(f"{label}: from, to, borrow_rate, cash_rate 가 있는 객체여야 함")
        start, end = segment["from"], segment["to"]
        if not isinstance(start, str) or not MONTH_RE.fullmatch(start):
            raise InputError(f"{label}: from 형식 오류(문자열 YYYY-MM)")
        if end is None:
            if i != len(schedule) - 1:
                raise InputError(f"{label}: to 는 마지막 구간에서만 null 가능")
        elif not isinstance(end, str) or not MONTH_RE.fullmatch(end):
            raise InputError(f"{label}: to 형식 오류(문자열 YYYY-MM 또는 null)")

        start_index = _month_index(start)
        end_index = _month_index(end) if end is not None else None
        if end_index is not None and start_index > end_index:
            raise InputError(f"{label}: from 이 to 보다 늦음")
        if i == 0 and start_index > _month_index(sc["start_month"]):
            raise InputError(f"{label}: from 이 시나리오 start_month 보다 늦음")
        if previous_end is not None and start_index != previous_end + 1:
            raise InputError(f"{label}: 이전 구간 다음 달에 시작해야 함(겹침·누락·역순 불가)")
        for key in rate_keys:
            if _finite_number(segment[key], f"{label}.{key}") < 0:
                raise InputError(f"{label}: {key} 는 0 이상이어야 함")
        previous_end = end_index

    end_month = sc.get("end_month")
    if end_month is not None and previous_end is not None and previous_end < _month_index(end_month):
        raise InputError("시나리오: rate_schedule 마지막 구간의 to 가 end_month 보다 앞섬")


def _sp500_signal_source(signal):
    return (signal.get("sp500_data_run_id"), signal.get("sp500_start_month", SP500_START_MONTH),
            signal.get("sp500_alignment"))


def _scenario_sp500_source(scenario):
    for participant in scenario["participants"]:
        signal = participant["signal"]
        if signal["type"] == "sp500_mdd_quadratic":
            return _sp500_signal_source(signal)
    return None


def validate_scenario(sc, *, for_reproduce=False):
    if not isinstance(sc, dict):
        raise InputError("시나리오: JSON 객체가 아님")
    for key in ("scenario_id", "participant_rules_version", "data_run_id", "asset", "start_month",
                "initial_assets", "monthly_income", "borrow_rate", "cash_rate",
                "transaction_cost", "tax", "participants"):
        if key not in sc:
            raise InputError(f"시나리오: '{key}' 항목 없음")
    for key in ("scenario_id", "participant_rules_version", "data_run_id"):
        if not isinstance(sc[key], str):
            raise InputError(f"시나리오: {key} 는 문자열이어야 함")
    if not re.fullmatch(r"[0-9A-Za-z._-]+", sc["scenario_id"]):
        raise InputError("시나리오: scenario_id 형식 오류")
    if not RUN_ID_RE.match(sc["data_run_id"]):
        raise InputError("시나리오: data_run_id 형식 오류")
    if not isinstance(sc["asset"], str) or sc["asset"] not in ASSETS:
        raise InputError(f"시나리오: 지원하지 않는 asset (지원 자산: {', '.join(ASSETS)})")
    for key in ("initial_assets", "transaction_cost", "tax"):
        if _finite_number(sc[key], key) != 0:
            raise InputError(f"시나리오: v{ENGINE_VERSION} 엔진은 {key}=0 만 지원")
    if _finite_number(sc["monthly_income"], "monthly_income") <= 0:
        raise InputError("시나리오: monthly_income 은 0보다 커야 함")
    # start_month 는 필수(null 불가), end_month 는 없거나 null 이면 자료 끝까지. 둘 다 문자열 YYYY-MM.
    for key, required in (("start_month", True), ("end_month", False)):
        v = sc.get(key)
        if v is None and not required:
            continue
        if not isinstance(v, str) or not MONTH_RE.fullmatch(v):
            raise InputError(f"시나리오: {key} 형식 오류(문자열 YYYY-MM)")
    if sc.get("end_month") is not None and sc["end_month"] < sc["start_month"]:
        raise InputError("시나리오: end_month 가 start_month 보다 앞섬")
    _validate_rates(sc)
    ps = sc["participants"]
    if not isinstance(ps, list) or not ps:
        raise InputError("시나리오: participants 가 비어 있음")
    seen = set()
    sp500_source = None
    for p in ps:
        if not isinstance(p, dict):
            raise InputError("시나리오: participants 의 각 항목은 JSON 객체여야 함")
        short = p.get("short")
        if not isinstance(short, str) or not short or short in seen:
            raise InputError("시나리오: 참가자 short 이름이 없거나(문자열 아님 포함) 중복")
        seen.add(short)
        if not isinstance(p.get("name"), str) or not p["name"]:
            raise InputError(f"시나리오: {short} 의 name 이 없거나 문자열이 아님")
        if not isinstance(p.get("style"), str) or p["style"] not in STYLES:
            raise InputError(f"시나리오: {short} 의 style 은 restrained/patient 중 하나")
        sig = p.get("signal")
        if not isinstance(sig, dict):
            raise InputError(f"시나리오: {short} 의 signal 은 JSON 객체여야 함")
        t = sig.get("type")
        if t not in SIGNALS:
            raise InputError(f"시나리오: {short} 의 signal.type 오류")
        if t == "fixed":
            if _finite_number(sig.get("rr"), f"{short}.rr") >= 1:
                raise InputError(f"시나리오: {short} 의 rr 은 1(100%)보다 작아야 함")
        elif t == "sp500_mdd_quadratic":
            base, coeff, limit, floor = (
                _finite_number(sig.get(key), f"{short}.{key}")
                for key in ("base_rr", "coeff", "max_mdd", "floor_rr")
            )
            if coeff < 0 or limit <= 0:
                raise InputError(f"시나리오: {short} 의 coeff 는 0 이상, max_mdd 는 0보다 커야 함")
            if not floor <= base < 1:
                raise InputError(f"시나리오: {short} 의 floor_rr <= base_rr < 1 이어야 함")
            source = _sp500_signal_source(sig)
            run_id, start, alignment = source
            if not isinstance(run_id, str) or not RUN_ID_RE.fullmatch(run_id):
                raise InputError(f"시나리오: {short} 의 sp500_data_run_id 형식 오류")
            if not isinstance(start, str) or not MONTH_RE.fullmatch(start):
                raise InputError(f"시나리오: {short} 의 sp500_start_month 형식 오류(문자열 YYYY-MM)")
            if alignment is None:
                if not (for_reproduce and sc["participant_rules_version"] in ("v1.5", "v1.6")):
                    raise InputError(f"시나리오: {short} 의 sp500_alignment 가 필요함(v1.5·v1.6 재현만 생략 가능)")
            elif alignment not in ("same_session", "prior_nyse_close"):
                raise InputError(f"시나리오: {short} 의 sp500_alignment 는 same_session/prior_nyse_close 중 하나")
            elif alignment != ASSETS[sc["asset"]]["sp500_alignment"]:
                expected = ASSETS[sc["asset"]]["sp500_alignment"]
                raise InputError(f"시나리오: {sc['asset']} 의 sp500_alignment 는 {expected} 이어야 함")
            if sp500_source is not None and sp500_source != source:
                raise InputError(
                    "시나리오: SP500TR 신호 참가자들의 sp500_data_run_id·sp500_start_month·sp500_alignment 가 다름"
                )
            sp500_source = source
        else:
            vals = [_finite_number(sig.get(k), f"{short}.{k}")
                    for k in ("x_low", "rr_at_low", "x_high", "rr_at_high")]
            if not vals[0] < vals[2]:
                raise InputError(f"시나리오: {short} 의 x_low < x_high 가 아님")
            if max(vals[1], vals[3]) >= 1:
                raise InputError(f"시나리오: {short} 의 rr 은 1(100%)보다 작아야 함")
    return sc


def load_scenario(path):
    try:
        sc = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise InputError(f"시나리오 파일을 읽을 수 없음: {path} ({type(e).__name__})")
    return validate_scenario(sc)


# ---------------------------------------------------------------- 데이터

def _read_verified_output(root, run_id, manifest_rel, rel):
    root = Path(root)
    man_path = root / manifest_rel.format(run_id=run_id)
    if not man_path.is_file():
        raise InputError(f"확정 매니페스트 없음: {man_path.relative_to(root)}")
    try:
        man = json.loads(man_path.read_text(encoding="utf-8"))
        expected = man["outputs"][rel]
    except (OSError, ValueError, KeyError, TypeError):
        raise InputError(f"매니페스트에서 {rel} 의 SHA-256 을 찾을 수 없음")
    if "run_id" in man and man["run_id"] != run_id:
        raise InputError(f"매니페스트의 run_id 가 요청과 다름: {man_path.relative_to(root)}")
    if isinstance(expected, dict):
        expected = expected.get("sha256")
    if not isinstance(expected, str) or not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise InputError(f"매니페스트에서 {rel} 의 SHA-256 형식 오류")
    path = root / rel
    if not path.is_file():
        raise InputError(f"입력 파일 없음: {rel}")
    raw = path.read_bytes()
    actual = sha256_bytes(raw)
    if actual != expected:
        raise InputError(f"입력 파일 SHA-256 이 매니페스트와 다름: {rel}")
    return raw, actual


def load_monthly(root, run_id, asset="SP500TR"):
    """자산별 확정 실행의 monthly.csv 를 읽고 매니페스트의 SHA-256 과 대조한다.

    반환: (행 목록[{date, price, spread}], monthly.csv 의 SHA-256, 상대 경로)
    """
    if not isinstance(asset, str) or asset not in ASSETS:
        raise InputError(f"지원하지 않는 asset (지원 자산: {', '.join(ASSETS)})")
    config = ASSETS[asset]
    rel = config["monthly_rel"].format(run_id=run_id)
    raw, actual = _read_verified_output(root, run_id, config["manifest_rel"], rel)
    rows = []
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8")))
    price_col = config["price_col"]
    if reader.fieldnames != ["date", price_col, "junk_spread"]:
        raise InputError("monthly.csv 열 이름이 기대와 다름")
    for i, r in enumerate(reader, start=2):
        try:
            d = datetime.strptime(r["date"], "%Y-%m-%d").date()
            price = float(r[price_col])
            spread = float(r["junk_spread"])
        except (ValueError, TypeError):
            raise InputError(f"monthly.csv {i}행: 날짜 또는 숫자 형식 오류(빈 값 포함)")
        if not (math.isfinite(price) and price > 0 and math.isfinite(spread)):
            raise InputError(f"monthly.csv {i}행: 값이 유한한 양수가 아님")
        rows.append({"date": d.isoformat(), "price": price, "spread": spread})
    if not rows:
        raise InputError("monthly.csv 가 비어 있음")
    for a, b in zip(rows, rows[1:]):
        ya, ma = int(a["date"][:4]), int(a["date"][5:7])
        yb, mb = int(b["date"][:4]), int(b["date"][5:7])
        if (yb * 12 + mb) - (ya * 12 + ma) != 1:
            raise InputError(f"monthly.csv 월이 연속되지 않음: {a['date']} → {b['date']}")
    return rows, actual, rel


def load_sp500_daily(root, run_id):
    """확정 SP500TR 일별 종가를 검증해 (날짜와 종가 목록, SHA-256, 상대 경로)를 돌려준다."""
    config = ASSETS["SP500TR"]
    rel = config["daily_rel"].format(run_id=run_id)
    raw, actual = _read_verified_output(root, run_id, config["manifest_rel"], rel)
    try:
        reader = csv.DictReader(io.StringIO(raw.decode("utf-8")))
    except UnicodeDecodeError:
        raise InputError("sp500tr.csv 인코딩 오류(UTF-8 필요)") from None
    if reader.fieldnames != ["date", "sp500tr"]:
        raise InputError("sp500tr.csv 열 이름이 기대와 다름")
    rows = []
    for i, row in enumerate(reader, start=2):
        trading_day = row["date"]
        try:
            parsed = date.fromisoformat(trading_day)
            price = float(row["sp500tr"])
        except (ValueError, TypeError):
            raise InputError(f"sp500tr.csv {i}행: 날짜 또는 종가 형식 오류") from None
        if trading_day != parsed.isoformat() or None in row:
            raise InputError(f"sp500tr.csv {i}행: 날짜 또는 열 형식 오류")
        if not math.isfinite(price) or price <= 0:
            raise InputError(f"sp500tr.csv {i}행: 종가가 유한한 양수가 아님")
        if rows and trading_day <= rows[-1][0]:
            raise InputError(f"sp500tr.csv {i}행: 거래일이 오름차순이 아님(중복 포함)")
        rows.append((trading_day, price))
    if not rows:
        raise InputError("sp500tr.csv 가 비어 있음")
    return rows, actual, rel


def select_period(rows, start_month, end_month=None):
    out = [r for r in rows if r["date"][:7] >= start_month
           and (end_month is None or r["date"][:7] <= end_month)]
    if not out or out[0]["date"][:7] != start_month:
        raise InputError(f"자료에 시작 월 {start_month} 이 없음")
    if end_month is not None and out[-1]["date"][:7] != end_month:
        raise InputError(f"자료에 끝 월 {end_month} 이 없음")
    return out


# ---------------------------------------------------------------- 신호와 목표 RR

def clamped_linear(x, x_low, rr_at_low, x_high, rr_at_high):
    """x ≤ x_low → rr_at_low, x ≥ x_high → rr_at_high, 사이는 직선 보간."""
    if x <= x_low:
        return float(rr_at_low)
    if x >= x_high:
        return float(rr_at_high)
    t = (x - x_low) / (x_high - x_low)
    rr = rr_at_low * (1 - t) + rr_at_high * t
    if not math.isfinite(rr):           # 극단적인 유한 신호에서 차이가 실수 범위를 넘으면 inf·nan 이 된다
        raise InputError("목표 RR 계산 중 유한하지 않은 값 발생")
    return rr


def add_drawdowns(months):
    """각 달 말 값의 역사적 고점 대비 하락률. 고점은 기간 첫 달 말 값부터 그 달까지(그 달 포함)."""
    peak = None
    out = []
    for m in months:
        peak = m["price"] if peak is None else max(peak, m["price"])
        out.append(dict(m, drawdown=m["price"] / peak - 1.0))
    return out


def align_sp500_drawdowns(months, daily_rows, alignment):
    """리밸런싱일별로 고른 NYSE 종가를 쌓아 시작 월부터 월별 고점을 추적한다."""
    dates = [trading_day for trading_day, _ in daily_rows]
    prior_close = alignment == "prior_nyse_close"
    find_date = bisect_left if prior_close else bisect_right
    previous_date = None
    peak = None
    matched = []
    for month in months:
        rebalance_date = month["date"]
        index = find_date(dates, rebalance_date) - 1
        if index < 0:
            raise InputError(f"SP500TR 신호 자료에 {rebalance_date} 에 사용 가능한 NYSE 거래일이 없음")
        signal_date, price = daily_rows[index]
        if signal_date > rebalance_date or (prior_close and signal_date == rebalance_date):
            raise InputError(f"SP500TR 신호 거래일이 {rebalance_date} 의 정렬 조건을 위반함")
        if previous_date is not None and signal_date <= previous_date:
            raise InputError(f"SP500TR 신호 거래일이 증가하지 않음: {rebalance_date}")
        previous_date = signal_date
        peak = price if peak is None else max(peak, price)
        matched.append(dict(month, sp500_drawdown=price / peak - 1.0, sp500_signal_date=signal_date))
    return matched


def target_rr(signal, month):
    t = signal["type"]
    if t == "fixed":
        return float(signal["rr"])
    if t == "sp500_mdd_quadratic":
        drawdown = _finite_number(month.get("sp500_drawdown"), "sp500_drawdown")
        magnitude = max(0.0, -drawdown)
        try:
            rr = (float(signal["floor_rr"]) if magnitude >= signal["max_mdd"]
                  else signal["base_rr"] - signal["coeff"] * (magnitude ** 2))
        except OverflowError:
            raise InputError("SP500TR 목표 RR 계산 중 유한하지 않은 값 발생") from None
        if not math.isfinite(rr) or rr >= 1.0:
            raise InputError("SP500TR 목표 RR 은 유한하고 1(100%)보다 작아야 함")
        return rr
    x = month["spread"] if t == "junk_spread" else month["drawdown"]
    return clamped_linear(x, signal["x_low"], signal["rr_at_low"], signal["x_high"], signal["rr_at_high"])


# ---------------------------------------------------------------- 한 달 계산

def split_cash_debt(net_worth, stock):
    """순자산 − 주식 > 0 → 현금, < 0 → 부채. 동시에 갖지 않는다."""
    rest = net_worth - stock
    if rest > 0:
        return rest, 0.0
    if rest < 0:
        return 0.0, -rest
    return 0.0, 0.0


def rebalance_stock(stock_now, net_worth, target, style):
    """리밸런싱 후 주식액. 절제형 = 목표 주식액, 인내형 = max(현재, 목표)."""
    target_stock = net_worth * (1.0 - target)
    if style == "patient":
        return max(stock_now, target_stock)
    return target_stock


def month_step(state, growth, income, target, style, first, borrow_rate=0.0, cash_rate=0.0):
    """참가자 한 명의 한 달 계산.

    state: {stock, cash, debt, cum_income} (전월 최종 상태), growth: 이번 달 주가 배수(첫 달은 사용 안 함)
    borrow_rate·cash_rate: 차입·저축 연이율. 전월 말 잔고에 월복리(연이율 ÷ 12)로 정산한다(첫 달 제외).
    이율이 0이면 곱셈 자체를 하지 않아 v1.0과 비트 단위로 같다.
    계산 중 inf·nan 이 생기면(극단적 이율 등) 기록을 만들지 않고 InputError 로 멈춘다(값은 바꾸지 않음).
    반환: (새 state 또는 None(파산), 기록 dict)
    """
    if first:                                                              # 첫 달: 수익률·이자·파산 판정 없음
        stock, cash, debt = state["stock"], state["cash"], state["debt"]
    else:
        stock = state["stock"] * growth                                    # ① 수익률 반영
        cash = state["cash"] * (1.0 + cash_rate / 12.0) if cash_rate else state["cash"]      # ①-b 이자 정산
        debt = state["debt"] * (1.0 + borrow_rate / 12.0) if borrow_rate else state["debt"]
    nw_before = stock + cash - debt                                        # ② 순자산 확인
    _require_finite(stock, cash, debt, nw_before)
    if not first and nw_before <= 0:                                       #    파산(첫 달 제외)
        rec = {"status": "bankrupt", "cum_income": state["cum_income"],
               "net_worth_before_income": nw_before, "stock": stock, "cash": cash, "debt": debt,
               "net_worth": nw_before, "target_rr": None, "actual_rr": None, "buy": 0.0, "sell": 0.0}
        return None, rec
    nw = nw_before + income                                                # ③ 소득 투입
    cum_income = state["cum_income"] + income
    new_stock = rebalance_stock(stock, nw, target, style)                  # ⑤ 리밸런싱(④는 호출 측)
    buy = max(new_stock - stock, 0.0)
    sell = max(stock - new_stock, 0.0)
    new_cash, new_debt = split_cash_debt(nw, new_stock)
    actual_rr = (new_cash - new_debt) / nw
    _require_finite(nw, cum_income, new_stock, new_cash, new_debt, buy, sell, actual_rr)
    rec = {"status": "alive", "cum_income": cum_income, "net_worth_before_income": nw_before,
           "stock": new_stock, "cash": new_cash, "debt": new_debt, "net_worth": nw,
           "target_rr": target, "actual_rr": actual_rr, "buy": buy, "sell": sell}
    return {"stock": new_stock, "cash": new_cash, "debt": new_debt, "cum_income": cum_income}, rec


# ---------------------------------------------------------------- 평가 지표

IRR_MAX_MONTHLY = 1e6   # 월 IRR 상한 탐색의 끝(월 1억 %). 이보다 크면 표시하지 않는다.


def annual_irr(n_months, income, final_net_worth):
    """매월 말 −income(0..n−1번째 달), 마지막 달 말 +최종 순자산. 월 IRR을 이분법으로 구해 연환산.

    탐색 구간은 [−0.999999, 1.0]에서 시작한다(v1.0과 같음. fv(1.0) ≤ 0 이면 결과가 비트 단위로 같다).
    월 IRR이 100%를 넘으면(fv(1.0) > 0) 상한을 2배씩(최대 IRR_MAX_MONTHLY까지) 넓혀 fv(상한) ≤ 0 인 곳을 찾는다.
    납입액의 미래가치 합이 실수 범위를 넘으면 fv = −inf 로 본다(r > 0, income > 0 이면 실제 값도 음의 방향으로
    매우 크므로 이분법의 부호 판단이 맞다). 합이 유한한 경우의 계산은 바뀌지 않는다.
    빈칸(None): 기간 2개월 미만, 최종 순자산 ≤ 0, 월 IRR ≤ −99.9999%, 월 IRR > IRR_MAX_MONTHLY,
    연환산 값이 유한하지 않음.
    """
    if n_months < 2 or final_net_worth <= 0:
        return None

    def fv(r):  # 마지막 달 기준 미래가치 합. r 이 커질수록 작아진다(단조 감소).
        g = 1.0 + r
        try:
            s = sum(g ** k for k in range(n_months))
        except OverflowError:
            return -math.inf
        if not math.isfinite(s):
            return -math.inf
        return final_net_worth - income * s

    lo, hi = -0.999999, 1.0
    if fv(lo) < 0:
        return None
    while fv(hi) > 0:                   # 월 IRR > 100%: 상한 확장(일반 사례에서는 한 번도 돌지 않음)
        if hi >= IRR_MAX_MONTHLY:
            return None
        hi = min(hi * 2.0, IRR_MAX_MONTHLY)
    for _ in range(200):
        mid = (lo + hi) / 2
        if fv(mid) > 0:
            lo = mid
        else:
            hi = mid
    r = (lo + hi) / 2
    try:
        annual = (1.0 + r) ** 12 - 1.0
    except OverflowError:
        return None
    return annual if math.isfinite(annual) else None


def max_drawdown(records):
    """노동소득 효과를 뺀 최대낙폭. 월 수익률 = 소득 투입 전 순자산 / 전월 최종 순자산 − 1.

    최종 순자산이 0인 달(초기 자산 0의 투입 전 등)은 시작점으로 쓰지 않는다. 파산 달의 수익률도 포함한다
    (그 경우 지수가 0 이하가 돼 최대낙폭이 100% 이상이 될 수 있다).
    계산 중 inf·nan 이 생기면(파산 달의 전월 순자산이 극히 작은 경우 등) 결과를 만들지 않고 InputError 로 멈춘다.
    """
    index = peak = None
    prev_final = None
    mdd = 0.0
    for rec in records:
        if prev_final is not None and prev_final > 0:
            r = rec["net_worth_before_income"] / prev_final - 1.0
            if index is None:
                index = peak = 1.0
            index *= 1.0 + r
            peak = max(peak, index)
            mdd = max(mdd, 1.0 - index / peak)
            if not all(math.isfinite(v) for v in (r, index, peak, mdd)):
                raise InputError("최대낙폭 계산 중 유한하지 않은 값 발생")
        prev_final = rec["net_worth"] if rec["status"] == "alive" else None
    return mdd


def rank_participants(results):
    """순위: 생존자는 최종 순자산 높은 순, 파산자는 그 아래에 늦게 파산한 순. 같으면 같은 순위."""
    def key(s):
        if s["status"] == "alive":
            return (0, -s["final_net_worth"])
        return (1, tuple(-int(x) for x in s["bankrupt_date"].split("-")))

    ordered = sorted(results, key=key)
    prev_key, prev_rank = None, 0
    for i, s in enumerate(ordered, start=1):
        k = key(s)
        s["rank"] = prev_rank if k == prev_key else i
        prev_key, prev_rank = k, s["rank"]
    return ordered


# ---------------------------------------------------------------- 실행

def run(scenario, months):
    """시간순 월말 자료 [{date, price, spread}]로 (records, summary)를 계산한다.

    SP500TR 신호를 쓰면 각 행에 검증된 sp500_drawdown이 있어야 한다.
    """
    months = add_drawdowns(months)
    if _scenario_sp500_source(scenario) is not None:
        for month in months:
            if "sp500_drawdown" not in month:
                raise InputError(f"SP500TR 신호 자료에 대상 월 {month['date'][:7]} 이 없음")
    income = float(scenario["monthly_income"])
    schedule = scenario.get("rate_schedule")
    if schedule is None:
        borrow_rate = float(scenario["borrow_rate"])
        cash_rate = float(scenario["cash_rate"])
    else:
        segments = iter(schedule)
        segment = next(segments, None)
    participants = scenario["participants"]
    states = {p["short"]: {"stock": 0.0, "cash": 0.0, "debt": 0.0, "cum_income": 0.0} for p in participants}
    per = {p["short"]: [] for p in participants}
    bankrupt = {}
    records = []
    for i, m in enumerate(months):
        if schedule is not None:
            ym = m["date"][:7]
            month_index = _month_index(ym)
            while segment is not None and segment["to"] is not None and month_index > _month_index(segment["to"]):
                segment = next(segments, None)
            if segment is None or month_index < _month_index(segment["from"]):
                raise InputError(f"rate_schedule 에 {ym} 금리 구간 없음")
            borrow_rate = float(segment["borrow_rate"])
            cash_rate = float(segment["cash_rate"])
        growth = None if i == 0 else m["price"] / months[i - 1]["price"]
        for p in participants:
            s = p["short"]
            if s in bankrupt:
                continue                                   # 파산자는 이후 계산·부활 없음
            target = target_rr(p["signal"], m)             # ④ 그 달 말 신호(그 달까지의 자료만 사용)
            new_state, rec = month_step(states[s], growth, income, target, p["style"], first=(i == 0),
                                        borrow_rate=borrow_rate, cash_rate=cash_rate)
            rec = dict(rec, date=m["date"], participant=s)
            records.append(rec)
            per[s].append(rec)
            if new_state is None:
                bankrupt[s] = m["date"]
            else:
                states[s] = new_state
    summary = []
    for p in participants:
        s = p["short"]
        recs = per[s]
        last = recs[-1]
        alive = s not in bankrupt
        summary.append({
            "participant": s, "name": p["name"], "status": "alive" if alive else "bankrupt",
            "last_date": last["date"], "final_net_worth": last["net_worth"],
            "cum_income": last["cum_income"],
            "irr_annual": annual_irr(len(recs), income, last["net_worth"]) if alive else None,
            "mdd": max_drawdown(recs), "max_debt": max(r["debt"] for r in recs),
            "bankrupt_date": bankrupt.get(s, ""),
        })
    return records, rank_participants(summary)


def records_csv(records):
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(RECORD_COLUMNS)
    for r in records:
        w.writerow([r["date"], r["participant"], r["status"]] +
                   [fmt(r[c]) for c in RECORD_COLUMNS[3:]])
    return buf.getvalue().encode("utf-8")


def summary_csv(summary):
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(SUMMARY_COLUMNS)
    for s in summary:
        w.writerow([s["rank"], s["participant"], s["name"], s["status"], s["last_date"],
                    fmt(s["final_net_worth"]), fmt(s["cum_income"]), fmt(s["irr_annual"]),
                    fmt(s["mdd"]), fmt(s["max_debt"]), s["bankrupt_date"]])
    return buf.getvalue().encode("utf-8")


def compute(root, scenario, *, for_reproduce=False):
    """시나리오를 실행해 출력 파일 바이트와 입력 정보를 돌려준다(아무것도 쓰지 않음)."""
    validate_scenario(scenario, for_reproduce=for_reproduce)
    rows, data_sha, data_rel = load_monthly(root, scenario["data_run_id"], asset=scenario["asset"])
    months = select_period(rows, scenario["start_month"], scenario.get("end_month"))
    info = {"data_file": data_rel, "data_sha256": data_sha,
            "first_month": months[0]["date"], "last_month": months[-1]["date"], "months": len(months)}
    sp500_source = _scenario_sp500_source(scenario)
    if sp500_source is not None and sp500_source[2] is None:
        run_id, start_month, _ = sp500_source
        sp500_rows, sp500_sha, sp500_rel = load_monthly(root, run_id, asset="SP500TR")
        sp500_period = select_period(sp500_rows, start_month, months[-1]["date"][:7])
        drawdowns = {row["date"][:7]: row["drawdown"] for row in add_drawdowns(sp500_period)}
        matched = []
        for month in months:
            ym = month["date"][:7]
            if ym not in drawdowns:
                raise InputError(f"SP500TR 신호 자료에 대상 월 {ym} 이 없음")
            matched.append(dict(month, sp500_drawdown=drawdowns[ym]))
        months = matched
        info.update(sp500_signal_file=sp500_rel, sp500_signal_sha256=sp500_sha)
    elif sp500_source is not None:
        run_id, _, alignment = sp500_source
        daily_rows, sp500_sha, sp500_rel = load_sp500_daily(root, run_id)
        months = align_sp500_drawdowns(months, daily_rows, alignment)
        info.update(sp500_signal_file=sp500_rel, sp500_signal_sha256=sp500_sha, sp500_alignment=alignment)
    records, summary = run(scenario, months)
    outputs = {"monthly_records.csv": records_csv(records), "summary.csv": summary_csv(summary)}
    return outputs, info, summary


def _display_path(path, root):
    path = path.resolve()
    try:
        return path.relative_to(Path(root).resolve())
    except ValueError:
        return path


def write_result(root, scenario_bytes, scenario, run_id, results_dir=None):
    outputs, info, summary = compute(root, scenario)
    results = Path(root) / ("results" if results_dir is None else results_dir)
    final = results / f"backtest_{scenario['scenario_id']}_{run_id}"
    staging = results / f".staging_backtest_{run_id}"
    if final.exists() or staging.exists():
        raise InputError(f"결과 폴더가 이미 있음(덮어쓰지 않음): {_display_path(final, root)}")
    staging.mkdir(parents=True)
    files = dict(outputs)
    files["scenario.json"] = scenario_bytes
    for name, data in files.items():
        (staging / name).write_bytes(data)
    sp500_source = _scenario_sp500_source(scenario)
    run_info = {
        "run_id": run_id,
        "engine_version": ENGINE_VERSION,
        "engine_sha256": sha256_file(Path(__file__)),
        "scenario_id": scenario["scenario_id"],
        "participant_rules_version": scenario["participant_rules_version"],
        "scenario_sha256": sha256_bytes(scenario_bytes),
        "data_run_id": scenario["data_run_id"],
        "asset": scenario["asset"],
        "input": info,
        "outputs": {name: sha256_bytes(data) for name, data in outputs.items()},
        "bankrupt": [{"participant": s["participant"], "date": s["bankrupt_date"]}
                     for s in summary if s["status"] == "bankrupt"],
        "assumptions": assumptions_for(
            scenario["start_month"], scenario.get("rate_schedule") is not None,
            sp500_start_month=sp500_source[1] if sp500_source is not None else None,
            asset=scenario["asset"],
            sp500_alignment=info.get("sp500_alignment"),
        ),
        "created_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    with open(staging / "run.json", "w", encoding="utf-8") as f:
        json.dump(run_info, f, ensure_ascii=False, indent=1)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    os.rename(staging, final)
    return final, summary


def reproduce(root, result_dir):
    result_dir = Path(result_dir)
    try:
        run_info = json.loads((result_dir / "run.json").read_text(encoding="utf-8"))
        scenario_bytes = (result_dir / "scenario.json").read_bytes()
    except (OSError, ValueError):
        raise InputError(f"결과 폴더의 run.json/scenario.json 을 읽을 수 없음: {result_dir}")
    if not isinstance(run_info, dict):
        raise InputError(f"결과 폴더의 run.json 이 JSON 객체가 아님: {result_dir}")
    ok = sha256_bytes(scenario_bytes) == run_info.get("scenario_sha256")
    print(f"  scenario.json: 기록과 {'일치' if ok else '불일치'}")
    try:
        scenario = json.loads(scenario_bytes.decode("utf-8"))
    except ValueError:
        raise InputError(f"결과 폴더의 scenario.json 을 읽을 수 없음: {result_dir}")
    outputs, info, _ = compute(root, scenario, for_reproduce=True)
    # 원래 실행에 기록된 입력 해시와도 대조한다(출력이 같아도 입력이 다르면 재현이 아님).
    recorded_input = run_info.get("input")
    if not isinstance(recorded_input, dict):
        recorded_input = {}
    same_input = info["data_sha256"] == recorded_input.get("data_sha256")
    ok = ok and same_input
    print(f"  입력 {info['data_file']}: 기록과 {'일치' if same_input else '불일치'}")
    for key, label in (("sp500_signal_sha256", "SHA-256"), ("sp500_signal_file", "파일"),
                       ("sp500_alignment", "정렬 방식")):
        if key in recorded_input or key in info:
            same = key in recorded_input and key in info and recorded_input[key] == info[key]
            ok = ok and same
            print(f"  SP500TR 신호 {label}: 기록과 {'일치' if same else '불일치'}")
    for name, data in outputs.items():
        recorded = run_info.get("outputs", {}).get(name)
        stored = result_dir / name
        stored_sha = sha256_file(stored) if stored.is_file() else None
        new_sha = sha256_bytes(data)
        same = new_sha == recorded == stored_sha
        ok = ok and same
        print(f"  {name}: 재계산={'일치' if new_sha == recorded else '불일치'}, "
              f"저장본={'일치' if stored_sha == recorded else '불일치'}")
    return ok


def print_summary(summary):
    def display_width(value):
        return sum(2 if east_asian_width(char) in ("F", "W") else 1 for char in value)

    participant_width = max(8, max((display_width(s["participant"]) for s in summary), default=0))
    widths = (4, participant_width, 15, 12, 10, 10, 8, 11)
    alignments = (">", "<", "<", ">", ">", ">", ">", ">")

    def print_row(values):
        fields = []
        for value, width, align in zip(values, widths, alignments):
            padding = max(0, width - display_width(value))
            fields.append(f"{value:{align}{len(value) + padding}}")
        print("  ".join(fields))

    print_row(("순위", "참가자", "상태", "최종 순자산", "누적 소득", "연환산 IRR", "최대낙폭", "최대 차입금"))
    for s in summary:
        irr = "" if s["irr_annual"] is None else f"{s['irr_annual'] * 100:.2f}%"
        status = "생존" if s["status"] == "alive" else f"파산 {s['bankrupt_date']}"
        print_row((str(s["rank"]), s["participant"], status, f"{s['final_net_worth']:,.0f}",
                   f"{s['cum_income']:,.0f}", irr, f"{s['mdd'] * 100:.2f}%", f"{s['max_debt']:,.0f}"))


def main(argv=None):
    ap = argparse.ArgumentParser(
        description=f"여분비율(RR) 백테스트 엔진 v{ENGINE_VERSION}. "
                    f"지원 전장 {', '.join(ASSETS)}. v1.0/v1.2 핵심 시뮬레이션 수식 동일."
    )
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--scenario", help="시나리오 JSON 경로")
    g.add_argument("--reproduce", help="재현 확인할 결과 폴더")
    ap.add_argument("--run-id", help="실행 ID 지정(시험용, 형식 YYYYMMDDTHHMMSSZ)")
    ap.add_argument("--results-dir", type=Path, help="결과 상위 폴더(상대 경로는 저장소 기준, 기본값 results)")
    args = ap.parse_args(argv)
    try:
        if args.reproduce:
            print(f"[재현 확인] {args.reproduce}")
            ok = reproduce(ROOT, args.reproduce)
            print("재현 성공" if ok else "재현 실패")
            return 0 if ok else 1
        run_id = args.run_id or datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        if not RUN_ID_RE.match(run_id):
            raise InputError("--run-id 형식 오류")
        scenario_bytes = Path(args.scenario).read_bytes()
        scenario = json.loads(scenario_bytes.decode("utf-8"))
        final, summary = write_result(ROOT, scenario_bytes, scenario, run_id, results_dir=args.results_dir)
        print(f"결과: {_display_path(final, ROOT)}")
        print_summary(summary)
        return 0
    except InputError as e:
        print(f"[멈춤] {e}", file=sys.stderr)
        return 1
    except (OSError, ValueError) as e:
        print(f"[오류] {type(e).__name__}: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
