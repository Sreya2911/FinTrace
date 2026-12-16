'use strict';

(() => {
  const node = id => document.getElementById(id);
  const safe = value => String(value ?? '—').replace(/[&<>"']/g, char => (
    {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[char]
  ));
  const currency = new Intl.NumberFormat('en-IN', {style: 'currency', currency: 'INR'});
  const amount = value => value == null ? '—' : currency.format(value / 100);
  const label = value => String(value || '').replaceAll('_', ' ');
  let token = sessionStorage.getItem('fintrace.ops.session') || '';
  let context = null;
  let transaction = null;
  let experiment = null;
  let report = null;
  let matching = null;
  let routing = null;
  let issue = null;
  let importHistory = [];
  let exceptionHistory = [];
  let experimentHistory = [];
  let message = '';
  let lastAction = '';
  let paymentFilter = '';
  let exceptionFilter = '';

  async function api(path, body) {
    const response = await fetch('/api/v2/' + path, {
      method: body === undefined ? 'GET' : 'POST',
      headers: {...(body === undefined ? {} : {'Content-Type': 'application/json'}),
                ...(token ? {Authorization: 'Bearer ' + token} : {})},
      body: body === undefined ? undefined : JSON.stringify(body)
    });
    const data = await response.json();
    if (!response.ok) {
      if (response.status === 401 && path !== 'login') clearSession();
      throw Error(data.error || 'Request failed');
    }
    return data;
  }

  function clearSession() {
    token = '';
    sessionStorage.removeItem('fintrace.ops.session');
    context = transaction = experiment = report = matching = routing = issue = null;
    paymentFilter = exceptionFilter = '';
    importHistory = [];
    exceptionHistory = [];
    experimentHistory = [];
  }

  async function refresh() {
    if (!token) return render();
    context = await api('context');
    const finance = context.actor.role === 'finance';
    const human = context.actor.role !== 'agent';
    [importHistory, exceptionHistory, experimentHistory] = await Promise.all([
      finance ? api('evidence') : [], finance ? api('exceptions') : [], human ? api('experiments') : []
    ]);
    render();
  }

  function option(value, title = value) {
    return '<option value="' + safe(value) + '">' + safe(title) + '</option>';
  }
  function input(name, title, value = '', type = 'text', other = '') {
    return '<label>' + safe(title) + '<input name="' + name + '" type="' + type + '" value="' + safe(value)
      + '" ' + other + '></label>';
  }
  function select(name, title, options) {
    return '<label>' + safe(title) + '<select name="' + name + '" required>' + options.join('') + '</select></label>';
  }
  function checked(name, title, value = false) {
    return '<label class="ops-check"><input name="' + name + '" type="checkbox"' + (value ? ' checked' : '') + '>'
      + safe(title) + '</label>';
  }
  function textarea(name, title, required = false, content = '') {
    return '<label>' + safe(title) + '<textarea name="' + name + '" rows="4" '
      + (required ? 'required' : '') + '>' + safe(content) + '</textarea></label>';
  }
  function form(task, title, fields, button) {
    return '<form class="ops-form" data-task="' + task + '"><h3>' + safe(title) + '</h3><div class="ops-fields">'
      + fields.join('') + '</div><button class="primary" type="submit">' + safe(button) + '</button></form>';
  }
  function action(task, title, id = '') {
    return '<button type="button" class="secondary" data-ops="' + task + '" data-id="' + safe(id) + '">' + safe(title) + '</button>';
  }
  function table(headers, rows) {
    if (!rows.length) return '<p class="ops-empty">No records yet.</p>';
    return '<div class="scroll"><table><thead><tr>' + headers.map(head => '<th scope="col">' + safe(head) + '</th>').join('')
      + '</tr></thead><tbody>' + rows.map(row => '<tr>' + row.map(cell => '<td>' + cell + '</td>').join('') + '</tr>').join('')
      + '</tbody></table></div>';
  }
  function panel(title, body) {
    return '<div class="panel ops-panel"><h2>' + safe(title) + '</h2>' + body + '</div>';
  }
  function jsonReport(value) {
    return '<details><summary>View source values</summary><pre class="ops-json">' + safe(JSON.stringify(value, null, 2)) + '</pre></details>';
  }
  function role(...roles) {
    return context && roles.includes(context.actor.role);
  }
  function notice() {
    return message ? '<p class="ops-notice" role="status">' + safe(message) + '</p>' : '';
  }
  function protectedPanel(title, html) {
    return panel(title, notice() + (context ? html : '<p>Sign in on Settings to open the organization workspace.</p>'));
  }

  function settings() {
    if (!context) return protectedPanel('Organization workspace', '').replace('</div>', form('login', 'Sign in', [
      input('organization', 'Organization', 'synthetic-demo', 'text', 'required'),
      input('username', 'Username', '', 'text', 'autocomplete="username" required'),
      input('password', 'Password', '', 'password', 'autocomplete="current-password" required')
    ], 'Sign in') + '</div>');
    const actor = context.actor;
    let body = '<p>Signed in as <strong>' + safe(actor.username) + '</strong> · ' + safe(actor.role)
      + ' · ' + safe(actor.slug) + '</p>' + action('logout', 'Sign out');
    if (role('finance')) {
      const policy = context.policy?.body || {
        per_transaction: 200000, per_invoice: 500000, daily: 1000000, monthly: 5000000,
        human_threshold: 0, expiry_hours: 48, allow_agents: true, allow_installments: true
      };
      const caps = [
        ['per_transaction', 'Per payment debit cap (paise)'], ['per_invoice', 'Invoice obligation cap (paise)'],
        ['daily', 'Daily budget (paise)'], ['monthly', 'Monthly budget (paise)'],
        ['human_threshold', 'Automatic approval ceiling (paise)'], ['expiry_hours', 'Approval validity (hours)']
      ];
      body += form('policy', 'Spending policy', [
        ...caps.map(([key, title]) => input(key, title, policy[key], 'number', 'min="0" step="1" required')),
        checked('allow_agents', 'Allow registered agents', policy.allow_agents),
        checked('allow_installments', 'Allow invoice installments', policy.allow_installments)
      ], 'Publish policy version');
      body += form('beneficiary', 'Create or update beneficiary', [
        input('id', 'Existing ID (optional)', '', 'number', 'min="1" step="1"'),
        input('name', 'Name', '', 'text', 'required'), input('account_alias', 'Synthetic account alias', '', 'text', 'required')
      ], 'Save beneficiary');
      body += table(['ID', 'Beneficiary', 'Alias', 'Verification'], context.beneficiaries.map(row => [
        row.id, safe(row.name), safe(row.account_alias),
        row.verified_at ? 'Verified · v' + row.version : action('verify', 'Verify synthetic beneficiary', row.id)
      ]));
      const verified = context.beneficiaries.filter(row => row.verified_at);
      if (verified.length) body += form('invoice', 'Record invoice', [
        select('beneficiary', 'Verified beneficiary', verified.map(row => option(row.id, row.name))),
        input('reference', 'Invoice reference', '', 'text', 'required'),
        input('total', 'Invoice total (paise)', 100000, 'number', 'min="1" step="1" required'),
        checked('installments', 'Permit installments')
      ], 'Save invoice');
    }
    if (role('requester') && context.beneficiaries.some(row => row.verified_at)) {
      body += form('agent', 'Issue an agent token', [
        input('name', 'Agent name', '', 'text', 'required'),
        input('max_amount', 'Agent payment cap (paise)', 50000, 'number', 'min="1" step="1" required'),
        select('beneficiary', 'Permitted beneficiary', context.beneficiaries.filter(row => row.verified_at)
          .map(row => option(row.id, row.name)))
      ], 'Create agent');
    }
    if (role('requester', 'finance')) body += table(['Agent', 'Status', 'Action'], context.agents.map(row => [
      safe(row.name), row.enabled ? 'Enabled' : 'Disabled', row.enabled ? action('disable-agent', 'Revoke agent token', row.id) : '—'
    ]));
    return protectedPanel('Organization settings', body);
  }

  function spending() {
    if (!context) return protectedPanel('Payment governance', '');
    const usage = context.budget || {};
    let body = context.policy ? '<p>Active policy version ' + context.policy.version + '</p>' : '<p>No published policy.</p>';
    body += table(['Budget', 'Reserved', 'Net expenditure', 'Policy cap'], Object.entries(usage).map(([period, entry]) => [
      safe(label(period)), amount(entry.reserved), amount(entry.spent), amount(context.policy?.body[period])
    ]));
    if (role('requester', 'agent') && context.invoices.length) {
      const date = new Date(Date.now() + 2 * 86400000).toISOString().slice(0, 16);
      body += form('payment', 'Create payment draft', [
        select('invoice_id', 'Invoice', context.invoices.map(row => option(row.id, row.reference + ' · ' + amount(row.total)))),
        input('amount', 'Beneficiary credit (paise)', 100000, 'number', 'min="1" step="1" required'),
        input('max_debit', 'Maximum total debit (paise)', 103000, 'number', 'min="1" step="1" required'),
        input('max_fees', 'Cumulative fee and tax cap (paise)', 3000, 'number', 'min="0" step="1" required'),
        input('deadline', 'Settlement deadline (UTC)', date, 'datetime-local', 'required'),
        input('providers', 'Approved provider codes, comma-separated', context.providers.map(row => row.code).join(','), 'text', 'required'),
        select('method', 'Payment method', [option('bank_transfer', 'Bank transfer'), option('instant', 'Instant')]),
        input('request_key', 'Request identifier', crypto.randomUUID(), 'text', 'required'),
        checked('partial', 'Authorize this installment')
      ], 'Create draft');
    }
    const approvable = context.payments.filter(row => row.state === 'awaiting_approval');
    if (role('approver') && approvable.length) {
      body += table(['Request', 'Invoice', 'Beneficiary', 'Debit cap', 'Deadline', 'Origin'], approvable.map(row => [
        row.id, safe(context.invoices.find(item => item.id === row.invoice)?.reference),
        safe(context.beneficiaries.find(item => item.id === row.beneficiary)?.name),
        amount(row.body.max_debit), safe(row.body.deadline), row.agent ? 'Registered agent #' + row.agent : 'Human requester'
      ]));
      body += form('decision', 'Review request', [
      select('payment', 'Awaiting approval', approvable.map(row => option(row.id, '#' + row.id + ' · ' + amount(row.amount)))),
      select('decision', 'Decision', [option('approve', 'Approve and reserve budget'), option('reject', 'Reject')]),
      input('reason', 'Reason when rejecting')
      ], 'Record decision');
    }
    return protectedPanel('Payment governance', body);
  }

  function providerPanel() {
    if (!role('finance')) return protectedPanel('Organization routing', '<p>A finance operator configures and executes payouts.</p>');
    const authorized = context.payments.filter(row => row.state === 'authorized');
    let body = table(['Provider', 'Available funding', 'Dependency', 'Capacity', 'Health'], context.providers.map(row => [
      safe(row.code), amount(row.funding), safe(row.body.dependency), row.body.capacity,
      row.body.healthy && row.body.dependency_healthy ? 'Available' : 'Unavailable'
    ]));
    if (authorized.length) body += form('route', 'Compare or execute authorized payment', [
      select('payment', 'Payment', authorized.map(row => option(row.id, '#' + row.id + ' · ' + amount(row.amount)))),
      select('strategy', 'Ranking strategy', ['cost', 'speed', 'reliability', 'balanced'].map(value => option(value, label(value)))),
      ...(context.integrations.cashfree.available ? [select('mode', 'Execution environment',
        [option('synthetic', 'Synthetic fixture'), option('cashfree_sandbox', 'Cashfree sandbox')])] : []),
      select('operation', 'Action', [option('route', 'Compare eligible providers'), option('execute', 'Execute synthetic payment')]),
      input('key', 'Execution identifier', crypto.randomUUID(), 'text', 'required')
    ], 'Apply action');
    if (routing) body += table(['Provider', 'Decision', 'Quote', 'Delivery p90', 'Score', 'Performance'], routing.routes.map(row => [
      safe(row.code), row.eligible ? 'Eligible' : safe(row.reasons.join(', ')), amount(row.debit),
      row.performance.delivery_p90_hours + ' h', safe(row.score), safe(label(row.performance.metric_state)) + ' · ' + row.performance.samples
    ])) + jsonReport(routing);
    body += form('provider', 'Save provider configuration', [
      input('code', 'Provider code', '', 'text', 'required'),
      input('fee', 'Fee (paise)', 1000, 'number', 'min="0" required'),
      input('tax', 'Tax (paise)', 0, 'number', 'min="0" required'),
      input('funding', 'Funding (paise)', 20000000, 'number', 'min="0" required'),
      input('capacity', 'Concurrent capacity', 10, 'number', 'min="1" required'),
      input('response_ms', 'Response time (milliseconds)', 150, 'number', 'min="0" required'),
      input('delivery_hours', 'Expected delivery (hours)', 12, 'number', 'min="1" required'),
      input('prior_success', 'Cold-start success estimate (%)', 80, 'number', 'min="0" max="100" required'),
      input('failure_fee', 'Known failure charge (paise)', 0, 'number', 'min="0" required'),
      input('dependency', 'Shared dependency', 'network-1', 'text', 'required'),
      input('methods', 'Methods, comma-separated', 'bank_transfer,instant', 'text', 'required'),
      input('beneficiaries', 'Restricted beneficiary IDs (optional)'),
      select('fixture', 'Synthetic outcome', ['normal', 'ambiguous', 'pre_submission_failure', 'temporary_failure', 'late', 'short']
        .map(value => option(value, label(value)))),
      checked('healthy', 'Provider healthy', true), checked('dependency_healthy', 'Dependency healthy', true)
    ], 'Save provider');
    return protectedPanel('Organization routing', body);
  }

  function evidencePanel() {
    if (!role('finance')) return protectedPanel('Independent evidence and exceptions', '<p>Finance operators import and review payment evidence.</p>');
    let body = form('evidence', 'Import independent CSV evidence', [
      select('kind', 'Evidence type', ['invoice', 'approval', 'provider', 'bank', 'beneficiary'].map(value => option(value))),
      input('source', 'Source label', 'synthetic-report', 'text', 'required'),
      input('file', 'Load CSV', '', 'file', 'accept=".csv,text/csv"'),
      select('operation', 'Action', [option('preview', 'Validate and preview'), option('import', 'Store source records')]),
      textarea('mapping', 'Column mapping JSON (optional)', false, '{}'),
      textarea('csv', 'CSV data', true)
    ], 'Process evidence');
    body += '<p>Download sample CSVs · <a href="/samples/v2-invoice.csv" download>Invoice</a> · '
      + '<a href="/samples/v2-approval.csv" download>Approval</a> · <a href="/samples/v2-provider.csv" download>Provider</a> · '
      + '<a href="/samples/v2-evidence.csv" download>Sender bank</a> · <a href="/samples/v2-beneficiary.csv" download>Beneficiary</a></p>'
      + action('export-evidence', 'Export evidence CSV');
    body += table(['Import', 'Source', 'Type', 'Records'], importHistory.map(row => [
      row.id, safe(row.source), safe(row.kind), action('view-import', 'Inspect import', row.id)
    ]));
    if (lastAction && matching) body += '<h3>Evidence result</h3>' + jsonReport(matching);
    if (context.payments.some(row => row.budget || ['authorized', 'submitted', 'processing', 'unknown', 'succeeded', 'failed', 'reversed'].includes(row.state))) {
      const items = context.payments.filter(row => ['authorized', 'submitted', 'processing', 'unknown', 'succeeded', 'failed', 'reversed'].includes(row.state));
      const choices = items.map(row => option(row.id, '#' + row.id + ' · ' + label(row.state)));
      body += form('reconcile', 'Verify a payment', [select('payment', 'Payment', choices)], 'Reconcile payment');
      body += form('link', 'Review and allocate evidence', [
        select('payment', 'Payment', choices),
        input('evidence', 'Evidence ID', '', 'number', 'min="1" required'),
        input('allocated', 'Attributed amount (paise)', '', 'number', 'min="1" required'),
        input('note', 'Why this evidence belongs to the payment', '', 'text', 'required')
      ], 'Record manual review');
    }
    if (report) body += '<h3>Payment #' + report.payment_id + ' · ' + safe(label(report.financial))
      + ' · Intent ' + safe(label(report.intent)) + '</h3>'
      + table(['Value', 'Expected', 'Observed'], [
        ['Beneficiary credit', amount(report.expected.credit), amount(report.observed.credit)],
        ['Sender debit', amount(report.expected.debit), amount(report.observed.debit)]
      ]) + jsonReport(report);
    body += '<h3>Exception queue</h3>' + select('exception_filter', 'Exception state', [option('', 'All states'),
      ...Array.from(new Set(exceptionHistory.map(row => row.state)), value => option(value, label(value)))])
      + table(['Payment', 'Classification', 'Severity', 'State', 'Action'],
        exceptionHistory.filter(row => !exceptionFilter || row.state === exceptionFilter).map(row => [
      row.payment, safe(label(row.classification)), safe(row.severity), safe(label(row.state)), action('view-exception', 'Inspect', row.id)
    ]));
    if (issue) {
      body += '<h3>Exception #' + issue.id + ' · ' + safe(label(issue.state)) + '</h3>'
        + '<p>' + safe(issue.snapshot.next_action) + '</p>' + jsonReport(issue);
      if (issue.state !== 'resolved') body += form('exception', 'Record investigation decision', [
        select('id', 'Exception', [option(issue.id)]),
        select('state', 'State', ['investigating', 'awaiting_evidence', 'resolved'].map(value => option(value, label(value)))),
        select('assigned', 'Finance operator', context.finance_users.map(row => option(row.id, row.username))),
        textarea('note', 'Investigation or resolution note', true),
        ...(['financial_mismatch', 'intent_violation'].includes(issue.classification)
          ? [checked('accept_partial', 'Accept confirmed partial credit for invoice remainder review')] : [])
      ], 'Save review');
    }
    return protectedPanel('Independent evidence and exceptions', body);
  }

  function chart(data, max) {
    return '<div class="ops-chart" aria-label="Mean confirmed payments">' + Object.entries(data).map(([strategy, entry]) => (
      '<div><span>' + safe(label(strategy)) + '</span><meter min="0" max="' + max + '" value="' + entry.means.successful
      + '">' + entry.means.successful + '</meter><strong>' + entry.means.successful + '</strong></div>'
    )).join('') + '</div>';
  }

  function simulationPanel() {
    if (!role('requester', 'approver', 'finance')) return protectedPanel('Strategy experiments', '');
    let body = form('experiment', 'Compare payout strategies', [
      select('scenario', 'Stress scenario', context.simulation_scenarios.map(value => option(value, label(value)))),
      input('volume', 'Transactions per run', 100, 'number', 'min="1" max="1000" required'),
      input('repeats', 'Evaluation runs', 5, 'number', 'min="1" max="30" required'),
      input('seed', 'Random seed', 42, 'number', 'min="0" max="4294967295" required'),
      select('distribution', 'Amount distribution', ['uniform', 'triangular', 'historical'].map(value => option(value))),
      input('historical_file', 'Load historical amounts CSV', '', 'file', 'accept=".csv,text/csv"'),
      textarea('historical_csv', 'Historical amounts CSV (optional)'),
      textarea('assumptions', 'Provider, policy, retry, and strategy overrides (JSON)', false, '{}')
    ], 'Run seeded experiment');
    body += table(['Experiment', 'Created', 'Action'], experimentHistory.map(row => [
      row.id, safe(row.created_at), action('view-experiment', 'Open comparison', row.id)
    ]));
    if (experiment) {
      body += '<h3>Experiment #' + experiment.id + '</h3><p>' + safe(experiment.report.method) + '</p>'
        + action('export-experiment', 'Download experiment JSON');
      for (const [name, result] of Object.entries(experiment.report.results)) {
        body += '<h3>' + safe(label(name)) + '</h3>' + chart(result.strategies, experiment.report.assumptions.volume * (name === 'traffic_spike' ? 2 : 1))
          + table(['Strategy', 'Mean success', 'Mean fee', 'Deadline misses', 'Unknown', 'Success interval'], Object.entries(result.strategies)
            .map(([strategy, entry]) => [safe(label(strategy)), entry.means.successful, amount(entry.means.fees),
              entry.means.deadline_violations, entry.means.unknown, safe(entry.success_mean_95pct_approx?.join(' to '))]));
      }
      body += jsonReport(experiment.report);
    }
    return protectedPanel('Strategy experiments', body);
  }

  function transactionsPanel() {
    if (!context) return protectedPanel('Organization transactions', '');
    let body = select('payment_filter', 'Payout state', [option('', 'All states'), ...Array.from(new Set(context.payments.map(row => row.state)), value => option(value, label(value)))])
      + table(['Payment', 'Invoice ID', 'Credit', 'State', 'Reconciliation', 'Open'],
        context.payments.filter(row => !paymentFilter || row.state === paymentFilter).map(row => [
      row.id, row.invoice, amount(row.amount), safe(label(row.state)), safe(label(row.reconciliation_state)),
      action('view-payment', 'Inspect', row.id)
    ]));
    if (!transaction) return protectedPanel('Organization transactions', body);
    const row = transaction;
    body += '<h3>Payment #' + row.id + ' · ' + safe(label(row.state)) + '</h3>';
    if (row.state === 'draft' && role('requester', 'agent')) body += action('submit-payment', 'Submit for authorization', row.id);
    if (role('requester', 'agent') && ['draft', 'awaiting_approval', 'authorized'].includes(row.state)) {
      body += form('amend', 'Revise unsubmitted payment', [
        select('payment', 'Payment', [option(row.id)]),
        input('amount', 'Beneficiary credit (paise)', row.amount, 'number', 'min="1" step="1" required'),
        input('max_debit', 'Maximum total debit (paise)', row.body.max_debit, 'number', 'min="1" step="1" required'),
        input('max_fees', 'Cumulative fee and tax cap (paise)', row.body.max_fees, 'number', 'min="0" step="1" required'),
        input('deadline', 'Settlement deadline (UTC)', row.body.deadline.slice(0, 16), 'datetime-local', 'required'),
        input('providers', 'Approved provider codes', row.body.providers.join(','), 'text', 'required'),
        input('request_key', 'Revision identifier', crypto.randomUUID(), 'text', 'required')
      ], 'Create revision for renewed approval');
    }
    if (role('finance', 'approver') && ['draft', 'awaiting_approval', 'authorized', 'submitted', 'processing', 'unknown'].includes(row.state)) {
      body += form('revoke', 'Revoke or cancel', [
        select('payment', 'Payment', [option(row.id)]), input('reason', 'Reason', '', 'text', 'required')
      ], 'Revoke');
    }
    if (role('finance') && ['submitted', 'processing', 'unknown'].includes(row.state)) {
      body += action('recover', 'Investigate original submission', row.id);
    }
    const validAttempts = row.attempts.filter(attempt => !attempt.environment && ['submitted', 'processing', 'unknown', 'succeeded'].includes(attempt.state));
    if (role('finance') && validAttempts.length) {
      body += form('provider-event', 'Record a confirmed synthetic provider event', [
        select('payment', 'Payment', [option(row.id)]),
        select('submission', 'Original submission', validAttempts.map(attempt => option(attempt.submission, attempt.quote.code + ' · ' + attempt.submission))),
        select('state', 'Event state', ['processing', 'succeeded', 'failed', 'reversed'].map(value => option(value))),
        input('event_key', 'Event identifier', crypto.randomUUID(), 'text', 'required'),
        input('sequence', 'Provider sequence', Math.max(...validAttempts.map(attempt => attempt.sequence)) + 1, 'number', 'min="1" required')
      ], 'Apply synthetic event');
    }
    body += '<h3>Execution attempts</h3>' + table(['Provider', 'Submission', 'State', 'Observed credit', 'Recorded debit', 'Status inquiry'], row.attempts.map(attempt => [
      safe(attempt.quote.code), safe(attempt.submission), safe(label(attempt.state)), amount(attempt.observed?.credit), amount(attempt.observed?.debit),
      attempt.status_polling ? safe(label(attempt.status_polling.state) + ' · ' + attempt.status_polling.tries + ' lookups') : 'Synthetic fixture'
    ]));
    body += '<h3>Timeline</h3>' + table(['UTC event time', 'Event', 'Actor', 'Details'], row.audit.map(event => [
      safe(event.created_at), safe(label(event.event)), safe(event.actor), safe(JSON.stringify(event.detail))
    ])) + jsonReport(row);
    return protectedPanel('Organization transactions', body);
  }

  function render() {
    node('ops-settings').innerHTML = settings();
    node('ops-spend').innerHTML = spending();
    node('ops-route').innerHTML = providerPanel();
    node('ops-reconcile').innerHTML = evidencePanel();
    node('ops-sim').innerHTML = simulationPanel();
    node('ops-transactions').innerHTML = transactionsPanel();
    const paymentSelect = document.querySelector('[name=payment_filter]');
    const exceptionSelect = document.querySelector('[name=exception_filter]');
    if (paymentSelect) paymentSelect.value = paymentFilter;
    if (exceptionSelect) exceptionSelect.value = exceptionFilter;
    window.dispatchEvent(new CustomEvent('fintrace-context', {detail: context}));
    const rows = context?.payments || [];
    node('ops-overview').innerHTML = protectedPanel('Organization payout activity', context
      ? table(['Visible payouts', 'Authorized', 'Succeeded', 'Unknown'], [[rows.length,
          rows.filter(row => row.state === 'authorized').length, rows.filter(row => row.state === 'succeeded').length,
          rows.filter(row => row.state === 'unknown').length]]) + '<p>Counts reflect the latest ' + rows.length + ' visible transaction records.</p>'
      : '');
  }

  function numeric(data, fields) {
    return Object.fromEntries(fields.map(key => {
      const text = data.get(key);
      if (!/^\d+$/.test(text || '')) throw Error(key + ' must be an integer.');
      const value = Number(text);
      if (!Number.isSafeInteger(value)) throw Error(key + ' exceeds the supported range.');
      return [key, value];
    }));
  }
  const entries = text => text.split(',').map(value => value.trim()).filter(Boolean);
  const payload = data => Object.fromEntries(data.entries());
  function jsonObject(value) {
    const parsed = JSON.parse(value || '{}');
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) throw Error('Enter a JSON object.');
    return parsed;
  }

  async function perform(task, data) {
    const selected = Number(data.get('payment'));
    switch (task) {
      case 'login': {
        const session = await api('login', payload(data));
        token = session.token;
        sessionStorage.setItem('fintrace.ops.session', token);
        break;
      }
      case 'policy':
        await api('policies', {...numeric(data, ['per_transaction', 'per_invoice', 'daily', 'monthly', 'human_threshold', 'expiry_hours']),
          allow_agents: data.has('allow_agents'), allow_installments: data.has('allow_installments')});
        break;
      case 'beneficiary':
        await api('beneficiaries' + (data.get('id') ? '/' + Number(data.get('id')) : ''), {
          name: data.get('name'), account_alias: data.get('account_alias')
        });
        break;
      case 'invoice':
        await api('invoices', {reference: data.get('reference'), ...numeric(data, ['beneficiary', 'total']),
          installments: data.has('installments')});
        break;
      case 'agent': {
        const result = await api('agents', {name: data.get('name'), ...numeric(data, ['max_amount']),
          beneficiaries: [Number(data.get('beneficiary'))]});
        message = 'Copy the newly issued agent bearer token now: ' + result.token;
        break;
      }
      case 'payment':
        transaction = await api('payments', {...numeric(data, ['invoice_id', 'amount', 'max_debit', 'max_fees']),
          deadline: new Date(data.get('deadline') + 'Z').toISOString(), providers: entries(data.get('providers')),
          methods: [data.get('method')], partial: data.has('partial'), request_key: data.get('request_key')});
        transaction = await api('payments/' + transaction.id);
        break;
      case 'decision':
        await api('payments/' + selected + '/decision', {decision: data.get('decision'), reason: data.get('reason')});
        break;
      case 'amend': {
        const revised = await api('payments/' + selected + '/amend', {
          invoice_id: transaction.invoice, ...numeric(data, ['amount', 'max_debit', 'max_fees']),
          deadline: new Date(data.get('deadline') + 'Z').toISOString(), providers: entries(data.get('providers')),
          methods: transaction.body.methods, partial: transaction.body.partial, request_key: data.get('request_key')
        });
        transaction = await api('payments/' + revised.id);
        break;
      }
      case 'route': {
        const result = await api('payments/' + selected + '/' + data.get('operation'), {strategy: data.get('strategy'), key: data.get('key'), mode: data.get('mode') || 'synthetic'});
        if (result.routes) routing = result;
        if (result.ranking) routing = result.ranking;
        if (result.state) {
          message = 'Payment #' + selected + ' · ' + label(result.state) + (result.no_route ? ' · no eligible route' : '');
          transaction = await api('payments/' + selected);
        }
        break;
      }
      case 'provider':
        await api('providers', {...numeric(data, ['fee', 'tax', 'funding', 'capacity', 'response_ms', 'delivery_hours', 'prior_success', 'failure_fee']),
          code: data.get('code'), dependency: data.get('dependency'), methods: entries(data.get('methods')),
          beneficiaries: entries(data.get('beneficiaries')).map(Number), fixture: data.get('fixture'),
          healthy: data.has('healthy'), dependency_healthy: data.has('dependency_healthy')});
        break;
      case 'revoke':
        await api('payments/' + selected + '/revoke', {reason: data.get('reason')});
        transaction = await api('payments/' + selected);
        break;
      case 'provider-event':
        await api('payments/' + selected + '/event', {submission: data.get('submission'), state: data.get('state'),
          event_key: data.get('event_key'), ...numeric(data, ['sequence'])});
        transaction = await api('payments/' + selected);
        break;
      case 'evidence':
        matching = await api('evidence' + (data.get('operation') === 'preview' ? '/preview' : ''), {
          kind: data.get('kind'), source: data.get('source'), csv: data.get('csv'), mapping: jsonObject(data.get('mapping'))
        });
        break;
      case 'reconcile':
        report = await api('payments/' + selected + '/reconcile', {});
        break;
      case 'link':
        matching = await api('payments/' + selected + '/link', {...numeric(data, ['evidence', 'allocated']), note: data.get('note')});
        break;
      case 'exception':
        await api('exceptions/' + data.get('id'), {state: data.get('state'), note: data.get('note'),
          accept_partial: data.has('accept_partial'), ...numeric(data, ['assigned'])});
        issue = await api('exceptions/' + data.get('id'));
        break;
      case 'experiment':
        experiment = await api('experiments', {...numeric(data, ['volume', 'repeats', 'seed']), distribution: data.get('distribution'),
          scenarios: [data.get('scenario')], historical_csv: data.get('historical_csv'), ...jsonObject(data.get('assumptions'))});
        break;
      default:
        throw Error('Unknown action');
    }
  }

  function download(filename, blob) {
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = filename;
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  async function performButton(task, id) {
    if (task === 'logout') {
      await api('logout', {});
      clearSession();
    } else if (task === 'verify') {
      await api('beneficiaries/' + id + '/verify', {});
    } else if (task === 'disable-agent') {
      await api('agents/' + id + '/disable', {});
    } else if (task === 'view-payment') {
      transaction = await api('payments/' + id);
    } else if (task === 'submit-payment' || task === 'recover') {
      await api('payments/' + id + '/' + (task === 'recover' ? 'recover' : 'submit'), {});
      transaction = await api('payments/' + id);
    } else if (task === 'view-exception') {
      issue = await api('exceptions/' + id);
    } else if (task === 'view-import') {
      matching = await api('evidence/' + id);
    } else if (task === 'view-experiment') {
      experiment = await api('experiments/' + id);
    } else if (task === 'export-experiment') {
      download('fintrace-experiment-' + experiment.id + '.json', new Blob([JSON.stringify(experiment.report, null, 2)], {type: 'application/json'}));
    } else if (task === 'export-evidence') {
      const response = await fetch('/api/v2/evidence/export', {headers: {Authorization: 'Bearer ' + token}});
      if (!response.ok) throw Error('Evidence export failed.');
      download('fintrace-evidence.csv', await response.blob());
    }
  }

  async function handle(element, task, handler) {
    const button = element.matches('form') ? element.querySelector('[type=submit]') : element;
    if (button.disabled) return;
    lastAction = task;
    const previous = button.textContent;
    button.disabled = true;
    button.textContent = 'Working…';
    message = '';
    try {
      await handler();
      if (!message) message = 'Action recorded.';
      await refresh();
    } catch (error) {
      message = error.message;
      if (!token) render();
      else {
        const panel = element.closest('.ops-panel');
        panel?.querySelector('.ops-notice')?.remove();
        const paragraph = document.createElement('p');
        paragraph.className = 'ops-notice';
        paragraph.setAttribute('role', 'alert');
        paragraph.textContent = message;
        panel?.prepend(paragraph);
      }
    } finally {
      button.disabled = false;
      button.textContent = previous;
    }
  }

  document.addEventListener('submit', event => {
    if (!event.target.matches('form[data-task]')) return;
    event.preventDefault();
    const task = event.target.dataset.task;
    const formData = new FormData(event.target);
    handle(event.target, task, () => perform(task, formData));
  });
  document.addEventListener('click', event => {
    const button = event.target.closest('button[data-ops]');
    if (button) handle(button, button.dataset.ops, () => performButton(button.dataset.ops, button.dataset.id));
  });
  document.addEventListener('change', async event => {
    if (event.target.matches('[name=payment_filter]')) {
      paymentFilter = event.target.value;
      return render();
    }
    if (event.target.matches('[name=exception_filter]')) {
      exceptionFilter = event.target.value;
      return render();
    }
    if (!event.target.matches('form[data-task] input[type=file]')) return;
    const file = event.target.files[0];
    if (!file) return;
    const field = event.target.form.elements[event.target.name === 'historical_file' ? 'historical_csv' : 'csv'];
    if (file.size > 250000) {
      field.setCustomValidity('CSV must be 250,000 bytes or less.');
      field.reportValidity();
      field.setCustomValidity('');
      return;
    }
    field.value = await file.text();
  });
  render();
  if (token) refresh().catch(error => { message = error.message; render(); });
})();
