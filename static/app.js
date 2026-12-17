'use strict';

const $ = id => document.getElementById(id);
const val = id => $(id).value.trim();
const num = id => Number($(id).value);
const esc = value => String(value ?? '—').replace(/[&<>"']/g, character => (
  {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[character]
));
const currency = new Intl.NumberFormat('en-IN', {style: 'currency', currency: 'INR'});
const money = value => value == null ? '—' : currency.format(value / 100);
const time = value => value == null ? '—' : esc(value) + 'h';
const human = value => {
  const label = String(value ?? 'skipped');
  return label.charAt(0).toUpperCase() + label.slice(1).replaceAll('_', ' ');
};
const status = value => {
  const good = ['approved', 'authorized', 'matched', 'satisfied', 'success', 'succeeded', 'executed', 'eligible'];
  const bad = ['blocked', 'failed', 'mismatch', 'violated', 'duplicate', 'missing', 'orphan'];
  const tone = good.includes(value) ? 'good' : bad.includes(value) ? 'bad' : value === 'skipped' ? 'neutral' : 'warn';
  return '<span class="' + tone + '">' + esc(human(value)) + '</span>';
};
const list = items => items?.length
  ? '<ul>' + items.map(item => '<li>' + esc(item) + '</li>').join('') + '</ul>'
  : '';
const metric = (label, value, detail = '') => '<div class="metric"><small>' + esc(label)
  + '</small><strong>' + value + '</strong><small>' + esc(detail) + '</small></div>';

function table(headings, rows) {
  const head = headings.map(text => '<th scope="col">' + esc(text) + '</th>').join('');
  const body = rows.map(row => '<tr>' + row.map(cell => '<td>' + cell + '</td>').join('') + '</tr>').join('');
  return '<div class="scroll"><table><thead><tr>' + head + '</tr></thead><tbody>' + body + '</tbody></table></div>';
}

function parseRupees(value) {
  const match = /^([0-9]+)(?:\.([0-9]{1,2}))?$/.exec(value.trim());
  if (!match) throw Error('Enter nonnegative rupees with at most two decimal places.');
  const whole = match[1].replace(/^0+(?=\d)/, '');
  if (whole.length > 7) throw Error('Amount exceeds ₹1,000,000.');
  const result = Number(whole) * 100 + Number((match[2] || '').padEnd(2, '0'));
  if (result > 100000000) throw Error('Amount exceeds ₹1,000,000.');
  return result;
}
const paise = id => parseRupees(val(id));

let config;
let lastRun = null;
let lastRecon = null;
let historyRows = [];
const pendingStorage = 'fintrace.pendingSimulationKeys';
const bindingStorage = 'fintrace.publicSessionBinding';
let pendingKeys = {};
let publicBinding = null;
let publicSessionGeneration = 0;
let publicSessionLost = false;
const recoveryMessage = 'Demo session expired or was lost. Reset this demo session or reload, then submit a new run explicitly.';

function clearPublicRecords() {
  publicSessionGeneration++;
  pendingKeys = {};
  try { sessionStorage.removeItem(pendingStorage); } catch { /* Storage is optional. */ }
  lastRun = lastRecon = null;
  historyRows = [];
  $('sim-result').textContent = '';
  $('replay-result').textContent = 'Run a synthetic fixture to inspect historical replay.';
  $('history-result').textContent = 'No saved runs yet.';
  $('recon-result').textContent = '';
}

function losePublicSession() {
  clearPublicRecords();
  publicSessionLost = true;
}

function adoptPublicSession(session) {
  try {
    if (!session.resumed || sessionStorage.getItem(bindingStorage) !== session.binding) clearPublicRecords();
    sessionStorage.setItem(bindingStorage, session.binding);
  } catch {
    clearPublicRecords();
  }
  publicBinding = session.binding;
  publicSessionLost = false;
  try { localStorage.setItem(bindingStorage, publicBinding); } catch { /* The server still checks the binding. */ }
}

function syncPublicSession() {
  if (!publicBinding || publicSessionLost) return;
  let current;
  try { current = localStorage.getItem(bindingStorage); } catch { return; }
  if (current && current !== publicBinding) {
    losePublicSession();
    error(Error(recoveryMessage));
  }
}

window.addEventListener('storage', event => {
  if (event.key === bindingStorage) syncPublicSession();
});
try {
  pendingKeys = JSON.parse(sessionStorage.getItem(pendingStorage) || '{}') || {};
} catch {
  // The current tab still keeps in-flight keys when storage is unavailable.
}

function rememberPending(payload, key) {
  if (key) pendingKeys[payload] = key;
  else delete pendingKeys[payload];
  try {
    sessionStorage.setItem(pendingStorage, JSON.stringify(pendingKeys));
  } catch {
    // Keep the in-memory key for retries in this tab.
  }
}

async function api(path, body) {
  const scoped = config?.public_demo && ['/api/simulate', '/api/history'].includes(path);
  if (scoped) {
    syncPublicSession();
    if (publicSessionLost) throw Error(recoveryMessage);
  }
  const generation = publicSessionGeneration;
  const headers = {};
  if (scoped) headers['X-FinTrace-Demo-Binding'] = publicBinding;
  const options = {headers};
  if (body !== undefined) {
    headers['Content-Type'] = 'application/json';
    Object.assign(options, {method: 'POST', body: JSON.stringify(body)});
  }
  const response = await fetch(path, options);
  const data = await response.json();
  if (scoped) syncPublicSession();
  if (scoped && publicSessionLost) throw Error(recoveryMessage);
  if (scoped && generation !== publicSessionGeneration) throw Error('The demo session changed while the request was in progress.');
  if (scoped && response.status === 401) {
    losePublicSession();
    throw Error(recoveryMessage);
  }
  if (!response.ok) {
    const failure = Error(data.error || 'Request failed');
    failure.status = response.status;
    throw failure;
  }
  return data;
}

async function submitSimulation(data) {
  if (publicSessionLost) throw Error(recoveryMessage);
  const payload = JSON.stringify(data);
  const key = pendingKeys[payload] || crypto.randomUUID();
  rememberPending(payload, key);
  try {
    const result = await api('/api/simulate', {...data, request_key: key});
    rememberPending(payload);
    return result;
  } catch (failure) {
    if (failure.status === 400) rememberPending(payload);
    throw failure;
  }
}

function error(failure) {
  $('error').hidden = !failure;
  $('error').textContent = failure ? failure.message || String(failure) : '';
}

function openPage(page) {
  const pages = ['overview', 'spend', 'route', 'reconcile', 'replay', 'history', 'transactions', 'settings', 'assistant', 'anomalies'];
  const privatePages = ['transactions', 'settings', 'assistant', 'anomalies'];
  const target = pages.includes(page) && !(config?.public_demo && privatePages.includes(page)) ? page : 'overview';
  document.querySelectorAll('.page').forEach(section => { section.hidden = section.id !== target; });
  document.querySelectorAll('nav button').forEach(button => {
    const active = button.dataset.page === target;
    button.classList.toggle('active', active);
    if (active) button.setAttribute('aria-current', 'page');
    else button.removeAttribute('aria-current');
  });
  $('breadcrumb').textContent = document.querySelector('nav [data-page="' + target + '"] span').textContent;
  error(null);
  if (target === 'history' && config) loadHistory().catch(error);
}

function goto(page) {
  if (location.hash !== '#' + page) location.hash = page;
  else openPage(page);
}

function download(filename, data) {
  const blob = new Blob([JSON.stringify(data, null, 2)], {type: 'application/json'});
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = filename;
  anchor.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function originalIntent(prefix) {
  return {
    recipient: prefix === 'r' ? 'Supplier One' : val(prefix + '-recipient'),
    amount: paise(prefix + '-amount'),
    max_debit: paise(prefix + '-cap'),
    deadline: num(prefix + '-deadline')
  };
}

function observed(attempt) {
  if (!attempt) return {};
  if (attempt.observed) return attempt.observed;
  if (attempt.status === 'unknown') return {};
  return attempt;
}

function exportRun(run) {
  if (run.schema_version) return run;
  const correctUnknown = attempt => attempt?.status === 'unknown'
    ? {...attempt, debit: null, credit: null, hours: null, recipient: null}
    : attempt;
  return {
    ...run,
    history_note: 'Legacy run. Unknown settlement fields are suppressed in this report. Stored record retained.',
    execution: correctUnknown(run.execution),
    replay: run.replay.map(row => row.execution ? {...row, execution: correctUnknown(row.execution)} : row)
  };
}

function routesTable(routes, selected) {
  if (!routes.length) return '<p>Routing skipped.</p>';
  return table(['Provider', 'Fee', 'Tax', 'Quoted debit', 'Estimate', 'Decision'], routes.map(provider => [
    esc(provider.name) + (provider.id === selected ? ' <span class="good">· selected</span>' : ''),
    money(provider.fee), money(provider.tax), money(provider.expected_debit), time(provider.estimate),
    provider.eligible ? status('eligible') : esc(provider.reasons.join(' · '))
  ]));
}

function attemptTable(attempts) {
  return table(['Provider', 'Lifecycle', 'Funds transferred', 'Evidence'], attempts.map(attempt => [
    esc('Gateway ' + attempt.provider),
    attempt.states.map(status).join(' → '),
    attempt.funds_transferred == null ? status('unknown') : attempt.funds_transferred ? 'Yes' : 'No',
    esc(attempt.reason)
  ]));
}

function financialTable(expected, actual, intent) {
  return table(['Payment value', 'Original approval', 'Gateway expected', 'Settlement observed'], [
    ['Recipient', esc(intent?.recipient), esc(expected.recipient), esc(actual.recipient)],
    ['Principal', money(intent?.amount), money(expected.principal), money(actual.principal)],
    ['Beneficiary credit', money(intent?.amount), money(expected.credit), money(actual.credit)],
    ['Sender debit', intent ? 'Up to ' + money(intent.max_debit) : '—', money(expected.debit), money(actual.debit)],
    ['Fee', '—', money(expected.fee), money(actual.fee)],
    ['Tax', '—', money(expected.tax), money(actual.tax)],
    ['Settlement time', time(intent?.deadline), '—', time(actual.hours)]
  ]);
}

function renderRun(run) {
  lastRun = run;
  const authorization = run.authorization;
  const execution = run.execution;
  const reconciliation = run.reconciliation;
  const audit = (run.audit || []).map(event => [
    esc(event.stage), event.status ? status(event.status) : 'Legacy entry', esc(event.detail)
  ]);
  const selected = run.selected ? 'Gateway ' + esc(run.selected) : status('skipped');
  const authorizationState = authorization.status === 'approved' ? 'authorized' : authorization.status;
  const mandate = esc(run.intent.recipient) + ' · ' + money(run.intent.amount) + ' credit · '
    + money(run.intent.max_debit) + ' cap · ' + time(run.intent.deadline) + ' deadline';
  const reports = '<div class="metrics">'
    + metric('SpendControl', status(authorizationState), run.request.recipient)
    + metric('Initial route', selected, execution ? human(execution.status) : 'No execution')
    + metric('Intent verification', status(reconciliation?.intent_status || 'skipped'),
      reconciliation ? 'Financial: ' + human(reconciliation.financial) : 'No reconciliation')
    + '</div>';
  const route = '<div class="panel"><div class="panelhead"><div><h2>Run #' + esc(run.run_id) + ' · '
    + esc(config.scenarios[run.scenario] || run.scenario) + '</h2><p>' + mandate + '</p><p>'
    + esc(run.scenario_detail || '') + '</p></div><button class="secondary" data-export="run">Export JSON</button></div>'
    + list(authorization.reasons) + '<h3>Routing decision</h3>' + routesTable(run.routes, run.selected) + '</div>';
  const evidence = execution ? '<p>Execution ' + status(execution.status) + '</p>'
    + (run.attempts?.length ? attemptTable(run.attempts) : '')
    + financialTable(execution.expected || {credit: execution.expected_credit}, observed(execution), run.intent)
    : '<p>Execution skipped.</p>';
  const reconciliationDetails = reconciliation
    ? '<p>Financial ' + status(reconciliation.financial) + ' · Intent ' + status(reconciliation.intent_status) + '</p>'
      + list(reconciliation.issues)
    : '<p>Reconciliation skipped.</p>';
  $('sim-result').innerHTML = reports + route + '<div class="panel"><h2>Execution and settlement evidence</h2>'
    + evidence + reconciliationDetails + '<button class="secondary" data-goto="replay">Open historical replay →</button></div>'
    + '<div class="panel"><h2>Audit trail</h2>' + table(['Stage', 'State', 'Detail'], audit) + '</div>';
  renderReplay(run);
}

function renderReplay(run) {
  const rows = run.replay.map(route => {
    const actual = observed(route.execution);
    return [
      esc('Gateway ' + route.provider), money(actual.debit), money(actual.credit), time(actual.hours),
      route.eligible
        ? status(route.reconciliation.financial) + ' / ' + status(route.reconciliation.intent_status)
        : esc(route.reasons.join(' · ')),
      money(route.extra_charges ?? route.extra_fee)
    ];
  });
  const result = $('replay-result');
  result.className = '';
  result.innerHTML = '<div class="panel"><h2>Run #' + esc(run.run_id) + ' · Alternative routes</h2>'
    + '<p>Original intent for ' + esc(run.intent.recipient) + ' · ' + money(run.intent.amount)
    + ' credit · ' + money(run.intent.max_debit) + ' cap · ' + time(run.intent.deadline) + ' deadline.</p>'
    + (rows.length
      ? table(['Route', 'Debit', 'Credit', 'Settlement', 'Financial / intent', 'Quoted charge Δ'], rows)
      : '<p>Replay skipped.</p>')
    + '<div class="recommendation ' + (run.state === 'unknown' || run.execution?.status === 'unknown' ? 'warn' : '')
    + '">' + esc(run.recommendation) + '</div>'
    + '<button class="secondary" data-export="run">Export run report</button></div>';
}

function bindForm(prefix, handler) {
  const form = $(prefix + '-form');
  const button = form.querySelector('button[type=submit]');
  const pending = $(prefix + '-pending');
  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (button.disabled) return;
    error(null);
    button.disabled = true;
    pending.textContent = 'Pending…';
    try {
      await handler();
    } catch (failure) {
      error(failure);
    } finally {
      button.disabled = false;
      pending.textContent = '';
    }
  });
}

bindForm('sim', async () => {
  const data = {
    scenario: val('scenario'), recipient: val('recipient'),
    amount: paise('amount'), max_debit: paise('cap'), deadline: num('deadline')
  };
  if (val('request-recipient')) data.request_recipient = val('request-recipient');
  if (val('request-amount')) data.request_amount = paise('request-amount');
  renderRun(await submitSimulation(data));
});

bindForm('auth', async () => {
  const result = await api('/api/authorize', {
    intent: originalIntent('a'),
    request: {recipient: val('a-request'), amount: paise('a-request-amount')}
  });
  $('auth-result').innerHTML = '<div class="panel"><h2>Decision ' + status(result.status) + '</h2>'
    + (result.reasons.length ? list(result.reasons) : '<p>Request matches the original mandate. Routing evaluates the full quoted debit and settlement estimate.</p>')
    + '</div>';
});

bindForm('route', async () => {
  const providers = config.providers.map(provider => ({
    ...provider, fee: paise('fee-' + provider.id), tax: paise('tax-' + provider.id),
    estimate: num('est-' + provider.id), available: $('avail-' + provider.id).checked
  }));
  const result = await api('/api/route', {intent: originalIntent('r'), providers});
  const heading = result.selected ? 'Selected Gateway ' + esc(result.selected) : 'No eligible route';
  $('route-result').innerHTML = '<div class="panel"><h2>' + heading + '</h2>'
    + '<p>Ranking uses total quoted charges, then settlement estimate.</p>'
    + routesTable(result.routes, result.selected) + '</div>';
});

bindForm('recon', async () => {
  const data = {gateway_csv: $('gateway-csv').value, bank_csv: $('bank-csv').value};
  if (val('intent-csv')) data.intent_csv = $('intent-csv').value;
  const result = await api('/api/reconcile', data);
  lastRecon = result;
  const summary = result.summary;
  const heading = '<div class="metrics">' + metric('Unique references', summary.total)
    + metric('Financially matched', summary.matched)
    + metric('Exceptions', summary.exceptions, summary.intent_violations + ' intent violations') + '</div>';
  const records = result.rows.map(row => {
    const sources = Object.values(row.records).flat().map(record => (
      human(record.provenance.source) + ' line ' + record.provenance.line
    ));
    const details = '<details><summary>View amounts and sources</summary>'
      + financialTable(row.expected, row.observed, row.approved_intent)
      + list(sources) + '</details>';
    return [esc(row.reference), status(row.financial), status(row.intent_status), list(row.issues) + details];
  });
  $('recon-result').innerHTML = heading + '<div class="panel"><div class="panelhead">'
    + '<h2>Reconciliation results</h2><button class="secondary" data-export="recon">Export JSON</button></div>'
    + (records.length ? table(['Reference', 'Financial', 'Intent', 'Evidence'], records) : '<p>No transaction references.</p>')
    + '</div>';
});

async function loadHistory() {
  historyRows = await api('/api/history');
  $('history-result').innerHTML = historyRows.length
    ? table(['Run', 'Scenario', 'State', 'Financial / intent', 'Created', 'Action'], historyRows.map(run => [
      '#' + esc(run.run_id), esc(config.scenarios[run.scenario] || run.scenario),
      status(run.state || run.execution?.status || run.authorization.status),
      status(run.reconciliation?.financial || 'skipped') + ' / ' + status(run.reconciliation?.intent_status || 'skipped'),
      esc(new Date(run.created).toLocaleString()),
      '<button class="secondary" data-run="' + esc(run.run_id) + '">Inspect</button>'
    ]))
    : '<p>No saved runs yet.</p>';
}

function describeScenario() {
  $('scenario-detail').textContent = config?.scenario_details[val('scenario')] || '';
}

document.addEventListener('click', event => {
  const button = event.target.closest('button[data-page],button[data-goto],button[data-run],button[data-export]');
  if (!button) return;
  if (button.dataset.page || button.dataset.goto) goto(button.dataset.page || button.dataset.goto);
  if (button.dataset.run) {
    const run = historyRows.find(item => item.run_id === Number(button.dataset.run));
    if (run) {
      renderRun(run);
      goto('overview');
    }
  }
  if (button.dataset.export === 'run' && lastRun) download('fintrace-run-' + lastRun.run_id + '.json', exportRun(lastRun));
  if (button.dataset.export === 'recon' && lastRecon) download('fintrace-reconciliation.json', lastRecon);
});

window.addEventListener('hashchange', () => openPage(location.hash.slice(1)));
$('refresh').addEventListener('click', () => { if (config) loadHistory().catch(error); });
$('reset').addEventListener('click', () => {
  $('sim-form').reset();
  $('scenario').value = 'late';
  describeScenario();
  error(null);
});
$('scenario').addEventListener('change', describeScenario);
$('reset-public')?.addEventListener('click', async () => {
  const button = $('reset-public');
  button.disabled = true;
  try {
    const session = await api('/api/public-demo/reset', {});
    adoptPublicSession(session);
    error(null);
    $('sim-form').reset();
    describeScenario();
    goto('overview');
  } catch (failure) {
    error(failure);
  } finally {
    button.disabled = false;
  }
});

const csvInputs = [['gateway', 'gateway'], ['bank', 'settlement'], ['intent', 'approved-intent']];
for (const [name] of csvInputs) {
  $(name + '-file').addEventListener('change', async () => {
    try {
      const file = $(name + '-file').files[0];
      if (file) {
        if (file.size > 250000) throw Error('CSV must be 250,000 bytes or less.');
        $(name + '-csv').value = await file.text();
        error(null);
      }
    } catch (failure) {
      error(failure);
    }
  });
}

$('load-samples').addEventListener('click', async () => {
  try {
    const files = await Promise.all(csvInputs.map(async ([name, sample]) => {
      const response = await fetch('/samples/' + sample + '.csv');
      if (!response.ok) throw Error('Sample unavailable.');
      return [name, await response.text()];
    }));
    files.forEach(([name, contents]) => {
      $(name + '-file').value = '';
      $(name + '-csv').value = contents;
    });
    error(null);
  } catch (failure) {
    error(failure);
  }
});

function providerInput(provider, field, label, value, step, min, max) {
  return '<input aria-label="' + esc(provider.name + ' ' + label) + '" id="' + esc(field + '-' + provider.id)
    + '" type="number" min="' + min + '" max="' + max + '" step="' + step + '" value="' + esc(value) + '" required>';
}

async function init() {
  openPage(location.hash.slice(1));
  config = await api('/api/config');
  if (config.public_demo) {
    document.body.classList.add('public-fixture');
    $('public-controls').hidden = false;
    for (const id of ['recipient', 'request-recipient']) $(id).readOnly = true;
    for (const identifier of ['gateway', 'bank', 'intent']) {
      $(identifier + '-file').disabled = true;
      $(identifier + '-csv').readOnly = true;
    }
    const session = await api('/api/public-demo/session', {});
    adoptPublicSession(session);
    openPage(location.hash.slice(1));
  }
  $('scenario').innerHTML = Object.entries(config.scenarios).map(([key, label]) => (
    '<option value="' + esc(key) + '">' + esc(label) + '</option>'
  )).join('');
  $('provider-inputs').innerHTML = table(['Provider', 'Fee (₹)', 'Tax (₹)', 'Estimate (h)', 'Available'], config.providers.map(provider => [
    esc(provider.name),
    providerInput(provider, 'fee', 'fee', provider.fee / 100, '0.01', 0, 1000000),
    providerInput(provider, 'tax', 'tax', (provider.tax || 0) / 100, '0.01', 0, 1000000),
    providerInput(provider, 'est', 'estimated hours', provider.estimate, '1', 1, 720),
    '<input aria-label="' + esc(provider.name + ' available') + '" id="avail-' + esc(provider.id)
      + '" type="checkbox"' + (provider.available ? ' checked' : '') + '>'
  ]));
  describeScenario();
  $('sim-form').querySelector('button[type=submit]').disabled = false;
  $('route-form').querySelector('button[type=submit]').disabled = false;
  if (location.hash === '#history') await loadHistory();
}

init().catch(error);
