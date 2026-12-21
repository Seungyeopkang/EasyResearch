# EasyResearch MCP 서버 (읽기 도구 + 초안 쓰기 도구)

로컬 EasyResearch API를 MCP 도구로 노출합니다. 프로젝트 연결은 OpenAlex 요청과 로컬 자료의 전달을 승인 대기로 등록하고, 메인 총괄이 승인된 결과를 한 번 가져옵니다. 연구 주기와 실험 계획은 로컬 기록으로 저장됩니다.

기존 독립 연결은 `http://127.0.0.1:8000`으로 GET 조회와 논문 정리·연결·갭 후보 POST를 보냅니다. 초안은 `origin: "agent"`로 저장합니다. PDF와 연구 산출물의 자유 텍스트는 신뢰하지 않는 데이터로 표시합니다.

## 설치

`mcp` 1.27.2에는 Python 3.10 이상이 필요합니다. 앱 환경과 분리된 가상환경에 설치하세요. MCP 서버는 표준 라이브러리 HTTP로 앱에 접속합니다.

```powershell
python -m venv services\mcp\.venv
services\mcp\.venv\Scripts\python -m pip install -r services\mcp\requirements.txt
```

앱의 `python`이 3.9라면 첫 명령에 Python 3.10 이상의 실행 파일 경로를 사용합니다. 다른 환경에 같은 버전의 `mcp`가 설치되어 있으면 `EASYRESEARCH_MCP_PYTHON`에 해당 Python의 경로를 지정할 수 있습니다.

## 프로젝트에서 Claude Code로 실행

프로젝트에는 `.mcp.json`, 메인 역할 `research-lead`, 서브에이전트 6개와 스킬이 포함됩니다. 프로젝트 훅의 실패 시 차단을 사용하려면 Claude Code 2.1.295 이상과 `python` 명령이 필요합니다. 프로젝트 MCP는 지정한 로컬 서재에 연결합니다. 개인 자료의 응답과 OpenAlex 검색 요청은 로컬 앱의 **Claude 연구·승인** 화면에서 검토합니다.

일반 사용은 `EasyResearch 시작.cmd`로 앱을 엽니다. 합성 서재로 검증하려면 저장소 루트에서 아래 명령으로 실행합니다.

```powershell
$env:EASYRESEARCH_DATA_DIR = Join-Path $env:TEMP ('easyresearch-claude-' + [guid]::NewGuid())
Push-Location services/api
python -m uvicorn app.main:app --host 127.0.0.1 --port 8766
Pop-Location
```

일반 연구는 저장소 루트에서 `python scripts/start_claude_research.py`로 시작합니다. 실행 중인 8000번 앱을 확인하고, 포트가 비어 있으면 로컬 앱을 시작합니다. 기존 앱과 다른 보관함을 사용할 때는 포트를 명시합니다. 예를 들어 합성 서재는 `python scripts/start_claude_research.py --port 8766`입니다. 실행 도구는 승인 화면을 열고 검증한 서재 식별값과 임시 세션 토큰을 Claude 프로세스에 전달합니다.

직접 설정할 때는 서버를 시작한 뒤 저장소 루트의 다른 PowerShell에서 대상 서재를 지정합니다.

```powershell
$env:EASYRESEARCH_CLAUDE_API_PORT = '8000' # 합성 서재는 8766
$env:EASYRESEARCH_CLAUDE_WORKSPACE_SCOPE = (Invoke-RestMethod "http://127.0.0.1:$env:EASYRESEARCH_CLAUDE_API_PORT/api/health").workspace_scope
$env:EASYRESEARCH_CLAUDE_SESSION_TOKEN = python -c "import secrets; print(secrets.token_hex(32))"
claude --agent research-lead
```

`claude`가 PATH에 없고 기본 Windows 경로에 설치되어 있다면 마지막 줄을 `& "$env:USERPROFILE/.local/bin/claude.exe" --agent research-lead`로 실행합니다.

최초 실행 시 프로젝트 MCP `easyresearch`를 승인하세요. `/mcp`에서 `.mcp.json`의 프로젝트 연결이 활성 상태인지 확인합니다. 같은 이름의 기존 독립 설정이 우선 적용된 환경에서는 저장소 루트에서 `claude --strict-mcp-config --mcp-config .mcp.json --agent research-lead`로 프로젝트 연결을 지정할 수 있습니다.

관리 연구의 검증 단계를 진행할 때는 `python scripts/start_claude_research.py`로 시작합니다. 시작 도구가 로컬 훅과 프로젝트 MCP에 같은 세션 정보를 전달합니다. 검증자의 전경 호출이 성공하면 훅이 호출 ID와 해당 주기·리비전에 묶인 확인값을 돌려줍니다. 두 번의 통과에는 서로 다른 검증 호출이 필요합니다. 직접 시작한 세션에서 확인값을 받지 못하면 시작 도구로 다시 열고 `/research resume <주기 ID>`로 이어갑니다.

공개 arXiv 논문 가져오기(`research_import_public_arxiv`)는 승인 없이 `approved`로 만들어지며 총괄이 바로 한 번 실행합니다. 공개 arXiv에서 가져온 논문의 페이지·프로필·인용 확인 읽기와 연구 주기 상태 읽기(`research_cycle_get`, `research_workflow_get`)도 승인 없이 바로 데이터를 돌려줍니다. 직접 올린 PDF, 메모 등 그 밖의 요청에서 `approval_required`가 반환되면 `review_url`로 해당 로컬 미리보기를 열어 받는 곳과 내용을 검토합니다. Claude 대화로 돌아와 결정 사실을 알려주면 총괄이 `approval_status`로 결과를 한 번 가져옵니다. 요청은 15분 뒤 만료되고 앱을 다시 시작하면 사라집니다. 세션 토큰은 새 Claude 실행마다 생성하고 터미널 명령의 출력, 문서, 환경 파일에 남기지 않습니다.

프로젝트 서버는 포트와 서재 식별값이 없거나 대상이 다르면 요청을 거절합니다. 승인 화면에는 앱에서 직접 만든 내용이 표시됩니다. 이미 Claude 대화에 입력한 텍스트는 Claude 세션에 포함됩니다. 민감한 이름을 검색어에 넣기 전에 OpenAlex로 전달할 질의를 검토하세요. [ExecPlan 006](../../docs/exec-plans/active/006-claude-code-research-system.md)

## 기존 독립 MCP 등록

기존 MCP 클라이언트와 독립적으로 사용할 때는 `--project` 없이 실행합니다. 이 방식은 `127.0.0.1:8000`의 앱을 사용하므로 클라이언트가 외부 모델로 보내는 내용을 먼저 확인해야 합니다. 아래 예시의 `C:\path\to\EasyResearch`는 저장소의 실제 경로로 바꿉니다. 프로젝트 서버를 사용하는 경우 위 프로젝트 절차를 따릅니다.

```
claude mcp add easyresearch -- "C:\path\to\EasyResearch\services\mcp\.venv\Scripts\python.exe" "C:\path\to\EasyResearch\services\mcp\easyresearch_mcp.py"
```

JSON 설정 파일을 직접 쓰는 경우:

```json
{
  "mcpServers": {
    "easyresearch": {
      "command": "C:\\path\\to\\EasyResearch\\services\\mcp\\.venv\\Scripts\\python.exe",
      "args": ["C:\\path\\to\\EasyResearch\\services\\mcp\\easyresearch_mcp.py"]
    }
  }
}
```

## 제공 도구

### 프로젝트 M3 연구 주기

`claude --agent research-lead`에서 `/research <주제>`로 관리 주기를 시작합니다. **Claude 연구·승인** 화면에서 해당 주기를 열면 현재 단계와 확인할 산출물이 표시됩니다. 승인 정책은 주기를 시작할 때 확정합니다. 자료 전송 승인은 단계 승인과 별개입니다.

`/research pause <주기 ID>` 또는 앱의 **연구 중단**으로 체크포인트를 보존합니다. 새 Claude 세션에서 `/research resume <주기 ID>`로 이어갈 수 있습니다. 앱을 다시 시작하면 보류 중인 전송 요청은 새로 만들고, 이미 기록한 단계와 단계 승인 대기는 주기에서 복구합니다.

`research_workflow_get`은 검토 후 최신 체크포인트를 반환합니다. `research_workflow_action`은 최신 리비전과 작업 ID를 받아 시작, 제출, 중단, 재개 또는 취소를 기록합니다. 단계 결정은 앱에서 합니다. 이전 수동 주기는 기존 주기 도구와 `/research-cycle`에서 다룹니다.

목록의 **다음 행동으로 보기**에서 내 확인, 실험 실행, 에이전트 차례를 찾을 수 있습니다. 주기 상세에는 다음 담당과 작업이 표시되며, 에이전트 차례에는 주기 ID가 포함된 **재개 명령 복사**를 사용할 수 있습니다. MCP의 검토된 체크포인트와 단계 작업 응답에도 다음 행동이 포함됩니다.

**사용자 검토 필요** 상태에서는 로컬 앱에 이유를 남기고 새 계획을 시작하거나 주기를 종료할 수 있습니다. 새 계획은 기존 실패 이력과 확인 정책을 유지하고 문헌 검색 계획부터 다시 검증합니다.

### 학술 연구와 기술 재현

`/research <주제>`는 학술 검증 C1–C7, 반증 검색, 가까운 선행 연구의 비교를 사용합니다. `/research reproduce <주제>`는 출처, 고정 CPU 프로토콜, 두 실행을 비교할 조건을 검토하는 새 주기를 시작합니다. 두 경로 모두 검증 작업자가 같은 자료를 독립적으로 두 번 확인하며 시작한 경로는 저장됩니다.

Claude는 실제 검증 제출 전에 `research_verification_preview`로 누락된 기준과 근거를 확인합니다. 이 점검은 리비전, 재시도, 검색 영수증을 바꾸지 않습니다. 기술 재현 프로토콜을 Claude에 전송할 때는 기존 로컬 전송 미리보기를 사용합니다.

기술 재현에서는 검증한 숫자 입력, 시드와 평균 RMSE 한도로 승인된 고정 CPU 계획을 두 번 별도로 실행합니다. 보고에 두 실행 ID와 시드별 결과가 연결됩니다. **Claude 연구·승인**에서 잠금 미리보기를 승인하고 각 실행을 시작합니다. 모델은 준비와 결과 해석을 이어가고 실행 시작 및 외부 전송 결정은 로컬 화면이 담당합니다.

### 원고 초안

저장된 보고서가 있는 관리 주기에서 **논문 초안**을 열어 검증된 페이지 근거와 기록된 실험 결과가 들어간 Markdown을 편집합니다. 편집본은 로컬 서재에 주기별로 자동 저장되며 Markdown으로 내려받을 수 있습니다. 다른 창이 먼저 저장한 경우 두 편집본을 확인할 수 있습니다. Claude에서 단락 작성을 요청하려면 `/paper-draft <주기 ID> [단락]`을 사용합니다. Claude가 체크포인트를 읽기 전에 해당 전송 미리보기를 승인합니다.

### 잠금 계획 CPU 실험

관리 연구에서 `research_experiment_plan_contract`로 계획의 필드, 타입과 제출 형식을 볼 수 있습니다. 잘못된 계획을 제출한 경우 오류 응답의 필드와 설명을 읽고 해당 항목을 수정해 다시 제출합니다.

`/research`에서 사전 검증된 지표가 `test_rmse`이면 제공한 숫자로 고정 평균 예측 기준선의 `execution` 사양을 제안할 수 있습니다. 잠긴 계획의 데이터·시드·한도·코드 해시를 **Claude 연구·승인 → 연구 주기 → 잠금 계획 CPU 실험**에서 확인하고 직접 실행합니다. 그 주기의 보고 단계에서는 저장된 실행 ID를 참조합니다. `research_experiment_runs_get`은 전송 승인 후 실행 결과와 재현 정보를 가져옵니다.

격리 CPU 실험은 `cpu_docker_predictions_v1`과 신뢰하는 로컬 Python 이미지 ID(`sha256:…`)를 사용합니다. 실행 전에 화면에서 잠긴 코드·이미지·시간 한도를 확인합니다. 코드가 표준 입력에서 `train_values`, `seed`, `test_count`를 받고 표준 출력으로 `predictions` 배열을 담은 JSON을 반환하면, 앱이 홀드아웃 값으로 RMSE를 계산합니다. Windows에서는 로컬 WSL2 Docker Linux 엔진이 필요하며, 실행 중에는 새 이미지를 다운로드하지 않습니다.

### 스킬·프롬프트 개선 검토

`/skill-eval-ab <주기 ID> [research | hypothesis-builder | verifier]`로 저장된 실패·교훈에서 개선안을 요청합니다. **Claude 연구·승인 → 스킬·프롬프트 개선**에서 같은 초안을 만들 수도 있습니다. **로컬 A/B 평가**는 설치된 Ollama의 `llama3-ko:latest`와 기본 장치 설정을 사용합니다. **CPU로 A/B 평가**는 로컬에 설치된 `gemma:2b`를 CPU에서만 실행합니다. 두 지침을 같은 합성 사례와 같은 실행 조건으로 비교하며, 결과에서 채점 가능한 응답 수와 Ollama의 입력 처리·생성 시간을 확인할 수 있습니다. CPU 평가는 요청당 90초, 전체 270초까지 기다립니다. 통과한 개선안의 지침과 평가를 확인하고 **지침 승인 및 적용**을 선택하면 다음 `/research` 실행의 스킬 또는 작업자 브리프에 반영됩니다. 적용 지침 조회(`research_approved_guidance`)는 승인된 일반 규칙만 가져옵니다.

### 프로젝트 M2 도구

- `search_literature(q, limit)`와 `get_related(work_id, direction, limit)`는 OpenAlex 요청을 준비합니다. 검색 결과의 서지정보·초록과 인용 식별자를 근거 수준과 함께 반환합니다. 빈 성공 응답과 제공자 오류를 구분합니다.
- `verify_quote(paper_id, page, quote)`는 1부터 세는 물리 페이지의 추출 텍스트를 대조합니다. 인용 구절의 일치 결과와 주장의 의미를 별도로 판단해야 합니다. `read_paper_pages`는 필요한 여러 페이지를 하나의 승인 요청으로 묶습니다.
- `research_cycle_create`, `research_cycle_list`, `research_cycle_get`, `research_cycle_append_event`는 주기와 단계를 기록합니다. 쓰기 재시도에는 같은 작업 ID와 입력값을 사용하고, 리비전 충돌 후에는 최신 기록을 다시 읽습니다.
- 실패·교훈 읽기 및 추가, 확인 정책 읽기, 실험 계획 조회 및 저장·잠금 도구가 있습니다. 실험 계획을 잠그면 해시가 고정됩니다. 승인 결정과 정책 쓰기는 로컬 앱에서 합니다.
- 학술 실험이 실패·중단되거나 사전 RMSE 한도를 넘으면 보고에 `next_experiment`로 원인과 변경안을 제출할 수 있습니다. 같은 주기에서 최대 두 번 새 계획을 승인·실행합니다. 원래 계획과 실행은 계속 조회할 수 있고, 같은 데이터·시드에 대한 두 측정값이 있으면 보고서와 원고에 변화량이 표시됩니다.

### 기존 도구

읽기 도구 (GET, `readOnlyHint: true`)

- `list_projects`: 프로젝트 목록
- `get_project_context(project_id)`: 프로젝트 맥락 (PDF 유래 텍스트 포함, 신뢰하지 않는 데이터로 감쌈)
- `search_library(project_id, query, offset)`: 보관함 검색 (감쌈)
- `get_paper_evidence(paper_id)`: 논문 근거 목록 (감쌈)
- `get_page_text(paper_id, page_index)`: 페이지 텍스트, `page_index`는 0부터 (감쌈)
- `list_library_papers(status=None, q=None)`: 보관함 논문 목록 (`GET /api/library/papers`)
- `get_paper_profile(paper_id)`: 최신 논문 정리와 이력 (감쌈)
- `get_library_graph()`: 논문 연결 그래프 (노드와 간선)
- `list_gaps(project_id=None, paper_id=None)`: 갭 후보 목록 (감쌈)
- `list_research_runs()`: 연구 루프 실행 목록
- `get_research_run(run_id)`: 실행의 단계와 현재 결과 (감쌈)

초안 쓰기 도구 (POST, `X-EasyResearch: 1` 헤더, `origin: "agent"`, `readOnlyHint: false`, `destructiveHint: false`)

- `save_paper_profile(paper_id, profile, model="")`: 논문 정리 초안을 `POST /api/papers/{id}/profile`로 저장합니다. `profile`은 `summary`, `facets`(고정된 키), `keywords`를 따릅니다. 인용 구절은 API가 저장된 페이지 텍스트와 다시 대조합니다. 응답은 감쌉니다.
- `suggest_paper_link(source_paper_id, target_paper_id, relation, note="")`: `POST /api/paper-links`로 연결을 `suggested` 상태로 만듭니다. 확정은 앱에서 합니다.
- `add_gap_candidate(paper_ids, title, description, gap_type="other", evidence=None, project_id=None)`: `POST /api/gaps`로 갭 후보를 `candidate` 상태로 만듭니다. `evidence`는 `[{paper_id, quote, page?, facet?}]` 목록입니다. 응답은 감쌉니다.

API가 오류를 반환하면 프로젝트 연결에서는 HTTP 상태만 표시합니다. 기존 독립 연결에서는 API의 `detail`을 반환합니다. 앱에 연결할 수 없으면 실행 안내를 냅니다.

읽기 도구 힌트는 신뢰할 수 있는 보장이 아닙니다. 읽기 도구 코드는 GET만 쓰고, 쓰기 도구는 위 세 경로의 POST만 씁니다. 테스트(`tests/test_easyresearch_mcp.py`)가 이 경로와 헤더를 확인합니다.

## 스킬

Claude Code용 스킬은 [설치 안내](skills/README.md)에서 확인할 수 있습니다.

## 합성 데이터 검증

저장소 루트에서 MCP 환경의 Python으로 아래 명령을 실행하면 임시 API, 도구 목록, 합성 논문 조회와 초안 저장을 확인합니다. `--api-python`에는 앱 의존성이 설치된 Python을 지정합니다.

```powershell
services/mcp/.venv/Scripts/python.exe -B scripts/check_claude_mcp.py --api-python (Get-Command python).Source
```
