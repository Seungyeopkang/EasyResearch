const manuscriptDrafts = new Map();
const RECOVERY_PREFIX = 'easyresearch-manuscript-recovery:';
const TAB_ID_KEY = 'easyresearch-manuscript-tab-id';

function randomId() {
  return globalThis.crypto?.randomUUID?.() || `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;
}

function createTabNamespace() {
  const nonce = randomId();
  let tabId;
  try {
    tabId = sessionStorage.getItem(TAB_ID_KEY);
    if (!tabId) {
      tabId = randomId();
      sessionStorage.setItem(TAB_ID_KEY, tabId);
    }
  } catch {
    tabId = randomId();
  }

  function copyRecords(oldId, newId) {
    try {
      const oldPrefix = `${RECOVERY_PREFIX}${oldId}:`;
      const records = [];
      for (let index = 0; index < localStorage.length; index += 1) {
        const key = localStorage.key(index);
        if (key?.startsWith(oldPrefix)) records.push([key, localStorage.getItem(key)]);
      }
      for (const [key, value] of records) {
        const suffix = key.slice(oldPrefix.length);
        localStorage.setItem(`${RECOVERY_PREFIX}${newId}:${suffix}`, value);
      }
    } catch {
      // Recovery stays available in the old key if storage cannot be copied.
    }
  }

  function rotate() {
    const previous = tabId;
    tabId = randomId();
    try { sessionStorage.setItem(TAB_ID_KEY, tabId); } catch { /* current page still has a unique key */ }
    copyRecords(previous, tabId);
  }

  let ready;
  try {
    if (typeof window !== 'undefined' && typeof BroadcastChannel === 'function') {
      const channel = new BroadcastChannel('easyresearch-manuscript-tabs-v1');
      channel.onmessage = ({data}) => {
        if (!data || data.tabId !== tabId || data.nonce === nonce) return;
        if (data.kind === 'probe') {
          if (nonce > data.nonce) rotate();
          else channel.postMessage({kind: 'presence', tabId, nonce, to: data.nonce});
        } else if (data.kind === 'presence' && data.to === nonce && nonce > data.nonce) {
          rotate();
        }
      };
      ready = new Promise(resolve => {
        channel.postMessage({kind: 'probe', tabId, nonce});
        setTimeout(resolve, 80);
      });
    } else {
      ready = Promise.resolve();
    }
  } catch {
    ready = Promise.resolve();
  }
  return {ready, get id() { return tabId; }};
}

const tabNamespace = createTabNamespace();

function storageKey(tabId, cyclePath) {
  return `${RECOVERY_PREFIX}${tabId}:${encodeURIComponent(cyclePath)}`;
}

function validRecovery(value, cyclePath, key) {
  return value && value.version === 1 && value.cycle_path === cyclePath &&
    typeof value.markdown === 'string' && Number.isInteger(value.source_revision) &&
    value.source_revision >= 0 && Number.isInteger(value.expected_revision) &&
    value.expected_revision >= 0
    ? {...value, key}
    : null;
}

function recoveryCopies(cyclePath) {
  const copies = [];
  try {
    for (let index = 0; index < localStorage.length; index += 1) {
      const key = localStorage.key(index);
      if (!key?.startsWith(RECOVERY_PREFIX)) continue;
      try {
        const copy = validRecovery(JSON.parse(localStorage.getItem(key)), cyclePath, key);
        if (copy) copies.push(copy);
      } catch { /* Ignore an unreadable recovery entry and preserve the others. */ }
    }
  } catch { /* The in-memory copy below still supports this page. */ }

  const legacy = manuscriptDrafts.get(cyclePath);
  if (legacy && typeof legacy.markdown === 'string' &&
      !copies.some(copy => copy.markdown === legacy.markdown && copy.source_revision === (legacy.source_revision ?? legacy.revision))) {
    copies.push({
      ...legacy,
      cycle_path: cyclePath,
      source_revision: Number.isInteger(legacy.source_revision) ? legacy.source_revision : (legacy.revision || 0),
      expected_revision: Number.isInteger(legacy.expected_revision) ? legacy.expected_revision : 0,
      key: storageKey(tabNamespace.id, cyclePath),
    });
  }

  const seen = new Set();
  return copies.filter(copy => {
    const fingerprint = `${copy.markdown}\u0000${copy.source_revision}\u0000${copy.expected_revision}\u0000${copy.updated_at || ''}`;
    if (seen.has(fingerprint)) return false;
    seen.add(fingerprint);
    return true;
  });
}

function removeRecoveryKey(key) {
  try { localStorage.removeItem(key); } catch { /* The draft can still be removed from memory. */ }
}

function clearMatchingRecoveries(cyclePath, markdown) {
  try {
    const keys = [];
    for (let index = 0; index < localStorage.length; index += 1) {
      const key = localStorage.key(index);
      if (!key?.startsWith(RECOVERY_PREFIX)) continue;
      try {
        const value = JSON.parse(localStorage.getItem(key));
        if (value?.cycle_path === cyclePath && value.markdown === markdown) keys.push(key);
      } catch { /* Ignore a malformed copy and preserve other recovery records. */ }
    }
    for (const key of keys) removeRecoveryKey(key);
  } catch { /* The in-memory copy below still supports this page. */ }
  const legacy = manuscriptDrafts.get(cyclePath);
  if (!legacy || legacy.markdown === markdown) manuscriptDrafts.delete(cyclePath);
}

function saveRecovery(cyclePath, markdown, sourceRevision, expectedRevision, filename, downloadStarted = false, sourceMarkdown = '') {
  const record = {
    version: 1,
    cycle_path: cyclePath,
    tab_id: tabNamespace.id,
    markdown,
    source_revision: sourceRevision,
    expected_revision: expectedRevision,
    filename,
    download_started: downloadStarted,
    updated_at: new Date().toISOString(),
  };
  const key = storageKey(tabNamespace.id, cyclePath);
  try {
    localStorage.setItem(key, JSON.stringify(record));
  } catch {
    // Keep an in-memory recovery copy even when browser storage is unavailable.
  }
  manuscriptDrafts.set(cyclePath, {
    ...record,
    sourceMarkdown,
    revision: sourceRevision,
    downloadStarted,
  });
  return {...record, key};
}

export function mountResearchManuscript({api}, outlet, cyclePath) {
  const idPart = cyclePath.split('/').filter(Boolean).pop() || 'research';
  const cycleName = decodeURIComponent(idPart).replace(/[^a-z0-9-]/gi, '_');
  const filename = `manuscript-${cycleName}.md`;

  outlet.innerHTML = `<section class="claude-detail" aria-labelledby="manuscript-title">
    <h4 id="manuscript-title">논문 초안</h4>
    <p>연구 보고서와 검증된 페이지 근거에서 Markdown 초안을 만들고 이 기기의 서재에 자동 저장합니다.</p>
    <button type="button" class="secondary" data-open-draft>원고 초안 열기</button>
    <p role="status" data-draft-status></p>
    <div data-draft-editor hidden>
      <label for="manuscript-content">Markdown 원고</label>
      <textarea id="manuscript-content" rows="18" spellcheck="false" aria-describedby="manuscript-export-help"></textarea>
      <p id="manuscript-export-help">편집 내용은 입력할 때마다 이 탭의 복구본으로 보존되고 연구 주기의 로컬 저장본으로 자동 동기화됩니다. 복구본이나 다른 탭의 저장본을 적용하기 전 두 내용을 비교하세요.</p>
      <button type="button" class="primary" data-download-draft>Markdown 다운로드</button>
      <section class="evidence" data-recovery-panel hidden aria-label="원고 복구본">
        <h5>저장된 원고와 복구본 비교</h5>
        <label data-server-copy-label for="manuscript-server-copy">서버 저장본</label>
        <textarea id="manuscript-server-copy" rows="8" readonly spellcheck="false"></textarea>
        <div data-recovery-list></div>
      </section>
    </div>
  </section>`;

  const open = outlet.querySelector('[data-open-draft]');
  const editor = outlet.querySelector('[data-draft-editor]');
  const status = outlet.querySelector('[data-draft-status]');
  const textarea = outlet.querySelector('#manuscript-content') || outlet.querySelector('textarea');
  const recoveryPanel = outlet.querySelector('[data-recovery-panel]');
  const serverCopyLabel = outlet.querySelector('[data-server-copy-label]');
  const serverCopy = outlet.querySelector('#manuscript-server-copy');
  const recoveryList = outlet.querySelector('[data-recovery-list]');

  let previewMarkdown = '';
  let sourceRevision = 0;
  let draftRevision = 0;
  let savedMarkdown = '';
  let canonicalDraft = null;
  let conflictDraft = null;
  let active = false;
  let editVersion = 0;
  let saveTimer = null;
  let retryTimer = null;
  let saving = false;
  let storageWarning = false;

  if (manuscriptDrafts.has(cyclePath)) {
    open.textContent = '편집본 다시 열기';
    status.textContent = '이 탭에서 이 연구 주기를 편집한 원고가 메모리에 있습니다. 편집본 다시 열기를 눌러 복원하세요.';
  } else if (recoveryCopies(cyclePath).length) {
    open.textContent = '저장본과 복구본 확인';
    status.textContent = '이 기기에서 저장하지 못한 편집본을 찾았습니다. 저장본과 비교하려면 원고를 여세요.';
  }

  function setStatus(message) {
    if (outlet.isConnected && status.textContent !== message) status.textContent = message;
  }

  function availableCopies() {
    const remoteMarkdown = conflictDraft?.markdown ?? canonicalDraft?.markdown;
    return recoveryCopies(cyclePath).filter(copy =>
      (conflictDraft || copy.markdown !== textarea.value) && copy.markdown !== remoteMarkdown
    );
  }

  function renderRecoveryPanel() {
    if (!recoveryPanel || !serverCopyLabel || !serverCopy || !recoveryList) return;
    const copies = availableCopies();
    const remote = conflictDraft?._missing ? null : (conflictDraft ?? canonicalDraft);
    const show = copies.length > 0 || Boolean(conflictDraft);
    recoveryPanel.hidden = !show;
    if (!show) return;
    if (remote) {
      serverCopyLabel.textContent = `서버 저장본 · 원고 리비전 ${remote.revision} · 연구 리비전 ${remote.source_revision}`;
      serverCopy.value = remote.markdown;
    } else {
      serverCopyLabel.textContent = '서버 저장본 · 아직 저장된 원고가 없습니다';
      serverCopy.value = '(서버에 저장된 원고가 없습니다.)';
    }
    recoveryList.replaceChildren();
    for (const copy of copies) {
      const card = document.createElement('div');
      card.className = 'evidence';
      const heading = document.createElement('h6');
      heading.textContent = `이 기기의 복구본 · 연구 리비전 ${copy.source_revision} · 마지막 동기화 기준 원고 리비전 ${copy.expected_revision}`;
      const content = document.createElement('textarea');
      content.readOnly = true;
      content.spellcheck = false;
      content.rows = 8;
      content.setAttribute('aria-label', '복구 가능한 Markdown 원고');
      content.value = copy.markdown;
      const apply = document.createElement('button');
      apply.type = 'button';
      apply.className = 'secondary';
      apply.textContent = conflictDraft ? '이 복구본으로 서버 저장본 바꾸기' : '이 복구본을 편집기에 적용';
      apply.onclick = () => applyRecovery(copy);
      card.append(heading, content, apply);
      recoveryList.append(card);
    }
  }

  function applyRecovery(copy) {
    const replacingConflict = Boolean(conflictDraft);
    if (conflictDraft) {
      canonicalDraft = conflictDraft._missing ? null : conflictDraft;
      draftRevision = conflictDraft?.revision ?? 0;
      savedMarkdown = conflictDraft?.markdown ?? previewMarkdown;
      conflictDraft = null;
    }
    sourceRevision = copy.source_revision;
    textarea.value = copy.markdown;
    editVersion += 1;
    saveRecovery(cyclePath, textarea.value, sourceRevision, draftRevision, filename, Boolean(copy.download_started), previewMarkdown);
    renderRecoveryPanel();
    setStatus(replacingConflict
      ? '두 내용을 비교해 복구본을 선택했습니다. 서버 저장본을 이 복구본으로 바꾸도록 저장을 시작합니다.'
      : '복구본을 편집기에 적용했습니다. 자동 저장을 시작합니다.');
    scheduleSave(0);
    textarea.focus();
  }

  function applyServerCopy() {
    if (conflictDraft) canonicalDraft = conflictDraft._missing ? null : conflictDraft;
    const remote = conflictDraft?._missing ? null : (conflictDraft ?? canonicalDraft);
    conflictDraft = null;
    draftRevision = remote?.revision ?? 0;
    sourceRevision = remote?.source_revision ?? sourceRevision;
    savedMarkdown = remote?.markdown ?? previewMarkdown;
    textarea.value = savedMarkdown;
    editVersion += 1;
    clearMatchingRecoveries(cyclePath, savedMarkdown);
    renderRecoveryPanel();
    setStatus(remote
      ? `서버 저장본 원고 리비전 ${remote.revision}을 편집기에 적용했습니다.`
      : '서버 저장본이 없어 연구 원고 뼈대로 돌아왔습니다.');
    textarea.focus();
  }

  function renderRecoveryPanelWithServerAction() {
    renderRecoveryPanel();
    if (recoveryPanel && recoveryList && !recoveryPanel.hidden && !recoveryList.querySelector('[data-use-server]')) {
      const useServer = document.createElement('button');
      useServer.type = 'button';
      useServer.className = 'secondary';
      useServer.dataset.useServer = 'true';
      useServer.textContent = conflictDraft ? '서버 저장본을 편집기에 적용' : '서버 저장본으로 돌아가기';
      useServer.onclick = applyServerCopy;
      recoveryList.append(useServer);
    }
  }

  function persistCurrent(markdown) {
    const saved = saveRecovery(cyclePath, markdown, sourceRevision, draftRevision, filename, false, previewMarkdown);
    try { storageWarning = !localStorage.getItem(saved.key); }
    catch { storageWarning = true; }
    renderRecoveryPanelWithServerAction();
    return saved;
  }

  function scheduleSave(delay = 650) {
    clearTimeout(saveTimer);
    clearTimeout(retryTimer);
    if (conflictDraft) return;
    saveTimer = setTimeout(() => { if (outlet.isConnected) void saveCurrentDraft(); }, delay);
  }

  async function refreshConflict() {
    try { return (await api(`${cyclePath}/manuscript/draft`)).draft; }
    catch { return null; }
  }

  async function saveCurrentDraft() {
    if (!active || !outlet.isConnected || saving || conflictDraft) return;
    clearTimeout(saveTimer);
    const markdown = textarea.value;
    if (markdown === savedMarkdown) {
      clearMatchingRecoveries(cyclePath, markdown);
      renderRecoveryPanelWithServerAction();
      return;
    }
    const versionAtStart = editVersion;
    persistCurrent(markdown);
    saving = true;
    setStatus(`원고 리비전 ${draftRevision}에 동기화하고 있습니다. 복구본은 이 탭에 보존했습니다.`);
    try {
      const result = await api(`${cyclePath}/manuscript/draft`, {
        method: 'PUT',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({markdown, expected_revision: draftRevision, source_revision: sourceRevision}),
      });
      canonicalDraft = result.draft;
      draftRevision = result.draft.revision;
      sourceRevision = result.draft.source_revision;
      savedMarkdown = result.draft.markdown;
      clearTimeout(retryTimer);
      if (!outlet.isConnected) {
        if (textarea.value === result.draft.markdown) clearMatchingRecoveries(cyclePath, result.draft.markdown);
        return;
      }
      if (textarea.value === result.draft.markdown && editVersion === versionAtStart) {
        clearMatchingRecoveries(cyclePath, result.draft.markdown);
        setStatus(`원고를 이 기기의 서재에 저장했습니다 (원고 리비전 ${draftRevision}).`);
      } else {
        persistCurrent(textarea.value);
        setStatus(`원고 리비전 ${draftRevision}을 저장했습니다. 이후 편집 내용도 계속 동기화합니다.`);
        scheduleSave(0);
      }
      renderRecoveryPanelWithServerAction();
    } catch (error) {
      if (error?.status === 409) {
        if (!outlet.isConnected) return;
        conflictDraft = (await refreshConflict()) ?? {
          markdown: '', revision: 0, source_revision: sourceRevision, _missing: true,
        };
        persistCurrent(textarea.value);
        renderRecoveryPanelWithServerAction();
        setStatus('다른 탭에서 원고가 바뀌었습니다. 서버 저장본과 이 복구본을 비교한 뒤 저장본을 바꾸거나 서버본을 적용하세요.');
      } else if (error?.status === 413) {
        persistCurrent(textarea.value);
        setStatus('이 원고는 서버 저장 한도인 1 MiB를 넘었습니다. 복구본은 브라우저에 보존했으며 Markdown 다운로드로 내보내세요.');
      } else {
        persistCurrent(textarea.value);
        if (!outlet.isConnected) return;
        setStatus(storageWarning
          ? '서버에 연결할 수 없습니다. 브라우저 저장소를 사용할 수 없어 이 탭을 닫기 전에 Markdown을 다운로드하세요.'
          : '서버에 연결할 수 없습니다. 복구본은 이 브라우저에 보존되어 있으며 연결되면 다시 동기화합니다.');
        clearTimeout(retryTimer);
        retryTimer = setTimeout(() => { if (active && outlet.isConnected) scheduleSave(0); }, 5000);
      }
    } finally {
      saving = false;
      if (outlet.isConnected && editVersion !== versionAtStart && !conflictDraft) scheduleSave(0);
    }
  }

  open.onclick = async () => {
    open.disabled = true;
    setStatus('저장된 원고와 이 탭의 복구본을 확인하고 있습니다.');
    try {
      await tabNamespace.ready;
      const tabMemoryCopy = manuscriptDrafts.get(cyclePath);
      const [previewResult, savedResult] = await Promise.allSettled([
        tabMemoryCopy ? Promise.resolve(null) : api(`${cyclePath}/manuscript`),
        api(`${cyclePath}/manuscript/draft`),
      ]);
      if (!outlet.isConnected) return;
      const preview = previewResult.status === 'fulfilled' ? previewResult.value : null;
      canonicalDraft = savedResult.status === 'fulfilled' ? savedResult.value.draft : null;
      previewMarkdown = preview?.markdown ?? tabMemoryCopy?.sourceMarkdown ?? canonicalDraft?.markdown ?? '';
      sourceRevision = canonicalDraft?.source_revision ?? preview?.revision ?? tabMemoryCopy?.revision ?? 0;
      draftRevision = canonicalDraft?.revision ?? 0;
      savedMarkdown = canonicalDraft?.markdown ?? previewMarkdown;

      let copies = recoveryCopies(cyclePath);
      for (const copy of copies) {
        if (canonicalDraft && copy.markdown === canonicalDraft.markdown) removeRecoveryKey(copy.key);
      }
      copies = recoveryCopies(cyclePath).filter(copy => copy.markdown !== canonicalDraft?.markdown);
      const memoryCopy = manuscriptDrafts.get(cyclePath);
      if (memoryCopy && !copies.some(copy => copy.markdown === memoryCopy.markdown)) {
        copies.push({
          ...memoryCopy,
          cycle_path: cyclePath,
          source_revision: Number.isInteger(memoryCopy.source_revision) ? memoryCopy.source_revision : (memoryCopy.revision || 0),
          expected_revision: Number.isInteger(memoryCopy.expected_revision) ? memoryCopy.expected_revision : draftRevision,
          key: storageKey(tabNamespace.id, cyclePath),
        });
      }

      if (!preview && !canonicalDraft && copies.length === 0) {
        const error = previewResult.status === 'rejected' ? previewResult.reason : savedResult.reason;
        setStatus(error?.status === 409
          ? error.message
          : '원고를 열지 못했습니다. 서버에 다시 연결한 뒤 재시도하세요.');
        return;
      }

      textarea.value = canonicalDraft?.markdown ?? (tabMemoryCopy ? tabMemoryCopy.markdown : savedMarkdown);
      active = true;
      editor.hidden = false;
      open.hidden = true;
      renderRecoveryPanelWithServerAction();
      if (copies.length) {
        setStatus(canonicalDraft
          ? `서버 저장본 원고 리비전 ${draftRevision}과 다른 탭 또는 이전 세션의 복구본을 불러왔습니다. 두 내용을 비교하고 복구본 적용을 선택하세요.`
          : tabMemoryCopy
            ? `이 탭의 편집본을 복원했습니다 (연구 리비전 ${sourceRevision}). ${tabMemoryCopy.downloadStarted ? '다운로드가 시작됐지만 브라우저 다운로드 목록에서 파일을 확인하세요.' : '연구 기록에는 저장되지 않았으니 복구본과 원고 뼈대를 비교하세요.'}`
          : savedResult.status === 'fulfilled' || previewResult.status === 'fulfilled'
            ? '서버에 저장된 원고가 없습니다. 이 기기의 복구본을 확인하고 적용하거나 Markdown을 다운로드할 수 있습니다.'
            : '서버에 연결되지 않았습니다. 이 기기의 복구본을 확인하고 적용하거나 Markdown을 다운로드할 수 있습니다.');
      } else if (canonicalDraft) {
        setStatus(`저장된 원고 리비전 ${draftRevision}을 열었습니다.`);
      } else {
        setStatus(`연구 리비전 ${sourceRevision}에서 원고 뼈대를 열었습니다.`);
      }
      textarea.focus();
    } catch {
      if (outlet.isConnected) setStatus('원고와 복구본을 확인하지 못했습니다. 다시 시도하세요.');
    } finally {
      open.disabled = false;
    }
  };

  textarea.addEventListener('input', () => {
    editVersion += 1;
    if (textarea.value === savedMarkdown && !conflictDraft) {
      clearMatchingRecoveries(cyclePath, savedMarkdown);
      renderRecoveryPanelWithServerAction();
      setStatus(canonicalDraft
        ? `저장된 원고 리비전 ${draftRevision}과 같습니다.`
        : `연구 리비전 ${sourceRevision}의 원고 뼈대와 같습니다.`);
      return;
    }
    persistCurrent(textarea.value);
    setStatus(`편집본을 메모리와 브라우저 저장소에 임시 보존했습니다. 원고 리비전 ${draftRevision}에 자동 저장을 요청합니다.`);
    scheduleSave();
  });

  outlet.querySelector('[data-download-draft]').onclick = () => {
    const url = URL.createObjectURL(new Blob([textarea.value], {type: 'text/markdown;charset=utf-8'}));
    const link = document.createElement('a');
    link.href = url;
    link.download = filename;
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    const saved = saveRecovery(cyclePath, textarea.value, sourceRevision, draftRevision, filename, true, previewMarkdown);
    if (saved) setStatus('Markdown 다운로드를 시작했습니다. 브라우저 다운로드 목록에서 파일을 확인하세요.');
  };

}
