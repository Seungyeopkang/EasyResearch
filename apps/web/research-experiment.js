const statuses = {running: '실행 중', completed: '완료', failed: '실패', interrupted: '중단됨'};
const outcomes = {within_threshold: '한도 충족', exceeds_threshold: '한도 초과'};
const failureMessages = {
  docker_not_installed: 'Docker CLI를 찾을 수 없습니다.',
  docker_daemon_unavailable: '로컬 Docker 엔진에 연결할 수 없습니다.',
  docker_linux_engine_required: '로컬 Docker Linux 엔진이 필요합니다.',
  docker_wsl2_required: 'Windows에서는 WSL2 기반 Docker Linux 엔진이 필요합니다.',
  docker_image_unavailable: '잠금 계획에 지정된 이미지를 로컬 Docker에서 찾을 수 없습니다.',
  docker_image_id_mismatch: '로컬 이미지가 잠금 계획의 이미지 ID와 일치하지 않습니다.',
  docker_image_declares_volumes: 'Docker 이미지에 자동 볼륨이 선언돼 있습니다.',
  container_failed: 'Docker CPU 실험 중 프로그램이 실패했습니다.',
  container_timeout: '시드별 실행 시간 한도를 초과했습니다.',
  container_cleanup_failed: '컨테이너 종료를 확인하지 못했습니다.',
  invalid_predictions: '프로그램이 실행 사양에 맞는 예측을 반환하지 않았습니다.',
  process_restarted: '앱 서버가 재시작되어 실험이 중단됐습니다.',
};

export function experimentFailureMessage(reason) {
  return Object.hasOwn(failureMessages, reason) ? failureMessages[reason] : '';
}

export async function mountResearchExperiment({api, post, esc, onChange}, outlet, cyclePath) {
  const endpoint = `${cyclePath}/experiment-runs`;
  outlet.innerHTML = `<section class="claude-detail" aria-labelledby="experiment-run-title">
    <h4 id="experiment-run-title" tabindex="-1">잠금 계획 CPU 실험</h4>
    <p role="status" data-run-status></p><div data-run-preview></div>
    <div class="actions"><button type="button" class="secondary" data-refresh>실험 기록 새로고침</button></div>
    <div data-run-history></div>
  </section>`;
  const status = outlet.querySelector('[data-run-status]');
  const previewBox = outlet.querySelector('[data-run-preview]');
  const history = outlet.querySelector('[data-run-history]');
  let pendingRequest = null;
  let loadVersion = 0;
  let previewConfirmed = false;

  function render({preview, runs, reason}) {
    if (pendingRequest && pendingRequest.preview_hash !== preview?.preview_hash) pendingRequest = null;
    const recovered = pendingRequest && runs.find(run =>
      run.operation_id === pendingRequest.operation_id && run.status !== 'running');
    if (recovered) {
      pendingRequest = null;
      status.textContent = `저장된 실험 요청을 확인했습니다. ${statuses[recovered.status] || recovered.status}`;
    }
    const needsResult = runs.some(run => run.status === 'running');
    const generic = preview?.execution?.kind === 'cpu_docker_metric_v1';
    const docker = generic || preview?.execution?.kind === 'cpu_docker_predictions_v1';
    previewBox.innerHTML = preview ? `
      <p>${generic ? '잠근 Python 코드와 Docker 이미지로 CPU 학습을 실행하고 프로그램이 반환한 지표를 기록합니다.'
        : docker ? '표시된 Python 코드와 로컬 Docker 이미지로 CPU 실험을 실행합니다. 앱이 홀드아웃 RMSE를 계산합니다.'
        : '잠긴 숫자 데이터와 시드로 평균 예측 기준선을 실행합니다. RMSE와 한도를 비교합니다.'}</p>
      <dl><dt>잠금 계획 SHA-256</dt><dd><code>${esc(preview.plan_hash)}</code></dd>
        <dt>실행 코드 SHA-256</dt><dd><code>${esc(preview.code_sha256)}</code></dd>
        ${docker ? `<dt>로컬 이미지 ID</dt><dd><code>${esc(preview.execution.image_digest)}</code></dd>
          <dt>시드별 실행 제한</dt><dd>${esc(preview.execution.timeout_seconds)}초</dd>
          <dt>격리 실행기 SHA-256</dt><dd><code>${esc(preview.runner_sha256)}</code></dd>` : ''}
        <dt>실행 미리보기 SHA-256</dt><dd><code>${esc(preview.preview_hash)}</code></dd>
        <dt>시드</dt><dd>${esc(preview.execution.seeds.join(', '))}</dd>
        ${generic ? `<dt>평균 지표 기준</dt><dd>${esc(preview.execution.metric_name)}
          ${preview.execution.metric_direction === 'higher_is_better' ? '≥' : '≤'} ${esc(preview.execution.metric_threshold)}</dd>`
          : `<dt>평균 RMSE 한도</dt><dd>${esc(preview.execution.max_test_rmse)}</dd>`}</dl>
      <details open><summary>${generic ? '실험 입력 JSON' : `입력 숫자 ${esc(preview.execution.values.length)}개`}</summary>
        <pre tabindex="0" aria-label="실험에 사용할 입력">${esc(JSON.stringify(generic ? preview.execution.data : preview.execution.values, null, generic ? 2 : 0))}</pre>
      </details>
      ${docker ? `<details open><summary>컨테이너에서 실행할 Python 코드</summary>
        <pre tabindex="0" aria-label="컨테이너에서 실행할 Python 코드">${esc(preview.execution.code)}</pre></details>` : ''}
      <div class="actions">
        <button type="button" class="primary" data-execute ${needsResult ? 'disabled' : ''}>${docker ? '이 미리보기로 Docker CPU 실행' : '이 미리보기로 CPU 실행'}</button>
      </div>` : `<p>${reason === 'execution_spec_missing' ? '잠금 계획에 CPU 실행 사양이 없습니다.' : '현재 실행할 수 있는 잠금 계획이 없습니다.'}</p>`;
    history.innerHTML = runs.length ? `<h5>실험 기록</h5><ul>${runs.map(run => {
      const reason = experimentFailureMessage(run.failure_reason);
      const score = run.mean_metric_value ?? run.mean_test_rmse;
      return `<li><details><summary>${esc(statuses[run.status] || run.status)}${typeof score === 'number'
        ? ` · 평균 ${esc(run.metric === 'test_rmse' ? 'RMSE' : run.metric)} ${esc(score)} · ${esc(outcomes[run.outcome] || run.outcome)}` : ''} · ${esc(run.id)}</summary>
        ${run.seed_results?.length === 1 && run.status === 'completed' ? '<p>시드 1개의 탐색적 측정입니다.</p>' : ''}
        ${reason ? `<p>${esc(reason)}</p>` : ''}
        <pre tabindex="0" aria-label="실험 결과와 재현 정보">${esc(JSON.stringify(run, null, 2))}</pre>
      </details></li>`;
    }).join('')}</ul>` : '';
    const execute = previewBox.querySelector('[data-execute]');
    if (execute) execute.onclick = () => start(preview, execute);
  }

  async function load(manual = false) {
    const version = ++loadVersion;
    previewConfirmed = false;
    const execute = previewBox.querySelector('[data-execute]');
    if (execute) execute.disabled = true;
    status.textContent = '실험 기록을 불러오는 중입니다.';
    try {
      const result = await api(endpoint);
      if (!outlet.isConnected || version !== loadVersion) return;
      render(result);
      previewConfirmed = true;
      if (manual) {
        status.textContent = '실험 기록을 새로고침했습니다.';
        void onChange?.();
      }
      else if (status.textContent === '실험 기록을 불러오는 중입니다.') status.textContent = '';
    } catch (error) {
      if (outlet.isConnected && version === loadVersion) {
        const detail = error?.message || '서버에 연결할 수 없습니다.';
        status.textContent = `실험 기록을 불러오지 못했습니다 (${detail}). 표시된 기록과 미리보기는 이전 상태일 수 있습니다. 새로고침으로 다시 확인하려면 ‘실험 기록 새로고침’ 버튼을 누르세요. 최신 상태가 확인된 뒤에 실행할 수 있습니다.`;
        const staleExecute = previewBox.querySelector('[data-execute]');
        if (staleExecute) staleExecute.disabled = true;
      }
    }
  }

  async function start(preview, button) {
    button.disabled = true;
    pendingRequest ||= {
      operation_id: crypto.randomUUID(), plan_hash: preview.plan_hash, preview_hash: preview.preview_hash,
    };
    status.textContent = '잠긴 사양으로 CPU 실험을 실행하고 있습니다.';
    try {
      const {run} = await post(endpoint, pendingRequest);
      pendingRequest = null;
      if (!outlet.isConnected) return;
      const reason = experimentFailureMessage(run.failure_reason);
      const savedMessage = `실험 기록을 저장했습니다. ${statuses[run.status] || run.status}${reason ? ` · ${reason}` : ''}`;
      await load();
      if (!status.textContent.startsWith('실험 기록을 불러오지 못했습니다')) status.textContent = savedMessage;
      outlet.querySelector('h4').focus();
      void onChange?.();
    } catch (error) {
      if (!outlet.isConnected) return;
      if (error.status === 409) {
        const conflictMessage = `현재 실행 상태나 잠금 미리보기를 확인하세요 (${error.message}).`;
        await load();
        if (!status.textContent.startsWith('실험 기록을 불러오지 못했습니다')) status.textContent = conflictMessage;
        void onChange?.();
      } else {
        status.textContent = `실험 결과를 확인하지 못했습니다 (${error?.message || '서버에 연결할 수 없습니다.'}). 실험 기록을 새로고침하거나 같은 요청을 다시 확인하세요.`;
      }
    } finally {
      if (button.isConnected) button.disabled = !previewConfirmed;
    }
  }

  outlet.querySelector('[data-refresh]').onclick = () => load(true);
  await load();
}
