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

async function waitFor(check, label, attempts = 100) {
  for (let attempt = 0; attempt < attempts; attempt++) {
    const result = await check();
    if (result) return result;
    await sleep(100);
  }
  throw Error(label + ' timed out');
}

function within(operation, milliseconds, label) {
  let timer;
  const deadline = new Promise((_, reject) => {
    timer = setTimeout(() => reject(Error(label + ' timed out')), milliseconds);
  });
  return Promise.race([operation, deadline]).finally(() => clearTimeout(timer));
}

async function connect(debuggerUrl) {
  const socket = new WebSocket(debuggerUrl);
  try {
    await within(new Promise((resolve, reject) => {
      socket.addEventListener('open', resolve, {once: true});
      socket.addEventListener('error', () => reject(Error('DevTools WebSocket could not connect')), {once: true});
    }), 4000, 'WebSocket handshake');
  } catch (error) {
    socket.close();
    throw error;
  }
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
    close: () => {
      for (const request of pending.values()) {
        clearTimeout(request.timer);
        request.reject(Error('DevTools connection closed'));
      }
      pending.clear();
      socket.close();
    },
    send(method, params = {}) {
      if (socket.readyState !== WebSocket.OPEN) return Promise.reject(Error('DevTools connection closed'));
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
    if (localPreview) {
      const oldBinding = await evaluate('publicBinding');
      const reply = await page.send('Runtime.evaluate', {
        expression: 'window.resetTab = window.open("", "_blank"); if (window.resetTab) {'
          + 'window.resetTab.sessionStorage.removeItem(bindingStorage); window.resetTab.location = location.origin; }'
          + ' Boolean(window.resetTab)',
        userGesture: true, returnByValue: true
      });
      assert.equal(reply.result.value, true, 'Opened a second tab using the same browser profile');
      try {
        await wait('window.resetTab.document.querySelector("#public-controls")?.hidden === false'
          + ' && Boolean(window.resetTab.sessionStorage.getItem(bindingStorage))', 'second tab session');
        await evaluate('window.resetTab.document.querySelector("#reset-public").click()');
        await wait('publicSessionLost && !document.querySelector("#sim-result").textContent', 'other-tab reset invalidates stale UI');
        const stale = await page.send('Runtime.evaluate', {
          expression: 'fetch("/api/simulate", {method:"POST", headers:{"Content-Type":"application/json",'
            + '"X-FinTrace-Demo-Binding":' + JSON.stringify(oldBinding) + '},body:JSON.stringify({scenario:"late",'
            + 'amount:100000,max_debit:102000,deadline:24,request_key:"stale-tab"})}).then(response => response.status)',
          awaitPromise: true, returnByValue: true
        });
        assert.equal(stale.result.value, 401, 'Replacement cookie cannot authorize the stale binding');
      } finally {
        await evaluate('window.resetTab.close()');
      }
      await show('overview');
      await click('#reset-public');
      await wait('!publicSessionLost && !document.querySelector("#reset-public").disabled', 'resume after cross-tab reset');
      console.log('Cross-tab reset discarded stale UI and rejected the stale request on the server.');
    }
    await page.send('Network.clearBrowserCookies');
    await show('overview');
    await run();
    await wait('document.querySelector("#error").textContent.includes("Reset this demo session")', 'lost session notice');
    assert.equal(await evaluate('document.querySelector("#sim-result").textContent'), '');
    assert.equal(await evaluate('sessionStorage.getItem("fintrace.pendingSimulationKeys")'), null);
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
  if (!chromium || !(localPreview || hostedPreview) || target.username || target.password) {
    throw Error('Use a loopback preview or enable FINTRACE_BROWSER_PUBLIC=1 for an HTTPS demo without private checks.');
  }
  const started = performance.now();
  const tempRoot = await realpath(tmpdir());
  const profile = await realpath(await mkdtemp(join(tempRoot, 'fintrace-chromium-')));
  if (dirname(profile) !== tempRoot || !basename(profile).startsWith('fintrace-chromium-')) {
    throw Error('Unexpected temporary browser profile path');
  }
  let stage = 'Chromium spawn';
  let executable = chromium;
  let version = 'unavailable';
  let child;
  let page;
  let exited;
  let launchError;
  const diagnostics = [];
  try {
    executable = await realpath(chromium);
    console.log('Chromium executable: ' + executable.replace(/[\r\n]/g, ''));
    child = spawn(executable, [
      '--headless', '--disable-background-networking', '--no-first-run',
      '--no-default-browser-check', '--remote-debugging-port=0',
      '--user-data-dir=' + profile, 'about:blank'
    ], {windowsHide: true, stdio: ['ignore', 'pipe', 'pipe']});
    exited = new Promise(resolve => child.once('close', resolve));
    child.on('error', error => { launchError = error; });
    for (const stream of [child.stdout, child.stderr]) {
      stream.on('data', chunk => {
        // Retain only known diagnostic phrases. Browser output can include URLs and profile paths.
        const patterns = /DevTools listening|sandbox|zygote|crashpad|permission denied|shared memory|address already in use|failed to move to new namespace|ERROR:[a-z_]+\.cc:\d+/gi;
        for (const match of String(chunk).matchAll(patterns)) {
          diagnostics.push(match[0]);
          if (diagnostics.length > 20) diagnostics.shift();
        }
      });
    }
    await within(new Promise((resolve, reject) => {
      child.once('spawn', resolve);
      child.once('error', reject);
    }), 3000, stage);

    stage = 'DevToolsActivePort discovery';
    const portFile = await waitFor(async () => {
      if (launchError || child.exitCode !== null || child.signalCode) {
        throw launchError || Error('Chromium exited before writing DevToolsActivePort');
      }
      try {
        return await readFile(join(profile, 'DevToolsActivePort'), 'utf8') || null;
      } catch (error) {
        if (error.code !== 'ENOENT') throw error;
        return null;
      }
    }, stage, 300);
    const port = Number(portFile.split(/\r?\n/, 1)[0]);
    if (!Number.isInteger(port) || port < 1 || port > 65535) throw Error('Invalid DevTools port');

    stage = 'DevTools HTTP connection';
    const endpoint = 'http://127.0.0.1:' + port;
    const signal = AbortSignal.timeout(4000);
    const get = async path => {
      const response = await fetch(endpoint + path, {signal});
      if (!response.ok) throw Error('DevTools HTTP ' + response.status);
      return response.json();
    };
    const [info, tabs] = await Promise.all([get('/json/version'), get('/json/list')]);
    version = /^[\w ./-]{1,100}$/.test(info.Browser) ? info.Browser : 'unavailable';
    const tab = tabs.find(tab => tab.type === 'page');
    if (!tab?.webSocketDebuggerUrl) throw Error('DevTools reported no page target');

    stage = 'WebSocket connection';
    page = await connect(tab.webSocketDebuggerUrl);
    stage = 'Application assertions';
    await within(verify(page), 120000, stage);
  } catch (error) {
    throw Error(stage + ': ' + error.message, {cause: error});
  } finally {
    await cleanupBrowser(page, async () => {
      if (child?.pid && child.exitCode === null && !child.signalCode) {
        child.kill();
        try {
          await within(exited, 3000, 'Chromium shutdown');
        } catch {
          child.kill('SIGKILL');
          await within(exited, 3000, 'Chromium forced shutdown');
        }
      }
    }, async () => {
      console.log('Chromium summary: ' + JSON.stringify({
        stage, version, elapsedMs: Math.round(performance.now() - started),
        exitCode: child?.exitCode ?? null, signal: child?.signalCode ?? null, diagnostics
      }));
      await rm(profile, {recursive: true, force: true, maxRetries: 5, retryDelay: 100});
    });
  }
}

async function cleanupBrowser(page, stop, removeProfile) {
  try {
    page?.close();
  } finally {
    try {
      await stop();
    } finally {
      await removeProfile();
    }
  }
}

if (require.main === module) {
  main().catch(error => {
    console.error(error);
    process.exitCode = 1;
  });
}
module.exports = {cleanupBrowser};
