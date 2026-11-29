# ExecPlan 012 — 실제 Claude 구독 연구 한 주기 검증

## 목표와 범위

Anthropic 구독 세션의 실제 모델로 공개 주제 하나를 짧게 검증한다. 임시 보관함, 공개 자료와 명시적으로 구분한 검증용 계산만 사용한다. GPU, 비공개 서재, 반복 품질 개선은 범위 밖이다.

## 수용 기준

- L1 실제 Claude 구독 모델이 `/research`에서 프로젝트 MCP와 총괄 역할을 사용해 관리 주기를 만들고 앱의 승인 대기 상태까지 간다.
- L2 로컬 승인과 한 차례 재계획이 저장된다. 새 계획은 최신 리비전을 사용한다. Claude가 낸 판단과 운영자가 넣은 검증용 분기를 구분한다.
- L3 연구자가 확인한 잠금 계획에서 CPU 실험을 실행한다. 실제 원장 RMSE와 실행 ID가 Claude가 제출한 보고서에 연결된다. `/paper-draft`가 승인된 체크포인트를 읽고 해당 자료에서 짧은 원고를 만든다.
- L4 독립 서브에이전트가 원문·물리 페이지·실험 기록과 원고 품질을 대조한다. 연구 단계별 벤치마크의 1차 출처와 이 검증의 한계를 기록한다. 실제로 재현한 작은 불편만 수정하고 관련 회귀를 확인한다.

## 작업 그래프와 검증

Sol이 구독 확인, 세션의 실행과 로컬 승인, 임시 보관함의 단계·원장 증거를 담당한다. 별도 작업자가 공개 문헌과 벤치마크를 확인하고 산출물이 생기면 인용·수치·문장 품질을 검토한다. 수정이 필요한 경우 해당 범위에 구현과 독립 검증을 배정한다. 종료 코드, 모델·권한 상태, 단계, 인용과 지표 검증 여부를 기록한다.

## 진행, 결정, 차단 및 결과

- [x] 공개 주제로 한 번의 가능성 검증을 계획했다.
- [x] 실제 Claude 구독 세션으로 주기, 승인, 재계획과 보완 판정을 실행했다. 별도 검증용 주기에서 CPU 원장과 Claude 보고·원고를 비교했다.
- [x] 독립 검토와 벤치마크 비교를 기록했다.

## 실제 실행 증거 — 2026-11-29

- `claude --version`과 `claude auth status` 종료 0. CLI 2.1.319, `claude.ai` 구독 Pro, first-party 연결을 확인했다. 임시 프로젝트와 임시 SQLite 보관함에서 `claude -p --verbose --input-format stream-json --output-format stream-json --setting-sources project --no-session-persistence --strict-mcp-config --mcp-config .mcp.json --agent research-lead --model sonnet --permission-mode dontAsk`로 실행했다. 실행 허용 목록은 연구 MCP와 작업자 도구에 한정했다. 모델 초기화는 `claude-sonnet-5-5`, MCP `connected`를 반환했다. 첫 `/research` 모델 응답 완료는 10.221초였다.
- 실제 주기 `d8990c98-8fb7-4c6e-9305-6b5ef55fce5e`에서 초안 계획 뒤 공개 OpenAlex 검색 3개를 미리보기와 SHA-256이 일치하는 경우만 승인했다. 네트워크 제한이 있던 임시 서버에서 3개가 `network_error`였고, 성공 증빙이 없었다. 검증자가 아니라 운영자가 빈 증빙 제출 2회를 지정해 A3에서 A3·A4 사람 검토로 전환시켰다(r2→r4). 정확한 리비전의 로컬 재계획 결정이 r5를 만들었다. 네트워크가 가능한 임시 서버에서 실제 `/research resume`과 체크포인트 승인을 거친 뒤 새 검색 3개를 실행해 서로 다른 결과 12건을 받았다. Claude는 비관련 결과를 근거 후보에서 제외했다.
- Azzalini와 Bowman의 대학 호스팅 PDF SHA-256은 `32719a8f429face7d9fe90462ca1a5bf29426ef274c5d6ba8a53f63660e6bf7f`다. Claude가 짧은 인용 대조를 요청했고, 승인 후 물리 2쪽(인쇄 357쪽)에서 `normalized`, 인접 페이지 대체 없음이 확인됐다. 두 Claude 검증 작업자는 독립적으로 `needs_revision`을 반환했다. 299쌍의 논문 데이터가 `datasets::faithful` 272행의 근거가 될 수 없고, 재현 가능한 분할 설명과 가까운 비교 근거가 부족했다. Claude가 C3 보완 verdict를 저장해 실제 주기가 r10 정밀 읽기로 돌아갔다. [Azzalini·Bowman PDF](https://www2.cs.uh.edu/~ceick/UDM/OFFE.pdf) · [R 데이터 설명](https://search.r-project.org/R/refmans/datasets/html/faithful.html)
- 별도 주기 `dd2f08c8-0ac6-4115-ac0a-b403059da089`는 같은 공개 주제의 기술 검증이다. 실험·보고 경로 확인을 위해 운영자가 명시적으로 표시한 테스트 검증 판정 2개를 API에 제출했다. 실제 논문 검증 통과 기록으로 해석할 수 없다. 이후 승인한 잠금 계획, 실제 CPU 실행, 실제 Claude MCP 보고·초안은 정상 경로를 사용했다.
- 잠근 자료는 공개 CSV의 `eruptions` 첫 12행, SHA-256 `5043db1e2c51c8e8fd67e0868c768ae589770cc76ad0ac0c5b7afd1fca31fc57`이다. Python 3.9.13의 `random.Random(7).shuffle`로 9행을 훈련에, 물리적 CSV 데이터 행 번호 7·3·6의 3행을 테스트에 사용했다. 훈련 평균은 3.096222222222222분이다. 실제 CPU 실행 `a9905f36-e984-44e8-8f38-7b7419d20d7d`는 자식 프로세스 종료 코드 0과 RMSE `0.9440392987216497`분을 남겼다. 사전 한도 1.5분을 충족했다. 별도 계산이 같은 값을 재현했다. [사용한 Rdatasets CSV](https://vincentarelbundock.github.io/Rdatasets/csv/datasets/faithful.csv)
- Claude가 실행 원장 전송을 한 번 승인받아 읽고 `op-submit-report-pc-001`로 보고를 제출했다. 앱은 r12 보고서에 같은 실행 ID, RMSE, 한도 판정을 서버 원장에서 연결했다. `/paper-draft`는 같은 체크포인트를 별도 전송 승인 후 읽어 **Results and Limitations**를 작성했다. 응답 완료 13.565초. 초안은 원장 수치를 0.944분으로 반올림하고, 한 시드·테스트 3행·전체 272행 중 12행·비교 모델 미사용을 밝힌다. Claude가 R 설명 URL을 직접 확인하지 않았다는 점도 표시했다.
- 두 검증 작업자가 이미 대조한 자료를 다시 요청하면서 `get_page_text(page_index=2)`를 썼다. 이는 물리 3쪽이므로 요청을 거절했고 전체 페이지를 추가로 전송하지 않았다. 역할 지침에 물리 2쪽은 `page_index=1`이라는 변환, 승인된 구절 영수증의 우선 사용, 추가 자료가 판단을 바꿀 때만 요청한다는 조건을 명시했다. 검색 계획과 실제 전송 승인 대기도 구분했다. 수정 후 `python -B -m unittest discover -s tests` 종료 0, 75건 통과. `claude plugin validate .claude/agents`와 `.claude/skills`, `git diff --check` 종료 0. 변경된 문구의 행동은 다음 실사용에서 확인한다.

## 독립 원고 검토

- 별도 검토자가 CSV 첫 12행, 테스트 행 7·3·6, MSE `0.8912101975308647`와 RMSE를 독립 계산했다. 보고서의 원장 수치와 원고의 반올림 수치가 모두 맞았다. 논문과 R 데이터의 구분도 맞았다. 초안은 분할을 `Python seed 7`로만 적었고, 별도 CSV 배포 출처와 인쇄 페이지를 함께 적으면 재현성이 좋아진다. 이 조건을 `/paper-draft` 지침에 반영했다.
- 다음은 검토 의견을 반영한 결과·한계 문단이다. 위 실측은 Claude가 원래 제출한 보고서와 초안을 기준으로 했다.

> We used the first 12 eruption durations, in minutes, from the public R faithful CSV. We shuffled the row indices with Python `random.Random(7).shuffle` and held out rows 7, 3, and 6. The mean of the nine training durations yielded a test RMSE of 0.944 minutes, below the prespecified limit of 1.5 minutes. The result describes one split with three test observations and no comparison method. The separate 299-pair series of Azzalini and Bowman provides historical context (physical PDF page 2, journal page 357).

원고 수치 1건과 논문 물리 페이지 인용 1건이 각각 원장과 원문에 맞았다. 전체 논문 품질이나 반복 실행의 성능으로 일반화할 수 없다. [R 설명](https://search.r-project.org/R/refmans/datasets/html/faithful.html) · [사용 CSV](https://vincentarelbundock.github.io/Rdatasets/csv/datasets/faithful.csv) · [Azzalini·Bowman PDF](https://www2.cs.uh.edu/~ceick/UDM/OFFE.pdf)

## 벤치마크 후보

| 측정 대상 | 제안 척도와 1차 출처 |
| --- | --- |
| 문헌 탐색과 종합 | 기준 문헌 회수·주장별 근거의 정확도와 누락을 측정한다. [ScholarQABench / OpenScholar](https://www.nature.com/articles/s41586-025-10072-4) · [ALCE](https://aclanthology.org/2023.emnlp-main.398/) |
| 실험 실행과 재현 | 고정 조건의 실행 성공, 지표 오차 허용 범위, 여러 반복이 모두 성공했는지를 기록한다. 전자는 한정된 실행 과제, 후자는 기존 계산 자료의 재현을 다룬다. [ScienceAgentBench](https://arxiv.org/abs/2410.05080) · [CORE-Bench](https://arxiv.org/abs/2409.11363) |
| 전체 재현 스트레스 테스트 | 원 논문과 구현·실행 결과를 세부 채점 기준으로 비교한다. 계산과 사람 검토 비용이 큰 후속 평가다. [PaperBench](https://arxiv.org/abs/2504.01848) |
| 원고 | 동일 입력에서 숫자·인용의 사실 일치, 한계 설명, 읽기 쉬움을 따로 채점한다. 학회 논문에서 복원한 입력은 실제 작업 노트와 다를 수 있다. [PaperOrchestra](https://research.google/pubs/paperorchestra-a-multi-agent-framework-for-automated-ai-research-paper-writing/) |

## 판정

실제 구독 세션의 생성·승인·재계획·보완 판정과 별도 기술 검증의 CPU 실행·Claude 보고·원고 작성은 확인했다. 독립 과학 검증을 통과한 단일 실제 주기가 원고까지 이어지는 건 이번 사례에서 확인하지 못했다. 두 결과를 합쳐 종단 간 통과로 집계하지 않는다.
