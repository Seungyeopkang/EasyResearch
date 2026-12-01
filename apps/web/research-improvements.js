const ENDPOINT = '/api/research-improvements';

const targets = {
  research: '자동 연구 스킬',
  'hypothesis-builder': '가설 작성 프롬프트',
  verifier: '검증자 프롬프트',
};

const statuses = {
  draft: '평가 전', evaluating: '평가 진행 중', evaluation_failed: '평가 미통과', ready_for_approval: '승인 대기',
  approved: '승인됨', rejected: '거절됨',
};

const sourceLabels = {
  m3_checkpoint_rejection: '연구 단계 탈락', m2_failure: '실패 기록',
  m2_lesson: '교훈', m3_committed_lesson: '연구 주기 교훈',
};

const evaluationErrors = {
  evaluation_unavailable: '로컬 평가를 실행하지 못했습니다. Ollama와 모델 상태를 확인하세요.',
  invalid_evaluation_result: '정해진 평가 결과 형식을 확인할 수 없습니다.',
  evaluation_fingerprint_mismatch: '평가한 지침의 해시를 확인할 수 없습니다.',
  evaluation_suite_changed: '평가 중 보호된 평가 기준이 변경되었습니다.',
  evaluator_code_changed: '평가 중 채점 코드가 변경되었습니다.',
  baseline_changed_during_evaluation: '평가 중 기존 지침이 변경되었습니다.',
};

export function mountResearchImprovements({api, post, esc}, section) {
  section.innerHTML = `
    <div class="claude-section-head"><h2 id="improvements-title">스킬·프롬프트 개선</h2>
      <button type="button" class="secondary" data-refresh>개선안 새로고침</button></div>
    <form class="claude-detail">
      <p><label for="improvement-cycle">근거를 가져올 주기 ID</label>
        <input id="improvement-cycle" name="cycle_id" type="text" required maxlength="128" autocomplete="off"></p>
      <p><label for="improvement-target">개선 대상</label>
        <select id="improvement-target" name="target">${Object.entries(targets).map(([id, text]) =>
          `<option value="${esc(id)}">${esc(text)}</option>`).join('')}</select></p>
      <button type="submit" class="secondary">개선 초안 만들기</button>
    </form>
    <p role="status" aria-live="polite" data-status></p>
    <ul class="claude-item-list" data-list></ul>
    <div data-detail></div>`;
  const form = section.querySelector('form');
  const status = section.querySelector('[data-status]');
  const list = section.querySelector('[data-list]');
  const detail = section.querySelector('[data-detail]');
  let proposals = [];
  let selected = null;
  let busy = false;
  let refreshVersion = 0;

  function show(item, focus = false) {
    selected = item.id;
    const evaluation = item.evaluation;
    const canEvaluate = ['draft', 'evaluation_failed', 'evaluating', 'ready_for_approval'].includes(item.status);
    const canApprove = item.status === 'ready_for_approval';
    detail.innerHTML = `<section class="claude-detail" aria-labelledby="improvement-title">
      <h3 id="improvement-title" tabindex="-1">${esc(targets[item.target] || item.target)}</h3>
      <p>${esc(statuses[item.status] || item.status)} · 주기 <code>${esc(item.cycle_id)}</code></p>
      <h4>적용할 지침</h4>
      <ul>${item.candidate.map(rule => `<li>${esc(rule.text)}</li>`).join('')}</ul>
      <details><summary>실패·교훈 출처</summary>
        <ul>${item.source_refs.map(ref => `<li>${esc(sourceLabels[ref.kind] || ref.kind)}
          ${esc(ref.reason_code || '')} · <code>${esc(ref.id)}</code></li>`).join('')}</ul></details>
      ${evaluation ? renderEvaluation(evaluation, esc) : '<p>보호된 합성 사례를 로컬 모델로 A/B 평가합니다.</p>'}
      ${canEvaluate && !canApprove ? '<p class="help">CPU 전용 평가는 설치된 gemma:2b로 같은 사례를 비교합니다.</p>' : ''}
      ${canApprove ? `<p>승인하면 표시된 지침을 다음 Claude 연구에서 사용합니다.</p>
        <p>승인 대상 SHA-256 <code>${esc(item.preview_hash)}</code></p>` : ''}
      <div class="actions">
        ${canEvaluate ? `<button type="button" class="${canApprove ? 'secondary' : 'primary'}" data-evaluate="${evaluation?.runtime_profile === 'cpu' && canApprove ? 'cpu' : 'auto'}">${canApprove ? '로컬 평가 다시 확인' : '로컬 A/B 평가'}</button>` : ''}
        ${canEvaluate && !canApprove ? '<button type="button" class="secondary" data-evaluate="cpu">CPU로 A/B 평가</button>' : ''}
        ${item.preview_hash && !['approved', 'rejected'].includes(item.status)
          ? '<button type="button" class="secondary" data-decision="reject">개선안 거절</button>' : ''}
        ${canApprove ? '<button type="button" class="primary" data-decision="approve">지침 승인 및 적용</button>' : ''}
      </div></section>`;
    if (focus) detail.querySelector('h3').focus();
  }

  async function refresh(focus = false, announce = false) {
    const version = ++refreshVersion;
    if (announce) status.textContent = '개선안을 새로고침하는 중입니다.';
    try {
      const result = await api(ENDPOINT);
      if (!section.isConnected || version !== refreshVersion) return;
      proposals = result.items;
      list.innerHTML = proposals.map(item => `<li><button type="button" class="secondary" data-proposal="${esc(item.id)}">
        ${esc(targets[item.target] || item.target)} · ${esc(item.id.slice(0, 8))}</button>
        <span>${esc(statuses[item.status] || item.status)}</span></li>`).join('');
      const item = proposals.find(proposal => proposal.id === selected);
      if (item) show(item, focus);
      else detail.textContent = '';
      if (!proposals.length) status.textContent = '저장된 개선안이 없습니다.';
      else if (announce) status.textContent = `개선안 ${proposals.length}개를 새로고침했습니다.`;
    } catch {
      if (section.isConnected && version === refreshVersion) status.textContent = '개선안을 불러오지 못했습니다. 새로고침으로 다시 시도할 수 있습니다.';
    }
  }

  async function run(request, pending, message) {
    if (busy) return;
    busy = true;
    const controls = [...section.querySelectorAll('button')];
    controls.forEach(button => { button.disabled = true; });
    status.textContent = pending;
    try {
      const {proposal} = await request();
      selected = proposal.id;
      status.textContent = typeof message === 'function' ? message(proposal) : message;
      await refresh(true);
    } catch (error) {
      status.textContent = error.status === 409
        ? '지금은 이 요청을 적용할 수 없습니다. 최신 개선안과 승인 상태를 확인하세요.'
        : (error.status === 422 ? '주기와 개선 대상에 해당하는 실패·교훈이 있는지 확인하세요.' : error.message);
      if (error.status === 409) await refresh(true);
    } finally {
      controls.forEach(button => { button.disabled = false; });
      busy = false;
    }
  }

  form.onsubmit = event => {
    event.preventDefault();
    const body = {cycle_id: form.elements.cycle_id.value.trim(), target: form.elements.target.value};
    void run(() => post(ENDPOINT, body), '개선안을 만드는 중입니다.', '개선 초안을 열었습니다.');
  };
  section.addEventListener('click', event => {
    const button = event.target.closest('button');
    if (!button || busy) return;
    if (button.hasAttribute('data-refresh')) return void refresh(false, true);
    if (button.dataset.proposal) {
      const item = proposals.find(proposal => proposal.id === button.dataset.proposal);
      if (item) show(item, true);
      return;
    }
    const item = proposals.find(proposal => proposal.id === selected);
    if (!item) return;
    const path = `${ENDPOINT}/${encodeURIComponent(item.id)}`;
    if (button.hasAttribute('data-evaluate')) {
      const profile = button.dataset.evaluate === 'cpu' ? 'cpu' : 'auto';
      const device = profile === 'cpu' ? 'CPU에서 gemma:2b로' : '로컬 모델로';
      void run(() => post(`${path}/evaluate`, {profile}), `${device} A/B 평가 중입니다. 결과가 나올 때까지 기다려 주세요.`,
        proposal => proposal.status === 'ready_for_approval' ? '평가를 통과했습니다. 지침을 검토하세요.' : '평가가 끝났습니다. 결과를 확인하세요.');
    } else if (button.dataset.decision) {
      const decision = button.dataset.decision;
      void run(() => post(`${path}/decision`, {hash: item.preview_hash, decision}), '결정을 저장하는 중입니다.',
        decision === 'approve' ? '승인한 지침을 새 Claude 연구 실행에 적용합니다.' : '개선안을 거절했습니다.');
    }
  });
  return {
    refresh,
    selectCycle(id) {
      form.elements.cycle_id.value = id;
      form.elements.target.focus();
    },
  };
}

function renderEvaluation(result, esc) {
  if (result.error_code) return `<p>${esc(evaluationErrors[result.error_code] || '평가를 완료하지 못했습니다.')}</p>`;
  const seconds = ms => Number.isFinite(ms) ? `${(ms / 1000).toFixed(1)}초` : '–';
  const failures = Object.values(result.failures_by_reason || {});
  const timeout = failures.some(arm => arm.time_budget > 0);
  const requestTimeout = failures.some(arm => arm.request_timeout > 0);
  const unavailable = failures.some(arm => arm.execution_error > 0);
  const incomplete = timeout || requestTimeout || unavailable || Object.values(result.coverage || {}).some(arm => !arm.complete);
  const mode = result.runtime_profile === 'cpu' ? ' · CPU 전용' : '';
  const timing = result.timing_ms || {};
  const phase = key => Number.isFinite(timing[`baseline_${key}`]) && Number.isFinite(timing[`candidate_${key}`])
    ? seconds(timing[`baseline_${key}`] + timing[`candidate_${key}`]) : '–';
  const runtime = Number.isFinite(timing.setup) ? `<details><summary>실행 시간 상세</summary><dl>
    <dt>모델·평가 세트 확인</dt><dd>${esc(seconds(timing.setup))}</dd>
    <dt>Ollama 모델 로딩 합계</dt><dd>${esc(phase('load'))}</dd>
    <dt>Ollama 입력 처리 합계</dt><dd>${esc(phase('prompt_eval'))}</dd>
    <dt>Ollama 응답 생성 합계</dt><dd>${esc(phase('generation'))}</dd></dl></details>` : '';
  const coverage = result.coverage ? `<dt>기존 지침 채점 가능 응답</dt><dd>${esc(result.coverage.baseline.scored)} / ${esc(result.coverage.baseline.total)}</dd>
    <dt>후보 지침 채점 가능 응답</dt><dd>${esc(result.coverage.candidate.scored)} / ${esc(result.coverage.candidate.total)}</dd>` : '';
  const model = `${result.model || '확인 불가'}${mode}`;
  if (incomplete) {
    const reason = timeout ? '제한 시간 안에 평가를 끝내지 못했습니다.'
      : requestTimeout ? '개별 Ollama 요청이 응답 제한 시간을 초과했습니다.'
      : unavailable ? 'Ollama가 요청을 끝내지 못했습니다. 실행 상태와 설치된 모델을 확인하세요.'
      : '일부 응답에서 필요한 항목이나 문항을 확인하지 못했습니다.';
    return `<h4>블라인드 A/B 평가</h4><p>${esc(reason)} 승인 가능한 결과가 없습니다.</p>
      <dl><dt>로컬 모델</dt><dd>${esc(model)}</dd>${coverage}
        <dt>전체 경과 시간</dt><dd>${esc(seconds(timing.total))}</dd></dl>${runtime}`;
  }
  const format = arm => arm ? `${arm.correct} / ${arm.total}` : '–';
  const scores = result.scores;
  return `<h4>블라인드 A/B 평가</h4>
    <dl><dt>로컬 모델</dt><dd>${esc(model)}</dd>${coverage}
      <dt>전체 경과 시간</dt><dd>${esc(seconds(timing.total))}</dd>
      <dt>기존 지침</dt><dd>${esc(format(scores?.baseline))} · ${esc(seconds(result.timing_ms?.baseline))}</dd>
      <dt>후보 지침</dt><dd>${esc(format(scores?.candidate))} · ${esc(seconds(result.timing_ms?.candidate))}</dd>
      ${scores ? `<dt>개선된 사례</dt><dd>${esc(scores.improved_cases ?? '–')}</dd>
        <dt>퇴행 사례</dt><dd>${esc(scores.regressions ?? '–')}</dd>` : ''}
      <dt>결과</dt><dd>${result.passed ? '통과' : '기준 미달'}</dd></dl>${runtime}`;
}
