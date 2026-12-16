const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {test} = require('node:test');
const {join} = require('node:path');
const vm = require('node:vm');

const source = readFileSync(join(__dirname, '../static/app.js'), 'utf8')
  .replace(/^init\(\)\.catch\(error\);$/m, '');

function browserContext({fetch, storage = new Map(), uuid = () => 'uuid-test'} = {}) {
  const listener = {addEventListener() {}, querySelector() { return listener; }};
  const context = vm.createContext({
    document: {getElementById: () => listener, addEventListener() {}},
    window: listener,
    crypto: {randomUUID: uuid},
    fetch,
    sessionStorage: {getItem: key => storage.get(key), setItem: (key, value) => storage.set(key, value)}
  });
  vm.runInContext(source, context);
  return context;
}

test('money conversion rejects precision that would round to a valid paise amount', () => {
  const context = browserContext();
  for (const value of ['1.00000000000000000000001', '0.001', '-5', 'NaN', 'Infinity', '1e2', '']) {
    assert.throws(() => context.parseRupees(value), /at most two decimal places/);
  }
  assert.equal(context.parseRupees('001.25'), 125);
  assert.equal(context.parseRupees('0.01'), 1);
  assert.equal(context.parseRupees('1000000'), 100000000);
});

test('a timeout after persistence reuses the key even after loading the page again', async () => {
  const storage = new Map();
  const persisted = new Map();
  const requestKeys = [];
  let sequence = 0;
  const uuid = () => 'request-' + ++sequence;
  const fetch = async (path, options) => {
    const {request_key: key} = JSON.parse(options.body);
    requestKeys.push(key);
    const reused = persisted.has(key);
    if (!reused) persisted.set(key, persisted.size + 1);
    if (requestKeys.length === 1) throw Error('Response lost');
    return {ok: true, json: async () => ({run_id: persisted.get(key), reused})};
  };
  const input = {scenario: 'unknown', amount: 100000, max_debit: 102000, deadline: 24};
  const beforeReload = browserContext({fetch, storage, uuid});
  await assert.rejects(beforeReload.submitSimulation(input), /Response lost/);
  const afterReload = browserContext({fetch, storage, uuid});
  assert.deepEqual(await afterReload.submitSimulation(input), {run_id: 1, reused: true});
  assert.equal(persisted.size, 1);
  assert.deepEqual(await afterReload.submitSimulation(input), {run_id: 2, reused: false});
  assert.deepEqual(requestKeys, ['request-1', 'request-1', 'request-2']);
});

test('legacy timeout reports never display or export the unverified recipient as observed', () => {
  const context = browserContext();
  const execution = {status: 'unknown', recipient: 'Supplier One', debit: null};
  assert.equal(context.observed(execution).recipient, undefined);
  const legacy = {execution, replay: [{execution}]};
  const report = context.exportRun(legacy);
  assert.equal(report.execution.recipient, null);
  assert.equal(report.replay[0].execution.recipient, null);
  assert.equal(legacy.execution.recipient, 'Supplier One');
});
