# 프로젝트 이름 변경 결과

- 작업일 2026-11-28
- PM 지시: 프로젝트 이름을 아래와 같이 바꾼다. RR의 계산식과 기존 투자 규칙은 바꾸지 않는다.

| 항목 | 예전 | 새 이름 |
|---|---|---|
| 영문명 | (없음) | Redundancy Ratio |
| 약어 | RR | RR (그대로) |
| 한글명 | 여분 비율 | 여분비율 |
| GitHub 저장소 | `litmus7733-max/yeobun-ratio` | `litmus7733-max/redundancy-ratio` (비공개 유지) |
| 우분투 작업 폴더 | `~/yeobun-ratio` (`/root/yeobun-ratio`) | `~/redundancy-ratio` (`/root/redundancy-ratio`) |

- **YR(Yeobun Ratio)** 은 PM의 개인 투자 결산에서 쓰는 별도 지표다. 이 프로젝트에서는 쓰지 않는다. 이 내용을 설명서와 README에 적었다.

## 바꾼 것

| 대상 | 내용 |
|---|---|
| [README.md](../README.md) | 제목만 있던 파일을 프로젝트 소개로 바꿨다. 이름표, RR 정의, YR 구분, 예전 이름을 적었다. |
| [CLAUDE.md](../CLAUDE.md) · [AGENTS.md](../AGENTS.md) | 제목을 바꾸고, 1장에 "이름" 항목과 "YR과 다른 지표" 항목을 추가했다. 두 파일 내용은 같다. 이 밖의 규칙은 바꾸지 않았다. |
| [갱신 스크립트](../scripts/update_data.py) | 맨 위 설명 문구의 이름만 바꿨다. 계산 코드는 바꾸지 않았다. |
| [시험 코드](../tests/test_update_data.py) | 임시 복사본 폴더 이름 앞부분을 `yeobun_test_`에서 `rr_test_`로 바꿨다. |
| GitHub | 저장소 이름을 `redundancy-ratio`로 바꿨다. 가시성은 `PRIVATE` 그대로다. 옛 주소는 GitHub이 새 저장소로 연결한다. |
| 로컬 Git 연결 | `origin`을 `https://github.com/litmus7733-max/redundancy-ratio.git`으로 바꿨다. |
| 작업 폴더 | `/root/yeobun-ratio`를 `/root/redundancy-ratio`로 옮겼다(복사가 아니라 이동이라 데이터·Git 이력이 그대로다). 옛 경로에는 새 폴더를 가리키는 바로가기(심볼릭 링크)만 남겼다. 지워도 된다. |
| Claude 메모 | 새 폴더용 위치(`~/.claude/projects/-root-redundancy-ratio/memory/`)에 기존 메모를 복사했다. 원래 메모도 남아 있다. |

## 바꾸지 않은 것

- RR 계산식, 참가자 5명의 규칙, PM 확정 사항, 데이터 정의.
- 데이터(`data/raw`, `data/processed`, `data/local`), 매니페스트, 갱신 로그, 결과(`results/`). 이 파일들에는 폴더 경로나 저장소 이름이 들어 있지 않음을 확인했다.
- 기존 보고서. 기록이므로 옛 이름과 옛 주소를 그대로 둔다(옛 주소도 연결된다).
- Git 이력. 기존 커밋은 그대로이고 새 커밋 하나만 추가했다. 이력 재작성 후의 복사본이므로(`origin/main`과 로컬 `main`이 `d0b2106`으로 같음을 push 전에 확인) push해도 옛 값이 다시 올라가지 않는다.
- 이력 재작성 전 백업(`/root/backups/yeobun-ratio_before_history_rewrite_20261128T073604Z/`). 이름은 그대로 두었다. [재작성 보고서](2026-11-28_git_history_rewrite.md)가 이 경로를 가리킨다.
- 커밋하지 않은 2차 리뷰 수정 작업(스크립트·시험·설명서의 다른 부분, 보고서 3건). 이번 커밋에는 이름 변경 부분만 넣었고, 나머지는 커밋하지 않은 상태로 새 폴더에 그대로 있다.

## 확인 결과 (새 폴더 `/root/redundancy-ratio`에서 실행)

| 확인 | 결과 |
|---|---|
| `gh repo view litmus7733-max/redundancy-ratio` | 이름 `redundancy-ratio`, `PRIVATE`, 기본 브랜치 `main` |
| `gh repo view litmus7733-max/yeobun-ratio` (옛 주소) | 새 저장소 `redundancy-ratio`로 연결됨 |
| `git ls-remote origin` | 연결 성공, 원격 `main` = `d0b2106`(push 전) |
| `git fsck` | 오류 없음 |
| `python3 -B scripts/update_data.py --verify` | 확정 실행 2건 이상 없음(종료 코드 0) |
| `python3 -B scripts/update_data.py --rebuild all` | `20261128T031147Z`, `20261128T050030Z` 모두 5개 파일 재생성본·저장본 일치(종료 코드 0) |
| `python3 -B -m unittest discover -s tests` | 47개 시험 모두 통과(101초) |

갱신 스크립트 설명 문구가 바뀌어 스크립트 SHA-256도 바뀐다. 매니페스트의 `script_sha256`은 실행 당시 기록일 뿐이고 점검·재현 비교에는 쓰지 않는다. 그래서 위 재현 확인이 통과했다.

## PM이 알아 둘 것

- 앞으로 작업은 `~/redundancy-ratio` 폴더에서 시작한다. Claude Code를 새 폴더에서 처음 열면 "이 폴더를 믿겠냐"는 확인 창이 한 번 나올 수 있다. "예"를 누르면 된다.
- 다른 컴퓨터나 Codex에 예전 복사본이 있으면 연결 주소를 새 주소로 바꾼다. 옛 주소도 당분간 연결되지만 GitHub이 영구 보장하지는 않는다.
