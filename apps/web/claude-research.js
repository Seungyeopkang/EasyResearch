import {mountResearchImprovements} from '/assets/research-improvements.js';
import {experimentFailureMessage, mountResearchExperiment} from '/assets/research-experiment.js';
import {mountResearchManuscript} from '/assets/research-manuscript.js';

const APPROVALS = '/api/research-approvals';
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
  const rows = Object.entries(artifactLabels).flatMap(([key, title]) => {
    const value = (artifact.plan || artifact)[key];
    const shown = Array.isArray(value) ? value.join(' · ') : value;
    return shown === undefined || shown === '' ? [] : [[title, shown]];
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
    const mode = execution.kind === 'cpu_docker_predictions_v1' ? 'Docker CPU' : '고정 CPU 기준선';
    rows.push(['실험 실행', `${mode} · 입력 ${execution.values.length}개 · 시드 ${execution.seeds.join(', ')}`],
      ['평균 RMSE 한도', execution.max_test_rmse]);
  }
  return rows;
}

function nextClaudeAction(workflow) {
  const phase = workflow.phase;
  const stage = stageLabel[workflow.stage] || label(workflow.stage);
  if (phase === 'completed') return '이 연구 주기의 Claude 작업은 완료되었습니다.';
  if (phase === 'cancelled') return '취소된 연구 주기에는 Claude 작업이 없습니다.';
  if (phase === 'paused') return '연구를 재개한 뒤 현재 단계의 자료를 준비합니다.';
  if (phase === 'needs_review') return '사용자 검토 결과를 기다립니다. 재계획을 선택하면 Claude는 새 문헌 검색부터 시작합니다.';
  if (phase === 'awaiting_approval' && workflow.pending) {
    const next = stageLabel[workflow.pending.next_stage] || label(workflow.pending.next_stage);
    return `제안이 승인되면 Claude는 ${next} 단계의 자료를 준비합니다.`;
  }
  return `Claude 대화로 돌아가 ${stage} 단계를 이어가세요. 새 세션에서는 /research resume에 주기 ID를 입력하세요.`;
}

export async function showClaudeResearch({api, post, esc, $, heading}, approvalId = null, cycleId = null) {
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
        <div id="transfer-detail"></div>
      </section>
      <section class="card card-pad" aria-labelledby="cycle-heading">
        <div class="claude-section-head">
          <h2 id="cycle-heading">연구 주기</h2>
          <button type="button" class="secondary" id="cycles-refresh">주기 새로고침</button>
        </div>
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
  let previewVersion = 0;
  let cycleVersion = 0;
  let reviewRetry = null;

  async function loadTransfers(message) {
    const button = node('#transfers-refresh');
    button.disabled = true;
    try {
      const {requests} = await api(APPROVALS);
      if (!root.isConnected) return;
      transfers.innerHTML = requests.map(item => `<li><button type="button" class="secondary"
        data-transfer="${esc(item.request_id)}">${esc(item.tool)} · ${esc(label(item.status))}</button>
        <span>${esc(item.request_id.slice(0, 8))} · ${esc(displayTime(item.created_at))}</span></li>`).join('');
      transferStatus.textContent = message || (requests.length ? `전송 요청 ${requests.length}개` : '대기 중인 요청이 없습니다.');
    } catch {
      transferStatus.textContent = '전송 요청을 불러오지 못했습니다. 새로고침하세요.';
    } finally {
      button.disabled = false;
    }
  }

  async function openPreview(id) {
    const version = ++previewVersion;
    preview.textContent = '전송 내용을 불러오는 중입니다.';
    try {
      const item = await api(`${APPROVALS}/${encodeURIComponent(id)}`);
      if (!root.isConnected || version !== previewVersion) return;
      preview.innerHTML = `<section class="claude-detail" aria-labelledby="preview-title">
        <h3 id="preview-title" tabindex="-1">전송 내용 미리보기</h3>
        <dl>
          <dt>받는 곳</dt><dd>${esc(item.destination)}</dd>
          <dt>상태</dt><dd>${esc(label(item.status))}</dd>
          <dt>만료</dt><dd>${esc(displayTime(item.expires_at))}</dd>
          ${item.hash ? `<dt>미리보기 SHA-256</dt><dd><code>${esc(item.hash)}</code></dd>` : ''}
        </dl>
        ${item.preview === undefined ? '' : `<pre tabindex="0" aria-label="전송할 내용">${esc(item.preview)}</pre>`}
        ${item.status !== 'approval_required' ? '' : `<div class="actions">
          <button type="button" class="secondary" data-decision="reject">거절</button>
          <button type="button" class="primary" data-decision="approve">전송 승인</button>
        </div>`}
      </section>`;
      node('#preview-title').focus();
      preview.querySelectorAll('[data-decision]').forEach(button => {
        button.onclick = () => decide(item, button.dataset.decision, version);
      });
    } catch {
      if (version === previewVersion) preview.textContent = '전송 요청을 열 수 없습니다. 목록을 새로고침하세요.';
    }
  }

  async function decide(item, decision, version) {
    const buttons = [...preview.querySelectorAll('[data-decision]')];
    buttons.forEach(button => { button.disabled = true; });
    try {
      await post(`${APPROVALS}/${encodeURIComponent(item.request_id)}/decision`, {hash: item.hash, decision});
      if (!root.isConnected || version !== previewVersion) return;
      preview.textContent = '';
      await loadTransfers(decision === 'approve' ? '전송을 승인했습니다.' : '요청을 거절했습니다.');
      node('#transfers-refresh').focus();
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
    const button = node('#cycles-refresh');
    button.disabled = true;
    try {
      const result = await api(`${CYCLES}?limit=${PAGE_SIZE}&offset=${offset}`);
      if (!root.isConnected) return;
      cycles.innerHTML = result.items.map(item => `<li><button type="button" class="secondary"
        data-cycle="${esc(item.id)}">${esc(item.topic)}</button><span>${esc(label(item.status))} · ${esc(item.id.slice(0, 8))}</span></li>`).join('');
      cycleStatus.textContent = result.total ? `연구 주기 ${result.total}개` : '저장된 연구 주기가 없습니다.';
      pagination(node('#cycles-pages'), offset, result.total, loadCycles);
    } catch {
      cycleStatus.textContent = '연구 주기를 불러오지 못했습니다.';
    } finally {
      button.disabled = false;
    }
  }

  async function loadCycle(id, offset = 0) {
    const version = ++cycleVersion;
    cycleDetail.textContent = '연구 주기를 불러오는 중입니다.';
    try {
      const path = `${CYCLES}/${encodeURIComponent(id)}`;
      const [result, workflow] = await Promise.all([
        api(`${path}?limit=${PAGE_SIZE}&offset=${offset}`), api(`${path}/workflow`),
      ]);
      if (!root.isConnected || version !== cycleVersion) return;
      const {cycle, events} = result;
      cycleDetail.innerHTML = `<section class="claude-detail" aria-labelledby="cycle-detail-title">
        <h3 id="cycle-detail-title" tabindex="-1">${esc(cycle.topic)}</h3>
        <p>주기 ID <code>${esc(cycle.id)}</code></p>
        <p><button type="button" class="secondary" data-improve-cycle>이 주기로 개선안 만들기</button></p>
        ${workflow.state ? '' : `<p>${esc(label(cycle.status))} · ${esc(stageLabel[cycle.current_stage] || cycle.current_stage)} · 리비전 ${esc(cycle.revision)}</p>`}
        <div id="cycle-workflow"></div>
        <div id="cycle-experiment"></div>
        ${workflow.state?.artifacts?.report ? '<div id="cycle-manuscript"></div>' : ''}
        ${events.length ? `<ol start="${offset + 1}">${events.map(event => `<li><details>
          <summary>${esc(event.stage)} · ${esc(event.kind)}</summary>
          <pre tabindex="0" aria-label="단계 산출물">${esc(JSON.stringify(event.artifact, null, 2))}</pre>
        </details></li>`).join('')}</ol>` : '<p>저장된 단계가 없습니다.</p>'}
        <div id="events-pages" class="actions"></div>
      </section>`;
      pagination(node('#events-pages'), offset, result.total, next => loadCycle(id, next));
      node('[data-improve-cycle]').onclick = () => improvements.selectCycle(cycle.id);
      if (workflow.state) renderWorkflow(path, workflow.state, version, id, offset, events);
      void mountResearchExperiment({api, post, esc}, node('#cycle-experiment'), path);
      const manuscript = node('#cycle-manuscript');
      if (manuscript) mountResearchManuscript({api}, manuscript, path);
      node('#cycle-detail-title').focus();
    } catch {
      if (version === cycleVersion) cycleDetail.textContent = '연구 주기 상세를 불러오지 못했습니다.';
    }
  }

  function renderWorkflow(path, workflow, version, id, offset, events) {
    const target = node('#cycle-workflow');
    const {phase, stage, pending, revision, last_result: result} = workflow;
    const reasonCodes = result?.reason_codes?.join(', ') || result?.reason_code;
    const reasonText = result?.message || result?.note;
    const report = workflow.artifacts?.report?.summary;
    const reportedRun = workflow.artifacts?.report?.run;
    const repeatedRun = workflow.artifacts?.report?.repeat_run;
    const reproduction = workflow.track === 'reproduction';
    const verificationIssues = Array.isArray(result?.verification_issues) ? result.verification_issues : [];
    const reportedFailure = experimentFailureMessage(reportedRun?.reason);
    const canPause = phase === 'ready' || phase === 'awaiting_approval';
    const canDecide = pending && phase === 'awaiting_approval';
    const reviewNeeded = phase === 'needs_review';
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
      <p><strong>다음 Claude 동작</strong> · ${esc(nextClaudeAction(workflow))}</p>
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
      ${reasonCodes ? `<p>최근 검증 결과 <strong>${esc(reasonCodes)}</strong>${reasonText ? ` · ${esc(reasonText)}` : ''}</p>` : ''}
      ${verificationIssues.length ? `<section aria-label="검증 제출 보완 항목"><ul>${verificationIssues.map(issue =>
        `<li>${issue.criterion_id ? `<strong>${esc(issue.criterion_id)}</strong> · ` : ''}${esc(issue.message)}</li>`).join('')}</ul></section>` : ''}
      ${report ? `<details><summary>연구 보고서</summary>
        <pre tabindex="0" aria-label="연구 보고서">${esc(report)}</pre>
        ${reportedRun ? `<p>참조 실험 <code>${esc(reportedRun.run_id)}</code> · ${esc(label(reportedRun.status))}
          ${typeof reportedRun.metrics?.test_rmse === 'number' ? ` · 기록된 평균 RMSE ${esc(reportedRun.metrics.test_rmse)}` : ''}</p>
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
    const buttons = [...target.querySelectorAll('[data-workflow-refresh], [data-workflow-decision], [data-workflow-action]')];
    for (const button of buttons) {
      button.onclick = async () => {
        if (button.hasAttribute('data-workflow-refresh')) {
          await loadCycle(id, offset);
          return;
        }
        buttons.forEach(item => { item.disabled = true; });
        const request = {operation_id: crypto.randomUUID(), expected_revision: revision};
        const decision = button.dataset.workflowDecision;
        try {
          if (decision) await post(`${path}/workflow/decision`, {...request, decision, hash: pending.hash});
          else await post(`${path}/workflow`, {...request, action: button.dataset.workflowAction});
          if (!root.isConnected || version !== cycleVersion) return;
          await loadCycle(id, offset);
          cycleStatus.textContent = '연구 단계에 결정을 기록했습니다.';
        } catch {
          if (!root.isConnected || version !== cycleVersion) return;
          await loadCycle(id, offset);
          cycleStatus.textContent = '결정을 적용하지 못했습니다. 최신 연구 단계를 확인하세요.';
        }
      };
    }
    const reviewForm = target.querySelector('[data-workflow-review]');
    if (!reviewForm) return;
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
        await loadCycle(id, offset);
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
    if (item) loadCycle(item.dataset.cycle);
  });
  node('#transfers-refresh').onclick = () => loadTransfers();
  node('#cycles-refresh').onclick = () => loadCycles();
  await Promise.all([loadTransfers(), loadCycles(), loadPolicy(), improvements.refresh(), approvalId && openPreview(approvalId), cycleId && loadCycle(cycleId)]);
}
