// "Nächste Spiele" across all grounds that pass the filters: shows saved
// lookups and can, on a button press, look up the filtered grounds in a row.
const TZ = 'Europe/Berlin';
const DAY = new Intl.DateTimeFormat('en-CA', {timeZone: TZ, year: 'numeric', month: '2-digit', day: '2-digit'});
const HEAD = new Intl.DateTimeFormat('de-DE', {timeZone: 'UTC', weekday: 'long', day: 'numeric', month: 'long', year: 'numeric'});
const TIME = new Intl.DateTimeFormat('de-DE', {timeZone: TZ, hour: '2-digit', minute: '2-digit', hourCycle: 'h23'});
const RANGES = [['we', 'Dieses Wochenende'], ['next', 'Nächstes Wochenende'], ['30', '30 Tage'], ['all', 'Alle Termine']];
let range = 'all';
let expanded = false;
let perGround = true;          // only the next match of each ground
let showIdle = false;
try { perGround = localStorage.getItem('gh_per_ground') !== '0'; } catch {}
const PER_RUN = 40;            // grounds per button press
const FRESH_MS = 24 * 36e5;    // looked up within a day: not requested again
// Empty lookups before this moment only covered nine weeks: worth repeating.
const SEASON_SINCE = Date.parse('2026-12-23T13:00:00Z');
let job = null;                // running batch {i, total, name}
let outcome = '';

const addDays = (day, n) => new Date(Date.parse(day + 'T00:00:00Z') + n * 864e5).toISOString().slice(0, 10);

// Friday to Sunday. From Friday on, "this weekend" is the running one.
export function rangeDays(kind, now = Date.now()) {
  const today = DAY.format(now);
  if (kind === 'all') return [today, '9999-12-31'];
  if (kind === '30') return [today, addDays(today, 30)];
  const weekday = (new Date(today + 'T00:00:00Z').getUTCDay() + 6) % 7; // Mo=0
  const friday = addDays(today, 4 - weekday);
  return kind === 'next' ? [addDays(friday, 7), addDays(friday, 9)] : [friday, addDays(friday, 2)];
}

function el(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined) node.textContent = text;
  return node;
}

// saved: Map ground ID -> {timestamp, matches}; ground(id) returns the ground
// if it passes the current filters; visited(id) marks grounds already done.
// all(): grounds that pass the filters; run/stop: batch lookup.
export function renderOverview(container, options) {
  const {saved, ground, visited, open, all: selection, run, stop} = options;
  if (!container) return;
  container.replaceChildren();
  const chosen = selection();
  container.hidden = !saved.size && !chosen.length;
  if (container.hidden) return;
  const again = () => renderOverview(container, options);
  const now = Date.now();
  const rows = new Map();
  let oldest = Infinity, grounds = 0;
  for (const [id, {timestamp, matches}] of saved) {
    const g = ground(id);
    if (!g) continue;
    grounds++;
    oldest = Math.min(oldest, timestamp);
    for (const m of matches) if (m.time > now && !rows.has(m.id)) rows.set(m.id, {...m, g, day: DAY.format(m.time)});
  }
  const all = [...rows.values()].sort((a, b) => a.time - b.time);
  const [from, to] = rangeDays(range, now);
  const inRange = all.filter(m => m.day >= from && m.day <= to);
  const count = new Map();
  for (const m of inRange) count.set(m.g.id, (count.get(m.g.id) || 0) + 1);
  const listed = new Set();
  const shown = !perGround ? inRange : inRange.filter(m => !listed.has(m.g.id) && listed.add(m.g.id));

  const toggle = el('button', 'gh-next-toggle', 'Nächste Spiele der angezeigten Grounds');
  toggle.type = 'button';
  toggle.setAttribute('aria-expanded', String(expanded));
  toggle.onclick = () => { expanded = !expanded; again(); };
  container.append(toggle);
  if (!expanded) return;

  const panel = el('section', 'gh-next-panel');
  panel.append(batchBox(chosen, saved, run, stop, again, now));
  const tabs = el('div', 'tabs');
  for (const [key, label] of RANGES) {
    const b = el('button', key === range ? 'on' : '', label);
    b.type = 'button';
    b.onclick = () => { range = key; again(); };
    tabs.append(b);
  }
  panel.append(tabs);
  const modes = el('div', 'tabs');
  for (const [value, label] of [[true, 'Nur nächstes Spiel je Ground'], [false, 'Alle Spiele']]) {
    const b = el('button', value === perGround ? 'on' : '', label);
    b.type = 'button';
    b.setAttribute('aria-pressed', String(value === perGround));
    b.onclick = () => {
      perGround = value;
      try { localStorage.setItem('gh_per_ground', value ? '1' : '0'); } catch {}
      again();
    };
    modes.append(b);
  }
  panel.append(modes);
  if (!shown.length) {
    const later = all.find(m => m.day > to);
    panel.append(el('p', 'gh-next-caption', 'Keine gespeicherten Spiele in diesem Zeitraum.'
      + (later ? ' Danach geht es weiter am ' + HEAD.format(Date.parse(later.day + 'T00:00:00Z')) + '.' : '')));
  }
  let day = '', list;
  for (const m of shown) {
    if (m.day !== day) {
      day = m.day;
      panel.append(el('h4', 'gh-over-day', HEAD.format(Date.parse(day + 'T00:00:00Z'))));
      list = el('ul', 'gh-next-list');
      panel.append(list);
    }
    const row = el('li', 'gh-next-row gh-over-row');
    const time = el('div', 'gh-next-date');
    time.append(el('strong', '', TIME.format(m.time)));
    const info = el('div', 'gh-next-teams');
    const place = el('button', 'gh-over-ground' + (visited(m.g.id) ? ' done' : ''),
      (visited(m.g.id) ? '✓ ' : '') + m.g.n + ' · ' + m.g.st);
    place.type = 'button';
    place.onclick = () => open(m.g.id);
    info.append(el('strong', '', m.home + ' – ' + m.away),
      el('small', 'gh-next-caption', [m.category, m.competition].filter(Boolean).join(' · ')), place, links(m));
    const more = count.get(m.g.id) - 1;
    if (perGround && more) info.append(el('small', 'gh-next-caption', more === 1 ? '+ 1 weiteres Spiel hier' : `+ ${more} weitere Spiele hier`));
    row.append(time, info);
    list.append(row);
  }
  const busy = new Set(all.map(m => m.g.id));
  const idle = [...saved.keys()].map(ground).filter(g => g && !busy.has(g.id)).sort((a, b) => a.n.localeCompare(b.n, 'de'));
  if (idle.length) {
    const box = el('details', 'gh-over-idle');
    box.open = showIdle;
    box.ontoggle = () => { showIdle = box.open; };
    box.append(el('summary', '', `Ohne gefundenes Spiel (${idle.length})`));
    for (const g of idle) {
      const b = el('button', 'gh-over-ground' + (visited(g.id) ? ' done' : ''), (visited(g.id) ? '✓ ' : '') + g.n + ' · ' + g.st);
      b.type = 'button';
      b.onclick = () => open(g.id);
      box.append(b);
    }
    panel.append(box);
  }
  panel.append(el('p', 'gh-next-caption', grounds
    ? `Aus ${grounds} ${grounds === 1 ? 'Ground' : 'Grounds'}, die du schon abgefragt hast · ältester Stand ${new Intl.DateTimeFormat('de-DE', {timeZone: TZ, day: 'numeric', month: 'numeric'}).format(oldest)} · Filter gelten auch hier.`
    : 'Kein abgefragter Ground passt zu den aktuellen Filtern.'));
  container.append(panel);
}

function links(m) {
  const box = el('div', 'gh-over-links');
  for (const [label, url] of [['fussball.de ↗', m.url],
    ['Google Maps ↗', m.g.ll && `https://www.google.com/maps/search/?api=1&query=${m.g.ll[0]},${m.g.ll[1]}`],
    ['Europlan ↗', /^https?:\/\//.test(m.g.url || '') && m.g.url]]) {
    if (!url) continue;
    const a = el('a', 'gh-next-link', label);
    a.href = url; a.target = '_blank'; a.rel = 'noopener noreferrer';
    box.append(a);
  }
  return box;
}

function batchBox(chosen, saved, run, stop, again, now) {
  const box = el('div', 'gh-batch');
  if (job) {
    const status = el('p', 'gh-next-caption', `${job.i + 1} von ${job.total} · ${job.name}`);
    status.setAttribute('role', 'status');
    const bar = el('progress', 'gh-batch-bar');
    bar.max = job.total; bar.value = job.i;
    const halt = el('button', 'gh-next-clear', 'Stoppen');
    halt.type = 'button';
    halt.onclick = stop;
    box.append(status, bar, halt);
    return box;
  }
  const isFresh = s => s && now - s.timestamp < FRESH_MS && (s.matches.length || s.timestamp >= SEASON_SINCE);
  const due = chosen.filter(g => !isFresh(saved.get(g.id)))
    .sort((a, b) => (saved.get(a.id)?.timestamp || 0) - (saved.get(b.id)?.timestamp || 0) || a.n.localeCompare(b.n, 'de'));
  const next = due.slice(0, PER_RUN), grounds = n => n === 1 ? '1 Ground' : n + ' Grounds';
  if (next.length) {
    const start = el('button', 'gh-next-clear gh-batch-start', next.length < due.length
      ? `Spiele für ${next.length} von ${due.length} Grounds abrufen` : `Spiele für ${grounds(next.length)} abrufen`);
    start.type = 'button';
    start.onclick = async () => {
      range = 'all'; outcome = '';
      job = {i: 0, total: next.length, name: next[0].n};
      again();
      const r = await run(next, (i, g) => { job = {i, total: next.length, name: g.n}; again(); });
      job = null;
      outcome = [r.error || (r.stopped ? 'Gestoppt.' : 'Fertig.'), `${grounds(r.done)} abgerufen`,
        r.noClub ? `${r.noClub} ohne aktiven Verein` : '', r.failed ? `${r.failed} fehlgeschlagen` : ''].filter(Boolean).join(' · ').replace('. ·', '.');
      again();
    };
    box.append(start);
  }
  const fresh = chosen.length - due.length;
  const hints = [outcome, fresh ? `${grounds(fresh)} in den letzten 24 Stunden abgefragt` : '',
    next.length ? 'Auswahl über Suche und Filter ändern' : ''].filter(Boolean);
  if (hints.length) box.append(el('p', 'gh-next-caption', hints.join(' · ')));
  return box;
}
