// Interview page: speech to text in the browser, autosave, and filling in details.
// Audio is handled by the browser only. This app is sent text, never sound.
(function () {
  const form = document.getElementById('interview');
  const $ = id => document.getElementById(id);
  const box = $('transcript'), rec = $('rec'), consent = $('consent'), status = $('rec-status');
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  // Chrome on Android repeats earlier words in continuous mode, so there it listens phrase by phrase.
  const ANDROID = /Android/i.test(navigator.userAgent);
  const LANG = 'en-AU';

  let wanted = false;      // the interviewer wants to be recording
  let engine = null, startedAt = 0, quickEnds = 0, seconds = 0, timer = null, wakeLock = null;
  let localLang = null;    // language available on this device
  let needsDownload = false, busy = false;
  let dirty = false, submitting = false;

  function say(text, bad) { status.textContent = text; status.className = 'small' + (bad ? ' bad-text' : ''); }
  const mode = () => (form.querySelector('input[name=mode]:checked') || {}).value;

  function refresh() {
    rec.disabled = busy || (!wanted && !(SR && consent.checked && mode()));
    rec.textContent = wanted ? 'Stop recording' : box.value.trim() ? 'Continue recording' : 'Start recording';
    rec.classList.toggle('recording', wanted);
    form.querySelectorAll('input[name=mode]').forEach(r => { r.disabled = wanted || busy || (r.value === 'local' && !localLang); });
  }

  // ---- where speech is recognised. Never switches to the online service by itself.
  async function checkDevice() {
    if (!SR) {
      say("This browser can't turn speech into text. Use Chrome, Edge or Safari, or type the notes in the box below.", true);
      return;
    }
    $('where').hidden = false;
    if (typeof SR.available === 'function') {
      for (const lang of [LANG, 'en-US']) {
        try {
          const state = await SR.available({ langs: [lang], processLocally: true, quality: 'dictation' });
          if (state && state !== 'unavailable') { localLang = lang; needsDownload = state !== 'available'; break; }
        } catch (e) { /* this browser has no on-device option */ }
      }
    }
    const local = form.querySelector('input[value=local]');
    if (localLang) {
      local.checked = true;
      $('local-note').textContent = needsDownload ? '(most private; one-time download on first use)' : '(most private; audio never leaves it)';
    } else {
      $('local-note').textContent = "(not available in this browser)";
      if (!mode()) say('To record, choose the online service above if the student is happy with that.');
    }
    refresh();
  }

  // ---- recording
  function append(text) {
    text = text.trim();
    if (!text) return;
    const gap = box.value && !/\s$/.test(box.value) ? ' ' : '';
    // keep the interviewer's cursor where it is if they are correcting something
    const s = box.selectionStart, e = box.selectionEnd, focused = document.activeElement === box;
    const atEnd = box.scrollTop + box.clientHeight >= box.scrollHeight - 30;
    box.value += gap + text;
    if (focused) box.setSelectionRange(s, e);
    if (atEnd) box.scrollTop = box.scrollHeight;
    dirty = true;
  }

  function listen() {
    const r = engine = new SR();
    const done = new Set();
    let pending = '';
    r.lang = mode() === 'local' ? localLang : LANG;
    if (mode() === 'local') r.processLocally = true;
    r.continuous = !ANDROID;
    r.interimResults = true;
    startedAt = Date.now();
    r.onresult = ev => {
      pending = '';
      for (let i = ev.resultIndex; i < ev.results.length; i++) {
        const text = ev.results[i][0].transcript;
        if (!ev.results[i].isFinal) pending += text;
        else if (!done.has(i)) { done.add(i); append(text); }
      }
      $('interim').textContent = pending;
      quickEnds = 0;
    };
    r.onerror = ev => {
      const fatal = {
        'not-allowed': 'The microphone is blocked. Allow it from the icon beside the web address, then press the button again.',
        'service-not-allowed': 'This browser refused to turn speech into text. Try Chrome, Edge or Safari.',
        'audio-capture': 'No microphone was found. Plug one in or check it is switched on.',
        'language-not-supported': "This browser can't recognise English in the chosen way. Try the other option above.",
        'network': "The browser's speech service can't be reached. Check the internet connection, then press the button again.",
      }[ev.error];
      if (fatal) stop(fatal, true);
    };
    r.onend = () => {
      append(pending); pending = ''; $('interim').textContent = '';  // don't lose half-finished words
      if (engine === r) engine = null;
      if (!wanted) return;
      // Browsers stop listening after a pause, so carry on until the interviewer presses Stop.
      quickEnds = Date.now() - startedAt < 1000 ? quickEnds + 1 : 0;
      if (quickEnds > 8) { stop('Recording keeps stopping. Close other apps using the microphone, then press the button again.', true); return; }
      setTimeout(() => { if (wanted && !engine) listen(); }, quickEnds ? 400 : 50);
    };
    try { r.start(); } catch (e) { stop("Recording couldn't start. Reload the page and try again.", true); }
  }

  async function start() {
    if (mode() === 'local' && needsDownload) {
      busy = true; refresh(); say('Downloading speech recognition to this device. This happens once…');
      let ok = false;
      try { ok = await SR.install({ langs: [localLang], processLocally: true, quality: 'dictation' }); } catch (e) { /* handled below */ }
      busy = false;
      if (!ok) { refresh(); say("The download didn't work. Try again, or choose the online service if the student is happy with that.", true); return; }
      needsDownload = false;
    }
    wanted = true; quickEnds = 0; refresh();
    say(mode() === 'local' ? 'Listening on this device. Keep this page open.' : "Listening through the browser's online service. Keep this page open.");
    $('clock').hidden = false;
    timer = setInterval(() => { seconds++; $('clock').textContent = Math.floor(seconds / 60) + ':' + String(seconds % 60).padStart(2, '0'); }, 1000);
    keepAwake();
    listen();
  }

  function stop(message, bad) {
    wanted = false; clearInterval(timer);
    if (wakeLock) { wakeLock.release().catch(() => {}); wakeLock = null; }
    if (engine) engine.stop();
    say(message || 'Stopped. Press "Fill in from the conversation" next.', bad);
    refresh();
  }

  async function keepAwake() {  // phones stop listening when the screen turns off
    try { const lock = await navigator.wakeLock.request('screen'); if (wanted) wakeLock = lock; else lock.release(); } catch (e) { /* not supported */ }
  }
  document.addEventListener('visibilitychange', () => { if (wanted && document.visibilityState === 'visible') keepAwake(); });

  rec.addEventListener('click', () => wanted ? stop() : start());
  consent.addEventListener('change', () => { if (!consent.checked && wanted) stop('Stopped.'); refresh(); });
  form.querySelectorAll('input[name=mode]').forEach(r => r.addEventListener('change', () => { say(''); refresh(); }));
  form.addEventListener('input', () => { dirty = true; });

  // ---- talking to the app
  async function post(url) {
    const body = new FormData();
    body.append('_csrf', form.elements._csrf.value);
    body.append('transcript', box.value);
    if (consent.checked) body.append('consent', '1');
    const res = await fetch(url, { method: 'POST', body });
    if (!(res.headers.get('content-type') || '').includes('json')) throw new Error('signed out');
    return res.json();
  }

  let savedText = box.value, saving = false;
  async function autosave() {
    if (!form.dataset.autosave || saving || submitting || box.value === savedText) return;
    saving = true;
    const text = box.value;
    try {
      await post(form.dataset.autosave);
      savedText = text;
      $('save-status').textContent = 'Text saved ' + new Date().toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
      $('save-status').className = 'small muted';
    } catch (e) {
      $('save-status').textContent = "Text isn't being saved right now. Keep this page open; if it doesn't recover, copy the text somewhere safe.";
      $('save-status').className = 'small bad-text';
    }
    saving = false;
  }
  setInterval(autosave, 8000);

  $('extract').addEventListener('click', async () => {
    const out = $('extract-status'), btn = $('extract');
    if (wanted) stop('Stopped.');
    btn.disabled = true; out.className = 'small'; out.textContent = 'Reading the conversation…';
    await new Promise(r => setTimeout(r, 700));  // let the last words arrive
    try {
      const data = await post(form.dataset.extract);
      if (data.error) { out.textContent = data.error; out.className = 'small bad-text'; }
      else {
        let n = 0;
        for (const [k, v] of Object.entries(data.details)) {
          const el = form.elements[k];
          if (el && !el.value.trim()) { el.value = v; el.classList.add('suggested'); n++; }
        }
        dirty = dirty || n > 0;
        out.textContent = (data.method === 'fallback' ? "Claude couldn't be reached, so the basic version was used. " : '')
          + (n ? `Filled in ${n} ${n === 1 ? 'box' : 'boxes'}, shown in yellow. Please check them.` : 'Nothing new was found to fill in.');
      }
    } catch (e) {
      out.textContent = "That didn't work. Check your internet and that you're still signed in. Your text is still here.";
      out.className = 'small bad-text';
    }
    btn.disabled = false;
  });
  form.addEventListener('input', e => e.target.classList.remove('suggested'));

  form.addEventListener('submit', () => {
    submitting = true;
    if (wanted) { append($('interim').textContent); stop('Saving…'); }
  });
  window.addEventListener('beforeunload', e => { if (!submitting && (wanted || dirty)) e.preventDefault(); });

  checkDevice();
  refresh();
})();
