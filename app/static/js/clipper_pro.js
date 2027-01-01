/* Shorts & Reels Studio - UI logic.  Every piece of text from the server goes through textContent (never innerHTML). */
(() => {
  'use strict';
  const $ = (id) => document.getElementById(id);
  if (!$('tab-clipper') || !$('cpAnalyze')) return;

  // ---------------------------------------------------------------- tiny helpers
  function h(tag, props, ...kids) {
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(props || {})) {
      if (v === undefined || v === null || v === false) continue;
      if (k === 'class') e.className = v;
      else if (k === 'text') e.textContent = v;
      else if (k.startsWith('on') && typeof v === 'function') e.addEventListener(k.slice(2), v);
      else if (k === 'value') e.value = v;
      else if (k === 'checked') e.checked = !!v;
      else e.setAttribute(k, v === true ? '' : v);
    }
    for (const kid of kids.flat()) if (kid !== null && kid !== undefined && kid !== false) e.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
    return e;
  }
  const clear = (el) => { while (el.firstChild) el.removeChild(el.firstChild); };
  const mmss = (s) => { s = Math.max(0, Math.round(s)); const m = Math.floor(s / 60); return `${String(m).padStart(2, '0')}:${String(s % 60).padStart(2, '0')}`; };
  const channel = () => { const c = $('channelSelect'); return c ? (c.value || 'clips') : 'clips'; };

  async function api(path, opts = {}) {
    const r = await fetch(path, { headers: { 'Content-Type': 'application/json' }, ...opts });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(typeof d.detail === 'string' ? d.detail : `Request failed (${r.status})`);
    return d;
  }
  async function runJob(path, body, onProgress, jobSlot) {
    const { job_id } = await api(path + (path.includes('?') ? '&' : '?') + 'background=true', { method: 'POST', body: JSON.stringify({ ...body, background: true }) });
    jobSlot.id = job_id;
    for (;;) {
      const j = await api('/api/jobs/' + job_id);
      onProgress(j.progress, j.message);
      if (j.status === 'done') return j.result;
      if (j.status === 'error') throw new Error(j.error || 'Failed');
      if (j.status === 'cancelled') throw new Error('Cancelled');
      await new Promise((r) => setTimeout(r, 500));
    }
  }
  const cancelJob = (slot) => { if (slot.id) api(`/api/jobs/${slot.id}/cancel`, { method: 'POST' }).catch(() => {}); };

  function toast(msg, isErr) {
    const t = h('div', { class: 'cp-toast' + (isErr ? ' err' : ''), text: msg });
    document.body.append(t);
    setTimeout(() => t.remove(), 1800);
  }
  async function copyText(text, btn) {
    try { await navigator.clipboard.writeText(text); }
    catch (_) {
      const ta = h('textarea', { style: 'position:fixed;opacity:0' }); ta.value = text; document.body.append(ta); ta.select();
      try { document.execCommand('copy'); } catch (__) { /* ignore */ } ta.remove();
    }
    if (btn) { const old = btn.textContent; btn.textContent = 'Copied ✓'; btn.classList.add('done'); setTimeout(() => { btn.textContent = old; btn.classList.remove('done'); }, 1400); }
    else toast('Copied ✓');
  }

  // ---------------------------------------------------------------- state
  const state = { analysis: null, selected: null, edits: {}, renders: {}, analyzeJob: {}, renderJob: {}, allJob: {}, tab: 'yt', busy: false };

  // ---------------------------------------------------------------- capabilities
  async function loadCaps() {
    const box = $('cpCaps'); clear(box);
    try {
      const c = await api('/api/clipper/capabilities');
      clear(box);
      box.append(
        h('span', { class: 'cp-pill ok', text: 'YouTube captions: used automatically' }),
        c.whisper ? h('span', { class: 'cp-pill ok', text: 'Local transcription ready (whisper)' })
                  : h('span', { class: 'cp-pill warn', text: 'Local transcription not installed - needed for files and videos without captions:  pip install faster-whisper' }),
        c.gemini ? h('span', { class: 'cp-pill ok', text: `Gemini connected (${c.model}): AI titles & hashtags` })
                 : (c.claude ? h('span', { class: 'cp-pill ok', text: 'Claude connected: AI titles & hashtags' })
                             : h('span', { class: 'cp-pill', text: 'Optional: add a Gemini API key in Settings for AI titles & hashtags' })));
    } catch (_) { /* server not ready */ }
  }

  // ---------------------------------------------------------------- analysis
  function setStage(msg, pct) {
    const m = (msg || '').toLowerCase();
    let stage = 'info';
    if (/caption|transcri|transcript|audio|download|saved transcript/.test(m)) stage = 'transcript';
    if (/best moments/.test(m)) stage = 'moments';
    if (/writing|titles|hashtag/.test(m)) stage = 'kit';
    const order = ['info', 'transcript', 'moments', 'kit'];
    document.querySelectorAll('#cpStages li').forEach((li) => {
      const i = order.indexOf(li.dataset.stage), cur = order.indexOf(stage);
      li.classList.toggle('active', i === cur); li.classList.toggle('done', i < cur);
    });
    $('cpBarFill').style.width = Math.max(4, Math.min(100, pct)) + '%';
    $('cpProgressMsg').textContent = msg || 'Working...';
  }

  async function startAnalysis() {
    const source = $('cpSource').value.trim().replace(/^"|"$/g, '');
    if (!source) { showError('Paste a YouTube link or choose a video file first.'); return; }
    showError('');
    $('cpResults').classList.add('hidden');
    $('cpProgress').classList.remove('hidden');
    setStage('Starting...', 2);
    $('cpAnalyze').disabled = true; $('cpAnalyze').textContent = 'Analysing...';
    try {
      const res = await runJob('/api/clipper/analyze', {
        video_source: source, clip_duration: parseInt($('cpLength').value, 10), max_clips: parseInt($('cpCount').value, 10),
        language: $('cpLang').value, channel: channel()
      }, (p, m) => setStage(m, p), state.analyzeJob);
      state.analysis = res; state.edits = {}; state.renders = {};
      if (!res.clips || !res.clips.length) { showError(res.note || 'No standout moments were found in this video.'); return; }
      renderResults();
      selectClip(res.clips[0].clip_id);
      $('cpResults').scrollIntoView({ behavior: 'smooth', block: 'start' });
    } catch (e) {
      showError(e.message === 'Cancelled' ? 'Cancelled.' : e.message);
    } finally {
      $('cpProgress').classList.add('hidden');
      $('cpAnalyze').disabled = false; $('cpAnalyze').textContent = 'Find best moments';
    }
  }

  function showError(msg) { const e = $('cpError'); e.textContent = msg; e.classList.toggle('hidden', !msg); }

  // ---------------------------------------------------------------- results list
  function ringClass(v) { return v >= 75 ? 'hi' : v >= 55 ? 'mid' : 'lo'; }

  function renderResults() {
    const a = state.analysis;
    $('cpResults').classList.remove('hidden');
    const head = $('cpVideoHead'); clear(head);
    const srcLabel = { youtube_captions: 'YouTube captions', youtube_auto_captions: 'YouTube auto-captions', whisper: 'Local Whisper', subtitle_file: 'Your subtitle file' }[a.transcript_source] || a.transcript_source;
    if (a.thumbnail) head.append(h('img', { src: a.thumbnail, alt: '', referrerpolicy: 'no-referrer' }));
    head.append(h('div', { class: 'cp-vt' },
      h('h2', { text: a.video_title || 'Video' }),
      h('p', { text: `${a.uploader || ''}  •  ${a.formatted_duration || ''}  •  ${a.word_count.toLocaleString()} words read  •  Transcript: ${srcLabel}  •  Ranking: ${a.engine === 'gemini' ? 'Gemini-assisted' : (a.engine === 'claude' ? 'Claude-assisted' : 'on-device')}` })));
    if (a.warning) head.append(h('div', { class: 'cp-banner', text: a.warning }));
    if (a.note) head.append(h('div', { class: 'cp-banner', text: a.note }));

    const list = $('cpList'); clear(list);
    a.clips.forEach((c) => {
      const ring = h('div', { class: 'cp-ring ' + ringClass(c.virality_score), style: `--v:${c.virality_score}` }, h('b', { text: String(c.virality_score) }));
      const panel = h('div', { class: 'cp-m-panel' }, (c.visual_preview || []).slice(0, 4).map((v) => h('span', { class: 'cp-mini', text: { keypoints: 'Key points', steps: 'Steps', compare: 'Compare', stat: 'Stat' }[v.kind] || v.kind })));
      list.append(h('button', { type: 'button', class: 'cp-moment', 'data-id': c.clip_id, onclick: () => selectClip(c.clip_id) },
        ring,
        h('div', {},
          h('div', { class: 'cp-m-top' },
            h('span', { class: 'cp-tier ' + ringClass(c.virality_score), text: c.tier_name }),
            h('span', { class: 'cp-time', text: `${mmss(c.start_time)} - ${mmss(c.end_time)}  (${Math.round(c.duration)}s)` }),
            h('span', { class: 'cp-rank', text: `#${c.rank}` })),
          h('div', { class: 'cp-m-title', text: c.hook_title }),
          h('div', { class: 'cp-m-excerpt', text: c.excerpt }),
          h('div', { class: 'cp-m-why', text: c.virality_reason }),
          panel)));
    });
  }

  // ---------------------------------------------------------------- studio
  function editsFor(c) {
    if (!state.edits[c.clip_id]) {
      state.edits[c.clip_id] = { start: c.start_time, end: c.end_time, hook: c.hook_title, layout: learned.layout || 'visual_split', capMode: 'auto',
        capStyle: learned.cap || 'karaoke_yellow', custom: c.excerpt, visuals: true, face: true, hookBanner: true };
    }
    return state.edits[c.clip_id];
  }

  function selectClip(id) {
    state.selected = id;
    document.querySelectorAll('.cp-moment').forEach((b) => b.classList.toggle('selected', b.dataset.id === id));
    renderStudio();
  }

  function field(label, control) { return h('div', { class: 'cp-field' }, h('label', {}, label, control)); }
  function select(opts, value, onchange) {
    const s = h('select', { onchange: (e) => onchange(e.target.value) }, opts.map(([v, t]) => h('option', { value: v, text: t })));
    s.value = value; return s;
  }
  function check(label, value, onchange) {
    return h('label', { class: 'cp-check' }, h('input', { type: 'checkbox', checked: value, onchange: (e) => onchange(e.target.checked) }), label);
  }
  function copyRow(text) {
    const btn = h('button', { type: 'button', class: 'cp-copy', text: 'Copy', onclick: () => copyText(text, btn) });
    return h('div', { class: 'cp-copyrow' }, h('span', { text }), btn);
  }

  function renderStudio() {
    const c = state.analysis.clips.find((x) => x.clip_id === state.selected); if (!c) return;
    const ed = editsFor(c), rd = state.renders[c.clip_id];
    const st = $('cpStudio'); clear(st);
    const main = h('div', { class: 'cp-panel' }), kitPanel = h('div', { class: 'cp-panel' });

    // phone preview / rendered video
    const phone = h('div', { class: 'cp-phone', id: 'cpPhone' });
    if (rd && rd.stream_url) {
      phone.append(h('video', { src: rd.stream_url, controls: true, playsinline: true, loop: true }));
    } else {
      phone.append(
        h('div', { class: 'cp-ph-top' }, ed.hookBanner ? h('div', { class: 'cp-ph-hook', text: ed.hook }) : null, 'Speaker', ed.capMode !== 'off' ? h('div', { class: 'cp-ph-cap', text: 'YOUR CAPTIONS' }) : null),
        ed.layout === 'visual_split' && ed.visuals ? h('div', { class: 'cp-ph-bot' }, h('i'), h('i'), h('i')) : null);
    }
    main.append(h('div', { class: 'cp-phone-wrap' }, phone));

    // controls
    const durHint = h('span', { class: 'cp-hint', style: 'margin-left:8px', text: `(${Math.max(0, Math.round(ed.end - ed.start))}s)` });
    const updDur = () => { durHint.textContent = `(${Math.max(0, Math.round(ed.end - ed.start))}s)`; };
    main.append(
      field('Hook banner (first 3.5 s)', h('input', { type: 'text', value: ed.hook, maxlength: '90', oninput: (e) => { ed.hook = e.target.value; const p = document.querySelector('.cp-ph-hook'); if (p) p.textContent = ed.hook; } })),
      h('div', { class: 'cp-row2' },
        field('Start (seconds)', h('input', { type: 'number', value: String(ed.start), min: '0', step: '0.5', oninput: (e) => { ed.start = parseFloat(e.target.value) || 0; updDur(); } })),
        field(h('span', {}, 'End (seconds)', durHint), h('input', { type: 'number', value: String(ed.end), min: '1', step: '0.5', oninput: (e) => { ed.end = parseFloat(e.target.value) || 0; updDur(); } }))),
      h('div', { class: 'cp-row2' },
        field('Layout', select([['visual_split', 'Speaker + diagram panel'], ['broll_pip', 'B-Roll + Circular Speaker PiP'], ['speaker_full', 'Full-screen speaker']], ed.layout, (v) => { ed.layout = v; renderStudio(); })),
        field('Captions', select([['auto', 'Auto, word highlight'], ['custom', 'My own text'], ['off', 'None']], ed.capMode, (v) => { ed.capMode = v; renderStudio(); }))));
    if (ed.capMode === 'auto') {
      main.append(field('Caption style', select([['karaoke_yellow', 'Yellow highlight'], ['karaoke_green', 'Green highlight'], ['minimal_white', 'Plain white']], ed.capStyle, (v) => { ed.capStyle = v; })));
    }
    if (ed.capMode === 'custom') {
      main.append(field('Caption text (spread evenly over the clip)', h('textarea', { oninput: (e) => { ed.custom = e.target.value; } }, ed.custom)));
      main.lastChild.querySelector('textarea').value = ed.custom;
    }
    main.append(
      check('Diagram panel (auto-built from what is being said)', ed.visuals, (v) => { ed.visuals = v; renderStudio(); }),
      check('Follow the speaker\'s face', ed.face, (v) => { ed.face = v; }),
      check('Show hook banner', ed.hookBanner, (v) => { ed.hookBanner = v; renderStudio(); }));

    const status = h('div', { class: 'cp-render-status', id: 'cpRenderStatus', 'aria-live': 'polite' });
    const bar = h('div', { class: 'cp-bar cp-hidden', id: 'cpRenderBar' }, h('span', { id: 'cpRenderFill' }));
    const btnPrev = h('button', { type: 'button', class: 'cp-btn cp-btn-ghost', id: 'cpPreview', text: 'Quick preview (10 s)', onclick: () => doRender(c, true) });
    const btnFull = h('button', { type: 'button', class: 'cp-btn cp-btn-primary', id: 'cpRender', text: 'Render reel', onclick: () => doRender(c, false) });
    const btnCancel = h('button', { type: 'button', class: 'cp-btn cp-btn-ghost cp-hidden', id: 'cpRenderCancel', text: 'Cancel', onclick: () => cancelJob(state.renderJob) });
    main.append(h('div', { class: 'cp-actions' }, btnPrev, btnFull, btnCancel), bar, status);

    if (rd && !rd.draft) main.append(resultBlock(c, rd));
    else if (rd && rd.draft) main.append(h('div', { class: 'cp-note', text: 'This is a 10-second preview. Press "Render reel" for the full video.' }));
    kitPanel.append(postKit(c));
    st.append(main, kitPanel);
  }

  async function doRender(c, draft) {
    const ed = editsFor(c);
    const dur = ed.end - ed.start;
    if (dur < 5 || dur > 180) { toast('Clip must be between 5 and 180 seconds', true); return; }
    if ($('cpPerm').value === 'not_sure') { toast("Pick 'My own video' or 'I have permission' first", true); return; }
    const prev = $('cpPreview'), full = $('cpRender'), cancel = $('cpRenderCancel'), bar = $('cpRenderBar'), fill = $('cpRenderFill'), status = $('cpRenderStatus');
    prev.disabled = full.disabled = true; cancel.classList.remove('cp-hidden'); bar.classList.remove('cp-hidden');
    fill.style.width = '3%'; status.textContent = draft ? 'Building preview...' : 'Rendering...';
    const phone = $('cpPhone'); phone.append(h('div', { class: 'cp-spin', id: 'cpSpin', text: draft ? 'Building preview...' : 'Rendering reel...' }));
    try {
      const res = await runJob('/api/clipper/render', {
        video_source: state.analysis.source, start_time: ed.start, duration: dur, reframing_mode: ed.face ? 'face_track' : 'center_crop',
        subtitle_style: ed.capStyle, subtitle_text: ed.capMode === 'custom' ? ed.custom : '', hook_title: ed.hook, burn_hook_banner: ed.hookBanner,
        analysis_id: state.analysis.analysis_id, layout: ed.layout, caption_mode: ed.capMode, visuals: ed.visuals, draft,
        channel: channel(), source_permission: $('cpPerm').value
      }, (p, m) => { fill.style.width = Math.max(3, p) + '%'; status.textContent = m || ''; $('cpSpin') && ($('cpSpin').textContent = `${draft ? 'Preview' : 'Rendering'}  ${Math.round(p)}%`); }, state.renderJob);
      state.renders[c.clip_id] = res;
      renderStudio();
      const s2 = $('cpRenderStatus');
      if (s2 && res.notes && res.notes.length) s2.append(h('div', { class: 'cp-note', text: res.notes.join('  ') }));
    } catch (e) {
      status.textContent = ''; $('cpSpin') && $('cpSpin').remove();
      if (e.message !== 'Cancelled') showError(e.message);
      prev.disabled = full.disabled = false; cancel.classList.add('cp-hidden'); bar.classList.add('cp-hidden');
    }
  }

  function resultBlock(c, rd) {
    const kit = c.postkit;
    const exportBtn = h('button', { type: 'button', class: 'cp-btn cp-btn-ghost cp-small', text: 'Save ready-to-post folder' });
    const out = h('div', { class: 'cp-note' });
    exportBtn.addEventListener('click', async () => {
      exportBtn.disabled = true;
      try {
        const r = await api('/api/export/pack', { method: 'POST', body: JSON.stringify({
          channel: channel(), video_path: rd.filepath, title: kit.youtube.titles[0], description: kit.youtube.description,
          ig_hashtags: kit.instagram.hashtags_limit, yt_hashtags: kit.youtube.hashtags_15, tags_field: kit.youtube.tags_field,
          music_source: 'none', ai_used: false, alternatives: kit.youtube.titles }) });
        out.textContent = 'Saved to: ' + r.folder;
      } catch (e) { out.textContent = e.message; }
      exportBtn.disabled = false;
    });
    const openBtn = h('button', { type: 'button', class: 'cp-btn cp-btn-ghost cp-small', style: 'margin-left:8px', text: 'Open in Explorer', onclick: () => api('/api/open-file', { method: 'POST', body: JSON.stringify({ filepath: rd.filepath }) }).catch((e) => toast(e.message, true)) });
    return h('div', { class: 'cp-result' },
      h('div', {}, 'Reel ready: ', h('a', { href: rd.stream_url, download: rd.filename, text: rd.filename }),
        `  (${rd.layout === 'visual_split' ? 'speaker + ' + (rd.cards || 0) + ' diagram cards' : 'full-screen'}, captions: ${rd.captions})`),
      h('div', { style: 'margin-top:8px' }, exportBtn, openBtn), out);
  }

  // ---------------------------------------------------------------- post kit (copy & paste)
  function postKit(c) {
    const kit = c.postkit, wrap = h('div', { class: 'cp-kit' });
    const tabs = h('div', { class: 'cp-tabs' },
      h('button', { type: 'button', class: 'cp-tab' + (state.tab === 'yt' ? ' active' : ''), text: 'YouTube Shorts', onclick: () => { state.tab = 'yt'; renderStudio(); } }),
      h('button', { type: 'button', class: 'cp-tab' + (state.tab === 'ig' ? ' active' : ''), text: 'Instagram Reels', onclick: () => { state.tab = 'ig'; renderStudio(); } }));
    wrap.append(tabs);
    if (state.tab === 'yt') {
      wrap.append(h('h4', { text: 'Title options' }), ...kit.youtube.titles.map(copyRow),
        h('h4', { text: 'Description (hashtags included)' }), copyRow(kit.youtube.description),
        h('div', { class: 'cp-hint', text: 'YouTube shows only the first 3 hashtags above the title and ignores ALL of them if a description has more than 15, so the description holds 15.' }));
    } else {
      wrap.append(h('h4', { text: 'Hook lines (first line of the caption)' }), ...kit.instagram.hooks.map(copyRow),
        h('h4', { text: 'Caption (hashtags included)' }), copyRow(kit.instagram.caption),
        h('div', { class: 'cp-hint', text: `Instagram's current hashtag limit is reported as 5 per post, so the caption uses ${kit.instagram.hashtags_limit.length}. Change the limit in Settings.` }));
    }
    const all = kit.hashtags_30;
    const mk = (label, n) => { const b = h('button', { type: 'button', class: 'cp-copy', text: label }); b.addEventListener('click', () => copyText(all.slice(0, n).join(' '), b)); return b; };
    wrap.append(h('h4', { text: `All ${all.length} hashtags (lowercase)` }),
      h('div', { class: 'cp-tagbar' }, mk(`Copy all ${all.length}`, all.length), mk('Copy 15 (YouTube)', 15), mk(`Copy ${kit.instagram.hashtags_limit.length} (Instagram)`, kit.instagram.hashtags_limit.length)),
      h('div', { class: 'cp-tags' }, all.map((t, i) => h('span', { class: 'cp-tag' + (i < 5 ? ' hot' : ''), text: t }))),
      h('div', { class: 'cp-hint', text: kit.source === 'claude' ? 'Written with Claude.' : 'Written on this computer from the transcript. Add a Claude key in Settings for sharper wording.' }));
    return wrap;
  }

  // ---------------------------------------------------------------- download all + Word (.docx)
  async function downloadAllReels(guideOnly = false) {
    const a = state.analysis;
    if (!a || !a.clips || !a.clips.length) { toast('Analyze a video first.', true); return; }
    if ($('cpPerm').value === 'not_sure') { toast("Pick 'My own video' or 'I have permission' first", true); return; }

    const btn = $('cpDownloadAll'), cancel = $('cpAllCancel'), bar = $('cpAllBar'), fill = $('cpAllFill'), status = $('cpAllStatus'), resBox = $('cpAllResult');
    btn.disabled = true;
    if ($('cpGuideOnly')) $('cpGuideOnly').disabled = true;
    cancel.classList.remove('cp-hidden');
    bar.classList.remove('cp-hidden');
    resBox.classList.add('cp-hidden');
    clear(resBox);
    fill.style.width = '3%';
    const topN = +$('cpDlCount').value;
    const willRender = topN > 0 ? Math.min(topN, a.clips.length) : a.clips.length;
    status.textContent = guideOnly ? 'Writing the post guide...' : `Writing the guide first, then rendering ${willRender} reel(s) (roughly ${Math.max(1, Math.round(willRender * 1.5))} min)...`;

    const payloadClips = a.clips.map((c) => {
      const ed = state.edits[c.clip_id];
      const rd = state.renders[c.clip_id];
      return {
        clip_id: c.clip_id,
        rank: c.rank,
        start_time: ed ? ed.start : c.start_time,
        end_time: ed ? ed.end : c.end_time,
        duration: ed ? (ed.end - ed.start) : c.duration,
        formatted_range: c.formatted_range,
        hook_title: ed ? ed.hook : c.hook_title,
        layout: ed ? ed.layout : 'visual_split',
        caption_mode: ed ? ed.capMode : 'auto',
        subtitle_style: ed ? ed.capStyle : 'karaoke_yellow',
        subtitle_text: ed && ed.capMode === 'custom' ? ed.custom : '',
        visuals: ed ? ed.visuals : true,
        face_track: ed ? ed.face : true,
        burn_hook_banner: ed ? ed.hookBanner : true,
        rendered_filepath: rd && !rd.draft ? rd.filepath : '',
        postkit: c.postkit,
        hashtags: c.hashtags,
      };
    });

    try {
      const r = await runJob('/api/clipper/download-all', {
        analysis_id: a.analysis_id,
        video_source: a.source,
        video_title: a.video_title || '',
        uploader: a.uploader || '',
        channel: channel(),
        source_permission: $('cpPerm').value,
        top_n: topN, guide_only: guideOnly, seo: a.seo || {},
        clips: payloadClips,
      }, (p, m) => {
        fill.style.width = Math.max(3, p) + '%';
        status.textContent = m || `Rendering (${Math.round(p)}%)...`;
      }, state.allJob);

      const nFail = (r.failed || []).length;
      status.textContent = r.guide_only ? 'Post guide ready. No videos were rendered.'
        : `Done! ${r.count} of ${r.selected} reel(s) saved${nFail ? `, ${nFail} failed (see the guide)` : ''}${r.stopped ? ' (stopped early)' : ''}.`;
      resBox.classList.remove('cp-hidden');
      const openFolderBtn = h('button', {
        type: 'button',
        class: 'cp-btn cp-btn-ghost cp-small',
        style: 'margin-top:8px',
        text: 'Open Folder',
        onclick: () => api('/api/clipper/open-desk', { method: 'POST', body: JSON.stringify({ folder: r.folder, mode: 'folder' }) }).catch((e) => toast(e.message, true))
      });
      const guideBtn = h('button', {
        type: 'button', class: 'cp-btn cp-btn-primary cp-small', style: 'margin:8px 0 0 8px', text: 'Open Word guide',
        onclick: () => api('/api/clipper/open-desk', { method: 'POST', body: JSON.stringify({ folder: r.folder, mode: 'guide' }) }).catch((e) => toast(e.message, true))
      });
      const deskBtn = h('button', {
        type: 'button', class: 'cp-btn cp-btn-primary cp-small', style: 'margin:8px 0 0 8px', text: 'Open Upload Desk',
        onclick: () => api('/api/clipper/open-desk', { method: 'POST', body: JSON.stringify({ folder: r.folder, mode: 'desk' }) }).catch((e) => toast(e.message, true))
      });
      resBox.append(
        h('div', { text: `${r.guide_only ? 'Guide' : `Saved ${r.count} video(s) and the guide`} in: ${r.folder}` }),
        ...(nFail ? [h('div', { class: 'cp-hint', text: `Not rendered: ${r.failed.map((f) => '#' + f.clip + ' (' + f.error.slice(0, 60) + ')').join('; ')}` })] : []),
        openFolderBtn, guideBtn, deskBtn
      );
      loadFolders();
    } catch (e) {
      status.textContent = e.message === 'Cancelled' ? 'Cancelled.' : '';
      if (e.message !== 'Cancelled') showError(e.message);
    } finally {
      btn.disabled = false;
      if ($('cpGuideOnly')) $('cpGuideOnly').disabled = false;
      cancel.classList.add('cp-hidden');
    }
  }

  // ---------------------------------------------------------------- learn an edit style from a reference video
  let learned = { layout: '', cap: '' };
  fetch('/api/settings').then((r) => r.json()).then((s) => { learned = { layout: s.style_layout || '', cap: s.style_caption_style || '' }; }).catch(() => {});
  async function learnStyle() {
    const url = $('cpStyleUrl').value.trim(), out = $('cpStyleOut'), st = $('cpStyleStatus'), go = $('cpStyleGo');
    if (!url) { toast('Paste the link of a video whose editing you like.', true); return; }
    go.disabled = true; clear(out); st.textContent = 'Starting...';
    try {
      const { job_id } = await api('/api/clipper/learn-style', { method: 'POST', body: JSON.stringify({ url }) });
      for (;;) {
        const j = await api('/api/jobs/' + job_id);
        st.textContent = j.message || '';
        if (j.status === 'done') {
          const r = j.result, rec = r.recommendation;
          st.textContent = `Measured: ${r.title}`;
          out.append(h('ul', {}, rec.notes.map((n) => h('li', { text: n }))),
            h('div', { class: 'cp-hint', text: `Will set: zoom every ${rec.style_zoom_every || 'off'} s, caption ${rec.style_caption_style || 'unchanged'}, layout ${rec.style_layout}. Colour and layout are pixel estimates.` }),
            h('button', { type: 'button', class: 'cp-btn cp-btn-primary cp-small', text: 'Apply to my reels', onclick: async () => {
              await api('/api/clipper/apply-style', { method: 'POST', body: JSON.stringify(rec) });
              learned = { layout: rec.style_layout, cap: rec.style_caption_style };
              toast('Style applied: new reels will use it.');
            } }));
          break;
        }
        if (j.status !== 'running' && j.status !== 'queued') throw new Error(j.error || j.status);
        await new Promise((res) => setTimeout(res, 1200));
      }
    } catch (e) { st.textContent = e.message; }
    go.disabled = false;
  }
  if ($('cpStyleGo')) $('cpStyleGo').addEventListener('click', learnStyle);

  // ---------------------------------------------------------------- viral playbook
  async function loadPlaybook() {
    const box = $('cpPbList');
    if (!box) return;
    try {
      const d = await api('/api/playbook');
      clear(box);
      $('cpPbCount').textContent = d.rules.length ? `(${d.rules.filter((r) => r.enabled).length} of ${d.rules.length} rules on)` : '';
      d.rules.forEach((r) => box.append(h('div', { style: 'display:flex;gap:8px;align-items:center;padding:4px 0' }, [
        h('input', { type: 'checkbox', checked: r.enabled, 'aria-label': 'Use this rule', onchange: (e) => api(`/api/playbook/${r.id}/toggle`, { method: 'POST', body: JSON.stringify({ enabled: e.target.checked }) }).then(loadPlaybook).catch((x) => toast(x.message, true)) }),
        h('span', { style: 'flex:1', text: `[${r.area}] ${r.text}` }),
        h('button', { type: 'button', class: 'cp-btn cp-btn-ghost cp-small', text: 'Delete', onclick: () => api(`/api/playbook/${r.id}`, { method: 'DELETE' }).then(loadPlaybook).catch((x) => toast(x.message, true)) })])));
    } catch (e) { /* optional */ }
  }
  async function saveRules(rules, source) {
    await api('/api/playbook/save', { method: 'POST', body: JSON.stringify({ rules, source }) });
    clear($('cpPbCandidates')); loadPlaybook();
  }
  async function learnPlaybook() {
    const url = $('cpPbUrl').value.trim(), text = $('cpPbText').value.trim(), st = $('cpPbStatus'), go = $('cpPbGo'), cand = $('cpPbCandidates');
    go.disabled = true; clear(cand); st.textContent = 'Starting...';
    try {
      const { job_id } = await api('/api/playbook/learn', { method: 'POST', body: JSON.stringify({ url, text }) });
      for (;;) {
        const j = await api('/api/jobs/' + job_id);
        st.textContent = j.message || '';
        if (j.status === 'done') {
          const r = j.result, boxes = [];
          st.textContent = `Found ${r.rules.length} rules${r.title ? ' in: ' + r.title : ''}. Untick any you do not want.`;
          r.rules.forEach((x) => { const cb = h('input', { type: 'checkbox', checked: true }); boxes.push([cb, x]);
            cand.append(h('label', { style: 'display:flex;gap:8px;padding:3px 0' }, [cb, h('span', { text: `[${x.area}] ${x.text}` })])); });
          cand.append(h('button', { type: 'button', class: 'cp-btn cp-btn-primary cp-small', text: 'Save the ticked rules', onclick: () => saveRules(boxes.filter(([cb]) => cb.checked).map(([, x]) => x), r.source).then(() => { st.textContent = 'Saved.'; }).catch((e) => toast(e.message, true)) }));
          break;
        }
        if (j.status !== 'running' && j.status !== 'queued') throw new Error(j.error || j.status);
        await new Promise((res) => setTimeout(res, 1200));
      }
    } catch (e) { st.textContent = e.message; }
    go.disabled = false;
  }
  if ($('cpPbGo')) $('cpPbGo').addEventListener('click', learnPlaybook);
  if ($('cpPbAdd')) $('cpPbAdd').addEventListener('click', () => { const t = $('cpPbNew').value.trim(); if (t) saveRules([{ text: t, area: 'other' }], 'typed by me').then(() => { $('cpPbNew').value = ''; }).catch((e) => toast(e.message, true)); });
  loadPlaybook();

  // ---------------------------------------------------------------- podcast folders
  async function loadFolders() {
    const box = $('cpFolders');
    if (!box) return;
    try {
      const d = await api('/api/clipper/folders?channel=' + encodeURIComponent(channel()));
      clear(box);
      if (!d.folders.length) { box.append(h('div', { class: 'cp-muted', text: 'No finished podcasts yet. Use "Download all" once and they appear here.' })); return; }
      box.append(h('div', { style: 'font-weight:600;margin:12px 0 6px', text: 'Your podcast folders' }));
      d.folders.forEach((f) => box.append(h('div', { style: 'display:flex;gap:8px;align-items:center;justify-content:space-between;padding:6px 0' }, [
        h('span', { text: `${f.name}  (${f.clips} clips)` }),
        h('span', {}, [
          h('button', { type: 'button', class: 'cp-btn cp-btn-primary cp-small', text: 'Upload desk', onclick: () => api('/api/clipper/open-desk', { method: 'POST', body: JSON.stringify({ folder: f.path, mode: 'desk' }) }).catch((e) => toast(e.message, true)) }),
          h('button', { type: 'button', class: 'cp-btn cp-btn-ghost cp-small', style: 'margin-left:6px', text: 'Folder', onclick: () => api('/api/clipper/open-desk', { method: 'POST', body: JSON.stringify({ folder: f.path, mode: 'folder' }) }).catch((e) => toast(e.message, true)) }),
        ]),
      ])));
    } catch (e) { /* folder list is optional */ }
  }

  // ---------------------------------------------------------------- wiring
  loadFolders();
  $('cpAnalyze').addEventListener('click', startAnalysis);
  if ($('cpDownloadAll')) $('cpDownloadAll').addEventListener('click', () => downloadAllReels(false));
  if ($('cpGuideOnly')) $('cpGuideOnly').addEventListener('click', () => downloadAllReels(true));
  if ($('cpAllCancel')) $('cpAllCancel').addEventListener('click', () => cancelJob(state.allJob));
  $('cpSource').addEventListener('keydown', (e) => { if (e.key === 'Enter') startAnalysis(); });
  $('cpCancel').addEventListener('click', () => cancelJob(state.analyzeJob));
  $('cpBrowse').addEventListener('click', async () => {
    if (window.pywebview && window.pywebview.api && window.pywebview.api.pick_file) {
      const p = await window.pywebview.api.pick_file('video'); if (p) $('cpSource').value = p;
    } else {
      const p = prompt('Paste the full path of the video file:'); if (p) $('cpSource').value = p.replace(/^"|"$/g, '');
    }
  });
  document.querySelectorAll('[data-tab="tab-clipper"]').forEach((el) => el.addEventListener('click', loadCaps));
  loadCaps();
})();
