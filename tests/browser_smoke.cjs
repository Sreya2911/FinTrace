// Run against a preview using a disposable SQLite file, never the working history.
const assert = require('node:assert/strict');
const {spawn} = require('node:child_process');
const {mkdtemp, readFile, realpath, writeFile, rm} = require('node:fs/promises');
const {tmpdir} = require('node:os');
const {basename, dirname, join} = require('node:path');
const {setTimeout: sleep} = require('node:timers/promises');

const [appUrl, chromium, screenshotDir] = process.argv.slice(2);
const target = appUrl && new URL(appUrl);
const publicMode = process.env.FINTRACE_BROWSER_PUBLIC === '1';
const privateChecks = process.env.FINTRACE_BROWSER_V2_PASSWORD || process.env.FINTRACE_CONTROL_CLOSURE === '1';
const localPreview = target && target.protocol === 'http:' && target.hostname === '127.0.0.1';
const hostedPreview = target && target.protocol === 'https:' && publicMode && !privateChecks;
if (!chromium || !(localPreview || hostedPreview) || target.username || target.password) {
  throw Error('Use a loopback preview or enable FINTRACE_BROWSER_PUBLIC=1 for an HTTPS demo without private checks.');
}

async function waitFor(check, label) {
  for (let attempt = 0; attempt < 100; attempt++) {
    const result = await check();
    if (result) return result;
    await sleep(100);
  }
  throw Error(label + ' timed out');
}

async function connect(debuggerUrl) {
  const socket = new WebSocket(debuggerUrl);
  await new Promise((resolve, reject) => {
    socket.addEventListener('open', resolve, {once: true});
    socket.addEventListener('error', reject, {once: true});
  });
  let nextId = 0;
  const pending = new Map();
  socket.addEventListener('message', ({data}) => {
    const message = JSON.parse(data);
    const request = pending.get(message.id);
    if (!request) return;
    clearTimeout(request.timer);
    pending.delete(message.id);
    if (message.error) request.reject(Error(message.error.message));
    else request.resolve(message.result);
  });
  return {
    close: () => socket.close(),
    send(method, params = {}) {
      return new Promise((resolve, reject) => {
        const id = ++nextId;
        const timer = setTimeout(() => {
          pending.delete(id);
          reject(Error(method + ' timed out'));
        }, 10000);
        pending.set(id, {resolve, reject, timer});
        socket.send(JSON.stringify({id, method, params}));
      });
    }
  };
}

async function verify(page) {
  const evaluate = async expression => {
    const reply = await page.send('Runtime.evaluate', {expression, returnByValue: true});
    if (reply.exceptionDetails) throw Error(reply.exceptionDetails.exception.description);
    return reply.result.value;
  };
  const wait = (expression, label) => waitFor(() => evaluate(expression), label);
  const click = selector => evaluate('document.querySelector(' + JSON.stringify(selector) + ').click()');
  const change = (selector, value) => evaluate(
    '(() => { const element = document.querySelector(' + JSON.stringify(selector) + ');'
      + 'element.value = ' + JSON.stringify(value) + '; element.dispatchEvent(new Event("change", {bubbles: true})); })()'
  );
  const show = async name => {
    await click('[data-page="' + name + '"]');
    await wait('!document.querySelector("#' + name + '").hidden', name + ' navigation');
  };
  const size = (width, height) => page.send('Emulation.setDeviceMetricsOverride', {
    width, height, deviceScaleFactor: 1, mobile: false
  });
  const layout = async width => {
    const metrics = await evaluate('({width: innerWidth, scroll: document.documentElement.scrollWidth})');
    assert.equal(metrics.width, width);
    assert.ok(metrics.scroll <= width, 'Page overflows at width ' + width);
  };
  const screenshot = async filename => {
    if (!screenshotDir) return;
    const {data} = await page.send('Page.captureScreenshot', {format: 'png'});
    await writeFile(join(screenshotDir, filename), Buffer.from(data, 'base64'));
  };
  const run = () => click('#sim-form button[type=submit]');

  await size(1440, 900);
  await page.send('Page.navigate', {url: appUrl});
  await wait('!!document.querySelector("#scenario option")', 'scenario configuration');
  await layout(1440);
  await run();
  await wait('document.querySelector("#sim-result").innerText.includes("missed the approved deadline")', 'late fixture');
  assert.match(await evaluate('document.querySelector("#sim-result").innerText'), /Financial Matched.*Intent Violated/s);
  await screenshot('fintrace-desktop.png');
  await show('replay');
  assert.match(await evaluate('document.querySelector("#replay-result").innerText'), /changing only the original route to Gateway B/);
  await layout(1440);
  console.log('Desktop 1440×900: late payment, matched versus violated, replay and viewport fit passed.');

  await size(390, 844);
  await show('overview');
  await change('#scenario', 'unknown');
  await run();
  await wait('document.querySelector("#sim-result").innerText.includes("Execution Unknown")', 'ambiguous execution');
  const recipient = await evaluate(
    '[...document.querySelectorAll("#sim-result tr")].find(row => row.cells[0].textContent === "Recipient").cells[3].textContent'
  );
  assert.equal(recipient, '—');
  await layout(390);
  await show('replay');
  assert.match(await evaluate('document.querySelector("#replay-result").innerText'), /HOLD: verify/);
  await layout(390);
  await show('overview');
  await change('#scenario', 'presubmit');
  await run();
  await wait('document.querySelector("#sim-result").innerText.includes("Safe failover to Gateway B")', 'safe failover');
  assert.match(await evaluate('document.querySelector("#sim-result").innerText'), /Gateway A\s+Failed\s+No/);
  await layout(390);

  await show('spend');
  await change('#a-request', 'Different supplier');
  await click('#auth-form [type=submit]');
  await wait('document.querySelector("#auth-result").innerText.includes("Blocked")', 'standalone authorization');
  await layout(390);
  await show('route');
  await change('#tax-A', '10.01');
  await click('#route-form [type=submit]');
  await wait('document.querySelector("#route-result").innerText.includes("Selected Gateway B")', 'standalone routing');
  await layout(390);
  await show('reconcile');
  await click('#load-samples');
  await wait('document.querySelector("#intent-csv").value.includes("TX-001")', 'three CSV samples');
  await click('#recon-form [type=submit]');
  await wait('document.querySelector("#recon-result").innerText.includes("2 intent violations")', 'sample reconciliation');
  await click('#recon-result details summary');
  assert.equal(await evaluate('document.querySelector("#recon-result details").open'), true);
  assert.match(await evaluate('document.querySelector("#recon-result details").innerText'), /Approved intent line 2/);
  await layout(390);
  await screenshot('fintrace-narrow.png');
  await change('#intent-csv', '');
  await click('#recon-form [type=submit]');
  await wait('document.querySelector("#recon-result").innerText.includes("0 intent violations")', 'unverified without approvals');
  assert.match(await evaluate('document.querySelector("#recon-result").innerText'), /Unverified/);
  await menuHistory();
  console.log('Narrow 390×844: unknown, failover, standalone engines, provenance, history and viewport fit passed.');
  if (publicMode) {
    for (const width of [1440, 390]) {
      await size(width, 844);
      await show('overview');
      await wait('!document.querySelector("#public-controls").hidden', 'public fixture controls');
      assert.equal(await evaluate('getComputedStyle(document.querySelector("nav [data-page=settings]")).display'), 'none');
      await click('#reset-public');
      await wait('!document.querySelector("#reset-public").disabled', 'public reset');
      await show('history');
      await wait('document.querySelector("#history-result").innerText.includes("No saved runs")', 'scoped empty history');
      await layout(width);
    }
    console.log('Public demo fixture controls and reset passed at desktop and mobile widths.');
  }
  if (process.env.FINTRACE_BROWSER_V2_PASSWORD) await verifyOperations();
  if (process.env.FINTRACE_CONTROL_CLOSURE === '1') {
    await require('./browser_controls.cjs').checkControls({evaluate, wait, click, change, show, size, layout});
  }

  async function verifyOperations() {
    const selector = (task, field) => 'form[data-task="' + task + '"] [name="' + field + '"]';
    const field = (task, name, value) => change(selector(task, name), value);
    const submit = task => click('form[data-task="' + task + '"] button[type=submit]');
    const inner = (id, word) => 'document.querySelector("#' + id + '").innerText.includes(' + JSON.stringify(word) + ')';
    async function login(user) {
      await show('settings');
      const signedIn = await evaluate('!!document.querySelector("[data-ops=logout]")');
      if (signedIn) {
        await click('[data-ops=logout]');
        await wait('!!document.querySelector("form[data-task=login]")', 'logout');
      }
      await field('login', 'username', user);
      await field('login', 'password', process.env.FINTRACE_BROWSER_V2_PASSWORD);
      await submit('login');
      await wait(inner('ops-settings', 'Signed in as ' + user), user + ' authenticated');
    }

    await size(1440, 900);
    await login('requester');
    await show('spend');
    await submit('payment');
    await wait('!!document.querySelector("#ops-transactions [data-ops=view-payment]")', 'draft creation');
    await show('transactions');
    await click('#ops-transactions [data-ops=view-payment]');
    await wait('!!document.querySelector("[data-ops=submit-payment]")', 'inspect draft');
    await click('[data-ops=submit-payment]');
    await wait(inner('ops-transactions', 'awaiting approval'), 'submitted for approval');
    await layout(1440);
    await login('approver');
    await show('spend');
    await submit('decision');
    await wait('!document.querySelector("form[data-task=decision]")', 'mandate approved');
    await login('finance');
    await show('route');
    await field('route', 'strategy', 'cost');
    await submit('route');
    await wait(inner('ops-route', 'Eligible'), 'provider ranking');
    await field('route', 'operation', 'execute');
    await field('route', 'strategy', 'cost');
    await submit('route');
    await wait(inner('ops-route', '· succeeded'), 'synthetic payout');
    await show('transactions');
    await wait(inner('ops-transactions', 'Execution attempts'), 'attempt timeline');
    const info = await evaluate('JSON.parse(document.querySelector("#ops-transactions .ops-json").textContent)');
    assert.equal(info.attempts[0].observed.credit, 100000);
    assert.equal(info.budget.reserved, 0);
    await layout(1440);
    await size(390, 844);
    await show('reconcile');
    const timestamp = await evaluate('new Date().toISOString()');
    for (const [kind, actual] of [['bank', 1010], ['provider', 1000], ['beneficiary', 1000]]) {
      await field('evidence', 'kind', kind);
      await field('evidence', 'operation', 'import');
      await field('evidence', 'source', kind + '-browser');
      await field('evidence', 'csv', 'transaction,provider_reference,beneficiary,amount,currency,timestamp,fee,tax\n'
        + [info.id, info.attempts[0].submission, 'demo-supplier', actual, 'INR', timestamp, 10, 0].join(','));
      await submit('evidence');
      await wait(inner('ops-reconcile', kind + '-browser'), kind + ' import');
    }
    await submit('reconcile');
    await wait(inner('ops-reconcile', 'Intent satisfied'), 'independent evidence reconciliation');
    await layout(390);
    await show('replay');
    await field('experiment', 'volume', '20');
    await field('experiment', 'repeats', '2');
    await submit('experiment');
    await wait('!!document.querySelector("#ops-sim meter")', 'PaySim strategy comparison');
    await layout(390);
    console.log('V2 desktop and narrow: requester → approver → finance, mandate, execution, independent evidence and PaySim passed.');
  }

  async function menuHistory() {
    await show('history');
    await wait('!!document.querySelector("#history-result [data-run]")', 'saved history');
    await layout(390);
    await click('#history-result [data-run]');
    await wait('!document.querySelector("#overview").hidden', 'inspect saved run');
    await layout(390);
  }
}

async function main() {
  const tempRoot = await realpath(tmpdir());
  const profile = await realpath(await mkdtemp(join(tempRoot, 'fintrace-chromium-')));
  if (dirname(profile) !== tempRoot || !basename(profile).startsWith('fintrace-chromium-')) {
    throw Error('Unexpected temporary browser profile path');
  }
  const child = spawn(chromium, [
    '--headless', '--disable-background-networking', '--no-first-run',
    '--no-default-browser-check', '--remote-debugging-port=0',
    '--user-data-dir=' + profile, 'about:blank'
  ], {windowsHide: true, stdio: 'ignore'});
  let launchError;
  child.once('error', error => { launchError = error; });
  let page;
  try {
    const portFile = await waitFor(async () => {
      if (launchError || child.exitCode !== null) throw launchError || Error('Chromium exited early');
      return readFile(join(profile, 'DevToolsActivePort'), 'utf8').catch(() => null);
    }, 'Chromium launch');
    const port = portFile.split(/\r?\n/)[0];
    const tabs = await fetch('http://127.0.0.1:' + port + '/json/list').then(response => response.json());
    page = await connect(tabs.find(tab => tab.type === 'page').webSocketDebuggerUrl);
    await verify(page);
  } finally {
    page?.close();
    if (child.exitCode === null) {
      const exited = new Promise(resolve => child.once('exit', resolve));
      child.kill();
      await exited;
    }
    await rm(profile, {recursive: true, force: true, maxRetries: 5, retryDelay: 100});
  }
}

main().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
