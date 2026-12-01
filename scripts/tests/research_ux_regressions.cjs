'use strict';
// Focused mock-DOM regressions for the Claude research screens. These tests
// evaluate the real ES modules with local API fixtures only.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const ROOT = path.join(__dirname, '..', '..');
const esc = value => String(value ?? '').replace(/[&<>"']/g, char => ({
  '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
}[char]));

function loadModule(relativePath, exportNames, injected = {}) {
  let source = fs.readFileSync(path.join(ROOT, relativePath), 'utf8');
  source = source.replace(/^import .*;\r?\n/gm, '');
  for (const name of exportNames) source = source.replace(`export function ${name}`, `function ${name}`)
    .replace(`export async function ${name}`, `async function ${name}`);
  source = source.replace(/^export\s+(?=(?:async\s+)?(?:function|const|class)\b)/gm, '');
  source += `\nObject.assign(globalThis, {${exportNames.join(',')}});`;
  const context = vm.createContext({console, Date, Promise, ...injected});
  vm.runInContext(source, context, {filename: relativePath});
  return context;
}

function element(properties = {}) {
  return {
    innerHTML: '', textContent: '', value: '', disabled: false, isConnected: true,
    dataset: {}, elements: {}, listeners: {},
    addEventListener(type, callback) { this.listeners[type] = callback; },
    querySelector() { return null; }, querySelectorAll() { return []; },
    focus() { this.focused = true; }, setAttribute() {}, append() {},
    ...properties,
  };
}

function improvementHarness() {
  const form = element();
  form.elements = {cycle_id: element(), target: element()};
  const parts = {form, '[data-status]': element(), '[data-list]': element(), '[data-detail]': element()};
  const section = {
    innerHTML: '', isConnected: true, listeners: {},
    querySelector(selector) { return parts[selector] || null; },
    querySelectorAll() { return []; },
    addEventListener(type, callback) { this.listeners[type] = callback; },
  };
  let calls = 0;
  const api = async () => {
    calls += 1;
    if (calls === 1) throw new Error('synthetic temporary failure');
    return {items: [{id: 'synthetic-improvement', target: 'research', status: 'draft', cycle_id: 'cycle-1',
      candidate: [{text: 'synthetic guidance'}], source_refs: []}]};
  };
  const context = loadModule('apps/web/research-improvements.js', ['mountResearchImprovements'], {esc});
  const mounted = context.mountResearchImprovements({api, post: async () => ({}), esc}, section);
  return {mounted, status: parts['[data-status]'], list: parts['[data-list]']};
}

function claudeHarness({api, transferRefresh = false, cycleId = null, onCycleSelect = null}) {
  const ids = [
    '#content', '#claude-research', '#transfers-list', '#transfer-detail', '#transfers-status',
    '#transfers-refresh', '#cycles-list', '#cycle-detail', '#cycles-status', '#cycles-refresh',
    '#cycle-action-filter', '#cycles-pages', '#events-pages', '#research-improvements', '#claude-policy',
    '#claude-policy-status', '#cycle-experiment', '#cycle-manuscript', '#cycle-detail-title',
    '#research-handoff', '#cycle-workflow', '[data-improve-cycle]', '[data-cycle-workflow-retry]', '#preview-title',
  ];
  const nodes = Object.fromEntries(ids.map(id => [id, element()]));
  const copiedCommands = [];
  const copyButton = element();
  const handoffMessage = element();
  const handoffInput = element();
  nodes['#research-handoff'].querySelector = selector => ({
    '[data-copy-resume]': copyButton,
    '#research-handoff-status': handoffMessage,
    '#research-resume-command': handoffInput,
  })[selector] || null;
  nodes['#claude-research'].isConnected = true;
  const policyForm = element();
  policyForm.elements = {mode: element(), research_plan: element(), hypothesis_list: element(),
    rollback_after_reject: element(), contribution_confirmation: element(), lesson_append: element()};
  const context = loadModule('apps/web/claude-research.js', ['showClaudeResearch'], {
    $: selector => selector === 'form' ? policyForm : nodes[selector] || (nodes[selector] = element()),
    esc,
    heading: () => '<h1>synthetic heading</h1>',
    experimentFailureMessage: () => '',
    mountResearchImprovements: () => ({refresh: async () => {}, selectCycle() {}}),
    mountResearchExperiment() {},
    mountResearchManuscript() {},
    navigator: {clipboard: {writeText: async value => { copiedCommands.push(value); }}},
    document: {createElement: () => element()},
  });
  return {
    context, nodes, copiedCommands, copyButton, handoffMessage,
    async show() {
      await context.showClaudeResearch({
        api,
        post: async () => ({}),
        esc,
        $: selector => selector === '#content' ? nodes['#content'] : selector === 'form' ? policyForm
          : nodes[selector] || (nodes[selector] = element()),
        heading: () => '<h1>synthetic heading</h1>',
        }, null, cycleId, onCycleSelect);
    },
  };
}

async function testNextActionFilterAndResumeCommand() {
  const agentId = '44444444-4444-4444-8444-444444444444';
  const approvalId = '55555555-5555-4555-8555-555555555555';
  const listRequests = [];
  const agentCycle = {id: agentId, topic: 'Synthetic agent cycle', status: 'active',
    current_stage: 'report', revision: 8,
    next_action: {kind: 'agent', actor: 'agent', stage: 'report'}};
  const approvalCycle = {id: approvalId, topic: 'Synthetic approval cycle', status: 'active',
    current_stage: 'planning', revision: 2,
    next_action: {kind: 'approval', actor: 'user', stage: 'planning'}};
  const h = claudeHarness({cycleId: agentId, api: async url => {
    if (url === '/api/research-approvals') return {requests: []};
    if (url.startsWith('/api/research-cycles?')) {
      listRequests.push(url);
      return url.includes('next_filter=mine')
        ? {items: [approvalCycle], total: 1}
        : {items: [agentCycle, approvalCycle], total: 2};
    }
    if (url === '/api/research-gate-policy') return {mode: 'careful', overrides: {}, revision: 0};
    if (url === `/api/research-cycles/${agentId}/workflow`) return {
      state: {phase: 'ready', stage: 'report', revision: 8, artifacts: {}},
      next_action: agentCycle.next_action,
    };
    if (url.startsWith(`/api/research-cycles/${agentId}?`)) {
      return {cycle: agentCycle, events: [], total: 0};
    }
    throw new Error(`unexpected local API route: ${url}`);
  }});
  await h.show();
  assert.ok(listRequests[0].includes('include_next_action=true'),
    'the cycle list requests the server-derived next action');
  assert.match(h.nodes['#cycles-list'].innerHTML, /에이전트가 진행할 차례/);
  assert.match(h.nodes['#research-handoff'].innerHTML, /저장된 연구 기록으로 보고 이어가기/);
  assert.match(h.nodes['#research-handoff'].innerHTML,
    new RegExp(`/research resume ${agentId}`));
  assert.match(h.nodes['#research-handoff'].innerHTML, /재개 명령 복사/);
  await h.copyButton.onclick();
  assert.deepEqual(h.copiedCommands, [`/research resume ${agentId}`]);
  assert.match(h.handoffMessage.textContent, /재개 명령을 복사했습니다/);

  const filter = h.nodes['#cycle-action-filter'];
  filter.value = 'mine';
  await filter.onchange();
  assert.ok(listRequests.at(-1).includes('next_filter=mine'));
  assert.match(h.nodes['#cycles-list'].innerHTML, /Synthetic approval cycle/);
  assert.doesNotMatch(h.nodes['#cycles-list'].innerHTML, /Synthetic agent cycle/);
}

async function testImprovementFailureRecovery() {
  const h = improvementHarness();
  await h.mounted.refresh();
  assert.match(h.status.textContent, /개선안을 불러오지 못했습니다/);
  await h.mounted.refresh(true, true);
  assert.match(h.list.innerHTML, /synthetic-improvement/);
  assert.doesNotMatch(h.status.textContent, /개선안을 불러오지 못했습니다/,
    'successful refresh must clear the stale failure message');
}

async function testAiGapOmissionsShowTheirReasons() {
  const context = loadModule('apps/web/research.js', ['showGaps'], {URL});
  const nodes = new Map();
  const calls = [];
  const notices = [];
  const paper = {id: 'synthetic-paper', title: 'Synthetic source'};
  const form = element();
  form.querySelectorAll = selector => selector === 'input[name="gap-paper"]:checked'
    ? [{value: paper.id}] : [];
  nodes.set('#gap-form', form);
  const get = selector => {
    if (!nodes.has(selector)) nodes.set(selector, element());
    return nodes.get(selector);
  };
  const api = async path => {
    calls.push({kind: 'get', path});
    if (path.startsWith('/api/gaps')) return [];
    throw new Error(`unexpected local API route: ${path}`);
  };
  const post = async (path, body) => {
    calls.push({kind: 'post', path, body});
    if (path === '/api/gaps/ai/preview') {
      return {external: false, provider: 'ollama', model: 'synthetic', preview_hash: 'preview-hash', messages: []};
    }
    if (path === '/api/gaps/ai') return {gaps: [], omitted: [
      {title: 'Unverified candidate', code: 'no_verified_target_evidence', reason: 'Quote was not found in the source <page>.'},
    ], warnings: []};
    throw new Error(`unexpected local POST route: ${path}`);
  };
  const ctx = {
    $: get,
    api,
    post,
    esc,
    heading: () => '<h1>synthetic</h1>',
    empty: title => `<p>${title}</p>`,
    notify: message => notices.push(message),
    error: error => { throw error; },
    modal() {},
    refreshLibrary: async () => {},
    state: {projectId: 'synthetic-project', libraryPapers: [paper]},
  };

  await context.showGaps(ctx);
  await get('#gap-ai').onclick();

  const sent = calls.find(call => call.kind === 'post' && call.path === '/api/gaps/ai');
  assert.equal(sent.body.include_omissions, true);
  assert.equal(sent.body.project_id, 'synthetic-project');
  assert.match(get('#gap-list').innerHTML, /Unverified candidate/);
  assert.match(get('#gap-list').innerHTML, /Quote was not found in the source &lt;page&gt;/);
  assert.ok(notices.some(message => message.includes('1건의 이유')));
}

async function testChangedResearchDestinationUsesFreshPreviewAndResumesRun() {
  const context = loadModule('apps/web/research.js', ['showResearchLoop'], {URL});
  const nodes = new Map();
  const detail = element();
  detail.dataset.runId = 'synthetic-run';
  detail.querySelectorAll = () => [];
  const dialog = element({close() {}});
  const send = element();
  const cancel = element();
  const posts = [];
  const notices = [];
  const modalHtml = [];
  const get = selector => {
    if (selector === '#run-detail') return detail;
    if (selector === '#modal') return dialog;
    if (selector === '#preview-send') return send;
    if (selector === '#preview-cancel') return cancel;
    if (!nodes.has(selector)) nodes.set(selector, element());
    return nodes.get(selector);
  };
  const consentPreview = {mode: 'advance', policy: 'Synthetic destination changed.', preview: {
    provider: 'openai_compatible', model: 'synthetic', host: 'new.example.test', external: true,
    preview_hash: 'fresh-preview-hash', messages: [{role: 'user', content: 'Synthetic prompt'}],
  }};
  const api = async path => {
    if (path === '/api/research-runs') return [];
    if (path === '/api/research-runs/synthetic-run') return {
      run: {id: 'synthetic-run', status: 'ready', stage: 'problems', busy: false,
        iteration: 1, max_iterations: 1, elapsed_seconds: 0, llm_calls: 1},
      steps: [], state: {},
    };
    throw new Error(`unexpected local API route: ${path}`);
  };
  const post = async (path, body) => {
    posts.push({path, body});
    if (path === '/api/research-runs/synthetic-run/consent-preview') return consentPreview;
    return {};
  };
  const ctx = {
    $: get,
    api,
    post,
    esc,
    heading: () => '<h1>synthetic</h1>',
    empty: title => `<p>${title}</p>`,
    notify: message => notices.push(message),
    error: error => { throw error; },
    modal: html => {
      modalHtml.push(html);
      setTimeout(() => send.onclick?.(), 0);
    },
    refreshLibrary: async () => {},
    state: {projectId: null, libraryPapers: []},
  };

  await context.showResearchLoop(ctx);
  const button = element({hasAttribute: name => name === 'data-run-consent'});
  await detail.onclick({target: {closest: () => button}});

  assert.match(modalHtml[0], /new.example.test/);
  assert.deepEqual(posts.map(item => item.path), [
    '/api/research-runs/synthetic-run/consent-preview',
    '/api/research-runs/synthetic-run/approve-destination',
    '/api/research-runs/synthetic-run/advance',
  ]);
  assert.equal(posts[1].body.preview_hash, 'fresh-preview-hash');
  assert.ok(notices.some(message => message.includes('같은 실행을 이어갑니다')));
}

async function testCycleEventsSurviveWorkflowFailure() {
  const cycle = {id: 'synthetic-cycle', topic: 'Synthetic cycle survives', status: 'active',
    current_stage: 'planning', revision: 2};
  const event = {stage: 'planning', kind: 'plan', artifact: {summary: 'Synthetic saved event'}};
  const h = claudeHarness({cycleId: cycle.id, api: async url => {
    if (url.startsWith('/api/research-cycles/synthetic-cycle?')) return {cycle, events: [event], total: 1};
    if (url === '/api/research-cycles/synthetic-cycle/workflow') throw new Error('synthetic 503');
    if (url.startsWith('/api/research-cycles?')) return {items: [], total: 0};
    if (url === '/api/research-approvals') return {requests: []};
    if (url === '/api/research-gate-policy') return {mode: 'careful', overrides: {}, revision: 0};
    throw new Error(`unexpected local API route: ${url}`);
  }});
  await h.show();
  const html = h.nodes['#cycle-detail'].innerHTML;
  assert.match(html, /Synthetic cycle survives/);
  assert.match(html, /Synthetic saved event/);
  assert.match(html, /role="status"/);
  assert.match(html, /자동 연구 단계 상태를 불러오지 못했습니다/);
  assert.match(html, /단계 다시 불러오기/);
  assert.doesNotMatch(html, /data-workflow-(?:decision|action)=/,
    'failed workflow fetch must not leave approval or pause controls');
}

async function testCycleSelectionNotifiesRouteOnlyForChangedSelections() {
  const cycles = [
    {id: '11111111-1111-4111-8111-111111111111', topic: 'Synthetic route cycle A',
      status: 'active', current_stage: 'planning', revision: 1},
    {id: '22222222-2222-4222-8222-222222222222', topic: 'Synthetic route cycle B',
      status: 'active', current_stage: 'planning', revision: 1},
  ];
  const routeSelections = [];
  const detailLoads = [];
  const api = async url => {
    if (url === '/api/research-approvals') return {requests: []};
    if (url.startsWith('/api/research-cycles?')) return {items: cycles, total: cycles.length};
    if (url === '/api/research-gate-policy') return {mode: 'careful', overrides: {}, revision: 0};
    const detail = url.match(/^\/api\/research-cycles\/([^/?]+)\?/);
    if (detail) {
      detailLoads.push(detail[1]);
      const cycle = cycles.find(item => item.id === detail[1]);
      return {cycle, events: [], total: 0};
    }
    if (/^\/api\/research-cycles\/[^/]+\/workflow$/.test(url)) throw new Error('synthetic workflow unavailable');
    throw new Error(`unexpected local API route: ${url}`);
  };
  const h = claudeHarness({api, onCycleSelect: id => routeSelections.push(id)});
  await h.show();
  const clickCycle = async id => {
    h.nodes['#cycles-list'].listeners.click({target: {closest: selector => selector === '[data-cycle]'
      ? {dataset: {cycle: id}} : null}});
    await new Promise(resolve => setImmediate(resolve));
  };

  await clickCycle(cycles[0].id);
  assert.deepEqual(routeSelections, [cycles[0].id]);
  assert.deepEqual(detailLoads, [cycles[0].id]);
  await clickCycle(cycles[0].id);
  assert.deepEqual(routeSelections, [cycles[0].id], 'same-cycle selection must not add another route entry');
  assert.deepEqual(detailLoads, [cycles[0].id], 'same-cycle selection must not reload healthy detail');
  await clickCycle(cycles[1].id);
  assert.deepEqual(routeSelections, [cycles[0].id, cycles[1].id]);
  assert.deepEqual(detailLoads, [cycles[0].id, cycles[1].id], 'changed selection fetches detail once');
}

async function testMissingCycleKeepsDetailError() {
  const missing = '33333333-3333-4333-8333-333333333333';
  const h = claudeHarness({cycleId: missing, api: async url => {
    if (url === '/api/research-approvals') return {requests: []};
    if (url.startsWith('/api/research-cycles?')) return {items: [], total: 0};
    if (url === '/api/research-gate-policy') return {mode: 'careful', overrides: {}, revision: 0};
    if (url.startsWith(`/api/research-cycles/${missing}?`)) {
      const error = new Error('synthetic missing cycle');
      error.status = 404;
      throw error;
    }
    if (url === `/api/research-cycles/${missing}/workflow`) throw new Error('synthetic missing cycle');
    throw new Error(`unexpected local API route: ${url}`);
  }});
  await h.show();
  assert.equal(h.nodes['#cycle-detail'].textContent, '연구 주기 상세를 불러오지 못했습니다.');
}

async function testTransferRefreshRevalidatesSelectedPreview() {
  const request = {request_id: 'synthetic-approval', tool: 'synthetic tool', status: 'approval_required',
    created_at: '2026-11-30T00:00:00Z'};
  let status = 'approval_required';
  const h = claudeHarness({api: async url => {
    if (url === '/api/research-approvals') return {requests: [{...request, status}]};
    if (url === '/api/research-approvals/synthetic-approval') return {
      ...request, status, destination: 'synthetic local destination', expires_at: '2026-12-01T00:00:00Z',
      hash: 'synthetic-hash', preview: 'synthetic local preview',
    };
    if (url.startsWith('/api/research-cycles?')) return {items: [], total: 0};
    if (url === '/api/research-gate-policy') return {mode: 'careful', overrides: {}, revision: 0};
    throw new Error(`unexpected local API route: ${url}`);
  }});
  await h.show();
  const transfers = h.nodes['#transfers-list'];
  transfers.listeners.click({target: {closest: selector => selector === '[data-transfer]'
    ? {dataset: {transfer: request.request_id}} : null}});
  await new Promise(resolve => setImmediate(resolve));
  assert.match(h.nodes['#transfer-detail'].innerHTML, /data-decision="approve"/);

  status = 'consumed';
  await h.nodes['#transfers-refresh'].onclick();
  await new Promise(resolve => setImmediate(resolve));
  assert.match(h.nodes['#transfer-detail'].innerHTML, /처리됨/);
  assert.doesNotMatch(h.nodes['#transfer-detail'].innerHTML, /data-decision="approve"/,
    'refresh must remove approval controls after the server changes the request state');
}

async function testExperimentCannotRunOnStalePreview() {
  const module = loadModule('apps/web/research-experiment.js',
    ['experimentFailureMessage', 'mountResearchExperiment'], {esc});
  const status = element();
  const history = element();
  const refresh = element();
  const title = element();
  const preview = element();
  let previewMarkup = '';
  Object.defineProperty(preview, 'innerHTML', {
    get() { return previewMarkup; },
    set(value) { previewMarkup = String(value); execute = null; executeMarkup = null; },
  });
  let execute = null;
  let executeMarkup = null;
  preview.querySelector = selector => {
    if (selector !== '[data-execute]' || !/data-execute/.test(preview.innerHTML)) return null;
    if (executeMarkup !== preview.innerHTML) {
      executeMarkup = preview.innerHTML;
      execute = element();
      execute.disabled = /data-execute\s+disabled/.test(preview.innerHTML);
    }
    return execute;
  };
  const outlet = {
    innerHTML: '', isConnected: true,
    querySelector(selector) {
      return ({'[data-run-status]': status, '[data-run-preview]': preview, '[data-run-history]': history,
        '[data-refresh]': refresh, 'h4': title})[selector] || null;
    },
  };
  const valid = {preview: {plan_hash: 'synthetic-plan-hash', code_sha256: 'synthetic-code-hash',
    preview_hash: 'synthetic-preview-hash', execution: {kind: 'cpu_train_mean_v1', values: [1, 2, 3], seeds: [7], max_test_rmse: 2}}, runs: []};
  let loads = 0;
  const api = async () => {
    loads += 1;
    if (loads === 2) throw new Error('synthetic temporary API failure');
    return valid;
  };
  await module.mountResearchExperiment({api, post: async () => ({}), esc}, outlet, '/api/research-cycles/synthetic-cycle');
  assert.ok(execute, 'successful initial load renders an execute action');
  assert.equal(execute.disabled, false);
  const initialExecute = execute;

  await refresh.onclick();
  assert.equal(execute.disabled, true, 'failed refresh keeps the prior execute action disabled');
  assert.match(status.textContent, /이전 상태일 수 있습니다/);
  assert.match(status.textContent, /최신 상태가 확인된 뒤에 실행할 수 있습니다/);

  await refresh.onclick();
  assert.notEqual(preview.querySelector('[data-execute]'), initialExecute,
    'successful recovery renders an action tied to the refreshed preview');
  assert.equal(preview.querySelector('[data-execute]').disabled, false);
  assert.match(status.textContent, /실험 기록을 새로고침했습니다/);
}

function manuscriptOutlet() {
  const open = element();
  open.textContent = '원고 초안 열기';
  const editor = element();
  editor.hidden = true;
  const status = element();
  const textarea = element();
  const download = element();
  const nodes = {'[data-open-draft]': open, '[data-draft-editor]': editor,
    '[data-draft-status]': status, 'textarea': textarea, '[data-download-draft]': download};
  const outlet = {innerHTML: '', isConnected: true, querySelector: selector => nodes[selector] || null};
  return {outlet, open, editor, status, textarea, download};
}

async function testManuscriptTabMemoryRecovery() {
  const downloadCalls = [];
  const apiCalls = [];
  const serverDrafts = new Map();
  const api = async (path, options = {}) => {
    apiCalls.push({path, options});
    const cycleId = path.includes('cycle-2') ? 'cycle-2' : 'cycle-1';
    if (path.endsWith('/manuscript/draft') && options.method === 'PUT') {
      const body = JSON.parse(options.body);
      const current = serverDrafts.get(cycleId) || null;
      if ((current?.revision || 0) !== body.expected_revision) {
        const error = new Error('synthetic draft revision conflict');
        error.status = 409;
        throw error;
      }
      const draft = {markdown: body.markdown, revision: body.expected_revision + 1,
        source_revision: body.source_revision, updated_at: '2026-12-01T00:00:00Z'};
      serverDrafts.set(cycleId, draft);
      return {draft};
    }
    if (path.endsWith('/manuscript/draft')) return {draft: serverDrafts.get(cycleId) || null};
    return path.includes('cycle-2')
      ? {cycle_id: 'cycle-2', revision: 6, markdown: '# fresh cycle 2'}
      : {cycle_id: 'cycle-1', revision: 4, markdown: '# source cycle 1'};
  };
  function manuscriptModule() {
    const timers = new Map();
    let nextTimer = 0;
    const module = loadModule('apps/web/research-manuscript.js', ['mountResearchManuscript'], {
      URL: {createObjectURL: () => 'blob:synthetic', revokeObjectURL() {}},
      Blob: class SyntheticBlob { constructor(parts, options) { this.parts = parts; this.options = options; } },
      document: {createElement: () => ({click() { downloadCalls.push('started'); }})},
      setTimeout: callback => { const id = ++nextTimer; timers.set(id, callback); return id; },
      clearTimeout: id => timers.delete(id),
    });
    return {module, timers};
  }
  async function flushTimers(timers) {
    const callbacks = [...timers.values()];
    timers.clear();
    callbacks.forEach(callback => callback());
    await new Promise(resolve => setImmediate(resolve));
  }

  const firstModule = manuscriptModule();
  const first = manuscriptOutlet();
  firstModule.module.mountResearchManuscript({api}, first.outlet, '/api/research-cycles/cycle-1');
  await first.open.onclick();
  assert.equal(first.textarea.value, '# source cycle 1');
  first.textarea.value = '# edited cycle 1\n## preserved paragraph';
  first.textarea.listeners.input();
  assert.match(first.status.textContent, /자동 저장을 요청합니다/);
  await flushTimers(firstModule.timers);
  assert.equal(serverDrafts.get('cycle-1').markdown, '# edited cycle 1\n## preserved paragraph');
  assert.equal(serverDrafts.get('cycle-1').revision, 1);
  assert.match(first.status.textContent, /이 기기의 서재에 저장했습니다/);
  first.download.onclick();
  assert.deepEqual(downloadCalls, ['started']);
  assert.match(first.status.textContent, /Markdown 다운로드를 시작했습니다/);
  first.outlet.isConnected = false;

  const reloadedModule = manuscriptModule();
  const remounted = manuscriptOutlet();
  reloadedModule.module.mountResearchManuscript({api}, remounted.outlet, '/api/research-cycles/cycle-1');
  assert.equal(remounted.open.textContent, '원고 초안 열기');
  await remounted.open.onclick();
  assert.equal(remounted.textarea.value, '# edited cycle 1\n## preserved paragraph');
  assert.match(remounted.status.textContent, /저장된 원고 리비전 1을 열었습니다/);
  assert.equal(apiCalls.filter(call => call.path.endsWith('/cycle-1/manuscript')).length, 2,
    'a page reload reads the source preview and the durable server draft');

  const separateModule = manuscriptModule();
  const separate = manuscriptOutlet();
  separateModule.module.mountResearchManuscript({api}, separate.outlet, '/api/research-cycles/cycle-2');
  assert.equal(separate.open.textContent, '원고 초안 열기');
  await separate.open.onclick();
  assert.equal(separate.textarea.value, '# fresh cycle 2', 'a different cycle loads its own source');
  assert.equal(apiCalls.filter(call => call.path.endsWith('/cycle-2/manuscript')).length, 1);

  const resetModule = manuscriptModule();
  const reset = manuscriptOutlet();
  resetModule.module.mountResearchManuscript({api}, reset.outlet, '/api/research-cycles/cycle-1');
  assert.equal(reset.open.textContent, '원고 초안 열기', 'server-saved drafts remain available after a module reset');
  await reset.open.onclick();
  assert.equal(reset.textarea.value, '# edited cycle 1\n## preserved paragraph');
}

function testPlanSummaryUsesServerSplit() {
  const {artifactSummary} = loadModule('apps/web/claude-research.js', ['artifactSummary']);
  const rows = Object.fromEntries(artifactSummary({
    plan: {data: 'original-order split', execution: {kind: 'cpu_train_mean_v1', values: [1, 2, 3, 4, 5, 8],
      seeds: [7, 11], max_test_rmse: 2}},
    method_protocol: {split: {per_seed: [{train_count: 4, test_count: 2}]}},
  }));
  assert.equal(rows['제안서의 데이터 설명'], 'original-order split');
  assert.match(rows['실제 데이터 분할'], /시드별로 행을 섞은 후 앞 4개는 학습, 나머지 2개는 평가/);
}

(async () => {
  testPlanSummaryUsesServerSplit();
  await testImprovementFailureRecovery();
  await testAiGapOmissionsShowTheirReasons();
  await testChangedResearchDestinationUsesFreshPreviewAndResumesRun();
  await testCycleEventsSurviveWorkflowFailure();
  await testCycleSelectionNotifiesRouteOnlyForChangedSelections();
  await testMissingCycleKeepsDetailError();
  await testTransferRefreshRevalidatesSelectedPreview();
  await testNextActionFilterAndResumeCommand();
  await testExperimentCannotRunOnStalePreview();
  await testManuscriptTabMemoryRecovery();
  console.log('research_ux_regressions: all checks passed');
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
