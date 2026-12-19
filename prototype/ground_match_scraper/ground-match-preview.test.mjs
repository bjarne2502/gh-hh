import test from 'node:test';
import assert from 'node:assert/strict';
import {parseReport, upcomingMatches, safeMatchUrl, renderGroundMatches, resetGroundMatches, configureLiveLookup} from './ground-match-preview.js';

const NOW = Date.parse('2026-12-19T13:00:00+01:00');
const fixture = (n, date, id='g1') => ({
  id: 'm'+n, kickoff: date, home: 'Test A', away: 'Test B',
  category: 'Herren', competition: 'Testliga',
  url: 'https://www.fussball.de/spiel/test/-/spiel/m'+n,
  assignment: {status:'matched', ground_id:id}
});
const time = (day) => '2099-01-'+String(day).padStart(2,'0')+'T13:00:00+01:00';
const reportWith = (matches) => ({
  schema_version:1, complete:false, checked_at:'2026-12-19T12:00:00+01:00',
  grounds:{g1:matches}
});

test('rejects invalid URLs and permits public match details',()=>{
  assert.equal(safeMatchUrl('javascript:alert(1)'),null);
  assert.equal(safeMatchUrl('https://www.fussball.de.evil.test/spiel/test/-/spiel/m1'),null);
  assert.equal(safeMatchUrl('https://www.fussball.de/verein/test'),null);
  assert.equal(safeMatchUrl(fixture(1,time(1)).url), fixture(1,time(1)).url);
});

test('sorts, deduplicates, removes past dates, caps each ground at five',()=>{
  const report = parseReport(reportWith([
    fixture(8,time(8)),fixture(6,time(6)),fixture(1,time(1)),fixture(2,time(2)),
    fixture(3,time(3)),fixture(4,time(4)),fixture(5,time(5)),fixture(2,time(2)),
    fixture(0,'2026-12-18T13:00:00+01:00')
  ]));
  assert.deepEqual(upcomingMatches(report,'g1',NOW).map(m=>m.id), ['m1','m2','m3','m4','m5']);
  assert.deepEqual(upcomingMatches(report,'g2',NOW),[]);
});

test('rejects wrong schema, unknown completeness, mismatched ground and malicious URL',()=>{
  assert.throws(()=>parseReport({}));
  assert.throws(()=>parseReport({...reportWith([]),complete:true}));
  assert.throws(()=>parseReport(reportWith([fixture(1,time(1),'g2')])));
  assert.throws(()=>parseReport(reportWith([{...fixture(1,time(1)),url:'javascript:alert(1)'}])));
});

// Minimal DOM test double: checks event wiring and text without asserting visual rendering.
class El {
  constructor(tag='div'){this.tagName=tag;this.children=[];this.handlers={};this.attributes={};this.textContent='';this.className='';}
  append(...items){this.children.push(...items);}
  replaceChildren(...items){this.children=[...items];}
  setAttribute(name,value){this.attributes[name]=value;}
  addEventListener(name,fn){this.handlers[name]=fn;}
  querySelector(sel){return this.all(sel)[0]||null;}
  all(sel){const m=n=>sel.startsWith('.')?n.className.split(' ').includes(sel.slice(1)):n.tagName===sel;
    return this.children.flatMap(n=>[...(m(n)?[n]:[]),...n.all(sel)]);}
  focus(){}
  async fire(event){await this.handlers[event]?.();}
}

test('ground panel imports a file, switches ground, removes report, validates malformed imports',async()=>{
  globalThis.document={createElement:tag=>new El(tag)};
  resetGroundMatches();
  const container=new El();
  renderGroundMatches(container,{id:'g1',ab:false});
  assert.equal(container.querySelector('.gh-next-toggle').attributes['aria-expanded'],'false');
  await container.querySelector('.gh-next-toggle').fire('click');
  const input=container.querySelector('input');
  input.files=[{size:100,text:async()=>JSON.stringify(reportWith([fixture(1,time(1))]))}];
  await input.fire('change');
  assert.equal(container.all('.gh-next-row').length,1);
  assert.equal(container.querySelector('.gh-next-link').href,fixture(1,time(1)).url);
  renderGroundMatches(container,{id:'g2'});
  await container.querySelector('.gh-next-toggle').fire('click');
  assert.equal(container.all('.gh-next-row').length,0);
  assert.ok(container.querySelector('.gh-next-clear'));
  await container.querySelector('.gh-next-clear').fire('click');
  assert.equal(container.querySelector('.gh-next-clear'),null);
  const badInput=container.querySelector('input');
  badInput.files=[{size:2,text:async()=> '{}'}];
  await badInput.fire('change');
  assert.ok(container.querySelector('.gh-next-error'));
  renderGroundMatches(container,{id:'old',ab:true});
  assert.equal(container.hidden,true);
  assert.equal(container.children.length,0);
  resetGroundMatches();
});


test('live lookup requests selected ground with Firebase token and reuses result',async()=>{
  globalThis.document={createElement:tag=>new El(tag)};
  resetGroundMatches();
  const oldFetch=globalThis.fetch;
  let calls=0;
  try {
    assert.throws(()=>configureLiveLookup('https://evil.test/api/upcoming',()=> 'secret'));
    configureLiveLookup('https://example.vercel.app/api/upcoming',async()=> 'test-token');
    globalThis.fetch=async(url,options)=>{
      calls++;
      assert.equal(options.headers.Authorization,'Bearer test-token');
      assert.equal(options.redirect,'error');
      if (calls===1) {
        assert.equal(url,'https://example.vercel.app/api/upcoming?ground=g1&check=1');
        return {ok:true,json:async()=>({schema_version:1,mode:'connection-check',authenticated:true,live_enabled:true,ground_configured:true})};
      }
      assert.equal(url,'https://example.vercel.app/api/upcoming?ground=g1');
      return {ok:true,json:async()=>({...reportWith([fixture(1,time(1))]),mode:'live',coverage:{pages:1},warnings:[]})};
    };
    const container=new El();
    renderGroundMatches(container,{id:'g1'});
    await container.querySelector('.gh-next-toggle').fire('click');
    await new Promise(setImmediate);
    assert.equal(calls,2);
    assert.equal(container.all('.gh-next-row').length,1);
    await container.querySelector('.gh-next-toggle').fire('click');
    await container.querySelector('.gh-next-toggle').fire('click');
    assert.equal(calls,2);
  } finally {
    resetGroundMatches();
    configureLiveLookup('',null);
    globalThis.fetch=oldFetch;
  }
});


test('disabled live mode verifies login without requesting match data',async()=>{
  globalThis.document={createElement:tag=>new El(tag)};
  resetGroundMatches();
  const oldFetch=globalThis.fetch;
  let calls=0;
  try {
    configureLiveLookup('https://example.vercel.app/api/upcoming',async()=> 'test-token');
    globalThis.fetch=async(url,options)=>{
      calls++;
      assert.equal(url,'https://example.vercel.app/api/upcoming?ground=g1&check=1');
      assert.equal(options.headers.Authorization,'Bearer test-token');
      return {ok:true,json:async()=>({schema_version:1,mode:'connection-check',authenticated:true,live_enabled:false,ground_configured:true})};
    };
    const container=new El();
    renderGroundMatches(container,{id:'g1'});
    await container.querySelector('.gh-next-toggle').fire('click');
    await new Promise(setImmediate);
    assert.equal(calls,1);
    assert.equal(container.all('.gh-next-row').length,0);
    assert.ok(container.all('.gh-next-caption').some(e=>e.textContent.includes('Verbindung erfolgreich')));
  } finally {
    resetGroundMatches();
    configureLiveLookup('',null);
    globalThis.fetch=oldFetch;
  }
});


test('upcoming list allows U19 but excludes lower youth and senior categories',()=>{
  const report=parseReport(reportWith([
    {...fixture(1,time(1)),category:'A-Junioren'},
    {...fixture(2,time(2)),category:'Herren Ü40'},
    {...fixture(3,time(3)),category:'Senioren'},
    {...fixture(4,time(4)),category:'Frauen'},
    fixture(5,time(5)),
    {...fixture(6,time(6)),category:'B-Junioren'},
    {...fixture(7,time(7)),category:'A-Juniorinnen'}
  ]));
  assert.deepEqual(upcomingMatches(report,'g1',NOW).map(m=>m.id),['m1','m4','m5','m7']);
});

import {createSearchLog, searchLogCsv, configureSearchLog, downloadSearchLog} from './ground-match-log.js';

const makeStorage=()=>{const map=new Map();return {
  getItem:key=>map.get(key)||null,setItem:(key,value)=>map.set(key,value),removeItem:key=>map.delete(key)
}};
const logRow=(extra={})=>({timestamp:'2026-12-19T13:00:00Z',ground_id:'g1',ground:'Test Ground',status:'Hinweise',
  stage:'response',warnings:['Verein nicht eindeutig auf FUSSBALL.DE gefunden: Test SV'],games:0,...extra});
test('local log persists per account, bounded, clear and CSV safe',()=>{
  const storage=makeStorage(),user1=createSearchLog('one',storage),user2=createSearchLog('two',storage);
  user1.append(logRow({ground:'=FORMULA()',warnings:['Bearer secret-token','Verein nicht gefunden: Test SV'],
    diagnostics:[{stage:'club_search',message:'Nicht eindeutig',club:'Test SV',source_http_status:403,
      venue:{name:'Test',address:'Teststraße 1, 22529 Hamburg',surface:'Kunstrasen'},unexpected:'secret-data'}],
    token:'secret-token'}));
  assert.equal(user2.read().length,0);
  assert.equal(createSearchLog('one',storage).read().length,1);
  const csv=searchLogCsv(user1.read());
  assert.ok(csv.includes("'=FORMULA()"));
  assert.ok(csv.includes('Test SV'));
  assert.ok(csv.includes('Quelle HTTP 403'));
  assert.ok(!csv.includes('secret-token')&&!csv.includes('secret-data'));
  for(let i=0;i<510;i++) user1.append(logRow({ground:'Ground '+i}));
  assert.equal(user1.read().length,500);
  assert.equal(user1.read().at(-1).ground,'Ground 509');
  assert.equal(user1.clear(),true);
  assert.equal(createSearchLog('one',storage).read().length,0);
});

test('unavailable browser storage does not prevent in-memory logging',()=>{
  const storage={getItem(){throw Error('blocked')},removeItem(){throw Error('blocked')}};
  const log=createSearchLog('one',storage);
  log.append(logRow());
  assert.equal(log.persistent,false);
  assert.equal(log.read().length,1);
  assert.equal(log.clear(),false);
});

test('manual lookup logs server warnings and HTTP failure, not cache opens or account changes',async()=>{
  globalThis.document={createElement:tag=>new El(tag)};
  const original=globalThis.fetch, savedStorage=Object.getOwnPropertyDescriptor(globalThis,'localStorage');
  const storage=makeStorage();
  Object.defineProperty(globalThis,'localStorage',{configurable:true,value:storage});
  const panel=new El(),container=new El();
  resetGroundMatches();configureSearchLog('private-one',panel);
  let calls=0;
  try {
    configureLiveLookup('https://example.vercel.app/api/upcoming',async()=> 'test-token');
    globalThis.fetch=async(url)=>{
      calls++;
      if(url.includes('check=1'))return {ok:true,status:200,json:async()=>({schema_version:1,mode:'connection-check',authenticated:true,live_enabled:true,ground_configured:true})};
      if(url.includes('ground=g2'))return {ok:false,status:429,json:async()=>({error:'server response does not belong in log'})};
      return {ok:true,status:200,json:async()=>({...reportWith([fixture(1,time(1))]),mode:'live',cached:false,
        coverage:{pages:1,ambiguous:2},warnings:['Verein nicht eindeutig: Test SV'],
        diagnostics:[{stage:'venue_assignment',message:'Spielstätte nicht eindeutig',venue:{name:'Platz 2',address:'Teststr. 1, 22529 Hamburg',surface:'Kunstrasen'}}]})};
    };
    renderGroundMatches(container,{id:'g1',n:'Test Ground'});
    assert.equal(createSearchLog('private-one',storage).read().length,0);
    await container.querySelector('.gh-next-toggle').fire('click');
    await new Promise(setImmediate);
    let entries=createSearchLog('private-one',storage).read();
    assert.equal(entries.length,1);
    assert.equal(entries[0].status,'Hinweise');
    assert.equal(entries[0].games,1);assert.equal(entries[0].coverage.ambiguous,2);
    assert.equal(entries[0].diagnostics[0].venue.name,'Platz 2');
    assert.ok(panel.all('.gh-log-row').length===1);
    await container.querySelector('.gh-next-toggle').fire('click');
    await container.querySelector('.gh-next-toggle').fire('click');
    assert.equal(calls,2);assert.equal(createSearchLog('private-one',storage).read().length,1);
    renderGroundMatches(container,{id:'g2',n:'Other Ground'});
    await container.querySelector('.gh-next-toggle').fire('click');
    await new Promise(setImmediate);
    entries=createSearchLog('private-one',storage).read();
    assert.equal(entries.length,2);
    assert.equal(entries[1].http_status,429);assert.equal(entries[1].status,'Fehler');
    assert.equal(entries[1].warnings[0],'Anfragelimit erreicht');
    assert.ok(!JSON.stringify(entries).includes('test-token'));
    assert.ok(!JSON.stringify(entries).includes('server response'));
    resetGroundMatches();configureSearchLog('private-two',panel);
    assert.equal(panel.all('.gh-log-row').length,0);
    assert.equal(createSearchLog('private-two',storage).read().length,0);
    configureSearchLog(null,panel);
    assert.equal(panel.hidden,true);
    assert.equal(panel.children.length,0);
  } finally{
    resetGroundMatches();configureSearchLog(null,panel);configureLiveLookup('',null);globalThis.fetch=original;
    if(savedStorage)Object.defineProperty(globalThis,'localStorage',savedStorage);else delete globalThis.localStorage;
  }
});

test('CSV download button produces a real UTF-8 Blob and account data only',async()=>{
  const storage=makeStorage(), originalDoc=globalThis.document, originalStorage=Object.getOwnPropertyDescriptor(globalThis,'localStorage');
  const originalCreate=URL.createObjectURL,originalRevoke=URL.revokeObjectURL;
  let blob,downloaded=false;
  const anchor={click(){downloaded=true;},remove(){}};
  Object.defineProperty(globalThis,'localStorage',{configurable:true,value:storage});
  globalThis.document={createElement:()=>anchor,body:{append:()=>{}}};
  URL.createObjectURL=value=>{blob=value;return 'blob:mock'};
  URL.revokeObjectURL=()=>{};
  try{
    createSearchLog('one',storage).append(logRow());
    createSearchLog('two',storage).append(logRow({ground:'private other account'}));
    configureSearchLog('one',null);
    downloadSearchLog();
    assert.equal(downloaded,true);
    assert.ok(anchor.download.endsWith('.csv'));
    assert.equal(blob.type,'text/csv;charset=utf-8');
    const text=await blob.text();
    assert.ok(text.includes('Test Ground'));
    assert.ok(!text.includes('private other account'));
  }finally{
    configureSearchLog(null,null);
    globalThis.document=originalDoc;URL.createObjectURL=originalCreate;URL.revokeObjectURL=originalRevoke;
    if(originalStorage)Object.defineProperty(globalThis,'localStorage',originalStorage);else delete globalThis.localStorage;
  }
});
