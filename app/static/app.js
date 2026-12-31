// Three jobs: keep work moving while a page is open, refresh when something changes, and show documents beside the case.
const $ = (s, el = document) => el.querySelector(s);

// --- documents ---
const viewer = $('#viewer');
async function open(b) {
  const d = b.dataset, quote = encodeURIComponent(d.quote || '');
  const url = d.mail ? `/mail/${d.mail}?quote=${quote}` : `/doc/${d.doc}?page=${d.page || 1}&quote=${quote}`;
  const r = await fetch(url);
  viewer.innerHTML = r.ok ? await r.text() : '<p class="notice bad">This document could not be opened.</p>';
  document.querySelectorAll('.tabs button').forEach((t) => t.toggleAttribute('aria-current', d.mail ? t.dataset.mail === d.mail : t.dataset.doc === d.doc));
  document.querySelectorAll('.src.open').forEach((x) => x.classList.remove('open'));
  if (b.classList.contains('src')) b.classList.add('open');
  const hit = $('.hl, mark, .hit', viewer), img = $('img', viewer);
  const show = () => hit?.scrollIntoView({ block: 'center', inline: 'nearest' });
  if (img && !img.complete) img.addEventListener('load', show); else show();
  if (b.classList.contains('src') && matchMedia('(max-width: 1000px)').matches) viewer.scrollIntoView({ behavior: 'smooth' });
}
document.addEventListener('click', (e) => {
  const b = e.target.closest('[data-doc], [data-mail]');
  if (b && viewer) open(b);
  if (e.target.matches('[data-print]')) print();
});
if (viewer) open($('.tabs button:nth-child(2)') || $('.tabs button'));

// --- next action: one form open at a time, always at the top ---
const next = $('#next');
next?.addEventListener('click', (e) => {
  const b = e.target.closest('[data-open]');
  if (!b) return;
  const show = b.getAttribute('aria-expanded') !== 'true';
  next.querySelectorAll('[data-open]').forEach((x) => {
    const on = show && x === b;
    x.setAttribute('aria-expanded', on);
    document.getElementById(`do-${x.dataset.open}`).hidden = !on;
  });
  next.classList.toggle('open', show);
  if (show) { next.scrollIntoView({ block: 'start' }); $('input:not([type=hidden]):not(:disabled), select, textarea', document.getElementById(`do-${b.dataset.open}`))?.focus({ preventScroll: true }); }
});

// --- forms ---
let typing = false;
document.addEventListener('input', (e) => {
  if (e.target.matches('[data-all]')) document.querySelectorAll('input[name=keys]').forEach((x) => { x.checked = e.target.checked; });
  else if (e.target.form) typing = true;
});
document.addEventListener('submit', (e) => {
  typing = false;
  // Wait a moment so that the pressed button's own value is still sent.
  setTimeout(() => e.target.querySelectorAll('button').forEach((b) => { b.disabled = true; }), 0);
});
addEventListener('pageshow', () => document.querySelectorAll('form button').forEach((b) => { b.disabled = false; }));

// --- live updates ---
if ('signedIn' in document.body.dataset) {
  const live = $('#live');
  const sleep = (s) => new Promise((r) => setTimeout(r, s * 1000));
  let seen;
  const changed = (v) => {
    if (v === undefined) return;
    if (seen === undefined) { seen = v; return; }
    if (v === seen) return;
    seen = v;
    if (typing || document.querySelector('details.act[open], .next.open')) { live.textContent = 'Something changed. Reload when you have finished writing.'; live.classList.remove('bad'); live.hidden = false; }
    else if (document.querySelector('[data-live], .working') || ['/work', '/held', '/admin/quality', '/insights'].includes(location.pathname)) { sessionStorage.scroll = scrollY; location.reload(); }
  };
  if (sessionStorage.scroll) { scrollTo(0, +sessionStorage.scroll); sessionStorage.removeItem('scroll'); }
  (async () => { // do the work, one piece at a time
    for (;;) {
      if (!document.hidden) {
        try {
          const r = await fetch('/api/tick', { method: 'POST' });
          if (r.status === 401) { location.href = '/'; return; }
          const t = await r.json();
          if (t.note) { live.textContent = t.note; live.classList.add('bad'); live.hidden = false; } else if (live.classList.contains('bad')) live.hidden = true;
          changed(t.version);
          if (t.did === 'worked') continue;
        } catch { /* offline, or the page is closing: try again below */ }
      }
      await sleep(10);
    }
  })();
  (async () => { for (;;) { await sleep(5); if (!document.hidden) try { changed((await (await fetch('/api/version')).json()).version); } catch { /* as above */ } } })();
}

for (const box of document.querySelectorAll('[data-filter]')) box.addEventListener('input', () => {
  const want = box.value.trim().toLowerCase();
  for (const row of document.querySelectorAll(box.dataset.filter)) row.hidden = !row.textContent.toLowerCase().includes(want);
  for (const part of document.querySelectorAll('section[id]')) part.hidden = !part.querySelector('tr:not([hidden])');
});
