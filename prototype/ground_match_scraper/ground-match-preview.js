// Ground match preview and optional explicitly configured private live lookup.
// No play schedules are stored in localStorage or sent to Firebase.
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
  return {timestamp, complete: false, grounds, total, mode: raw.mode === "live" ? "live" : "import",
          warnings: Array.isArray(raw.warnings) ? raw.warnings.filter(x=>typeof x==="string").slice(0,5) : [],
          coverage: raw.coverage && typeof raw.coverage==="object" ? raw.coverage : null};
}

export function upcomingMatches(report, groundID, now = Date.now()) {
  const deduped = new Map();
  for (const item of report?.grounds.get(groundID) || []) {
    // Also protect against stale reports from outside the supported age groups.
    if (!['herren','frauen','a-junioren','a-juniorinnen','u19'].includes(item.category.trim().toLowerCase())) continue;
    if (item.time > now && !deduped.has(item.id)) deduped.set(item.id, item);
  }
  return [...deduped.values()].sort((a, b) => a.time - b.time).slice(0, 5);
}

let report = null;
let expanded = false;
let current = null;
let error = '';
let importVersion = 0;
const LIVE_CACHE_MS = 30 * 60 * 1000;
let liveSettings = null;
const liveCache = new Map();
let liveRequest = null;
let liveError = "";
let liveNotice = "";

export function configureLiveLookup(endpoint, tokenProvider) {
  // Endpoint is a deployment setting, never an address from a report or
  // arbitrary user input. Tokens are transmitted only to the reviewed URL.
  if (!endpoint) { liveSettings = null; return; }
  const url = new URL(endpoint);
  if (url.protocol !== 'https:' || !url.hostname.endsWith('.vercel.app') ||
      url.username || url.password || url.port || url.search || url.hash ||
      url.pathname !== '/api/upcoming' || typeof tokenProvider !== 'function') {
    throw new Error('Ungültiger Live-Suchdienst');
  }
  liveSettings = {endpoint: url.href, tokenProvider};
}

function cachedLive(id) {
  const cached = liveCache.get(id);
  if (!cached || Date.now() - cached.received >= LIVE_CACHE_MS) return null;
  return cached.report;
}

function stopLive() {
  const request = liveRequest;
  liveRequest = null;
  request?.controller.abort();
}

async function requestLive() {
  if (!current || !liveSettings || current.ground.ab) return;
  const id = current.ground.id;
  if (cachedLive(id) || liveRequest?.id === id) return;
  stopLive();
  const controller = new AbortController();
  const request = {id, controller};
  liveRequest = request;
  liveError = '';
  liveNotice = '';
  render();
  const timer = setTimeout(()=>controller.abort(), 55000);
  try {
    const token = await liveSettings.tokenProvider();
    if (liveRequest !== request) return;
    if (!token) throw new Error('Bitte zuerst anmelden.');
    const url = new URL(liveSettings.endpoint);
    url.searchParams.set('ground', id);
    const call = async (target) => {
      const response = await fetch(target.href, {headers:{Authorization:'Bearer '+token},
        signal: controller.signal, cache:'no-store', credentials:'omit', redirect:'error'});
      let body;
      try { body = await response.json(); } catch { throw new Error('Spielplansuche nicht verfügbar.'); }
      if (!response.ok) throw new Error(typeof body?.error === 'string' ? body.error : 'Spielplansuche fehlgeschlagen.');
      return body;
    };
    const check = new URL(url.href);
    check.searchParams.set('check','1');
    const status = await call(check);
    if (liveRequest !== request) return;
    if (status?.schema_version !== 1 || status.mode !== 'connection-check' ||
        status.authenticated !== true || typeof status.live_enabled !== 'boolean' ||
        typeof status.ground_configured !== 'boolean') throw new Error('Unerwartete Antwort des Spielplandienstes.');
    if (!status.live_enabled) {
      liveNotice = 'Verbindung erfolgreich. Deine Anmeldung wurde bestätigt. Die Spielplansuche ist noch deaktiviert.';
      if (!status.ground_configured) liveNotice += ' Für diesen Ground fehlt außerdem die Vereinszuordnung.';
      return;
    }
    if (!status.ground_configured) {
      liveNotice = 'Verbindung erfolgreich. Für diesen Ground fehlt noch die Vereinszuordnung.';
      return;
    }
    const next = parseReport(await call(url));
    if (next.mode !== 'live' || !next.grounds.has(id) || [...next.grounds.keys()].some(k=>k!==id)) {
      throw new Error('Unerwartete Antwort des Spielplandienstes.');
    }
    if (liveRequest !== request) return;
    // Do not cache a complete fetch failure as an empty schedule.
    if (next.coverage?.pages > 0) liveCache.set(id, {report:next, received:Date.now()});
    else liveError = next.warnings[0] || 'Keine Spielplanseite abrufbar.';
    if (liveCache.size > 32) liveCache.delete(liveCache.keys().next().value);
  } catch(e) {
    if (liveRequest === request) liveError = e.name === 'AbortError' ? 'Zeitlimit erreicht. Bitte erneut versuchen.' : String(e.message || e).slice(0,240);
  } finally {
    clearTimeout(timer);
    if (liveRequest === request) { liveRequest = null; render(); }
  }
}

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
    if (expanded && liveSettings && !cachedLive(ground.id)) requestLive();
  });
  container.append(toggle);
  if (!expanded) return;
  const panel = element('section', 'gh-next-panel');
  panel.id = 'gh-next-panel';
  panel.setAttribute('aria-label', 'Nächste Spiele');
  const foundLive = cachedLive(ground.id);
  const showing = foundLive || report;
  const message = element('p', 'gh-next-caption');
  if (showing) {
    message.textContent = (foundLive ? 'Spielplansuche' : 'Importierte Stichprobe') + ' · Stand ' + DATE_FORMAT.format(showing.timestamp)
      + ', ' + TIME_FORMAT.format(showing.timestamp) + ' Uhr · Nicht vollständig';
  } else if (liveSettings) {
    message.textContent = 'Herren, Frauen und U19 · Liga- und Pokalspiele auf Knopfdruck.';
  } else {
    message.textContent = 'Noch keine Spieldaten geladen. Importiere einen lokalen Spielplanbericht.';
  }
  panel.append(message);
  if (liveRequest?.id === ground.id) {
    const loading = element('p','gh-next-caption','Vereinspläne und Pokalspiele werden geprüft …');
    loading.setAttribute('role','status');
    panel.append(loading);
  }
  if (liveNotice) {
    const status = element('p','gh-next-caption',liveNotice);
    status.setAttribute('role','status'); panel.append(status);
  }
  if (showing) {
    const matches = upcomingMatches(showing, ground.id);
    if (!matches.length) {
      panel.append(element('p', 'gh-next-caption', foundLive ? 'Keine Spiele in den geprüften Spielplänen gefunden. Weitere Spiele sind möglich.' : 'Keine kommenden Spiele in dieser Stichprobe. Das bedeutet nicht, dass hier keine Spiele stattfinden.'));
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
  if (foundLive?.warnings.length) panel.append(element('p','gh-next-caption',foundLive.warnings.join(' · ')));
  if (foundLive?.coverage?.ambiguous) panel.append(element('p','gh-next-caption','Einzelne Spielstätten konnten nicht eindeutig zugeordnet werden.'));
  const controls = element('div', 'gh-next-controls');
  if (liveSettings && !foundLive && !liveRequest) {
    const retry = element('button','gh-next-clear',liveNotice ? 'Erneut prüfen' : 'Live suchen');
    retry.type = 'button'; retry.addEventListener('click',requestLive); controls.append(retry);
  }
  if (liveError) {
    const alert = element('p','gh-next-error',liveError);
    alert.setAttribute('role','alert'); panel.append(alert);
  }
  if (!liveSettings) {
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
  if (current?.ground.id !== ground.id) { stopLive(); expanded = false; error = ''; liveError = ''; liveNotice = ''; }
  current = {container, ground};
  render();
}

// Forget an imported report if authentication changes or the user signs out.
export function resetGroundMatches() {
  current?.container.replaceChildren();
  stopLive(); liveCache.clear(); liveError = ''; liveNotice = '';
  importVersion++;
  report = null;
  expanded = false;
  error = '';
  current = null;
}
