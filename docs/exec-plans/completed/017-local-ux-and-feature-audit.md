# ExecPlan 017 — EasyResearch 로컬 전체 기능과 사용성 점검

## 목표와 범위

현재 체크아웃의 일반 서재, 읽기와 근거, 프로젝트, 기존 연구 도우미, 관리 연구 주기, 승인과 전송, 실험·개선·원고, 백업·복원을 검증한다. 처음 들어온 사용자, 진행 중인 사용자가 돌아온 경우, 실패했을 때의 복구를 각각 따라간다. 데스크톱과 좁은 화면, 키보드, 오류 피드백을 포함한다. 로컬·공개·합성 시험 자료만 쓴다. 사용자 서재, 기존 백업, 별도 프로토타입 및 실제 Claude 호출은 범위 밖이다.

## 수용 기준

- A1 각 기능군의 대표 정상 경로와 데이터 경계를 표로 기록한다. 실제 브라우저, 실제 로컬 실행, 자동 테스트, 모의 외부 응답, 미검증을 구분한다.
- A2 화면 확인에 사용한 브라우저·폭·입력 방식, 문제의 재현 단계, 사용자 영향, 수정 여부와 재확인 증거를 남긴다. 동작을 막거나 저장·승인 상태를 오해하게 만드는 재현 문제를 우선 해결한다.
- A3 시드와 실행 조건이 맞는 CPU 기록에서 생성한 보고와 원고의 수치를 대조한다. 중단·재개, 승인, 실패 복구, 평가 적용, 백업·별도 복원을 기존 방식으로 확인한다. 브라우저에서 테스트하지 않은 경우 API나 DOM 시험임을 구분한다.
- A4 수정 파일의 집중 회귀와 브랜치 통합 회귀를 실행하고, 외부 제공자 의존 항목의 미검증 근거를 설명한다. 다음 Claude Code Pro Transformer 실증은 순서와 성공 조건을 포함한 TODO로 기록한다.

## 작업 그래프와 검증

- Sol은 임시 서재와 브라우저 동선, 계획·다음 TODO, 증거 통합과 게이트를 담당한다.
- Luna 작업자 한 명은 관리 연구 화면의 재현 문제를 정리하고 담당 모듈을 수정한다. 다른 Luna는 서재·읽기·프로젝트·백업 화면을 점검한다. 별도 검증 작업자는 수용 기준에서 독립 회귀를 설계하고, 최종 통합 상태를 확인한다.
- 브라우저의 대표 경로와 오류 상태를 확인하고, 변경된 모듈에 집중 회귀를 연결한다. 통합 API, CLI 없는 Claude 구성·MCP, 웹과 개발 구조 검사로 기존 동작을 보호한다.

## 진행

- [x] 현재 브랜치와 작업 범위 확인
- [x] 임시 서재와 브라우저 동선 확인
- [x] 문제 수정 및 좁은 화면·키보드·복구 재검증
- [x] 로컬 통합 회귀와 최종 기록

## 결정 로그

- 저장된 테스트 데이터보다 실제 샌드박스 동선을 우선하되, 휴지통 영구 삭제와 외부 전송 권한은 합성 자료 API·자동 시험으로 확인한다. 실제 계정 인증과 비공개 자료는 사용하지 않는다.
- 학술 검증과 재현 주기의 구분, 승인 정책, 기존 백업 포맷을 유지한다. 사용성 수정은 재현 가능한 문제에 한정한다.

## 검증 증거

- [기능별 판정, 재현 단계와 UX 영향](../../research/local-ux-audit-2026-11-30.md). Chromium 1440×960·390×844, 키보드 Enter·Escape, 합성 서재와 2쪽 PDF를 사용했다. 잠금·중단/재개와 CPU 2회는 화면을 직접 조작했다. 서버 보고 제출은 Claude 호출 대신 같은 로컬 API로 합성 산출물을 보냈다.
- 동일 CPU 계획의 실행 `8b55b0a5-7792-41c9-9031-973a1fb9d61c` 및 `1fe2f5c2-d00b-452c-aa07-83af93675929`에서 평균 RMSE `1.5897934007793626`이 원장·보고·Markdown에 그대로 표기됐다. 백업을 별도 복원해 원본과 격리된 v8 서버에서 PDF, 근거, 두 실행과 원고를 다시 확인했다.
- `EASYRESEARCH_M5_DOCKER_TEST_IMAGE=<로컬 불변 이미지>`와 `DOCKER_CONTEXT=desktop-linux`로 `python -B -m unittest discover -s services/api/tests -p test_research_m5_docker.py -k opt_in_real_cpu -v` 종료 0, 실제 시험 1개 통과. 실행 `da1e2faf-c58c-414a-9014-1029f929fe24`의 원장·보고 RMSE `22.803508501983` 일치. GPU 장치가 노출되지 않았고 루프백 조건을 통과했다.
- `python -B -m unittest discover -s services/api/tests -p test_ocr_integration.py -k real_ -v` 종료 0. 실제 합성 한국어 OCR 통과, 영어 언어 팩이 없는 시험만 건너뛰었다.
- `services/mcp/.venv/Scripts/python.exe -B scripts/check_claude_mcp.py --api-python python` 종료 0. 프로토콜 2025-11-25, 12개 읽기·24개 상태 변경 도구, 실제 승인·단회 반환·초안 영수증 확인. 초기 점검은 목록에 새 검증 미리보기 도구를 반영하지 못해 실패했고 기대 목록·상태 분류를 보완했다.
- `python -B scripts/check_research_mini_eval.py --output <임시 파일>` 종료 0. 공개 PDF와 CSV 3건을 가져와 각 원문과 CPU 독립 계산을 확인했다. `--claude` 없이 실행했다. 공개 제공자 실제 앱 API 검사에서 OpenAlex 10건, arXiv 10건, Crossref 1건의 HTTP 200을 확인했다.
- `python -B -m unittest discover -s tests` 77개, `node --test tests/test_research_web.cjs` 3개 통과. `node scripts/tests/research_ux_regressions.cjs`, `deep_link_ui.cjs`, `library_reader_ui.cjs`, `experiment_card_ui.cjs`, `ocr_language_ui.cjs`, 개발 구조 검사 및 `git -c core.safecrlf=false diff --check` 종료 0. `ocr_language_ui.cjs`는 페이지 상태를 읽는 분기에 PDF 조건이 추가되자 코드 조각의 범위를 잘못 추출하던 시험기를 교정한 뒤 실행했다.
- 최종 통합 상태에서 `python -B -m unittest discover -s services/api/tests` 종료 0, 446개 중 444개 통과·2개 조건부 건너뜀. 하나는 별도 실행에서 통과한 실제 Docker 시험이고, 하나는 호스트에 없는 영어 Windows OCR 언어 팩을 요구한다.

## 차단 및 결과

- 실제 Claude 구독 호출은 사용자 요청으로 제외했다. [Transformer 후속 TODO](../../implementation-status.md#다음-claude-code-pro-실증--소형-transformer-길이-일반화)에 주제·CPU 예산 입력, 이론, 실험 실패를 반영한 다음 설계, 가려 둔 최종 평가와 개입 기록을 적었다.
- 실제 로컬 Ollama A/B에서 `llama3-ko:latest` CPU 첫 요청이 90초 후 중단됐다. 해당 개선안에 승인 해시가 생성되지 않았다. 품질 점수는 확인하지 못했으며 기능 회귀의 모의 평가·승격 결과와 별도로 판단한다.
- **감사 완료(PASS).** A1–A4의 확인 범위를 기록했고, 재현된 사용성 결함 9개와 MCP 점검 도구의 불일치를 수정했다. 브라우저 폭과 키보드, 실제 CPU/WSL2, stdio와 백업 호환성에서 증거를 확인했다. 로컬 모델 시간 제한, 명시 링크가 없는 화면의 재접속 위치, 원고의 탭 종료 시 임시 저장 범위 및 환경별 미검증 항목은 상세 기록에 남겼다.
