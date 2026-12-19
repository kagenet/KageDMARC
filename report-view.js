(() => {
  const $ = id => document.getElementById(id);
  const esc = value => String(value ?? '').replace(/[&<>"']/g, char => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
  const fmt = value => new Intl.NumberFormat('en').format(Number(value) || 0);
  const pct = (value, total) => total ? `${Math.round(100 * value / total)}%` : 'N/A';
  const utc = value => value ? new Date(value * 1000).toLocaleDateString('en', {day:'numeric',month:'short',year:'numeric',timeZone:'UTC'}) : 'Unknown';
  const allowedStatus = value => ['pass','warn','fail'].includes(value) ? value : 'none';
  const badge = (value, label) => `<span class="report-status ${allowedStatus(value)}">${esc(label || String(value || 'unknown').toUpperCase())}</span>`;
  const recordResult = record => record.dkim_result === 'pass' || record.spf_result === 'pass' ? 'pass' : 'fail';
  const dialog = $('reportDialog');
  const sourceDialog = $('sourceDialog');
  let active = null;
  let requestId = 0;
  let recordLimit = 30;
  let sourceState = null;
  let sourceRequestId = 0;

  function setTab(name) {
    for (const button of $('reportTabs').querySelectorAll('[data-report-tab]')) {
      const selected = button.dataset.reportTab === name;
      button.classList.toggle('active', selected);
      button.setAttribute('aria-pressed', String(selected));
    }
    $('reportOverview').hidden = name !== 'overview';
    $('reportRecords').hidden = name !== 'records';
    $('reportRawPanel').hidden = name !== 'raw';
  }

  function originSummary(records) {
    const origins = new Map();
    for (const record of records) {
      const ip = record.source_ip || 'Unknown';
      const item = origins.get(ip) || {ip, messages:0, failed:0};
      item.messages += record.count || 0;
      if (recordResult(record) === 'fail') item.failed += record.count || 0;
      origins.set(ip, item);
    }
    return [...origins.values()].sort((a,b) => b.messages - a.messages || a.ip.localeCompare(b.ip));
  }

  function renderOverview(data) {
    const r = data.report;
    const origins = originSummary(data.records);
    const policy = `p=${r.policy_p || 'unspecified'} · sp=${r.policy_sp || 'unspecified'} · pct=${r.policy_pct ?? 'unspecified'}%`;
    const meta = [
      ['Reporting window', `${utc(r.date_begin)} - ${utc(r.date_end)} (UTC)`],
      ['Published policy', policy],
      ['Reporting organization', `${r.org_name || 'Unknown'}${r.email ? ' · ' + r.email : ''}`],
      ['Alignment modes', `DKIM ${r.adkim === 's' ? 'strict' : 'relaxed'} · SPF ${r.aspf === 's' ? 'strict' : 'relaxed'}`],
      ['Reported domain', r.domain || 'Unknown'],
      ['Report ID', r.report_id || 'Unknown']
    ];
    $('reportOverview').innerHTML = `
      <div class="rv-meta-grid">${meta.map(([label,value]) => `<div class="rv-meta"><span>${esc(label)}</span><strong>${esc(value)}</strong></div>`).join('')}</div>
      <div class="rv-note">Aggregate reports identify the sending IP and From domains, not the individual mailbox or person who sent each message. SPF and DKIM result badges below show DMARC alignment; an identity can authenticate successfully but still be unaligned.</div>
      <div class="rv-section-head"><div><h3>Where the reported mail came from</h3><p>Sending IP addresses reported by this receiving organization</p></div><span class="pill">${fmt(origins.length)} ${origins.length === 1 ? 'IP' : 'IPs'}</span></div>
      <div class="rv-origin-list">
        <div class="rv-origin-row head"><span>Origin IP</span><span class="num">Messages</span><span class="num">Failed</span><span></span></div>
        ${origins.length ? origins.slice(0,12).map(origin => `<div class="rv-origin-row"><strong>${esc(origin.ip)}</strong><span class="num">${fmt(origin.messages)}</span><span class="num">${fmt(origin.failed)}</span><button type="button" data-origin-ip="${esc(origin.ip)}">Inspect →</button></div>`).join('') : '<div class="rv-empty" style="padding:14px">No source IPs in this report.</div>'}
      </div>${origins.length > 12 ? `<p class="rv-count" style="margin-top:9px">Showing 12 of ${fmt(origins.length)} IPs. Open Records to search all records.</p>` : ''}`;
  }

  function authIdentities(items, kind) {
    if (!items || !items.length) return '<div class="rv-empty">No identity reported</div>';
    return items.map(item => {
      const result = String(item.Result || 'unknown').toLowerCase();
      const resultClass = result === 'pass' ? 'pass' : result === 'fail' ? 'fail' : 'none';
      const detail = kind === 'dkim' ? `Selector: ${item.Selector || 'not reported'}` : `Scope: ${item.Scope || 'not reported'}`;
      return `<div class="rv-identity"><div><strong>${esc(item.Domain || 'Unknown domain')}</strong><small>${esc(detail)}</small></div><span class="report-status ${resultClass}">${esc(result.toUpperCase())}</span></div>`;
    }).join('');
  }

  function recordCard(record) {
    const result = recordResult(record);
    return `<article class="rv-record">
      ${record.report_id ? `<div class="sv-record-context"><span>${utc(record.report_date_begin)} · ${esc(record.report_domain)} · Reported by ${esc(record.report_org)}</span><button type="button" data-linked-report-id="${Number(record.report_id)}">Open full report ↗</button></div>` : ''}
      <div class="rv-record-head"><strong>${esc(record.source_ip || 'Unknown IP')}</strong><div><span class="rv-volume">${fmt(record.count)} ${record.count === 1 ? 'message' : 'messages'}</span>${badge(result)}</div></div>
      <div class="rv-record-meta"><div><span>Header From domain</span><strong>${esc(record.header_from || 'Not reported')}</strong></div><div><span>Envelope From domain</span><strong>${esc(record.envelope_from || 'Not reported')}</strong></div><div><span>Disposition</span><strong>${esc(record.disposition || 'Not reported')}</strong></div></div>
      <div class="rv-auth-grid"><section class="rv-auth-col"><div class="rv-auth-head"><strong>DMARC SPF alignment</strong>${badge(record.spf_result)}</div><div class="rv-auth-list">${authIdentities(record.spf_auth,'spf')}</div></section><section class="rv-auth-col"><div class="rv-auth-head"><strong>DMARC DKIM alignment</strong>${badge(record.dkim_result)}</div><div class="rv-auth-list">${authIdentities(record.dkim_auth,'dkim')}</div></section></div>
    </article>`;
  }

  function renderRecords() {
    if (!active) return;
    const query = $('reportRecordSearch').value.trim().toLowerCase();
    const selected = $('reportRecordStatus').value;
    const matching = active.records.filter(record => {
      if (selected !== 'all' && recordResult(record) !== selected) return false;
      if (!query) return true;
      const identities = [...(record.spf_auth || []), ...(record.dkim_auth || [])];
      const searchable = [record.source_ip, record.header_from, record.envelope_from, record.disposition, ...identities.flatMap(item => [item.Domain,item.Selector,item.Scope])].join(' ').toLowerCase();
      return searchable.includes(query);
    });
    const visible = matching.slice(0,recordLimit);
    $('reportRecordCount').textContent = `Showing ${fmt(visible.length)} of ${fmt(matching.length)} matching records · ${fmt(active.records.length)} in report`;
    $('reportRecordList').innerHTML = visible.length ? visible.map(recordCard).join('') : '<div class="rv-empty">No records match this search.</div>';
    $('reportRecordMore').hidden = visible.length >= matching.length;
  }

  function renderDetail(data) {
    active = data;
    const r = data.report;
    const status = allowedStatus(r.status);
    const total = r.total_messages || 0;
    const compliant = r.compliant_messages || 0;
    $('reportTitle').textContent = r.org_name || 'DMARC report';
    $('reportSub').textContent = `${r.domain || 'Unknown domain'} · ${utc(r.date_begin)} - ${utc(r.date_end)} UTC`;
    const banner = $('reportBanner');
    banner.className = `rv-banner ${status}`;
    banner.innerHTML = `<div><strong>${status === 'pass' ? 'All reported messages aligned' : status === 'warn' ? 'Mixed alignment in this report' : status === 'fail' ? 'No reported messages aligned' : 'No message data in this report'}</strong><p>Policy: ${esc(r.policy_p || 'unspecified')} · Volume: ${fmt(total)} ${total === 1 ? 'message' : 'messages'}</p></div>${badge(status, status === 'none' ? 'NO DATA' : undefined)}`;
    $('reportKpis').innerHTML = [
      ['Messages',fmt(total)],['Aligned',fmt(compliant)],['Failed',fmt(Math.max(0,total-compliant))],['Pass rate',pct(compliant,total)]
    ].map(([label,value]) => `<div class="rv-kpi"><span>${esc(label)}</span><strong>${esc(value)}</strong></div>`).join('');
    $('reportTabRecords').textContent = `Records (${fmt(data.records.length)})`;
    renderOverview(data);
    $('reportRaw').textContent = JSON.stringify(data.raw,null,2);
    $('reportRecordSearch').value = '';
    $('reportRecordStatus').value = 'all';
    recordLimit = 30;
    renderRecords();
    setTab('overview');
  }

  async function openReport(id) {
    const currentRequest = ++requestId;
    active = null;
    $('reportTitle').textContent = 'Loading report';
    $('reportSub').textContent = '';
    $('reportLoading').hidden = false;
    $('reportError').hidden = true;
    $('reportContent').hidden = true;
    if (!dialog.open) dialog.showModal();
    try {
      const response = await fetch(`/api/report?id=${encodeURIComponent(id)}`,{cache:'no-store'});
      if (!response.ok) throw new Error(`The server returned ${response.status}`);
      const data = await response.json();
      if (currentRequest !== requestId || !dialog.open) return;
      renderDetail(data);
      $('reportLoading').hidden = true;
      $('reportContent').hidden = false;
    } catch (error) {
      if (currentRequest !== requestId || !dialog.open) return;
      $('reportLoading').hidden = true;
      $('reportError').textContent = `Could not load this report: ${error.message}`;
      $('reportError').hidden = false;
    }
  }

  function renderSourceSummary(data) {
    const s = data.summary;
    $('sourceTitle').textContent = data.ip;
    $('sourceSub').textContent = `${data.date_from || data.date_to ? 'Selected historical dates' : 'All retained report history'} · ${fmt(s.reports)} ${s.reports === 1 ? 'report' : 'reports'} · ${fmt(s.domains)} ${s.domains === 1 ? 'domain' : 'domains'}`;
    $('sourceKpis').innerHTML = [
      ['Messages',fmt(s.messages)],['DMARC failures',fmt(s.failed)],['Reports',fmt(s.reports)],['Last seen',utc(s.last_seen)]
    ].map(([label,value]) => `<div class="rv-kpi"><span>${esc(label)}</span><strong>${esc(value)}</strong></div>`).join('');
    $('sourceSeen').textContent = s.first_seen ? `All results in selected domain/dates · First seen ${utc(s.first_seen)} · Last seen ${utc(s.last_seen)} (UTC)` : 'No records in this date and domain range';
    $('sourceFromDomains').innerHTML = data.from_domains.length ? data.from_domains.map(item => `<div class="sv-domain"><strong>${esc(item.name)}</strong><span>${fmt(item.failed)} failed of ${fmt(item.messages)}</span></div>`).join('') : '<span class="rv-empty">No From domains in this range.</span>';
    const selected = data.domain;
    $('sourceDomain').innerHTML = '<option value="all">All domains</option>' + data.domains.map(domain => `<option value="${esc(domain)}">${esc(domain)}</option>`).join('');
    $('sourceDomain').value = selected;
  }

  async function loadSource(reset) {
    if (!sourceState) return;
    const token = ++sourceRequestId;
    const offset = reset ? 0 : sourceState.loaded;
    if (reset) {
      $('sourceLoading').hidden = false;
      $('sourceContent').hidden = true;
      $('sourceError').hidden = true;
      $('sourceRecordList').innerHTML = '';
      sourceState.loaded = 0;
    }
    $('sourceMore').disabled = true;
    const params = new URLSearchParams({ip:sourceState.ip,domain:sourceState.domain,result:sourceState.result,q:sourceState.query,from:sourceState.from,to:sourceState.to,offset:String(offset)});
    try {
      const response = await fetch(`/api/source?${params}`,{cache:'no-store'});
      if (!response.ok) throw new Error(response.status === 404 ? 'This IP is not in the stored aggregate reports.' : `The server returned ${response.status}`);
      const data = await response.json();
      if (token !== sourceRequestId || !sourceDialog.open) return;
      if (reset) renderSourceSummary(data);
      $('sourceRecordList').insertAdjacentHTML('beforeend',data.records.length ? data.records.map(recordCard).join('') : (reset ? '<div class="rv-empty">No records match these filters.</div>' : ''));
      sourceState.loaded += data.records.length;
      $('sourceCount').textContent = `Showing ${fmt(sourceState.loaded)} of ${fmt(data.total_records)} matching records · sorted newest first`;
      $('sourceMore').hidden = sourceState.loaded >= data.total_records;
      $('sourceMore').disabled = false;
      $('sourceLoading').hidden = true;
      $('sourceContent').hidden = false;
    } catch (error) {
      if (token !== sourceRequestId || !sourceDialog.open) return;
      $('sourceLoading').hidden = true;
      $('sourceMore').disabled = false;
      $('sourceError').textContent = `Could not load this source: ${error.message}`;
      $('sourceError').hidden = false;
    }
  }

  function openSource(ip, result='fail', domain='all') {
    sourceState = {ip,domain,result,query:'',from:'',to:'',loaded:0};
    $('sourceTitle').textContent = ip;
    $('sourceSub').textContent = 'Searching all retained report history';
    $('sourceDomain').innerHTML = '<option value="all">All domains</option>' + (domain === 'all' ? '' : `<option value="${esc(domain)}">${esc(domain)}</option>`);
    $('sourceDomain').value = domain;
    $('sourceResult').value = result;
    $('sourceQuery').value = '';
    $('sourceFrom').value = '';
    $('sourceTo').value = '';
    $('sourceError').hidden = true;
    if (!sourceDialog.open) sourceDialog.showModal();
    loadSource(true);
  }

  function applySourceFilters(event) {
    event.preventDefault();
    if (!sourceState) return;
    sourceState.domain = $('sourceDomain').value;
    sourceState.result = $('sourceResult').value;
    sourceState.query = $('sourceQuery').value.trim();
    sourceState.from = $('sourceFrom').value;
    sourceState.to = $('sourceTo').value;
    loadSource(true);
  }

  $('recentReports').addEventListener('click', event => {
    const button = event.target.closest('[data-report-id]');
    if (button) openReport(button.dataset.reportId);
  });
  $('reportClose').addEventListener('click',() => dialog.close());
  dialog.addEventListener('close',() => { requestId++; active = null; });
  $('reportTabs').addEventListener('click', event => {
    const button = event.target.closest('[data-report-tab]');
    if (button) setTab(button.dataset.reportTab);
  });
  $('reportOverview').addEventListener('click', event => {
    const button = event.target.closest('[data-origin-ip]');
    if (!button) return;
    $('reportRecordSearch').value = button.dataset.originIp;
    $('reportRecordStatus').value = 'all';
    recordLimit = 30;
    renderRecords();
    setTab('records');
  });
  $('reportRecordSearch').addEventListener('input',() => { recordLimit = 30; renderRecords(); });
  $('reportRecordStatus').addEventListener('change',() => { recordLimit = 30; renderRecords(); });
  $('reportRecordMore').addEventListener('click',() => { recordLimit += 30; renderRecords(); });
  $('reportRawDownload').addEventListener('click',() => {
    if (!active) return;
    const blob = new Blob([JSON.stringify(active.raw,null,2)],{type:'application/json'});
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = `dmarc-report-${active.report.id}.json`;
    document.body.appendChild(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url),1000);
  });
  $('hotspots').addEventListener('click', event => {
    const button = event.target.closest('[data-source-ip]');
    if (button) openSource(button.dataset.sourceIp,'fail',$('domain').value);
  });
  $('sources').addEventListener('click', event => {
    const button = event.target.closest('[data-source-ip]');
    if (button) openSource(button.dataset.sourceIp,'all',$('domain').value);
  });
  $('historicalIpForm').addEventListener('submit', event => {
    event.preventDefault();
    const ip = $('historicalIp').value.trim();
    if (ip) openSource(ip,'all','all');
  });
  $('sourceClose').addEventListener('click',() => sourceDialog.close());
  sourceDialog.addEventListener('close',() => { sourceRequestId++; sourceState = null; });
  $('sourceFilters').addEventListener('submit',applySourceFilters);
  $('sourceMore').addEventListener('click',() => loadSource(false));
  $('sourceRecordList').addEventListener('click', event => {
    const button = event.target.closest('[data-linked-report-id]');
    if (button) openReport(button.dataset.linkedReportId);
  });
})();
