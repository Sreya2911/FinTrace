'use strict';

(() => {
  const el = id => document.getElementById(id);
  const safe = value => String(value ?? '—').replace(/[&<>"']/g, c => (
    {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]
  ));
  let context = null;
  let result = null;
  let pendingDraft = null;
  let anomaly = null;
  let model = null;
  let resultPayment = null;
  let assistantNotice = '';
  let anomalyNotice = '';

  async function request(path, body) {
    const token = sessionStorage.getItem('fintrace.ops.session');
    const response = await fetch('/api/v2/' + path, {
      method: body === undefined ? 'GET' : 'POST',
      headers: {Authorization: 'Bearer ' + (token || ''), ...(body === undefined ? {} : {'Content-Type': 'application/json'})},
      body: body === undefined ? undefined : JSON.stringify(body)
    });
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.error || 'Request failed');
    return payload;
  }

  const options = rows => rows.map(row => '<option value="' + safe(row.id) + '">#'
    + safe(row.id) + ' · ' + safe(row.reference || row.reconciliation_state || row.state) + '</option>').join('');

  function assistantView() {
    const enabled = context?.integrations.ai.available;
    const requester = context?.actor.role === 'requester';
    const invoices = requester ? context.invoices : [];
    const use = pendingDraft ? '<button class="secondary" type="button" data-phase3="prefill">Use values in SpendControl draft</button>' : '';
    const extract = invoices.length ? (
      '<form data-feature="extract" class="ops-form"><h3>Extract a draft</h3><div class="ops-fields"><label>Invoice<select name="invoice">'
      + options(invoices) + '</select></label><label>Synthetic instructions<textarea name="instruction" maxlength="1600" required></textarea></label></div>'
      + '<button class="primary" type="submit">Extract for review</button></form>'
    ) : '';
    const ask = '<form data-feature="ask" class="ops-form"><label>Synthetic question<textarea required name="instruction" maxlength="1600"></textarea></label>'
      + '<button class="primary" type="submit">Ask FinTrace</button></form>';
    const fallback = '<p>' + (!context ? 'Sign in to a private organization to use the assistant.'
      : 'Gemini is unavailable for this organization. Manual SpendControl remains available.') + '</p>'
      + '<button class="secondary" data-goto="spend">Open SpendControl</button>';
    const output = result ? '<div class="phase3-output"><h3>Review</h3>'
      + (result.text ? '<p>' + safe(result.text) + '</p><p>' + (result.grounded ? 'Model explanation with backend references.' : 'Model text without transaction evidence.') + '</p>' : '')
      + (result.contradiction ? '<p role="alert">' + safe(result.contradiction) + '</p>' : '')
      + (result.missing?.length ? '<p>Missing fields · ' + safe(result.missing.join(', ')) + '</p>' : '')
      + (result.ambiguities?.length ? '<p>Review ambiguity · ' + safe(result.ambiguities.join(', ')) + '</p>' : '')
      + (result.evidence?.length ? '<p>Evidence · ' + safe(result.evidence.join(', ')) + '</p>' : '')
      + '<details><summary>Structured output</summary><pre class="ops-json">' + safe(JSON.stringify(result.data || result.fields || {}, null, 2))
      + '</pre></details>' + use + '</div>' : '';
    el('assistant-content').innerHTML = '<p class="ops-notice" role="status">' + safe(assistantNotice) + '</p>'
      + (enabled ? '<p>Gemini · ' + safe(context.integrations.ai.model) + ' · Redacted synthetic instructions only.</p>' + ask + extract : fallback)
      + output;
  }

  function anomalyView() {
    const finance = context?.actor.role === 'finance';
    const available = context?.integrations.isolation_forest.available;
    const payments = (context?.payments || []).filter(row => ['verified', 'exception', 'pending_evidence'].includes(row.reconciliation_state)
      && ['succeeded', 'failed', 'reversed', 'unknown'].includes(row.state));
    const review = anomaly?.status === 'flagged' ? (
      '<form data-feature="anomaly-review" class="ops-form"><h3>Record review</h3><div class="ops-fields">'
      + '<label>Disposition<select name="disposition"><option>monitor</option><option>explained</option><option>investigate</option></select></label>'
      + '<label>Review note<textarea name="note" maxlength="1000" required></textarea></label></div><button class="primary" type="submit">Save review</button></form>'
    ) : '';
    const evidence = anomaly?.context ? '<div class="scroll"><table><thead><tr><th>Feature</th><th>Observed</th><th>Synthetic reference range</th></tr></thead><tbody>'
      + Object.entries(anomaly.context).map(([field, row]) => '<tr><td>' + safe(field.replaceAll('_', ' ')) + '</td><td>' + safe(row.observed)
        + '</td><td>' + safe(row.p05) + ' to ' + safe(row.p95) + (row.outside_reference_range ? ' · outside range' : '') + '</td></tr>').join('')
      + '</tbody></table></div>' : '';
    const output = anomaly ? '<h3>Payment #' + safe(resultPayment) + ' · ' + safe(anomaly.status.replaceAll('_', ' ')) + '</h3>'
      + (anomaly.message ? '<p>' + safe(anomaly.message) + '</p>' : '<p>Score ' + safe(anomaly.score) + ' · Threshold ' + safe(anomaly.threshold) + '</p>')
      + (anomaly.review ? '<p>Latest review · ' + safe(anomaly.review.disposition) + ' · ' + safe(anomaly.review.note) + '</p>' : '')
      + evidence + review : '';
    const modelData = model ? '<details open><summary>Held-out synthetic evaluation</summary><p>Precision ' + safe(model.metrics.precision)
      + ' · Recall ' + safe(model.metrics.recall) + ' · F1 ' + safe(model.metrics.f1)
      + '</p><pre class="ops-json">' + safe(JSON.stringify(model, null, 2)) + '</pre></details>' : '';
    const scoreForm = payments.length ? '<form data-feature="anomaly-score" class="ops-form"><div class="ops-fields">'
      + '<label>Payment<select name="payment">' + options(payments) + '</select></label>'
      + '<label>Threshold override<input type="number" min="0" max="1" step="0.001" name="threshold" placeholder="Calibrated threshold"></label></div>'
      + '<button class="primary" type="submit">Score saved report</button></form>' : '<p>No completed or uncertain payments to review.</p>';
    if (!finance) {
      el('anomaly-content').innerHTML = '<p>Sign in as a finance operator to inspect anomaly scores.</p>';
      return;
    }
    el('anomaly-content').innerHTML = '<p class="ops-notice" role="status">' + safe(anomalyNotice) + '</p>' + (available
      ? '<p>Isolation Forest flags statistical outliers for review. Financial and intent verdicts stay independent.</p>'
        + '<button class="secondary" type="button" data-phase3="model">View model evaluation</button>'
        + scoreForm + modelData + output
      : '<p>Isolation Forest is unavailable. ' + safe(context?.integrations.isolation_forest.reason || '') + '</p>');
  }

  function settingsView() {
    if (!context) {
      el('integration-status').innerHTML = '<p>Sign in to view organization integration availability.</p>';
      return;
    }
    const flags = context.integrations;
    el('integration-status').innerHTML = '<ul><li>Gemini · ' + (flags.ai.available ? safe(flags.ai.model) + ' configured' : 'Unavailable')
      + '</li><li>Isolation Forest · ' + (flags.isolation_forest.available ? 'Available' : 'Dependency missing')
      + '</li><li>Cashfree Payouts sandbox · ' + (flags.cashfree.live_verified ? 'Sandbox confirmation recorded' : flags.cashfree.available
        ? 'Configured · live verification pending' : 'Unavailable for this workspace')
      + '</li></ul>';
  }

  function render() {
    assistantView();
    anomalyView();
    settingsView();
  }

  window.addEventListener('fintrace-context', event => {
    const incoming = event.detail;
    if (!incoming || context?.actor.id !== incoming.actor.id || context?.actor.slug !== incoming.actor.slug) {
      result = pendingDraft = anomaly = model = resultPayment = null;
      assistantNotice = anomalyNotice = '';
    }
    context = incoming;
    render();
  });

  document.addEventListener('submit', async event => {
    const form = event.target.closest('form[data-feature]');
    if (!form) return;
    event.preventDefault();
    const button = form.querySelector('button[type=submit]');
    if (button.disabled) return;
    button.disabled = true;
    const text = button.textContent;
    button.textContent = 'Working…';
    const data = new FormData(form);
    const task = form.dataset.feature;
    try {
      if (task === 'extract' || task === 'ask') {
        pendingDraft = null;
        result = await request('assistant/' + task, {
          instruction: data.get('instruction'), ...(task === 'extract' ? {invoice_id: Number(data.get('invoice'))} : {})
        });
        pendingDraft = result.draft || result.data?.draft || null;
        assistantNotice = pendingDraft ? 'Review the extracted fields before creating a draft.' : 'Response received.';
      } else {
        const threshold = data.get('threshold');
        const selected = task === 'anomaly-score' ? Number(data.get('payment')) : resultPayment;
        const body = task === 'anomaly-score' ? {threshold: threshold === '' ? null : Number(threshold)}
          : {disposition: data.get('disposition'), note: data.get('note'), threshold: anomaly.threshold};
        anomaly = await request('payments/' + selected + '/' + (task === 'anomaly-score' ? 'anomaly' : task), body);
        resultPayment = selected;
        anomalyNotice = task === 'anomaly-score' ? 'Saved evidence assessed.' : 'Anomaly review saved.';
      }
    } catch (error) {
      if (task === 'ask' || task === 'extract') {
        assistantNotice = error.message;
        result = pendingDraft = null;
      } else anomalyNotice = error.message;
    } finally {
      button.disabled = false;
      button.textContent = text;
      render();
    }
  });

  document.addEventListener('click', async event => {
    const button = event.target.closest('[data-phase3]');
    if (!button) return;
    if (button.dataset.phase3 === 'prefill' && pendingDraft) {
      const target = document.querySelector('#ops-spend form[data-task=payment]');
      if (!target) {
        assistantNotice = 'The matching SpendControl form is unavailable for this session.';
        return render();
      }
      for (const field of ['invoice_id', 'amount', 'max_debit', 'max_fees', 'request_key']) {
        target.elements[field].value = pendingDraft[field];
      }
      target.elements['deadline'].value = pendingDraft.deadline.slice(0, 16);
      target.elements['providers'].value = pendingDraft.providers.join(',');
      target.elements['partial'].checked = pendingDraft.partial;
      location.hash = 'spend';
    } else if (button.dataset.phase3 === 'model') {
      button.disabled = true;
      try {
        model = await request('anomalies');
        anomalyNotice = 'Model evaluation loaded.';
      } catch (error) {
        anomalyNotice = error.message;
      } finally {
        button.disabled = false;
        render();
      }
    }
  });

  render();
})();
