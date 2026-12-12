#!/usr/bin/env python3
"""게임 「여섯 용사의 대결」(대결 모드) 페이지 docs/game.html 빌드 스크립트.

규칙(reports/2026-12-07_duel_mode_work_order.md):
  전장 소개 → 플레이어·컴퓨터가 용사 1명씩 선택(게임에 나오는 용사는 자체 신호 6명, 아래 GAME_HEROES) → 10년마다 주사위로 금리환경 결정(3번)
  → 마지막 달 순위가 높은 쪽이 승리.
  주사위 1·2 = 1%(L), 3·4 = 5%(M), 5·6 = 10%(H). 구간: ~2006-12 / 2007-01~2016-12 / 2017-01~끝.

입력
- 공식 대결 결과: results/duel/backtest_*/ (run.json, scenario.json, summary.csv, monthly_records.csv).
  scenario.json 의 rate_schedule 3구간에서 조합 이름(예: LHM)을 만든다. 전장마다 27개 조합이 모두 있어야 한다
  (6전장 × 27경로 = 162건: 미국·니케이225·아마존·항셍·코스피·황금). 결과가 하나도 없는 전장은 게임에서 빠진다.
  월별 기록(monthly_records.csv)은 GitHub에 올리지 않으므로 작업 컴퓨터에서 실행해야 한다.
  SHA-256(run.json 기록)과 최종 순자산·최대낙폭(월별 기록 ↔ 순위표)을 대조하고, 다르면 멈춘다.
- 전장 이름·시대: docs/index.html 에 내장된 대시보드 자료(rr-data). 새 전장은 대시보드를 먼저 빌드한다
  (전장 순서·이름은 build_dashboard.BATTLEFIELDS, 소개 문구·아이콘·테마색은 game_template.html 의 FIELD_DESC·FIELD_THEME).

근사 미리보기(--approx-preview <파일>)
- 대결 결과가 아직 없을 때 화면 흐름만 확인하려고 쓴다. 대시보드에 공개된 고정 금리 결과(R1~R3)의
  월별 순자산 변화율을 구간마다 이어 붙인 가짜 경로다. 화면에 경고를 띄우며 docs/ 안에는 저장하지 않는다.

화면만 다시 입히기(--reskin <기존 game.html> --keep-season2)
- 이미 만든 게임 페이지에 들어 있는 자료(rr-game)를 그대로 꺼내 지금 템플릿·그림으로 다시 만든다.
  결과 자료는 한 글자도 바꾸지 않으므로 월별 기록이 없는 컴퓨터에서도 화면(그림·문구·연출)만 고칠 수 있다.
  결과 자체가 바뀌었을 때(새 실행·새 전장)는 쓰지 않고, 작업 컴퓨터에서 기본 빌드를 한다.

시즌2(은퇴자·인출기, 기획안 B, 2026-12-11)
- 시즌2 대결 결과(results/season2/duel/backtest_*/, scripts/season2.py 가 만든 것)가 있으면 게임 자료 맨 끝에
  "season2" 항목 하나를 덧붙인다(자세한 공개 범위는 scripts/season2_game.py). 시즌1 자료(battlefields)는 한 글자도 바뀌지 않는다.
  결과가 없으면 덧붙이지 않고, 게임 화면의 시즌2 선택은 「준비 중」으로 잠긴다.
- --reskin 은 시즌1 자료를 그대로 두고, results/season2/duel 에 시즌2 결과가 있으면 그것으로 season2 항목을 새로 만들고,
  없으면 기존 페이지의 season2 항목을 그대로 옮긴다.
- --reskin 과 --keep-season2 를 함께 쓰면 결과 폴더를 읽지 않고 기존 rr-game 전체를 그대로 유지한다.
- --season2-preview <파일>: 공개된 시즌1 게임 자료의 성실(주식 100%) 순자산으로 전장 지수를 대략 되살려 시즌2 엔진을 돌린
  근사 미리보기(docs/ 밖에만 저장, 화면에 경고 표시).

사용법: python3 scripts/build_game.py [--out docs/game.html]
        python3 scripts/build_game.py --approx-preview /tmp/game_preview.html
        python3 scripts/build_game.py --reskin docs/game.html --keep-season2
        python3 scripts/build_game.py --season2-preview /tmp/game_season2_preview.html
종료 코드: 0 = 성공, 1 = 입력 오류·검산 불일치·결과 부족
Python 표준 라이브러리만 쓴다.
"""
import argparse
import base64
import csv
import itertools
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_dashboard as bd  # noqa: E402  (결과 읽기·검산·안전 점검을 그대로 재사용)
import season2_game as s2g  # noqa: E402  (시즌2 게임 자료. 시즌1 자료와 따로 만든다)

ROOT = bd.ROOT
PLACEHOLDER = "__RR_GAME_JSON__"
# 그림 파일(scripts/game_assets/*.png)은 템플릿의 "__ASSET_<파일 이름>__" 자리에 data URI로 넣는다(외부 주소 없음).
ASSET_DIR = Path(__file__).resolve().parent / "game_assets"
ASSET_RE = re.compile(r"__ASSET_([A-Za-z0-9_]+)__")
DATA_RE = re.compile(r'<script type="application/json" id="rr-data">(.*?)</script>', re.S)
GAME_RE = re.compile(r'<script type="application/json" id="rr-game">(.*?)</script>', re.S)
HEROES = ["성실", "용기", "신중", "절제JS", "절제MDD", "인내JS", "인내MDD", "유연JS", "유연MDD", "기다려전문가", "눈치가백단"]
RATE_CODE = {0.01: "L", 0.05: "M", 0.10: "H"}
CODE_RATE = {v: k for k, v in RATE_CODE.items()}
SEG_FROM = [None, "2007-01", "2017-01"]          # 1구간 시작은 전장 시작 월
SEG_TO = ["2006-12", "2016-12", None]            # 3구간 끝은 마지막 월
COMBOS = ["".join(c) for c in itertools.product("LMH", repeat=3)]
# 게임에 나오는 용사 6명(공식 이름 → 화면 이름). 「자체 신호 순혈」 체제(2026-12-10):
# 미국 정크 스프레드(JS)나 미국 S&P 500 낙폭처럼 전장 밖의 신호를 보는 5명(절제JS·인내JS·유연JS·기다려전문가·눈치가백단)은
# 게임에서 뺀다. 남은 6명은 고정 비중(성실·용기·신중)이거나 그 전장 자체 지수의 고점 대비 낙폭(*MDD)만 본다.
# 화면에서는 MDD 꼬리표를 떼고 인내·절제·유연으로 부르지만 원본은 각각 인내MDD·절제MDD·유연MDD 다
# (유연 = 유연MDD 주식추세맨. 예전 8명 체제의 유연은 유연JS 채권추세맨이었다).
# 순위는 이 6명 안에서 기존 순위 규칙으로 다시 매긴다(두 용사 사이의 앞뒤는 11명 순위와 같다).
# 11명 공식 결과(results/, docs/index.html)는 그대로 두고 게임 화면만 6명으로 줄인다.
GAME_HEROES = {"성실": "성실", "신중": "신중", "용기": "용기", "인내MDD": "인내", "절제MDD": "절제", "유연MDD": "유연"}
EXCLUDED_HEROES = ("절제JS", "인내JS", "유연JS", "기다려전문가", "눈치가백단")


class GameBuildError(Exception):
    pass


def to_game(combo):
    """11명 결과를 게임 6명으로 줄이고 화면 이름으로 바꾼 뒤 6명 안에서 순위를 다시 매긴다."""
    rows = [{"hero": GAME_HEROES[r["hero"]], "status": r["status"], "final_nw": r["final_nw"], "bankrupt": r["bankrupt"]}
            for r in combo["ranking"] if r["hero"] in GAME_HEROES]
    out = {"ranking": assign_ranks(rows), "nw": {GAME_HEROES[h]: v for h, v in combo["nw"].items() if h in GAME_HEROES}}
    for key in ("act", "mix"):
        if combo.get(key):
            out[key] = {GAME_HEROES[h]: v for h, v in combo[key].items() if h in GAME_HEROES}
    return out


# ---------------------------------------------------------------- 대략적인 포지션(PM 결정 16번, 2026-12-08)
# 공개하는 것은 아래 두 가지뿐이다. 주식평가액·현금·부채·매수액·매도액·목표 RR의 원래 값은 게임 파일에 넣지 않는다.
#   act: 월마다 한 글자. b = 매수 확대(그 달 월급보다 많이 삼), s = 비중 축소/매도, r = 빚 상환(안 사고 월급으로 빚을 갚음),
#        h = 홀딩(월급만큼만 사거나 안 삼), - = 파산 이후
#   mix: 월마다 한 글자. 리밸런싱 직후 주식 ÷ 순자산을 10%p 단위로 반올림한 n(0~40)을 chr(48 + n)으로 적는다. '.' = 파산 이후
#        현금·부채는 따로 적지 않는다(현금과 부채를 동시에 갖지 않으므로 주식 비율에서 거꾸로 나온다: 100% 미만 = 현금, 초과 = 빚).
ACT_RE = re.compile(r"\A[bshr\-]*\Z")
MIX_RE = re.compile(r"\A[0-X.]*\Z")
INCOME = 200.0
RANKING_KEYS = {"hero", "rank", "status", "final_nw", "bankrupt"}


def coarse_positions(path, dates):
    """월별 기록에서 참가자별 act·mix 문자열을 만든다. 필요한 열이 없으면 None."""
    with path.open(encoding="utf-8", newline="") as fh:
        rd = csv.DictReader(fh)
        need = {"date", "participant", "status", "stock", "debt", "net_worth", "buy", "sell"}
        if not need <= set(rd.fieldnames or []):
            return None
        by = {}
        for row in rd:
            by.setdefault(row["participant"], []).append(row)
    act, mix = {}, {}
    for who, rows in by.items():
        if not rows or len(rows) > len(dates) or [r["date"][:7] for r in rows] != dates[:len(rows)]:
            raise GameBuildError(f"{path.parent.name}: {who} 월별 기록 개월 수가 다름")
        if len(rows) < len(dates) and rows[-1]["status"] != "bankrupt":
            raise GameBuildError(f"{path.parent.name}: {who} 월별 기록 개월 수가 다름")
        a, m, prev_debt, dead = [], [], 0.0, False
        for i, row in enumerate(rows):
            st = row["status"]
            if st not in ("alive", "bankrupt"):
                raise GameBuildError(f"{path.parent.name}: {who} 알 수 없는 상태 '{st}'")
            if dead:
                raise GameBuildError(f"{path.parent.name}: {who} 파산 이후 추가 기록이 있음")
            if st == "bankrupt":
                if i == 0:
                    raise GameBuildError(f"{path.parent.name}: {who} 첫 달 파산 기록은 허용하지 않음")
                dead = True
                a.append("-"); m.append("."); continue
            stock, debt, nw = float(row["stock"]), float(row["debt"]), float(row["net_worth"])
            buy, sell = float(row["buy"] or 0), float(row["sell"] or 0)
            if i == 0:
                a.append("h")
            elif sell > 0:
                a.append("s")
            elif buy > INCOME * 1.001:
                a.append("b")
            elif buy == 0.0 and prev_debt > 0:
                a.append("r")
            else:
                a.append("h")
            n = int(round(stock / nw * 10)) if nw > 0 else 0
            m.append(chr(48 + max(0, min(40, n))))
            prev_debt = debt
        pad = len(dates) - len(rows)
        if pad > 0:
            a.extend("-" * pad)
            m.extend("." * pad)
        act[bd.DISPLAY_NAME.get(who, who)] = "".join(a)
        mix[bd.DISPLAY_NAME.get(who, who)] = "".join(m)
    return {"act": act, "mix": mix}


def check_public(game):
    """게임 파일에 넣는 자료가 정해진 항목뿐인지 확인한다(원래 포지션 값이 섞여 들어가지 않게)."""
    allowed = {"ranking", "nw", "act", "mix"}
    expected_heroes = set(GAME_HEROES.values())
    for f in game["battlefields"]:
        n = len(f["dates"])
        for code, c in f["combos"].items():
            extra = set(c) - allowed
            if extra:
                raise GameBuildError(f"{f['code']} {code}: 공개하지 않는 항목이 들어감 {sorted(extra)}")
            ranking = c.get("ranking")
            if not isinstance(ranking, list):
                raise GameBuildError(f"{f['code']} {code}: ranking 형식 오류")
            for row in ranking:
                if not isinstance(row, dict) or set(row) - RANKING_KEYS:
                    raise GameBuildError(f"{f['code']} {code}: ranking 에 허용하지 않는 항목이 들어감")
            if sorted(r.get("hero") for r in ranking) != sorted(expected_heroes):
                raise GameBuildError(f"{f['code']} {code}: ranking 참가자 구성이 게임 {len(expected_heroes)}명과 다름")
            redo = assign_ranks([{k: r.get(k) for k in ("hero", "status", "final_nw", "bankrupt")} for r in ranking])
            if {r["hero"]: r["rank"] for r in redo} != {r["hero"]: r.get("rank") for r in ranking}:
                raise GameBuildError(f"{f['code']} {code}: ranking 순위가 게임 {len(expected_heroes)}명 안의 순위 규칙과 다름")
            nw = c.get("nw")
            if not isinstance(nw, dict) or set(nw) != expected_heroes:
                raise GameBuildError(f"{f['code']} {code}: nw 참가자 구성이 다름")
            for hero, vals in nw.items():
                if not isinstance(vals, list) or len(vals) != n or any(
                    v is not None and (isinstance(v, bool) or not isinstance(v, int)) for v in vals
                ):
                    raise GameBuildError(f"{f['code']} {code} {hero}: nw 형식이 정해진 정수 배열이 아님")
            has_act, has_mix = "act" in c, "mix" in c
            if has_act != has_mix:
                raise GameBuildError(f"{f['code']} {code}: act 와 mix 는 함께 있어야 함")
            if has_act:
                for key, pat in (("act", ACT_RE), ("mix", MIX_RE)):
                    block = c.get(key)
                    if not isinstance(block, dict) or set(block) != expected_heroes:
                        raise GameBuildError(f"{f['code']} {code}: {key} 참가자 구성이 다름")
                    for hero, v in block.items():
                        if not isinstance(v, str) or len(v) != n or not pat.fullmatch(v):
                            raise GameBuildError(f"{f['code']} {code} {hero}: {key} 형식이 정해진 글자·길이가 아님")
                for hero in expected_heroes:
                    a, m = c["act"][hero], c["mix"][hero]
                    if any((ca == "-") != (cm == ".") for ca, cm in zip(a, m)):
                        raise GameBuildError(f"{f['code']} {code} {hero}: act 와 mix 의 파산 표시 위치가 다름")


def segment_of(month):
    return 0 if month <= SEG_TO[0] else 1 if month <= SEG_TO[1] else 2


def assign_ranks(rows):
    """기존 순위 규칙: 생존자는 최종 순자산 내림차순, 파산자는 그 아래에서 늦게 파산한 순. 같으면 같은 순위."""
    alive = sorted((r for r in rows if r["status"] == "alive"), key=lambda r: -r["final_nw"])
    dead = sorted((r for r in rows if r["status"] != "alive"), key=lambda r: r["bankrupt"], reverse=True)
    out, prev, rank = alive + dead, None, 0
    for i, r in enumerate(out, 1):
        k = (r["status"], r["final_nw"] if r["status"] == "alive" else r["bankrupt"])
        if k != prev:
            rank = i
        r["rank"], prev = rank, k
    return out


# ---------------------------------------------------------------- 대시보드 자료
def read_dashboard_data(path):
    html = path.read_text(encoding="utf-8")
    m = DATA_RE.search(html)
    if not m:
        raise GameBuildError(f"{path} 에서 내장 자료(rr-data)를 찾지 못함")
    return json.loads(m.group(1))


# ---------------------------------------------------------------- 공식 대결 결과
def schedule_code(scen, name):
    sched = scen.get("rate_schedule")
    if not isinstance(sched, list) or len(sched) != 3:
        raise GameBuildError(f"{name}: rate_schedule 3구간이 아님")
    code = ""
    for i, seg in enumerate(sched):
        if (SEG_FROM[i] and seg.get("from") != SEG_FROM[i]) or seg.get("to") != SEG_TO[i]:
            raise GameBuildError(f"{name}: {i + 1}구간 경계가 규칙({SEG_FROM[i] or '시작'}~{SEG_TO[i] or '끝'})과 다름")
        b, c = seg.get("borrow_rate"), seg.get("cash_rate")
        if b != c or b not in RATE_CODE:
            raise GameBuildError(f"{name}: {i + 1}구간 금리가 1%·5%·10%(차입 = 저축)가 아님")
        code += RATE_CODE[b]
    return code


def load_official(duel_dir):
    """{전장 코드: {조합: {"dates", "ranking", "nw"}}}"""
    # 같은 (전장, 조합)을 여러 번 실행한 경우(예: 옛 v1.5 10명 기록 보존 후 v1.6 11명 재실행) 가장 최근 run_id 를 선택한다.
    latest = {}
    for d in sorted(duel_dir.glob("backtest_*")):
        need = [d / "run.json", d / "scenario.json", d / "summary.csv"]
        if not d.is_dir() or not all(p.exists() for p in need):
            continue
        run = json.loads((d / "run.json").read_text(encoding="utf-8"))
        scen = json.loads((d / "scenario.json").read_text(encoding="utf-8"))
        asset = scen.get("asset") or run.get("asset")
        code = schedule_code(scen, d.name)
        run_id = run.get("run_id") or ""
        key = (asset, code)
        if key not in latest or run_id >= latest[key][0]:
            latest[key] = (run_id, d, run, scen)

    found = {}
    for (asset, code), (_, d, run, scen) in sorted(latest.items()):
        recorded = run.get("outputs") or {}
        for name in ("summary.csv", "monthly_records.csv"):
            p = d / name
            if name in recorded and p.exists() and bd.sha256_file(p) != recorded[name]:
                raise GameBuildError(f"{d.name}: {name} 의 SHA-256 이 run.json 기록과 다름")
        mpath = d / "monthly_records.csv"
        if not mpath.exists():
            raise GameBuildError(f"{d.name}: 월별 기록 없음(월별 기록이 있는 작업 컴퓨터에서 실행해야 함)")
        ranking = bd.read_summary(d / "summary.csv")
        dates, series, stats = bd.read_monthly(mpath)
        months = run.get("input", {}).get("months")
        if months is not None and len(dates) != int(months):
            raise GameBuildError(f"{d.name}: 월별 기록 {len(dates)}개월 ≠ run.json {months}개월")
        rows = []
        for r in ranking:
            s = stats.get(r["raw"])
            if s is None:
                raise GameBuildError(f"{d.name}: 월별 기록에 {r['raw']} 없음")
            for k in ("final_nw", "mdd"):
                if s[k] is None or r[k] is None or abs(s[k] - r[k]) > 1e-9 * max(1.0, abs(r[k])):
                    raise GameBuildError(f"{d.name}: {r['raw']} {k} 불일치")
            hero = bd.DISPLAY_NAME.get(r["raw"], r["raw"])
            rows.append({"hero": hero, "rank": r["rank"], "status": r["status"], "final_nw": round(r["final_nw"], 2),
                         "bankrupt": (r["bankrupt_date"] or "")[:7] or None})
        if sorted(x["hero"] for x in rows) != sorted(HEROES):
            raise GameBuildError(f"{d.name}: {len(HEROES)}명 참가자 구성이 다름")
        nw = {bd.DISPLAY_NAME.get(k, k): [None if v is None else int(round(v)) for v in s["nw"]] for k, s in series.items()}
        pos = coarse_positions(mpath, dates)
        found.setdefault(asset, {})[code] = {"dates": dates, "ranking": rows, "nw": nw, **(pos or {})}
    return found


# ---------------------------------------------------------------- 근사 미리보기
def approx_battlefield(base_runs):
    """고정 금리 결과(R1·R2·R3)의 월별 순자산 변화율을 구간별로 이어 붙인 가짜 경로(화면 확인용)."""
    by_code = {RATE_CODE[r["borrow_rate"]]: r for r in base_runs if r["borrow_rate"] == r["cash_rate"] and r["borrow_rate"] in RATE_CODE}
    if sorted(by_code) != ["H", "L", "M"] or any(not r.get("monthly") for r in by_code.values()):
        return None
    dates = by_code["L"]["monthly"]["dates"]
    income = 200.0
    combos = {}
    for code in COMBOS:
        rows, nws = [], {}
        for h in HEROES:
            nw, bank, last = [], None, None
            for t, d in enumerate(dates):
                if t == 0:
                    v = by_code[code[0]]["monthly"]["series"][h]["nw"][0]
                    nw.append(v); last = v; continue
                if bank:
                    nw.append(None); continue
                order = [code[segment_of(d)]] + [c for c in "LMH" if c != code[segment_of(d)]]
                g = None
                for c in order:                      # 그 구간 금리 결과가 이미 파산했으면 다른 금리의 변화율을 빌린다
                    s = by_code[c]["monthly"]["series"][h]["nw"]
                    if s[t] is not None and s[t - 1] is not None and s[t - 1] > 0:
                        g = (s[t] - income) / s[t - 1] if s[t] > 0 else s[t] / s[t - 1]
                        break
                before = last * g if g is not None else 0.0
                if before <= 0:
                    bank = d; nw.append(round(before, 2)); last = before; continue
                last = before + income
                nw.append(round(last, 2))
            rows.append({"hero": h, "status": "bankrupt" if bank else "alive", "final_nw": round(last, 2), "bankrupt": bank})
            nws[h] = [None if v is None else int(round(v)) for v in nw]
        combos[code] = {"dates": dates, "ranking": assign_ranks(rows), "nw": nws}
    return combos


# ---------------------------------------------------------------- 조립
def build_game(dash, official, approx=False):
    fields = []
    for b in sorted(dash["battlefields"], key=lambda x: x["order"]):
        base = [r for r in dash["runs"] if r["asset"] == b["code"]]
        combos = official.get(b["code"], {})
        if approx:
            fake = approx_battlefield(base)
            if fake is None:
                continue
            combos = {**fake, **combos}
        if not combos:
            continue
        missing = [c for c in COMBOS if c not in combos]
        if missing:
            raise GameBuildError(f"{b['code']}: 대결 결과 {len(missing)}개 조합 없음 ({', '.join(missing[:6])}{' …' if len(missing) > 6 else ''})")
        dates = combos["LLL"]["dates"]
        for c in COMBOS:
            if combos[c]["dates"] != dates:
                raise GameBuildError(f"{b['code']} {c}: 월 목록이 다른 조합과 다름")
        seg_end = [max(i for i, d in enumerate(dates) if segment_of(d) == s) for s in range(3)]
        fields.append({
            "code": b["code"], "title": b["title"], "era": b.get("era") or "", "dates": dates, "seg_end": seg_end,
            "combos": {c: to_game(combos[c]) for c in COMBOS},
        })
    if not fields:
        raise GameBuildError("대결 결과가 없음(results/duel/). 근사 미리보기는 --approx-preview 로 만든다")
    extra = sorted(set(official) - {f["code"] for f in fields})
    if extra:
        raise GameBuildError(f"전장 이름을 찾지 못한 대결 결과: {', '.join(extra)}")
    return {"generated_utc": dash["generated_utc"], "approx": approx, "battlefields": fields}


# ---------------------------------------------------------------- 시즌2
def season2_from_results(root, game):
    """results/season2/duel 의 시즌2 대결 결과 → season2 자료(없으면 None). 시즌1 전장 이름·월 목록을 따른다."""
    results = s2g.load_results(Path(root) / "results" / "season2" / "duel", schedule_code, bd.sha256_file)
    s1_dates = {f["code"]: f["dates"] for f in game["battlefields"]}
    return s2g.build(game["battlefields"], results, COMBOS, assign_ranks, segment_of, season1_dates=s1_dates)


def season2_preview(game):
    """공개된 시즌1 게임 자료로 만든 시즌2 근사 자료(화면 확인용, 공식 결과 아님)."""
    s1_dates = {f["code"]: f["dates"] for f in game["battlefields"]}
    return s2g.build(game["battlefields"], s2g.approx_results(game), COMBOS, assign_ranks, segment_of,
                     season1_dates=s1_dates, approx=True)


def attach_season2(game, season):
    """시즌1 자료 뒤에 season2 항목을 붙인 새 dict(시즌1 항목 순서·값은 그대로)."""
    out = {k: v for k, v in game.items() if k != "season2"}
    if season is not None:
        out["season2"] = season
    return out


def render(game, *, original_payload=None):
    check_public(game)
    if "season2" in game:
        try:
            s2g.check_public(game["season2"], assign_ranks)
        except s2g.Season2GameError as e:
            raise GameBuildError(str(e))
        if set(game) != {"generated_utc", "approx", "battlefields", "season2"}:
            raise GameBuildError("게임 자료에 공개하지 않는 최상위 항목이 들어감")
    template = (Path(__file__).resolve().parent / "game_template.html").read_text(encoding="utf-8")
    if template.count(PLACEHOLDER) != 1:
        raise GameBuildError("템플릿 자리표시자가 정확히 한 번 있어야 함")
    try:
        payload = bd.embed_json(game)
    except ValueError as e:
        raise GameBuildError(f"내장 자료에 유한하지 않은 수치: {e}")

    if original_payload is not None and original_payload != payload:
        # 공개 범위와 수치 검사를 거친 원문만 쓰고 HTML 태그 해석을 막는다.
        if json.loads(original_payload) != game:
            raise GameBuildError("기존 rr-game 자료와 검증한 자료가 다름")
        if "<" in original_payload:
            raise GameBuildError("기존 rr-game 자료에 이스케이프하지 않은 < 문자가 있음")
        payload = original_payload

    def asset(m):
        p = ASSET_DIR / f"{m.group(1)}.png"
        if not p.exists():
            raise GameBuildError(f"그림 파일 없음: scripts/game_assets/{p.name}")
        return "data:image/png;base64," + base64.b64encode(p.read_bytes()).decode("ascii")
    html = ASSET_RE.sub(asset, template).replace(PLACEHOLDER, payload)
    m = bd.EXTERNAL_REF.search(html) or bd.URL_TEXT.search(html)
    if m:
        raise GameBuildError(f"외부 자원 참조가 들어감: {m.group(0)!r}")
    for w in bd.FORBIDDEN_WORDS[:2]:
        if w in html:
            raise GameBuildError(f"금지 표현 '{w}' 이 들어감")
    for w in EXCLUDED_HEROES:
        if w in html:
            raise GameBuildError(f"게임에서 뺀 용사 '{w}' 가 페이지에 남아 있음")
    return html


def main(argv=None, root=None):
    root = Path(root) if root else ROOT
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", default="docs/game.html", help="출력 파일(저장소 기준 상대 경로)")
    ap.add_argument("--approx-preview", metavar="FILE", help="근사 미리보기 파일 경로(docs/ 밖)")
    ap.add_argument("--reskin", metavar="FILE", help="기존 게임 페이지의 자료를 그대로 쓰고 화면만 다시 만든다(저장소 기준 상대 경로)")
    ap.add_argument("--keep-season2", action="store_true", help="--reskin 전용. 거치식까지 기존 내장 자료 그대로 유지")
    ap.add_argument("--season2-preview", metavar="FILE", help="시즌2 근사 미리보기 파일 경로(docs/ 밖). 공개된 docs/game.html 자료로 만든다")
    args = ap.parse_args(argv)
    if args.keep_season2 and not args.reskin:
        print("오류: --keep-season2 는 --reskin 과 함께 쓴다", file=sys.stderr)
        return 1
    if sum(bool(x) for x in (args.reskin, args.approx_preview, args.season2_preview)) > 1:
        print("오류: --reskin · --approx-preview · --season2-preview 는 함께 쓰지 않는다", file=sys.stderr)
        return 1
    if args.season2_preview:
        out = Path(args.season2_preview).resolve()
        if (root / "docs").resolve() in out.parents:
            print("오류: 근사 미리보기는 docs/ 안에 저장하지 않는다(공개 방지)", file=sys.stderr)
            return 1
        try:
            m = GAME_RE.search((root / "docs" / "game.html").read_text(encoding="utf-8"))
            if not m:
                raise GameBuildError("docs/game.html 에서 게임 자료(rr-game)를 찾지 못함")
            game = json.loads(m.group(1))
            game = attach_season2(game, season2_preview(game))
            html = render(game)
        except (GameBuildError, s2g.Season2GameError, s2g.s2.InputError, OSError, ValueError, KeyError) as e:
            print(f"오류: {e}", file=sys.stderr)
            return 1
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(html, encoding="utf-8")
        print(f"생성: {out} ({len(html):,} bytes)  ※ 시즌2 근사 미리보기(공식 결과 아님)")
        return 0
    if args.reskin:
        try:
            m = GAME_RE.search((root / args.reskin).read_bytes().decode("utf-8"))
            if not m:
                raise GameBuildError(f"{args.reskin} 에서 게임 자료(rr-game)를 찾지 못함")
            game = json.loads(m.group(1))
            if game.get("approx"):
                raise GameBuildError("근사 미리보기 자료로는 다시 입히지 않는다")
            if len(game.get("battlefields", [])) == 0 or any(sorted(f["combos"]) != sorted(COMBOS) for f in game["battlefields"]):
                raise GameBuildError("게임 자료의 조합 구성이 27개가 아님")
            if (game.get("season2") or {}).get("approx"):
                raise GameBuildError("시즌2 근사 미리보기 자료로는 다시 입히지 않는다")
            season = None if args.keep_season2 else season2_from_results(root, game)
            note = "시즌2 결과로 새로 만듦" if season else ("시즌2 자료 그대로" if "season2" in game else "시즌2 자료 없음")
            if season is not None:
                game = attach_season2(game, season)
            html = render(game, original_payload=m.group(1) if args.keep_season2 else None)
            if args.keep_season2 and (not (output := GAME_RE.search(html)) or output.group(1) != m.group(1)):
                raise GameBuildError("기존 rr-game 자료가 달라져 저장하지 않음")
        except (GameBuildError, s2g.Season2GameError, OSError, ValueError, KeyError) as e:
            print(f"오류: {e}", file=sys.stderr)
            return 1
        out = root / args.out
        out.write_text(html, encoding="utf-8")
        print(f"다시 입힘: {args.reskin} → {args.out} ({len(html):,} bytes, 시즌1 자료 그대로, {note})")
        return 0
    approx = bool(args.approx_preview)
    out = Path(args.approx_preview).resolve() if approx else (root / args.out)
    if approx and (root / "docs").resolve() in out.parents:
        print("오류: 근사 미리보기는 docs/ 안에 저장하지 않는다(공개 방지)", file=sys.stderr)
        return 1
    try:
        dash = read_dashboard_data(root / "docs" / "index.html")
        official = load_official(root / "results" / "duel")
        game = build_game(dash, official, approx=approx)
        if not approx:
            game = attach_season2(game, season2_from_results(root, game))
        html = render(game)
    except (GameBuildError, s2g.Season2GameError, bd.BuildError, OSError, ValueError, KeyError) as e:
        print(f"오류: {e}", file=sys.stderr)
        return 1
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html, encoding="utf-8")
    print(f"생성: {out if approx else args.out} ({len(html):,} bytes){'  ※ 근사 미리보기(공식 결과 아님)' if approx else ''}")
    for f in game["battlefields"]:
        n = sum(1 for c in COMBOS if c in official.get(f["code"], {}))
        has_pos = all("act" in c for c in f["combos"].values())
        print(f"  {f['title']:<12} 공식 {n}/27" + (f", 근사 {27 - n}" if approx else "") + f", 대략 포지션 {'있음' if has_pos else '없음'}")
    if "season2" in game:
        print(f"  시즌2(은퇴자) 전장 {len(game['season2']['battlefields'])}개 × 27조합")
    return 0


if __name__ == "__main__":
    sys.exit(main())
