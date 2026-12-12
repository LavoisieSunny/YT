(() => {
  const tab = document.getElementById('tab-kids-studio');
  if (!tab) return;
  const box = document.createElement('div');
  box.style.cssText = 'padding:16px;margin-bottom:16px;border:1px solid var(--border-subtle);border-radius:8px;display:grid;gap:8px';
  const css = 'padding:8px 12px;background:var(--bg-input);border:1px solid var(--border-subtle);border-radius:6px;color:var(--text-primary);font:inherit';
  box.innerHTML = `<h3>Make a new rhyme from a reference</h3>
    <input id="rmRef" style="${css}" placeholder="YouTube link or file path (only its tempo is used)">
    <input id="rmTopic" style="${css}" placeholder="Topic, e.g. brushing teeth">
    <select id="rmLang" style="${css}"><option value="hi">Hindi</option><option value="en">English</option></select>
    <button id="rmGo" type="button" style="${css};cursor:pointer">Make rhyme video</button>
    <div id="rmStatus" aria-live="polite"></div><video id="rmVideo" controls hidden style="max-width:100%;max-height:360px"></video>`;
  tab.prepend(box);
  const $ = (id) => document.getElementById(id);
  const call = async (url, opts) => {
    const r = await fetch(url, opts), d = await r.json();
    if (!r.ok) throw new Error(d.detail || 'Request failed');
    return d;
  };
  $('rmGo').onclick = async () => {
    $('rmGo').disabled = true; $('rmVideo').hidden = true; $('rmStatus').textContent = 'Starting...';
    try {
      const { job_id } = await call('/api/kids/rhyme', { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ reference: $('rmRef').value, topic: $('rmTopic').value, lang: $('rmLang').value }) });
      for (;;) {
        const j = await call('/api/jobs/' + job_id);
        $('rmStatus').textContent = j.message || '';
        if (j.status === 'done') { $('rmVideo').src = j.result.stream_url; $('rmVideo').hidden = false; $('rmStatus').textContent = 'Saved as ' + j.result.filename; break; }
        if (j.status !== 'running' && j.status !== 'queued') throw new Error(j.error || j.status);
        await new Promise((r) => setTimeout(r, 1000));
      }
    } catch (e) { $('rmStatus').textContent = e.message; }
    $('rmGo').disabled = false;
  };
})();
