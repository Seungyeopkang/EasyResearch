# EasyResearch 공개 연구 미니 평가

고전 통계 논문과 공개 R 데이터의 세 사례로 연구 결과를 보고할 때 생기는 오류를 점검한다. 인용과 주장 뒷받침, 실행 결과 채점, 동일한 코드와 데이터의 재실행에서 각각 세 공개 벤치마크를 참고했다. [ALCE](https://aclanthology.org/2023.emnlp-main.398/) · [ScienceAgentBench](https://arxiv.org/abs/2410.05080) · [CORE-Bench](https://arxiv.org/abs/2409.11363)

## 재실행

저장소 루트에서 EasyResearch API의 Python 의존성과 `httpx`가 설치된 환경으로 실행한다. 공개 PDF와 CSV를 내려받으므로 네트워크가 필요하다.

```powershell
python -B scripts/check_research_mini_eval.py
python -B scripts/check_research_mini_eval.py --claude claude --output evals/research_mini/result.json
```

PATH에서 `claude`를 찾을 수 없으면 `--claude`에 `claude.exe`의 경로를 전달한다. 라이브 모드는 활성 `claude.ai` 구독을 확인하고 프로젝트·도구·MCP가 비어 있는 임시 작업 환경에서 한 세션으로 실행한다. 전달 범위는 공개 출처 식별자와 발췌, 공개 데이터로부터 만든 실행 원장, 채점용 보고 문장이다. 채점표는 로컬에 둔다.

## 사례와 점수

- `cases.json`은 논문 DOI와 PDF 물리 페이지, 인쇄 페이지, 공개 CSV 열과 행 수, 평가에 사용하는 첫 행들, PDF·CSV의 SHA-256을 고정한다. 소스가 바뀌면 평가를 중지한다.
- 사례마다 임시 보관함의 잠긴 EasyResearch 계획을 실제 CPU 하위 프로세스로 두 번 실행한다. 별도 실행 ID와 동일한 계획·미리보기·코드·입력 해시 및 시드를 확인한다. 훈련 분할의 평균을 예측값으로 사용하고, 별도 계산한 테스트 RMSE를 실제 실행 원장과 보고용 영수증에 대조한다.
- 각 사례에서 보고서 문항 두 개를 제시한다. 인용은 PDF 물리 페이지와 발췌가 맞고 발췌가 주장을 뒷받침해야 한다. 수치는 완료된 실행 ID에 연결되고 `test_rmse`가 일치해야 한다. 재현성은 서로 다른 두 완료 실행에서 조건과 RMSE가 일치해야 한다. 숫자 비교 허용 오차는 `1e-12`다.
- 지표마다 정상 문항과 오류 문항을 하나씩 둔다. 오류는 근거보다 넓은 주장, 잘못된 페이지, 발췌의 어구 추가, RMSE 변조, 존재하지 않는 실행 ID, 같은 실행을 두 번 센 경우, 시드 변경 등을 포함한다. 이 오류들은 평가용 보고 문장에만 주입한다.

RMSE는 공개 데이터의 작은 고정 표본 위에서 EasyResearch가 직접 실행한 기준선의 결과다. 예를 들어 Old Faithful 인용은 논문에서 분석한 299쌍을 가리키고, CPU 실행에는 R에 공개된 272행 중 첫 12행을 사용한다. Claude Code 점수는 제공받은 근거를 감사한 단일 세션의 결과다. 이 규모에서 평가하는 것은 공개 소스·기록·보고의 연결이며, 원 논문의 전체 실험 재현이나 전체 자동 연구 성능을 측정하려면 별도 평가가 필요하다.

실행 JSON의 `claude.all_correct`는 18개 판정이 모두 로컬 채점표와 일치했을 때만 참이다. 모델의 오답도 `scores`와 `errors`에 기록해 비교할 수 있다. 자료 무결성, CPU 실행, 구독 호출 또는 응답 형식 오류는 명령 실패로 처리한다.

2026년 11월 29일 기준 Claude Sonnet 세션에서 인용, 수치, 재현성 모두 6/6을 기록했다. [실행 기록](result-2026-11-29.json)
