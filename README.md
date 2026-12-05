# Redundancy Ratio (RR) — 여분비율

S&P 500 총수익 지수(미국) 등 확정된 8개 전장(미국·니케이225·항셍·코스닥·금·석유·나스닥100·아마존)에서 **여분비율(RR = 100% − 주식 비중)** 규칙을 쓰는 참가자 9명(성실·용기·신중·절제JS·절제MDD·인내JS·인내MDD·유연JS·유연MDD, 규칙 v1.4)을
1997-01부터 비교하는 백테스트 프로젝트다. 비공개 저장소다.

| 항목 | 값 |
|---|---|
| 영문명 | Redundancy Ratio |
| 약어 | RR |
| 한글명 | 여분비율 |
| GitHub 저장소 | `litmus7733-max/redundancy-ratio` (비공개) |
| 우분투 작업 폴더 | `~/redundancy-ratio` |

- 예: RR 30% → 주식 70%, 현금 30% / RR −30% → 주식 130%(순자산의 30% 차입).
- **YR(Yeobun Ratio)은 별도 지표다.** PM의 개인 투자 결산에서 쓰며 이 프로젝트에서는 쓰지 않는다.
- 예전 이름은 `yeobun-ratio`였다(2026-11-28 변경). 계산식과 투자 규칙은 바뀌지 않았다.

규칙, 폴더 구조, 데이터 정의, 실행 방법은 [CLAUDE.md](CLAUDE.md)와 [AGENTS.md](AGENTS.md)에 있다(두 파일 내용은 같다).
데이터 파일(`data/raw`, `data/processed`, `data/local`)은 라이선스 때문에 업로드하지 않는다.
