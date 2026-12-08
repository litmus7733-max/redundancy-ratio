#!/usr/bin/env python3
"""게임 「아홉 용사의 대결」(대결 모드) 페이지 docs/game.html 빌드 스크립트.

규칙(reports/2026-12-07_duel_mode_work_order.md):
  전장 소개 → 플레이어·컴퓨터가 용사 1명씩 선택(게임에 나오는 용사는 6명, 아래 GAME_HEROES) → 10년마다 주사위로 금리환경 결정(3번)
  → 마지막 달 순위가 높은 쪽이 승리.
  주사위 1·2 = 1%(L), 3·4 = 5%(M), 5·6 = 10%(H). 구간: ~2006-12 / 2007-01~2016-12 / 2017-01~끝.

입력
- 공식 대결 결과: results/duel/backtest_*/ (run.json, scenario.json, summary.csv, monthly_records.csv).
  scenario.json 의 rate_schedule 3구간에서 조합 이름(예: LHM)을 만든다. 전장마다 27개 조합이 모두 있어야 한다.
  월별 기록(monthly_records.csv)은 GitHub에 올리지 않으므로 작업 컴퓨터에서 실행해야 한다.
  SHA-256(run.json 기록)과 최종 순자산·최대낙폭(월별 기록 ↔ 순위표)을 대조하고, 다르면 멈춘다.
- 전장 이름·시대: docs/index.html 에 내장된 대시보드 자료(rr-data).

근사 미리보기(--approx-preview <파일>)
- 대결 결과가 아직 없을 때 화면 흐름만 확인하려고 쓴다. 대시보드에 공개된 고정 금리 결과(R1~R3)의
  월별 순자산 변화율을 구간마다 이어 붙인 가짜 경로다. 화면에 경고를 띄우며 docs/ 안에는 저장하지 않는다.

화면만 다시 입히기(--reskin <기존 game.html>)
- 이미 만든 게임 페이지에 들어 있는 자료(rr-game)를 그대로 꺼내 지금 템플릿·그림으로 다시 만든다.
  결과 자료는 한 글자도 바꾸지 않으므로 월별 기록이 없는 컴퓨터에서도 화면(그림·문구·연출)만 고칠 수 있다.
  결과 자체가 바뀌었을 때(새 실행·새 전장)는 쓰지 않고, 작업 컴퓨터에서 기본 빌드를 한다.

사용법: python3 scripts/build_game.py [--out docs/game.html]
        python3 scripts/build_game.py --approx-preview /tmp/game_preview.html
        python3 scripts/build_game.py --reskin docs/game.html
종료 코드: 0 = 성공, 1 = 입력 오류·검산 불일치·결과 부족
Python 표준 라이브러리만 쓴다.
"""
import argparse
import base64
import itertools
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_dashboard as bd  # noqa: E402  (결과 읽기·검산·안전 점검을 그대로 재사용)

ROOT = bd.ROOT
PLACEHOLDER = "__RR_GAME_JSON__"
# 그림 파일(scripts/game_assets/*.png)은 템플릿의 "__ASSET_<파일 이름>__" 자리에 data URI로 넣는다(외부 주소 없음).
ASSET_DIR = Path(__file__).resolve().parent / "game_assets"
ASSET_RE = re.compile(r"__ASSET_([A-Za-z0-9_]+)__")
DATA_RE = re.compile(r'<script type="application/json" id="rr-data">(.*?)</script>', re.S)
GAME_RE = re.compile(r'<script type="application/json" id="rr-game">(.*?)</script>', re.S)
HEROES = ["성실", "용기", "신중", "절제JS", "절제MDD", "인내JS", "인내MDD", "유연JS", "유연MDD"]
RATE_CODE = {0.01: "L", 0.05: "M", 0.10: "H"}
CODE_RATE = {v: k for k, v in RATE_CODE.items()}
SEG_FROM = [None, "2007-01", "2017-01"]          # 1구간 시작은 전장 시작 월
SEG_TO = ["2006-12", "2016-12", None]            # 3구간 끝은 마지막 월
COMBOS = ["".join(c) for c in itertools.product("LMH", repeat=3)]
# 게임에 나오는 용사 6명(공식 이름 → 화면 이름). 나머지 3명(인내JS·절제JS·유연MDD)은 게임에서 뺀다.
# 순위는 이 6명 안에서 기존 순위 규칙으로 다시 매긴다(두 용사 사이의 앞뒤는 9명 순위와 같다).
GAME_HEROES = {"성실": "성실", "용기": "용기", "신중": "신중", "인내MDD": "인내", "절제MDD": "절제", "유연JS": "유연"}


class GameBuildError(Exception):
    pass


def to_game(combo):
    """9명 결과를 게임 6명으로 줄이고 화면 이름으로 바꾼 뒤 6명 안에서 순위를 다시 매긴다."""
    rows = [{"hero": GAME_HEROES[r["hero"]], "status": r["status"], "final_nw": r["final_nw"], "bankrupt": r["bankrupt"]}
            for r in combo["ranking"] if r["hero"] in GAME_HEROES]
    return {"ranking": assign_ranks(rows), "nw": {GAME_HEROES[h]: v for h, v in combo["nw"].items() if h in GAME_HEROES}}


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
    found, picked = {}, {}
    for d in sorted(duel_dir.glob("backtest_*")):
        need = [d / "run.json", d / "scenario.json", d / "summary.csv"]
        if not d.is_dir() or not all(p.exists() for p in need):
            continue
        run = json.loads((d / "run.json").read_text(encoding="utf-8"))
        scen = json.loads((d / "scenario.json").read_text(encoding="utf-8"))
        asset = scen.get("asset") or run.get("asset")
        code = schedule_code(scen, d.name)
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
            raise GameBuildError(f"{d.name}: 9명 참가자 구성이 다름")
        nw = {bd.DISPLAY_NAME.get(k, k): [None if v is None else int(round(v)) for v in s["nw"]] for k, s in series.items()}
        key = (asset, code)
        if key in picked and picked[key] > (run.get("run_id") or ""):
            continue                                   # 같은 조합을 다시 돌린 경우 가장 최근 실행을 쓴다
        picked[key] = run.get("run_id") or ""
        found.setdefault(asset, {})[code] = {"dates": dates, "ranking": rows, "nw": nw}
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


def render(game):
    template = (Path(__file__).resolve().parent / "game_template.html").read_text(encoding="utf-8")
    if template.count(PLACEHOLDER) != 1:
        raise GameBuildError("템플릿 자리표시자가 정확히 한 번 있어야 함")
    try:
        html = template.replace(PLACEHOLDER, bd.embed_json(game))
    except ValueError as e:
        raise GameBuildError(f"내장 자료에 유한하지 않은 수치: {e}")

    def asset(m):
        p = ASSET_DIR / f"{m.group(1)}.png"
        if not p.exists():
            raise GameBuildError(f"그림 파일 없음: scripts/game_assets/{p.name}")
        return "data:image/png;base64," + base64.b64encode(p.read_bytes()).decode("ascii")
    html = ASSET_RE.sub(asset, html)
    m = bd.EXTERNAL_REF.search(html) or bd.URL_TEXT.search(html)
    if m:
        raise GameBuildError(f"외부 자원 참조가 들어감: {m.group(0)!r}")
    for w in bd.FORBIDDEN_WORDS[:2]:
        if w in html:
            raise GameBuildError(f"금지 표현 '{w}' 이 들어감")
    return html


def main(argv=None, root=None):
    root = Path(root) if root else ROOT
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", default="docs/game.html", help="출력 파일(저장소 기준 상대 경로)")
    ap.add_argument("--approx-preview", metavar="FILE", help="근사 미리보기 파일 경로(docs/ 밖)")
    ap.add_argument("--reskin", metavar="FILE", help="기존 게임 페이지의 자료를 그대로 쓰고 화면만 다시 만든다(저장소 기준 상대 경로)")
    args = ap.parse_args(argv)
    if args.reskin:
        if args.approx_preview:
            print("오류: --reskin 과 --approx-preview 는 함께 쓰지 않는다", file=sys.stderr)
            return 1
        try:
            m = GAME_RE.search((root / args.reskin).read_text(encoding="utf-8"))
            if not m:
                raise GameBuildError(f"{args.reskin} 에서 게임 자료(rr-game)를 찾지 못함")
            game = json.loads(m.group(1))
            if game.get("approx"):
                raise GameBuildError("근사 미리보기 자료로는 다시 입히지 않는다")
            if len(game.get("battlefields", [])) == 0 or any(sorted(f["combos"]) != sorted(COMBOS) for f in game["battlefields"]):
                raise GameBuildError("게임 자료의 조합 구성이 27개가 아님")
            html = render(game)
        except (GameBuildError, OSError, ValueError, KeyError) as e:
            print(f"오류: {e}", file=sys.stderr)
            return 1
        out = root / args.out
        out.write_text(html, encoding="utf-8")
        print(f"다시 입힘: {args.reskin} → {args.out} ({len(html):,} bytes, 자료 그대로)")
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
        html = render(game)
    except (GameBuildError, bd.BuildError, OSError, ValueError, KeyError) as e:
        print(f"오류: {e}", file=sys.stderr)
        return 1
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html, encoding="utf-8")
    print(f"생성: {out if approx else args.out} ({len(html):,} bytes){'  ※ 근사 미리보기(공식 결과 아님)' if approx else ''}")
    for f in game["battlefields"]:
        n = sum(1 for c in COMBOS if c in official.get(f["code"], {}))
        print(f"  {f['title']:<12} 공식 {n}/27" + (f", 근사 {27 - n}" if approx else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
