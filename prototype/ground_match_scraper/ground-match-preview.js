// Ground match preview and optional explicitly configured private live lookup.
// Confirmed lookups are saved in the user's own Firestore document (field m).
import {logSearch,logText,sanitizeDiagnostics,hasSearchLog,downloadSearchLog} from "./ground-match-log.js";
export {configureSearchLog} from "./ground-match-log.js";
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
          logWarnings: Array.isArray(raw.warnings) ? raw.warnings.slice(0,32).map(x=>logText(x,240)).filter(Boolean) : [],
          diagnostics: sanitizeDiagnostics(raw.diagnostics), cached:raw.cached===true,
          coverage: raw.coverage && typeof raw.coverage==="object" ? raw.coverage : null};
}

export function upcomingMatches(report, groundID, now = Date.now()) {
  const deduped = new Map();
  for (const item of report?.grounds.get(groundID) || []) {
    // Also protect against stale reports from outside the supported age groups.
    if (!['herren','frauen','a-junioren','a-juniorinnen','u19'].includes(item.category.trim().toLowerCase())) continue;
    if (item.time > now && !deduped.has(item.id)) deduped.set(item.id, item);
  }
  return [...deduped.values()].sort((a, b) => a.time - b.time);
}
const SHOWN = 10;

/* ---- Saved lookups: {groundID: {t, g:[{i,k,h,a,c,w,u}]}} ---- */
const stored = new Map();
let storeWriter = null;

export function configureMatchStore(writer) { storeWriter = typeof writer === 'function' ? writer : null; }

export function setStoredMatches(raw) {
  stored.clear();
  for (const [id, entry] of Object.entries(raw && typeof raw === 'object' ? raw : {})) {
    if (!/^[\w-]{1,100}$/.test(id) || !Number.isFinite(entry?.t) || !Array.isArray(entry.g)) continue;
    stored.set(id, {timestamp: entry.t, matches: entry.g.map(x => readMatch({id: x.i, kickoff: x.k, home: x.h, away: x.a,
      category: x.c, competition: x.w, url: `https://www.fussball.de/spiel/${x.u}/-/spiel/${x.i}`})).filter(Boolean)});
  }
  if (current) render();
}
export const savedMatches = () => stored;

function saveLookup(id, next, matches) {
  const old = stored.get(id);
  // An incomplete lookup must not replace a fuller saved list.
  if (old && next.logWarnings.length && matches.length < old.matches.filter(m => m.time > Date.now()).length) return;
  stored.set(id, {timestamp: next.timestamp, matches});
  storeWriter?.(id, {t: next.timestamp, g: matches.map(m => ({i: m.id, k: m.kickoff, h: m.home, a: m.away,
    c: m.category, w: m.competition, u: new URL(m.url).pathname.split('/')[2]}))});
}

function storedReport(id) {
  const s = stored.get(id);
  return s ? {timestamp: s.timestamp, grounds: new Map([[id, s.matches]]), warnings: [], coverage: null, saved: true} : null;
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

function finishLog(request, details) {
  if(request.logged)return;
  request.logged=true;
  // Diagnostics must never interfere with the actual lookup.
  try {logSearch({timestamp:new Date(request.started).toISOString(),
    ground_id:request.id,ground:request.groundName,duration_ms:Math.max(0,Date.now()-request.started),
    stage:request.stage,http_status:request.httpStatus,...details});} catch {}
}

function stopLive() {
  const request = liveRequest;
  liveRequest = null;
  if(request){
    request.controller.abort();
    finishLog(request,{status:'Abgebrochen',warnings:[]});
  }
}

async function requestLive() {
  if (!current || !liveSettings || current.ground.ab) return;
  const id = current.ground.id;
  if (cachedLive(id) || liveRequest?.id === id) return;
  stopLive();
  const controller = new AbortController();
  const request = {id, controller,groundName:current.ground.n||id,started:Date.now(),stage:'auth',httpStatus:null,logged:false};
  liveRequest = request;
  liveError = '';
  liveNotice = '';
  render();
  const timer = setTimeout(()=>controller.abort(), 55000);
  try {
    const token = await liveSettings.tokenProvider();
    if (liveRequest !== request) return;
    if (!token) {
      finishLog(request,{status:'Fehler',warnings:['Anmeldung erforderlich']});
      throw new Error('Bitte zuerst anmelden.');
    }
    const url = new URL(liveSettings.endpoint);
    url.searchParams.set('ground', id);
    const call = async (target) => {
      request.httpStatus=null;
      const response = await fetch(target.href, {headers:{Authorization:'Bearer '+token},
        signal: controller.signal, cache:'no-store', credentials:'omit', redirect:'error'});
      request.httpStatus=Number.isInteger(response.status)?response.status:null;
      let body;
      try { body = await response.json(); } catch {
        finishLog(request,{status:'Fehler',warnings:['Keine gültige JSON-Antwort des Spielplandienstes']});
        throw new Error('Spielplansuche nicht verfügbar.');
      }
      if (!response.ok) {
        const http=request.httpStatus;
        const safe={400:'Ungültige Anfrage',401:'Anmeldung erforderlich oder Konto nicht freigegeben',
          403:'Nicht zugelassener Ursprung',404:'Ground nicht konfiguriert',429:'Anfragelimit erreicht',
          502:'Spielplansuche vorübergehend nicht verfügbar',503:'Dienst nicht eingerichtet oder deaktiviert',504:'Zeitlimit des Servers erreicht'};
        // Do not persist arbitrary error payloads, only known safe descriptions.
        finishLog(request,{status:'Fehler',warnings:[safe[http]||'HTTP-Fehler des Spielplandienstes']});
        throw new Error(typeof body?.error === 'string' ? body.error : 'Spielplansuche fehlgeschlagen.');
      }
      return body;
    };
    const check = new URL(url.href);
    check.searchParams.set('check','1');
    request.stage='check';
    const status = await call(check);
    if (liveRequest !== request) return;
    if (status?.schema_version !== 1 || status.mode !== 'connection-check' ||
        status.authenticated !== true || typeof status.live_enabled !== 'boolean' ||
        typeof status.ground_configured !== 'boolean') throw new Error('Unerwartete Antwort des Spielplandienstes.');
    if (!status.live_enabled) {
      liveNotice = 'Verbindung erfolgreich. Deine Anmeldung wurde bestätigt. Die Spielplansuche ist noch deaktiviert.';
      if (!status.ground_configured) liveNotice += ' Für diesen Ground fehlt außerdem die Vereinszuordnung.';
      finishLog(request,{status:'Nicht eingerichtet',warnings:[liveNotice]});
      return;
    }
    if (!status.ground_configured) {
      liveNotice = 'Verbindung erfolgreich. Für diesen Ground fehlt noch die Vereinszuordnung.';
      finishLog(request,{status:'Nicht eingerichtet',warnings:[liveNotice]});
      return;
    }
    request.stage='lookup';
    const raw = await call(url);
    request.stage='response';
    const next = parseReport(raw);
    if (next.mode !== 'live' || !next.grounds.has(id) || [...next.grounds.keys()].some(k=>k!==id)) {
      throw new Error('Unerwartete Antwort des Spielplandienstes.');
    }
    if (liveRequest !== request) return;
    // Do not cache a complete fetch failure as an empty schedule.
    if (next.coverage?.pages > 0) liveCache.set(id, {report:next, received:Date.now()});
    else liveError = next.warnings[0] || 'Keine Spielplanseite abrufbar.';
    if (liveCache.size > 32) liveCache.delete(liveCache.keys().next().value);
    const found=upcomingMatches(next,id),games=found.length;
    if (next.coverage?.pages > 0) saveLookup(id,next,found);
    const warnings=next.logWarnings.slice();
    if(next.coverage?.ambiguous)warnings.push('Spielstätten konnten nicht eindeutig zugeordnet werden.');
    if(next.coverage?.missing_venues)warnings.push('Bei Spielen fehlt die Spielstättenangabe.');
    if(!(next.coverage?.pages>0)&&!warnings.length)warnings.push('Keine Spielplanseite abrufbar.');
    finishLog(request,{status:!(next.coverage?.pages>0)?'Fehler':
      (warnings.length||next.diagnostics.length)?'Hinweise':games?'Treffer':'Keine Treffer',
      warnings,diagnostics:next.diagnostics,coverage:next.coverage,games,cached:next.cached});
  } catch(e) {
    if (liveRequest === request) {
      liveError = e.name === 'AbortError' ? 'Zeitlimit erreicht. Bitte erneut versuchen.' : String(e.message || e).slice(0,240);
      // Avoid writing arbitrary exceptions (including Firebase errors) to storage.
      const message=e.name==='AbortError'?'Zeitlimit im Browser erreicht':
        request.stage==='auth'?'Anmeldung konnte nicht geprüft werden':
        request.stage==='response'||request.stage==='check'&&request.httpStatus===200?'Antwort des Spielplandienstes ungültig':
        'Verbindungsfehler (Netzwerk, CORS oder Dienst nicht erreichbar)';
      finishLog(request,{status:'Fehler',warnings:[message]});
    }
  } finally {
    clearTimeout(timer);
    if (liveRequest === request) { liveRequest = null; render(); }
  }
}

/* ---- Several grounds in a row (always started by hand, one after another) ---- */
let batchRun = null;
const pause = (ms, signal) => new Promise(done => {
  const t = setTimeout(done, ms);
  signal.addEventListener('abort', () => { clearTimeout(t); done(); }, {once: true});
});

export function stopBatch() { batchRun?.abort(); batchRun = null; }

// grounds: [{id, n}]; onProgress(i, ground) before each lookup.
// Resolves to {done, noClub, failed, error, stopped}.
export async function runBatch(grounds, onProgress) {
  stopBatch();
  const run = batchRun = new AbortController(), {signal} = run;
  const result = {done: 0, noClub: 0, failed: 0, error: '', stopped: false};
  let lock = null, inRow = 0;
  try { lock = await navigator.wakeLock?.request('screen'); } catch {}
  try {
    for (let i = 0; i < grounds.length && !signal.aborted; i++) {
      const ground = grounds[i];
      onProgress(i, ground);
      const request = {id: ground.id, groundName: ground.n || ground.id, started: Date.now(), stage: 'lookup', httpStatus: null, logged: false};
      try {
        let response;
        for (let attempt = 0; attempt < 4; attempt++) {
          const token = await liveSettings?.tokenProvider();
          if (!token) throw Object.assign(new Error('Bitte zuerst anmelden.'), {fatal: true});
          if (signal.aborted) break;
          const url = new URL(liveSettings.endpoint);
          url.searchParams.set('ground', ground.id);
          url.searchParams.set('quick', '1');
          response = await fetch(url.href, {headers: {Authorization: 'Bearer ' + token},
            signal: AbortSignal.any([signal, AbortSignal.timeout(58000)]), cache: 'no-store', credentials: 'omit', redirect: 'error'});
          if (response.status !== 429) break;
          await pause(6000, signal);
        }
        if (signal.aborted) break;
        request.httpStatus = response.status;
        if (!response.ok) throw Object.assign(new Error('Der Spielplandienst antwortet nicht (' + response.status + ').'),
          {fatal: [401, 403, 503].includes(response.status)});
        request.stage = 'response';
        const next = parseReport(await response.json());
        if (next.mode !== 'live' || !next.grounds.has(ground.id)) throw new Error('Unerwartete Antwort des Spielplandienstes.');
        if (signal.aborted) break;
        const found = upcomingMatches(next, ground.id), pages = next.coverage?.pages > 0;
        // No club here, or its clubs have no men's, women's or U19 team: an answer, not a failure.
        const noClub = !pages && next.coverage?.clubs_searched === 0 && next.logWarnings.every(w =>
          /^(Keine relevanten Mannschaften|Keine Vereinszuordnung|Für diesen Ground sind keine)/.test(w));
        if (pages || noClub) { saveLookup(ground.id, next, found); inRow = 0; result[pages ? 'done' : 'noClub']++; }
        else { result.failed++; inRow++; }
        finishLog(request, {status: pages ? (next.logWarnings.length ? 'Hinweise' : found.length ? 'Treffer' : 'Keine Treffer') : noClub ? 'Keine Treffer' : 'Fehler',
          warnings: next.logWarnings, diagnostics: next.diagnostics, coverage: next.coverage, games: found.length, cached: next.cached});
        // A refusal by the source ends the whole run.
        if (next.warnings.some(w => w.startsWith('Quellzugriff nicht möglich'))) {
          result.error = 'fussball.de hat die Abfrage abgelehnt. Bitte später erneut versuchen.';
          break;
        }
        if (current?.ground.id === ground.id) render();
      } catch (e) {
        if (signal.aborted) break;
        result.failed++; inRow++;
        const message = e.name === 'TimeoutError' ? 'Zeitlimit erreicht.' : e instanceof TypeError ? 'Keine Verbindung zum Spielplandienst.' : String(e.message || e).slice(0, 200);
        finishLog(request, {status: 'Fehler', warnings: [message]});
        if (e.fatal) { result.error = message; break; }
        if (inRow >= 3) result.error = message;
      }
      if (inRow >= 3) { result.error ||= 'Mehrere Abfragen hintereinander sind fehlgeschlagen.'; break; }
    }
  } finally {
    result.stopped = signal.aborted;
    if (batchRun === run) batchRun = null;
    try { await lock?.release(); } catch {}
  }
  return result;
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
    if (expanded && liveSettings && !cachedLive(ground.id) && !storedReport(ground.id)) requestLive();
  });
  container.append(toggle);
  if (!expanded) return;
  const panel = element('section', 'gh-next-panel');
  panel.id = 'gh-next-panel';
  panel.setAttribute('aria-label', 'Nächste Spiele');
  const foundLive = cachedLive(ground.id) || storedReport(ground.id);
  const showing = foundLive || report;
  const message = element('p', 'gh-next-caption');
  if (showing) {
    message.textContent = (foundLive ? (foundLive.saved ? 'Gespeicherte Suche' : 'Spielplansuche') : 'Importierte Stichprobe') + ' · Stand ' + DATE_FORMAT.format(showing.timestamp)
      + ', ' + TIME_FORMAT.format(showing.timestamp) + ' Uhr · Nicht vollständig';
  } else if (liveSettings) {
    message.textContent = 'Herren, Frauen und U19 (ab Landesliga) · Liga- und Pokalspiele auf Knopfdruck.';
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
      for (const match of matches.slice(0, SHOWN)) {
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
  if (liveSettings && !cachedLive(ground.id) && !liveRequest) {
    const retry = element('button','gh-next-clear',liveNotice ? 'Erneut prüfen' : foundLive ? 'Aktualisieren' : 'Live suchen');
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
  if(liveSettings && hasSearchLog()){
    const download=element('button','gh-next-clear','Suchprotokoll (CSV)');
    download.type='button';download.addEventListener('click',downloadSearchLog);controls.append(download);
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
  stopLive(); stopBatch(); liveCache.clear(); stored.clear(); storeWriter = null; liveError = ''; liveNotice = '';
  importVersion++;
  report = null;
  expanded = false;
  error = '';
  current = null;
}
