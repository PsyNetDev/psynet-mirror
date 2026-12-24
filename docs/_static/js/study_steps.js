// The steps of a study, with their animations. The homepage and any docs page
// with the `step-animation` directive (_ext/page_blocks.py) share this file.
// `<div data-vis="describe">` is filled with one of the drawings in VIS below, and
// a figure walks down the line beside the steps while the reader scrolls.
{
// Simulated chord ratings: [intervals, mean, 95% half-width, dissonant intervals]
const CHORDS = [["0-10-11",1.94,.31,3],["0-1-7",2.49,.33,2],["0-6-10",2.66,.33,2],["0-6-11",2.69,.38,2],["0-2-3",2.74,.44,2],["0-1-3",2.8,.45,2],["0-1-10",2.91,.41,2],["0-1-2",2.97,.41,3],["0-2-4",2.97,.34,2],["0-6-8",3,.42,2],["0-8-10",3,.34,2],["0-4-10",3,.34,2],["0-3-11",3.03,.35,1],["0-6-7",3.03,.41,2],["0-5-11",3.06,.34,2],["0-9-10",3.06,.42,2],["0-5-7",3.14,.39,1],["0-5-6",3.29,.38,2],["0-7-9",3.34,.39,1],["0-2-5",3.37,.38,1],["0-3-10",3.37,.41,1],["0-6-9",3.51,.32,1],["0-3-4",3.51,.44,1],["0-2-10",3.63,.39,2],["0-7-8",3.77,.39,1],["0-1-4",3.83,.39,1],["0-1-5",3.86,.42,1],["0-4-5",3.91,.4,1],["0-7-10",3.94,.32,1],["0-7-11",3.97,.39,1],["0-3-6",4.03,.39,1],["0-4-11",4.11,.42,1],["0-2-7",4.2,.3,1],["0-2-9",4.26,.44,1],["0-8-9",4.26,.36,1],["0-1-9",4.31,.34,1],["0-4-9",4.49,.3,0],["0-5-9",4.8,.31,0],["0-4-7",4.97,.35,0],["0-5-8",5.43,.37,0]];

const CODE = `timeline = Timeline(
    study_consent(),
    VolumeCalibration(),
    HugginsHeadphoneTest(),
    instructions(),
    PracticeTrial.cue(PRACTICE_CHORD),
    StaticTrialMaker(
        id_="chord_ratings",
        trial_class=ChordTrial,
        nodes=nodes,
        target_trials_per_node=160,
    ),
    BasicDemography(),
)`;

const $ = id => document.getElementById(id), calm = matchMedia('(prefers-reduced-motion:reduce)').matches;
const C = ['#f9b233', '#009fe3', '#be1622', '#009640'];
// the greys follow the light or dark mode: `use` runs a function now and again after each change
let INK, ON_INK, LINE, SOFT, GREY, KEY, PALE; const recolour = [], use = f => { recolour.push(f); f(); }, css = getComputedStyle(document.documentElement), tone = name => css.getPropertyValue('--' + name).trim();
const dye = () => { [INK, ON_INK, LINE, SOFT, GREY, KEY, PALE] = ['ink', 'on-ink', 'rule', 'soft', 'line', 'button-hover', 'pale'].map(tone); }; use(dye); addEventListener('themechange', () => recolour.forEach(f => f()));
const wait = ms => new Promise(r => setTimeout(r, ms)), ease = t => { t = Math.max(0, Math.min(1, t)); return t * t * (3 - 2 * t); }, rnd = i => { const s = Math.sin(i * 91.7 + 4.1) * 43758.5; return s - Math.floor(s); };

// one participant, the outline of the 3D figure
const BODY = 'M0-2.2C4.2-2.2 6-.2 7.2 3 8 5.4 8.6 7.2 8.6 9.2 8.6 11.2 8 12 6.4 12H-6.4C-8 12-8.6 11.2-8.6 9.2-8.6 7.2-8 5.4-7.2 3-6-.2-4.2-2.2 0-2.2Z', person = c => `<circle cy="-8" r="5.9" fill="${c}"/><path d="${BODY}" fill="${c}"/>`;
const SHAPE = new Path2D(BODY), man = (g, x, y, s, c) => { g.save(); g.translate(x, y); g.scale(s, s); g.fillStyle = c; g.fill(SHAPE); g.beginPath(); g.arc(0, -8, 5.9, 0, 7); g.fill(); g.restore(); };
const box = (g, x, y, w, h, r, c) => { g.fillStyle = c; g.beginPath(); g.roundRect(x, y, w, h, r); g.fill(); }, text = (g, s, x, y, size = 15, c = INK, w = 500, al = 'left') => { g.font = `${w} ${size}px Inter,sans-serif`; g.textAlign = al; g.textBaseline = 'middle'; g.fillStyle = c; g.fillText(s, x, y); };
// a 2D canvas that only runs while it is on screen
const board = (id, draw, still = 0) => { const cv = $(id); let on = false, t0 = 0; const paint = now => { const k = Math.min(2, devicePixelRatio), w = cv.clientWidth, h = cv.clientHeight; if (w) { if (cv.width !== Math.round(w * k) || cv.height !== Math.round(h * k)) { cv.width = Math.round(w * k); cv.height = Math.round(h * k); } const g = cv.getContext('2d'); g.setTransform(k, 0, 0, k, 0, 0); g.clearRect(0, 0, w, h); draw(g, w, h, calm ? still : Math.max(0, now - t0) / 1000); } if (on && !calm) requestAnimationFrame(paint); };
  new IntersectionObserver(([e]) => { const was = on; on = e.isIntersecting; if (on && !was) { t0 ||= performance.now(); requestAnimationFrame(paint); } }, {threshold: .05}).observe(cv); if (calm) addEventListener('resize', () => requestAnimationFrame(paint)); const redraw = () => { if (calm) requestAnimationFrame(paint); }; document.fonts?.ready.then(redraw); recolour.push(redraw); return redraw; };
// a chord as three plucked strings: each vibrates in as many arcs as its place in the frequency ratio, then slows down into a still wave. p: seconds since the pluck, or < 0 for rest
const RATIOS = [[4, 5, 6], [3, 4, 5], [5, 6, 8], [2, 3, 4], [6, 7, 9]];
const strings = (g, cx, cy, w, a, p, colors, chord = 0) => { const swell = .42 + (p < 0 ? 0 : .58 * ease(p / .2) * Math.exp(-p * 1.1)), trail = 4; g.save(); g.lineCap = 'round'; g.lineJoin = 'round';
  RATIOS[chord % 5].forEach((n, i) => { const c = colors[i % colors.length], A = a * swell * (1 - i * .16); for (let j = p < 0 ? 0 : trail - 1; j >= 0; j--) { const ph = Math.cos((1 - Math.exp(-Math.max(0, p - j * .035) * 1.2)) * 6.283 * (i === 2 ? 2 : 1) + i * .9); g.strokeStyle = c; g.globalAlpha = j ? .2 * (1 - j / trail) : .95; g.lineWidth = Math.max(1.3, w / 110); g.beginPath(); for (let k = 0; k <= 72; k++) { const x = k / 72, y = cy + Math.sin(x * n * Math.PI) * A * ph; k ? g.lineTo(cx + (x - .5) * w, y) : g.moveTo(cx - w / 2, y); } g.stroke(); } });
  g.globalAlpha = 1; for (const s of [-1, 1]) { g.fillStyle = INK; g.beginPath(); g.arc(cx + s * w / 2, cy, Math.max(2, w / 75), 0, 7); g.fill(); } g.restore(); };
window.PN = {strings, $, calm, C, use, tone, wait, ease, rnd, man, box, text, board};

// ---------- drawings, all from the chord audit
const small = innerWidth < 700;
const plot = real => { const W = small ? 400 : 780, r = small ? 3.8 : 6, X = i => 50 + i * (small ? 8.6 : 17.6), Y = v => 316 - (v - 1) * 46;
  return `<svg viewBox="0 0 ${W} 390" role="img" aria-label="${real ? 'The same chart, waiting for real ratings' : 'Mean simulated pleasantness of 40 chords, rising from 1.9 to 5.4'}">` + [1, 3, 5, 7].map(v => `<path d="M44 ${Y(v)}H${W - 10}" stroke="var(--rule)"/><text class="q" x="28" y="${Y(v) + 5}" text-anchor="end">${v}</text>`).join('')
  + CHORDS.map(([, m, e, d], i) => real ? `<circle cx="${X(i)}" cy="${Y(m)}" r="${r - .5}" fill="none" stroke="var(--underline)" stroke-width="1.500"/>` : `<g class="pt" style="--i:${i}"><path d="M${X(i)} ${Y(m - e)}V${Y(m + e)}" stroke="var(--line)" stroke-width="2"/><circle cx="${X(i)}" cy="${Y(m)}" r="${r}" fill="${d ? 'var(--ink)' : '#f9b233'}"/></g>`).join('')
  + (real ? '' : `<text x="${small ? 312 : 640}" y="104" text-anchor="end" class="q">No dissonant intervals</text>`) + `<text class="q" x="44" y="362">40 chords, least to most pleasant</text></svg>`; };
const REQUEST = [["I'd like a study with "], ['40 synthesized chords', 1], [', each rated for pleasantness on a '], ['seven-point scale', 1], [', about '], ['160 ratings per chord', 1], [', participants from '], ['Prolific', 1], ['.']];
const hl = l => l.replace(/("[^"]*")|\b([A-Z]\w+)(?=[(.])/g, (m, s) => s ? `<em>${m}</em>` : `<b>${m}</b>`);
const VIS = {
  describe: `<div class="desk" id="desk"><p id="typed" class="ask"></p><canvas id="dust" aria-hidden="true"></canvas><div id="sheet" aria-hidden="true"><b>Gibbs sampling with people</b><i></i><i></i><i class="s"></i><u></u><i></i><i></i><i class="s"></i></div></div>`,
  build: `<div class="code"><pre>${CODE.split('\n').map((l, i) => `<span style="--i:${i}">${hl(l)}</span>`).join('')}</pre></div>`,
  try: `<div class="phone-try"><canvas id="chord" role="img" aria-label="Three strings that vibrate while a chord plays"></canvas><b>How pleasant is this chord?</b><button type="button" class="btn" id="pluck">Play</button><div class="rate" role="group" aria-label="Your rating">${[1, 2, 3, 4, 5, 6, 7].map(n => `<button type="button" aria-pressed="false">${n}</button>`).join('')}</div><p><span>Unpleasant</span><span>Pleasant</span></p></div>`,
  simulate: '<canvas id="agents" role="img" aria-label="Simulated participants rate the same chord one after another, each on their own screen"></canvas>',
  analyse: '<div class="lab"><canvas id="means" role="img" aria-label="Single ratings fall into columns, are sorted, and turn into one average for each of 40 chords"></canvas><pre id="script"><span>ratings = pd.read_csv("ratings.csv")</span><span>chords = ratings.groupby("chord").rating</span><span>means = chords.mean().sort_values()</span><span>plot(means, error=1.96 * chords.sem())</span></pre></div>',
  launch: '<div class="ship"><div class="code"><i>$</i> psynet deploy ssh --app chord-pleasantness</div><dl><div><dt>Payment</dt><dd>£1.07 each</dd></div><div><dt>Length</dt><dd>About 7 minutes</dd></div><div><dt>Prolific</dt><dd>Draft</dd></div></dl></div>',
  watch: '<canvas id="flow" role="img" aria-label="Forty simulated participants move through the parts of a study. Five are screened out at the headphone test."></canvas>',
  learn: plot(true),
};
document.querySelectorAll('[data-vis]').forEach(d => { d.innerHTML = VIS[d.dataset.vis]; });

// ---------- the walk along the steps
const steps = [...document.querySelectorAll('.step, .study-step')];
if (steps.length) { const list = steps[0].parentElement, walker = document.createElement(list.tagName === 'OL' ? 'li' : 'div'); let queued = false;
  walker.className = 'walker'; walker.setAttribute('aria-hidden', true); walker.innerHTML = `<svg viewBox="-12 -18 24 34"><g stroke="var(--page)" stroke-width="5" stroke-linejoin="round">${person('var(--page)')}</g>${person('#f9b233')}</svg>`; list.classList.add('steps'); steps[0].before(walker);
  const walk = () => { queued = false; const from = steps[0].offsetTop, b = list.getBoundingClientRect(), y = Math.max(from, Math.min(steps.at(-1).offsetTop, innerHeight * .5 - b.top)); list.style.setProperty('--from', from + 'px'); list.style.setProperty('--to', steps.at(-1).offsetTop + steps.at(-1).offsetHeight + 'px'); list.style.setProperty('--walk', y - from + 'px'); steps.forEach(s => { s.classList.toggle('done', y >= s.offsetTop); s.classList.toggle('here', Math.abs(y - s.offsetTop) < 34); }); };
  addEventListener('scroll', () => { if (!queued) { queued = true; requestAnimationFrame(walk); } }, {passive: true}); addEventListener('resize', walk); new ResizeObserver(walk).observe(list); walk(); }
const seen = new IntersectionObserver(es => es.forEach(e => { if (e.isIntersecting) { e.target.classList.add('on'); seen.unobserve(e.target); } }), {threshold: .35}); document.querySelectorAll('[data-vis]').forEach(d => seen.observe(d));

// describe: type a request, then drop in a paper that dissolves into the plan inside it (numbers from "Gibbs sampling with people", NeurIPS 2020)
if ($('desk')) { const PLAN = [['Show one of '], ['eight colour words', 1], [', such as lavender. Each person moves '], ['one slider', 1], [': hue, saturation or lightness. Run '], ['five chains of 30 steps', 1], [' per word. Start with a '], ['colour blindness test', 1], ['.']];
const typed = $('typed'), desk = $('desk'), sheet = $('sheet'), dust = $('dust'), words = (parts, cls) => parts.map(([t, m]) => { const w = t.split(/(?<= )/).map(x => `<span class="w">${x}</span>`).join(''); return m ? `<mark${cls}>${w}</mark>` : w; }).join('');
if (calm) typed.innerHTML = words(REQUEST, ' class="lit"'); else { let near = false; new IntersectionObserver(([e]) => { near = e.isIntersecting; }, {threshold: .3}).observe(desk); const ready = async () => { while (!near) await wait(200); }, frames = (ms, f) => new Promise(done => { const t0 = performance.now(), go = now => { const t = Math.max(0, now - t0); f(t); t < ms ? requestAnimationFrame(go) : done(); }; requestAnimationFrame(go); });
  const light = async () => { for (const m of typed.querySelectorAll('mark')) { m.className = 'lit'; await wait(130); } };
  const type = async () => { typed.className = 'ask typing'; typed.innerHTML = words(REQUEST, ''); const all = [...typed.querySelectorAll('.w')]; await frames(1300, t => { const n = t / 1300 * all.length; all.forEach((w, i) => w.classList.toggle('on', i < n)); }); await light(); };
  const clear = async () => { typed.classList.add('gone'); await wait(320); typed.innerHTML = ''; };
  const dissolve = async () => { typed.className = 'ask typing'; typed.innerHTML = words(PLAN, ''); const all = [...typed.querySelectorAll('.w')], D = desk.getBoundingClientRect(), P = {x: sheet.offsetLeft, y: sheet.offsetTop, w: sheet.offsetWidth, h: sheet.offsetHeight}, k = Math.min(2, devicePixelRatio), g = dust.getContext('2d'); dust.width = D.width * k; dust.height = D.height * k; g.scale(k, k);
    const spots = all.flatMap((w, i) => { const r = w.getBoundingClientRect(), n = Math.max(2, Math.round(r.width / 9)); return Array.from({length: n * 4}, () => ({i, x: r.x - D.x + Math.random() * r.width, y: r.y - D.y + r.height * (.3 + Math.random() * .45)})); });
    const dots = spots.concat(spots).map(q => { const u = Math.random(), x = P.x + 16 + Math.random() * (P.w - 32); let y, c; if (u < .42) { const f = (x - P.x) / P.w; y = .46 + Math.random() * .21; c = f < .36 ? '#312783' : f < .5 ? '#7a1f4e' : f < .68 ? '#be1622' : '#f9b233'; } else if (u < .82) { y = (Math.random() < .5 ? .27 : .73) + Math.floor(Math.random() * 3) * .055; c = GREY; } else { y = .09 + Math.random() * .11; c = INK; } return {q, x, y: P.y + y * P.h, t: 60 + y * 850 + Math.random() * 130, d: 560 + Math.random() * 320, bend: (Math.random() - .5) * 90, c, r: 1 + Math.random() * 1.1}; });
    const due = all.map((_, i) => { const t = dots.filter(p => p.q.i === i).map(p => p.t + p.d).sort((a, b) => a - b); return t[Math.floor(t.length * .45)] || 0; }), end = Math.max(...dots.map(p => p.t + p.d)) + 200;
    await frames(end, t => { const cut = Math.min(1, t / 960); sheet.style.clipPath = `inset(${cut * 100}% -40px -60px -40px)`; g.clearRect(0, 0, D.width, D.height); if (cut < 1) { g.fillStyle = INK; g.fillRect(P.x - 10, P.y + cut * P.h, P.w + 20, 1.5); }
      for (const p of dots) { const u = (t - p.t) / p.d; if (u < 0 || u > 1.25) continue; const e = ease(u), arc = Math.sin(Math.min(1, u) * Math.PI) * p.bend; g.globalAlpha = u > .85 ? Math.max(0, 1 - (u - .85) / .4) : 1; g.fillStyle = p.c; g.beginPath(); g.arc(p.x + (p.q.x - p.x) * e + arc * .5, p.y + (p.q.y - p.y) * e + arc, p.r, 0, 7); g.fill(); } g.globalAlpha = 1; all.forEach((w, i) => { if (t > due[i]) w.classList.add('on'); }); });
    g.clearRect(0, 0, D.width, D.height); all.forEach(w => w.classList.add('on')); desk.className = 'desk'; await light(); };
  (async () => { for (;;) { await ready(); await type(); await wait(2600); await ready(); await clear(); sheet.style.clipPath = ''; desk.className = 'desk drop'; await wait(1500); await dissolve(); await wait(3400); await clear(); } })(); } }

// try: rate a chord, played by the browser
if ($('chord')) { let at = -9, k = 0, audio; const keys = [...document.querySelectorAll('.rate button')], pick = b => keys.forEach(o => o.setAttribute('aria-pressed', o === b));
  board('chord', (g, w, h, t) => { const p = (performance.now() - at) / 1000; strings(g, w / 2, h / 2, w - 12, h * .36, at > 0 && p < 4 && !calm ? p : -1, [INK, SOFT, GREY], k); });
  $('pluck').onclick = () => { audio ||= new AudioContext(); audio.resume(); if (at > 0) k = (k + 1) % RATIOS.length; at = performance.now(); pick(null); const t = audio.currentTime + .02, out = audio.createGain(), base = 262 / RATIOS[k][0]; out.connect(audio.destination); out.gain.setValueAtTime(0, t); out.gain.linearRampToValueAtTime(.09, t + .02); out.gain.exponentialRampToValueAtTime(.0004, t + 2.6);
    for (const n of RATIOS[k]) for (let j = 1; j < 6; j++) { const o = audio.createOscillator(), v = audio.createGain(); o.frequency.value = base * n * j; v.gain.value = 1 / j / j; o.connect(v).connect(out); o.start(t); o.stop(t + 2.7); } $('pluck').textContent = 'Next chord'; };
  keys.forEach(b => { b.onclick = () => pick(b); }); }

// simulate: everyone rates the same chord, one agent at a time; all other screens stay still
if ($('agents')) { const SAID = [['Smooth.', 6], ['Harsh.', 2], ['A bit tense.', 3], ['Like a lullaby.', 7], ['Not sure.', 4], ['Rough edges.', 2], ['Warm.', 5], ['Clashing.', 1]];
board('agents', (g, w, h, t) => { const cols = w < 520 ? 2 : 4, n = cols * 2, gap = 14, cw = (w - gap * (cols - 1)) / cols, ch = (h - gap) / 2, turn = 2.1, total = n * turn + 3, round = calm ? 0 : Math.floor(t / total), u = calm ? n * turn + 1 : t % total, out = calm ? 1 : 1 - ease((u - total + .7) / .7);
  for (let i = 0; i < n; i++) { const x = i % cols * (cw + gap), y = (i / cols | 0) * (ch + gap), cx = x + cw / 2, f = u - i * turn, on = ease(f / .4) * (1 - ease((f - turn) / .4)), done = ease((f - 1.15) / .3) * out, [word, v] = SAID[(i + round * 3) % 8];
    box(g, x, y, cw, ch, 12, PALE); if (on > .01) { g.globalAlpha = on; g.strokeStyle = INK; g.lineWidth = 1.5; g.beginPath(); g.roundRect(x + .75, y + .75, cw - 1.5, ch - 1.5, 11.5); g.stroke(); g.globalAlpha = 1; }
    strings(g, cx, y + ch * .25, Math.min(cw - 40, 150), ch * .1, f > .25 && f < 7 && !calm ? f - .25 : -1, [C[i % 4], INK, GREY], round + 1);
    const bw = Math.min(17, (cw - 24) / 7 - 2); for (let b = 0; b < 7; b++) { const X = cx + (b - 3) * (bw + 2); box(g, X - bw / 2, y + ch * .45, bw, 24, 5, KEY); text(g, b + 1, X, y + ch * .45 + 12.5, 10.5, INK, 500, 'center'); if (b + 1 === v && done > 0) { g.globalAlpha = done; box(g, X - bw / 2, y + ch * .45, bw, 24, 5, INK); text(g, b + 1, X, y + ch * .45 + 12.5, 10.5, ON_INK, 500, 'center'); g.globalAlpha = 1; } }
    man(g, x + 24, y + ch - 26, 1.25, C[i % 4]); if (done > 0) { g.globalAlpha = done; text(g, word, x + 44, y + ch - 24, cw < 160 ? 12 : 13, SOFT); g.globalAlpha = 1; } } }); }

// analyse: ratings, one column per chord, sorted, averaged
if ($('means')) { const NS = 40, order = Array.from({length: NS}, (_, i) => i).sort((a, b) => rnd(a) - rnd(b)), slot = []; order.forEach((c, s) => { slot[c] = s; }); let lineAt = -1;
board('means', (g, w, h, t) => { const u = calm ? 9 : t % 12.5, fall = u / 2.4, sort = ease((u - 3.6) / 1.3), avg = ease((u - 5.6) / 1.1), l = 30, X = s => l + 8 + s * (w - l - 16) / (NS - 1), Y = v => h - 30 - (v - 1) / 6 * (h - 48), r = w < 500 ? 2 : 2.7;
  for (const v of [1, 3, 5, 7]) { g.fillStyle = LINE; g.fillRect(l, Y(v), w - l, 1); text(g, v, l - 12, Y(v), 13, SOFT, 400, 'right'); } text(g, 'Simulated ratings, one column per chord', l, h - 6, 13, SOFT, 400);
  CHORDS.forEach(([, m, e, d], c) => { const x = X(slot[c] + (c - slot[c]) * sort); for (let j = 0; j < 9; j++) { const q = ease((fall - rnd(c * 9 + j) * .75) * 4); if (q <= 0) continue; const v = Math.max(1, Math.min(7, Math.round(m + (rnd(c * 17 + j * 3) + rnd(c * 5 + j * 11) - 1) * 3.1))), jx = (rnd(j + c) - .5) * 5 * (1 - avg), jy = (rnd(j * 7 + c) - .5) * 14; g.globalAlpha = q * (1 - avg) * .55; g.fillStyle = d ? '#8a8a8f' : '#f9b233'; g.beginPath(); g.arc(x + jx, (Y(v) + jy) * (1 - avg) + Y(m) * avg - (1 - q) * 90, r, 0, 7); g.fill(); }
    if (avg) { g.globalAlpha = avg; g.fillStyle = GREY; g.fillRect(x - .75, Y(m + e * avg), 1.5, Y(m - e * avg) - Y(m + e * avg)); g.fillStyle = d ? INK : '#f9b233'; g.beginPath(); g.arc(x, Y(m), r * 1.5, 0, 7); g.fill(); } g.globalAlpha = 1; });
  const at = u < 2.8 ? 0 : u < 3.6 ? 1 : u < 5.6 ? 2 : 3; if (at !== lineAt) { lineAt = at; [...$('script').children].forEach((s, i) => s.classList.toggle('now', i === at)); } }, 9); }

// watch: everyone moves through the study
if ($('flow')) { const ST = ['Consent', 'Volume', 'Headphones', 'Ratings', 'About you', 'Finished'], SPAN = [1.2, 1.6, 2.2, 6, 1.4];
const RUN = Array.from({length: 40}, (_, i) => { let t = i * .36; const s = SPAN.map((d, j) => { const a = t; t += d * (.7 + rnd(i * 6 + j) * .8); return a; }); return {s: [...s, t], bad: (i + 1) % 8 === 0}; }), END = Math.max(...RUN.map(r => r.s[5])) + 3.5;
board('flow', (g, w, h, t) => { const u = calm ? 19 : (t + 8) % END, tall = w < 640, n = ST.length, here = ST.map(() => []), out = []; RUN.forEach((r, i) => { let k = -1; while (k < 5 && u >= r.s[k + 1]) k++; if (k < 0) return; if (r.bad && k > 2) { out.push(i); return; } here[k].push([i, r]); });
  const passed = ST.map((_, k) => here.slice(k).reduce((s, a) => s + a.length, 0)), px = 24, L = tall ? h - 86 : w - px * 2;
  ST.forEach((s, k) => { if (tall) { const y = 26 + k * L / n, cw = w - 130; text(g, s, 20, y, 14, INK, 600); text(g, passed[k], w - 20, y, 14, INK, 600, 'right'); box(g, 20, y + 14, w - 40, 3, 1.5, LINE); box(g, 20, y + 14, (w - 40) * passed[k] / 40, 3, 1.5, INK); const per = Math.floor((w - 40) / 16); here[k].forEach(([i, r], j) => { const row = Math.floor(j / per); if (row < 2 || k === 5) man(g, 28 + j % per * 16, y + 31 + row * 17, .72, C[i % 4]); }); }
    else { const cw = L / n, x = px + k * cw, size = cw < 130 ? 11 : 15; text(g, s, x, 36, size, INK, 600); text(g, passed[k], x + cw - 18, 36, size, INK, 600, 'right'); box(g, x, 54, cw - 18, 4, 2, LINE); box(g, x, 54, (cw - 18) * passed[k] / 40, 4, 2, INK); const per = Math.floor((cw - 18) / 21); here[k].forEach(([i, r], j) => { const nu = k < 5 ? u - r.s[k] : u - r.s[5], pop = nu < .35 ? Math.sin(nu / .35 * 3.14) * 9 : 0; man(g, x + 9 + j % per * 21, 88 + Math.floor(j / per) * 30 - pop, 1.05, C[i % 4]); }); } });
  const y = h - 26; box(g, tall ? 20 : px, y - 22, w - (tall ? 40 : 48), 1, 0, LINE); text(g, 'Screened out', tall ? 20 : px, y, 14, SOFT); out.forEach((i, j) => man(g, (tall ? 124 : px + 110) + j * 20, y - 1, .9, GREY)); text(g, passed[0] + ' started, ' + here[5].length + ' finished', w - (tall ? 20 : px), y, 14, SOFT, 400, 'right'); }, 13); }
}
