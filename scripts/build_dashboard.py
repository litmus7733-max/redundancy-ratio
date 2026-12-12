#!/usr/bin/env python3
"""「Redundancy Ratio: 열한 용사」 결과 대시보드 빌드 스크립트(v2.0: 적립식 · 거치식).

results/ 의 공식 백테스트 결과와 reports/ 의 사전 예측 기록을 읽어,
데이터를 JSON으로 내장한 단일 파일 docs/index.html 을 만든다(GitHub Pages용).
차트는 파일 안의 자체 Canvas 엔진으로 그리며 외부 CDN·웹 글꼴을 쓰지 않는다
(오프라인·file://·로컬 서버에서도 바로 열린다. 외부 자원 참조가 들어가면 빌드를 멈춘다).

- 공식 결과: results/backtest_*/ 에 run.json, scenario.json, summary.csv 가 모두 있는 폴더.
- 월별 기록(monthly_records.csv)은 GitHub에 올리지 않으므로 이 파일이 있는 컴퓨터에서만
  순자산 추이·낙폭 추이·평균 실제 RR·시간가중 CAGR이 채워진다. 없으면 그 부분은 비워 둔다.
- 사전 예측: reports/*pre_simulation_predictions*.md
- 대시보드에는 공식 11명(v1.7) 기준 금리환경(1%·5%·10% 등 금리가 있는 결과)만 싣는다.
  금리 0%(차입·저축 이자 모두 0) 결과와 옛 v1.0 기록(scenario_id 또는 참가자 규칙 "v1.0")은 제외한다
  (results/ 의 파일은 그대로 보존된다).
- 전장 소감 기본값: docs/reflections.json 이 있으면 읽어 내장한다(없으면 빈 객체).
  형식은 {"<전장 코드>:<차입 연이율>%": "소감", ...} 한 단계 객체다. 예:
      {"SP500TR:1%": "…", "SP500TR:5%": "…", "NIKKEI225:10%": "…"}
  화면에서 입력한 소감은 브라우저 localStorage 에 같은 키("rr-reflection:" + 키)로 자동 저장되며,
  저장값이 없거나 비어 있을 때 이 기본값을 보여 준다.
- 거치식(v2.0): results/season2_research/backtest_s2r_*/ (scripts/season2_research.py 가 만든 연구용 11명,
  총자산 100,000 · 연 3% 정액 인출 · 비상금 버킷 60개월 치)이 있으면 내장 자료의 "decum" 항목으로 덧붙인다.
  화면 위쪽 「적립식 / 거치식」 단추로 바꿔 본다. 적립식 항목(나머지 최상위 항목)은 이것과 상관없이 같다.
  거치식 전장 소감 키는 "거치식:" 을 앞에 붙인다(예 "거치식:SP500TR:1%").
- results/, scenarios/ 는 읽기만 한다.

사용법: python3 scripts/build_dashboard.py [--out docs/index.html]
        python3 scripts/build_dashboard.py --reskin docs/index.html
          (이미 있는 대시보드의 적립식 자료를 글자 하나 바꾸지 않고 그대로 두고, 화면 틀(템플릿)과 거치식 자료만 새로 넣는다.
           적립식 월별 기록이 없는 컴퓨터에서도 공개 파일의 적립식 수치를 그대로 지킬 수 있다)
종료 코드: 0 = 성공, 1 = 검산 불일치·입력 오류
Python 표준 라이브러리만 쓴다.
"""
import argparse
import csv
import datetime as dt
import hashlib
import json
import math
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# 전장 표시 정보. 새 전장은 여기에 한 줄 추가하면 순서·이름이 붙는다(없어도 코드 이름으로 표시된다).
# 시나리오 파일에 "battlefield_label"/"battlefield_era" 가 있으면 그것을 우선한다.
BATTLEFIELDS = {
    "SP500TR":   {"order": 1, "label": "미국",      "era": "미국의 시대",   "keywords": ["미국", "S&P"]},
    "NIKKEI225": {"order": 2, "label": "니케이225", "era": "무력감의 시대", "keywords": ["니케이"]},
    "AMZN":      {"order": 3, "label": "아마존",    "era": "베조스의 시대", "keywords": ["아마존", "베조스"]},
    "HSI":       {"order": 4, "label": "항셍",      "era": "공회전의 시대", "keywords": ["항셍", "공회전", "HSI"]},
    "KOSPI":     {"order": 5, "label": "코스피",    "era": "역동의 시대",   "keywords": ["코스피", "KOSPI", "한국", "역동"]},
    "GOLD":      {"order": 6, "label": "황금",      "era": "연금술의 시대", "keywords": ["황금", "금(", "GOLD", "XAU", "연금술"]},
    "KOSDAQ":    {"order": 7, "label": "코스닥",    "era": None,           "keywords": ["코스닥"]},
    "OIL":       {"order": 8, "label": "석유",      "era": "공룡의 시대",   "keywords": ["석유", "공룡"]},
    "NASDAQ100": {"order": 9, "label": "나스닥100", "era": "광기의 시대",   "keywords": ["나스닥"]},
}
DEFAULT_ASSET = "SP500TR"   # asset 항목이 없는 옛 시나리오(v1.0, us_r1~r3)는 S&P 500 TR

# v1.4에서 바뀐 표기(B/S → JS/MDD). 공식 기록은 그대로 두고 화면에서만 새 표기로 보여 준다.
DISPLAY_NAME = {"절제B": "절제JS", "절제S": "절제MDD", "인내B": "인내JS",
                "인내S": "인내MDD", "유연B": "유연JS", "유연S": "유연MDD"}

RATE_NAMES = {0.01: "저금리", 0.05: "중금리", 0.10: "고금리"}
FORBIDDEN_WORDS = ("라운드", "Round", "round")   # 화면에 쓰지 않기로 한 표현(PM 용어 규칙)
REFLECTIONS_FILE = Path("docs") / "reflections.json"   # 저장소 기준 상대 경로
DASHBOARD_VERSION = "v2.0"
DECUM_DIR = Path("results") / "season2_research"       # 거치식 연구용 11명 결과(저장소 기준 상대 경로)
DECUM_PREFIX = "거치식:"                                # 거치식 전장 소감 키 머리
DECUM_PARTICIPANTS = 11


class BuildError(Exception):
    pass


def excluded_reason(run, scen, borrow, cash):
    """대시보드에서 뺄 결과면 이유 문구를, 실을 결과면 None 을 돌려준다.
    공식 11명(v1.7) 기준 금리환경만 싣는다: 옛 v1.0 기록과 금리 0%(차입·저축 모두 0) 결과는 제외."""
    ids = {run.get("scenario_id"), scen.get("scenario_id")}
    rules = {run.get("participant_rules_version"), scen.get("participant_rules_version")}
    if "v1.0" in ids or "v1.0" in rules:
        return "옛 v1.0 기록(참가자 7명, 금리 0%)"
    if borrow == 0 and cash == 0:
        return "금리 0% 결과"
    return None


def reflection_key(asset, borrow, cash):
    """docs/reflections.json·localStorage 에서 쓰는 전장×금리환경 키. 예: "SP500TR:1%", "NIKKEI225:10%".
    차입·저축 금리가 다르면 "SP500TR:5%/1%"(차입/저축)."""
    b = f"{round(borrow * 100, 4):g}%"
    return f"{asset}:{b}" if borrow == cash else f"{asset}:{b}/{round(cash * 100, 4):g}%"


def load_reflections(path):
    """docs/reflections.json 을 읽는다. 파일이 없으면 {}. 형식이 틀리면 소감이 조용히 사라지지 않게 멈춘다."""
    if not path.exists():
        return {}
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, UnicodeDecodeError) as e:
        raise BuildError(f"{REFLECTIONS_FILE} 을 JSON 으로 읽지 못함: {e}")
    if not isinstance(obj, dict):
        raise BuildError(f"{REFLECTIONS_FILE} 은 {{\"SP500TR:1%\": \"소감\"}} 형식의 객체여야 함")
    for k, v in obj.items():
        if not isinstance(v, str):
            raise BuildError(f"{REFLECTIONS_FILE} 의 '{k}' 값이 문자열이 아님")
        for w in FORBIDDEN_WORDS[:2]:
            if w in k or w in v:
                raise BuildError(f"{REFLECTIONS_FILE} 의 '{k}' 에 금지 표현 '{w}' 이 있음('전장'·'금리환경'으로 고친다)")
    return obj


def rate_label(rate):
    pct = round(rate * 100, 4)
    pct_txt = f"{pct:g}%"
    name = RATE_NAMES.get(round(rate, 6))
    return f"{pct_txt} {name}" if name else f"{pct_txt} 금리"


def sha256_file(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def fnum(x):
    if x is None or x == "":
        return None
    v = float(x)
    if not math.isfinite(v):
        raise BuildError(f"유한하지 않은 수치: {x}")
    return v


# ---------------------------------------------------------------- 결과 읽기

def read_summary(path):
    with path.open(encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    out = []
    for r in rows:
        out.append({
            "rank": int(r["rank"]), "raw": r["participant"], "name": r["name"], "status": r["status"],
            "last_date": r["last_date"], "final_nw": fnum(r["final_net_worth"]),
            "cum_income": fnum(r["cum_income"]), "irr": fnum(r["irr_annual"]), "mdd": fnum(r["mdd"]),
            "max_debt": fnum(r["max_debt"]), "bankrupt_date": r.get("bankrupt_date") or None,
        })
    return out


def read_monthly(path, before_col="net_worth_before_income"):
    """월별 기록에서 참가자별 순자산·낙폭(노동소득 효과 제외) 흐름과 평균 실제 RR, 시간가중 CAGR을 만든다.
    낙폭 계산은 scripts/backtest.py 의 max_drawdown 과 같은 방식이다.
    거치식은 before_col="net_worth_before"(생활비 인출 전 총순자산)로 불러 생활비 인출 효과를 뺀다."""
    by = {}
    with path.open(encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            by.setdefault(r["participant"], []).append(r)
    dates = sorted({r["date"] for rows in by.values() for r in rows})
    pos = {d: i for i, d in enumerate(dates)}
    series, stats = {}, {}
    for p, rows in by.items():
        nw = [None] * len(dates)
        dd = [None] * len(dates)
        index = peak = prev_final = None
        mdd = 0.0
        rr_vals = []
        n_ret = 0
        for r in rows:
            i = pos[r["date"]]
            alive = r["status"] == "alive"
            before = fnum(r[before_col])
            if prev_final is not None and prev_final > 0:
                ret = before / prev_final - 1.0
                index = (index if index is not None else 1.0) * (1.0 + ret)
                peak = max(peak if peak is not None else 1.0, index)
                mdd = max(mdd, 1.0 - index / peak)
                dd[i] = round(index / peak - 1.0, 6)
                n_ret += 1
            nw[i] = round(fnum(r["net_worth"]), 2)
            if alive and r["actual_rr"] != "":
                rr_vals.append(fnum(r["actual_rr"]))
            prev_final = fnum(r["net_worth"]) if alive else None
        last = rows[-1]
        alive_end = last["status"] == "alive"
        cagr = None
        if alive_end and index is not None and index > 0 and n_ret > 0:
            cagr = index ** (12.0 / n_ret) - 1.0
        series[p] = {"nw": nw, "dd": dd}
        stats[p] = {"avg_rr": (sum(rr_vals) / len(rr_vals)) if rr_vals else None, "cagr": cagr,
                    "final_nw": fnum(last["net_worth"]), "mdd": mdd}
    return [d[:7] for d in dates], series, stats


def load_runs(results_dir, excluded=None):
    """공식 결과를 읽는다. 대시보드에서 빼는 결과는 (폴더 이름, 이유)를 excluded 목록에 담는다."""
    runs = []
    for d in sorted(results_dir.glob("backtest_*")):
        need = [d / "run.json", d / "scenario.json", d / "summary.csv"]
        if not d.is_dir() or not all(p.exists() for p in need):
            continue
        run = json.loads((d / "run.json").read_text(encoding="utf-8"))
        scen = json.loads((d / "scenario.json").read_text(encoding="utf-8"))
        asset = scen.get("asset") or run.get("asset") or DEFAULT_ASSET
        borrow = float(scen.get("borrow_rate", 0) or 0)
        cash = float(scen.get("cash_rate", 0) or 0)
        reason = excluded_reason(run, scen, borrow, cash)
        if reason:
            if excluded is not None:
                excluded.append((d.name, reason))
            continue
        # 검산: 결과 파일이 run.json 에 적힌 SHA-256 과 같은지(엔진이 기록한 경우에만)
        recorded = run.get("outputs") or {}
        for name in ("summary.csv", "monthly_records.csv"):
            p = d / name
            if name in recorded and p.exists() and sha256_file(p) != recorded[name]:
                raise BuildError(f"{d.name}: {name} 의 SHA-256 이 run.json 기록과 다름")
        ranking = read_summary(d / "summary.csv")
        monthly = None
        mpath = d / "monthly_records.csv"
        if mpath.exists():
            dates, series, stats = read_monthly(mpath)
            months = run.get("input", {}).get("months")
            if months is not None and len(dates) != int(months):
                raise BuildError(f"{d.name}: 월별 기록 {len(dates)}개월 ≠ run.json {months}개월")
            for row in ranking:                      # 검산: 월별 기록과 순위표가 같은 결과인지 확인
                s = stats.get(row["raw"])
                if s is None:
                    raise BuildError(f"{d.name}: 월별 기록에 {row['raw']} 없음")
                for key in ("final_nw", "mdd"):
                    a, b = s[key], row[key]
                    if a is None or b is None or abs(a - b) > 1e-9 * max(1.0, abs(b)):
                        raise BuildError(f"{d.name}: {row['raw']} {key} 불일치 (월별 {a} vs 순위표 {b})")
                row["avg_rr"] = s["avg_rr"]
                row["cagr"] = s["cagr"]
            monthly = {"dates": dates,
                       "series": {DISPLAY_NAME.get(k, k): v for k, v in series.items()}}
        for row in ranking:
            row["short"] = DISPLAY_NAME.get(row["raw"], row["raw"])
            row.setdefault("avg_rr", None)
            row.setdefault("cagr", None)
        runs.append({
            "folder": d.name, "run_id": run.get("run_id"), "created": run.get("created_utc"),
            "scenario_id": run.get("scenario_id") or scen.get("scenario_id"),
            "rules": run.get("participant_rules_version") or scen.get("participant_rules_version"),
            "engine": run.get("engine_version"), "asset": asset,
            "borrow_rate": borrow, "cash_rate": cash,
            "rate_label": rate_label(borrow) + ("" if borrow == cash else f" (저축 {cash*100:g}%)"),
            "reflection_key": reflection_key(asset, borrow, cash),
            "first_month": run.get("input", {}).get("first_month", "")[:7],
            "last_month": run.get("input", {}).get("last_month", "")[:7],
            "scenario_label": scen.get("battlefield_label"), "scenario_era": scen.get("battlefield_era"),
            "ranking": ranking, "monthly": monthly, "predictions": [],
        })
    if not runs:
        raise BuildError("results/ 에 대시보드에 실을 공식 결과(금리 1%·5%·10% 등)가 없음")
    return runs


# ---------------------------------------------------------------- 사전 예측 읽기

BULLET_RATE = re.compile(r"^\s*[-*]\s*\*\*\s*(?:R\d+\s*)?\(?\s*([\d.]+)\s*%\s*\)?\s*[:：]?\s*\*\*\s*[:：]?\s*(.+)$")
BULLET_NOTE = re.compile(r"^\s*[-*]\s*\*\*(.+?)[:：]?\*\*\s*[:：]?\s*(.+)$")


def clean(text):
    t = re.sub(r"\*\*(.+?)\*\*", r"\1", text).strip()
    for w in FORBIDDEN_WORDS:
        t = t.replace(w, "금리환경")
    return t


def detect_asset(title):
    for code, info in BATTLEFIELDS.items():
        if any(k in title for k in info["keywords"]):
            return code
    return None


def load_predictions(reports_dir):
    preds = []   # {asset, rate, who, text, file}
    for f in sorted(reports_dir.glob("*pre_simulation_predictions*.md")):
        lines = f.read_text(encoding="utf-8").splitlines()
        title = next((l for l in lines if l.startswith("# ")), f.name)
        asset = detect_asset(title)
        if asset is None:
            print(f"경고: {f.name} 의 전장을 알 수 없어 건너뜀", file=sys.stderr)
            continue
        who = None
        for line in lines:
            if line.startswith("## "):
                h = line[3:].strip()
                h = re.sub(r"^\d+\.\s*", "", h)
                if "예측" in h and ("PM" in h or "Planner" in h):
                    who = re.sub(r"\s*사전\s*예측.*$", "", h).strip()
                else:
                    who = None
                continue
            if not who:
                continue
            m = BULLET_RATE.match(line)
            if m:
                preds.append({"asset": asset, "rate": float(m.group(1)) / 100, "who": who,
                              "text": clean(m.group(2)), "file": f"reports/{f.name}"})
                continue
            m = BULLET_NOTE.match(line)
            if m:
                preds.append({"asset": asset, "rate": None, "who": who,
                              "text": clean(m.group(1)) + ": " + clean(m.group(2)),
                              "file": f"reports/{f.name}"})
    # 금리가 적히지 않은 항목(관전 포인트 등)은 같은 보고서가 다룬 금리환경에만 붙인다.
    rates_by_file = {}
    for p in preds:
        if p["rate"] is not None:
            rates_by_file.setdefault(p["file"], set()).add(round(p["rate"], 6))
    for p in preds:
        p["covers"] = sorted(rates_by_file.get(p["file"], set()))
    return preds


# ---------------------------------------------------------------- 조립

def build_data(runs, preds, reflections=None):
    # 방어: 어떤 경로로든 제외 대상(금리 0%·v1.0)이 들어오면 멈춘다.
    for r in runs:
        if (r["borrow_rate"] == 0 and r["cash_rate"] == 0) or r["scenario_id"] == "v1.0" or r["rules"] == "v1.0":
            raise BuildError(f"{r['folder']}: 금리 0%·v1.0 결과는 대시보드에 싣지 않음")
    # 같은 전장·금리환경에 결과가 여럿이면 가장 최근 실행을 보여 주고 나머지는 개수만 알린다.
    groups = {}
    for r in runs:
        key = (r["asset"], round(r["borrow_rate"], 6), round(r["cash_rate"], 6))
        groups.setdefault(key, []).append(r)
    shown = []
    for group in groups.values():
        latest = max(group, key=lambda r: r["created"] or "")
        latest["superseded"] = len(group) - 1
        shown.append(latest)
    for r in shown:
        rate = round(r["borrow_rate"], 6)
        r["predictions"] = [{k: v for k, v in p.items() if k != "covers"} for p in preds
                            if p["asset"] == r["asset"] and
                            (rate in p["covers"] if p["rate"] is None else abs(p["rate"] - r["borrow_rate"]) < 1e-9)]
    fields = []
    for code in sorted({r["asset"] for r in shown},
                       key=lambda c: (BATTLEFIELDS.get(c, {}).get("order", 99), c)):
        info = BATTLEFIELDS.get(code, {})
        sample = next(r for r in shown if r["asset"] == code)
        label = sample["scenario_label"] or info.get("label") or code
        era = sample["scenario_era"] or info.get("era")
        order = info.get("order")
        fields.append({"code": code, "order": order,
                       "title": (f"{order}전장 " if order else "") + label, "era": era})
    shown.sort(key=lambda r: (BATTLEFIELDS.get(r["asset"], {}).get("order", 99), r["borrow_rate"]))
    keys = {r["reflection_key"] for r in shown}
    reflections = reflections or {}
    for k in sorted(set(reflections) - keys):
        if k.startswith(DECUM_PREFIX):        # 거치식 소감은 build_decum 이 따로 싣는다
            continue
        print(f"경고: {REFLECTIONS_FILE} 의 '{k}' 에 맞는 전장·금리환경이 없어 쓰지 않음", file=sys.stderr)
    return {
        "generated_utc": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "battlefields": fields,
        "runs": shown,
        "reflections": {k: v for k, v in reflections.items() if k in keys},
        "has_monthly": any(r["monthly"] for r in shown),
        "rename_note": "v1.4부터 표기 변경: 절제B→절제JS, 절제S→절제MDD, 인내B→인내JS, 인내S→인내MDD, 유연B→유연JS, 유연S→유연MDD",
    }


# ---------------------------------------------------------------- 거치식(연구용 11명)

def read_decum_summary(path):
    with path.open(encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    out = []
    for r in rows:
        if r["status"] not in ("alive", "bankrupt") or r["drained"] not in ("0", "1"):
            raise BuildError(f"{path.parent.name}: summary.csv 상태 값 오류({r['participant']})")
        out.append({
            "rank": int(r["rank"]), "raw": r["participant"], "name": r["name"], "status": r["status"],
            "last_date": r["last_date"], "final_nw": fnum(r["final_net_worth"]),
            "final_bucket": fnum(r["final_bucket"]), "total_paid": fnum(r["total_paid"]),
            "unpaid": fnum(r["unpaid_living"]), "drained": r["drained"] == "1",
            "bankrupt_date": r.get("bankrupt_date") or None, "bankrupt_cause": r.get("bankrupt_cause") or None,
        })
    return out


def load_decum_runs(results_dir):
    """거치식 연구용 결과(results/season2_research/backtest_s2r_*)를 읽는다. 폴더가 없으면 [].
    같은 시나리오의 결과가 여럿이면 가장 최근 실행을 싣고 나머지는 개수만 남긴다."""
    if not results_dir.is_dir():
        return []
    by_sid = {}
    for d in sorted(results_dir.glob("backtest_s2r_*")):
        need = [d / "run.json", d / "scenario.json", d / "summary.csv"]
        if not d.is_dir() or not all(p.exists() for p in need):
            continue
        run = json.loads((d / "run.json").read_text(encoding="utf-8"))
        scen = json.loads((d / "scenario.json").read_text(encoding="utf-8"))
        if run.get("season") != 2 or scen.get("season") != 2 or not run.get("research_version"):
            raise BuildError(f"{d.name}: 거치식 연구용 결과(run.json season 2·research_version)가 아님")
        by_sid.setdefault(run.get("scenario_id"), []).append((run.get("created_utc") or "", d, run, scen))
    runs = []
    for sid, group in by_sid.items():
        _, d, run, scen = max(group, key=lambda g: g[0])
        recorded = run.get("outputs") or {}
        for name in ("summary.csv", "monthly_records.csv"):
            p = d / name
            if name not in recorded and name == "summary.csv":
                raise BuildError(f"{d.name}: run.json 에 summary.csv SHA-256 기록이 없음")
            if name in recorded and p.exists() and sha256_file(p) != recorded[name]:
                raise BuildError(f"{d.name}: {name} 의 SHA-256 이 run.json 기록과 다름")
        ranking = read_decum_summary(d / "summary.csv")
        if len(ranking) != DECUM_PARTICIPANTS:
            raise BuildError(f"{d.name}: 거치식 참가자 {len(ranking)}명 ≠ {DECUM_PARTICIPANTS}명")
        monthly = None
        mpath = d / "monthly_records.csv"
        if mpath.exists():
            dates, series, stats = read_monthly(mpath, before_col="net_worth_before")
            months = run.get("input", {}).get("months")
            if months is not None and len(dates) != int(months):
                raise BuildError(f"{d.name}: 월별 기록 {len(dates)}개월 ≠ run.json {months}개월")
            for row in ranking:
                s = stats.get(row["raw"])
                if s is None:
                    raise BuildError(f"{d.name}: 월별 기록에 {row['raw']} 없음")
                a, b = s["final_nw"], row["final_nw"]
                if a is None or b is None or abs(a - b) > 1e-9 * max(1.0, abs(b)):
                    raise BuildError(f"{d.name}: {row['raw']} final_nw 불일치 (월별 {a} vs 순위표 {b})")
                row["avg_rr"], row["cagr"], row["mdd"] = s["avg_rr"], s["cagr"], s["mdd"]
            monthly = {"dates": dates, "series": {DISPLAY_NAME.get(k, k): v for k, v in series.items()}}
        for row in ranking:
            row["short"] = DISPLAY_NAME.get(row["raw"], row["raw"])
            for k in ("avg_rr", "cagr", "mdd"):
                row.setdefault(k, None)
        asset = scen.get("asset") or run.get("asset")
        borrow = float(scen.get("borrow_rate", 0) or 0)
        cash = float(scen.get("cash_rate", 0) or 0)
        if borrow == 0 and cash == 0:
            raise BuildError(f"{d.name}: 금리 0% 결과는 싣지 않음")
        runs.append({
            "folder": f"season2_research/{d.name}", "run_id": run.get("run_id"), "created": run.get("created_utc"),
            "scenario_id": sid, "rules": run.get("participant_rules_version"),
            "season2_rules": run.get("season2_rules_version"), "research_version": run.get("research_version"),
            "engine": run.get("engine_version"), "asset": asset, "borrow_rate": borrow, "cash_rate": cash,
            "rate_label": rate_label(borrow) + ("" if borrow == cash else f" (저축 {cash*100:g}%)"),
            "reflection_key": DECUM_PREFIX + reflection_key(asset, borrow, cash),
            "first_month": run.get("input", {}).get("first_month", "")[:7],
            "last_month": run.get("input", {}).get("last_month", "")[:7],
            "scenario_label": scen.get("battlefield_label"), "scenario_era": scen.get("battlefield_era"),
            "ranking": ranking, "monthly": monthly, "predictions": [], "superseded": len(group) - 1,
            "_settings": {k: scen.get(k) for k in ("initial_wealth", "withdrawal_rate", "bucket_months",
                                                   "depletion_threshold")},
        })
    return runs


def build_decum(runs, reflections=None):
    """거치식 자료(내장 자료의 "decum" 항목). 결과가 없으면 None."""
    if not runs:
        return None
    settings = {json.dumps(r["_settings"], sort_keys=True) for r in runs}
    if len(settings) != 1:
        raise BuildError("거치식 결과의 초기 자산·인출률·비상금·고갈 기준이 서로 다름")
    st = runs[0]["_settings"]
    w0, rate, months, thr = (float(st["initial_wealth"]), float(st["withdrawal_rate"]),
                             int(st["bucket_months"]), float(st["depletion_threshold"]))
    monthly_w = w0 * rate / 12
    fields = []
    for code in sorted({r["asset"] for r in runs}, key=lambda c: (BATTLEFIELDS.get(c, {}).get("order", 99), c)):
        info = BATTLEFIELDS.get(code, {})
        sample = next(r for r in runs if r["asset"] == code)
        label = sample["scenario_label"] or info.get("label") or code
        order = info.get("order")
        fields.append({"code": code, "order": order, "title": (f"{order}전장 " if order else "") + label,
                       "era": sample["scenario_era"] or info.get("era")})
    shown = [{k: v for k, v in r.items() if k != "_settings"} for r in runs]
    shown.sort(key=lambda r: (BATTLEFIELDS.get(r["asset"], {}).get("order", 99), r["borrow_rate"]))
    keys = {r["reflection_key"] for r in shown}
    reflections = reflections or {}
    for k in sorted(k for k in set(reflections) - keys if k.startswith(DECUM_PREFIX)):
        print(f"경고: {REFLECTIONS_FILE} 의 '{k}' 에 맞는 거치식 전장·금리환경이 없어 쓰지 않음", file=sys.stderr)
    return {
        "label": "거치식",
        "generated_utc": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "research_version": shown[0]["research_version"],
        "settings": {"initial_wealth": w0, "withdrawal_rate": rate, "monthly_withdrawal": monthly_w,
                     "bucket_months": months, "bucket": monthly_w * months, "drained_below": w0 * thr},
        "battlefields": fields,
        "runs": shown,
        "reflections": {k: v for k, v in reflections.items() if k in keys},
        "has_monthly": any(r["monthly"] for r in shown),
    }


def attach_decum(data, decum):
    """적립식 자료 뒤에 "decum" 항목 하나를 붙인 새 dict(적립식 항목의 순서·값은 그대로)."""
    out = {k: v for k, v in data.items() if k != "decum"}
    if decum is not None:
        out["decum"] = decum
    return out


def existing_data(path):
    """이미 만든 대시보드 파일의 내장 자료(JSON)를 읽는다."""
    html = path.read_text(encoding="utf-8")
    m = re.search(r'<script type="application/json" id="rr-data">([\s\S]*?)</script>', html)
    if not m:
        raise BuildError(f"{path} 에 내장 자료(rr-data)가 없음")
    data = json.loads(m.group(1))
    if not isinstance(data, dict) or not data.get("runs") or not data.get("battlefields"):
        raise BuildError(f"{path} 의 내장 자료에 적립식 결과가 없음")
    return data


PLACEHOLDER = "__RR_DATA_JSON__"
# 외부 자원(CDN 스크립트·웹 글꼴·외부 이미지·스타일)을 부르는 표현. 하나라도 있으면 빌드를 멈춘다.
EXTERNAL_REF = re.compile(
    r"""(?:\b(?:src|href|action|poster|data)\s*=\s*["']?\s*(?:https?:)?//)"""
    r"""|(?:@import)|(?:url\(\s*["']?\s*(?:https?:)?//)|(?:\bimport\s*\(\s*["'](?:https?:)?//)""",
    re.IGNORECASE)
URL_TEXT = re.compile(r"https?://", re.IGNORECASE)   # 주소 문자열 자체도 0건으로 유지한다


def embed_json(data):
    """<script type="application/json"> 안에 넣을 JSON. '<', '>', '&' 를 \\u 형식으로 바꿔
    HTML 해석기가 자료 속 '</script>'·'<!--' 를 태그로 오인하지 않게 한다(JSON.parse 결과는 같다).
    '/' 는 '\\/' 로 적어 소감·예측 글에 주소가 있어도 파일에 'https://' 문자열이 생기지 않게 한다."""
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return (payload.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
            .replace("/", "\\/").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029"))


def render(data):
    template = (Path(__file__).resolve().parent / "dashboard_template.html").read_text(encoding="utf-8")
    if template.count(PLACEHOLDER) != 1:
        raise BuildError("템플릿 자리표시자가 정확히 한 번 있어야 함")
    try:
        payload = embed_json(data)
    except ValueError as e:                 # NaN·무한대가 섞이면 JSON이 깨지므로 멈춘다
        raise BuildError(f"내장 자료에 유한하지 않은 수치: {e}")
    html = template.replace(PLACEHOLDER, payload)
    m = EXTERNAL_REF.search(html) or URL_TEXT.search(html)
    if m:
        raise BuildError(f"외부 자원 참조가 들어감(오프라인에서 멈출 수 있음): {m.group(0)!r}")
    for w in FORBIDDEN_WORDS[:2]:           # 화면·스크립트·내장 자료 전체에서 금지
        if w in html:
            raise BuildError(f"금지 표현 '{w}' 이 들어감")
    return html


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", default="docs/index.html", help="출력 파일(저장소 기준 상대 경로)")
    ap.add_argument("--reskin", metavar="HTML",
                    help="이 대시보드 파일의 적립식 자료를 그대로 두고 화면 틀과 거치식 자료만 새로 넣는다(--out 이 없으면 같은 파일에 쓴다)")
    args = ap.parse_args(argv)
    if args.reskin and "--out" not in (argv if argv is not None else sys.argv[1:]):
        args.out = args.reskin
    excluded = []
    try:
        reflections = load_reflections(ROOT / REFLECTIONS_FILE)
        if args.reskin:
            data = existing_data(ROOT / args.reskin)
        else:
            runs = load_runs(ROOT / "results", excluded)
            preds = load_predictions(ROOT / "reports")
            data = build_data(runs, preds, reflections)
        decum = build_decum(load_decum_runs(ROOT / DECUM_DIR), reflections)
        data = attach_decum(data, decum)
        html = render(data)
    except (BuildError, OSError, ValueError, KeyError) as e:
        print(f"오류: {e}", file=sys.stderr)
        return 1
    out = ROOT / args.out
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html, encoding="utf-8")
    print(f"생성: {args.out} ({len(html):,} bytes){' — 적립식 자료는 ' + args.reskin + ' 그대로' if args.reskin else ''}")
    for r in data["runs"]:
        print(f"  {r['asset']:<10} {r['rate_label']:<10} 참가자 {len(r['ranking'])}명 "
              f"월별 {'있음' if r['monthly'] else '없음'}  예측 {len(r['predictions'])}건  "
              f"소감 기본값 {'있음' if r['reflection_key'] in data['reflections'] else '없음'}  ({r['folder']})")
    for r in (data.get("decum") or {}).get("runs", []):
        print(f"  거치식 {r['asset']:<10} {r['rate_label']:<10} 참가자 {len(r['ranking'])}명 "
              f"월별 {'있음' if r['monthly'] else '없음'}  ({r['folder']})")
    for name, reason in excluded:
        print(f"  제외: {name} ({reason})")
    if not data["has_monthly"]:
        print("참고: 월별 기록(monthly_records.csv)이 없어 순자산·낙폭 추이 차트와 평균 실제 RR·CAGR은 비어 있다.\n"
              "      월별 기록이 있는 컴퓨터에서 다시 실행하면 채워진다.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
