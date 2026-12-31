// ReelCraft Studio - Creator Pro Engine Logic

document.addEventListener('DOMContentLoaded', () => {
  // Navigation Tabs
  const navTabs = document.querySelectorAll('.nav-tab');
  const tabPanes = document.querySelectorAll('.tab-pane');

  navTabs.forEach(tab => {
    tab.addEventListener('click', () => {
      const targetId = tab.dataset.tab;
      navTabs.forEach(t => t.classList.remove('active'));
      tabPanes.forEach(p => p.classList.remove('active'));
      tab.classList.add('active');
      const pane = document.getElementById(targetId);
      if (pane) pane.classList.add('active');

      if (targetId === 'tab-library') {
        loadHistory();
        loadStorageStats();
      } else if (targetId === 'tab-audio-studio') {
        loadWorshipPresets();
        loadVoiceProfiles();
      } else if (targetId === 'tab-kids-studio') {
        loadKidsStyles();
      } else if (targetId === 'tab-radar') {
        loadRadarApiKey();
      }
    });
  });

  // Open Downloads Folder
  const btnOpenFolder = document.getElementById('btnOpenDownloadsFolder');
  btnOpenFolder.addEventListener('click', async () => {
    try {
      await fetch('/api/open-folder', { method: 'POST' });
    } catch (e) {
      console.error("Open folder failed:", e);
    }
  });

  // Clean Temp Cache Button
  const btnCleanTempTop = document.getElementById('btnCleanTempTop');
  const btnCleanTempManual = document.getElementById('btnCleanTempManual');

  async function triggerCleanCache() {
    try {
      const resp = await fetch('/api/system/clean-temp', { method: 'POST' });
      const data = await resp.json();
      alert(`Cache cleaned! Freed ${data.freed_mb} MB of disk storage.`);
      loadStorageStats();
    } catch (e) {
      alert("Failed to clean cache: " + e.message);
    }
  }

  if (btnCleanTempTop) btnCleanTempTop.addEventListener('click', triggerCleanCache);
  if (btnCleanTempManual) btnCleanTempManual.addEventListener('click', triggerCleanCache);

  // --- TAB 1: DOWNLOADER LOGIC ---
  const urlInput = document.getElementById('urlInput');
  const btnPaste = document.getElementById('btnPasteClipboard');
  const btnInspect = document.getElementById('btnInspect');
  const inspectLoading = document.getElementById('inspectLoading');
  const inspectError = document.getElementById('inspectError');
  const errorMessage = document.getElementById('errorMessage');
  
  const mediaCard = document.getElementById('mediaCard');
  const mediaThumbnail = document.getElementById('mediaThumbnail');
  const mediaTitle = document.getElementById('mediaTitle');
  const mediaAuthor = document.getElementById('mediaAuthor');
  const mediaDurationBadge = document.getElementById('mediaDurationBadge');
  const mediaPlatformBadge = document.getElementById('mediaPlatformBadge');
  const formatGrid = document.getElementById('formatGrid');
  const btnStartDownload = document.getElementById('btnStartDownload');

  const progressCard = document.getElementById('progressCard');
  const progressStatus = document.getElementById('progressStatus');
  const progressFilename = document.getElementById('progressFilename');
  const progressSpeed = document.getElementById('progressSpeed');
  const progressEta = document.getElementById('progressEta');
  const progressPct = document.getElementById('progressPct');
  const progressBarFill = document.getElementById('progressBarFill');
  const progressFooter = document.getElementById('progressFooter');
  const btnOpenFile = document.getElementById('btnOpenFile');
  const btnShowInFolder = document.getElementById('btnShowInFolder');

  let currentInspectedData = null;
  let selectedFormatId = null;
  let activePollingTimer = null;
  let activeFilePath = null;

  btnPaste.addEventListener('click', async () => {
    try {
      const text = await navigator.clipboard.readText();
      if (text && text.trim().startsWith('http')) {
        urlInput.value = text.trim();
        inspectCurrentUrl();
      }
    } catch (e) {
      urlInput.focus();
    }
  });

  urlInput.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') inspectCurrentUrl();
  });

  btnInspect.addEventListener('click', inspectCurrentUrl);

  async function inspectCurrentUrl() {
    const url = urlInput.value.trim();
    if (!url) return;

    inspectError.style.display = 'none';
    mediaCard.style.display = 'none';
    progressCard.style.display = 'none';
    inspectLoading.style.display = 'flex';

    try {
      const resp = await fetch('/api/probe', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ url })
      });

      const data = await resp.json();
      if (!resp.ok) throw new Error(data.detail || 'Could not parse media link.');

      currentInspectedData = data;
      renderInspectionCard(data);
    } catch (err) {
      errorMessage.textContent = err.message;
      inspectError.style.display = 'flex';
    } finally {
      inspectLoading.style.display = 'none';
    }
  }

  const choiceActionCards = document.getElementById('choiceActionCards');
  const choiceHeaderLabel = document.getElementById('choiceHeaderLabel');
  const moreFormatsSection = document.getElementById('moreFormatsSection');

  function renderInspectionCard(data) {
    mediaThumbnail.src = data.thumbnail || 'https://images.unsplash.com/photo-1618005182384-a83a8bd57fbe?w=600';
    mediaTitle.textContent = data.title;
    mediaAuthor.textContent = data.author;
    
    if (data.duration_str) {
      mediaDurationBadge.textContent = data.duration_str;
      mediaDurationBadge.style.display = 'block';
    } else {
      mediaDurationBadge.style.display = 'none';
    }

    mediaPlatformBadge.textContent = (data.platform || 'WEB').toUpperCase();

    // Clear previous
    choiceActionCards.innerHTML = '';
    formatGrid.innerHTML = '';

    if (data.media_type === 'video') {
      choiceHeaderLabel.textContent = 'CHOOSE DOWNLOAD OPTION (4K LOSSLESS, 1080P, OR PRESENT AUDIO)';
      moreFormatsSection.style.display = 'block';

      // 1. 4K Ultra HD Video with Uncompressed Lossless Audio
      const card4k = document.createElement('div');
      card4k.className = 'choice-card-btn primary-4k';
      card4k.innerHTML = `
        <div class="choice-card-header">
          <span class="choice-type-title">
            <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5">
              <polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2"></polygon>
            </svg>
            4K Video (Lossless Audio)
          </span>
          <span class="tag tag-amber">4K UHD</span>
        </div>
        <p class="choice-type-desc">Ultra HD 4K (2160p) video with uncompressed lossless 384k studio audio.</p>
        <span class="choice-cta-badge">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5"><polyline points="7 10 12 15 17 10"></polyline><line x1="12" y1="15" x2="12" y2="3"></line></svg>
          Download 4K Lossless Video
        </span>
      `;
      card4k.addEventListener('click', () => {
        executeDirectDownload('video_4k_lossless');
      });
      choiceActionCards.appendChild(card4k);

      // 2. Full HD 1080p Video Card
      const videoCard = document.createElement('div');
      videoCard.className = 'choice-card-btn primary-video';
      videoCard.innerHTML = `
        <div class="choice-card-header">
          <span class="choice-type-title">
            <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5">
              <polygon points="23 7 16 12 23 17 23 7"></polygon>
              <rect x="1" y="5" width="15" height="14" rx="2" ry="2"></rect>
            </svg>
            Full HD Video (1080p MP4)
          </span>
          <span class="tag tag-yt">1080p HD</span>
        </div>
        <p class="choice-type-desc">Standard 1080p MP4 video with crystal-clear 320k AAC sound.</p>
        <span class="choice-cta-badge">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5"><polyline points="7 10 12 15 17 10"></polyline><line x1="12" y1="15" x2="12" y2="3"></line></svg>
          Download 1080p Video (MP4)
        </span>
      `;
      // Find default video format
      const bestVidFmt = data.formats.find(f => f.id === 'video_1080' || f.id === 'video_best') || { id: 'video_best' };
      videoCard.addEventListener('click', () => {
        executeDirectDownload(bestVidFmt.id);
      });
      choiceActionCards.appendChild(videoCard);

      // 3. Video's Present Original Audio (Untouched Master Track)
      const originalAudioCard = document.createElement('div');
      originalAudioCard.className = 'choice-card-btn primary-original';
      originalAudioCard.innerHTML = `
        <div class="choice-card-header">
          <span class="choice-type-title">
            <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5">
              <path d="M2 12h20M7 7v10M12 4v16M17 9v6"></path>
            </svg>
            Video Present Audio
          </span>
          <span class="tag tag-cyan">0% LOSS</span>
        </div>
        <p class="choice-type-desc">Extract the exact audio present in this video with 0% loss (original stream copy).</p>
        <span class="choice-cta-badge">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5"><polyline points="7 10 12 15 17 10"></polyline><line x1="12" y1="15" x2="12" y2="3"></line></svg>
          Download Present Audio
        </span>
      `;
      originalAudioCard.addEventListener('click', () => {
        executeDirectDownload('audio_original');
      });
      choiceActionCards.appendChild(originalAudioCard);

      // 4. Direct Music / Studio 320k MP3 Audio Card
      const audioCard = document.createElement('div');
      audioCard.className = 'choice-card-btn primary-audio';
      audioCard.innerHTML = `
        <div class="choice-card-header">
          <span class="choice-type-title">
            <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5">
              <path d="M9 18V5l12-2v13"></path>
              <circle cx="6" cy="18" r="3"></circle>
              <circle cx="18" cy="16" r="3"></circle>
            </svg>
            Studio Audio (320k MP3)
          </span>
          <span class="tag tag-mp3">320K CBR</span>
        </div>
        <p class="choice-type-desc">High-clarity 320 kbps CBR MP3 audio for worship songs & stems.</p>
        <span class="choice-cta-badge">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5"><polyline points="7 10 12 15 17 10"></polyline><line x1="12" y1="15" x2="12" y2="3"></line></svg>
          Download 320k Audio (MP3)
        </span>
      `;
      audioCard.addEventListener('click', () => {
        executeDirectDownload('audio_mp3_320');
      });
      choiceActionCards.appendChild(audioCard);

      // Populate advanced format pills
      data.formats.forEach((fmt) => {
        const pill = document.createElement('div');
        pill.className = 'format-pill';
        pill.innerHTML = `
          <div class="pill-top">
            <span class="pill-label">${fmt.label}</span>
            <span class="pill-badge">${fmt.badge || 'PRO'}</span>
          </div>
        `;
        pill.addEventListener('click', () => {
          executeDirectDownload(fmt.id);
        });
        formatGrid.appendChild(pill);
      });

    } else if (data.media_type === 'audio') {
      choiceHeaderLabel.textContent = 'MUSIC AUDIO STREAM DETECTED';
      moreFormatsSection.style.display = 'none';

      const audioCard = document.createElement('div');
      audioCard.className = 'choice-card-btn primary-audio';
      audioCard.innerHTML = `
        <div class="choice-card-header">
          <span class="choice-type-title">
            <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5">
              <path d="M9 18V5l12-2v13"></path>
              <circle cx="6" cy="18" r="3"></circle>
              <circle cx="18" cy="16" r="3"></circle>
            </svg>
            Download Music (MP3)
          </span>
          <span class="tag tag-mp3">320 KBPS</span>
        </div>
        <p class="choice-type-desc">Extract highest-quality studio MP3 audio.</p>
        <span class="choice-cta-badge">Download MP3 Audio</span>
      `;
      audioCard.addEventListener('click', () => {
        executeDirectDownload('audio_mp3_320');
      });
      choiceActionCards.appendChild(audioCard);

    } else {
      // Image
      choiceHeaderLabel.textContent = 'HIGH-RESOLUTION IMAGE ASSET';
      moreFormatsSection.style.display = 'none';

      const imgCard = document.createElement('div');
      imgCard.className = 'choice-card-btn primary-video';
      imgCard.innerHTML = `
        <div class="choice-card-header">
          <span class="choice-type-title">
            <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5">
              <rect x="3" y="3" width="18" height="18" rx="2" ry="2"></rect>
              <circle cx="8.5" cy="8.5" r="1.5"></circle>
              <polyline points="21 15 16 10 5 21"></polyline>
            </svg>
            Download Original Image
          </span>
          <span class="tag tag-pin">MAX RES</span>
        </div>
        <p class="choice-type-desc">Download original full-resolution image without compression.</p>
        <span class="choice-cta-badge">Download Image</span>
      `;
      imgCard.addEventListener('click', () => {
        executeDirectDownload('original_image');
      });
      choiceActionCards.appendChild(imgCard);
    }

    mediaCard.style.display = 'grid';
  }

  async function executeDirectDownload(formatId) {
    if (!currentInspectedData) return;

    try {
      const resp = await fetch('/api/download', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          url: currentInspectedData.url,
          format_id: formatId
        })
      });

      const res = await resp.json();
      if (!resp.ok) throw new Error(res.detail || 'Download trigger failed');

      startTrackingProgress(res.job_id);
    } catch (e) {
      alert("Download error: " + e.message);
    }
  }

  function startTrackingProgress(jobId) {
    if (activePollingTimer) clearInterval(activePollingTimer);

    progressCard.style.display = 'block';
    progressFooter.style.display = 'none';
    progressBarFill.style.width = '0%';
    progressPct.textContent = '0%';
    progressStatus.textContent = 'CONNECTING';
    let cancelBtn = document.getElementById('dlCancelBtn');
    if (!cancelBtn) {
      cancelBtn = document.createElement('button');
      cancelBtn.id = 'dlCancelBtn'; cancelBtn.type = 'button'; cancelBtn.textContent = 'Cancel';
      cancelBtn.style.cssText = 'margin-top:8px;padding:6px 14px;border-radius:6px;cursor:pointer';
      progressCard.append(cancelBtn);
    }
    cancelBtn.style.display = 'inline-block'; cancelBtn.disabled = false;
    cancelBtn.onclick = () => { cancelBtn.disabled = true; fetch(`/api/download/${jobId}/cancel`, { method: 'POST' }); };

    activePollingTimer = setInterval(async () => {
      try {
        const resp = await fetch(`/api/progress/${jobId}`);
        if (!resp.ok) return;

        const job = await resp.json();
        progressFilename.textContent = job.filename || currentInspectedData?.title || 'Downloading media...';
        progressStatus.textContent = job.status.toUpperCase();
        progressBarFill.style.width = `${job.progress}%`;
        progressPct.textContent = `${job.progress}%`;
        progressSpeed.textContent = job.speed || '';
        progressEta.textContent = job.eta ? `ETA: ${job.eta}` : '';

        if (job.status === 'completed' || job.status === 'error' || job.status === 'cancelled') cancelBtn.style.display = 'none';
        if (job.status === 'cancelled') {
          clearInterval(activePollingTimer);
          activePollingTimer = null;
          progressStatus.textContent = 'CANCELLED';
        } else if (job.status === 'completed') {
          clearInterval(activePollingTimer);
          activePollingTimer = null;
          progressBarFill.style.width = '100%';
          progressPct.textContent = '100%';
          progressStatus.textContent = 'COMPLETED';
          progressStatus.style.backgroundColor = 'rgba(16, 185, 129, 0.2)';
          progressStatus.style.color = '#10b981';
          progressFooter.style.display = 'flex';
          activeFilePath = job.filepath;
        } else if (job.status === 'error') {
          clearInterval(activePollingTimer);
          activePollingTimer = null;
          progressStatus.textContent = 'FAILED';
          alert('Download error: ' + (job.error || 'Unknown error'));
        }
      } catch (err) {
        console.error("Progress poll err:", err);
      }
    }, 500);
  }

  btnOpenFile.addEventListener('click', async () => {
    if (!activeFilePath) return;
    await fetch('/api/open-file', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ filepath: activeFilePath })
    });
  });

  btnShowInFolder.addEventListener('click', async () => {
    if (!activeFilePath) return;
    await fetch('/api/open-file', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ filepath: activeFilePath })
    });
  });

  // --- TAB 2: WORSHIP AUDIO STUDIO ---
  const masterAudioPathInput = document.getElementById('masterAudioPathInput');
  const btnPasteMasterUrl = document.getElementById('btnPasteMasterUrl');
  const btnPickLastAudioMaster = document.getElementById('btnPickLastAudioMaster');
  const worshipPresetsGrid = document.getElementById('worshipPresetsGrid');
  const chkAddChoir = document.getElementById('chkAddChoir');
  const btnRunMastering = document.getElementById('btnRunMastering');
  const masterResultCard = document.getElementById('masterResultCard');
  const masterFilename = document.getElementById('masterFilename');
  const masterAudioPlayer = document.getElementById('masterAudioPlayer');
  const btnOpenMasterFile = document.getElementById('btnOpenMasterFile');

  let selectedWorshipPresetId = 'cathedral_worship';
  let activeMasteredPath = null;

  if (btnPasteMasterUrl) {
    btnPasteMasterUrl.addEventListener('click', async () => {
      try {
        const text = await navigator.clipboard.readText();
        if (text && text.trim()) {
          masterAudioPathInput.value = text.trim();
        }
      } catch (e) {
        masterAudioPathInput.focus();
      }
    });
  }

  async function loadWorshipPresets() {
    if (worshipPresetsGrid.children.length > 0) return;
    try {
      const resp = await fetch('/api/audio/worship-presets');
      const presets = await resp.json();

      worshipPresetsGrid.innerHTML = '';
      Object.keys(presets).forEach((key, idx) => {
        const p = presets[key];
        const card = document.createElement('div');
        card.className = `preset-card ${idx === 0 ? 'selected' : ''}`;
        card.dataset.id = key;

        card.innerHTML = `
          <div class="preset-title">${p.name}</div>
          <div class="preset-desc">${p.description}</div>
        `;

        card.addEventListener('click', () => {
          document.querySelectorAll('.preset-card').forEach(c => c.classList.remove('selected'));
          card.classList.add('selected');
          selectedWorshipPresetId = key;
        });

        worshipPresetsGrid.appendChild(card);
      });
    } catch (e) {
      console.error("Failed to load presets:", e);
    }
  }

  btnPickLastAudioMaster.addEventListener('click', async () => {
    const lastAudio = await getLastAudioFile();
    if (lastAudio) {
      masterAudioPathInput.value = lastAudio;
    } else {
      alert("No audio found in library. Please download a song first!");
    }
  });

  btnRunMastering.addEventListener('click', async () => {
    const audioPath = masterAudioPathInput.value.trim();
    if (!audioPath) {
      alert("Please paste a YouTube/sound link or select an audio file first.");
      return;
    }

    const isWebUrl = audioPath.startsWith('http://') || audioPath.startsWith('https://');
    btnRunMastering.disabled = true;
    btnRunMastering.innerHTML = isWebUrl 
      ? `<span>Fetching YouTube Audio & Applying Cathedral Mastering...</span>`
      : `<span>Processing Cathedral Mastering & Harmonies...</span>`;
    masterResultCard.style.display = 'none';

    try {
      const resp = await fetch('/api/audio/master-worship', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          audio_path: audioPath,
          preset_id: selectedWorshipPresetId,
          add_choir: chkAddChoir.checked,
          target_lufs: -14.0
        })
      });

      const data = await resp.json();
      if (!resp.ok) throw new Error(data.detail || "Mastering failed");

      activeMasteredPath = data.filepath;
      masterFilename.textContent = data.filename;
      if (masterAudioPlayer && data.stream_url) {
        masterAudioPlayer.src = data.stream_url;
        masterAudioPlayer.load();
      }
      masterResultCard.style.display = 'block';
    } catch (e) {
      alert("Mastering error: " + e.message);
    } finally {
      btnRunMastering.disabled = false;
      btnRunMastering.innerHTML = `<span>Master Audio to YouTube Standard</span>`;
    }
  });

  btnOpenMasterFile.addEventListener('click', async () => {
    if (!activeMasteredPath) return;
    await fetch('/api/open-file', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ filepath: activeMasteredPath })
    });
  });

  // Match Trending YouTube Worship Style
  const worshipTrendQueryInput = document.getElementById('worshipTrendQueryInput');
  const btnMatchWorshipTrend = document.getElementById('btnMatchWorshipTrend');
  const worshipTrendStatus = document.getElementById('worshipTrendStatus');
  const masterVideoDescInput = document.getElementById('masterVideoDescInput');
  const masterVideoRatioSelect = document.getElementById('masterVideoRatioSelect');
  const btnMasterCreateVideo = document.getElementById('btnMasterCreateVideo');
  const masterVideoResultBox = document.getElementById('masterVideoResultBox');
  const masterVideoPlayer = document.getElementById('masterVideoPlayer');
  const masterVideoFilename = document.getElementById('masterVideoFilename');
  const btnOpenMasterVideoFile = document.getElementById('btnOpenMasterVideoFile');
  let activeMasterVideoPath = null;

  if (btnMatchWorshipTrend) {
    btnMatchWorshipTrend.addEventListener('click', async () => {
      const q = (worshipTrendQueryInput && worshipTrendQueryInput.value.trim()) || 'worship song';
      btnMatchWorshipTrend.disabled = true;
      btnMatchWorshipTrend.textContent = 'Scanning YT...';
      if (worshipTrendStatus) worshipTrendStatus.style.display = 'none';
      try {
        const resp = await fetch('/api/audio/match-trending-style', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ query: q, region: 'IN' })
        });
        const data = await resp.json();
        if (!resp.ok) throw new Error(data.detail || 'Trend match failed');

        selectedWorshipPresetId = data.preset_id;
        document.querySelectorAll('#worshipPresetsGrid .preset-card').forEach(c => {
          c.classList.toggle('selected', c.dataset.id === data.preset_id);
        });
        if (chkAddChoir) chkAddChoir.checked = Boolean(data.add_choir);
        if (masterVideoDescInput && data.suggested_video_prompt) {
          masterVideoDescInput.value = data.suggested_video_prompt;
        }
        if (worshipTrendStatus) {
          const topStr = (data.top_tracks || []).map(t => t.title).slice(0, 2).join(' | ');
          worshipTrendStatus.textContent = `✓ Matched "${data.preset_id}": ${data.summary}${topStr ? ' — Top: ' + topStr : ''}`;
          worshipTrendStatus.style.display = 'block';
        }
      } catch (e) {
        alert('Trend match error: ' + e.message);
      } finally {
        btnMatchWorshipTrend.disabled = false;
        btnMatchWorshipTrend.textContent = '🔥 Match YT Trend';
      }
    });
  }

  if (btnMasterCreateVideo) {
    btnMasterCreateVideo.addEventListener('click', async () => {
      if (!activeMasteredPath) {
        alert('Please master an audio track first!');
        return;
      }
      const desc = (masterVideoDescInput && masterVideoDescInput.value.trim()) || 'Peaceful golden hour worship sky over calm water, sacred light rays';
      const ratio = masterVideoRatioSelect ? masterVideoRatioSelect.value : '9:16';

      btnMasterCreateVideo.disabled = true;
      btnMasterCreateVideo.textContent = '1/2 Generating Free AI Scene...';
      if (masterVideoResultBox) masterVideoResultBox.style.display = 'none';

      try {
        const sceneResp = await fetch('/api/video/generate-scene', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ prompt: desc, aspect_ratio: ratio })
        });
        const sceneData = await sceneResp.json();
        if (!sceneResp.ok) throw new Error(sceneData.detail || 'Scene generation failed');

        btnMasterCreateVideo.textContent = '2/2 Rendering Free Video + Audio...';
        const vidResp = await fetch('/api/video/create', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            image_paths: [sceneData.image_path],
            audio_path: activeMasteredPath,
            aspect_ratio: ratio,
            channel: currentChannel()
          })
        });
        const vidData = await vidResp.json();
        if (!vidResp.ok) throw new Error(vidData.detail || 'Video render failed');

        activeMasterVideoPath = vidData.filepath;
        if (masterVideoFilename) masterVideoFilename.textContent = vidData.filename;
        if (masterVideoPlayer && vidData.stream_url) {
          masterVideoPlayer.src = vidData.stream_url;
          masterVideoPlayer.load();
        }
        if (masterVideoResultBox) masterVideoResultBox.style.display = 'block';

        // Generate YouTube/IG Titles, Description & Hashtags
        fetch('/api/metadata/generate', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ topic: desc, transcript: '', niche: 'worship', is_short: ratio === '9:16' })
        })
          .then(r => r.ok ? r.json() : null)
          .then(m => {
            if (m) fillMetadataCard(document.getElementById('masterVideoMetadataCard'), m);
          })
          .catch(() => {});
      } catch (e) {
        alert('Free video error: ' + e.message);
      } finally {
        btnMasterCreateVideo.disabled = false;
        btnMasterCreateVideo.textContent = '✨ Generate Free Video + Audio';
      }
    });
  }

  if (btnOpenMasterVideoFile) {
    btnOpenMasterVideoFile.addEventListener('click', async () => {
      if (!activeMasterVideoPath) return;
      await fetch('/api/open-file', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ filepath: activeMasterVideoPath })
      });
    });
  }

  // AI Voice Transfer & Audio Previews
  const voiceProfileGrid = document.getElementById('voiceProfileGrid');
  const pitchSlider = document.getElementById('pitchSlider');
  const pitchValDisplay = document.getElementById('pitchValDisplay');
  const aiLyricsInput = document.getElementById('aiLyricsInput');
  const btnGenerateAICover = document.getElementById('btnGenerateAICover');
  let selectedVoiceProfileId = 'american_pop';
  let activePreviewAudio = null;
  let activePreviewBtn = null;

  pitchSlider.addEventListener('input', () => {
    const val = parseInt(pitchSlider.value);
    pitchValDisplay.textContent = val === 0 ? '0 Semitones (Original)' : (val > 0 ? `+${val} (Higher / Female Shift)` : `${val} (Lower / Male Shift)`);
  });

  function stopCurrentPreview() {
    if (activePreviewAudio) {
      activePreviewAudio.pause();
      activePreviewAudio = null;
    }
    if (activePreviewBtn) {
      activePreviewBtn.classList.remove('playing');
      activePreviewBtn.innerHTML = `
        <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5">
          <polygon points="5 3 19 12 5 21 5 3"></polygon>
        </svg>
        <span>Preview Voice</span>
      `;
      activePreviewBtn = null;
    }
  }

  async function loadVoiceProfiles() {
    if (voiceProfileGrid.children.length > 0) return;
    try {
      const resp = await fetch('/api/ai/profiles');
      const profiles = await resp.json();

      voiceProfileGrid.innerHTML = '';
      profiles.forEach((p, idx) => {
        const card = document.createElement('div');
        card.className = `voice-card ${idx === 0 ? 'selected' : ''}`;
        card.dataset.profileId = p.id;

        card.innerHTML = `
          <div class="voice-card-main">
            <div class="voice-info">
              <span class="voice-title">${p.name}</span>
              <span class="voice-sub">${p.vibe} (${p.accent})</span>
            </div>
            <span class="voice-tag ${p.gender.includes('Choir') ? 'choir-tag' : ''}">${p.gender}</span>
          </div>
          <div class="voice-card-actions">
            <button class="btn-preview-voice" data-sample="${p.sample_url || ''}" data-id="${p.id}" title="Click to hear how this voice sounds">
              <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5">
                <polygon points="5 3 19 12 5 21 5 3"></polygon>
              </svg>
              <span>Preview Voice</span>
            </button>
            <span class="voice-phrase-hint">"${p.sample_phrase || ''}"</span>
          </div>
        `;

        // Card Selection
        card.addEventListener('click', (e) => {
          if (e.target.closest('.btn-preview-voice')) return; // handled separately
          document.querySelectorAll('.voice-card').forEach(c => c.classList.remove('selected'));
          card.classList.add('selected');
          selectedVoiceProfileId = p.id;
        });

        // Dedicated Voice Preview Button
        const previewBtn = card.querySelector('.btn-preview-voice');
        previewBtn.addEventListener('click', (e) => {
          e.stopPropagation();

          // Auto select this profile
          document.querySelectorAll('.voice-card').forEach(c => c.classList.remove('selected'));
          card.classList.add('selected');
          selectedVoiceProfileId = p.id;

          // If currently playing this same voice, toggle pause
          if (activePreviewBtn === previewBtn) {
            stopCurrentPreview();
            return;
          }

          // Stop any other playing preview
          stopCurrentPreview();

          const audioUrl = previewBtn.dataset.sample;
          if (audioUrl) {
            const audio = new Audio(audioUrl);
            activePreviewAudio = audio;
            activePreviewBtn = previewBtn;

            previewBtn.classList.add('playing');
            previewBtn.innerHTML = `
              <span class="sound-wave-icon">
                <span class="bar"></span><span class="bar"></span><span class="bar"></span>
              </span>
              <span>Playing... (Click to stop)</span>
            `;

            audio.play().catch(err => {
              console.warn("Audio play prevented:", err);
              stopCurrentPreview();
            });

            audio.onended = () => {
              stopCurrentPreview();
            };
          }
        });

        voiceProfileGrid.appendChild(card);
      });
    } catch (e) {
      console.error(e);
    }
  }

  const aiTransformResultCard = document.getElementById('aiTransformResultCard');
  const aiTransformAudioPlayer = document.getElementById('aiTransformAudioPlayer');
  const aiTransformMethodBadge = document.getElementById('aiTransformMethodBadge');
  const btnOpenAITransformFile = document.getElementById('btnOpenAITransformFile');
  let activeAITransformPath = null;

  if (btnOpenAITransformFile) {
    btnOpenAITransformFile.addEventListener('click', async () => {
      if (!activeAITransformPath) return;
      await fetch('/api/open-file', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ filepath: activeAITransformPath })
      });
    });
  }

  btnGenerateAICover.addEventListener('click', async () => {
    const audioPath = masterAudioPathInput.value.trim();
    if (!audioPath) {
      alert("Please select an audio file path in section 1 first.");
      return;
    }

    btnGenerateAICover.disabled = true;
    btnGenerateAICover.innerHTML = `<span>Separating Stems & Applying Clear Vocal Style...</span>`;
    if (aiTransformResultCard) aiTransformResultCard.style.display = 'none';

    try {
      const chkNewInst = document.getElementById('chkNewInstruments');
      const aiStyleInp = document.getElementById('aiMusicStyleInput');
      const resp = await fetch('/api/ai/transform', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          audio_path: audioPath,
          profile_id: selectedVoiceProfileId,
          pitch_shift: parseInt(pitchSlider.value),
          lyrics: aiLyricsInput.value,
          new_instruments: chkNewInst ? chkNewInst.checked : true,
          music_style: aiStyleInp ? aiStyleInp.value.trim() : '',
          channel: currentChannel()
        })
      });

      const res = await resp.json();
      if (!resp.ok) throw new Error(res.detail || "Transformation failed");

      activeAITransformPath = res.filepath;
      if (aiTransformMethodBadge) {
        aiTransformMethodBadge.textContent = `${res.filename} (${res.stem_method || '320k MP3'})` + (res.notice ? ` - ${res.notice}` : '');
        aiTransformMethodBadge.style.color = res.notice ? '#f59e0b' : '';
      }
      if (aiTransformAudioPlayer && res.stream_url) {
        aiTransformAudioPlayer.src = res.stream_url;
        aiTransformAudioPlayer.load();
      }
      if (aiTransformResultCard) aiTransformResultCard.style.display = 'block';
    } catch (e) {
      alert("Notice: " + e.message);
    } finally {
      btnGenerateAICover.disabled = false;
      btnGenerateAICover.innerHTML = `<span>Apply Voice & Accent Transformation</span>`;
    }
  });

  // --- TAB 3: AI VIDEO STUDIO ---
  const ratioBtns = document.querySelectorAll('.ratio-btn');
  const scenePromptInput = document.getElementById('scenePromptInput');
  const btnGenerateSceneImg = document.getElementById('btnGenerateSceneImg');
  const customImgPathInput = document.getElementById('customImgPathInput');
  const btnAddCustomImg = document.getElementById('btnAddCustomImg');
  const storyboardTray = document.getElementById('storyboardTray');
  const emptyTrayMsg = document.getElementById('emptyTrayMsg');
  const sceneCountTag = document.getElementById('sceneCountTag');
  
  const videoAudioPathInput = document.getElementById('videoAudioPathInput');
  const btnPickLastAudioVideo = document.getElementById('btnPickLastAudioVideo');
  const durBtns = document.querySelectorAll('.dur-btn');
  const btnAssembleVideo = document.getElementById('btnAssembleVideo');
  const videoResultCard = document.getElementById('videoResultCard');
  const renderedVideoFilename = document.getElementById('renderedVideoFilename');
  const btnOpenRenderedVideo = document.getElementById('btnOpenRenderedVideo');

  let currentAspectRatio = '9:16';
  let currentDurationMode = 'full';
  let storyboardImages = []; // List of image paths
  let activeRenderedVideoPath = null;

  ratioBtns.forEach(btn => {
    btn.addEventListener('click', () => {
      ratioBtns.forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      currentAspectRatio = btn.dataset.ratio;
      updateStoryboardCardRatios();
    });
  });

  durBtns.forEach(btn => {
    btn.addEventListener('click', () => {
      durBtns.forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      currentDurationMode = btn.dataset.dur;
    });
  });

  function updateStoryboardCardRatios() {
    document.querySelectorAll('.storyboard-card').forEach(card => {
      if (currentAspectRatio === '16:9') {
        card.classList.add('ratio-16x9');
      } else {
        card.classList.remove('ratio-16x9');
      }
    });
  }

  const aiVideoPromptInput = document.getElementById('aiVideoPromptInput');
  const aiVideoSceneCount = document.getElementById('aiVideoSceneCount');
  const aiVideoVoiceLang = document.getElementById('aiVideoVoiceLang');
  const chkAiVideoCaptions = document.getElementById('chkAiVideoCaptions');
  const btnGeneratePromptVideo = document.getElementById('btnGeneratePromptVideo');

  if (btnGeneratePromptVideo) {
    btnGeneratePromptVideo.addEventListener('click', async () => {
      const prompt = (aiVideoPromptInput && aiVideoPromptInput.value.trim()) || '';
      if (!prompt) {
        alert("Please describe the video you want to generate!");
        return;
      }

      btnGeneratePromptVideo.disabled = true;
      btnGeneratePromptVideo.textContent = "⏳ Generating AI Scenes, Voiceover & Video...";
      videoResultCard.style.display = 'none';

      try {
        const resp = await fetch('/api/video/prompt-to-video', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            prompt,
            aspect_ratio: currentAspectRatio,
            scene_count: aiVideoSceneCount ? parseInt(aiVideoSceneCount.value, 10) : 4,
            voice_lang: aiVideoVoiceLang ? aiVideoVoiceLang.value : 'en',
            burn_subtitles: chkAiVideoCaptions ? chkAiVideoCaptions.checked : true,
            audio_path: (videoAudioPathInput && videoAudioPathInput.value.trim()) || null,
            channel: currentChannel()
          })
        });

        const data = await resp.json();
        if (!resp.ok) throw new Error(data.detail || "AI video generation failed");

        activeRenderedVideoPath = data.filepath;
        renderedVideoFilename.textContent = data.filename;
        const renderedVideoPlayer = document.getElementById('renderedVideoPlayer');
        if (renderedVideoPlayer && data.stream_url) {
          renderedVideoPlayer.src = data.stream_url;
          renderedVideoPlayer.load();
        }
        videoResultCard.style.display = 'block';
        videoResultCard.scrollIntoView({ behavior: 'smooth', block: 'nearest' });

        fetch('/api/metadata/generate', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            topic: prompt.slice(0, 80),
            transcript: (data.narration || []).join(' '),
            niche: 'general',
            is_short: currentAspectRatio === '9:16'
          })
        })
          .then(r => r.ok ? r.json() : null)
          .then(m => {
            if (m) fillMetadataCard(document.getElementById('worshipMetadataCard'), m);
          })
          .catch(() => {});
      } catch (e) {
        alert("AI Video error: " + e.message);
      } finally {
        btnGeneratePromptVideo.disabled = false;
        btnGeneratePromptVideo.textContent = "🚀 Generate Complete AI Video from Prompt";
      }
    });
  }

  // Pro Talking-Head & B-Roll Editor (Assets Kit)
  const proEditVideoInput = document.getElementById('proEditVideoInput');
  const proEditAudioInput = document.getElementById('proEditAudioInput');
  const btnBrowseProVideo = document.getElementById('btnBrowseProVideo');
  const btnBrowseProAudio = document.getElementById('btnBrowseProAudio');
  const proEditBgSelect = document.getElementById('proEditBgSelect');
  const proEditPipSide = document.getElementById('proEditPipSide');
  const chkProCutSilences = document.getElementById('chkProCutSilences');
  const chkProAddSfx = document.getElementById('chkProAddSfx');
  const btnRunProEdit = document.getElementById('btnRunProEdit');
  const proEditStatus = document.getElementById('proEditStatus');

  if (btnBrowseProVideo && proEditVideoInput) {
    btnBrowseProVideo.addEventListener('click', () => window.browse('video', proEditVideoInput));
  }
  if (btnBrowseProAudio && proEditAudioInput) {
    btnBrowseProAudio.addEventListener('click', () => window.browse('audio', proEditAudioInput));
  }
  if (proEditBgSelect) {
    fetch('/api/assets/library')
      .then(r => r.ok ? r.json() : null)
      .then(lib => {
        if (!lib) return;
        (lib.b_rolls || []).forEach(b => {
          const opt = document.createElement('option');
          opt.value = b.path;
          opt.textContent = `B-Roll: ${b.name}`;
          proEditBgSelect.appendChild(opt);
        });
        (lib.styles_16x9 || []).slice(0, 20).forEach(s => {
          const opt = document.createElement('option');
          opt.value = s.path;
          opt.textContent = `Style 16:9: ${s.name}`;
          proEditBgSelect.appendChild(opt);
        });
      })
      .catch(() => {});
  }
  if (btnRunProEdit) {
    btnRunProEdit.addEventListener('click', async () => {
      const vp = (proEditVideoInput && proEditVideoInput.value.trim()) || '';
      if (!vp) {
        alert('Please select or paste a source camera video path.');
        return;
      }
      btnRunProEdit.disabled = true;
      btnRunProEdit.textContent = 'Processing Pro Edit...';
      if (proEditStatus) proEditStatus.textContent = 'Submitting job...';
      try {
        const resp = await fetch('/api/video/pro-edit', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            video_path: vp,
            external_audio_path: (proEditAudioInput && proEditAudioInput.value.trim()) || '',
            cut_silences: chkProCutSilences ? chkProCutSilences.checked : true,
            pip_bg_path: proEditBgSelect ? proEditBgSelect.value : '',
            pip_side: proEditPipSide ? proEditPipSide.value : 'LR',
            add_sfx: chkProAddSfx ? chkProAddSfx.checked : true,
            background: true,
            channel: currentChannel()
          })
        });
        const { job_id } = await resp.json();
        if (!resp.ok || !job_id) throw new Error('Failed to start Pro Edit job');
        for (;;) {
          const jr = await fetch('/api/jobs/' + job_id);
          const j = await jr.json();
          if (proEditStatus) proEditStatus.textContent = j.message || `${Math.round(j.progress || 0)}%`;
          if (j.status === 'done') {
            const res = j.result;
            activeRenderedVideoPath = res.filepath;
            renderedVideoFilename.textContent = res.filename;
            const renderedVideoPlayer = document.getElementById('renderedVideoPlayer');
            if (renderedVideoPlayer && res.stream_url) {
              renderedVideoPlayer.src = res.stream_url;
              renderedVideoPlayer.load();
            }
            videoResultCard.style.display = 'block';
            if (proEditStatus) proEditStatus.textContent = `✓ Done: ${res.filename} (${res.silences_removed || 0} silences trimmed)`;
            break;
          }
          if (j.status === 'error' || j.status === 'cancelled') {
            throw new Error(j.error || j.status);
          }
          await new Promise(r => setTimeout(r, 800));
        }
      } catch (e) {
        if (proEditStatus) proEditStatus.textContent = 'Error: ' + e.message;
        alert('Pro Edit error: ' + e.message);
      } finally {
        btnRunProEdit.disabled = false;
        btnRunProEdit.textContent = '✨ Render Pro Edit (-14 LUFS)';
      }
    });
  }

  btnGenerateSceneImg.addEventListener('click', async () => {
    const prompt = scenePromptInput.value.trim();
    if (!prompt) {
      alert("Please enter a scene description (e.g. 'Jesus walking on water sunset golden light')");
      return;
    }

    btnGenerateSceneImg.disabled = true;
    btnGenerateSceneImg.innerHTML = `<span>Generating (FLUX Cloud)...</span>`;

    try {
      const resp = await fetch('/api/video/generate-scene', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          prompt: prompt,
          aspect_ratio: currentAspectRatio
        })
      });

      const data = await resp.json();
      if (!resp.ok) throw new Error(data.detail || "Scene generation failed");

      addImageToStoryboard(data.image_path);
      scenePromptInput.value = '';
    } catch (e) {
      alert("Scene generation notice: " + e.message);
    } finally {
      btnGenerateSceneImg.disabled = false;
      btnGenerateSceneImg.innerHTML = `<span>Generate Scene</span>`;
    }
  });

  btnAddCustomImg.addEventListener('click', () => {
    const path = customImgPathInput.value.trim();
    if (!path) return;
    addImageToStoryboard(path);
    customImgPathInput.value = '';
  });

  function addImageToStoryboard(imgPath) {
    storyboardImages.push(imgPath);
    renderStoryboard();
  }

  function renderStoryboard() {
    if (storyboardImages.length === 0) {
      emptyTrayMsg.style.display = 'block';
      sceneCountTag.textContent = '0 SCENES';
      return;
    }

    emptyTrayMsg.style.display = 'none';
    sceneCountTag.textContent = `${storyboardImages.length} SCENE${storyboardImages.length > 1 ? 'S' : ''}`;
    
    // Clear and redraw
    storyboardTray.querySelectorAll('.storyboard-card').forEach(c => c.remove());

    storyboardImages.forEach((img, idx) => {
      const card = document.createElement('div');
      card.className = `storyboard-card ${currentAspectRatio === '16:9' ? 'ratio-16x9' : ''}`;

      const imgSrc = (img.startsWith('http') || img.startsWith('/api/')) ? img : `/api/stream-file?path=${encodeURIComponent(img)}`;
      card.innerHTML = `
        <img src="${imgSrc}" alt="scene ${idx+1}">
        <button class="btn-remove-scene" data-idx="${idx}" title="Remove scene">&times;</button>
      `;

      card.querySelector('.btn-remove-scene').addEventListener('click', (e) => {
        const removeIdx = parseInt(e.target.dataset.idx);
        storyboardImages.splice(removeIdx, 1);
        renderStoryboard();
      });

      storyboardTray.appendChild(card);
    });
  }

  const btnPasteVideoAudioUrl = document.getElementById('btnPasteVideoAudioUrl');
  if (btnPasteVideoAudioUrl) {
    btnPasteVideoAudioUrl.addEventListener('click', async () => {
      try {
        const text = await navigator.clipboard.readText();
        if (text && text.trim()) {
          videoAudioPathInput.value = text.trim();
        }
      } catch (e) {
        videoAudioPathInput.focus();
      }
    });
  }

  // Audio Trimming & Video Cutting Utilities
  function parseTimeToSeconds(timeStr) {
    if (!timeStr || !timeStr.trim()) return null;
    const str = timeStr.trim();
    if (str.includes(':')) {
      const parts = str.split(':').map(Number);
      if (parts.length === 2) return parts[0] * 60 + parts[1];
      if (parts.length === 3) return parts[0] * 3600 + parts[1] * 60 + parts[2];
    }
    const val = parseFloat(str);
    return isNaN(val) ? null : val;
  }

  function formatSecondsToTime(sec) {
    const s = Math.max(0, Math.floor(sec || 0));
    const mins = Math.floor(s / 60);
    const secs = s % 60;
    return `${String(mins).padStart(2, '0')}:${String(secs).padStart(2, '0')}`;
  }

  const videoAudioPlayer = document.getElementById('videoAudioPlayer');
  const videoAudioCutStart = document.getElementById('videoAudioCutStart');
  const videoAudioCutEnd = document.getElementById('videoAudioCutEnd');
  const audioCurrentPlayTime = document.getElementById('audioCurrentPlayTime');
  const btnSetVideoAudioStartCurrent = document.getElementById('btnSetVideoAudioStartCurrent');
  const btnPreviewVideoAudioCut = document.getElementById('btnPreviewVideoAudioCut');

  function syncVideoAudioTrackPlayer(path) {
    if (!path || !videoAudioPlayer) return;
    if (!path.startsWith('http://') && !path.startsWith('https://')) {
      videoAudioPlayer.src = `/api/stream-file?path=${encodeURIComponent(path)}`;
      videoAudioPlayer.style.display = 'block';
      videoAudioPlayer.load();
    }
  }

  if (videoAudioPlayer) {
    videoAudioPlayer.addEventListener('timeupdate', () => {
      if (audioCurrentPlayTime) {
        audioCurrentPlayTime.textContent = formatSecondsToTime(videoAudioPlayer.currentTime);
      }
    });
  }

  if (btnSetVideoAudioStartCurrent && videoAudioPlayer) {
    btnSetVideoAudioStartCurrent.addEventListener('click', () => {
      if (videoAudioCutStart) {
        videoAudioCutStart.value = formatSecondsToTime(videoAudioPlayer.currentTime);
      }
    });
  }

  if (btnPreviewVideoAudioCut && videoAudioPlayer) {
    btnPreviewVideoAudioCut.addEventListener('click', () => {
      const start = parseTimeToSeconds(videoAudioCutStart ? videoAudioCutStart.value : '0') || 0;
      const end = parseTimeToSeconds(videoAudioCutEnd ? videoAudioCutEnd.value : null);
      
      videoAudioPlayer.currentTime = start;
      videoAudioPlayer.play();

      const stopTime = end || (start + 30);
      const checkStop = () => {
        if (videoAudioPlayer.currentTime >= stopTime) {
          videoAudioPlayer.pause();
          videoAudioPlayer.removeEventListener('timeupdate', checkStop);
        }
      };
      videoAudioPlayer.addEventListener('timeupdate', checkStop);
    });
  }

  btnPickLastAudioVideo.addEventListener('click', async () => {
    const lastAudio = await getLastAudioFile();
    if (lastAudio) {
      videoAudioPathInput.value = lastAudio;
      syncVideoAudioTrackPlayer(lastAudio);
    } else {
      alert("No audio found. Download or master a track first!");
    }
  });

  videoAudioPathInput.addEventListener('change', () => {
    syncVideoAudioTrackPlayer(videoAudioPathInput.value.trim());
  });

  btnAssembleVideo.addEventListener('click', async () => {
    if (storyboardImages.length === 0) {
      alert("Please add at least 1 image/scene to your storyboard.");
      return;
    }

    const audioPath = videoAudioPathInput.value.trim();
    if (!audioPath) {
      alert("Please select or paste your song audio path.");
      return;
    }

    let maxDur = null;
    if (currentDurationMode === '30') maxDur = 30.0;
    else if (currentDurationMode === '60') maxDur = 60.0;

    const startSec = parseTimeToSeconds(videoAudioCutStart ? videoAudioCutStart.value : '0') || 0;
    const endSec = parseTimeToSeconds(videoAudioCutEnd ? videoAudioCutEnd.value : null);

    btnAssembleVideo.disabled = true;
    btnAssembleVideo.innerHTML = `<span>Rendering Motion Video & Audio Sync...</span>`;
    videoResultCard.style.display = 'none';

    try {
      const resp = await fetch('/api/video/create', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          image_paths: storyboardImages,
          audio_path: audioPath,
          aspect_ratio: currentAspectRatio,
          max_duration: maxDur,
          audio_start_time: startSec,
          audio_end_time: endSec,
          channel: currentChannel()
        })
      });

      const data = await resp.json();
      if (!resp.ok) throw new Error(data.detail || "Video assembly failed");

      activeRenderedVideoPath = data.filepath;
      renderedVideoFilename.textContent = data.filename;
      
      const renderedVideoPlayer = document.getElementById('renderedVideoPlayer');
      if (renderedVideoPlayer && data.stream_url) {
        renderedVideoPlayer.src = data.stream_url;
        renderedVideoPlayer.load();
      }
      videoResultCard.style.display = 'block';

      // Titles & Hashtags card
      const worshipTopic = scenePromptInput.value.trim() || data.filename.replace(/\.mp4$/i, '');
      fetch('/api/metadata/generate', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          topic: worshipTopic,
          transcript: '',
          niche: 'worship',
          is_short: (currentAspectRatio === '9:16')
        })
      })
      .then(r => r.ok ? r.json() : null)
      .then(m => {
        if (m) {
          const card = document.getElementById('worshipMetadataCard');
          fillMetadataCard(card, m);
        }
      })
      .catch(err => console.warn("Metadata generate error:", err));
    } catch (e) {
      alert("Video render error: " + e.message);
    } finally {
      btnAssembleVideo.disabled = false;
      btnAssembleVideo.innerHTML = `
        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5">
          <polygon points="5 3 19 12 5 21 5 3"></polygon>
        </svg>
        <span>Render Music Video</span>
      `;
    }
  });

  // Video Trimmer / Cutter in Result Card
  const btnTrimWorshipVideo = document.getElementById('btnTrimWorshipVideo');
  const trimWorshipVidStart = document.getElementById('trimWorshipVidStart');
  const trimWorshipVidEnd = document.getElementById('trimWorshipVidEnd');
  const trimWorshipVidStatus = document.getElementById('trimWorshipVidStatus');

  const btnSuggestChorus = document.getElementById('btnSuggestChorus');
  if (btnSuggestChorus) {
    btnSuggestChorus.addEventListener('click', async () => {
      const audioPath = videoAudioPathInput.value.trim();
      if (!audioPath) {
        alert("Please paste or select a song/audio track first!");
        return;
      }
      btnSuggestChorus.disabled = true;
      btnSuggestChorus.textContent = "Analyzing audio energy...";
      try {
        const resp = await fetch(`/api/audio/suggest-sections?path=${encodeURIComponent(audioPath)}&length=30`);
        const data = await resp.json();
        if (data.sections && data.sections.length > 0) {
          const top = data.sections[0];
          const fmt = s => {
            const m = Math.floor(s / 60);
            const sec = Math.floor(s % 60);
            return `${String(m).padStart(2, '0')}:${String(sec).padStart(2, '0')}`;
          };
          if (videoAudioCutStart) videoAudioCutStart.value = fmt(top.start);
          if (videoAudioCutEnd) videoAudioCutEnd.value = fmt(top.end);
        } else {
          alert("Could not detect distinct chorus sections (track may be too short).");
        }
      } catch (e) {
        alert("Suggest chorus error: " + e.message);
      } finally {
        btnSuggestChorus.disabled = false;
        btnSuggestChorus.textContent = "🔥 Suggest Best 30s";
      }
    });
  }

  if (btnTrimWorshipVideo) {
    btnTrimWorshipVideo.addEventListener('click', async () => {
      if (!activeRenderedVideoPath) return;
      const start = parseTimeToSeconds(trimWorshipVidStart ? trimWorshipVidStart.value : '0') || 0;
      const end = parseTimeToSeconds(trimWorshipVidEnd ? trimWorshipVidEnd.value : null);
      if (!end || end <= start) {
        alert("Please enter a valid End Time (e.g. 00:30) greater than Start Time.");
        return;
      }

      btnTrimWorshipVideo.disabled = true;
      btnTrimWorshipVideo.textContent = "Cutting Video...";
      trimWorshipVidStatus.style.display = 'none';

      try {
        const resp = await fetch('/api/media/trim', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            filepath: activeRenderedVideoPath,
            start_time: start,
            end_time: end
          })
        });

        const data = await resp.json();
        if (!resp.ok) throw new Error(data.detail || "Trimming failed");

        activeRenderedVideoPath = data.filepath;
        renderedVideoFilename.textContent = data.filename;
        const renderedVideoPlayer = document.getElementById('renderedVideoPlayer');
        if (renderedVideoPlayer && data.stream_url) {
          renderedVideoPlayer.src = data.stream_url;
          renderedVideoPlayer.load();
        }
        trimWorshipVidStatus.textContent = `✓ Cut saved to library: ${data.filename}`;
        trimWorshipVidStatus.style.display = 'block';
      } catch (e) {
        alert("Video trimming error: " + e.message);
      } finally {
        btnTrimWorshipVideo.disabled = false;
        btnTrimWorshipVideo.textContent = "✂️ Cut & Save Video";
      }
    });
  }

  btnOpenRenderedVideo.addEventListener('click', async () => {
    if (!activeRenderedVideoPath) return;
    await fetch('/api/open-file', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ filepath: activeRenderedVideoPath })
    });
  });

  // --- TAB 4: LIBRARY & STORAGE ---
  const historyList = document.getElementById('historyList');
  const btnRefreshHistory = document.getElementById('btnRefreshHistory');
  const statDownloadsMb = document.getElementById('statDownloadsMb');
  const statTempMb = document.getElementById('statTempMb');

  if (btnRefreshHistory) btnRefreshHistory.addEventListener('click', () => {
    loadHistory();
    loadStorageStats();
  });

  async function loadStorageStats() {
    try {
      const resp = await fetch('/api/system/storage');
      const stats = await resp.json();
      if (statDownloadsMb) statDownloadsMb.textContent = `${stats.downloads_mb} MB`;
      if (statTempMb) statTempMb.textContent = `${stats.temp_mb} MB`;
    } catch (e) {
      console.error("Storage stat load err:", e);
    }
  }

  async function loadHistory() {
    try {
      const resp = await fetch('/api/history');
      const items = await resp.json();

      if (!items || items.length === 0) {
        historyList.innerHTML = `<div style="text-align: center; padding: 40px; color: var(--text-muted);">No media in library yet.</div>`;
        return;
      }

      historyList.innerHTML = '';
      items.forEach(item => {
        const row = document.createElement('div');
        row.className = 'history-item';

        const sizeMb = item.filesize ? `${(item.filesize / (1024 * 1024)).toFixed(1)} MB` : 'Completed';
        const dateStr = item.timestamp ? new Date(item.timestamp * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : '';

        row.innerHTML = `
          <div class="history-left">
            <img class="history-thumb" src="${escapeHtml(item.thumbnail || 'https://images.unsplash.com/photo-1618005182384-a83a8bd57fbe?w=100')}" alt="thumb">
            <div class="history-meta">
              <div class="history-title">${escapeHtml(item.title || item.filename)}</div>
              <div class="history-sub">
                <span>${escapeHtml(item.author || 'Creator')}</span>
                <span>•</span>
                <span>${sizeMb}</span>
                <span>•</span>
                <span>${dateStr}</span>
              </div>
            </div>
          </div>
          <div class="history-actions">
            <button class="btn-secondary btn-open-hist" data-path="${encodeURIComponent(item.filepath)}">Open in Explorer</button>
          </div>
        `;

        row.querySelector('.btn-open-hist').addEventListener('click', async (e) => {
          const path = decodeURIComponent(e.target.dataset.path);
          await fetch('/api/open-file', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ filepath: path })
          });
        });

        historyList.appendChild(row);
      });
    } catch (e) {
      console.error("Failed to load history:", e);
    }
  }

  // =========================================================================
  // TAB 4: KIDS & TODDLER RHYMES / POEMS VIDEO STUDIO
  // =========================================================================
  const kidsStylesGrid = document.getElementById('kidsStylesGrid');
  const kidsRatioBtns = document.querySelectorAll('.kids-ratio-btn');
  const kidsScenePromptInput = document.getElementById('kidsScenePromptInput');
  const btnGenerateKidsSceneImg = document.getElementById('btnGenerateKidsSceneImg');
  const kidsCustomImgPathInput = document.getElementById('kidsCustomImgPathInput');
  const btnAddKidsCustomImg = document.getElementById('btnAddKidsCustomImg');
  const kidsStoryboardTray = document.getElementById('kidsStoryboardTray');
  const emptyKidsTrayMsg = document.getElementById('emptyKidsTrayMsg');
  const kidsSceneCountTag = document.getElementById('kidsSceneCountTag');
  const btnClearKidsStoryboard = document.getElementById('btnClearKidsStoryboard');
  
  const kidsLyricsInput = document.getElementById('kidsLyricsInput');
  const chkBurnSubtitles = document.getElementById('chkBurnSubtitles');
  const subStyleGroup = document.getElementById('subStyleGroup');
  const kidsSubStyleSelect = document.getElementById('kidsSubStyleSelect');
  
  const kidsAudioPathInput = document.getElementById('kidsAudioPathInput');
  const btnPasteKidsAudioUrl = document.getElementById('btnPasteKidsAudioUrl');
  const btnPickLastAudioKids = document.getElementById('btnPickLastAudioKids');
  const btnGenerateKidsVoiceover = document.getElementById('btnGenerateKidsVoiceover');
  const voiceoverStatus = document.getElementById('voiceoverStatus');
  
  const kidsMotionSelect = document.getElementById('kidsMotionSelect');
  const kidsDurBtns = document.querySelectorAll('.kids-dur-btn');
  const btnAssembleKidsVideo = document.getElementById('btnAssembleKidsVideo');
  const kidsVideoResultCard = document.getElementById('kidsVideoResultCard');
  const renderedKidsVideoFilename = document.getElementById('renderedKidsVideoFilename');
  const kidsVideoPlayer = document.getElementById('kidsVideoPlayer');
  const btnOpenRenderedKidsVideo = document.getElementById('btnOpenRenderedKidsVideo');

  let currentKidsAspectRatio = '16:9';
  let selectedKidsStyleId = '3d_pixar';
  let kidsStoryboardImages = [];
  let currentKidsDurationMode = 'full';
  let activeRenderedKidsVideoPath = null;

  async function loadKidsStyles() {
    if (kidsStylesGrid && kidsStylesGrid.children.length > 0) return;
    try {
      const resp = await fetch('/api/kids/styles');
      const styles = await resp.json();

      kidsStylesGrid.innerHTML = '';
      Object.keys(styles).forEach((key, idx) => {
        const s = styles[key];
        const card = document.createElement('div');
        card.className = `preset-card ${idx === 0 ? 'selected' : ''}`;
        card.dataset.id = key;
        card.innerHTML = `
          <div class="preset-title">${s.name}</div>
          <div class="preset-desc">${s.description}</div>
        `;
        card.addEventListener('click', () => {
          document.querySelectorAll('#kidsStylesGrid .preset-card').forEach(c => c.classList.remove('selected'));
          card.classList.add('selected');
          selectedKidsStyleId = key;
        });
        kidsStylesGrid.appendChild(card);
      });
    } catch (e) {
      console.error("Failed to load kids styles:", e);
    }
  }

  kidsRatioBtns.forEach(btn => {
    btn.addEventListener('click', () => {
      kidsRatioBtns.forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      currentKidsAspectRatio = btn.dataset.ratio;
    });
  });

  kidsDurBtns.forEach(btn => {
    btn.addEventListener('click', () => {
      kidsDurBtns.forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      currentKidsDurationMode = btn.dataset.dur;
    });
  });

  if (chkBurnSubtitles) {
    chkBurnSubtitles.addEventListener('change', () => {
      if (subStyleGroup) {
        subStyleGroup.style.display = chkBurnSubtitles.checked ? 'block' : 'none';
      }
    });
  }

  function renderKidsStoryboard() {
    kidsStoryboardTray.innerHTML = '';
    if (kidsStoryboardImages.length === 0) {
      kidsStoryboardTray.appendChild(emptyKidsTrayMsg);
      kidsSceneCountTag.textContent = '0 SCENES';
      return;
    }

    kidsSceneCountTag.textContent = `${kidsStoryboardImages.length} SCENE${kidsStoryboardImages.length > 1 ? 'S' : ''}`;

    kidsStoryboardImages.forEach((imgSrc, idx) => {
      const item = document.createElement('div');
      item.className = 'story-item';
      item.style.position = 'relative';
      item.style.borderRadius = '6px';
      item.style.overflow = 'hidden';
      item.style.border = '1px solid var(--border-subtle)';

      item.innerHTML = `
        <img src="${imgSrc.startsWith('http') || imgSrc.startsWith('/api/') ? imgSrc : `/api/stream-file?path=${encodeURIComponent(imgSrc)}`}" 
             alt="scene ${idx+1}" 
             style="width: 100%; height: 80px; object-fit: cover; display: block;">
        <div style="position: absolute; top: 4px; left: 4px; background: rgba(0,0,0,0.7); font-size: 10px; padding: 2px 5px; border-radius: 3px; font-weight: bold;">
          #${idx+1}
        </div>
        <button class="btn-del-kids-scene" data-idx="${idx}" style="position: absolute; top: 4px; right: 4px; background: rgba(255,42,77,0.85); color: #fff; border: none; border-radius: 3px; width: 18px; height: 18px; cursor: pointer; display: flex; align-items: center; justify-content: center; font-size: 10px;">✕</button>
      `;

      item.querySelector('.btn-del-kids-scene').addEventListener('click', (e) => {
        const delIdx = parseInt(e.target.dataset.idx);
        kidsStoryboardImages.splice(delIdx, 1);
        renderKidsStoryboard();
      });

      kidsStoryboardTray.appendChild(item);
    });
  }

  if (btnClearKidsStoryboard) {
    btnClearKidsStoryboard.addEventListener('click', () => {
      kidsStoryboardImages = [];
      renderKidsStoryboard();
    });
  }

  if (btnGenerateKidsSceneImg) {
    btnGenerateKidsSceneImg.addEventListener('click', async () => {
      const prompt = kidsScenePromptInput.value.trim();
      if (!prompt) {
        alert("Please enter a scene prompt (e.g. 'Cute baby bear with little star...').");
        return;
      }

      btnGenerateKidsSceneImg.disabled = true;
      btnGenerateKidsSceneImg.textContent = "Generating...";

      try {
        const charDesc = document.getElementById('kidsCharacterInput') ? document.getElementById('kidsCharacterInput').value.trim() : '';
        const resp = await fetch('/api/kids/generate-scene', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            prompt: prompt,
            style_id: selectedKidsStyleId,
            aspect_ratio: currentKidsAspectRatio,
            character: charDesc
          })
        });

        const data = await resp.json();
        if (!resp.ok) throw new Error(data.detail || "Image generation failed");

        kidsStoryboardImages.push(data.filepath);
        renderKidsStoryboard();
        kidsScenePromptInput.value = '';
      } catch (e) {
        alert("Scene generation error: " + e.message);
      } finally {
        btnGenerateKidsSceneImg.disabled = false;
        btnGenerateKidsSceneImg.textContent = "Generate Scene";
      }
    });
  }

  if (btnAddKidsCustomImg) {
    btnAddKidsCustomImg.addEventListener('click', () => {
      const val = kidsCustomImgPathInput.value.trim();
      if (!val) {
        alert("Please paste an image URL or local file path.");
        return;
      }
      kidsStoryboardImages.push(val);
      renderKidsStoryboard();
      kidsCustomImgPathInput.value = '';
    });
  }

  if (btnPasteKidsAudioUrl) {
    btnPasteKidsAudioUrl.addEventListener('click', async () => {
      try {
        const text = await navigator.clipboard.readText();
        if (text && text.trim()) {
          kidsAudioPathInput.value = text.trim();
        }
      } catch (e) {
        kidsAudioPathInput.focus();
      }
    });
  }

  if (btnPickLastAudioKids) {
    btnPickLastAudioKids.addEventListener('click', async () => {
      const lastAudio = await getLastAudioFile();
      if (lastAudio) {
        kidsAudioPathInput.value = lastAudio;
      } else {
        alert("No audio found. Download or master a track first!");
      }
    });
  }

  if (btnGenerateKidsVoiceover) {
    btnGenerateKidsVoiceover.addEventListener('click', async () => {
      const lyrics = kidsLyricsInput.value.trim();
      if (!lyrics) {
        alert("Please paste your poem or nursery rhyme lines in the Lyrics box above first!");
        return;
      }

      btnGenerateKidsVoiceover.disabled = true;
      btnGenerateKidsVoiceover.innerHTML = `<span>Synthesizing Cheerful Storyteller Voice...</span>`;
      voiceoverStatus.style.display = 'none';

      try {
        const voiceLang = document.getElementById('kidsVoiceLang') ? document.getElementById('kidsVoiceLang').value : 'en';
        const resp = await fetch('/api/kids/generate-voiceover', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ lyrics, lang: voiceLang })
        });

        const data = await resp.json();
        if (!resp.ok) throw new Error(data.detail || "Voiceover generation failed");

        kidsAudioPathInput.value = data.filepath;
        voiceoverStatus.textContent = `✓ Generated AI Storyteller Voice: ${data.filename}`;
        voiceoverStatus.style.display = 'block';
      } catch (e) {
        alert("Voiceover error: " + e.message);
      } finally {
        btnGenerateKidsVoiceover.disabled = false;
        btnGenerateKidsVoiceover.innerHTML = `
          <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 1a3 3 0 0 0-3 3v8a3 3 0 0 0 6 0V4a3 3 0 0 0-3-3z"></path><path d="M19 10v2a7 7 0 0 1-14 0v-2"></path><line x1="12" y1="19" x2="12" y2="23"></line><line x1="8" y1="23" x2="16" y2="23"></line></svg>
          <span>🎙️ Generate Cheerful AI Storyteller Voice from Poem Lyrics</span>
        `;
      }
    });
  }

  if (btnAssembleKidsVideo) {
    btnAssembleKidsVideo.addEventListener('click', async () => {
      if (kidsStoryboardImages.length === 0) {
        alert("Please add at least 1 image/scene to your kids storyboard.");
        return;
      }

      const audioPath = kidsAudioPathInput.value.trim();
      if (!audioPath) {
        alert("Please paste a song/nursery rhyme link, file path, or generate AI voiceover above.");
        return;
      }

      let maxDur = null;
      if (currentKidsDurationMode === '30') maxDur = 30.0;
      else if (currentKidsDurationMode === '60') maxDur = 60.0;

      btnAssembleKidsVideo.disabled = true;
      btnAssembleKidsVideo.innerHTML = `<span>Rendering Motion Video & Sing-Along Lyrics...</span>`;
      kidsVideoResultCard.style.display = 'none';

      try {
        const resp = await fetch('/api/kids/create-video', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            image_paths: kidsStoryboardImages,
            audio_path: audioPath,
            lyrics: kidsLyricsInput.value.trim() || null,
            aspect_ratio: currentKidsAspectRatio,
            max_duration: maxDur,
            motion_type: kidsMotionSelect.value,
            subtitle_style: kidsSubStyleSelect.value,
            burn_subtitles: chkBurnSubtitles.checked,
            channel: currentChannel()
          })
        });

        const data = await resp.json();
        if (!resp.ok) throw new Error(data.detail || "Kids video rendering failed");

        activeRenderedKidsVideoPath = data.filepath;
        renderedKidsVideoFilename.textContent = data.filename;
        if (kidsVideoPlayer && data.stream_url) {
          kidsVideoPlayer.src = data.stream_url;
          kidsVideoPlayer.load();
        }
        kidsVideoResultCard.style.display = 'block';

        // Titles & Hashtags card
        const kidsTopic = kidsLyricsInput.value.trim() || kidsScenePromptInput.value.trim() || data.filename.replace(/\.mp4$/i, '');
        fetch('/api/metadata/generate', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            topic: kidsTopic.split('\n')[0].slice(0, 60),
            transcript: kidsLyricsInput.value.trim(),
            niche: 'kids',
            is_short: (currentKidsAspectRatio === '9:16')
          })
        })
        .then(r => r.ok ? r.json() : null)
        .then(m => {
          if (m) {
            const card = document.getElementById('kidsMetadataCard');
            fillMetadataCard(card, m);
          }
        })
        .catch(err => console.warn("Metadata generate error:", err));
      } catch (e) {
        alert("Video render error: " + e.message);
      } finally {
        btnAssembleKidsVideo.disabled = false;
        btnAssembleKidsVideo.innerHTML = `
          <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5">
            <polygon points="5 3 19 12 5 21 5 3"></polygon>
          </svg>
          <span>Render Production Kids Rhyme Video</span>
        `;
      }
    });
  }

  if (btnOpenRenderedKidsVideo) {
    btnOpenRenderedKidsVideo.addEventListener('click', async () => {
      if (!activeRenderedKidsVideoPath) return;
      await fetch('/api/open-file', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ filepath: activeRenderedKidsVideoPath })
      });
    });
  }

  // (the old clipper UI was replaced by static/js/clipper_pro.js)

  function escapeHtml(str) {
    if (str === null || str === undefined) return '';
    return String(str).replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/'/g, '&#39;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  }

  async function copyTextToClipboard(text, btn) {
    if (!text) return;
    try {
      await navigator.clipboard.writeText(text);
      const originalText = btn.textContent;
      btn.textContent = "✓ Copied";
      setTimeout(() => {
        btn.textContent = originalText;
      }, 1500);
    } catch (err) {
      console.warn("Clipboard copy failed:", err);
    }
  }

  function fillMetadataCard(cardElement, metaData) {
    if (!cardElement || !metaData) return;
    const titlesContainer = cardElement.querySelector('.meta-titles-container');
    const descBox = cardElement.querySelector('.meta-desc-box');
    const tagsBox = cardElement.querySelector('.meta-tags-box');
    const copyDescBtn = cardElement.querySelector('.meta-copy-desc-btn');
    const copyTagsBtn = cardElement.querySelector('.meta-copy-tags-btn');
    const sourceBadge = cardElement.querySelector('.meta-source-badge');

    if (sourceBadge) {
      if (metaData.source && metaData.source.startsWith('gemini')) {
        sourceBadge.textContent = '✨ GEMINI AI';
        sourceBadge.style.color = '#38bdf8';
      } else if (metaData.source === 'claude') {
        sourceBadge.textContent = '✨ CLAUDE AI';
        sourceBadge.style.color = '#38bdf8';
      } else {
        sourceBadge.textContent = '⚡ OFFLINE GENERATOR';
        sourceBadge.style.color = 'var(--text-muted)';
      }
    }

    if (titlesContainer) {
      titlesContainer.replaceChildren(); // Safe clear
      const titles = (metaData.youtube && metaData.youtube.titles) || [];
      titles.slice(0, 3).forEach(titleText => {
        const row = document.createElement('div');
        row.style.cssText = 'display: flex; gap: 6px; align-items: center;';

        const input = document.createElement('input');
        input.type = 'text';
        input.readOnly = true;
        input.value = titleText;
        input.style.cssText = 'flex: 1; padding: 6px 10px; background: var(--bg-input); border: 1px solid var(--border-subtle); border-radius: 4px; color: var(--text-primary); font-size: 12px;';

        const copyBtn = document.createElement('button');
        copyBtn.className = 'btn-secondary';
        copyBtn.textContent = 'Copy';
        copyBtn.style.cssText = 'padding: 6px 10px; font-size: 11px;';
        copyBtn.addEventListener('click', () => copyTextToClipboard(titleText, copyBtn));

        row.appendChild(input);
        row.appendChild(copyBtn);
        titlesContainer.appendChild(row);
      });
    }

    const ytDesc = (metaData.youtube && metaData.youtube.description) || '';
    if (descBox) {
      descBox.value = ytDesc;
    }
    if (copyDescBtn) {
      copyDescBtn.onclick = () => copyTextToClipboard(ytDesc, copyDescBtn);
    }

    const allTags = [
      ...((metaData.instagram && metaData.instagram.hashtags) || []),
      ...((metaData.youtube && metaData.youtube.hashtags) || [])
    ];
    const uniqueTags = Array.from(new Set(allTags)).join(' ');
    if (tagsBox) {
      tagsBox.value = uniqueTags;
    }
    if (copyTagsBtn) {
      copyTagsBtn.onclick = () => copyTextToClipboard(uniqueTags, copyTagsBtn);
    }

    cardElement.style.display = 'block';
  }

  function createMetadataCardElement(metaData) {
    const card = document.createElement('div');
    card.className = 'metadata-card';
    card.style.cssText = 'margin-top: 14px; background: var(--bg-surface); border: 1px solid var(--border-subtle); border-radius: 8px; padding: 14px;';

    const header = document.createElement('div');
    header.style.cssText = 'display: flex; justify-content: space-between; align-items: center; margin-bottom: 12px;';
    const titleH4 = document.createElement('h4');
    titleH4.style.cssText = 'font-size: 13px; font-weight: 700; color: var(--text-primary); display: flex; align-items: center; gap: 6px;';
    titleH4.textContent = '🏷️ Titles & Hashtags';
    const tagSpan = document.createElement('span');
    tagSpan.style.cssText = 'font-size: 10px; color: var(--text-muted); font-family: var(--font-mono);';
    tagSpan.textContent = 'OPTIMIZED FOR YT & IG';
    header.appendChild(titleH4);
    header.appendChild(tagSpan);
    card.appendChild(header);

    // Titles
    const titlesGroup = document.createElement('div');
    titlesGroup.style.marginBottom = '10px';
    const titlesLabel = document.createElement('label');
    titlesLabel.style.cssText = 'font-size: 11px; font-weight: 600; color: var(--text-secondary); display: block; margin-bottom: 4px;';
    titlesLabel.textContent = 'Title Options';
    titlesGroup.appendChild(titlesLabel);

    const titlesContainer = document.createElement('div');
    titlesContainer.className = 'meta-titles-container';
    titlesContainer.style.cssText = 'display: flex; flex-direction: column; gap: 6px;';
    titlesGroup.appendChild(titlesContainer);
    card.appendChild(titlesGroup);

    // Description
    const descGroup = document.createElement('div');
    descGroup.style.marginBottom = '10px';
    const descHeader = document.createElement('div');
    descHeader.style.cssText = 'display: flex; justify-content: space-between; align-items: center; margin-bottom: 4px;';
    const descLabel = document.createElement('label');
    descLabel.style.cssText = 'font-size: 11px; font-weight: 600; color: var(--text-secondary);';
    descLabel.textContent = 'YouTube Description';
    const copyDescBtn = document.createElement('button');
    copyDescBtn.className = 'btn-secondary meta-copy-desc-btn';
    copyDescBtn.style.cssText = 'padding: 3px 8px; font-size: 10px;';
    copyDescBtn.textContent = 'Copy Description';
    descHeader.appendChild(descLabel);
    descHeader.appendChild(copyDescBtn);
    descGroup.appendChild(descHeader);

    const descBox = document.createElement('textarea');
    descBox.className = 'meta-desc-box';
    descBox.readOnly = true;
    descBox.rows = 3;
    descBox.style.cssText = 'width: 100%; padding: 6px 10px; background: var(--bg-input); border: 1px solid var(--border-subtle); border-radius: 4px; color: var(--text-secondary); font-size: 11px; font-family: inherit; resize: vertical;';
    descGroup.appendChild(descBox);
    card.appendChild(descGroup);

    // Hashtags
    const tagsGroup = document.createElement('div');
    const tagsHeader = document.createElement('div');
    tagsHeader.style.cssText = 'display: flex; justify-content: space-between; align-items: center; margin-bottom: 4px;';
    const tagsLabel = document.createElement('label');
    tagsLabel.style.cssText = 'font-size: 11px; font-weight: 600; color: var(--text-secondary);';
    tagsLabel.textContent = 'Hashtags (Instagram & YouTube)';
    const copyTagsBtn = document.createElement('button');
    copyTagsBtn.className = 'btn-secondary meta-copy-tags-btn';
    copyTagsBtn.style.cssText = 'padding: 3px 8px; font-size: 10px;';
    copyTagsBtn.textContent = 'Copy Hashtags';
    tagsHeader.appendChild(tagsLabel);
    tagsHeader.appendChild(copyTagsBtn);
    tagsGroup.appendChild(tagsHeader);

    const tagsBox = document.createElement('textarea');
    tagsBox.className = 'meta-tags-box';
    tagsBox.readOnly = true;
    tagsBox.rows = 2;
    tagsBox.style.cssText = 'width: 100%; padding: 6px 10px; background: var(--bg-input); border: 1px solid var(--border-subtle); border-radius: 4px; color: var(--accent-emerald); font-size: 11px; font-family: var(--font-mono); resize: none;';
    tagsGroup.appendChild(tagsBox);
    card.appendChild(tagsGroup);

    fillMetadataCard(card, metaData);
    return card;
  }

  // --- TAB: TREND RADAR LOGIC ---
  const radarSearchInput = document.getElementById('radarSearchInput');
  const btnSearchRadar = document.getElementById('btnSearchRadar');
  const radarSuggestDropdown = document.getElementById('radarSuggestDropdown');
  const radarRegionSelect = document.getElementById('radarRegionSelect');
  const radarHoursSelect = document.getElementById('radarHoursSelect');
  const radarShortsOnly = document.getElementById('radarShortsOnly');
  const radarApiKeyInput = document.getElementById('radarApiKeyInput');
  const btnSaveRadarApiKey = document.getElementById('btnSaveRadarApiKey');
  const geminiKeyInput = document.getElementById('geminiKeyInput');
  const pexelsKeyInput = document.getElementById('pexelsKeyInput');
  const pixabayKeyInput = document.getElementById('pixabayKeyInput');
  const logoPathInput = document.getElementById('logoPathInput');
  const logoPositionSelect = document.getElementById('logoPositionSelect');
  const logoOpacityInput = document.getElementById('logoOpacityInput');
  const geminiModelSelect = document.getElementById('geminiModelSelect');
  const anthropicKeyInput = document.getElementById('anthropicKeyInput');
  const igLimitInput = document.getElementById('igLimitInput');
  const btnSaveAiSettings = document.getElementById('btnSaveAiSettings');
  const radarLoading = document.getElementById('radarLoading');
  const radarError = document.getElementById('radarError');
  const radarErrorMessage = document.getElementById('radarErrorMessage');
  const radarResultsHeader = document.getElementById('radarResultsHeader');
  const radarResultsCountBadge = document.getElementById('radarResultsCountBadge');
  const radarResultsContainer = document.getElementById('radarResultsContainer');

  async function loadRadarApiKey() {
    try {
      const resp = await fetch('/api/settings');
      if (resp.ok) {
        const s = await resp.json();
        if (radarApiKeyInput) {
          if (s.youtube_api_key_set) {
            radarApiKeyInput.placeholder = "Saved ✓ (enter new to update)";
            radarApiKeyInput.value = "";
          }
        }
        if (geminiKeyInput) {
          if (s.gemini_api_key_set) {
            geminiKeyInput.placeholder = "Saved ✓ (enter new to update)";
            geminiKeyInput.value = "";
          }
        }
        if (logoPathInput) { logoPathInput.value = s.logo_path || ''; }
        if (logoPositionSelect && s.logo_position) { logoPositionSelect.value = s.logo_position; }
        if (logoOpacityInput && s.logo_opacity) { logoOpacityInput.value = s.logo_opacity; }
        if (pexelsKeyInput && s.pexels_api_key_set) {
          pexelsKeyInput.placeholder = "Saved ✓ (enter new to update)";
          pexelsKeyInput.value = "";
        }
        if (pixabayKeyInput && s.pixabay_api_key_set) {
          pixabayKeyInput.placeholder = "Saved ✓ (enter new to update)";
          pixabayKeyInput.value = "";
        }
        if (geminiModelSelect && s.gemini_model) {
          geminiModelSelect.value = s.gemini_model;
        }
        if (anthropicKeyInput) {
          if (s.anthropic_api_key_set) {
            anthropicKeyInput.placeholder = "Saved ✓ (enter new to update)";
            anthropicKeyInput.value = "";
          }
        }
        if (igLimitInput && s.ig_hashtag_limit) {
          igLimitInput.value = s.ig_hashtag_limit;
        }
      }
    } catch (e) {
      console.warn("Load settings error:", e);
    }
  }

  if (btnSaveRadarApiKey && radarApiKeyInput) {
    btnSaveRadarApiKey.addEventListener('click', async () => {
      const key = radarApiKeyInput.value.trim();
      if (!key) {
        alert("Please enter a YouTube API key before saving.");
        return;
      }
      try {
        const resp = await fetch('/api/settings', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ youtube_api_key: key })
        });
        if (resp.ok) {
          radarApiKeyInput.placeholder = "Saved ✓ (enter new to update)";
          radarApiKeyInput.value = "";
          alert("YouTube API Key saved successfully!");
        } else {
          const err = await resp.json().catch(() => ({}));
          alert("Failed to save API key: " + (err.detail || "Unknown error"));
        }
      } catch (e) {
        alert("Error saving API key: " + e.message);
      }
    });
  }

  if (btnSaveAiSettings) {
    btnSaveAiSettings.addEventListener('click', async () => {
      const payload = {};
      if (igLimitInput) {
        payload.ig_hashtag_limit = Math.max(1, Math.min(30, parseInt(igLimitInput.value, 10) || 5));
      }
      if (geminiKeyInput && geminiKeyInput.value.trim()) {
        payload.gemini_api_key = geminiKeyInput.value.trim();
      }
      if (logoPathInput) { payload.logo_path = logoPathInput.value.trim().replace(/^"|"$/g, ''); }
      if (logoPositionSelect) { payload.logo_position = logoPositionSelect.value; }
      if (logoOpacityInput && logoOpacityInput.value) { payload.logo_opacity = parseInt(logoOpacityInput.value, 10); }
      if (pexelsKeyInput && pexelsKeyInput.value.trim()) {
        payload.pexels_api_key = pexelsKeyInput.value.trim();
      }
      if (pixabayKeyInput && pixabayKeyInput.value.trim()) {
        payload.pixabay_api_key = pixabayKeyInput.value.trim();
      }
      if (geminiModelSelect) {
        payload.gemini_model = geminiModelSelect.value;
      }
      if (anthropicKeyInput && anthropicKeyInput.value.trim()) {
        payload.anthropic_api_key = anthropicKeyInput.value.trim();
      }
      try {
        const resp = await fetch('/api/settings', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload)
        });
        if (resp.ok) {
          if (geminiKeyInput && geminiKeyInput.value.trim()) {
            geminiKeyInput.placeholder = "Saved ✓ (enter new to update)";
            geminiKeyInput.value = "";
          }
          if (anthropicKeyInput && anthropicKeyInput.value.trim()) {
            anthropicKeyInput.placeholder = "Saved ✓ (enter new to update)";
            anthropicKeyInput.value = "";
          }
          alert("AI & Metadata Settings saved successfully!");
        } else {
          const err = await resp.json().catch(() => ({}));
          alert("Failed to save AI settings: " + (err.detail || "Unknown error"));
        }
      } catch (e) {
        alert("Error saving AI settings: " + e.message);
      }
    });
  }

  // Autocomplete Suggestions with Debounce
  let suggestTimeout = null;
  if (radarSearchInput && radarSuggestDropdown) {
    radarSearchInput.addEventListener('input', () => {
      clearTimeout(suggestTimeout);
      const q = radarSearchInput.value.trim();
      if (!q || q.length < 2) {
        radarSuggestDropdown.style.display = 'none';
        radarSuggestDropdown.replaceChildren();
        return;
      }

      suggestTimeout = setTimeout(async () => {
        try {
          const resp = await fetch(`/api/trends/suggest?q=${encodeURIComponent(q)}`);
          if (resp.ok) {
            const suggestions = await resp.json();
            if (suggestions && suggestions.length) {
              radarSuggestDropdown.replaceChildren();
              suggestions.forEach(itemText => {
                const opt = document.createElement('div');
                opt.style.cssText = 'padding: 8px 14px; font-size: 13px; color: var(--text-primary); cursor: pointer; border-bottom: 1px solid var(--border-subtle);';
                opt.textContent = itemText;
                opt.addEventListener('mouseenter', () => { opt.style.background = 'var(--bg-card-hover)'; });
                opt.addEventListener('mouseleave', () => { opt.style.background = 'transparent'; });
                opt.addEventListener('click', () => {
                  radarSearchInput.value = itemText;
                  radarSuggestDropdown.style.display = 'none';
                  triggerRadarSearch();
                });
                radarSuggestDropdown.appendChild(opt);
              });
              radarSuggestDropdown.style.display = 'block';
            } else {
              radarSuggestDropdown.style.display = 'none';
            }
          }
        } catch (e) {
          radarSuggestDropdown.style.display = 'none';
        }
      }, 250);
    });

    document.addEventListener('click', (e) => {
      if (!radarSearchInput.contains(e.target) && !radarSuggestDropdown.contains(e.target)) {
        radarSuggestDropdown.style.display = 'none';
      }
    });
  }

  function formatNumber(num) {
    if (!num || isNaN(num)) return '0';
    if (num >= 1000000) return (num / 1000000).toFixed(1) + 'M';
    if (num >= 1000) return (num / 1000).toFixed(1) + 'K';
    return String(Math.round(num));
  }

  function createSignalPill(text, color) {
    const pill = document.createElement('span');
    pill.style.cssText = `font-size: 11px; font-weight: 600; font-family: var(--font-mono); color: ${color}; background: rgba(255,255,255,0.05); padding: 3px 8px; border-radius: 4px; border: 1px solid rgba(255,255,255,0.08);`;
    pill.textContent = text;
    return pill;
  }

  function renderRadarResults(items) {
    if (!radarResultsContainer) return;
    radarResultsContainer.replaceChildren();

    if (!items || items.length === 0) {
      if (radarResultsHeader) radarResultsHeader.style.display = 'none';
      const emptyMsg = document.createElement('div');
      emptyMsg.style.cssText = 'padding: 36px; text-align: center; color: var(--text-secondary); font-size: 13px; background: var(--bg-surface); border: 1px solid var(--border-subtle); border-radius: 8px;';
      emptyMsg.textContent = 'No breakout outliers found for this query and time window. Try broader terms or a 7-day window.';
      radarResultsContainer.appendChild(emptyMsg);
      return;
    }

    if (radarResultsHeader) radarResultsHeader.style.display = 'flex';
    if (radarResultsCountBadge) radarResultsCountBadge.textContent = `${items.length} Outliers Detected`;

    items.forEach((item, idx) => {
      const card = document.createElement('div');
      card.className = 'radar-result-card';
      card.style.cssText = 'background: var(--bg-surface); border: 1px solid var(--border-subtle); border-radius: 12px; padding: 16px; display: flex; gap: 16px; align-items: flex-start; transition: all 0.2s ease;';

      // Thumbnail column
      const thumbWrap = document.createElement('div');
      thumbWrap.style.cssText = 'position: relative; width: 170px; min-width: 170px; aspect-ratio: 16/9; border-radius: 8px; overflow: hidden; background: #000; flex-shrink: 0;';
      const img = document.createElement('img');
      img.src = item.thumbnail || 'https://images.unsplash.com/photo-1618005182384-a83a8bd57fbe?w=300';
      img.alt = 'Thumbnail';
      img.style.cssText = 'width: 100%; height: 100%; object-fit: cover;';
      thumbWrap.appendChild(img);

      const durBadge = document.createElement('span');
      durBadge.style.cssText = 'position: absolute; bottom: 6px; right: 6px; background: rgba(0,0,0,0.85); color: #fff; font-size: 10px; font-family: var(--font-mono); padding: 2px 5px; border-radius: 4px;';
      durBadge.textContent = formatSecondsToTime(item.duration_s || 0);
      thumbWrap.appendChild(durBadge);
      card.appendChild(thumbWrap);

      // Content column
      const infoCol = document.createElement('div');
      infoCol.style.cssText = 'flex: 1; display: flex; flex-direction: column; gap: 8px; min-width: 0;';

      // Top row: Score + Age
      const topRow = document.createElement('div');
      topRow.style.cssText = 'display: flex; justify-content: space-between; align-items: center; gap: 10px;';

      const scorePill = document.createElement('div');
      scorePill.className = 'virality-score-pill ' + (item.trend_score >= 80 ? 'badge-viral' : (item.trend_score >= 60 ? 'badge-high' : 'badge-strong'));
      scorePill.style.cssText = 'padding: 4px 10px; font-size: 11px; font-weight: 700; border-radius: 6px; display: inline-flex; align-items: center; gap: 6px;';
      scorePill.textContent = `${item.trend_score}/100 🚀 OUTLIER #${idx + 1}`;
      topRow.appendChild(scorePill);

      const metaSpan = document.createElement('span');
      metaSpan.style.cssText = 'font-size: 11px; color: var(--text-muted); font-family: var(--font-mono);';
      metaSpan.textContent = `${item.age_hours}h ago`;
      topRow.appendChild(metaSpan);
      infoCol.appendChild(topRow);

      // Title
      const titleEl = document.createElement('h3');
      titleEl.style.cssText = 'font-size: 13px; font-weight: 700; color: var(--text-primary); line-height: 1.4; margin: 0;';
      titleEl.textContent = item.title || 'Untitled Video';
      infoCol.appendChild(titleEl);

      // Channel line
      const channelLine = document.createElement('div');
      channelLine.style.cssText = 'font-size: 11px; color: var(--text-secondary); display: flex; gap: 6px; align-items: center;';
      const channelName = document.createElement('span');
      channelName.style.fontWeight = '600';
      channelName.style.color = 'var(--text-primary)';
      channelName.textContent = item.channel;
      const subsCount = document.createElement('span');
      subsCount.style.color = 'var(--text-muted)';
      subsCount.textContent = `(${formatNumber(item.subs)} subs)`;
      channelLine.appendChild(channelName);
      channelLine.appendChild(subsCount);
      infoCol.appendChild(channelLine);

      // Signals row: Views/hr | Outlier | Engagement
      const signalsRow = document.createElement('div');
      signalsRow.style.cssText = 'display: flex; gap: 8px; flex-wrap: wrap; margin-top: 2px;';

      const vphBadge = createSignalPill(`⚡ ${formatNumber(item.vph)}/hr`, '#f59e0b');
      const outlierBadge = createSignalPill(`📈 ${item.outlier}x subs`, item.outlier >= 5 ? '#ff2a4d' : '#38bdf8');
      const engageBadge = createSignalPill(`💬 ${(item.engage * 100).toFixed(1)}% react`, '#10b981');
      signalsRow.appendChild(vphBadge);
      signalsRow.appendChild(outlierBadge);
      signalsRow.appendChild(engageBadge);
      infoCol.appendChild(signalsRow);

      // "Why" reasons list
      if (item.why && item.why.length) {
        const whyBox = document.createElement('div');
        whyBox.style.cssText = 'background: rgba(245, 158, 11, 0.06); border-left: 2px solid var(--accent-amber); padding: 5px 8px; border-radius: 4px; display: flex; flex-direction: column; gap: 2px;';
        item.why.forEach(reason => {
          const rItem = document.createElement('span');
          rItem.style.cssText = 'font-size: 11px; color: #fbbf24;';
          rItem.textContent = `• ${reason}`;
          whyBox.appendChild(rItem);
        });
        infoCol.appendChild(whyBox);
      }

      // Tags list
      if (item.tags && item.tags.length) {
        const tagsRow = document.createElement('div');
        tagsRow.style.cssText = 'display: flex; flex-wrap: wrap; gap: 4px;';
        item.tags.slice(0, 6).forEach(tag => {
          const tPill = document.createElement('span');
          tPill.className = 'hashtag-pill';
          tPill.style.fontSize = '10px';
          tPill.textContent = `#${tag.replace(/\s+/g, '')}`;
          tagsRow.appendChild(tPill);
        });
        infoCol.appendChild(tagsRow);
      }

      // Actions
      const actionRow = document.createElement('div');
      actionRow.style.cssText = 'display: flex; gap: 8px; margin-top: 4px;';

      const watchBtn = document.createElement('a');
      watchBtn.href = item.url;
      watchBtn.target = '_blank';
      watchBtn.rel = 'noopener noreferrer';
      watchBtn.className = 'btn-secondary';
      watchBtn.style.cssText = 'padding: 5px 10px; font-size: 11px; text-decoration: none; display: inline-flex; align-items: center; gap: 4px;';
      watchBtn.textContent = '▶ YouTube';

      const useBtn = document.createElement('button');
      useBtn.className = 'btn-primary';
      useBtn.style.cssText = 'padding: 5px 10px; font-size: 11px; display: inline-flex; align-items: center; gap: 4px;';
      useBtn.textContent = '💡 Use Topic';
      useBtn.addEventListener('click', () => {
        const cleanTopic = item.title.replace(/[|\-–:].*$/, '').trim();
        navigator.clipboard.writeText(cleanTopic);
        useBtn.textContent = '✓ Copied!';
        setTimeout(() => { useBtn.textContent = '💡 Use Topic'; }, 1500);

        // Pre-fill scene prompt inputs if user navigates to video studios
        const scenePromptInput = document.getElementById('scenePromptInput');
        if (scenePromptInput) scenePromptInput.value = cleanTopic;
        const kidsLyricsInput = document.getElementById('kidsLyricsInput');
        if (kidsLyricsInput && !kidsLyricsInput.value) kidsLyricsInput.value = cleanTopic;

        alert(`Copied topic: "${cleanTopic}"\n\nIt is now in your clipboard and pre-filled in your Video Studio prompt!`);
      });

      actionRow.appendChild(watchBtn);
      actionRow.appendChild(useBtn);
      infoCol.appendChild(actionRow);

      card.appendChild(infoCol);
      radarResultsContainer.appendChild(card);
    });
  }

  async function triggerRadarSearch() {
    const q = (radarSearchInput ? radarSearchInput.value : '').trim();
    if (!q) {
      alert("Please enter a topic or keyword to scan (e.g. 'krishna bhajan', 'worship songs', 'nursery rhymes').");
      return;
    }

    if (radarSuggestDropdown) radarSuggestDropdown.style.display = 'none';
    if (radarError) radarError.style.display = 'none';
    if (radarLoading) radarLoading.style.display = 'flex';
    if (btnSearchRadar) btnSearchRadar.disabled = true;

    const region = radarRegionSelect ? radarRegionSelect.value : 'IN';
    const hours = radarHoursSelect ? radarHoursSelect.value : '72';
    const shortsOnly = radarShortsOnly ? radarShortsOnly.checked : true;

    try {
      const resp = await fetch(`/api/trends/search?q=${encodeURIComponent(q)}&region=${encodeURIComponent(region)}&hours=${hours}&shorts_only=${shortsOnly}`);
      const data = await resp.json();
      if (!resp.ok) {
        throw new Error(data.detail || "Radar scan failed");
      }
      renderRadarResults(data);
    } catch (e) {
      if (radarError && radarErrorMessage) {
        radarErrorMessage.textContent = e.message;
        radarError.style.display = 'flex';
      } else {
        alert("Radar error: " + e.message);
      }
      if (radarResultsContainer) radarResultsContainer.replaceChildren();
      if (radarResultsHeader) radarResultsHeader.style.display = 'none';
    } finally {
      if (radarLoading) radarLoading.style.display = 'none';
      if (btnSearchRadar) btnSearchRadar.disabled = false;
    }
  }

  if (btnSearchRadar) {
    btnSearchRadar.addEventListener('click', triggerRadarSearch);
  }
  if (radarSearchInput) {
    radarSearchInput.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') {
        triggerRadarSearch();
      }
    });
  }

  async function getLastAudioFile() {
    try {
      const resp = await fetch('/api/history');
      const items = await resp.json();
      const match = items.find(i => i.filepath && (i.filepath.endsWith('.mp3') || i.filepath.endsWith('.wav') || i.filepath.endsWith('.m4a')));
      return match ? match.filepath : null;
    } catch (e) {
      return null;
    }
  }

  // --- CHANNELS & PROFILES ---
  const channelSelect = document.getElementById('channelSelect');

  function currentChannel() {
    return channelSelect ? (channelSelect.value || 'clips') : 'clips';
  }

  async function loadChannels() {
    if (!channelSelect) return;
    try {
      const resp = await fetch('/api/channels');
      if (!resp.ok) return;
      const channels = await resp.json();
      channelSelect.replaceChildren();
      channels.forEach(ch => {
        const opt = document.createElement('option');
        opt.value = ch.id;
        opt.textContent = `Channel: ${ch.name || ch.id}`;
        channelSelect.appendChild(opt);
      });
      const saved = localStorage.getItem('reelcraft_channel');
      if (saved && channels.some(c => c.id === saved)) {
        channelSelect.value = saved;
      }
    } catch (e) {
      console.warn("Failed to load channels:", e);
    }
  }

  if (channelSelect) {
    channelSelect.addEventListener('change', () => {
      localStorage.setItem('reelcraft_channel', channelSelect.value);
    });
    loadChannels();
  }

  // --- NATIVE FILE BROWSE HELPER ---
  window.browse = async function(kind, inputEl) {
    if (window.pywebview && window.pywebview.api && window.pywebview.api.pick_file) {
      try {
        const p = await window.pywebview.api.pick_file(kind);
        if (p && inputEl) inputEl.value = p;
        return;
      } catch (e) {
        console.warn("pywebview pick_file error:", e);
      }
    }
    // Fallback for browser mode: invoke server-side native OS file dialog
    try {
      const resp = await fetch(`/api/system/pick-file?kind=${encodeURIComponent(kind)}`);
      if (resp.ok) {
        const data = await resp.json();
        if (data.path && inputEl) {
          inputEl.value = data.path;
          return;
        }
      }
    } catch (e) {
      console.warn("Server file dialog failed:", e);
    }
    const p = prompt('Paste the full file path:');
    if (p && inputEl) inputEl.value = p.replace(/^"|"$/g, '');
  };

  // --- SYSTEM DIAGNOSTICS MODAL ---
  const modalDiagnostics = document.getElementById('modalDiagnostics');
  const btnSystemStatus = document.getElementById('btnSystemStatus');
  const btnCloseDiagnostics = document.getElementById('btnCloseDiagnostics');
  const btnOkDiagnostics = document.getElementById('btnOkDiagnostics');
  const btnCopyDiagnostics = document.getElementById('btnCopyDiagnostics');
  const diagnosticsList = document.getElementById('diagnosticsList');

  let latestHealthData = null;

  async function checkSystemHealth(autoOpenIfBroken = false) {
    try {
      const resp = await fetch('/api/health');
      if (!resp.ok) return;
      latestHealthData = await resp.json();
      if (autoOpenIfBroken && latestHealthData.ffmpeg === false) {
        openDiagnosticsModal();
      }
    } catch (e) {
      console.warn("Health check error:", e);
    }
  }

  function renderDiagnosticsItem(name, ok, fixText, detail = '') {
    const row = document.createElement('div');
    row.style.cssText = 'display: flex; flex-direction: column; gap: 3px; padding: 8px 10px; background: var(--bg-canvas); border-radius: 6px; font-size: 11px;';
    
    const top = document.createElement('div');
    top.style.cssText = 'display: flex; justify-content: space-between; align-items: center;';
    
    const label = document.createElement('span');
    label.style.fontWeight = '600';
    label.style.color = 'var(--text-primary)';
    label.textContent = name;
    
    const badge = document.createElement('span');
    badge.style.fontWeight = '700';
    badge.style.padding = '2px 6px';
    badge.style.borderRadius = '4px';
    badge.style.fontSize = '10px';
    
    if (ok) {
      badge.textContent = detail ? `✓ ${detail}` : '✓ OK';
      badge.style.background = 'rgba(34, 197, 94, 0.15)';
      badge.style.color = '#22c55e';
    } else {
      badge.textContent = detail ? `✗ ${detail}` : '✗ MISSING';
      badge.style.background = 'rgba(239, 68, 68, 0.15)';
      badge.style.color = '#ef4444';
    }
    top.appendChild(label);
    top.appendChild(badge);
    row.appendChild(top);

    if (!ok && fixText) {
      const fix = document.createElement('span');
      fix.style.color = 'var(--text-muted)';
      fix.style.fontSize = '10px';
      fix.textContent = fixText;
      row.appendChild(fix);
    }
    return row;
  }

  async function openDiagnosticsModal() {
    if (!modalDiagnostics) return;
    modalDiagnostics.style.display = 'flex';
    if (!diagnosticsList) return;
    diagnosticsList.replaceChildren();

    const loading = document.createElement('div');
    loading.textContent = 'Checking system...';
    loading.style.color = 'var(--text-muted)';
    loading.style.fontSize = '11px';
    diagnosticsList.appendChild(loading);

    try {
      const resp = await fetch('/api/health');
      latestHealthData = await resp.json();
      diagnosticsList.replaceChildren();

      // FFmpeg
      diagnosticsList.appendChild(renderDiagnosticsItem(
        'FFmpeg Engine',
        latestHealthData.ffmpeg,
        'Install: winget install Gyan.FFmpeg, then restart.',
        latestHealthData.ffmpeg ? 'Installed' : 'Missing'
      ));

      // Disk space
      const free = latestHealthData.disk_free_gb || 0;
      diagnosticsList.appendChild(renderDiagnosticsItem(
        'Disk Free Space',
        free >= 3.0,
        free < 3.0 ? 'Low disk space.' : '',
        `${free} GB`
      ));

      // Faster-Whisper
      diagnosticsList.appendChild(renderDiagnosticsItem(
        'Faster-Whisper (Captions)',
        latestHealthData.faster_whisper,
        'Auto-subtitles off (type captions instead). pip install faster-whisper',
        latestHealthData.faster_whisper ? 'Installed' : 'Optional'
      ));

      // OpenCV
      diagnosticsList.appendChild(renderDiagnosticsItem(
        'OpenCV (Face Tracking & Thumbnails)',
        latestHealthData.opencv,
        'Face tracking disabled (centre crop used). pip install opencv-python-headless',
        latestHealthData.opencv ? 'Installed' : 'Optional'
      ));

      // yt-dlp
      diagnosticsList.appendChild(renderDiagnosticsItem(
        'yt-dlp Downloader',
        Boolean(latestHealthData.yt_dlp),
        '',
        latestHealthData.yt_dlp || 'Available'
      ));

      // API Keys
      const keys = latestHealthData.keys || {};
      diagnosticsList.appendChild(renderDiagnosticsItem(
        'YouTube API Key',
        Boolean(keys.youtube),
        'Set in Settings > Trend Radar for channel searches.',
        keys.youtube ? 'Configured' : 'Not set'
      ));

      diagnosticsList.appendChild(renderDiagnosticsItem(
        'Gemini AI Key',
        Boolean(keys.gemini),
        'Set in Settings > AI for titles, hooks, & reel cards.',
        keys.gemini ? (latestHealthData.ai_model || 'Configured') : 'Not set'
      ));

      diagnosticsList.appendChild(renderDiagnosticsItem(
        'Anthropic Claude Key',
        Boolean(keys.anthropic),
        'Optional: set in Settings > AI for Claude titles & captions.',
        keys.anthropic ? 'Configured' : 'Offline Mode'
      ));

    } catch (e) {
      diagnosticsList.replaceChildren();
      const err = document.createElement('div');
      err.textContent = 'Failed to load diagnostics: ' + e.message;
      err.style.color = '#ef4444';
      diagnosticsList.appendChild(err);
    }
  }

  function closeDiagnosticsModal() {
    if (modalDiagnostics) modalDiagnostics.style.display = 'none';
  }

  async function copyDiagnostics() {
    try {
      const hResp = await fetch('/api/health');
      const health = await hResp.json();
      const yResp = await fetch('/api/system/ytdlp');
      const ytdlp = await yResp.json();
      const lResp = await fetch('/api/system/log-tail?lines=50');
      const log = await lResp.json();

      const summary = [
        "=== REELCRAFT STUDIO DIAGNOSTICS ===",
        `Version: ${health.version || 'unknown'}`,
        `Platform: ${health.platform || 'unknown'}`,
        `FFmpeg: ${health.ffmpeg ? 'Yes (' + health.ffmpeg_path + ')' : 'NO'}`,
        `Disk Free: ${health.disk_free_gb} GB`,
        `OpenCV: ${health.opencv}`,
        `Faster-Whisper: ${health.faster_whisper}`,
        `Edge-TTS: ${health.edge_tts}`,
        `Demucs: ${health.demucs}`,
        `yt-dlp: ${ytdlp.version || ytdlp.current || 'unknown'}`,
        `YouTube Key: ${health.keys && health.keys.youtube}`,
        `Anthropic Key: ${health.keys && health.keys.anthropic}`,
        "",
        "=== RECENT LOGS ===",
        log.text || (log.lines ? log.lines.join("\n") : "No logs recorded."),
      ].join("\n");

      await navigator.clipboard.writeText(summary);
      alert("Diagnostics copied to clipboard!");
    } catch (e) {
      alert("Failed to copy diagnostics: " + e.message);
    }
  }

  if (btnSystemStatus) btnSystemStatus.addEventListener('click', () => openDiagnosticsModal());
  if (btnCloseDiagnostics) btnCloseDiagnostics.addEventListener('click', closeDiagnosticsModal);
  if (btnOkDiagnostics) btnOkDiagnostics.addEventListener('click', closeDiagnosticsModal);
  if (btnCopyDiagnostics) btnCopyDiagnostics.addEventListener('click', copyDiagnostics);

  checkSystemHealth(true);
});
