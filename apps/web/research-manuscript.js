export function mountResearchManuscript({api}, outlet, cyclePath) {
  outlet.innerHTML = `<section class="claude-detail" aria-labelledby="manuscript-title">
    <h4 id="manuscript-title">논문 초안</h4>
    <p>연구 보고서와 검증된 페이지 근거에서 Markdown 초안을 만듭니다.</p>
    <button type="button" class="secondary" data-open-draft>원고 초안 열기</button>
    <p role="status" data-draft-status></p>
    <div data-draft-editor hidden>
      <label for="manuscript-content">Markdown 원고</label>
      <textarea id="manuscript-content" rows="18" spellcheck="false"></textarea>
      <p>화면에서 편집한 내용은 Markdown 파일로 내려받을 수 있습니다.</p>
      <button type="button" class="primary" data-download-draft>Markdown 저장</button>
    </div>
  </section>`;
  const open = outlet.querySelector('[data-open-draft]');
  const editor = outlet.querySelector('[data-draft-editor]');
  const status = outlet.querySelector('[data-draft-status]');
  const textarea = outlet.querySelector('textarea');
  let filename;

  open.onclick = async () => {
    open.disabled = true;
    status.textContent = '저장된 연구에서 원고를 준비하고 있습니다.';
    try {
      const draft = await api(`${cyclePath}/manuscript`);
      if (!outlet.isConnected) return;
      filename = `manuscript-${draft.cycle_id.replace(/[^a-z0-9-]/gi, '_')}.md`;
      textarea.value = draft.markdown;
      editor.hidden = false;
      open.hidden = true;
      status.textContent = `연구 리비전 ${draft.revision}에서 원고를 열었습니다.`;
      textarea.focus();
    } catch (error) {
      if (outlet.isConnected) {
        status.textContent = error?.status === 409 ? error.message : '원고를 열지 못했습니다. 다시 시도하세요.';
      }
    } finally {
      open.disabled = false;
    }
  };

  outlet.querySelector('[data-download-draft]').onclick = () => {
    const url = URL.createObjectURL(new Blob([textarea.value], {type: 'text/markdown;charset=utf-8'}));
    const link = document.createElement('a');
    link.href = url;
    link.download = filename;
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    status.textContent = '편집한 Markdown 파일을 저장했습니다.';
  };
}
