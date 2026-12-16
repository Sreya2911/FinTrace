// Role and control checks on a disposable private preview, at both viewport widths.
const assert = require('node:assert/strict');

async function checkControls({evaluate, wait, click, change, show, size, layout}) {
  const select = (task, key) => '[data-task="' + task + '"] [name="' + key + '"]';
  const set = (task, key, value) => change(select(task, key), String(value));
  const text = (selector, phrase) => wait('document.querySelector(' + JSON.stringify(selector)
    + ')?.innerText.includes(' + JSON.stringify(phrase) + ')', phrase);
  const fieldValue = (task, field) => evaluate('document.querySelector(' + JSON.stringify(select(task, field)) + ').value');
  const tableValue = (selector, phrase, cell = 0) => evaluate('[...document.querySelectorAll(' + JSON.stringify(selector)
    + ')].find(row => row.innerText.includes(' + JSON.stringify(phrase) + ')).cells[' + cell + '].textContent');
  let serial = 0;
  async function submit(task, expectedError) {
    const marker = 'check' + ++serial;
    await evaluate('document.querySelector("[data-task=' + task + ']").dataset.testRequest = "' + marker + '"');
    await click('[data-test-request=' + marker + '] button[type=submit]');
    if (expectedError) await wait('document.body.innerText.includes(' + JSON.stringify(expectedError) + ')', expectedError);
    else await wait('!document.querySelector("[data-test-request=' + marker + ']")', task + ' completion');
  }
  async function login(user) {
    await show('settings');
    if (await evaluate('!!document.querySelector("[data-ops=logout]")')) {
      await click('[data-ops=logout]');
      await wait('!!document.querySelector("[data-task=login]")', 'log out');
    }
    await set('login', 'username', user);
    await set('login', 'password', process.env.FINTRACE_BROWSER_V2_PASSWORD);
    await submit('login');
    await text('#ops-settings', 'Signed in as ' + user);
  }
  async function action(name, id, expression) {
    const selector = '[data-ops=' + name + ']' + (id ? '[data-id="' + id + '"]' : '');
    const marker = 'action' + ++serial;
    await evaluate('document.querySelector(' + JSON.stringify(selector) + ').dataset.testAction="' + marker + '"');
    await click('[data-test-action=' + marker + ']');
    await wait('!document.querySelector("[data-test-action=' + marker + ']")', name + ' completion');
    if (expression) await wait(expression, name);
  }
  async function upload(selector, content) {
    await evaluate('(() => {const input=document.querySelector(' + JSON.stringify(selector)
      + ');const dt=new DataTransfer();dt.items.add(new File([' + JSON.stringify(content)
      + '],"checks.csv",{type:"text/csv"}));input.files=dt.files;input.dispatchEvent(new Event("change",{bubbles:true}));})()');
  }
  await evaluate('(() => {const original=URL.createObjectURL.bind(URL);window.checkDownloads=[];'
    + 'URL.createObjectURL=blob=>{const url=original(blob);window.checkDownloads.push({url,blob});return url};'
    + 'HTMLAnchorElement.prototype.click=function(){const row=window.checkDownloads.find(item=>item.url===this.href);'
    + 'if(row){row.name=this.download;row.blob.text().then(content=>row.content=content)}};})()');
  async function download(selector, filename, marker) {
    await evaluate('window.checkDownloads.length=0');
    await click(selector);
    await wait('window.checkDownloads.some(row=>row.name?.includes(' + JSON.stringify(filename) + ') && row.content?.includes('
      + JSON.stringify(marker) + '))', 'download ' + filename);
  }
  async function fields(task, values) {
    for (const [name, value] of Object.entries(values)) await set(task, name, value);
  }

  for (const width of [1440, 390]) {
    await size(width, width === 1440 ? 900 : 844);
    await login('finance');
    await show('overview');
    await change('#amount', '900');
    await click('#reset');
    assert.equal(await evaluate('document.querySelector("#amount").value'), '1000');
    await click('#sim-form button[type=submit]');
    await text('#sim-result', 'missed the approved deadline');
    await download('#sim-result [data-export=run]', 'fintrace-run', '"scenario": "late"');
    await show('history');
    await click('#refresh');
    await wait('!!document.querySelector("#history-result [data-run]")', 'history refresh');
    await show('reconcile');
    for (const [input, header] of [
      ['gateway', 'reference,recipient,expected_credit,expected_debit'],
      ['bank', 'reference,recipient,credit,debit,settlement_hours'],
      ['intent', 'reference,recipient,amount,max_debit,deadline_hours']
    ]) {
      await upload('#' + input + '-file', header + '\nFILE-proof,Supplier One,10,11\n');
      await wait('document.querySelector("#' + input + '-csv").value.includes("FILE-proof")', input + ' upload');
    }
    await click('#load-samples');
    await wait('document.querySelector("#intent-csv").value.includes("TX-001")', 'load fixture CSV');
    await click('#recon-form button[type=submit]');
    await text('#recon-result', '2 intent violations');
    await download('#recon-result [data-export=recon]', 'reconciliation.json', 'TX-001');

    await show('settings');
    await fields('policy', {per_transaction:150000, per_invoice:400000, daily:900000, monthly:4200000, human_threshold:0, expiry_hours:72});
    for (const name of ['allow_agents','allow_installments']) {
      await click(select('policy', name)); await click(select('policy', name));
    }
    await submit('policy');
    assert.equal(await fieldValue('policy', 'expiry_hours'), '72');
    const alias = 'closure-' + width;
    await fields('beneficiary', {name:'Supplier '+width, account_alias:alias});
    await submit('beneficiary');
    const bene = await tableValue('#ops-settings tr', alias);
    await fields('beneficiary', {id:bene, name:'Edited supplier '+width, account_alias:alias});
    await submit('beneficiary');
    await action('verify', bene, '!document.querySelector(' + JSON.stringify('[data-ops=verify][data-id="' + bene + '"]') + ')');
    await fields('invoice', {beneficiary:bene, reference:'CLOSURE-'+width, total:100000});
    await click(select('invoice', 'installments'));
    await submit('invoice');
    for (const intent of ['REJECT', 'REVOKE']) {
      await fields('invoice', {beneficiary:bene, reference:intent+'-'+width, total:100000});
      await submit('invoice');
    }
    await show('route');
    const gateway = 'QA' + width;
    await fields('provider', {code:gateway, fee:1000, tax:150, funding:2000000, capacity:3, response_ms:220, delivery_hours:4,
      prior_success:88, failure_fee:10, dependency:'review-rail', methods:'bank_transfer', beneficiaries:bene, fixture:'ambiguous'});
    for (const name of ['healthy', 'dependency_healthy']) {
      await click(select('provider', name)); await click(select('provider', name));
    }
    await submit('provider');
    await text('#ops-route', gateway);
    await login('requester');
    await fields('agent', {name:'Agent '+width, max_amount:60000, beneficiary:bene});
    await submit('agent');
    await text('#ops-settings', 'newly issued agent bearer token');
    const agent = await evaluate('[...document.querySelectorAll("#ops-settings tr")].find(row=>row.innerText.includes("Agent '
      + width + '")).querySelector("[data-ops=disable-agent]").dataset.id');
    await action('disable-agent', agent, '!document.querySelector(' + JSON.stringify('[data-ops=disable-agent][data-id="' + agent + '"]') + ')');
    await show('assistant');
    await text('#assistant-content', 'Gemini is unavailable');
    await click('#assistant-content [data-goto=spend]');
    await wait('!document.querySelector("#spend").hidden', 'manual AI fallback');
    const invoice = await evaluate('[...document.querySelector(' + JSON.stringify(select('payment', 'invoice_id'))
      + ').options].find(row=>row.textContent.includes("CLOSURE-' + width + '")).value');
    await fields('payment', {invoice_id:invoice, providers:gateway, max_debit:103000, max_fees:3000});
    await submit('payment');
    await show('transactions');
    await fields('amend', {max_debit:102000, max_fees:2000});
    await submit('amend');
    const id = await evaluate('JSON.parse(document.querySelector("#ops-transactions .ops-json").textContent).id');
    await action('submit-payment', id, '!document.querySelector("[data-ops=submit-payment]")');
    await text('#ops-transactions', 'awaiting approval');
    await change('#ops-transactions [name=payment_filter]', 'awaiting_approval');
    await wait('document.querySelector("#ops-transactions table").querySelectorAll("tbody tr").length===1', 'payout state filter');
    await change('#ops-transactions [name=payment_filter]', '');
    const reviewCases = {};
    for (const intent of ['REJECT', 'REVOKE']) {
      await show('spend');
      const extra = await evaluate('[...document.querySelector(' + JSON.stringify(select('payment','invoice_id'))
        + ').options].find(option=>option.textContent.includes("' + intent + '-' + width + '")).value');
      await fields('payment', {invoice_id:extra, providers:gateway, max_debit:103000, max_fees:3000});
      await submit('payment');
      await show('transactions');
      const candidate = await evaluate('JSON.parse(document.querySelector("#ops-transactions .ops-json").textContent).id');
      reviewCases[intent] = candidate;
      await action('submit-payment', candidate, '!document.querySelector("[data-ops=submit-payment]")');
    }
    await layout(width);
    await login('approver');
    await show('spend');
    await fields('decision', {payment:id});
    await submit('decision');
    await fields('decision', {payment:reviewCases.REJECT, decision:'reject', reason:'Rejected in independent browser review'});
    await submit('decision');
    assert.equal(await evaluate('!!document.querySelector("[data-task=policy]")'), false);
    await show('transactions');
    await action('view-payment', reviewCases.REVOKE, '!!document.querySelector("[data-task=revoke]")');
    await fields('revoke', {reason:'Revoked in independent browser review'});
    await submit('revoke');
    await text('#ops-transactions', 'Revoked in independent browser review');
    await login('finance');
    await show('route');
    for (const strategy of ['cost','speed','reliability','balanced']) {
      await fields('route', {payment:id,strategy});
      await submit('route');
      await text('#ops-route', 'Eligible');
    }
    await fields('route', {payment:id,operation:'execute'});
    await submit('route');
    await text('#ops-route', '· unknown');
    await show('transactions');
    await action('recover', id);
    await text('#ops-transactions', 'unknown');
    await fields('provider-event', {state:'processing'});
    await submit('provider-event');
    await fields('provider-event', {state:'succeeded'});
    await submit('provider-event');
    await text('#ops-transactions', '· succeeded');
    const record = await evaluate('JSON.parse(document.querySelector("#ops-transactions .ops-json").textContent)');
    const ref = record.attempts[0].submission;
    assert.equal(record.budget.reserved, 0);

    await show('reconcile');
    const now = await evaluate('new Date().toISOString()');
    const raw = 'beneficiary,Value,currency,timestamp\n'+alias+',1011.50,INR,'+now;
    const bank = {kind:'bank',source:'bank-'+width,mapping:'{"amount":"Value"}'};
    await fields('evidence', bank);
    await upload(select('evidence','file'), raw);
    await wait('document.querySelector(' + JSON.stringify(select('evidence','csv')) + ').value.includes("Value")', 'mapped evidence upload');
    await submit('evidence');
    await text('#ops-reconcile', 'Evidence result');
    await fields('evidence', {...bank,csv:raw,operation:'import'});
    await submit('evidence');
    const batch = await tableValue('#ops-reconcile tr','bank-'+width);
    await action('view-import', batch, 'document.querySelector("#ops-reconcile .ops-json").textContent.includes("bank-' + width + '")');
    const evidence = await evaluate('JSON.parse(document.querySelector("#ops-reconcile .ops-json").textContent).rows[0].id');
    await fields('link', {payment:id,evidence,allocated:101150,note:'Reviewed consolidated debit'});
    await submit('link');
    await fields('reconcile', {payment:id});
    await submit('reconcile');
    await text('#ops-reconcile', 'Intent unverified');
    const issue = await evaluate('[...document.querySelectorAll("#ops-reconcile tr")].find(row=>row.cells[0]?.textContent==="'
      + id + '" && row.innerText.includes("missing evidence")).querySelector("[data-ops=view-exception]").dataset.id');
    await action('view-exception', issue, '!!document.querySelector("[data-task=exception]")');
    for (const state of ['investigating','awaiting_evidence','resolved']) {
      await fields('exception',{state,note:'Synthetic evidence review '+state});
      await submit('exception');
    }
    await change('#ops-reconcile [name=exception_filter]', 'resolved');
    await text('#ops-reconcile', 'resolved');
    await change('#ops-reconcile [name=exception_filter]', '');
    await download('#ops-reconcile [data-ops=export-evidence]', 'fintrace-evidence.csv', 'bank-'+width);
    for (const kind of ['provider','beneficiary']) {
      await fields('evidence',{kind,source:kind+'-'+width,operation:'import',
        csv:'transaction,provider_reference,beneficiary,amount,currency,timestamp,fee,tax\n'
          + [id,ref,alias,1000,'INR',now,10,1.5].join(',')});
      await submit('evidence');
    }
    await fields('reconcile',{payment:id});
    await submit('reconcile');
    await text('#ops-reconcile','Intent satisfied');
    await show('anomalies');
    if (await evaluate('!!document.querySelector("[data-phase3=model]")')) {
      await click('[data-phase3=model]');
      await text('#anomaly-content', 'Model evaluation loaded');
    } else await text('#anomaly-content','Isolation Forest is unavailable');

    await show('replay');
    await upload(select('experiment','historical_file'),'amount\n50\n60\n70\n80\n');
    await wait('document.querySelector(' + JSON.stringify(select('experiment','historical_csv')) + ').value.includes("80")', 'historical amounts upload');
    const assumptions = {deadline:18, agent_limit:95000, fee_cap:2600, budget:3000000,
      retry:2, retry_backoff_ms:75, network_outage:3, amount_min:20000, amount_max:90000,
      weights:{cost:4,speed:1,reliability:3,risk:2,load:2},
      providers:[{code:'X',network:'shared',fee:100,tax:10,failure_fee:4,success:90,outage:2,
        latency:120,delivery_hours:5,delivery_tail:9,funding:2000000,capacity:5},
      {code:'Y',network:'other',fee:150,tax:5,failure_fee:0,success:95,outage:1,
        latency:100,delivery_hours:3,delivery_tail:7,funding:2000000,capacity:4}]};
    await fields('experiment',{assumptions:'{invalid'});
    await submit('experiment','JSON');
    await fields('experiment',{assumptions:JSON.stringify(assumptions),volume:15,repeats:2,
      seed:73,scenario:'shared_outage',distribution:'historical'});
    await submit('experiment');
    const config = await evaluate('JSON.parse(document.querySelector("#ops-sim .ops-json").textContent).assumptions');
    for (const [name,value] of Object.entries(assumptions)) assert.deepEqual(config[name === "budget" ? "volume_budget" : name],value,name);
    await action('view-experiment', await evaluate('document.querySelector("#ops-sim [data-ops=view-experiment]").dataset.id'));
    await download('#ops-sim [data-ops=export-experiment]','fintrace-experiment','"shared_outage"');
    await wait('document.querySelector("#ops-sim [data-ops=export-experiment]:enabled") !== null', 'workspace refresh after experiment export');
    await finalizeConditionalControls(width, id, invoice);
    await layout(width);
    console.log('Individual controls at width ' + width + ': policy, beneficiary, invoice, agent, revisions, filters, ranking, recovery, CSV upload/preview/mapping/export, exception workflow, and historical PaySim overrides passed.');
  }

  async function finalizeConditionalControls(width, payment, invoice) {
    await evaluate('window.realBrowserFetch = window.fetch.bind(window); window.fetch=(path,options)=>{'
      + ' const route=String(path); const response=data=>Promise.resolve(new Response(JSON.stringify(data),{headers:{"Content-Type":"application/json"}}));'
      + ' if(route==="/api/v2/anomalies") return response({dataset:"ui-contract-fixture",metrics:{precision:.8,recall:.7,f1:.74}});'
      + ' if(route.endsWith("/anomaly")||route.endsWith("/anomaly-review")) return response({status:"flagged",'
      + ' score:.6,threshold:0,context:{fees_paise:{observed:1800,p05:100,p95:500,outside_reference_range:true}},'
      + ' review:route.endsWith("/anomaly-review")?{disposition:"investigate",note:"reviewed fixture"}:null});'
      + ' return realBrowserFetch(path,options); };'
      + ' window.dispatchEvent(new CustomEvent("fintrace-context",{detail:' + JSON.stringify({
        actor:{id:-1,role:'finance',slug:'browser-mock'}, integrations:{ai:{available:false},cashfree:{available:false},isolation_forest:{available:true}},
        payments:[{id:payment,state:'succeeded',reconciliation_state:'verified'}], invoices:[]
      }) + '}));');
    await show('anomalies');
    await wait('!!document.querySelector("[data-phase3=model]")','mocked model control availability');
    await click('[data-phase3=model]');
    await text('#anomaly-content','Model evaluation loaded');
    await change('[data-feature=anomaly-score] [name=payment]', String(payment));
    await change('[data-feature=anomaly-score] [name=threshold]', '0');
    await click('[data-feature=anomaly-score] button[type=submit]');
    await text('#anomaly-content','outside range');
    await change('[data-feature=anomaly-review] [name=disposition]', 'investigate');
    await change('[data-feature=anomaly-review] [name=note]', 'reviewed fixture');
    await click('[data-feature=anomaly-review] button[type=submit]');
    await text('#anomaly-content','Latest review');
    await login('requester');
    await evaluate('window.fetch=(path,options)=>{const route=String(path);'
      + ' const response=data=>Promise.resolve(new Response(JSON.stringify(data),{headers:{"Content-Type":"application/json"}}));'
      + ' if(route==="/api/v2/assistant/ask") return response({text:"Fixture explanation",grounded:true,evidence:["payment:1"]});'
      + ' if(route==="/api/v2/assistant/extract") return response({fields:{amount:50000},evidence:["invoice:' + invoice + '"],'
      + ' draft:{invoice_id:' + invoice + ',amount:50000,max_debit:52000,max_fees:2000,deadline:"2040-12-01T12:00:00+00:00",'
      + ' providers:["A"],partial:true,request_key:"review-browser-' + width + '"}}); return realBrowserFetch(path,options); };'
      + ' window.dispatchEvent(new CustomEvent("fintrace-context",{detail:' + JSON.stringify({
        actor:{id:-2,role:'requester',slug:'browser-mock'}, integrations:{ai:{available:true,model:'browser-contract-fixture'},
          isolation_forest:{available:false},cashfree:{available:false}}, payments:[],
        invoices:[{id:invoice,reference:'Synthetic browser fixture'}]
      }) + '}));');
    await show('assistant');
    await wait('!!document.querySelector("[data-feature=ask]")','mocked Gemini control availability');
    await change('[data-feature=ask] [name=instruction]', 'Why was this synthetic payment approved?');
    await click('[data-feature=ask] button[type=submit]');
    await text('#assistant-content','Model explanation with backend references');
    await change('[data-feature=extract] [name=invoice]', String(invoice));
    await change('[data-feature=extract] [name=instruction]', 'Pay ₹500 by December 1 with total debit ₹520.');
    await click('[data-feature=extract] button[type=submit]');
    await text('#assistant-content','Review the extracted fields');
    await click('[data-phase3=prefill]');
    await wait('!document.querySelector("#spend").hidden','prefilled manual draft');
    assert.equal(await fieldValue('payment','amount'),'50000');
    assert.equal(await fieldValue('payment','invoice_id'),String(invoice));
    await evaluate('window.fetch=window.realBrowserFetch');
    console.log('Conditional Assistant and anomaly form rendering, review and prefill passed with mocked responses at width ' + width + '.');
  }
}

module.exports = {checkControls};
