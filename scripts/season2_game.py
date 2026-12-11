"""게임 페이지(docs/game.html)에 넣는 시즌2(은퇴자·인출기) 자료를 만든다.

scripts/build_game.py 가 부른다. 시즌1 자료(rr-game 의 battlefields)는 건드리지 않고,
최상위 "season2" 항목 하나만 덧붙인다. 시즌2 결과가 하나도 없으면 아무것도 덧붙이지 않는다(시즌1 화면 그대로).

공개하는 것(전장 × 금리 경로 27가지 × 6용사)
- ranking: hero, rank, status, final_nw(소수 2자리), bankrupt(YYYY-MM 또는 null), drained(종료 실질 고갈 여부),
           cause(파산 원인: "pre" = 인출 전 순자산 0 이하, "after" = 인출 후 고갈, 생존자는 null)
- nw: 월별 총순자산(투자계좌 + 비상금, 정수 반올림, 파산 다음 달부터 null)
- bk: 월별 비상금 버킷 잔액(정수 반올림, 파산 다음 달부터 null)
- wd: 월별 생활비 인출 상태 한 글자. a = 투자계좌에서 전액, b = 비상금에서 전액, m = 둘 다에서 나눠서,
      x = 그 달 파산, - = 파산 이후
- act: 월별 매매 구분 한 글자. b = 매수, s = 전략 매도(비중 축소), l = 투자계좌 청산, h = 그 밖(생활비만), - = 파산 이후
- mix: 리밸런싱 직후 투자계좌 주식 ÷ 투자계좌 순자산을 10%p 단위로 반올림한 n 을 chr(48 + n), '.' = 파산 이후
보유액·현금·부채·매수액·매도액·목표 RR 의 원래 값과 monthly_records.csv 는 넣지 않는다(시즌1 16번 결정과 같은 공개 범위).
"""
import csv
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import season2 as s2  # noqa: E402

GAME_HEROES = {"성실": "성실", "신중": "신중", "용기": "용기", "인내MDD": "인내", "절제MDD": "절제", "유연MDD": "유연"}
RANKING_KEYS = {"hero", "rank", "status", "final_nw", "bankrupt", "drained", "cause"}
CAUSE_CODE = {"pre_withdrawal": "pre", "after_withdrawal": "after"}
COMBO_KEYS = {"ranking", "nw", "bk", "wd", "act", "mix"}
WD_RE = re.compile(r"\A[abmx\-]*\Z")
ACT_RE = re.compile(r"\A[bslh\-]*\Z")
MIX_RE = re.compile(r"\A[0-X.]*\Z")
SETTINGS = {"initial_wealth": 100000, "monthly_withdrawal": 250, "bucket": 15000, "drained_below": 20000}
TRADE_EPS = 0.5          # 매수·전략 매도를 「했다」고 보는 최소 금액(점). 절제형의 소수점 단위 미세 조정은 h 로 본다.


class Season2GameError(Exception):
    pass


def _num(v):
    return float(v) if v not in ("", None) else 0.0


def hero_series(rows, dates):
    """한 참가자의 월별 기록(시간순, dict 값은 숫자 또는 문자열)으로 공개 자료를 만든다."""
    n = len(dates)
    if not rows or len(rows) > n or [r["date"][:7] for r in rows] != dates[:len(rows)]:
        raise Season2GameError("월별 기록 개월 수가 다름")
    nw, bk, wd, act, mix = [], [], [], [], []
    dead = False
    for row in rows:
        if dead:
            raise Season2GameError("파산 이후 추가 기록이 있음")
        st = row["status"]
        if st not in ("alive", "bankrupt"):
            raise Season2GameError(f"알 수 없는 상태 '{st}'")
        nw.append(int(round(_num(row["net_worth"]))))
        bk.append(int(round(_num(row["bucket"]))))
        if st == "bankrupt":
            dead = True
            wd.append("x"); act.append("-"); mix.append(".")
            continue
        pa, pb = _num(row["paid_account"]), _num(row["paid_bucket"])
        wd.append("m" if pa > 0 and pb > 0 else "b" if pb > 0 else "a")
        if _num(row["liquidation_sell"]) > 0 or _num(row["liquidation_repay"]) > 0:
            act.append("l")
        elif _num(row["strategy_sell"]) > TRADE_EPS:
            act.append("s")
        elif _num(row["buy"]) > TRADE_EPS:
            act.append("b")
        else:
            act.append("h")
        account, stock = _num(row["account"]), _num(row["stock"])
        k = int(round(stock / account * 10)) if account > 0 else 0
        mix.append(chr(48 + max(0, min(40, k))))
    if len(rows) < n and not dead:
        raise Season2GameError("월별 기록 개월 수가 다름")
    pad = n - len(rows)
    return {"nw": nw + [None] * pad, "bk": bk + [None] * pad, "wd": "".join(wd) + "-" * pad,
            "act": "".join(act) + "-" * pad, "mix": "".join(mix) + "." * pad}


def combo_from(records, summary, dates, assign_ranks):
    """엔진 출력(records 목록, summary 목록)으로 게임 조합 하나를 만든다."""
    by = {}
    for r in records:
        by.setdefault(r["participant"], []).append(r)
    if sorted(by) != sorted(GAME_HEROES) or sorted(s["participant"] for s in summary) != sorted(GAME_HEROES):
        raise Season2GameError("시즌2 참가자 구성이 순혈 6용사와 다름")
    out = {"ranking": None, "nw": {}, "bk": {}, "wd": {}, "act": {}, "mix": {}}
    for raw, hero in GAME_HEROES.items():
        ser = hero_series(by[raw], dates)
        for k in ("nw", "bk", "wd", "act", "mix"):
            out[k][hero] = ser[k]
    rows = []
    for s in summary:
        alive = s["status"] == "alive"
        final = float(s["final_net_worth"])
        drained = s["drained"] in (True, "1")
        rows.append({"hero": GAME_HEROES[s["participant"]], "status": s["status"], "final_nw": round(final, 2),
                     "bankrupt": None if alive else s["bankrupt_date"][:7], "drained": bool(drained),
                     "cause": None if alive else CAUSE_CODE.get(s["bankrupt_cause"])})
        if not alive and rows[-1]["cause"] is None:
            raise Season2GameError(f"{s['participant']} 파산 원인이 없음")
        last = by[s["participant"]][-1]
        if abs(_num(last["net_worth"]) - final) > 1e-6 * max(1.0, abs(final)):
            raise Season2GameError(f"{s['participant']} 최종 순자산이 월별 기록과 다름")
    out["ranking"] = assign_ranks(rows)
    for r in out["ranking"]:
        r["drained"] = bool(r["drained"])
    return out


def load_results(duel_dir, schedule_code, sha256_file):
    """results/season2/duel/backtest_*/ → {전장 코드: {조합: {"dates", "records", "summary"}}}(같은 조합은 최신 run_id)."""
    latest = {}
    if not duel_dir.is_dir():
        return {}
    for d in sorted(duel_dir.glob("backtest_*")):
        need = [d / "run.json", d / "scenario.json", d / "summary.csv"]
        if not d.is_dir() or not all(p.exists() for p in need):
            continue
        run = json.loads((d / "run.json").read_text(encoding="utf-8"))
        scen = json.loads((d / "scenario.json").read_text(encoding="utf-8"))
        if scen.get("season") != 2 or run.get("season") != 2:
            raise Season2GameError(f"{d.name}: 시즌2 결과가 아님")
        code = schedule_code(scen, d.name)
        key = (scen["asset"], code)
        if key not in latest or run.get("run_id", "") >= latest[key][0]:
            latest[key] = (run.get("run_id", ""), d, run)
    found = {}
    for (asset, code), (_, d, run) in sorted(latest.items()):
        recorded = run.get("outputs") or {}
        for name in ("summary.csv", "monthly_records.csv"):
            p = d / name
            if not p.exists():
                raise Season2GameError(f"{d.name}: {name} 없음(월별 기록이 있는 작업 컴퓨터에서 실행해야 함)")
            if sha256_file(p) != recorded.get(name):
                raise Season2GameError(f"{d.name}: {name} 의 SHA-256 이 run.json 기록과 다름")
        with (d / "monthly_records.csv").open(encoding="utf-8", newline="") as f:
            records = list(csv.DictReader(f))
        with (d / "summary.csv").open(encoding="utf-8", newline="") as f:
            summary = list(csv.DictReader(f))
        dates = sorted({r["date"][:7] for r in records})
        months = (run.get("input") or {}).get("months")
        if months is not None and len(dates) != int(months):
            raise Season2GameError(f"{d.name}: 월별 기록 {len(dates)}개월 ≠ run.json {months}개월")
        found.setdefault(asset, {})[code] = {"dates": dates, "records": records, "summary": summary, "name": d.name}
    return found


def build(dash_fields, results, combos_all, assign_ranks, segment_of, season1_dates=None, approx=False):
    """dash_fields: 순서대로 [{code, title, era}]. results: load_results 형식. → season2 자료 또는 None."""
    if not results:
        return None
    fields = []
    for b in dash_fields:
        per = results.get(b["code"])
        if not per:
            continue
        missing = [c for c in combos_all if c not in per]
        if missing:
            raise Season2GameError(f"시즌2 {b['code']}: 대결 결과 {len(missing)}개 조합 없음 ({', '.join(missing[:6])})")
        dates = per["LLL"]["dates"]
        if season1_dates and b["code"] in season1_dates and season1_dates[b["code"]] != dates:
            raise Season2GameError(f"시즌2 {b['code']}: 월 목록이 시즌1 전장과 다름")
        combos = {}
        for c in combos_all:
            if per[c]["dates"] != dates:
                raise Season2GameError(f"시즌2 {b['code']} {c}: 월 목록이 다른 조합과 다름")
            try:
                combos[c] = combo_from(per[c]["records"], per[c]["summary"], dates, assign_ranks)
            except Season2GameError as e:
                raise Season2GameError(f"시즌2 {b['code']} {c}: {e}")
        seg_end = [max(i for i, d in enumerate(dates) if segment_of(d) == s) for s in range(3)]
        fields.append({"code": b["code"], "title": b["title"], "era": b.get("era") or "", "dates": dates,
                       "seg_end": seg_end, "combos": combos})
    extra = sorted(set(results) - {f["code"] for f in fields})
    if extra:
        raise Season2GameError(f"시즌2: 전장 이름을 찾지 못한 결과 {', '.join(extra)}")
    return {"approx": bool(approx), "settings": dict(SETTINGS), "battlefields": fields}


def check_public(season, assign_ranks):
    """시즌2 자료가 정해진 항목·형식뿐인지 확인한다(보유액·현금·부채 등 원래 값이 섞이지 않게)."""
    if set(season) != {"approx", "settings", "battlefields"}:
        raise Season2GameError("시즌2: 공개하지 않는 최상위 항목이 들어감")
    if season["settings"] != SETTINGS:
        raise Season2GameError("시즌2: settings 가 확정 스펙과 다름")
    heroes = set(GAME_HEROES.values())
    for f in season["battlefields"]:
        n = len(f["dates"])
        if set(f) != {"code", "title", "era", "dates", "seg_end", "combos"}:
            raise Season2GameError(f"시즌2 {f.get('code')}: 전장 항목이 다름")
        for code, c in f["combos"].items():
            if set(c) != COMBO_KEYS:
                raise Season2GameError(f"시즌2 {f['code']} {code}: 공개 항목이 다름 {sorted(set(c) ^ COMBO_KEYS)}")
            ranking = c["ranking"]
            if not isinstance(ranking, list) or sorted(r.get("hero") for r in ranking) != sorted(heroes):
                raise Season2GameError(f"시즌2 {f['code']} {code}: ranking 참가자 구성이 다름")
            for r in ranking:
                if set(r) != RANKING_KEYS or not isinstance(r["drained"], bool):
                    raise Season2GameError(f"시즌2 {f['code']} {code}: ranking 항목이 다름")
                if r["drained"] and not (r["status"] == "alive" and 0 < r["final_nw"] < SETTINGS["drained_below"]):
                    raise Season2GameError(f"시즌2 {f['code']} {code}: drained 표시가 규칙과 다름")
                if (r["status"] == "alive") != (r["cause"] is None) or r["cause"] not in (None, "pre", "after"):
                    raise Season2GameError(f"시즌2 {f['code']} {code}: 파산 원인 표시가 규칙과 다름")
            redo = assign_ranks([{k: r[k] for k in ("hero", "status", "final_nw", "bankrupt")} for r in ranking])
            if {r["hero"]: r["rank"] for r in redo} != {r["hero"]: r["rank"] for r in ranking}:
                raise Season2GameError(f"시즌2 {f['code']} {code}: 순위가 규칙과 다름")
            for key in ("nw", "bk"):
                block = c[key]
                if set(block) != heroes:
                    raise Season2GameError(f"시즌2 {f['code']} {code}: {key} 참가자 구성이 다름")
                for hero, vals in block.items():
                    if len(vals) != n or any(v is not None and (isinstance(v, bool) or not isinstance(v, int)) for v in vals):
                        raise Season2GameError(f"시즌2 {f['code']} {code} {hero}: {key} 형식이 정수 배열이 아님")
            for key, pat in (("wd", WD_RE), ("act", ACT_RE), ("mix", MIX_RE)):
                block = c[key]
                if set(block) != heroes:
                    raise Season2GameError(f"시즌2 {f['code']} {code}: {key} 참가자 구성이 다름")
                for hero, v in block.items():
                    if not isinstance(v, str) or len(v) != n or not pat.fullmatch(v):
                        raise Season2GameError(f"시즌2 {f['code']} {code} {hero}: {key} 형식이 다름")
            for hero in heroes:
                a, m, w = c["act"][hero], c["mix"][hero], c["wd"][hero]
                if any((ca == "-") != (cm == ".") or (ca == "-") != (cw in "x-") for ca, cm, cw in zip(a, m, w)):
                    raise Season2GameError(f"시즌2 {f['code']} {code} {hero}: 파산 표시 위치가 서로 다름")


def approx_results(season1_game):
    """미리보기용 가짜 결과: 공개된 시즌1 성실(주식 100%)의 월별 순자산으로 전장 지수를 대략 되살려 시즌2 엔진을 돌린다.

    정수로 반올림된 순자산에서 되살린 지수라 실제 종가와 다르다. 화면 흐름 확인에만 쓰고 docs/ 에는 저장하지 않는다.
    (게임 화면도 같은 방식으로 전장 지수 차트를 그린다.)"""
    scenarios = s2.make_scenarios()
    prefix = {f[0]: f[1] for f in s2.FIELDS}
    out = {}
    for b in season1_game["battlefields"]:
        nw = b["combos"]["LLL"]["nw"]["성실"]
        price = [100.0]
        for i in range(1, len(nw)):
            price.append(price[-1] * (nw[i] - 200) / nw[i - 1])
        months = [{"date": d + "-28", "price": p, "spread": 0.0} for d, p in zip(b["dates"], price)]
        for code_key, sc in scenarios.items():
            if not code_key.startswith(f"duel/s2_duel_{prefix[b['code']]}_"):
                continue
            code = sc["scenario_id"].rsplit("_", 1)[1]
            records, summary = s2.run(sc, months)
            rec = [dict(r, date=r["date"][:7]) for r in records]
            out.setdefault(b["code"], {})[code] = {"dates": list(b["dates"]), "records": rec, "summary": summary}
    return out
