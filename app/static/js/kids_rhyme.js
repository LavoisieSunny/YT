// Kids Rhyme Studio: link or topic in, one full video + vertical reels + post guide out.
(() => {
  const tab = document.getElementById('tab-kids-studio');
  if (!tab) return;
  const STEPS = ['Learning the reference', 'Writing the rhyme', 'Making the song', 'Drawing the scenes', 'Rendering the full video', 'Cutting vertical reels', 'Writing titles & hashtags'];
  const el = (tag, props = {}, kids = []) => {
    const n = Object.assign(document.createElement(tag), props);
    kids.forEach((k) => n.append(k));
    return n;
  };
  const api = async (url, body) => {
    const r = await fetch(url, body ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : undefined);
    const d = await r.json();
    if (!r.ok) throw new Error(d.detail || 'Something went wrong');
    return d;
  };
  const style = el('style', { textContent: `
    .ks{padding:20px;margin-bottom:16px;border:1px solid var(--border-subtle);border-radius:12px;display:grid;gap:12px}
    .ks h3{margin:0}.ks .muted{color:var(--text-secondary);font-size:13px;margin:0}
    .ks input,.ks select,.ks button{padding:10px 12px;background:var(--bg-input);border:1px solid var(--border-subtle);border-radius:8px;color:var(--text-primary);font:inherit}
    .ks button{cursor:pointer}.ks .primary{background:var(--accent,#f59e0b);color:#111;font-weight:700;border:0;padding:12px}
    .ks .seg{display:flex;gap:6px}.ks .seg button[aria-pressed=true]{background:var(--accent,#f59e0b);color:#111;font-weight:600}
    .ks .steps{display:grid;gap:4px;font-size:13px}.ks .steps div{opacity:.45}.ks .steps .on{opacity:1;font-weight:600}.ks .steps .done{opacity:.8}
    .ks .bar{height:6px;border-radius:3px;background:var(--bg-input);overflow:hidden}.ks .bar i{display:block;height:100%;background:var(--accent,#f59e0b);transition:width .4s}
    .ks .reels{display:flex;gap:12px;flex-wrap:wrap}.ks .reels figure{margin:0;width:140px}.ks .reels video{width:140px;border-radius:8px;background:#000}
    .ks figcaption{font-size:12px;color:var(--text-secondary)}.ks .row{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
    .ks .list>div{display:flex;justify-content:space-between;gap:8px;align-items:center;padding:6px 0;border-top:1px solid var(--border-subtle)}` });
  const ref = el('input', { placeholder: 'YouTube link of a rhyme to learn from (optional)', ariaLabel: 'Reference link' });
  const topic = el('input', { placeholder: 'Topic, e.g. brushing teeth (optional)', ariaLabel: 'Topic' });
  let lang = 'hi';
  const seg = el('div', { className: 'seg', role: 'group', ariaLabel: 'Language' });
  [['hi', 'Hindi'], ['en', 'English']].forEach(([v, t]) => {
    const b = el('button', { type: 'button', textContent: t });
    b.setAttribute('aria-pressed', String(v === lang));
    b.onclick = () => { lang = v; [...seg.children].forEach((c) => c.setAttribute('aria-pressed', String(c === b))); };
    seg.append(b);
  });
  const mk = (options, sel) => { const s = el('select'); options.forEach(([v, t]) => s.append(el('option', { value: v, textContent: t, selected: v === sel }))); return s; };
  const verses = mk([['2', '2 verses (about 1 min)'], ['3', '3 verses (about 1.5 min)'], ['4', '4 verses (about 2 min)']], '3');
  const reels = mk([['2', '2 reels'], ['3', '3 reels']], '3');
  const aspect = mk([['16:9', 'Wide (YouTube)'], ['9:16', 'Vertical']], '16:9');
  const script = mk([['devanagari', 'Hindi captions: Devanagari'], ['hinglish', 'Hindi captions: Roman letters']], 'devanagari');
  const more = el('details', {}, [el('summary', { textContent: 'More options' }), el('div', { className: 'row', style: 'margin-top:8px' }, [verses, reels, aspect, script])]);
  const go = el('button', { type: 'button', className: 'primary', textContent: 'Create video and reels' });
  const bar = el('div', { className: 'bar', hidden: true }, [el('i')]);
  const steps = el('div', { className: 'steps', hidden: true }, STEPS.map((t) => el('div', { textContent: t })));
  const status = el('div', { className: 'muted', ariaLive: 'polite' });
  const result = el('div'), listBox = el('div', { className: 'list' });
  tab.prepend(el('div', { className: 'ks' }, [style,
    el('h3', { textContent: 'Kids Rhyme Studio' }),
    el('p', { className: 'muted', textContent: 'Paste a rhyme link or type a topic. You get one full video, vertical reels for Shorts and Reels, and a ready-to-copy guide with titles, hashtags and descriptions.' }),
    ref, topic, seg, more, go, bar, steps, status, result, el('h4', { textContent: 'My rhymes', style: 'margin:8px 0 0' }), listBox]));

  const openIn = (folder, mode) => api('/api/clipper/open-desk', { folder, mode }).catch((e) => { status.textContent = e.message; });
  const show = (r) => {
    result.replaceChildren();
    const btn = (t, mode) => el('button', { type: 'button', textContent: t, onclick: () => openIn(r.folder, mode) });
    result.append(
      el('h4', { textContent: r.title }),
      Object.assign(el('video', { controls: true, src: r.full_url, style: 'max-width:100%;max-height:340px;border-radius:8px;background:#000' })),
      el('div', { className: 'reels', style: 'margin-top:12px' }, r.reels.map((x, i) => el('figure', {}, [
        el('video', { controls: true, preload: 'metadata', src: x.url }), el('figcaption', { textContent: `Reel ${i + 1} - ${Math.round(x.seconds)}s` })]))),
      el('div', { className: 'row', style: 'margin-top:12px' }, [btn('Open folder', 'folder'), btn('Open post guide (Word)', 'guide'), btn('Open upload desk', 'desk')]));
  };
  const refresh = async () => {
    try {
      const { projects } = await api('/api/kids/projects');
      listBox.replaceChildren(...(projects.length ? projects.map((p) => {
        const done = p.status === 'done';
        return el('div', {}, [
          el('span', { textContent: done ? `${p.title} (${p.reels} reels)` : `${p.title}: stopped${p.error ? ' (' + p.error.slice(0, 80) + ')' : ''}` }),
          done ? el('button', { type: 'button', textContent: 'Open', onclick: async () => { show(await api('/api/kids/projects/' + encodeURIComponent(p.id))); status.textContent = ''; } })
               : el('button', { type: 'button', textContent: 'Resume', onclick: () => run(() => api('/api/kids/projects/' + encodeURIComponent(p.id) + '/resume', {})) })]);
      }) : [el('div', { className: 'muted', textContent: 'Nothing yet. Your finished rhymes appear here.' })]));
    } catch (e) { /* list is optional */ }
  };
  const progress = (msg) => {
    const m = /^Step (\d+)\/(\d+)/.exec(msg || '');
    if (!m) return;
    const i = +m[1];
    bar.firstChild.style.width = Math.round(((i - 1) / STEPS.length) * 100) + '%';
    [...steps.children].forEach((c, k) => { c.className = k + 1 < i ? 'done' : k + 1 === i ? 'on' : ''; c.textContent = (k + 1 < i ? '\u2713 ' : '') + STEPS[k]; });
  };
  // starts a job (create or resume), shows the steps, then the result
  const run = async (start) => {
    go.disabled = true; result.replaceChildren(); bar.hidden = steps.hidden = false; status.textContent = 'Starting...'; progress('Step 1/7');
    try {
      const { job_id } = await start();
      for (;;) {
        const j = await api('/api/jobs/' + job_id);
        status.textContent = j.message || ''; progress(j.message);
        if (j.status === 'done') {
          show(j.result); bar.firstChild.style.width = '100%'; steps.hidden = true;
          status.textContent = j.result.engine === 'built-in chant' ? 'Done. Voice: built-in chant. For real singing, set SONG_API_URL (see colab_song_server.py).' : 'Done.';
          break;
        }
        if (j.status !== 'running' && j.status !== 'queued') throw new Error((j.error || j.status) + ' - your work is saved: press Resume under My rhymes.');
        await new Promise((r) => setTimeout(r, 1500));
      }
    } catch (e) { status.textContent = e.message; }
    go.disabled = false;
    refresh();
  };
  go.onclick = () => run(() => api('/api/kids/studio', { reference: ref.value, topic: topic.value, lang, verses: +verses.value, reels: +reels.value, aspect_ratio: aspect.value, caption_script: script.value }));
  refresh();
})();
