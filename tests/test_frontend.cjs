const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {test} = require('node:test');
const {join} = require('node:path');
const vm = require('node:vm');
const {cleanupBrowser} = require('./browser_smoke.cjs');

const source = readFileSync(join(__dirname, '../static/app.js'), 'utf8')
  .replace(/^init\(\)\.catch\(error\);$/m, '');

function browserContext({fetch, storage = new Map(), shared = new Map(), uuid = () => 'uuid-test'} = {}) {
  const listener = {addEventListener() {}, querySelector() { return listener; }};
  const context = vm.createContext({
    document: {getElementById: () => listener, addEventListener() {}},
    window: listener,
    crypto: {randomUUID: uuid},
    fetch,
    localStorage: {getItem: key => shared.get(key), setItem: (key, value) => shared.set(key, value)},
    sessionStorage: {getItem: key => storage.get(key), setItem: (key, value) => storage.set(key, value), removeItem: key => storage.delete(key)}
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

test('confirmed public session loss clears stale state and never replays the pending request', async () => {
  const storage = new Map();
  let calls = 0;
  const context = browserContext({storage, fetch: async () => {
    calls++;
    if (calls === 1) throw Error('Response lost');
    return {ok: false, status: 401, json: async () => ({error: 'Expired'})};
  }});
  vm.runInContext('config = {public_demo: true}; lastRun = {run_id: 1}; historyRows = [lastRun]', context);
  const input = {scenario: 'late', amount: 100000, max_debit: 102000, deadline: 24};
  await assert.rejects(context.submitSimulation(input), /Response lost/);
  await assert.rejects(context.submitSimulation(input), /Reset this demo session/);
  assert.equal(vm.runInContext('lastRun', context), null);
  assert.equal(vm.runInContext('historyRows.length', context), 0);
  assert.equal(vm.runInContext('Object.keys(pendingKeys).length', context), 0);
  assert.equal(storage.has('fintrace.pendingSimulationKeys'), false);
  await assert.rejects(context.submitSimulation(input), /Reset this demo session/);
  assert.equal(calls, 2);
});

test('another tab reset discards in-flight responses and pending keys from before the reset', async () => {
  const shared = new Map();
  const storage = new Map();
  let respond;
  const first = browserContext({shared, storage, fetch: (path, options) => {
    assert.equal(options.headers['X-FinTrace-Demo-Binding'], 'first');
    return new Promise(resolve => { respond = resolve; });
  }});
  const second = browserContext({shared});
  vm.runInContext("config = {public_demo: true}; adoptPublicSession({binding: 'first'}); lastRun = {run_id: 1}", first);
  const input = {scenario: 'late', amount: 100000, max_debit: 102000, deadline: 24};
  const pending = first.submitSimulation(input);
  second.adoptPublicSession({binding: 'replacement'});
  respond({ok: true, json: async () => ({run_id: 2})});
  await assert.rejects(pending, /Reset this demo session/);
  await assert.rejects(first.submitSimulation(input), /Reset this demo session/);
  assert.equal(storage.has('fintrace.pendingSimulationKeys'), false);
  assert.equal(vm.runInContext('lastRun', first), null);
  const reloaded = browserContext({shared, storage: new Map([
    ['fintrace.publicSessionBinding', 'first'],
    ['fintrace.pendingSimulationKeys', JSON.stringify({[JSON.stringify(input)]: 'old-key'})]
  ]), fetch: async (path, options) => {
    assert.equal(JSON.parse(options.body).request_key, 'uuid-test');
    return {ok: true, json: async () => ({run_id: 1})};
  }});
  vm.runInContext("config = {public_demo: true}; adoptPublicSession({binding: 'replacement', resumed: true})", reloaded);
  assert.deepEqual(await reloaded.submitSimulation(input), {run_id: 1});
});

test('Chromium cleanup runs both teardown steps even when closing the page throws', async () => {
  const steps = [];
  const page = {close() { throw Error('controlled close failure'); }};
  await assert.rejects(cleanupBrowser(page, async () => steps.push('stop'), async () => steps.push('remove')),
    /controlled close failure/);
  assert.deepEqual(steps, ['stop', 'remove']);
});
