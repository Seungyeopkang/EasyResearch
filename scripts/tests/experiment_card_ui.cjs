'use strict';
// Exercise the real experimentCard formatter with synthetic records only.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '..', '..', 'apps', 'web', 'app.js'), 'utf8');
const start = source.indexOf('function experimentCard(');
const end = source.indexOf('\nasync function showExperiments(', start);
assert.ok(start >= 0 && end > start, 'experimentCard must be present in app.js');

const esc = value => String(value ?? '').replace(/[&<>"']/g, char => ({
  '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
}[char]));
const context = vm.createContext({esc});
vm.runInContext(`${source.slice(start, end)}\nthis.experimentCard = experimentCard;`, context);

const validStdout = JSON.stringify({test_rmse: 0.125, train_count: 8, test_count: 2});
const validHtml = context.experimentCard({
  title: 'Synthetic fixed baseline',
  status: 'completed',
  config: {kind: 'fixed_baseline', seed: 17},
  result: {stdout: validStdout, data_sha256: 'synthetic-data-hash', code_sha256: 'synthetic-code-hash'},
});
assert.match(validHtml, /평가 RMSE 0\.125/);
assert.match(validHtml, /학습 8개 · 평가 2개/);
assert.match(validHtml, /재현 정보와 원시 출력 보기/);
assert.ok(validHtml.includes(`<pre class="text-output">${esc(validStdout)}</pre>`),
  'valid metrics must still retain raw stdout in the details section');

const malformedStdout = 'legacy output <not-json> with partial metrics';
const legacyHtml = context.experimentCard({
  title: 'Synthetic legacy result',
  status: 'completed',
  config: {kind: 'fixed_baseline', seed: 17},
  result: {stdout: malformedStdout},
});
assert.doesNotMatch(legacyHtml, /평가 RMSE|학습 \d+개 · 평가 \d+개/,
  'malformed historical output must not display invented metrics');
assert.match(legacyHtml, /재현 정보 보기/);
assert.ok(legacyHtml.includes('&lt;not-json&gt;'), 'malformed legacy stdout remains visible and HTML-escaped');
assert.ok(!legacyHtml.includes('<not-json>'), 'legacy stdout must not be interpreted as markup');

console.log('experiment_card_ui: all checks passed');
