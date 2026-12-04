# gha-schedule-audit 사용 안내

GitHub Actions의 예약 시간표를 실제 실행 이력과 대조합니다. 예정 시각에서
실행이 생성될 때까지 걸린 시간과, 생성 후 GitHub가 첫 실행 시작을 기록할 때까지
걸린 시간을 따로 보여줍니다. 수동 실행은 예약 실행 집계에서 제외합니다.

## 실행 방법

Python 3.10 이상이 필요합니다. 릴리스에서 `gha-schedule-audit.pyz`를 받은 뒤
별도의 설치 과정 없이 실행할 수 있습니다. GitHub에서 직접 조회하려면
GitHub CLI(`gh`)에 로그인되어 있어야 합니다. [릴리스 다운로드](https://github.com/erossx/gha-schedule-audit/releases/latest)

```sh
python3 gha-schedule-audit.pyz \
  --repo OWNER/REPO --workflow nightly.yml \
  --cron '17 * * * *' \
  --from 2026-12-04T00:00:00Z --to 2026-12-04T03:00:00Z
```

저장소 이름, 워크플로 파일명 또는 ID, 조회 기간 동안 유지된 UTC cron을
넣습니다. 시각에는 `Z` 또는 `+09:00`처럼 시간대 오프셋을 명시합니다.
`--from`은 포함되고 `--to`는 제외됩니다. 한 번에 최대 31일을 조회할 수
있습니다. `--grace-minutes`는 기본 5분, `--match-minutes`는 기본 60분입니다.

오프라인으로 확인하려면 `--repo`와 `--workflow` 대신 `--runs FILE`과
`--as-of 시각`을 지정합니다. JSON 파일에는 한 워크플로의 충분한 실행 이력을
담아야 합니다. `--json`을 추가하면 자동화에서 읽기 좋은 구조로 출력합니다.
[예제 실행 이력](examples/runs.json)

## 결과 읽기

| 상태 | 의미 |
| --- | --- |
| `on-time` | 유일하게 대응하는 예약 실행이 허용 시간 안에 생성됐습니다. |
| `late` | 유일하게 대응하는 예약 실행이 허용 시간 뒤에 생성됐습니다. |
| `ambiguous` | 여러 실행이나 여러 예정 시각이 서로 대응할 수 있습니다. |
| `pending` | 이력에서 아직 확인되지 않았고 관찰 시간이 남아 있습니다. |
| `no-run-in-window` | 관찰 시간이 끝났고 해당 시간 안에서 예약 실행이 확인되지 않았습니다. |

GitHub는 이력에서 원래 예정 시각을 직접 제공하지 않으므로, 설정한 관찰 시간을
기준으로 가능한 대응을 찾습니다. 이력이 삭제됐거나 보존 기간을 지났을 수 있습니다.
여러 cron이 함께 설정된 워크플로, 현지 시간대를 사용하는 cron, 누락 원인 분석은
지원 범위 밖입니다. [상세 안내](README.md)
