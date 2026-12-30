{
const {strings, $, calm, C, use, tone, wait, ease, rnd, man, box, text, board} = window.PN;

document.querySelectorAll('.hold').forEach(b => { b.onclick = () => { const on = b.closest('.press').classList.toggle('held'); b.setAttribute('aria-pressed', on); b.setAttribute('aria-label', on ? 'Play the moving list' : 'Pause the moving list'); }; });

// ---------- languages: the same page on three phones
const LK = Object.keys(PAGES).filter(k => k !== 'en'), self = k => { try { return new Intl.DisplayNames([k], {type: 'language'}).of(k); } catch { return k; } }, eng = new Intl.DisplayNames(['en'], {type: 'language'}), RTL = ['ar', 'he', 'ur'];
const LOOK = ['ja', 'am', 'ar', 'hi', 'ko', 'sat', 'km', 'ta', 'el', 'th', 'he', 'my', 'zh', 'bn', 'ru', 'kn', 'ur', 'te', 'sw', 'vi', 'de'].filter(k => LK.includes(k));
$('phones').innerHTML = [0, 1, 2].map(() => '<div class="phone"><div class="screen"></div></div>').join(''); const screens = [...document.querySelectorAll('.screen')], cur = [0, 1, 2];
const showPage = (s, k) => { const [q, next, play] = PAGES[k]; s.innerHTML = `<small>${eng.of(k)}</small><div lang="${k}" dir="${RTL.includes(k) ? 'rtl' : 'ltr'}"><p>${q}</p><span class="listen"><svg viewBox="0 0 10 10"><path d="M2 1v8l7-4z"/></svg>${play}</span><div class="opts"><b>1</b><b>2</b><b>3</b></div><span class="go">${next}</span></div>`; };
const codes = () => { $('codes').textContent = cur.slice(0, innerWidth > 640 ? 3 : 2).map(i => LOOK[i]).join(' '); }; screens.forEach((s, i) => showPage(s, LOOK[i])); codes();
if (!calm) { let on = false, k = 0; new IntersectionObserver(([e]) => { on = e.isIntersecting; }, {threshold: .2}).observe($('phones')); setInterval(async () => { if (!on) return; const i = k++ % 3; cur[i] = (cur[i] + 3) % LOOK.length; screens[i].classList.add('swap'); await wait(260); showPage(screens[i], LOOK[cur[i]]); screens[i].classList.remove('swap'); codes(); }, 1500); }

// ---------- recruiters: who each one brings
{ const who = (x, y, k, c, d) => `<g style="--d:${d.toFixed(2)}s"><path transform="translate(${x} ${y}) scale(${k})" fill="${c}" d="M0-33a8.5 8.5 0 1 1 0 17a8.5 8.5 0 1 1 0-17zM-12-3C-12-11-8-16 0-16S12-11 12-3Q12 0 9 0H-9Q-12 0-12-3z"/></g>`, row = n => Array.from({length: n}, (_, i) => i), GREYS = 'var(--line)';
  const ART = {
    prolific: row(3).map(i => who(80 + i * 70, 160, 1.9, C[(i + 1) % 4], i * .12) + `<g style="--d:${.5 + i * .12}s"><circle cx="${101 + i * 70}" cy="100" r="11" fill="var(--ink)"/><path d="M${96 + i * 70} 100l4 4 6-8" fill="none" stroke="var(--on-ink)" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/></g>`).join(''),
    cint: row(66).map(i => who(25 + i % 11 * 25, 47 + Math.floor(i / 11) * 34, .78, C[(i * 7 + Math.floor(i / 11) * 2) % 4], (i % 11 + Math.floor(i / 11)) * .035)).join(''),
    lab: `<path d="M62 190V96a12 12 0 0 1 5-9.7L143 38a12 12 0 0 1 14 0l76 48.3a12 12 0 0 1 5 9.7V190a10 10 0 0 1-10 10H72a10 10 0 0 1-10-10z" fill="var(--page)" stroke="var(--ink)" stroke-width="2.5"/>` + row(4).map(i => who(94 + i * 37.5, 180, 1.25, C[i], .1 + i * .1)).join(''),
    link: `<rect x="50" y="54" width="200" height="42" rx="21" fill="var(--ink)"/><text x="150" y="80" text-anchor="middle" fill="var(--on-ink)" font-size="15" font-weight="500">study.your-lab.org</text>` + row(3).map(i => `<path d="M150 98C150 118 ${75 + i * 75} 106 ${75 + i * 75} 126" fill="none" stroke="${GREYS}" stroke-width="2"/>` + who(75 + i * 75, 186, 1.5, C[(i + 2) % 4], .15 + i * .15)).join('')};
  const io = new IntersectionObserver(es => es.forEach(e => { if (e.isIntersecting) { e.target.classList.add('on'); io.unobserve(e.target); } }), {threshold: .3});
  document.querySelectorAll('.pool').forEach(b => { b.innerHTML = `<svg viewBox="0 0 300 240">${ART[b.dataset.pool]}</svg>`; io.observe(b); }); }

// ---------- audits: photos of the real pages
const AUDITS = [['How pleasant is a chord?', 'chords', 'One person at a time rates 40 chords.', [['Simulated run', '35 of 40 finished'], ['Load test', 'No errors in 4,154 requests'], ['Participants needed', '140'], ['Still open', 'Consent text, pilot data']], 'chord-pleasantness/'], ['Personality and the prisoner’s dilemma', 'dilemma', 'Two people play ten rounds, live, for a bonus.', [['Simulated run', '19 pairs finished'], ['Load test', '40 bots, no errors'], ['Participants planned', '400'], ['Estimated cost', '£966']], 'prisoners-dilemma/']];
$('auditlist').innerHTML = AUDITS.map(([t, img, say, d, u], i) => `<article><a class="window" href="${AUDITS_URL + u}" tabindex="-1" aria-hidden="true"><span class="url">${(AUDITS_URL + u).replace('https://', '').replace(/\/$/, '')}</span><img src="${HOME}img/audit-${img}.webp" width="620" height="520" alt="" loading="lazy"></a><p class="tag">Real audit, ${i + 1} of ${AUDITS.length}</p><h3>${t}</h3><p class="what">${say}</p><dl>${d.map(([a, b]) => `<div><dt>${a}</dt><dd>${b}</dd></div>`).join('')}</dl><a class="btn" href="${AUDITS_URL + u}">Open this audit</a></article>`).join('');

// ---------- rows to swipe on a phone: dots show which card is in view
document.querySelectorAll('.pair,.three,.audits,.ways').forEach(row => { const cards = [...row.children], pips = document.createElement('div'); pips.className = 'pips'; pips.setAttribute('aria-hidden', true); pips.innerHTML = cards.map((_, i) => `<i${i ? '' : ' class="on"'}></i>`).join(''); row.after(pips);
  row.addEventListener('scroll', () => { const at = row.scrollLeft > row.scrollWidth - row.clientWidth - 4 ? cards.length - 1 : Math.round(row.scrollLeft / (cards[1].offsetLeft - cards[0].offsetLeft)); [...pips.children].forEach((p, i) => p.classList.toggle('on', i === at)); }, {passive: true}); });

// ---------- papers
{ const FEW = 6, sift = $('sift'), pick = {field: '', venue: ''}; let open = false;
  const has = {field: (p, v) => p.disciplines.includes(v), venue: (p, v) => p.venue === v}, fits = (p, but) => Object.keys(pick).every(k => k === but || !pick[k] || has[k](p, pick[k]));
  const every = {field: [...new Set(PAPERS.flatMap(p => p.disciplines))].sort(), venue: [...new Set(PAPERS.map(p => p.venue))].sort((a, b) => a.localeCompare(b))};
  const names = a => { const last = a.map(n => n[1]); return last.length > 3 ? `${last[0]}, ${last[1]} … ${last.at(-1)}` : last.join(', '); };
  const draw = () => { const hit = PAPERS.filter(p => fits(p)), few = hit.length > FEW + 3, some = open || !few ? hit : hit.slice(0, FEW), on = Object.values(pick).some(Boolean);
    for (const k in every) { const left = PAPERS.filter(p => fits(p, k)); sift[k].innerHTML = `<option value="">All</option>` + every[k].map(v => [v, left.filter(p => has[k](p, v)).length]).filter(([v, n]) => n || v === pick[k]).map(([v, n]) => `<option value="${v}">${v} (${n})</option>`).join(''); sift[k].value = pick[k]; sift[k].parentElement.classList.toggle('on', !!pick[k]); }
    $('tally').innerHTML = `${hit.length} ${hit.length === 1 ? 'paper' : 'papers'}${on ? ' <button type="button">Clear filters</button>' : ''}`; if (on) $('tally').lastChild.onclick = () => { for (const k in pick) pick[k] = ''; open = false; draw(); sift.field.focus(); };
    $('papers').innerHTML = some.map(p => `<li><a href="${p.url}"><b>${p.title}</b><span>${names(p.authors)}</span><span>${p.venue}, ${p.year}</span></a></li>`).join(''); $('more').hidden = !few; $('more').textContent = open ? 'Show fewer' : `Show all ${hit.length}`; };
  sift.onchange = e => { pick[e.target.name] = e.target.value; open = false; draw(); }; sift.onsubmit = e => e.preventDefault(); $('more').onclick = () => { open = !open; draw(); if (!open) $('sift').scrollIntoView({block: 'center'}); }; draw(); }
$('copy').onclick = async () => { try { await navigator.clipboard.writeText($('cmd').textContent); $('copy').textContent = 'Copied'; } catch { getSelection().selectAllChildren($('cmd')); $('copy').textContent = 'Selected'; } setTimeout(() => { $('copy').textContent = 'Copy'; }, 1600); };
}
