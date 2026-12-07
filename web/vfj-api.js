/* VFJ front-end ↔ backend glue. Everything that talks to /api (or to Gemini Live) lives here,
   exposed as window.VFJ, so the screen logic in index.html only swaps stubs for these calls.
   Same-origin: the page and /api are served from one host (Vercel services / local FastAPI). */
(function () {
  'use strict';

  // ── HTTP ──────────────────────────────────────────────────────────────────
  async function req(method, path, body) {
    const opts = { method, credentials: 'same-origin', headers: {} };
    if (body instanceof FormData) opts.body = body;
    else if (body !== undefined) { opts.body = JSON.stringify(body); opts.headers['Content-Type'] = 'application/json'; }
    const r = await fetch(path, opts);
    const data = (r.headers.get('content-type') || '').includes('json') ? await r.json() : await r.text();
    if (!r.ok) { if (r.status === 401) window.dispatchEvent(new CustomEvent('vfj:unauthorized')); throw Object.assign(new Error((data && data.detail) || 'Request failed (' + r.status + ')'), { status: r.status, data }); }
    return data;
  }
  const get = p => req('GET', p), post = (p, b) => req('POST', p, b === undefined ? {} : b), put = p => req('PUT', p), del = p => req('DELETE', p);

  // Server-sent events over POST. onEvent receives every {type,...} object; resolves with the `result` event.
  async function sse(path, body, onEvent) {
    const r = await fetch(path, { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) });
    if (!r.ok) { const d = await r.json().catch(() => ({})); if (r.status === 401) window.dispatchEvent(new CustomEvent('vfj:unauthorized')); throw Object.assign(new Error(d.detail || 'Request failed (' + r.status + ')'), { status: r.status }); }
    const reader = r.body.getReader(), dec = new TextDecoder();
    let buf = '', result = null;
    for (;;) {
      const { value, done } = await reader.read(); if (done) break;
      buf += dec.decode(value, { stream: true });
      let i;
      while ((i = buf.indexOf('\n\n')) >= 0) {
        const chunk = buf.slice(0, i); buf = buf.slice(i + 2);
        for (const line of chunk.split('\n')) {
          if (!line.startsWith('data: ')) continue;
          const ev = JSON.parse(line.slice(6));
          if (ev.type === 'error') throw Object.assign(new Error(ev.message), { status: ev.status });
          if (ev.type === 'result') result = ev;
          onEvent && onEvent(ev);
        }
      }
    }
    return result;
  }

  // ── shape adapters: backend → the prototype's data shapes ─────────────────
  const job = j => ({
    id: j.id, title: j.title, company: j.company, loc: j.loc || '', type: j.type || '', mode: j.mode || '', remote: !!j.remote,
    posted: j.posted || '', url: j.url || '', tags: (j.tags || []).filter(Boolean).slice(0, 4), snippet: j.snippet || '',
    src: j.source || 'Live', fetched: j.posted || 'just now', saved: !!j.saved, fit: 0, reason: '', matched: [], gaps: [], ranked: false,
  });

  const SAMPLE_RESUME = `Jordan Lee
EDUCATION
B.S. Information Science, State University, 2027
EXPERIENCE
Research Assistant, Survey Lab, 2025-2026
• Responsible for cleaning data for the lab.
• Built a Python pipeline that merged 3 survey waves (4,200 responses) and cut prep time from a day to an hour.
• Presented research findings at weekly meetings to the PI and 6 researchers.
PROJECTS
• Built SQL dashboards in Excel tracking club membership for 120 members.
• Helped organize events for the consulting club.
LEADERSHIP
• Treasurer, Consulting Club: managed a $3,000 budget across 5 recruiting events.
SKILLS
Python, R, SQL, Excel, survey design, statistics, Figma`;

  // ── API surface ───────────────────────────────────────────────────────────
  const api = {
    me: () => get('/api/me'),
    login: (username, password, remember) => post('/api/auth/login', { username, password, remember: !!remember }),
    signup: (username, password, remember) => post('/api/auth/signup', { username, password, remember: !!remember }),
    logoutAll: () => post('/api/auth/logout-all'),
    changePassword: (current, next) => post('/api/auth/password', { current, new: next }),
    logout: () => post('/api/auth/logout'),
    checkout: () => post('/api/billing/checkout'),
    portal: () => post('/api/billing/portal'),
    billing: () => get('/api/billing'),
    cancelPlan: () => post('/api/billing/cancel'),
    resumePlan: () => post('/api/billing/resume'),
    deleteData: () => del('/api/me/data'),

    searchJobs: async (q, type, remote) => {
      const r = await get('/api/jobs/search?' + new URLSearchParams({ q, type: type || 'All', remote: !!remote }));
      return { jobs: r.jobs.map(job), sources: r.sources };
    },
    jobDetail: id => get('/api/jobs/' + encodeURIComponent(id)),
    saveJob: (id, on) => (on ? put : del)('/api/jobs/' + encodeURIComponent(id) + '/save'),
    savedJobs: async () => (await get('/api/jobs/saved')).map(job),
    rank: (ids, onEvent) => sse('/api/jobs/rank', { job_ids: ids }, onEvent),
    aiSearch: (q, onEvent) => sse('/api/jobs/discover?q=' + encodeURIComponent(q || ''), {}, onEvent),
    rankedCards: r => { const by = Object.fromEntries((r.rankings || []).map(x => [x.id, x]));
      return (r.jobs || []).map(j => Object.assign(job(j), by[j.id] ? { fit: by[j.id].fit, reason: by[j.id].reason, matched: by[j.id].matched, gaps: by[j.id].gaps, ranked: true } : {})); },

    uploadResume: (file, text) => { const fd = new FormData(); if (file) fd.append('file', file); else fd.append('text', text || SAMPLE_RESUME); return req('POST', '/api/resumes', fd); },
    match: (body, onEvent) => sse('/api/resume/match', body, onEvent),
    debrief: id => get('/api/debrief' + (id ? '?interview_id=' + encodeURIComponent(id) : '')),
    cv: () => get('/api/cv'),
    addEntry: body => post('/api/cv/entries', body),
    removeCvItem: id => del('/api/resumes/' + encodeURIComponent(id)),
    coachSummary: () => post('/api/debrief/summary'),
    profiles: () => get('/api/profiles'),
    createProfile: body => post('/api/profiles', body),
    deleteProfile: id => del('/api/profiles/' + encodeURIComponent(id)),
    suggestedProfiles: () => get('/api/profiles/suggested'),
    activateProfile: id => post('/api/profiles/' + encodeURIComponent(id) + '/activate'),
    feed: async n => (await get('/api/jobs/feed?n=' + (n || 8))).map(job),
    lastSearch: async () => { const r = await get('/api/jobs/last'); return r && { q: r.q, sources: r.sources || [], jobs: r.jobs.map(j => Object.assign(job(j), j.fit ? { fit: j.fit, reason: j.reason, matched: j.matched, gaps: j.gaps, ranked: true } : {})) }; },
    latestReport: () => get('/api/resume/reports/latest'),

    // onEvent gets the non-text events: guard (safety badge), sources, escalation (ticket opened for staff).
    help: (messages, onDelta, onEvent) => sse('/api/help/chat', { messages }, ev => { if (ev.type === 'delta') onDelta(ev.text); else if (onEvent) onEvent(ev); }),
    myTickets: () => get('/api/help/tickets'),

    interviewSession: body => post('/api/interview/sessions', body),
    interviewComplete: id => post('/api/interview/sessions/' + id + '/complete'),
    SAMPLE_RESUME,
  };

  // ── Voice interview: Gemini Live in the browser with a server-minted token ──
  // Callbacks: onState('waiting'|'thinking'|'speaking'), onCaption(text) — one sentence at a time,
  // each new sentence replaces the previous (TextType re-types it), onTurn({who,text}), onTick(sec), onError(msg).
  const WS = t => 'wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1alpha.GenerativeService.BidiGenerateContentConstrained?access_token=' + encodeURIComponent(t);
  const WORKLET = "class Cap extends AudioWorkletProcessor{process(i){const c=i[0]&&i[0][0];if(c)this.port.postMessage(c.slice(0));return true}}registerProcessor('cap',Cap)";
  const b64 = i16 => { let s = ''; const b = new Uint8Array(i16.buffer); for (let i = 0; i < b.length; i += 0x8000) s += String.fromCharCode.apply(null, b.subarray(i, i + 0x8000)); return btoa(s); };
  const unb64 = s => { const bin = atob(s), b = new Uint8Array(bin.length); for (let i = 0; i < bin.length; i++) b[i] = bin.charCodeAt(i); return new Int16Array(b.buffer); };

  const DONE_RE = /(interview is (now )?(complete|over|finished|concluded)|that (concludes|wraps up) (our|the|this) interview|end of (our|the|this) interview)/i;

  function voice(cb) {
    const S = { seq: 0, pending: [], aiLine: '', aiShown: 0, youLine: '', aiDone: true, userSpoke: false, lastIn: 0, muted: false, handle: null, sources: [], nextT: 0, ending: false, sec: 0 };
    const emit = (k, v) => cb[k] && cb[k](v);

    function pushTurn(who, text) {
      text = (text || '').trim(); if (!text) return;
      const t = { seq: ++S.seq, who, text, t_ms: S.sec * 1000 };
      S.pending.push(t); emit('onTurn', { who, text }); flush();
    }
    async function flush() {
      if (!S.id || !S.pending.length) return;
      const batch = S.pending.splice(0);
      try { await post('/api/interview/sessions/' + S.id + '/turns', { turns: batch }); } catch (e) { S.pending.unshift(...batch); }
    }
    // Caption: show the interviewer's words one sentence at a time (each replaces the last).
    function caption(force) {
      const rest = S.aiLine.slice(S.aiShown);
      const m = force ? (rest.trim() ? [rest] : null) : rest.match(/^.*?[.?!…](\s|$)/s);
      if (m && m[0].trim()) { S.aiShown += m[0].length; emit('onCaption', m[0].trim()); }
    }
    function play(data) {
      const i16 = unb64(data), f = new Float32Array(i16.length);
      for (let i = 0; i < i16.length; i++) f[i] = i16[i] / 0x8000;
      const buf = S.out.createBuffer(1, f.length, 24000); buf.copyToChannel(f, 0);
      const src = S.out.createBufferSource(); src.buffer = buf; src.connect(S.out.destination);
      const t = Math.max(S.out.currentTime + 0.03, S.nextT); src.start(t); S.nextT = t + buf.duration;
      S.sources.push(src); src.onended = () => { S.sources = S.sources.filter(x => x !== src); };
    }
    // End once the interviewer has finished speaking its closing line (end_interview tool, or the phrase backup).
    function closeWhenQuiet() {
      if (S.closing || S.ending) return; S.closing = true;
      let quiet = 0;
      const wait = () => {
        if (S.ending) return;
        const playing = S.out && S.nextT > S.out.currentTime;
        quiet = playing || !S.aiDone ? 0 : quiet + 1;
        if (quiet < 3) return setTimeout(wait, 250);   // ~0.75 s of silence after the last audio chunk
        emit('onComplete');
      };
      wait();
    }
    function stopAudio() { S.sources.forEach(s => { try { s.stop(); } catch (e) {} }); S.sources = []; S.nextT = 0; }

    function connect(resume) {
      const ws = new WebSocket(WS(S.tok.token)); S.ws = ws; S.ready = false;
      ws.onopen = () => { const setup = { model: 'models/' + S.tok.model }; if (resume && S.handle) setup.sessionResumption = { handle: S.handle }; ws.send(JSON.stringify({ setup })); };
      ws.onmessage = async ev => {
        const m = JSON.parse(typeof ev.data === 'string' ? ev.data : await ev.data.text());
        if (m.setupComplete) { S.mark && S.mark('ready'); S.ready = true; if (!resume) ws.send(JSON.stringify({ realtimeInput: { text: '(The candidate has joined. Greet them and begin.)' } })); return; }
        if (m.sessionResumptionUpdate && m.sessionResumptionUpdate.newHandle) S.handle = m.sessionResumptionUpdate.newHandle;
        if (m.goAway) { try { ws.close(); } catch (e) {} setTimeout(() => connect(true), 200); return; }
        if (m.toolCall) {  // the interviewer reports progress / ends the interview through function calls
          const replies = [];
          for (const fc of m.toolCall.functionCalls || []) {
            if (fc.name === 'question_started') emit('onQuestion', Number((fc.args || {}).n) || 0);
            if (fc.name === 'end_interview') closeWhenQuiet();
            if (fc.name !== 'end_interview') replies.push({ id: fc.id, name: fc.name, response: { ok: true } });  // no reply to end: replying makes it speak again
          }
          if (replies.length && ws.readyState === 1) ws.send(JSON.stringify({ toolResponse: { functionResponses: replies } }));
          return;
        }
        const sc = m.serverContent; if (!sc) return;
        if (sc.inputTranscription && sc.inputTranscription.text) { S.youLine += sc.inputTranscription.text; S.lastIn = performance.now(); S.userSpoke = true; emit('onYou', S.youLine); }
        if (sc.outputTranscription && sc.outputTranscription.text) {
          if (S.aiDone) { pushTurn('user', S.youLine); S.youLine = ''; emit('onYou', ''); S.aiLine = ''; S.aiShown = 0; S.aiDone = false; S.userSpoke = false; }
          S.aiLine += sc.outputTranscription.text; caption(false);
        }
        for (const p of (sc.modelTurn && sc.modelTurn.parts) || []) if (p.inlineData && p.inlineData.data) { if (S.mark && !window.__vfjVoiceTimings.firstAudio) S.mark('firstAudio'); play(p.inlineData.data); }
        if (sc.interrupted) stopAudio();
        if ((sc.turnComplete || sc.interrupted) && !S.aiDone) {
          caption(true); pushTurn('ai', S.aiLine); S.aiDone = true;
          if (sc.turnComplete && DONE_RE.test(S.aiLine)) closeWhenQuiet();  // backup if the tool call is missed
        }
      };
      ws.onclose = e => { if (!S.ending && S.ws === ws && e.code !== 1000) emit('onError', 'Voice connection closed (' + (e.reason || e.code) + ').'); };
    }

    function loop() {
      if (S.ending) return;
      const now = performance.now(), playing = S.out && S.nextT > S.out.currentTime;
      emit('onState', !S.ready ? 'thinking' : playing ? 'speaking' : (S.userSpoke && S.aiDone && now - S.lastIn > 900) ? 'thinking' : 'waiting');
      S.raf = requestAnimationFrame(loop);
    }

    return {
      async start({ persona, jobId }) {
        const T0 = performance.now(), mark = k => { (window.__vfjVoiceTimings = window.__vfjVoiceTimings || {})[k] = Math.round(performance.now() - T0); };
        window.__vfjVoiceTimings = {};
        // In parallel: microphone permission + creating the session (the server writes the question plan).
        const micP = navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true } })
          .then(st => { mark('mic'); return st; }, e => {
            throw new Error(e.name === 'NotAllowedError' ? 'Microphone blocked. Allow it from the address bar, then press Start again.'
              : e.name === 'NotFoundError' ? 'No microphone found. Plug one in, then press Start again.' : 'Microphone unavailable.');
          });
        const sessP = post('/api/interview/sessions', { mode: 'voice', persona, job_id: jobId || null }).then(s => { mark('session'); return s; });
        let s;
        try { [S.stream, s] = await Promise.all([micP, sessP]); }
        catch (e) { micP.then(st => st.getTracks().forEach(tr => tr.stop()), () => {}); throw e; }
        S.id = s.id; S.plan = s.plan;
        // In parallel: the locked Live token + the audio pipeline (worklet + output context).
        S.in = new AudioContext({ sampleRate: 16000 });
        S.out = new AudioContext({ sampleRate: 24000 });
        const [tok] = await Promise.all([
          post('/api/interview/sessions/' + s.id + '/token').then(x => { mark('token'); return x; }),
          S.in.audioWorklet.addModule(URL.createObjectURL(new Blob([WORKLET], { type: 'application/javascript' }))).then(() => mark('audio')),
        ]);
        S.tok = tok;
        const node = new AudioWorkletNode(S.in, 'cap'), ratio = S.in.sampleRate / 16000; let acc = [];
        node.port.onmessage = ({ data }) => {
          if (S.muted || !S.ready || !S.ws || S.ws.readyState !== 1) return;
          for (let i = 0; i < data.length; i += ratio) acc.push(data[Math.floor(i)]);
          if (acc.length >= 1600) {
            const i16 = new Int16Array(acc.length); for (let i = 0; i < acc.length; i++) i16[i] = Math.max(-1, Math.min(1, acc[i])) * 0x7fff; acc = [];
            S.ws.send(JSON.stringify({ realtimeInput: { audio: { data: b64(i16), mimeType: 'audio/pcm;rate=16000' } } }));
          }
        };
        S.in.createMediaStreamSource(S.stream).connect(node);
        S.mark = mark;
        connect(false);
        S.timer = setInterval(() => { S.sec++; emit('onTick', S.sec); }, 1000);
        loop();
        return { id: s.id, plan: s.plan };
      },
      nudge(text) { if (S.ws && S.ws.readyState === 1) S.ws.send(JSON.stringify({ realtimeInput: { text } })); },
      mute(on) { S.muted = on; if (on && S.ws && S.ws.readyState === 1) S.ws.send(JSON.stringify({ realtimeInput: { audioStreamEnd: true } })); },
      async stop() {
        if (S.ending) return S.id; S.ending = true;
        if (!S.aiDone) pushTurn('ai', S.aiLine); if (S.youLine) pushTurn('user', S.youLine);
        clearInterval(S.timer); cancelAnimationFrame(S.raf);
        try { S.ws && S.ws.close(1000); } catch (e) {}
        S.stream && S.stream.getTracks().forEach(t => t.stop()); stopAudio();
        try { S.in && S.in.close(); S.out && S.out.close(); } catch (e) {}
        await flush();
        return S.id;
      },
      get id() { return S.id; },
    };
  }

  window.VFJ = { api, voice, sse };
})();
