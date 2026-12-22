import {mountResearchImprovements} from '/assets/research-improvements.js';
import {experimentFailureMessage, mountResearchExperiment} from '/assets/research-experiment.js';
import {mountResearchManuscript} from '/assets/research-manuscript.js';

const APPROVALS = '/api/research-approvals';
const BULK_ACTIONS = new Set(['search_literature', 'get_related']);
const CYCLES = '/api/research-cycles';
const GATE_POLICY = '/api/research-gate-policy';
const PAGE_SIZE = 20;
const statusLabel = {
  approval_required: '확인 필요', approved: '승인됨', running: '전송 중', expired: '만료됨',
  consumed: '처리됨', denied: '거절됨', active: '진행 중', paused: '일시 정지',
  completed: '완료', failed: '실패', cancelled: '취소',
  interrupted: '중단됨',
  ready: '다음 작업 가능', awaiting_approval: '단계 승인 대기', needs_review: '사용자 검토 필요',
};

const stageLabel = {
  planning: '연구 계획', literature_search: '문헌 탐색', close_reading: '정밀 읽기',
  hypothesis: '가설', verification: '검증', contribution: '기여 확정',
  experiment_plan: '실험 계획', report: '보고', lessons: '교훈',
};
const label = status => statusLabel[status] || status;
const displayTime = timestamp => new Date(timestamp).toLocaleString('ko-KR');
const gateLabels = {
  research_plan: '연구 계획', hypothesis_list: '가설 목록', rollback_after_reject: '탈락 후 되돌리기',
  contribution_confirmation: '기여 확정', lesson_append: '교훈 추가',
};
const approvalGateLabel = gate => gate === 'experiment_plan_lock' ? '실험 계획 잠금' : gateLabels[gate] || stageLabel[gate] || gate;
const artifactLabels = {
  queries: '문헌 검색어', counter_search_queries: '반증 검색어', summary: '기여 요약',
  hypothesis: '가설', claim: '주장', evidence_ids: '근거 ID', metric: '지표', metrics: '지표',
  threshold: '한도', reason_code: '사유 코드', note: '검토 메모', pattern: '실패 유형', lesson: '교훈',
  baseline: '비교 기준', data: '데이터', expected_results: '예상 결과', failure_criteria: '실패 조건',
};

function artifactSummary(artifact) {
  if (!artifact) return [];
  const split = artifact.method_protocol?.split?.per_seed?.[0];
  const rows = Object.entries(artifactLabels).flatMap(([key, title]) => {
    const value = (artifact.plan || artifact)[key];
    const shown = Array.isArray(value) ? value.join(' · ') : value;
    return shown === undefined || shown === '' ? [] : [[key === 'data' && split ? '제안서의 데이터 설명' : title, shown]];
  });
  if (Array.isArray(artifact.hypotheses)) {
    for (const [index, hypothesis] of artifact.hypotheses.entries()) {
      rows.push([`가설 ${index + 1}`, hypothesis.claim],
        ['지표와 한도', `${hypothesis.metric} · ${hypothesis.threshold}`], ['근거 ID', hypothesis.evidence_ids.join(' · ')]);
    }
  }
  if (artifact.route_to) rows.push(['되돌아갈 단계', stageLabel[artifact.route_to] || artifact.route_to]);
  const execution = artifact.plan?.execution;
  if (execution) {
    const genericMetric = execution.kind === 'cpu_docker_metric_v1';
    const mode = genericMetric ? 'Docker CPU · 지정 지표' :
      execution.kind === 'cpu_docker_predictions_v1' ? 'Docker CPU' : '고정 CPU 기준선';
    const inputCount = Array.isArray(execution.values)
      ? `${execution.values.length}개 입력`
      : `${Object.keys(execution.data || {}).length}개 입력 필드`;
    rows.push(['실험 실행', `${mode} · ${inputCount} · 시드 ${execution.seeds.join(', ')}`]);
    if (genericMetric) {
      rows.push(['측정 지표', `${execution.metric_name} · ${execution.metric_direction === 'higher_is_better' ? '높을수록 좋음' : '낮을수록 좋음'}`],
        ['지표 한도', execution.metric_threshold]);
    } else {
      rows.push(['평균 RMSE 한도', execution.max_test_rmse]);
    }
  }
  if (split) {
    rows.push(['실제 데이터 분할', `시드별로 행을 섞은 후 앞 ${split.train_count}개는 학습, 나머지 ${split.test_count}개는 평가에 사용`]);
  }
  return rows;
}

const nextLabels = {
  approval: '단계 제안 확인', review: '재계획 또는 종료 결정', resume: '일시 정지한 연구 재개',
  experiment: '잠금 계획 실험 실행', experiment_running: '실험 실행 중',
  experiment_unavailable: '실험 기록과 잠금 계획 확인', agent: '에이전트가 진행할 차례',
  experiment_auto: 'Claude가 승인된 실험을 실행할 차례',
  done: '연구 종료', manual: '수동 관리 주기', workflow_unavailable: '연구 상태 확인 필요',
};
const actorLabels = {user: '사용자', agent: '연구 에이전트', system: 'EasyResearch'};

export async function showClaudeResearch({api, post, esc, $, heading}, approvalId = null, cycleId = null, onCycleSelect = null) {
  $('#content').innerHTML = heading('Claude 연구·승인', '연구 주기 기록과 외부 전송 요청을 확인합니다.') + `
    <div id="claude-research" class="claude-research">
      <section class="card card-pad" aria-labelledby="transfer-heading">
        <div class="claude-section-head">
          <h2 id="transfer-heading">전송 요청</h2>
          <button type="button" class="secondary" id="transfers-refresh">요청 새로고침</button>
        </div>
        <p>받는 곳과 전송할 내용을 확인하고 결정하세요. 승인된 요청은 한 번 실행할 수 있습니다.</p>
        <p id="transfers-status" role="status"></p>
        <ul class="claude-item-list" id="transfers-list"></ul>
        <div class="actions" id="transfers-bulk"></div>
        <div id="transfer-detail"></div>
      </section>
      <section class="card card-pad" aria-labelledby="cycle-heading">
        <div class="claude-section-head">
          <h2 id="cycle-heading">연구 주기</h2>
          <button type="button" class="secondary" id="cycles-refresh">주기 새로고침</button>
        </div>
        <label for="cycle-action-filter">다음 행동으로 보기</label>
        <select id="cycle-action-filter">
          <option value="">전체 주기</option><option value="mine">내 확인 필요</option>
          <option value="experiment">실험 실행 필요</option><option value="agent">에이전트 차례</option>
        </select>
        <p id="cycles-status" role="status"></p>
        <ul class="claude-item-list" id="cycles-list"></ul>
        <div class="actions" id="cycles-pages"></div>
        <div id="cycle-detail"></div>
      </section>
      <section class="card card-pad" id="research-improvements" aria-labelledby="improvements-title"></section>
      <section class="card card-pad" aria-labelledby="claude-policy-title">
        <h2 id="claude-policy-title">확인 정책</h2>
        <p>새 연구 주기를 시작할 때 저장된 정책을 적용합니다.</p>
        <h3>항상 확인하는 항목</h3>
        <ul>
          <li>외부 전송</li>
          <li>실험 계획 잠금</li>
          <li>스킬·프롬프트 변경</li>
        </ul>
        <p id="claude-policy-status" role="status"></p>
        <div id="claude-policy"></div>
      </section>
    </div>`;

  const root = $('#claude-research');
  const node = selector => $(selector, root);
  const transfers = node('#transfers-list');
  const preview = node('#transfer-detail');
  const transferStatus = node('#transfers-status');
  const cycles = node('#cycles-list');
  const cycleDetail = node('#cycle-detail');
  const cycleStatus = node('#cycles-status');
  const improvements = mountResearchImprovements({api, post, esc}, node('#research-improvements'));
  let transferListVersion = 0;
  let selectedTransferId = null;
  let previewVersion = 0;
  let cycleListVersion = 0;
  let cycleVersion = 0;
  let selectedCycleId = cycleId;
  let cycleLoadFailed = false;
  let reviewRetry = null;
  let steeringRetry = null;
  let cyclePage = 0;
  const actionFilter = node('#cycle-action-filter');

  async function loadTransfers(message) {
    const version = ++transferListVersion;
    const button = node('#transfers-refresh');
    button.disabled = true;
    try {
      const {requests} = await api(APPROVALS);
      if (!root.isConnected || version !== transferListVersion) return;
      transfers.innerHTML = requests.map(item => `<li><button type="button" class="secondary"
        data-transfer="${esc(item.request_id)}">${esc(item.tool)} · ${esc(label(item.status))}</button>
        <span>${esc(item.request_id.slice(0, 8))} · ${esc(displayTime(item.created_at))}</span></li>`).join('');
      transferStatus.textContent = message || (requests.length ? `전송 요청 ${requests.length}개` : '대기 중인 요청이 없습니다.');
      const searches = requests.filter(item => item.status === 'approval_required' && BULK_ACTIONS.has(item.action));
      node('#transfers-bulk').innerHTML = searches.length > 1
        ? `<button type="button" class="secondary" id="transfers-bulk-open">외부 검색 ${searches.length}건 모아 보기</button>` : '';
      if (searches.length > 1) node('#transfers-bulk-open').onclick = () => openBulk(searches.map(item => item.request_id));
    } catch {
      if (root.isConnected && version === transferListVersion) transferStatus.textContent = '전송 요청을 불러오지 못했습니다. 새로고침하세요.';
    } finally {
      if (root.isConnected && version === transferListVersion) button.disabled = false;
    }
  }

  async function openPreview(id, {focus = true} = {}) {
    selectedTransferId = id;
    const version = ++previewVersion;
    preview.textContent = '전송 내용을 불러오는 중입니다.';
    try {
      const item = await api(`${APPROVALS}/${encodeURIComponent(id)}`);
      if (!root.isConnected || version !== previewVersion) return;
      preview.innerHTML = `<section class="claude-detail" aria-labelledby="preview-title">
        <h3 id="preview-title" tabindex="-1">전송 내용 미리보기</h3>
        <dl>
          <dt>요청 ID</dt><dd><code>${esc(item.request_id)}</code></dd>
          <dt>받는 곳</dt><dd>${esc(item.destination)}</dd>
          <dt>상태</dt><dd>${esc(label(item.status))}</dd>
          <dt>만료</dt><dd>${esc(displayTime(item.expires_at))}</dd>
          ${item.local_scope ? `<dt>로컬 조회 조건</dt><dd>${Object.entries(item.local_scope).map(([key, value]) =>
            `<div>${esc(({q: '검색어', status: '읽기 상태', paper_id: '논문 ID'})[key] || key)} <code>${esc(value)}</code></div>`).join('')}</dd>` : ''}
          ${item.hash ? `<dt>미리보기 SHA-256</dt><dd><code>${esc(item.hash)}</code></dd>` : ''}
        </dl>
        ${item.status === 'approved' ? '<p>전송을 승인했습니다. 요청을 만든 연구 세션에서 같은 요청을 이어가세요.</p>' : ''}
        ${item.preview === undefined ? '' : `<pre tabindex="0" aria-label="전송할 내용">${esc(item.preview)}</pre>`}
        ${item.status !== 'approval_required' ? '' : `<div class="actions">
          <button type="button" class="secondary" data-decision="reject">거절</button>
          <button type="button" class="primary" data-decision="approve">전송 승인</button>
        </div>`}
      </section>`;
      if (focus) node('#preview-title').focus();
      preview.querySelectorAll('[data-decision]').forEach(button => {
        button.onclick = () => decide(item, button.dataset.decision, version);
      });
    } catch {
      if (version === previewVersion) preview.textContent = '전송 요청을 열 수 없습니다. 목록을 새로고침하세요.';
    }
  }

  // Public literature searches only: every preview is shown in full before one approval covers them.
  // Each decision still sends the hash of the exact preview displayed here.
  async function openBulk(ids) {
    selectedTransferId = null;
    const version = ++previewVersion;
    preview.textContent = '검색 요청 내용을 불러오는 중입니다.';
    let items;
    try {
      items = (await Promise.all(ids.map(id => api(`${APPROVALS}/${encodeURIComponent(id)}`))))
        .filter(item => item.status === 'approval_required' && BULK_ACTIONS.has(item.action) && item.hash);
    } catch {
      if (version === previewVersion) preview.textContent = '검색 요청을 불러오지 못했습니다. 목록을 새로고침하세요.';
      return;
    }
    if (!root.isConnected || version !== previewVersion) return;
    if (!items.length) { preview.textContent = '승인할 검색 요청이 없습니다.'; return; }
    preview.innerHTML = `<section class="claude-detail" aria-labelledby="bulk-title">
      <h3 id="bulk-title" tabindex="-1">외부 검색 ${items.length}건 한꺼번에 검토</h3>
      <p>아래 요청은 공개 문헌 검색어만 OpenAlex로 보냅니다. 받는 곳과 전송 내용을 모두 확인한 뒤 결정하세요. 개인 자료를 보내는 요청은 여기에 포함되지 않습니다.</p>
      <ol class="claude-bulk-list">${items.map(item => `<li>
        <div><code>${esc(item.request_id.slice(0, 8))}</code> · ${esc(item.tool)} · 만료 ${esc(displayTime(item.expires_at))}</div>
        <div>받는 곳: ${esc(item.destination)}</div>
        <details><summary>전송할 내용</summary><pre tabindex="0">${esc(item.preview)}</pre></details>
      </li>`).join('')}</ol>
      <div class="actions">
        <button type="button" class="secondary" data-bulk="reject">모두 거절</button>
        <button type="button" class="primary" data-bulk="approve">${items.length}건 모두 승인</button>
      </div>
      <p id="bulk-status" role="status"></p>
    </section>`;
    node('#bulk-title').focus();
    preview.querySelectorAll('[data-bulk]').forEach(button => {
      button.onclick = async () => {
        const decision = button.dataset.bulk;
        preview.querySelectorAll('[data-bulk]').forEach(b => { b.disabled = true; });
        let done = 0;
        const failed = [];
        for (const item of items) {
          try {
            await post(`${APPROVALS}/${encodeURIComponent(item.request_id)}/decision`, {hash: item.hash, decision});
            done += 1;
          } catch {
            failed.push(item.request_id.slice(0, 8));
          }
        }
        if (!root.isConnected) return;
        const verb = decision === 'approve' ? '승인' : '거절';
        const summary = `${done}건을 ${verb}했습니다.` + (failed.length ? ` ${failed.length}건은 바뀌었거나 만료되어 처리하지 못했습니다: ${failed.join(', ')}` : '');
        node('#bulk-status').textContent = summary;
        await loadTransfers(summary);
      };
    });
  }

  async function decide(item, decision, version) {
    const buttons = [...preview.querySelectorAll('[data-decision]')];
    buttons.forEach(button => { button.disabled = true; });
    try {
      await post(`${APPROVALS}/${encodeURIComponent(item.request_id)}/decision`, {hash: item.hash, decision});
      if (!root.isConnected || version !== previewVersion) return;
      await Promise.all([
        loadTransfers(decision === 'approve' ? '전송을 승인했습니다.' : '요청을 거절했습니다.'),
        openPreview(item.request_id),
      ]);
    } catch {
      if (version === previewVersion) {
        transferStatus.textContent = '결정을 기록할 수 없습니다. 요청을 다시 열어 상태를 확인하세요.';
        buttons.forEach(button => { button.disabled = false; });
      }
    }
  }

  function pagination(parent, offset, total, move) {
    parent.innerHTML = '';
    for (const [title, next] of [['이전', offset - PAGE_SIZE], ['다음', offset + PAGE_SIZE]]) {
      if (next < 0 || next >= total) continue;
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'secondary';
      button.textContent = title;
      button.onclick = () => move(next);
      parent.append(button);
    }
  }

  async function loadCycles(offset = 0) {
    const version = ++cycleListVersion;
    const button = node('#cycles-refresh');
    button.disabled = true;
    try {
      const filter = actionFilter?.value;
      const query = `limit=${PAGE_SIZE}&offset=${offset}&include_next_action=true${filter ? `&next_filter=${encodeURIComponent(filter)}` : ''}`;
      const result = await api(`${CYCLES}?${query}`);
      if (!root.isConnected || version !== cycleListVersion) return;
      if (offset && offset >= result.total) return loadCycles(Math.max(0, Math.floor((result.total - 1) / PAGE_SIZE) * PAGE_SIZE));
      cyclePage = offset;
      cycles.innerHTML = result.items.map(item => `<li>
        <button type="button" class="secondary" data-cycle="${esc(item.id)}"
          ${item.id === selectedCycleId ? 'aria-current="true"' : ''}>${esc(item.topic)}</button>
        <span>${esc(item.next_action?.kind === 'done' ? label(item.status) : nextLabels[item.next_action?.kind] || label(item.status))}${item.next_action?.kind === 'agent'
          ? ` · ${esc(stageLabel[item.next_action.stage] || '')}` : ''} · ${esc(item.id.slice(0, 8))}</span>
        </li>`).join('');
      cycleStatus.textContent = result.total ? `연구 주기 ${result.total}개` : filter
        ? '이 행동을 기다리는 연구 주기가 없습니다.' : '저장된 연구 주기가 없습니다.';
      pagination(node('#cycles-pages'), offset, result.total, loadCycles);
    } catch {
      if (root.isConnected && version === cycleListVersion) {
        cycleStatus.textContent = '목록을 갱신하지 못했습니다. 기존 목록을 표시하고 있습니다.';
      }
    } finally {
      if (root.isConnected && version === cycleListVersion) button.disabled = false;
    }
  }

  async function loadExperimentAutomation(path, version) {
    const target = node('#cycle-experiment-automation');
    if (!target) return;
    target.textContent = '실험 자동 실행 설정을 불러오는 중입니다.';
    try {
      const policy = await api(`${path}/experiment-automation`);
      if (!root.isConnected || version !== cycleVersion) return;
      target.innerHTML = `<section aria-labelledby="experiment-automation-title">
        <h5 id="experiment-automation-title">실험 실행 정책</h5>
        <form data-experiment-automation>
          <p><label><input type="checkbox" name="enabled"> 승인된 고정 계획 자동 실행</label></p>
          <div data-receipt-sharing>
            <p><label><input type="checkbox" name="share_receipts"> 실행 영수증 공유</label></p>
            <p>공유 항목은 실행 ID, 상태, 수치 지표, 승인된 계획의 해시입니다. 코드·데이터·문서 내용은 포함하지 않습니다.</p>
          </div>
          <button type="submit" class="secondary">실행 정책 저장</button>
          <p role="status" data-experiment-automation-status></p>
        </form>
      </section>`;
      const form = target.querySelector('[data-experiment-automation]');
      const enabled = form.elements.enabled;
      const shareReceipts = form.elements.share_receipts;
      const sharing = target.querySelector('[data-receipt-sharing]');
      const status = target.querySelector('[data-experiment-automation-status]');
      enabled.checked = policy.enabled === true;
      shareReceipts.checked = policy.share_receipts === true;
      shareReceipts.disabled = !enabled.checked;
      sharing.hidden = !enabled.checked;
      enabled.onchange = () => {
        shareReceipts.disabled = !enabled.checked;
        sharing.hidden = !enabled.checked;
      };
      form.onsubmit = async event => {
        event.preventDefault();
        const save = form.querySelector('button[type="submit"]');
        save.disabled = true;
        status.textContent = '실행 정책을 저장하고 있습니다.';
        const body = {enabled: enabled.checked};
        if (enabled.checked) body.share_receipts = shareReceipts.checked;
        try {
          const updated = await api(`${path}/experiment-automation`, {
            method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body),
          });
          if (!root.isConnected || version !== cycleVersion) return;
          enabled.checked = updated.enabled === true;
          shareReceipts.checked = updated.share_receipts === true;
          shareReceipts.disabled = !enabled.checked;
          sharing.hidden = !enabled.checked;
          status.textContent = enabled.checked
            ? '승인된 계획의 자동 실행 정책을 저장했습니다.' : '자동 실행을 끄고 저장했습니다.';
        } catch (error) {
          if (!root.isConnected || version !== cycleVersion) return;
          status.textContent = `실행 정책을 저장하지 못했습니다 (${error?.message || '서버에 연결할 수 없습니다.'}).`;
        } finally {
          if (save.isConnected) save.disabled = false;
        }
      };
    } catch {
      if (root.isConnected && version === cycleVersion) {
        target.textContent = '실험 자동 실행 정책을 불러오지 못했습니다. 새로고침 후 다시 확인하세요.';
      }
    }
  }

  async function loadCycle(id, offset = 0) {
    const version = ++cycleVersion;
    cycleLoadFailed = false;
    cycleDetail.textContent = '연구 주기를 불러오는 중입니다.';
    try {
      const path = `${CYCLES}/${encodeURIComponent(id)}`;
      const [cycleResult, workflowResult] = await Promise.allSettled([
        api(`${path}?limit=${PAGE_SIZE}&offset=${offset}`), api(`${path}/workflow`),
      ]);
      if (!root.isConnected || version !== cycleVersion) return;
      if (cycleResult.status === 'rejected') throw cycleResult.reason;
      const result = cycleResult.value;
      const workflow = workflowResult.status === 'fulfilled' ? workflowResult.value : null;
      const {cycle, events} = result;
      cycleDetail.innerHTML = `<section class="claude-detail" aria-labelledby="cycle-detail-title">
        <h3 id="cycle-detail-title" tabindex="-1">${esc(cycle.topic)}</h3>
        <p>주기 ID <code>${esc(cycle.id)}</code></p>
        <p><button type="button" class="secondary" data-improve-cycle>이 주기로 개선안 만들기</button></p>
        ${workflow?.state ? '' : `<p>${esc(label(cycle.status))} · ${esc(stageLabel[cycle.current_stage] || cycle.current_stage)} · 리비전 ${esc(cycle.revision)}</p>`}
        <div id="cycle-workflow">${workflowResult.status === 'rejected' ? `<p role="status">자동 연구 단계 상태를 불러오지 못했습니다. 다시 확인하세요.
          <button type="button" class="secondary" data-cycle-workflow-retry>단계 다시 불러오기</button></p>` : ''}</div>
        <div id="cycle-experiment-automation"></div>
        <div id="cycle-experiment"></div>
        ${workflow?.state?.artifacts?.report ? '<div id="cycle-manuscript"></div>' : ''}
        ${events.length ? `<ol start="${offset + 1}">${events.map(event => `<li><details>
          <summary>${esc(event.stage)} · ${esc(event.kind)}</summary>
          <pre tabindex="0" aria-label="단계 산출물">${esc(JSON.stringify(event.artifact, null, 2))}</pre>
        </details></li>`).join('')}</ol>` : '<p>저장된 단계가 없습니다.</p>'}
        <div id="events-pages" class="actions"></div>
      </section>`;
      pagination(node('#events-pages'), offset, result.total, next => loadCycle(id, next));
      node('[data-improve-cycle]').onclick = () => improvements.selectCycle(cycle.id);
      const workflowRetry = node('[data-cycle-workflow-retry]');
      if (workflowRetry) workflowRetry.onclick = () => loadCycle(id, offset);
      if (workflow?.state) renderWorkflow(path, workflow.state, version, id, offset, events, workflow.next_action);
      if (workflow?.state) void loadExperimentAutomation(path, version);
      let handoffRefresh = 0;
      const refreshHandoff = async () => {
        if (!workflow?.state || version !== cycleVersion || !root.isConnected) return;
        const update = ++handoffRefresh;
        try {
          const current = await api(`${path}/workflow`);
          if (version !== cycleVersion || update !== handoffRefresh || !root.isConnected) return;
          if (current.state?.revision !== workflow.state.revision) {
            await Promise.all([loadCycle(id, offset), loadCycles(cyclePage)]);
          } else {
            renderHandoff(id, current.next_action, current.state);
            await loadCycles(cyclePage);
          }
        } catch {
          if (version === cycleVersion && update === handoffRefresh) {
            const message = node('#research-handoff-status');
            if (message) message.textContent = '다음 행동을 갱신하지 못했습니다. 단계 새로고침으로 다시 확인하세요.';
          }
        }
      };
      const experiment = mountResearchExperiment({api, post, esc, onChange: refreshHandoff}, node('#cycle-experiment'), path);
      if (workflow?.next_action?.kind === 'experiment_running') void Promise.resolve(experiment).then(refreshHandoff);
      const manuscript = node('#cycle-manuscript');
      if (manuscript) mountResearchManuscript({api}, manuscript, path);
      node('#cycle-detail-title').focus();
    } catch {
      if (version === cycleVersion) {
        cycleLoadFailed = true;
        cycleDetail.textContent = '연구 주기 상세를 불러오지 못했습니다.';
      }
    }
  }

  function selectCycle(id) {
    if (id === selectedCycleId) {
      if (cycleLoadFailed) void loadCycle(id);
      return;
    }
    selectedCycleId = id;
    cycleLoadFailed = false;
    cycles.querySelector('[aria-current="true"]')?.removeAttribute('aria-current');
    for (const button of cycles.querySelectorAll('[data-cycle]')) {
      if (button.dataset.cycle === id) button.setAttribute('aria-current', 'true');
    }
    onCycleSelect?.(id);
    void loadCycle(id);
  }

  function renderHandoff(id, action, workflow) {
    const target = node('#research-handoff');
    if (!target || !action || !Object.hasOwn(nextLabels, action.kind)) return;
    const copyCommand = action.actor === 'agent' && /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(id);
    const command = `/research resume ${id}`;
    const step = action.kind === 'agent' && action.stage === 'report'
      ? '저장된 연구 기록으로 보고 이어가기'
      : nextLabels[action.kind];
    target.innerHTML = `<h5>다음 행동</h5>
      <p>${actorLabels[action.actor] ? `<strong>${esc(actorLabels[action.actor])}</strong> · ` : ''}${esc(step)}
      ${action.kind === 'agent' && stageLabel[workflow.stage] ? ` · ${esc(stageLabel[workflow.stage])}` : ''}</p>
      ${['experiment', 'experiment_unavailable'].includes(action.kind) ? '<button type="button" class="secondary" data-jump-experiment>실험 영역으로 이동</button>' : ''}
      ${copyCommand ? `<div class="research-handoff-command"><label for="research-resume-command">새 세션에서 이어가기</label>
        <input id="research-resume-command" type="text" readonly value="${esc(command)}">
        <button type="button" class="secondary" data-copy-resume>재개 명령 복사</button></div>` : ''}
      <p id="research-handoff-status" role="status"></p>`;
    const jump = target.querySelector('[data-jump-experiment]');
    if (jump) jump.onclick = () => node('#experiment-run-title')?.focus();
    const copy = target.querySelector('[data-copy-resume]');
    if (copy) copy.onclick = async () => {
      const message = target.querySelector('#research-handoff-status');
      try {
        await navigator.clipboard.writeText(command);
        if (message.isConnected) message.textContent = '재개 명령을 복사했습니다.';
      } catch {
        if (!message.isConnected) return;
        const input = target.querySelector('#research-resume-command');
        input.focus();
        input.select();
        message.textContent = '선택한 재개 명령을 직접 복사하세요.';
      }
    };
  }

  function renderWorkflow(path, workflow, version, id, offset, events, nextAction) {
    const target = node('#cycle-workflow');
    const {phase, stage, pending, revision, last_result: result} = workflow;
    const reasonCodes = result?.reason_codes?.join(', ') || result?.reason_code;
    const reasonText = result?.message || result?.note;
    const report = workflow.artifacts?.report?.summary;
    const reportedRun = workflow.artifacts?.report?.run;
    const repeatedRun = workflow.artifacts?.report?.repeat_run;
    const reportedMetric = reportedRun?.evaluation?.metric || 'test_rmse';
    const reportedMetricValue = reportedRun?.metrics?.[reportedMetric];
    const reportedMetricLabel = reportedMetric === 'test_rmse' ? 'RMSE' : reportedMetric;
    const iterations = workflow.artifacts?.experiment_iterations || [];
    const comparison = workflow.artifacts?.report?.comparison;
    const reproduction = workflow.track === 'reproduction';
    const verificationIssues = Array.isArray(result?.verification_issues) ? result.verification_issues : [];
    const reportedFailure = experimentFailureMessage(reportedRun?.reason);
    const canPause = phase === 'ready' || phase === 'awaiting_approval';
    const canDecide = pending && phase === 'awaiting_approval';
    const reviewNeeded = phase === 'needs_review';
    const canSteer = !['completed', 'cancelled'].includes(phase);
    const pausedForReview = phase === 'paused' && workflow.paused_from === 'needs_review';
    const canRestart = !reviewNeeded && !pausedForReview && !workflow.artifacts?.experiment_plan;
    const operatorInstructions = Array.isArray(workflow.operator_instructions) ? workflow.operator_instructions : [];
    const latestInstruction = operatorInstructions.at(-1);
    const reviewReason = result?.message || result?.note || (result?.reason_codes?.length
      ? `검증 사유 ${result.reason_codes.join(', ')}` : result?.reason_code || '자동 연구 단계에서 사용자 검토를 요청했습니다.');
    const currentAttempt = events?.find(event => event.kind === 'workflow_v1' && event.artifact?.revision === revision)?.artifact;
    const reviewEvidence = currentAttempt || workflow;
    const summary = artifactSummary(pending?.artifact);
    const reviewCode = result?.reason_codes?.join(', ') || result?.reason_code;
    target.innerHTML = `<section aria-labelledby="workflow-title">
      <h4 id="workflow-title">자동 연구 단계</h4>
      <p>${esc(stageLabel[stage] || stage)} · ${esc(label(phase))} · 리비전 ${esc(revision)}</p>
      ${reproduction ? '<p><strong>기술 재현</strong> · 같은 잠금 계획의 별도 CPU 실행 2건을 비교합니다.</p>' : ''}
      <div id="research-handoff" class="research-handoff"></div>
      ${iterations.length ? `<h5>실험 재계획 기록</h5><ol>${iterations.map(attempt =>
        `<li>${esc(attempt.analysis)} · ${esc(label(attempt.status))} · ${typeof (attempt.metric ? attempt.metric_value : attempt.test_rmse) === 'number'
          ? `평균 ${esc(attempt.metric === 'test_rmse' || !attempt.metric ? 'RMSE' : attempt.metric)} ${esc(attempt.metric ? attempt.metric_value : attempt.test_rmse)}`
          : '측정값 없음'} · <code>${esc(attempt.run_id)}</code></li>`
      ).join('')}</ol>` : ''}
      ${comparison ? `<p>${comparison.status === 'comparable' ? `이전 실행 대비 평균 ${esc(comparison.metric === 'test_rmse' || !comparison.metric ? 'RMSE' : comparison.metric)} 변화 (현재 − 이전) ${esc(comparison.delta)}`
        : comparison.status === 'conditions_changed' ? '입력 또는 시드가 달라 직접 비교할 수 없습니다.' : '완료된 측정값이 부족해 변화량을 계산할 수 없습니다.'}</p>` : ''}
      ${stage === 'verification' ? `<p>Claude 대화에서 제출 전 항목별 근거 점검을 확인할 수 있습니다. ${reproduction ? '검증 항목은 출처, 실행 조건, 반복 판정입니다.' : '학술 검증에는 C1–C7, 반증 검색, 선행 연구 비교가 필요합니다.'}</p>` : ''}
      ${reviewNeeded ? `<section aria-labelledby="human-review-title">
        <h5 id="human-review-title">사용자 검토 필요</h5>
        <p>${esc(reviewReason)}</p>
        ${reviewCode ? `<p>검증 코드 <strong>${esc(reviewCode)}</strong></p>` : ''}
        ${result?.route_to ? `<p>엔진이 제안한 다음 단계: ${esc(stageLabel[result.route_to] || label(result.route_to))}</p>` : ''}
        ${workflow.retries ? `<p>재시도 ${esc(workflow.retries.total)}회 · 이전 반려 및 실패 기록은 검토 근거로 유지됩니다.</p>` : ''}
        <details><summary>검토 근거 원문 보기</summary>
          <pre tabindex="0" aria-label="현재 엔진 상태 원문">${esc(JSON.stringify(reviewEvidence, null, 2))}</pre>
        </details>
        <p>재계획은 기존 실패·반려 서명과 정책·예산을 유지하고 새 계획 및 문헌 검색부터 진행합니다. 이전 후보는 다음 단계로 자동 전달되지 않습니다. 취소하면 이 연구 주기가 종료됩니다. 이 결정은 단계 제안 승인이나 외부 전송 승인과 별개입니다.</p>
        <form data-workflow-review>
          <label for="workflow-review-note">검토 이유와 재계획 지침</label>
          <textarea id="workflow-review-note" name="note" required maxlength="500" rows="4" aria-describedby="workflow-review-help"></textarea>
          <p id="workflow-review-help">빈 메모는 제출할 수 없습니다. 최대 500자입니다.</p>
          <div class="actions">
            <button type="submit" class="primary" name="decision" value="replan">새 계획으로 다시 시작</button>
            <button type="submit" class="secondary" name="decision" value="cancel">연구 주기 종료</button>
          </div>
          <p role="status" data-review-status></p>
        </form>
      </section>` : ''}
      ${latestInstruction ? `<section aria-labelledby="saved-steering-title">
        <h5 id="saved-steering-title">저장된 연구 지침</h5>
        <p>${esc(stageLabel[latestInstruction.applies_from_stage] || latestInstruction.applies_from_stage)} 단계부터 · ${esc(latestInstruction.mode === 'restart' ? '계획 단계에서 다시 시작' : '현재 단계 완료 뒤 적용')}</p>
        <p>${esc(latestInstruction.instruction)}</p>
      </section>` : ''}
      ${canSteer ? `<section aria-labelledby="workflow-steering-title">
        <h5 id="workflow-steering-title">연구 지침 저장</h5>
        <p>기본 지침은 현재 단계가 끝난 뒤 적용됩니다. 이 화면에서 저장한 지침은 새로고침과 재개 후에도 유지됩니다. Claude 대화에 보낸 지시는 현재 대화 차례에 반영됩니다.</p>
        <p>다시 시작은 새 계획 단계로 돌아갑니다. 잠긴 실험 계획이나 사용자 검토 상태를 변경하지 않습니다.</p>
        <form data-workflow-steering>
          <label for="workflow-steering-instruction">다음 단계에 반영할 지침</label>
          <textarea id="workflow-steering-instruction" name="instruction" required maxlength="2000" rows="4"></textarea>
          <label for="workflow-steering-mode">적용 시점</label>
          <select id="workflow-steering-mode" name="mode">
            <option value="future">현재 단계 완료 뒤 (기본값)</option>
            <option value="restart" ${canRestart ? '' : 'disabled'}>계획 단계부터 다시 시작${canRestart ? '' : ' (잠긴 계획 또는 사용자 검토 상태에서는 불가)'}</option>
          </select>
          <p>길이 제한은 2,000자입니다. 현재 단계의 제안 승인이 대기 중이면 새 지침 저장과 함께 그 승인은 무효가 됩니다.</p>
          <button type="submit" class="secondary">지침 저장</button>
          <p role="status" data-steering-status></p>
        </form>
      </section>` : ''}
      ${reasonCodes ? `<p>최근 검증 결과 <strong>${esc(reasonCodes)}</strong>${reasonText ? ` · ${esc(reasonText)}` : ''}</p>` : ''}
      ${verificationIssues.length ? `<section aria-label="검증 제출 보완 항목"><ul>${verificationIssues.map(issue =>
        `<li>${issue.criterion_id ? `<strong>${esc(issue.criterion_id)}</strong> · ` : ''}${esc(issue.message)}</li>`).join('')}</ul></section>` : ''}
      ${report ? `<details><summary>연구 보고서</summary>
        <pre tabindex="0" aria-label="연구 보고서">${esc(report)}</pre>
        ${reportedRun ? `<p>참조 실험 <code>${esc(reportedRun.run_id)}</code> · ${esc(label(reportedRun.status))}
          ${typeof reportedMetricValue === 'number' ? ` · 기록된 평균 ${esc(reportedMetricLabel)} ${esc(reportedMetricValue)}` : ''}
          ${reportedRun.evaluation?.outcome ? ` · ${esc(label(reportedRun.evaluation.outcome))}` : ''}</p>
          ${reportedRun.image_digest ? `<p>Docker CPU 이미지 <code>${esc(reportedRun.image_digest)}</code></p>` : ''}
          ${reportedFailure ? `<p>${esc(reportedFailure)}</p>` : ''}` : ''}
        ${repeatedRun ? `<p>반복 실험 <code>${esc(repeatedRun.run_id)}</code> · ${esc(label(repeatedRun.status))}</p>` : ''}
      </details>` : ''}
      ${pending ? `<h5>단계 결정 미리보기</h5>
        <dl><dt>확인 항목</dt><dd>${esc(approvalGateLabel(pending.kind))}</dd>
        <dt>승인 시 다음 단계</dt><dd>${esc(stageLabel[pending.next_stage] || label(pending.next_stage))}</dd>
        <dt>미리보기 SHA-256</dt><dd><code>${esc(pending.hash)}</code></dd></dl>
        ${summary.length ? `<h6>제안 요약</h6><dl>${summary.map(([key, value]) => `<dt>${esc(key)}</dt><dd>${esc(value)}</dd>`).join('')}</dl>` : ''}
        <details><summary>제안 원문 보기</summary>
          <pre tabindex="0" aria-label="승인할 단계 제안 원문">${esc(JSON.stringify(pending.artifact, null, 2))}</pre>
        </details>` : ''}
      <div class="actions">
        <button type="button" class="secondary" data-workflow-refresh>단계 새로고침</button>
        ${canDecide ? '<button type="button" class="secondary" data-workflow-decision="reject">단계 거절</button><button type="button" class="primary" data-workflow-decision="approve">단계 승인</button>' : ''}
        ${canPause ? '<button type="button" class="secondary" data-workflow-action="pause">연구 중단</button>' : ''}
        ${phase === 'paused' ? '<button type="button" class="primary" data-workflow-action="resume">연구 재개</button>' : ''}
      </div>
    </section>`;
    renderHandoff(id, nextAction, workflow);
    const buttons = [...target.querySelectorAll('[data-workflow-refresh], [data-workflow-decision], [data-workflow-action]')];
    for (const button of buttons) {
      button.onclick = async () => {
        if (button.hasAttribute('data-workflow-refresh')) {
          await Promise.all([loadCycle(id, offset), loadCycles(cyclePage)]);
          return;
        }
        buttons.forEach(item => { item.disabled = true; });
        const request = {operation_id: crypto.randomUUID(), expected_revision: revision};
        const decision = button.dataset.workflowDecision;
        try {
          if (decision) await post(`${path}/workflow/decision`, {...request, decision, hash: pending.hash});
          else await post(`${path}/workflow`, {...request, action: button.dataset.workflowAction});
          if (!root.isConnected || version !== cycleVersion) return;
          await Promise.all([loadCycle(id, offset), loadCycles(cyclePage)]);
          cycleStatus.textContent = '연구 단계에 결정을 기록했습니다. 다음 행동을 확인하세요.';
        } catch {
          if (!root.isConnected || version !== cycleVersion) return;
          await loadCycle(id, offset);
          cycleStatus.textContent = '결정을 적용하지 못했습니다. 최신 연구 단계를 확인하세요.';
        }
      };
    }
    const reviewForm = target.querySelector('[data-workflow-review]');
    if (reviewForm) {
      const reviewNote = reviewForm.elements.note;
      if (reviewRetry?.cycleId === id && reviewRetry.request.expected_revision === revision) {
        reviewNote.value = reviewRetry.request.note;
      }
      reviewNote.oninput = () => reviewNote.setCustomValidity('');
      reviewForm.onsubmit = async event => {
      event.preventDefault();
      const submitter = event.submitter;
      const decision = submitter?.value;
      const note = reviewNote.value.trim();
      if (!['replan', 'cancel'].includes(decision) || !note) {
        reviewNote.setCustomValidity(note ? '' : '검토 이유를 입력하세요.');
        reviewForm.reportValidity();
        return;
      }
      reviewNote.setCustomValidity('');
      const fields = {expected_revision: revision, decision, note};
      const request = reviewRetry && reviewRetry.cycleId === id
        && reviewRetry.request.expected_revision === fields.expected_revision
        && reviewRetry.request.decision === fields.decision && reviewRetry.request.note === fields.note
        ? reviewRetry.request : {operation_id: crypto.randomUUID(), ...fields};
      reviewRetry = {cycleId: id, request};
      const submitButtons = [...reviewForm.querySelectorAll('button[type="submit"]')];
      submitButtons.forEach(item => { item.disabled = true; });
      const reviewStatus = reviewForm.querySelector('[data-review-status]');
      reviewStatus.textContent = '사용자 검토 결정을 저장하고 있습니다.';
      try {
        const response = await post(`${path}/workflow/review`, request);
        if (!root.isConnected || version !== cycleVersion) return;
        reviewRetry = null;
        await Promise.all([loadCycle(id, offset), loadCycles(cyclePage)]);
        cycleStatus.textContent = response.replayed
          ? '같은 사용자 검토 요청을 다시 확인했습니다.'
          : decision === 'replan' ? '재계획을 기록했습니다. Claude는 새 문헌 검색부터 진행합니다.' : '연구 주기를 종료했습니다.';
      } catch (error) {
        if (!root.isConnected || version !== cycleVersion) return;
        const detail = error?.message || '서버에 연결할 수 없습니다.';
        reviewStatus.textContent = error?.status === 409
          ? `현재 연구 상태가 바뀌었을 수 있습니다 (${detail}). 단계 새로고침 후 확인하세요. 같은 입력으로 다시 제출하면 동일 요청 ID를 사용합니다.`
          : `검토 결정을 저장하지 못했습니다 (${detail}). 같은 입력으로 다시 제출하면 동일 요청 ID를 사용합니다.`;
      } finally {
        if (reviewForm.isConnected) submitButtons.forEach(item => { item.disabled = false; });
      }
      };
    }

    const steeringForm = target.querySelector('[data-workflow-steering]');
    if (!steeringForm) return;
    const instructionField = steeringForm.elements.instruction;
    const modeField = steeringForm.elements.mode;
    if (steeringRetry?.cycleId === id && steeringRetry.request.expected_revision === revision) {
      instructionField.value = steeringRetry.request.instruction;
      modeField.value = steeringRetry.request.mode;
    }
    instructionField.oninput = () => instructionField.setCustomValidity('');
    steeringForm.onsubmit = async event => {
      event.preventDefault();
      const instruction = instructionField.value.trim();
      const mode = modeField.value;
      if (!instruction || !['future', 'restart'].includes(mode)) {
        instructionField.setCustomValidity(instruction ? '' : '저장할 지침을 입력하세요.');
        steeringForm.reportValidity();
        return;
      }
      instructionField.setCustomValidity('');
      const fields = {expected_revision: revision, instruction, mode};
      const request = steeringRetry && steeringRetry.cycleId === id
        && steeringRetry.request.expected_revision === fields.expected_revision
        && steeringRetry.request.instruction === fields.instruction && steeringRetry.request.mode === fields.mode
        ? steeringRetry.request : {operation_id: crypto.randomUUID(), ...fields};
      steeringRetry = {cycleId: id, request};
      const save = steeringForm.querySelector('button[type="submit"]');
      const status = steeringForm.querySelector('[data-steering-status]');
      save.disabled = true;
      status.textContent = '지침을 이 연구 주기에 저장하고 있습니다.';
      try {
        const response = await post(`${path}/workflow/steering`, request);
        if (!root.isConnected || version !== cycleVersion) return;
        steeringRetry = null;
        await Promise.all([loadCycle(id, offset), loadCycles(cyclePage)]);
        cycleStatus.textContent = response.replayed
          ? '같은 저장 지침 요청을 다시 확인했습니다.'
          : mode === 'restart' ? '지침을 저장하고 계획 단계로 돌아갔습니다.' : '지침을 저장했습니다. 현재 단계가 끝난 뒤 적용됩니다.';
      } catch (error) {
        if (!root.isConnected || version !== cycleVersion) return;
        const detail = error?.message || '서버에 연결할 수 없습니다.';
        status.textContent = error?.status === 409
          ? `현재 연구 상태가 바뀌었을 수 있습니다 (${detail}). 최신 단계를 새로고침한 뒤 다시 확인하세요. 같은 입력으로 다시 제출하면 동일 요청 ID를 사용합니다.`
          : `지침을 저장하지 못했습니다 (${detail}). 같은 입력으로 다시 제출하면 동일 요청 ID를 사용합니다.`;
      } finally {
        if (save.isConnected) save.disabled = false;
      }
    };
  }

  async function loadPolicy() {
    const container = node('#claude-policy');
    const status = node('#claude-policy-status');
    try {
      const policy = await api(GATE_POLICY);
      if (!root.isConnected) return;
      container.innerHTML = `<form>
        <p><label for="claude-policy-mode">기본 설정</label>
          <select id="claude-policy-mode" name="mode"><option value="careful">꼼꼼히</option>
            <option value="normal">보통</option><option value="mostly_automatic">대부분 자동</option></select></p>
        ${Object.entries(gateLabels).map(([key, caption]) => `<p><label for="gate-${key}">${caption}</label>
          <select id="gate-${key}" name="${key}"><option value="">기본값</option>
            <option value="true">확인 요청</option><option value="false">자동</option></select></p>`).join('')}
        <button class="primary" type="submit">정책 저장</button>
      </form>`;
      const form = $('form', container);
      form.elements.mode.value = policy.mode;
      for (const key of Object.keys(gateLabels)) {
        form.elements[key].value = key in policy.overrides ? String(policy.overrides[key]) : '';
      }
      form.onsubmit = async event => {
        event.preventDefault();
        const save = $('button[type="submit"]', form);
        save.disabled = true;
        const overrides = Object.fromEntries(Object.keys(gateLabels)
          .map(key => [key, form.elements[key].value]).filter(([, value]) => value)
          .map(([key, value]) => [key, value === 'true']));
        try {
          const updated = await api(GATE_POLICY, {
            method: 'PUT', headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({mode: form.elements.mode.value, overrides, expected_revision: policy.revision}),
          });
          policy.revision = updated.revision;
          status.textContent = '확인 정책을 저장했습니다.';
        } catch (error) {
          status.textContent = error.status === 409
            ? '다른 창에서 정책이 바뀌었습니다. 현재 설정을 다시 불러왔습니다.' : '정책을 저장하지 못했습니다.';
          if (error.status === 409) await loadPolicy();
        } finally {
          save.disabled = false;
          if (save.isConnected) save.focus();
        }
      };
    } catch {
      status.textContent = '확인 정책을 불러오지 못했습니다.';
    }
  }

  transfers.addEventListener('click', event => {
    const item = event.target.closest('[data-transfer]');
    if (item) openPreview(item.dataset.transfer);
  });
  cycles.addEventListener('click', event => {
    const item = event.target.closest('[data-cycle]');
    if (item) selectCycle(item.dataset.cycle);
  });
  node('#transfers-refresh').onclick = () => Promise.all([
    loadTransfers(), selectedTransferId && openPreview(selectedTransferId, {focus: false}),
  ]);
  node('#cycles-refresh').onclick = () => loadCycles(cyclePage);
  if (actionFilter) actionFilter.onchange = () => loadCycles();
  await Promise.all([loadTransfers(), loadCycles(), loadPolicy(), improvements.refresh(), approvalId && openPreview(approvalId), cycleId && loadCycle(cycleId)]);
}
