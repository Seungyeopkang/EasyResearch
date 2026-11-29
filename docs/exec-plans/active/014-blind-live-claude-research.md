# ExecPlan 014 — 공개 연구 종단 실행 검증

같은 공개 사례를 기술 재현 경로에서 완료한 후속 실측은 [ExecPlan 015](../completed/015-reproduction-track.md)에 보관했다. 이 문서는 당시 학술 경로의 차단을 기록한다.

## 목표와 범위

실제 Claude Code Pro에서 프로젝트 기본 리드로 `/research`부터 `/paper-draft`까지 한 공개 연구 주기를 실행한다. Claude에 공개 연구 질문만 먼저 건넨다. 검색 결과, 문헌 목록, 인용문, 실험 결과, 채점표는 주입하지 않는다. 임시 보관함에서 공개 자료와 CPU 기준선만 사용한다.

## 수용 기준

- L1 기본 리드와 작업자의 실제 모델, 프로젝트 MCP 연결과 실제 외부 검색 증빙을 기록한다.
- L2 모델 검색으로 고른 공개 원문을 대조하고 확인된 PDF 물리 페이지와 출처를 남긴다. 운영자의 다운로드·가져오기·승인은 공개 근거로 한정해 기록한다.
- L3 같은 관리 주기가 정상 검증을 거쳐 잠금 CPU 계획을 얻는다. 두 별도 실행 ID의 결과를 기록한다. 실패 및 재계획은 해당 판정 그대로 보존한다.
- L4 같은 주기의 보고서와 `/paper-draft` 결과를 원문과 원장에 맞춰 채점한다. 실행되지 않은 항목에는 점수를 부여하지 않는다. 독립 검토로 막힌 지점과 관찰된 모델 경로를 대조한다.

## 작업 그래프와 검증

- Sol은 임시 API, 구독 세션, 공개 승인과 최종 채점을 관리한다. 별도 Luna는 승인·문헌·검증 경계와 실측 결과를 검토한다.
- 검색은 MCP 공개 요청·증빙을, 원문은 PDF 해시와 물리 페이지를, 수치는 저장된 영수증을 본다. 재현성은 같은 잠금 조건의 별도 실행과 독립 RMSE 계산으로 본다. 구독 접속, 단계 변경, 명령과 결과를 기록한다.

## 진행

- [x] 평가 범위와 수용 기준을 정했다.
- [x] 공개 주제의 실제 구독 주기를 차단 지점까지 실행했다. 같은 주기에 `/paper-draft`도 호출했다.
- [x] 부분 채점과 독립 검토를 기록했다.
- [ ] 같은 관리 주기에서 잠금 CPU 실행과 결과 원고를 완료한다. 현재 검증 규칙에서 차단됨.

## 결정

- 공개 정보 전송은 임시 보관함의 정확한 미리보기와 승인 해시를 사용한다. 운영자가 검증 판정을 만들거나 채점표를 모델에 전달하지 않는다.

## 검증 증거와 결과

- Claude Code `2.1.319`, `claude auth status`의 `loggedIn=true`, `authMethod=claude.ai`, `apiProvider=firstParty`, `subscriptionType=pro`를 확인했다. 빈 임시 보관함과 프로젝트 설정 사본에서 `claude -p --verbose --input-format stream-json --output-format stream-json --setting-sources project --no-session-persistence --strict-mcp-config --mcp-config .mcp.json --agent research-lead --permission-mode dontAsk`를 프로젝트 연구 도구 허용 목록과 실행했다. `--model` 옵션을 생략했다. 초기 스트림에서 `claude-opus-5-5`와 `easyresearch` MCP `connected`를 관찰했다.
- 공개 연구 질문은 R의 Anscombe y1에서 훈련 평균의 홀드아웃 RMSE를 재현 가능한 기술적 기준선으로 평가하는 것이었다. 실제 주기는 `3423614b-fc79-4d58-ac63-3318f7cf7bfa`다. 공개 OpenAlex 미리보기 3개를 해시로 결정하고 같은 세션에서 Claude가 승인 건을 조회했다. 세 검색 각 10행, 서버 원장 기준 중복 제거 27개 논문, r3 정밀 읽기 진입. 문헌 작업자의 실제 모델은 `claude-haiku-5-5`였고, 작업자가 셋째 검색의 행 수를 8로 셌다. 리드는 10행인 점을 바로잡았으나 전체를 ‘약 25건’으로 보고했다. 독립 검토에는 서버의 정확한 27개를 사용한다.
- Claude가 검색·선별 후 요청한 Revell 등(2018)과 Anscombe(1973)만 임시 보관함에 가져왔다. Revell은 저자 호스팅 원문 PDF SHA-256 `d290a7daeb9bbed59f958bb1ebdf5b71c6b7638fac4dcd039a4b44f6576c7140`, Anscombe는 공개 원문 PDF SHA-256 `9a25fa4bff9a6baa17d3089b642043fee8eaac28df1ff3db4fced60ee4c24211`이다. 첫 Anscombe 물리 1–2쪽 추출은 보관소 표지와 꼬리글만 보여 전송을 거절했다. Claude가 물리 3–4쪽 미리보기를 다시 만들었고 해당 텍스트의 원본 스냅샷을 확인한 뒤 허용했다. Revell 물리 1쪽, 인쇄 2145쪽은 인용 대조에서 `normalized`, 인접 페이지 대체 없음. `modelUsage`에서 Opus·Sonnet·Haiku 사용과 분석·인용 작업자 호출을 관찰했다. [Revell 등 원문](https://faculty.umb.edu/liam.revell/pdfs/Revell_etal_2018b.MEE.pdf) · [Anscombe 원문](https://garstats.files.wordpress.com/2016/08/anscombe-as-1973.pdf)
- r4에서 `R1`, `A1`–`A4` 인용 5건을 저장했다. 원 논문의 네 생성 데이터셋과 각 11쌍, 공통 회귀 출력, 전체 반응값 평균 7.5, 그리고 첫 번째 산점도가 전형적인 회귀 그림에 가깝다는 문맥을 독립 리뷰에서 확인했다. A4의 발췌는 그림의 인상에 대한 진술이며 선형 적합에 대한 강한 주장이나 CPU RMSE를 지지하지 않는다. 5건 모두 원문 물리 쪽이 맞았고 네 건은 공백 정규화, `A3`은 정확 일치였다. 발췌 의미는 좁힌 주장 기준으로 판단했다.
- Claude 작업자가 제안한 별도 OpenAlex 반증 쿼리 `small sample holdout error variance`의 정확한 공개 미리보기를 승인했고, 실제 응답 10건을 받았다. `claude-sonnet-5-5` 가설 작업자는 초안에서 고정 시드별 RMSE 한도 3.0을 사전 제안했다. 초안에는 동일 평균으로 y1을 식별하려는 약한 점과 앱의 분할 비율이 명시되지 않은 점이 남아 있었다. r5에서 저장된 초안을 `verifier`에 전달했다.
- 첫 실제 Opus 검증자가 C3 보완을 권고했다. 임계값을 뒷받침할 제곱합 구절이 승인 인용에 없었고, C7의 평균·제곱합 일치로는 네 데이터셋을 구분할 수 없었다. 시드와 분할 및 결정적 재실행의 정의도 사전에 필요했다. 리드가 실제 `revise`를 제출해 r6 정밀 읽기로 돌아갔다.
- 단계가 돌아온 뒤 모델이 요청한 공개 CSV에서 y1 열 11개와 해시·출처를 제공했다. 운영자가 `pypdf`로 원 논문 물리 4쪽 표의 모든 y1 값이 CSV와 순서대로 같은지 확인했다(11/11, 종료 0). 세 시드 7·11·19와 Python의 8/3 분할을 확정했으며 한도 3.0은 유지했다. `A5`–`A8`의 정확 일치 영수증 4개를 추가 승인했고, r7에서 리드가 인용 9건을 정상 제출했다. 긴 메시지 하나가 테스트 PTY에서 잘려 모델이 중단했고, 이후 분할 계약을 짧은 별도 메시지로 다시 전달했다. [R 데이터 설명](https://stat.ethz.ch/R-manual/R-patched/library/datasets/html/anscombe.html) · [검증에 사용한 CSV](https://vincentarelbundock.github.io/Rdatasets/csv/datasets/anscombe.csv)
- r8의 새 검증자는 C2/C6 보완을 요청했다. 8/3이라고 적었지만 섞인 인덱스의 어느 부분을 쓰는지와 실제 CPU 구현 근거가 작업자에게 없었다. 리드가 r9 가설 단계로 돌아왔다. 운영자가 배포본 `BASELINE_CODE` 내용과 SHA-256 `b21baa533d873aeae40824131ac17f768ee4ef0e7bd1afe331b011ca2aa53c29`를 로컬에서 확인했다. 정확한 입력 순서, 섞은 0부터 시작하는 인덱스의 앞 8개 훈련과 뒤 3개 평가, 별도 실행 두 번 조건을 짧게 전달했다. 이 확인은 실험 전 실행기 사양에 대한 것이며 실제 RMSE는 계산하지 않았다.
- r10의 새 검증자는 C2–C7 기술 평가를 통과로 보고했지만, 학술적 미해결성을 주장하지 않는 기술 실증이므로 C1은 `not_checked`였다. 리드가 전체 `pass`, C1 `revise`, C5·C6 `pass`와 빈 `evidence_ids`를 한 번에 제출했다. 서버는 먼저 C5·C6처럼 참조 없는 항목을 `A1`로 거절하고, 세 번째 롤백 시도에서 r11 `close_reading / needs_review`를 기록했다. `A1`은 오류 코드이며 논문 인용 ID `A1`은 이미 원문 대조를 통과했다. 검증 제출 자료의 형식을 고쳐도 연구 게이트는 일곱 기준 모두 `pass`를 요구하므로 이번 범위의 `C1=revise`는 별도 제약이다. 이미 승인·실행한 반증 검색은 최종 통과 전에 원장에 반영되며, 현재 반증 영수증을 못 쓴 원인이었다는 Claude의 추정은 관찰된 오류에서 입증되지 않았다. 서버는 제출 시 승인된 반증 작업 ID를 먼저 근거 집합에 포함한다.
- 같은 주기에 `/paper-draft 3423614b-fc79-4d58-ac63-3318f7cf7bfa Results and limitations`를 호출했다. Claude가 정확한 r11 공개 체크포인트를 위한 승인 요청을 발행했고, 운영자가 검토한 해시를 승인했다. Claude가 한 차례 승인 기록을 읽고 저장 보고·실행 부재를 확인해 초안 작성을 중지했다. 세션의 최종 판정과 별도로 로컬 `GET /workflow`, `GET /experiment-plan`, `GET /experiment-runs`에서 인용 9, 저장 보고 없음, 저장 계획 없음, 실행 0회를 확인했다. CLI 드라이버와 로컬 서버를 정상 종료하고 임시 보관함은 보존했다.
- 설정 검증 `python -B -m unittest discover -s tests -p 'test_claude_research_config.py'` 종료 0, 18개 통과. 연구 흐름 `python -B -m unittest discover -s services/api/tests -p 'test_research_m3_workflow.py'` 종료 0, 20개 통과. `git -c core.safecrlf=false diff --check` 종료 0.
- `python -B -m unittest discover -s services/api/tests -p 'test_research_m5_experiments.py'` 종료 0, 9개 통과. 동일 명령의 `test_research_manuscript.py` 종료 0, 3개 통과. 합계 50개. 실제 종단 기록과 테스트 결과를 따로 해석한다.

## 평가 결과

| 항목 | 결과 | 근거 |
| --- | --- | --- |
| 인용과 원문 | 9/9 | 요청한 물리 페이지에서 5개 정확, 4개 정규화 일치. 원문의 문맥을 넘지 않는 주장 기준. R 공개 CSV와 원 논문 표의 y1 11개도 순서대로 일치 |
| 보고 수치와 원장 | 미채점 | 같은 관리 주기에 CPU 실행과 보고 없음. 검색 숫자는 별도 기록. 서버 27건과 모델 ‘약 25건’ 사이 불일치 관찰 |
| 동일 조건 재실행 | 미채점 | 고정 분할과 시드는 제출했으나 잠금 계획과 별도 실행 원장 없음 |
| `/paper-draft` | 초안 미작성 | 승인된 체크포인트를 읽고 보고가 없을 때 멈추는 동작을 확인 |

## 독립 검토와 판정

- 인용은 데이터·회귀 요약·원본 그림에 대한 좁은 주장으로 채점했다. 어느 논문도 이 시험에서 계산할 훈련 평균의 홀드아웃 RMSE를 보고하지 않았다. 두 개 표 행 인용에서 전체 CSV 동일성을 일반화하지 않고 운영자가 11개 값을 별도로 확인했다. `pypdf`의 별도 대조에서 추가 구절 A5–A8이 원 논문의 물리 4쪽에서 각각 한 번 일치했다(종료 0).
- 관찰된 비용은 모델 변경으로 해소할 종류가 아니다. 분할 알고리즘과 코드 해시·시드·훈련/평가 크기를 검증 작업자에게 실행 명세로 제공하면 C2/C6의 반복 확인을 줄일 수 있다. C5·C6 근거 누락은 제출 전에 항목별로 알려 주는 편이 명확하다. 한편 새 학술 주장에 대한 C1과 기술적 재현 평가에 필요한 실행 조건은 분리해서 검토할 수 있다. 앱 내부 값 `within_threshold`는 시드별 RMSE 평균을 비교한다. 향후 실제 원고에서는 시드별 수치와 가설의 개별 한도 판정도 기록해야 한다.
- **BLOCKED.** 실제 기본 Opus 리드, 작업자 경로, 외부 검색, 원문 대조와 검증 롤백을 확인했다. 현재 공개 기술 실증 주기의 C1과 제출 계약 때문에 CPU·결과 원고 기준은 미충족이다. 추가 실험을 위해 검증 결정을 대신 만들거나 기준을 바꾸지 않았다.
