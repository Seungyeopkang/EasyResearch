const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {test} = require('node:test');

const web = path.resolve(__dirname, '../apps/web');
const source = name => fs.readFileSync(path.join(web, name), 'utf8');
const moduleUrl = value => `data:text/javascript;base64,${Buffer.from(value).toString('base64')}`;
const esc = value => String(value).replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;');

function element(overrides = {}) {
  return {isConnected: true, innerHTML: '', textContent: '', addEventListener() {}, focus() {},
    querySelector() { return null; }, querySelectorAll() { return []; }, ...overrides};
}

test('human review submits through the review route and retries the exact payload', async () => {
  const entry = source('claude-research.js')
    .replace('/assets/research-experiment.js', moduleUrl('export const experimentFailureMessage = () => ""; export const mountResearchExperiment = () => {};'))
    .replace('/assets/research-manuscript.js', moduleUrl('export const mountResearchManuscript = () => {};'))
    .replace('/assets/research-improvements.js', moduleUrl('export const mountResearchImprovements = () => ({refresh(){},selectCycle(){}});'));
  const {showClaudeResearch} = await import(moduleUrl(entry));
  let validity;
  const note = {value: '', setCustomValidity(message) { validity = message; }};
  const replan = element({value: 'replan'});
  const cancel = element({value: 'cancel'});
  const refresh = element();
  const reviewFeedback = element();
  const review = element({elements: {note}, reportValidity() {},
    querySelectorAll() { return [replan, cancel]; }, querySelector() { return reviewFeedback; }});
  const workflow = element({querySelectorAll(selector) { return selector === 'button' ? [refresh, replan, cancel] : [refresh]; },
    querySelector(selector) { return selector === '[data-workflow-review]' && this.innerHTML.includes('data-workflow-review') ? review : null; }});
  const elements = new Map([['#cycle-workflow', workflow], ['#cycle-manuscript', null], ['form', element({
    elements: new Proxy({}, {get(target, key) { return target[key] ||= {value: ''}; }})})]]);
  const $ = selector => {
    if (!elements.has(selector)) elements.set(selector, element());
    return elements.get(selector);
  };
  let state = {revision: 7, phase: 'needs_review', stage: 'hypothesis', artifacts: {},
    last_result: {reason_codes: ['A4'], note: 'Synthetic repeated claim'}, retries: {total: 2}};
  const posts = [];
  await showClaudeResearch({$, esc, heading: String, api: async url => {
    if (url.endsWith('/workflow')) return {state};
    if (url.includes('/C?')) return {cycle: {id: 'C', topic: 'Test cycle'}, total: 0, events: []};
    if (url.endsWith('gate-policy')) return {mode: 'normal', overrides: {}};
    if (url.endsWith('research-approvals')) return {requests: []};
    return {items: [], total: 0};
  }, post: async (url, request) => {
    posts.push({url, request});
    if (posts.length === 1) throw Error('Synthetic network error');
    state = {...state, phase: 'ready', stage: 'planning', revision: 8};
    return {replayed: true};
  }}, null, 'C');
  assert.equal(replan.onclick, undefined);
  assert.match(workflow.innerHTML, /Synthetic repeated claim/);
  const event = {preventDefault() {}, submitter: replan};
  await review.onsubmit(event);
  assert.match(validity, /검토 이유/);
  note.value = 'Verify a different research direction';
  note.oninput();
  assert.equal(validity, '');
  await review.onsubmit(event);
  assert.match(reviewFeedback.textContent, /동일 요청 ID/);
  await review.onsubmit(event);
  assert.equal(posts[0].url, '/api/research-cycles/C/workflow/review');
  assert.deepEqual(posts[0], posts[1]);
  assert.equal(posts[0].request.expected_revision, 7);
  assert.equal(posts[0].request.decision, 'replan');
  assert.match(workflow.innerHTML, /연구 계획/);
});

test('the experiment panel exposes refresh after an initial connection failure', async () => {
  const {mountResearchExperiment} = await import(moduleUrl(source('research-experiment.js')));
  const status = element();
  const preview = element();
  const refresh = element();
  const nodes = {'[data-run-status]': status, '[data-run-preview]': preview,
    '[data-run-history]': element(), '[data-refresh]': refresh};
  const outlet = element({querySelector(selector) { return nodes[selector]; }});
  let requests = 0;
  await mountResearchExperiment({esc, api: async () => {
    if (++requests === 1) throw Error('Synthetic unavailable API');
    return {preview: null, runs: [], reason: 'execution_spec_missing'};
  }}, outlet, '/cycle');
  assert.match(status.textContent, /새로고침으로 다시/);
  await refresh.onclick();
  assert.match(preview.innerHTML, /잠금 계획에 CPU 실행 사양이 없습니다/);
  assert.equal(requests, 2);
});

test('manuscript generation can retry and keeps the editable Markdown', async () => {
  const {mountResearchManuscript} = await import(moduleUrl(source('research-manuscript.js')));
  const open = element();
  const status = element();
  const editor = element({hidden: true});
  let focused = false;
  const textarea = element({value: '', focus() { focused = true; }});
  const nodes = {'[data-open-draft]': open, '[data-draft-status]': status, '[data-draft-editor]': editor,
    '[data-recovery-panel]': element({hidden: true}), '[data-server-copy-label]': element(),
    '#manuscript-server-copy': element(), '[data-recovery-list]': element(),
    '[data-download-draft]': element(), textarea};
  const outlet = element({querySelector(selector) { return nodes[selector]; }});
  let requests = 0;
  mountResearchManuscript({api: async url => {
    if (url === '/cycle/manuscript/draft') return {draft: null};
    assert.equal(url, '/cycle/manuscript');
    if (++requests === 1) throw Error('Synthetic unavailable API');
    return {cycle_id: 'C', revision: 9, markdown: '# Working draft'};
  }}, outlet, '/cycle');
  await open.onclick();
  assert.match(status.textContent, /다시 시도|재시도/);
  assert.equal(open.disabled, false);
  await open.onclick();
  assert.equal(textarea.value, '# Working draft');
  assert.equal(editor.hidden, false);
  assert.equal(focused, true);
  assert.equal(requests, 2);
});
