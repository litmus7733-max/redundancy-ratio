#!/usr/bin/env python3
"""공식 R1 시나리오(참가자 규칙 v1.7, 11명)를 바탕으로 대결 시나리오를 생성한다."""

import itertools
import json

import backtest


BATTLEFIELDS = {"us": "미국", "nk225": "니케이225", "amzn": "아마존", "hsi": "항셍", "kospi": "코스피", "gold": "황금"}
RATES = {"L": 0.01, "M": 0.05, "H": 0.10}
SP500_TIMING = {
    "same_session": "리밸런싱일 당일 또는 그 이전 마지막 NYSE 종가(same_session)",
    "prior_nyse_close": "리밸런싱일 이전 마지막 NYSE 종가(prior_nyse_close)",
}


def main():
    scenarios_dir = backtest.ROOT / "scenarios"
    generated = {}
    for bf, name in BATTLEFIELDS.items():
        base = backtest.load_scenario(scenarios_dir / f"{bf}_r1.json")
        # 엔진에서 전장별 허용 방식을 검증한 R1 참가자 규칙을 그대로 물려받는다.
        timing = SP500_TIMING[backtest.ASSETS[base["asset"]]["sp500_alignment"]]
        periods = ((base["start_month"], "2006-12"), ("2007-01", "2016-12"), ("2017-01", None))
        for codes in itertools.product(RATES, repeat=3):
            combo = "".join(codes)
            scenario_id = f"duel_{bf}_{combo}"
            schedule = []
            labels = []
            for (start, end), code in zip(periods, codes):
                rate = RATES[code]
                schedule.append({"from": start, "to": end, "borrow_rate": rate, "cash_rate": rate})
                labels.append(f"{start}~{end or '마지막 월'} 연 {rate:.0%}")
            scenario = dict(
                base,
                scenario_id=scenario_id,
                description=(
                    f"{name} 전장 대결 조합 {combo}. 차입·저축 공통 금리 3구간은 {', '.join(labels)}이다. "
                    f"참가자 규칙 {base['participant_rules_version']}({len(base['participants'])}명). "
                    f"기다려전문가는 {timing}로 만든 S&P 500 TR 낙폭을 사용한다. "
                    "눈치가백단은 미국 정크 스프레드가 3% 이하일 때 목표 RR −50%, 9% 이상일 때 +30%를 "
                    "적용하고 사이는 직선 보간한다. 매수·매도 모두 허용한다."
                ),
                borrow_rate=None,
                cash_rate=None,
                rate_schedule=schedule,
            )
            backtest.validate_scenario(scenario)
            generated[scenario_id] = scenario

    output_dir = scenarios_dir / "duel"
    output_dir.mkdir(exist_ok=True)
    for scenario_id, scenario in generated.items():
        data = json.dumps(scenario, ensure_ascii=False, indent=1) + "\n"
        (output_dir / f"{scenario_id}.json").write_text(data, encoding="utf-8")
    print(f"대결 시나리오 {len(generated)}개 생성 완료 ({output_dir.relative_to(backtest.ROOT)})")


if __name__ == "__main__":
    main()
