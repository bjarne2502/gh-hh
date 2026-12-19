// Local, account-scoped diagnostics. The UID selects a browser-storage key;
// no network, tokens, user identifiers, match participants, or game schedules
// are written into the diagnostic records or export.
const LIMIT = 500;
const MAX_STORED_CHARS = 1000000;
const PREFIX = 'gh-match-log-v1:';
const STATUSES = new Set(['Treffer','Keine Treffer','Hinweise','Fehler','Nicht eingerichtet','Abgebrochen']);
const COUNTERS = ['pages','clubs_configured','clubs_searched','club_searches','cup_pages','cup_details','fixtures','missing_venues','ambiguous'];
const STAGES = {auth:'Anmeldung',check:'Verbindung',lookup:'Spielplansuche',response:'Antwort',club_search:'Vereinssuche',
  club_roster:'Mannschaftsliste',club_plan:'Vereinsspielplan',cup_calendar:'Pokalkalender',cup_detail:'Pokalspiel',venue_assignment:'Spielstätte',match_conflict:'Spielkonflikt'};

export function logText(value, max=200) {
  if (typeof value !== 'string') return '';
  return value.replace(/[\u0000-\u001f\u007f]+/g,' ')
    .replace(/\bBearer\s+\S+/gi,'[entfernt]')
    .replace(/\b[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b/g,'[entfernt]')
    .replace(/AIza[A-Za-z0-9_-]{20,}/g,'[entfernt]')
    .replace(/\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b/g,'[entfernt]')
    .replace(/https?:\/\/[^\s]+/gi,'[URL entfernt]')
    .trim().slice(0,max);
}
const count = n=>Number.isSafeInteger(n)&&n>=0&&n<=1e7?n:null;
const http = n=>Number.isInteger(n)&&n>=100&&n<=599?n:null;

export function sanitizeDiagnostics(raw) {
  if (!Array.isArray(raw)) return [];
  return raw.slice(0,20).filter(x=>x&&typeof x==='object'&&!Array.isArray(x)).map(d=>{
    const clean={stage:Object.hasOwn(STAGES,d.stage)?d.stage:'lookup',message:logText(d.message,240)};
    if(d.club)clean.club=logText(d.club,120);
    if(d.reason)clean.reason=logText(d.reason,160);
    if(http(d.source_http_status))clean.source_http_status=d.source_http_status;
    if(d.venue&&typeof d.venue==='object')clean.venue={
      name:logText(d.venue.name,180),address:logText(d.venue.address,180),surface:logText(d.venue.surface,60)
    };
    return clean;
  }).filter(x=>x.message);
}

export function sanitizeLogEntry(raw) {
  if (!raw || typeof raw!=='object' || !/^[\w-]{1,100}$/.test(raw.ground_id||'') ||
      !Number.isFinite(Date.parse(raw.timestamp)) || !STATUSES.has(raw.status)) return null;
  const coverage={};
  for(const key of COUNTERS) {
    const n=count(raw.coverage?.[key]);if(n!==null)coverage[key]=n;
  }
  return {
    timestamp:new Date(raw.timestamp).toISOString(),
    ground_id:raw.ground_id, ground:logText(raw.ground,200),
    status:raw.status, stage:Object.hasOwn(STAGES,raw.stage)?raw.stage:'lookup',
    http_status:http(raw.http_status), duration_ms:count(raw.duration_ms),
    games:count(raw.games), cached:raw.cached===true,
    warnings:Array.isArray(raw.warnings)?[...new Set(raw.warnings.slice(0,32).map(x=>logText(x,240)).filter(Boolean))]:[],
    diagnostics:sanitizeDiagnostics(raw.diagnostics),coverage
  };
}

export function createSearchLog(uid, storage) {
  if(typeof uid!=='string'||!uid||uid.length>200)return null;
  const key=PREFIX+encodeURIComponent(uid);
  let entries=[],persistent=!!storage;
  function read(){
    if(persistent){
      try {
        const value=storage.getItem(key);
        const parsed=value?JSON.parse(value):[];
        entries=Array.isArray(parsed)?parsed.slice(-LIMIT).map(sanitizeLogEntry).filter(Boolean):[];
      }catch{persistent=false}
    }
    return entries.slice();
  }
  function save(list){
    entries=list.slice(-LIMIT);
    if(persistent){
      try {
        let value=JSON.stringify(entries);
        while(value.length>MAX_STORED_CHARS && entries.length>1){
          entries.shift();value=JSON.stringify(entries);
        }
        storage.setItem(key,value);
      }catch{persistent=false}
    }
  }
  read();
  return {
    read,
    append(raw){const e=sanitizeLogEntry(raw);if(!e)return;save([...read(),e]);},
    clear(){
      // If removal fails, do not claim the persistent copy was deleted.
      if(storage){try{storage.removeItem(key);}catch{return false;}}
      entries=[];return true;
    },
    get persistent(){return persistent}
  };
}

const csvCell = value=>{
  let s=value===null||value===undefined?'':String(value);
  // Protect Excel/LibreOffice against CSV formula injection.
  if (/^\s*[=+\-@\t\r]/.test(s)) s="'"+s;
  return '"'+s.replace(/"/g,'""')+'"';
};
function details(d){
  return [STAGES[d.stage],d.message,d.club?'Verein: '+d.club:'',
    d.reason?'Ursache: '+d.reason:'',d.source_http_status?'Quelle HTTP '+d.source_http_status:'',
    d.venue?[d.venue.name,d.venue.address,d.venue.surface].filter(Boolean).join(' | '):''].filter(Boolean).join(' – ');
}
export function searchLogCsv(entries){
  const header=['Zeitpunkt (UTC)','Ground-ID','Ground','Ergebnis','Phase','HTTP-Status','Dauer (ms)','Spiele','Servercache',
    'Warnungen','Diagnosen','Seiten','Vereine vorgesehen','Vereine geprüft','Namenssuchen','Pokalseiten','Pokaldetails','Spiele geprüft','Ohne Spielstätte','Uneindeutige Spielstätten'];
  const rows=entries.map(sanitizeLogEntry).filter(Boolean).map(e=>[e.timestamp,e.ground_id,e.ground,e.status,STAGES[e.stage],
    e.http_status,e.duration_ms,e.games,e.cached?'Ja':'Nein',e.warnings.join(' | '),e.diagnostics.map(details).join(' || '),
    ...COUNTERS.map(k=>e.coverage[k])]);
  return '\uFEFF'+[header,...rows].map(row=>row.map(csvCell).join(';')).join('\r\n')+'\r\n';
}

let active=null, panel=null;
const formatDate=new Intl.DateTimeFormat('de-DE',{dateStyle:'short',timeStyle:'short',timeZone:'Europe/Berlin'});
function el(tag,css,text){const n=document.createElement(tag);if(css)n.className=css;if(text!==undefined)n.textContent=text;return n;}
function button(text,handler){const n=el('button','gh-next-clear',text);n.type='button';n.addEventListener('click',handler);return n;}
export function configureSearchLog(uid,container) {
  if(panel){panel.replaceChildren();panel.hidden=true;}
  active=null;panel=container||null;
  if(uid){
    let storage;try{storage=globalThis.localStorage;}catch{}
    active=createSearchLog(uid,storage);
  }
  renderSearchLog();
}
export function hasSearchLog(){return !!active?.read().length;}
export function logSearch(raw){if(!active)return;active.append(raw);renderSearchLog();}
export function downloadSearchLog(){
  if(!active)return;
  const entries=active.read();if(!entries.length)return;
  const url=URL.createObjectURL(new Blob([searchLogCsv(entries)],{type:'text/csv;charset=utf-8'}));
  const link=document.createElement('a');
  link.href=url;link.download='GH-HH-Suchprotokoll-'+new Date().toISOString().slice(0,10)+'.csv';
  document.body.append(link);link.click();link.remove();setTimeout(()=>URL.revokeObjectURL(url),1000);
}
function renderSearchLog(){
  if(!panel)return;
  panel.replaceChildren();
  panel.hidden=!active;
  if(!active)return;
  const entries=active.read();
  const head=el('h3','','Suchprotokoll');
  const note=el('p','gh-next-caption',entries.length+' Suchen (bis zu '+LIMIT+') · '+(active.persistent?'Nur in diesem Browser gespeichert.':'Browserspeicher nicht verfügbar; nur diese Sitzung. Bitte CSV exportieren.'));
  panel.append(head,note);
  if(!entries.length){panel.append(el('p','gh-next-caption','Noch keine manuelle Spielplansuche protokolliert.'));return;}
  const controls=el('div','gh-next-controls');
  controls.append(button('CSV herunterladen',downloadSearchLog),button('Protokoll löschen',()=>{
    if(!globalThis.confirm('Alle gespeicherten Suchprotokolle dieses Kontos in diesem Browser löschen?'))return;
    if(!active.clear()){panel.append(el('p','gh-next-error','Protokoll konnte nicht gelöscht werden.'));return;}
    renderSearchLog();
  }));
  panel.append(controls);
  const recent=el('ul','gh-log-list');
  for(const e of entries.slice(-5).reverse()){
    const item=el('li','gh-log-row');
    item.append(el('strong','',e.ground||e.ground_id),
      el('small','gh-next-caption',formatDate.format(new Date(e.timestamp))+' · '+e.status+(e.games!==null?' · '+e.games+' Spiele':'')));
    const message=e.warnings[0]||e.diagnostics[0]?.message;
    if(message)item.append(el('span','gh-next-caption',message));
    recent.append(item);
  }
  panel.append(recent);
}
