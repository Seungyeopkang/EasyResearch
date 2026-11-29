# ExecPlan 011 — 연구 복구와 원고 초안

## 목표와 범위

- 대규모 후속 작업. 관리 주기의 사람 검토 복구·종료, Claude Code 실행과 승인 인계, 승인 및 실험 화면의 복구를 연결한다.
- 저장된 관리 주기의 보고서·검증된 인용·서버 실험 결과에서 편집 가능한 Markdown 원고 초안을 만든다. Claude에는 기존 승인 경계로만 근거를 전달한다. 로컬 GPU 실행, 원고 제출, 비공개 자료의 자동 전송, 새 DB 스키마는 범위 밖이다.

## 수용 기준

- R1 `POST /api/research-cycles/{id}/workflow/review`의 정확한 리비전과 작업 ID, `decision` (`replan` 또는 `cancel`), 비어 있지 않은 `note`만으로 사람 검토를 결정한다. `replan`은 `planning/ready`로 가고 이전 실패·반려 서명·예산과 정책을 보존한다. 이전 후보를 다음 단계로 넘기지 않고 새 검색부터 검증한다. `cancel`은 종결한다. 정확한 재전송은 멱등이며 다른 상태·오래된 리비전은 거절한다. 거부·중단·복원의 기존 경로는 유지한다.
- R2 앱에서 사람 검토의 이유, 새 계획·종료의 효과와 입력을 보여 주고 같은 요청을 안전하게 재시도한다. 승인 제안에 읽을 수 있는 단계별 요약과 원문을 표시한다. 승인 결과에 다음 Claude 동작을 적고, 만료·실패를 다시 확인할 수 있다. 조회가 실패하거나 잠금 사양이 없어도 실험 기록 새로고침에 접근할 수 있다.
- R3 저장소 루트의 단일 명령으로 앱 연결·서재 범위·세션 토큰을 준비하고 Claude 연구 총괄을 시작할 수 있다. 프로세스 환경으로만 토큰을 전달한다. 자동 전송·자동 승인은 없다. 작업자 브리프에 역할·범위·중단 조건·근거 ID와 완료 영수증을 명시한다. 실제 원격 모델을 호출하지 않는 구성·인계 테스트를 실행한다.
- R4 보고서가 저장된 관리 주기에서 Markdown 초안을 열고 편집·내려받을 수 있다. 초안의 페이지 근거와 실제 완료한 실험의 RMSE를 식별한다. 실패·중단·미실행의 상태와 빈 단락을 표시한다. 새로운 결과나 인용 정보를 추측하지 않는다. 직접 관련된 1차 학술 출처의 설계와 벤치마크 한계를 기록한다.

## 작업 그래프와 검증

- Luna 구현자는 R1 API에 집중한다. 별도 Luna는 R2 웹 흐름을 구현한다. 검증 Luna는 R1 독립 테스트와 통합 검토를 맡는다. Sol은 R3 시작·오케스트레이션, R4 원고·문헌 조사와 통합 게이트를 맡는다.
- API 임시 보관함, 브라우저 또는 DOM 동작 재현, 시작 명령의 모의 Claude, 원고 근거 무결성, Claude 설정·훅, 전체 API와 MCP 회귀를 검증한다.

## 진행, 결정과 결과

- [x] 이전 검증 기록을 확인하고 복구·온보딩·원고의 작업 경계를 정했다.
- [x] API·웹 구현과 독립 검토를 마쳤다. 새 계획에 이전 미사용 검색 승인이 섞이는 경우까지 차단했다. 리뷰에서 발견한 미실행 상태, 시드 평균 수치, 서지 메타데이터의 Markdown 표시를 수정했다.
- [x] 통합 검증과 최종 판정.

## 검증 증거

아래 명령은 EasyResearch 저장소 루트에서 실행했다. 연구 자료와 Chrome 프로필은 임시 위치에 생성했다.

| 명령 또는 확인 | 결과와 수용 기준 |
| --- | --- |
| `python -B -m unittest discover -s services/api/tests -p test_research_m3_workflow.py` | 종료 0. 20건 통과. 사용자 결정의 정확한 재전송, 오래된 리비전·검색 증빙 거부, 취소 후 종결, 재시작, 이전 체크포인트 및 예산 보존. R1. |
| `python -B -m unittest discover -s services/api/tests -p test_research_manuscript.py -v` | 종료 0. 3건 통과. 사용자 입력 지표 배제, 원장 평균 RMSE·시드 수, 물리 페이지, 비정상 서지 필드, 실패·미실행, 재시작. R4. |
| `node --test tests/test_research_web.cjs` 및 Chrome 헤드리스 `node -` 통합 확인 | 모두 종료 0. Node 3건 통과. 실제 Chrome DOM에서 검토 클릭과 같은 요청 ID 재시도, 최초 조회 복구, 제안 요약, 원고 포커스 및 편집한 Markdown 내보내기 확인. 네트워크 대신 합성 앱 응답 사용. R2, R4. |
| `python -B -m unittest discover -s tests` | 종료 0. 75건 통과. 시작 명령, 서재 경계, 토큰 미출력, MCP 및 Claude 보호 규칙. R3. |
| `services/mcp/.venv/Scripts/python.exe -B scripts/check_claude_mcp.py --api-python (Get-Command python).Source` | 종료 0. 실제 stdio MCP에서 로컬 승인 링크가 정확한 요청을 열고 기존 전송의 1회 승인이 유지됨을 확인. R3. |
| `python -B -m unittest discover -s services/api/tests -v` | 종료 0. 439건 통과. 영어 Windows OCR과 선택형 실제 Docker 2건 건너뜀. 백업·복원 및 CPU 실험 회귀 포함. |
| `claude plugin validate .claude/skills`, `claude plugin validate .claude/agents`, `node --check`와 `git diff --check` | 종료 0. 등록·구문·변경 검증. R2–R4. |

## 결과와 남은 검증

**Sol 판정은 PASS다.** 사용자 검토 결정은 앱에 남고 원래 검증 기준은 유지된다. 시작 명령과 MCP 링크는 수동 복사 단계를 줄인다. 원고는 편집·내려받을 수 있으며 수치와 인용의 근거를 다시 확인할 수 있다. 원고 작성 기능의 참고 근거와 평가 범위는 별도로 남겼다. [논문 작성 참고 문헌](../../research/manuscript-automation-references-2026-11-28.md)

실제 Claude 구독 모델의 연구 세션 및 원고 내용의 학술 품질 비교는 ExecPlan 006의 실사용 검증으로 남는다. 로컬 GPU 모델은 실행하지 않았다.
