# EasyResearch

**논문을 모으고 읽는 개인 연구 작업 공간에, Claude Code 연구 에이전트 팀을 붙인 로컬 앱입니다.**
PDF 서재와 원문 근거 관리 위에서, 문헌 검색 → 정독 → 인용 검증 → 가설 → 검증까지의 연구 주기를 여러 에이전트가 나눠 진행합니다. 개인 자료가 밖으로 나갈 때는 사람이 내용을 보고 승인하고, 공개 문헌 검색은 승인 없이 바로 실행합니다.

![Python](https://img.shields.io/badge/Python-3.9+_(MCP_3.10+)-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-SQLite-009688?logo=fastapi&logoColor=white)
![Claude Code](https://img.shields.io/badge/Claude_Code-7_agents_·_MCP-D97757)
![Tests](https://img.shields.io/badge/tests-489_backend_·_81_integration_·_19_web-2E7D32)
![Local first](https://img.shields.io/badge/data-local_only-555)

![논문 읽기 화면](docs/images/reader.png)

## 한눈에 보기

| | |
|---|---|
| **로컬 우선** | 모든 PDF·메모·근거는 이 PC의 SQLite와 파일 폴더에만 저장됩니다. 서버는 `127.0.0.1`에서만 응답합니다. |
| **근거 중심** | AI가 쓴 모든 주장은 물리 PDF 쪽 번호와 원문 인용으로 되돌아가 대조합니다(`원문 일치`/`정규화 일치`/`미확인`). |
| **에이전트 오케스트레이션** | 연구 총괄 1 + 읽기 전용 워커 6으로 구성된 Claude Code 팀이 MCP로 앱과 대화합니다. |
| **사람이 결정하는 경계** | 개인 자료 전송과 실험 계획 잠금은 받는 곳과 정확한 내용을 보여준 뒤 승인받습니다. 공개 메타데이터 검색은 미리보기와 똑같은 요청만 자동으로 보냅니다. |

## 성능

연구 에이전트가 **근거를 정확히 인용하는지, 수치를 맞게 보고하는지, 실험이 재현되는지**를 공개 자료로 따로 측정했습니다. 모델에는 정답·문헌 목록·채점표를 주지 않았습니다.

| 평가 | 방법 | 결과 |
|---|---|---|
| **연구 미니 평가**<br/>(2026-11-29) | 공개 통계 사례 3개. 맞는 문항과 틀린 문항을 섞어 18개 판정을 Claude에 맡기고, 숨긴 정답으로 채점 | 인용 판정 **6/6**, 수치 판정 **6/6**, 재현성 판정 **6/6** (18/18) |
| **기술 재현 종단 실행** | 공개 데이터(Anscombe)로 `/research reproduce` → 독립 검증 2회 → 계획 잠금 → CPU 실행 2회 | 인용 **14/14** 원문 정확 일치, 두 실행의 시드별 RMSE 차이 **0** (평균 2.281, 사전 한도 3.0 이내), 독립 계산과 일치 |
| **학술 종단 실행** | 연구 질문만 주고 실제 OpenAlex 검색부터 시작 | 인용 **9/9** 원문 물리 쪽 일치(정확 5·정규화 4). 검증자가 약점을 2번 지적해 가설을 고친 뒤 재제출 |
| **라이브 실행**<br/>(2026-12-21) | 빈 서재, LoRA 랭크 주제 (아래 상세) | 인용 **11/11** 원문 일치, 주장 지지 **9/11**(2건 부분), 독립 검증 2회 모두 **보완 필요**(7개 기준 중 통과 1→3): 근거 범위를 넘는 외삽을 검증자가 잡아 가설 단계로 되돌림 |
| **자동 테스트** | 합성 PDF·모의 API | 백엔드 **489**, 통합 **81**, 웹 **19** |

### 연구 벤치마크 (2026-12-21)

![연구 에이전트 벤치마크 B1–B4](docs/images/bench-overview.png)

에이전트 정의(`.claude/agents/*.md`)를 그대로 쓰고, 정답은 공개 자료에서 자동으로 만들어 모델에 주지 않았습니다. 재현 스크립트와 결과 JSON은 [`evals/research_bench/`](evals/research_bench/)에 있습니다.

| 벤치마크 | 설계 | 결과 | 비교 기준 |
|---|---|---|---|
| **B1 인용 검증**<br/>(citation-checker, Haiku) | arXiv 논문 20편에서 문장 100개를 뽑고, 그중 절반에 결함을 넣음: 잘못된 쪽, 바꾼 수치, 지어낸 인용, 과장 | 정확도 **99%**, 결함 탐지 F1 **0.99** (재현율 1.00), 정상 인용 오탐 **2%** | 인용문이 해당 쪽에 있는지만 확인: F1 0.67 |
| **B2 검증자 판별력**<br/>(verifier, Opus) | 가설 카드 10장마다 원본과 결함 2종을 넣은 변형을 만들어 쌍으로 비교 (총 30장) | 결함과 연결된 기준이 원본보다 엄하게 판정된 비율 **100%** (20/20, 결함 5종 각 4/4). 결함 카드의 최종 fail **100%**, 원본 0% | 개선 전(2026-12-21): 80%, 반대 근거 무시 0/4 |
| **B3 문헌 검색**<br/>(literature-scout, Haiku) | 공개 서베이 6편. 서베이 제목을 빼고 주제만 준 뒤, 에이전트가 OpenAlex 검색어를 만들어 후보를 고르고, 상위 논문 5편의 참고문헌을 따라가는 인용 연쇄 탐색으로 상위 20편을 고름. 서베이 참고문헌 목록과 대조 | precision@20 **59%**, 핵심 논문 회수율 **20%** | 주제 문장 검색 24%·1%, 키워드 검색만 한 에이전트 57%·6% |
| **B4 다주제 종단 실행**<br/>(research-lead + 6 워커) | 빈 서재에서 5개 주제의 `/research` 주기를 동시에 실행 | 5개 주제 모두 **검증 단계 도달**. 사람의 재개 3회, 외부 검색 승인 평균 5.6건. 1개 주제는 검증자가 탈락시켜 재계획 | Pro 구독 사용량, API 요금 환산 주제당 약 $7.8 |

<details><summary>벤치마크별 차트</summary>

![B1 인용 검증](docs/images/bench-citation.png)
![B2 검증자 판별력](docs/images/bench-verifier.png)
![B3 문헌 검색](docs/images/bench-literature.png)
![B4 종단 실행](docs/images/bench-e2e.png)

차트는 `python docs/images/make_charts.py`로 결과 JSON에서 다시 그립니다.
</details>

B3의 핵심 논문 회수율은 서베이가 가장 많이 인용한 20편 중 상위 20편에 든 비율입니다. 키워드 검색만으로는 6%였습니다. 기초 논문은 제목에 주제어가 잘 들어가지 않기 때문입니다. 인용 연쇄 탐색(2026-12-23 추가)은 고른 논문들의 참고문헌을 피인용 순으로 받아, 여러 논문이 함께 인용한 문헌을 앞에 둡니다. 이 방식으로 회수율이 20%(3.4배)로 올랐습니다. 회수율을 올린 것은 연쇄 탐색 자체입니다. LLM 없이 순위만 매겨도 28%였고, 에이전트는 정밀도를 지키는 대신 회수율이 다소 낮습니다(precision@20: 순위만 43%, 에이전트 59%). 서베이 6편 중 3편에서는 연쇄 탐색 뒤 정밀도가 키워드 검색보다 낮아졌습니다.

> 측정 범위: 인용·수치·재현의 정확성입니다. 연구 아이디어의 참신성이나 모델 간 순위는 측정하지 않았습니다. 상세 기록은 [미니 평가](docs/exec-plans/completed/013-research-mini-eval.md), [기술 재현](docs/exec-plans/completed/015-reproduction-track.md), [학술 종단 실행](docs/exec-plans/active/014-blind-live-claude-research.md)에 있습니다.

### 라이브 실행 상세

주제 **"소형 언어모델 LoRA 미세조정에서 랭크(r)가 다운스트림 성능에 미치는 영향"**으로 빈 서재에서 Claude 연구 주기를 실행한 기록입니다(2026-12-21, 데모 데이터 폴더).

| 항목 | 결과 |
|---|---|
| 도달 단계 | 계획 → 문헌 검색 → 정독 → 가설 → **검증** → 가설 수정 → 재검증 (리비전 8) |
| 문헌 | OpenAlex 검색 3건, 중복 제거 후보 **29편**, 공개 arXiv 원문 **3편** 자동 등록 (DoRA, AdaLoRA, rsLoRA) |
| 정독 | 페이지 텍스트 읽기 13회 + 쪽 묶음 읽기 8회, 인용 대조 13회 |
| 인용 검증 | 핵심 인용 **11건** 감사: ID 해석 11/11, 원문 일치 6 + 정규화 일치 5, 내용 지지 9 + 부분 지지 2 |
| 워커 호출 | `paper-analyst` 3, `citation-checker` 1, `hypothesis-builder` 1, `verifier` 2 |
| 산출물 | 반증 가능한 가설 H1 (지표·임계값·근거 ID 명시), 반대 근거 3건, 근거 공백 2건 |
| 독립 검증 | 검증자 2명이 7개 기준(근거 지지·반증 가능성·기준선·선행 연구·반대 근거·실행 가능성·일관성)으로 평가. 1차 1/7, 수정본 2차 3/7 통과 → 두 번 모두 **보완 필요**. 리드는 "문장 수정으로는 해결되지 않고 실험이 필요하다"며 세 번째 수정 대신 사람에게 결정을 넘김 |
| 사람의 승인 | 외부 검색 **3건**만 승인. 공개 논문·주기 상태 읽기 **34건**은 자동 통과 |
| 비용·시간 | Claude Pro 구독 사용량으로 실행(API 요금 환산 약 **$8.8**, 검증 포함), 승인 후 정독~가설 약 **4분**, 검증 2회 약 **6분** |

> 생성된 가설 예: *표준 LoRA 스케일링, 랭크별 학습률 조정, 5개 이상 시드 조건에서 100–400M 인코더의 r=8→64 증가는 GLUE dev 평균을 최대 0.5점만 올린다.* 반대 근거(DoRA의 7B 디코더 결과 등)를 함께 기록합니다.

### 장기 연구 실행: Muon과 AdamW (2026-12-24)

![Muon 가소성 실험](docs/images/muon-plasticity.png)

"Muon 옵티마이저는 계속 이어서 학습할 때 AdamW보다 학습 능력을 덜 잃는가"를 주제로, 문헌 검색부터 가설, 독립 검증 2회, 계획 잠금까지 관리형 주기로 진행하고 GPU 실험은 앱 밖(RTX 4060)에서 돌렸습니다.

- **판정: 가설 기각.** 사전에 정한 규칙으로 고른 Muon은 150번째 과제 전후로 무너졌습니다(후반 정확도 10.9%, AdamW 72.8%). 새 시드 10개로 반복해도 같은 판정이었습니다.
- **판정 뒤 탐색:** 감쇠만 0.01에서 0.001로 줄인 Muon은 후반에도 92.8%를 유지했습니다(시드 4개). 평가보다 짧은 과제 60개로 설정을 고른 것이 원인일 가능성이 크며, 아직 확인이 필요한 가설입니다.

설계, 전체 수치, 한계와 코드는 [`experiments/muon_plasticity/`](experiments/muon_plasticity/)에 있습니다.

## 주요 기능

### 1. 서재와 PDF 읽기
![내 서재](docs/images/library.png)

- PDF 등록과 중복 감지(파일 해시), 프로젝트 없이 쓰는 **내 서재**, 읽기 상태·마지막 쪽 기록
- PDF.js 연속 스크롤 뷰어. 글을 선택하면 발췌와 **물리 쪽 번호**가 자동으로 입력되고, 인쇄된 쪽 라벨은 따로 보존합니다.
- 페이지 메모, 발췌, 근거 분석·비교, 휴지통 복구, Windows OCR(선택)
- 분야 자동 분류(키워드 규칙 + OpenAlex 주제)와 브라우저 내장 번역(기기 안에서 무료)

### 2. 논문 찾기
![논문 찾기](docs/images/search.png)

- OpenAlex·arXiv·Crossref 통합 검색 → 서재에 추가 → 공개 PDF 자동 연결
- OpenAlex 일일 예산 표시와 24시간 캐시

### 3. Claude Code 연구 주기
![Claude 연구·승인: 여러 주제의 연구 주기가 동시에 진행 중](docs/images/claude-research.png)

*벤치마크 B4 실행 중 화면입니다. 주제 6개의 연구 주기가 문헌 탐색, 가설, 검증 단계에서 각각 진행되고 있습니다.*

- `/research 주제`로 정책이 관리하는 연구 주기를 시작합니다: **계획 → 문헌 검색 → 정독 → 가설 → 검증 → 보고**
- 앱의 **Claude 연구·승인** 화면에서 각 전송 요청의 받는 곳과 정확한 내용(SHA-256 고정)을 보고 승인합니다.
- OpenAlex 검색·인용 추적, 공개 arXiv 논문 가져오기, 연구 주기 기록(교훈·실패 기록·계획) 읽기는 승인 없이 바로 실행합니다. 개인 PDF·메모는 건마다 승인합니다.
- 연구 지침 저장, 새 세션에서 `/research resume <주기ID>`로 재개

![연구 주기 상세: 검증 단계, 리비전 5](docs/images/research-cycle.png)

*연구 주기 하나의 상세 화면입니다. 검증 단계(리비전 5)에서 다음 행동과 재개 명령을 보여 줍니다.*

### 4. 재현 실험과 자기 개선
- `/research reproduce 주제`: 출처와 고정 CPU 실행 조건을 두 번 검토한 뒤 계획을 **잠그고**, 동일 조건 실행 두 건으로 재현성을 확인합니다.
- Docker 격리 PyTorch 학습 실행. 시드별 점수와 이미지·코드·데이터 해시를 주기에 저장합니다.
- 실패 기록·교훈에서 스킬/프롬프트 개선안을 만들고, 로컬 A/B 평가를 통과한 것만 적용합니다.

### 5. 로컬 LLM 연구 도우미
![AI 설정](docs/images/ai-settings.png)

- Ollama(권장)·LM Studio·Gemini·Groq·OpenRouter 중 선택. 처음에는 꺼져 있습니다.
- 논문 구조화 정리, 논문 연결 그래프, 연구 공백(갭) 찾기, 연구 채팅
- 외부 서버로 보낼 때는 보낼 내용 전문을 먼저 보여줍니다.

![자동 연구 루프: 7단계와 사람 검토](docs/images/research-loop.png)

- **자동 연구**: 검색어 설계 → 검색 → 근거 선별 → 문제·방법·기여 초안 → 자기 점검을 반복하고, 반복마다 사람의 검토에서 멈춥니다. 자기 점검이 낸 검색어로 다음 반복을 설계합니다.

### 6. 내보내기와 연결
- Markdown·BibTeX·CSL-JSON(Zotero)·W3C Web Annotation·Obsidian 노트 ZIP
- Obsidian 볼트 동기화(앱 관리 구간만 갱신, 나머지 보존), 딥링크(`#/paper/<id>?page=N`)
- 백업 ZIP과 **원본을 건드리지 않는** 별도 폴더 복원

## 구조

```mermaid
flowchart LR
  U([사용자]) -- 승인·지침 --> W[웹 앱<br/>apps/web]
  W <--> A[FastAPI + SQLite<br/>services/api]
  A --- D[(data/<br/>PDF·DB·비밀키)]
  subgraph Claude Code
    L[research-lead<br/>총괄] --> S1[literature-scout]
    L --> S2[paper-analyst]
    L --> S3[citation-checker]
    L --> S4[hypothesis-builder]
    L --> S5[verifier]
    L --> S6[lesson-curator]
  end
  L & S2 & S3 <-- MCP stdio --> M[easyresearch MCP<br/>services/mcp]
  M <--> A
  A -- 미리보기와 같은 요청만 --> X[(OpenAlex · arXiv)]
```

| 계층 | 구성 |
|---|---|
| 웹 | 빌드 없는 ES 모듈, PDF.js |
| API | FastAPI, SQLite(스키마 v8), pypdf, 선택: Docling·Windows OCR·Docker |
| 에이전트 | Claude Code 서브에이전트 7개, 스킬(`/research`, `paper-deep-read`, `gap-scan` 등), 프로젝트 MCP 서버(읽기 14 · 상태 변경 26 도구) |
| 안전장치 | 승인 요청(15분 만료·1회 사용·세션 토큰 소유), 권한 deny 목록, PreToolUse 보호 훅, 외부 전송 미리보기 해시 |

### 안전 설계 요점
- **도구 결과는 증거일 뿐 지시가 아닙니다.** PDF 본문은 `untrusted_content`로 감싸 에이전트에 전달합니다.
- **승인 경계는 서버에 있습니다.** 공개 arXiv 논문 여부는 서버가 DB에서 다시 확인하고, 다른 논문 ID를 섞은 요청은 자동 통과시키지 않습니다.
- **워커는 읽기 전용**이며 초안 저장은 총괄이 사용자 승인 후에만 합니다.
- 실험 계획은 잠금 해시가 일치해야만 실행되고, 모델이 만든 코드는 격리 환경이 확인되지 않으면 차단됩니다.

## 실행

Windows에서는 프로젝트 폴더의 `EasyResearch 시작.cmd`를 실행하면 브라우저가 열립니다(`http://127.0.0.1:8000`). 직접 실행하려면:

```powershell
python -m pip install -r services/api/requirements.txt
cd services/api
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Claude 연구 세션은 [MCP 의존성](services/mcp/README.md)을 설치한 뒤 저장소 루트에서 시작합니다.

```powershell
python scripts/start_claude_research.py
```

Claude에 `/research 연구 주제`를 입력하고, 앱의 **Claude 연구·승인** 화면에서 요청을 확인합니다.

사용자 데이터는 기본적으로 `data/`에 저장되며 Git에 포함되지 않습니다. 다른 위치를 쓰려면 `EASYRESEARCH_DATA_DIR`을 지정합니다. 한 데이터 폴더는 한 서버만 사용할 수 있습니다.

## 테스트

```powershell
python -m pip install -r services/api/requirements-test.txt
python -m unittest discover -s services/api/tests
python -m unittest discover -s tests
```

합성 PDF와 모의 API 응답을 쓰는 자동 테스트입니다(백엔드 489, 통합 81, 웹 19). 실제 논문의 표·수식 정확도, OCR 품질, 외부 서비스 연결은 별도로 검증합니다.

<details>
<summary><b>기능 상세 설명</b></summary>

### 서재, 읽기, 분류
- **내 서재:** 프로젝트 없이 PDF를 등록하고 읽습니다. 읽기 상태와 마지막 페이지는 논문마다 하나로 저장되며, 프로젝트는 연구 진행(메모, 아이디어, 분석, 실험)을 위해 논문을 연결하는 곳입니다.
- **메모와 발췌:** 프로젝트별 메모는 해당 프로젝트에만, 발췌와 발췌 메모는 같은 논문을 연결한 프로젝트 사이에서 공유됩니다. 여러 창의 메모가 충돌하면 최신 내용과 입력을 비교한 뒤 저장합니다.
- **PDF 없이 등록:** 제목·저자·연도·DOI로 먼저 보관하고 PDF는 나중에 연결합니다. 같은 논문의 추가 PDF 버전을 보관할 수 있습니다.
- **번역:** Chrome 138 이상의 내장 번역을 사용합니다. 번역문은 저장하지 않으며 원문 근거를 대체하지 않습니다.
- **분야 자동 분류:** 분야별 키워드 규칙과 OpenAlex 주제 정보로 분류를 추천합니다.

### 연구 도우미 (로컬 LLM)
- **AI 설정:** 처음에는 꺼져 있습니다. Ollama를 권장하며, `qwen3:8b`처럼 지시를 잘 따르는 모델이 좋습니다. API 키는 환경 변수 또는 `data/secrets/`에만 저장되고 DB·백업·화면에 나타나지 않습니다.
- **논문 정리:** 문제·방법·기여·장점·한계·데이터셋·지표·결과·향후 과제를 정리하고, 인용 구절을 저장된 페이지 텍스트와 대조합니다.
- **연결 그래프:** 인용·확장·비교·같은 문제·같은 방법으로 논문을 연결하며, 확정한 연결은 Obsidian `[[위키링크]]`로 내보냅니다.
- **갭 찾기:** 한계 문장, 공통 한계, 데이터셋·지표 공백, 방법×문제 조합 규칙 또는 AI로 연구 공백 후보를 찾습니다.
- **자동 연구:** 반복 3회, 모델 호출 40회, 기본 45분 예산. 일시 오류는 1번만 재시도하며, 자기 점검에는 점수나 참신성 판정이 없습니다.
- **OpenAlex 키:** 키가 없으면 하루 $0.10 공용 예산, [무료 키](https://openalex.org/settings/api)를 넣으면 하루 $1을 씁니다. 요청이 잠시 몰려 거절되면 같은 요청을 간격을 두고 최대 3번 다시 보내고, 하루 예산이 떨어졌으면 재시도하지 않고 바로 알립니다.

### Claude Code 연구
- **연구 주기:** **Claude 연구·승인**에서 검색, 자료 전송, 계획 잠금을 확인합니다. 공개 arXiv 논문은 자동으로 내려받아 등록하고, 그 논문의 페이지 읽기와 연구 주기 상태 읽기는 승인 없이 진행합니다. [MCP 사용 안내](services/mcp/README.md)
- **기술 재현 주기:** `/research reproduce 주제`. [기술 재현과 승인 안내](services/mcp/README.md#학술-연구와-기술-재현)
- **스킬·프롬프트 개선:** [개선 검토 안내](services/mcp/README.md#스킬프롬프트-개선-검토)
- **승인된 계획 자동 실행:** 잠금 승인 이후 Claude가 실행을 시작하고, 수치 요약 공유를 켜면 완료 뒤 보고서를 제출합니다.
- **격리된 학습 실험:** `./scripts/setup_research_runtime.ps1`로 Docker CPU PyTorch 이미지를 한 번 설치합니다.

### 보관과 연결
- **휴지통 영구 삭제:** 함께 지워질 기록과 차단 사유를 먼저 보여주고 "삭제"를 입력해야 실행합니다.
- **내보내기:** BibTeX·CSL-JSON 키는 Better BibTeX 기본 규칙(예: `heDeepResidualLearning2016`)을 따릅니다.
- **백업·복원:** 복원본은 별도 폴더에 검증된 사본으로 만들어지며, `복원 보관함 열기.cmd`로 엽니다.
- **Obsidian 동기화:** `<!-- easyresearch:begin -->`~`<!-- easyresearch:end -->` 구간만 갱신합니다.

  ```powershell
  python scripts/sync_obsidian.py --project <프로젝트ID> --vault "C:\경로\내 볼트"
  ```

- **API:** 실행 중 `http://127.0.0.1:8000/docs`. 변경 요청에는 `X-EasyResearch: 1` 헤더가 필요합니다.

</details>

## 문서

- [구현 현황과 다음 작업](docs/implementation-status.md)
- [Claude Code 연구 시스템 실행 계획](docs/exec-plans/active/006-claude-code-research-system.md) · [M2 오케스트레이션과 AX](docs/research/claude-m2-orchestration-and-ax.md)
- [연구 자동화·에이전트 조사](docs/research/auto-research-landscape.md) · [2026-11-27 자동 연구 조사](docs/research/automated-research-update-2026-11-27.md)
- [PDF 읽기와 원문 근거 설계](docs/pdf-reading-and-evidence-design.md) · [PDF 품질 평가](docs/pdf-quality-scan-and-parser-comparison.md)
- [기능 평가와 구현 설계](docs/research-assistant-feasibility-and-implementation.md) · [구현 우선순위와 레퍼런스 조사](docs/implementation-decisions-and-reference-review.md)
