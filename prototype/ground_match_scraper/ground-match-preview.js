// Experiment: display a private, manually imported report without any network
// requests, localStorage writes or Firebase changes.
const DATE_FORMAT = new Intl.DateTimeFormat('de-DE', {
  timeZone: 'Europe/Berlin', weekday: 'short', day: '2-digit', month: '2-digit', year: 'numeric'
});
const TIME_FORMAT = new Intl.DateTimeFormat('de-DE', {
  timeZone: 'Europe/Berlin', hour: '2-digit', minute: '2-digit', hourCycle: 'h23'
});
const MAX_FILE = 5 * 1024 * 1024;

export function safeMatchUrl(raw) {
  try {
    const url = new URL(raw);
    if (url.protocol === 'https:' && ['www.fussball.de', 'fussball.de'].includes(url.hostname)
        && !url.username && !url.password && !url.port && url.pathname.startsWith('/spiel/')
        && /\/-\/spiel\/[A-Za-z0-9]+(?:\/|$)/.test(url.pathname)) return url.href;
  } catch {}
  return null;
}

function readMatch(raw) {
  if (!raw || typeof raw !== 'object') return null;
  const {id, kickoff, home, away, category, competition, url} = raw;
  if (![id, kickoff, home, away, category, competition, url].every(x => typeof x === 'string')) return null;
  if (!/^[\w-]{1,100}$/.test(id) || !/(?:Z|[+-]\d{2}:\d{2})$/.test(kickoff)) return null;
  const time = Date.parse(kickoff), link = safeMatchUrl(url);
  if (!Number.isFinite(time) || !link || !home.trim() || !away.trim()) return null;
  return {id, kickoff, time, home: home.slice(0, 200), away: away.slice(0, 200),
          category: category.slice(0, 100), competition: competition.slice(0, 150), url: link};
}

export function parseReport(raw) {
  if (!raw || raw.schema_version !== 1 || !raw.grounds || typeof raw.grounds !== 'object'
      || Array.isArray(raw.grounds) || raw.complete !== false) {
    throw new Error('Das ist kein unterstützter Spielplan-Prototyp-Bericht.');
  }
  const timestamp = Date.parse(raw.checked_at);
  if (!Number.isFinite(timestamp)) throw new Error('Im Bericht fehlt der Datenstand.');
  const grounds = new Map();
  let total = 0;
  for (const [id, list] of Object.entries(raw.grounds)) {
    if (!/^[\w-]{1,100}$/.test(id) || !Array.isArray(list)) throw new Error('Ungültige Grounddaten im Bericht.');
    const matches = [];
    for (const rawMatch of list) {
      const match = readMatch(rawMatch);
      if (!match || rawMatch.assignment?.ground_id !== id || rawMatch.assignment?.status !== 'matched') {
        throw new Error('Ungültige oder nicht bestätigte Spielzuordnung.');
      }
      matches.push(match);
      total++;
    }
    grounds.set(id, matches);
  }
  return {timestamp, complete: false, grounds, total};
}

export function upcomingMatches(report, groundID, now = Date.now()) {
  const deduped = new Map();
  for (const item of report?.grounds.get(groundID) || []) {
    if (item.time > now && !deduped.has(item.id)) deduped.set(item.id, item);
  }
  return [...deduped.values()].sort((a, b) => a.time - b.time).slice(0, 5);
}

let report = null;
let expanded = false;
let current = null;
let error = '';
let importVersion = 0;

function element(tag, className, value) {
  const el = document.createElement(tag);
  if (className) el.className = className;
  if (value !== undefined) el.textContent = value;
  return el;
}

function render() {
  if (!current) return;
  const {container, ground} = current;
  container.replaceChildren();
  container.hidden = !!ground.ab;
  if (ground.ab) return;
  const toggle = element('button', 'gh-next-toggle', 'Nächste Spiele in diesem Ground');
  toggle.type = 'button';
  toggle.setAttribute('aria-expanded', String(expanded));
  toggle.setAttribute('aria-controls', 'gh-next-panel');
  toggle.addEventListener('click', () => {
    expanded = !expanded;
    render();
    container.querySelector('.gh-next-toggle')?.focus();
  });
  container.append(toggle);
  if (!expanded) return;
  const panel = element('section', 'gh-next-panel');
  panel.id = 'gh-next-panel';
  panel.setAttribute('aria-label', 'Nächste Spiele');
  const message = element('p', 'gh-next-caption');
  if (report) {
    message.textContent = 'Importierte Stichprobe · Stand ' + DATE_FORMAT.format(report.timestamp)
      + ', ' + TIME_FORMAT.format(report.timestamp) + ' Uhr · Nicht vollständig';
  } else {
    message.textContent = 'Noch keine Spieldaten geladen. Importiere einen lokalen Spielplanbericht.';
  }
  panel.append(message);
  if (report) {
    const matches = upcomingMatches(report, ground.id);
    if (!matches.length) {
      panel.append(element('p', 'gh-next-caption', 'Keine kommenden Spiele in dieser Stichprobe. Das bedeutet nicht, dass hier keine Spiele stattfinden.'));
    } else {
      const list = element('ul', 'gh-next-list');
      for (const match of matches) {
        const row = element('li', 'gh-next-row');
        const date = element('div', 'gh-next-date');
        date.append(element('strong', '', DATE_FORMAT.format(match.time)),
                    element('span', '', TIME_FORMAT.format(match.time) + ' Uhr'));
        const details = element('div', 'gh-next-teams');
        details.append(element('strong', '', match.home),
                       element('span', '', '– ' + match.away),
                       element('small', 'gh-next-caption', [match.category, match.competition].filter(Boolean).join(' · ')));
        const link = element('a', 'gh-next-link', 'Zum Spiel ↗');
        link.href = match.url; link.target = '_blank'; link.rel = 'noopener noreferrer';
        details.append(link);
        row.append(date, details);
        list.append(row);
      }
      panel.append(list);
    }
  }
  const controls = element('div', 'gh-next-controls');
  const label = element('label', 'gh-next-import', report ? 'Anderen Bericht laden' : 'Spielplanbericht laden');
  const input = element('input');
  input.type = 'file'; input.accept = '.json,application/json';
  input.setAttribute('aria-label', 'Lokalen Spielplanbericht laden');
  input.addEventListener('change', async () => {
    const file = input.files?.[0];
    if (!file) return;
    const version = ++importVersion;
    try {
      if (file.size > MAX_FILE) throw new Error('Der Bericht ist größer als 5 MB.');
      const next = parseReport(JSON.parse(await file.text()));
      if (version !== importVersion) return;
      report = next;
      error = '';
    } catch (e) {
      if (version !== importVersion) return;
      error = 'Import nicht möglich: ' + e.message;
    }
    render();
  });
  label.append(input);
  controls.append(label);
  if (report) {
    const clear = element('button', 'gh-next-clear', 'Bericht entfernen');
    clear.type = 'button';
    clear.addEventListener('click', () => { importVersion++; report = null; error = ''; render(); });
    controls.append(clear);
  }
  panel.append(controls);
  if (error) {
    const alert = element('p', 'gh-next-error', error);
    alert.setAttribute('role', 'alert'); panel.append(alert);
  }
  container.append(panel);
}

export function renderGroundMatches(container, ground) {
  if (!container) return;
  if (current?.ground.id !== ground.id) { expanded = false; error = ''; }
  current = {container, ground};
  render();
}

// Forget an imported report if authentication changes or the user signs out.
export function resetGroundMatches() {
  current?.container.replaceChildren();
  importVersion++;
  report = null;
  expanded = false;
  error = '';
  current = null;
}
