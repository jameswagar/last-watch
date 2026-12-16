// Run on the host with Chrome (or supply CHROME_BIN and an existing HERMES_SCRATCH directory).
import { spawn } from 'node:child_process';
import { mkdtemp, readFile, rm, writeFile } from 'node:fs/promises';
import { homedir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { once } from 'node:events';
import { setTimeout as delay } from 'node:timers/promises';
import assert from 'node:assert/strict';

const root = await mkdtemp(join(process.env.HERMES_SCRATCH || join(homedir(), '.hermes/cache/scratch'), 'lw-onboard-test-'));
const app = fileURLToPath(new URL('../onboarding.html', import.meta.url));
const chrome = spawn(process.env.CHROME_BIN || '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', [
  '--headless=new', '--no-first-run', '--disable-sync', '--no-default-browser-check',
  '--remote-debugging-address=127.0.0.1', '--remote-debugging-port=0', '--user-data-dir=' + root, pathToFileURL(app).href,
], {stdio: 'ignore'});
const exited = once(chrome, 'exit');
let ws;
async function until(fn) {
  let failure;
  for (let i=0; i<80; i++) { try { const val=await fn(); if(val) return val; } catch(e) { failure=e; } await delay(125); }
  throw new Error('Browser verification timed out', {cause: failure});
}
try {
  const port = await until(async () => (await readFile(join(root,'DevToolsActivePort'),'utf8')).trim().split('\n')[0]);
  const target = await until(async () => (await (await fetch(`http://127.0.0.1:${port}/json/list`)).json()).find(t => t.url === pathToFileURL(app).href));
  ws = new WebSocket(target.webSocketDebuggerUrl);
  await once(ws,'open');
  let seq=0;
  function cdp(method,params={}) {
    const id=++seq;
    return new Promise((resolve,reject) => {
      const timer=setTimeout(() => { ws.removeEventListener('message', listen); reject(new Error('CDP timeout: '+method)); }, 6000);
      function listen(evt) { const obj=JSON.parse(evt.data); if(obj.id!==id) return; ws.removeEventListener('message',listen); clearTimeout(timer); if (obj.error) reject(new Error(obj.error.message)); else resolve(obj.result); }
      ws.addEventListener('message',listen);
      ws.send(JSON.stringify({id,method,params}));
    });
  }
  async function evaluate(expression) {
    const result=await cdp('Runtime.evaluate',{expression,returnByValue:true});
    assert.ok(!result.exceptionDetails, JSON.stringify(result.exceptionDetails));
    return result.result.value;
  }
  await until(() => evaluate('Boolean(document.querySelector("#networks input"))'));
  await cdp('Browser.setDownloadBehavior',{behavior:'allow',downloadPath:root});
  const initial = await evaluate('document.querySelector("#sites a").href');
  assert.equal(initial,'https://hub.thereal.care/');
  await evaluate(`document.querySelector('input[value="instagram"]').click(); document.querySelector('#address').value='example.org/news'; document.querySelector('#add').click()`);
  assert.match(await evaluate('document.querySelector("#signins").textContent'),/Instagram.*Collector not configured/);
  assert.equal(await evaluate('document.querySelectorAll("#signins input").length'),0);
  assert.match(await evaluate('document.querySelector("#signins").textContent'),/Sign-in not checked/);
  assert.match(await evaluate('document.querySelector("#sites").textContent'),/example\.org\/news/);
  await evaluate(`document.querySelector('#address').value='https://user:secret@example.com/'; document.querySelector('#add').click()`);
  assert.match(await evaluate('document.querySelector("#messages").textContent'),/no login details/);
  await cdp('Page.reload');
  await until(() => evaluate('document.querySelector("#sites")?.textContent.includes("example.org/news")'));
  assert.equal(await evaluate(`document.querySelector('input[value="instagram"]').checked`),true);
  await evaluate('document.querySelector("#setup button[type=submit]").click()');
  const data=await until(async () => JSON.parse(await readFile(join(root,'last-watch-sources.json'),'utf8')));
  assert.deepEqual(data,{schema_version:1,networks:['instagram'],custom_sites:['https://example.org/news','https://hub.thereal.care/'],stories:{mode:'tray',acknowledged_seen_receipt:false,disclosure:{mode:'off',text:'I had my AI read this story.',acknowledged_auto_send:false}}});
  // Disclosure: auto-send must not export as acknowledged until its own checkbox is ticked.
  await evaluate('document.querySelector("input[name=story-disclosure][value=send]").click()');
  assert.equal(await evaluate('document.querySelector("#disclosure-ack").disabled'),false);
  assert.equal(await evaluate('JSON.parse(localStorage.getItem("last-watch-source-choices-v1")).stories.disclosure.acknowledged_auto_send'),false);
  await evaluate('document.querySelector("#disclosure-ack").click()');
  assert.equal(await evaluate('JSON.parse(localStorage.getItem("last-watch-source-choices-v1")).stories.disclosure.acknowledged_auto_send'),true);
  await evaluate('document.querySelector("input[name=story-disclosure][value=draft]").click()');
  assert.deepEqual(await evaluate('JSON.parse(localStorage.getItem("last-watch-source-choices-v1")).stories.disclosure'),{mode:'draft',text:'I had my AI read this story.',acknowledged_auto_send:false});
  await evaluate('document.querySelector("input[name=story-disclosure][value=off]").click()');
  // Stories: choosing an open mode without the acknowledgement must not export an acknowledged setting.
  assert.equal(await evaluate('document.querySelector("#stories-ack").disabled'),true);
  await evaluate('document.querySelector("input[name=stories-mode][value=on_demand]").click()');
  assert.equal(await evaluate('document.querySelector("#stories-ack").disabled'),false);
  assert.match(await evaluate('document.querySelector("#stories-note").textContent'),/Until then Last Watch stays tray only/);
  assert.deepEqual(await evaluate('(({mode,acknowledged_seen_receipt})=>({mode,acknowledged_seen_receipt}))(JSON.parse(localStorage.getItem("last-watch-source-choices-v1")).stories)'),{mode:'on_demand',acknowledged_seen_receipt:false});
  await evaluate('document.querySelector("#stories-ack").click()');
  assert.deepEqual(await evaluate('(({mode,acknowledged_seen_receipt})=>({mode,acknowledged_seen_receipt}))(JSON.parse(localStorage.getItem("last-watch-source-choices-v1")).stories)'),{mode:'on_demand',acknowledged_seen_receipt:true});
  await evaluate('document.querySelector("input[name=stories-mode][value=tray]").click()');
  assert.deepEqual(await evaluate('(({mode,acknowledged_seen_receipt})=>({mode,acknowledged_seen_receipt}))(JSON.parse(localStorage.getItem("last-watch-source-choices-v1")).stories)'),{mode:'tray',acknowledged_seen_receipt:false});
  assert.equal(await evaluate('document.querySelectorAll("#signins input").length'),0);
  assert.match(await evaluate('document.querySelector("#signins").textContent'),/Collector not configured/);
  await evaluate(`localStorage.setItem('last-watch-review-decisions-v1',JSON.stringify([['101b','watch'],['102','later'],['102b','skip']])); location.reload();`);
  await until(()=>evaluate('Boolean(document.querySelector("#networks input"))'));
  const audit = join(root,'synthetic-audit.json');
  await writeFile(audit,JSON.stringify({schema_version:1,summary:['Coverage is partial'],reported_sign_ins:['instagram'],people:[
    {id:'101',name:'Maya Example',suggested:true,direct_months:18,last_contact:'2026-12-01',meetings:0,small_series:0,social:['Instagram DM']},
    {id:'101b',name:'Maya Example',suggested:false,direct_months:5,meetings:0,social:['Facebook Messenger','Bluesky','Facebook Messenger'],related:[{platform:'Bluesky',account:'@friend.example',signals:['tagged','replied']}]},
    {id:'101c',name:'Maya Example',suggested:false,direct_months:0,meetings:0,social:[]},
    {id:'102',name:'Riley Example',suggested:false,direct_months:0,meetings:5,small_series:3,social:['Instagram DM']},
    {id:'102b',name:'Riley Example',suggested:false,direct_months:0,meetings:4,small_series:2,social:['Facebook Messenger']},
    {id:'103',name:'Calendar Only',suggested:true,meetings:100,social:[]},
  ]}));
  const doc=await cdp('DOM.getDocument');
  const file=await cdp('DOM.querySelector',{nodeId:doc.root.nodeId,selector:'#audit-file'});
  await cdp('DOM.setFileInputFiles',{nodeId:file.nodeId,files:[audit]});
  await until(()=>evaluate('document.querySelector("#people-list").textContent.includes("Maya Example")'));
  assert.match(await evaluate('document.querySelector("#signins").textContent'),/Sign-in reported/);
  assert.equal(await evaluate('document.querySelector("#setup fieldset").id'),'review');
  assert.doesNotMatch(await evaluate('document.querySelector("#people-list").textContent'),/Riley/);
  assert.doesNotMatch(await evaluate('document.querySelector("#people-list").textContent'),/Calendar Only/);
  assert.equal(await evaluate('document.querySelectorAll("#people-list select").length'),1);
  assert.match(await evaluate('document.querySelector("#people-list").textContent'),/Instagram DM.*Facebook Messenger/);
  assert.deepEqual(await evaluate(`Array.from(document.querySelector('#people-list button').ariaDescribedByElements ?? [], el=>el.textContent)`),['Splits into: Instagram DM; Facebook Messenger, Bluesky.']);
  assert.match(await evaluate('document.querySelector("#people-list").textContent'),/Related accounts you follow.*@friend\.example.*tagged.*replied/);
  assert.equal(await evaluate(`document.querySelector('select[data-person="101"]').value`),'watch');
  assert.match(await evaluate('document.querySelector("#review-tally").textContent'),/1 to watch/);
  await evaluate(`const f=document.querySelector('#people-filter'); f.value='meetings'; f.dispatchEvent(new Event('change'));`);
  assert.match(await evaluate('document.querySelector("#people-list").textContent'),/Riley Example.*5 scheduled meetings/);
  assert.match(await evaluate('document.querySelector("#people-list").textContent'),/Earlier choices differ/);
  await evaluate(`const w=document.querySelector('select[data-person="102"]'); w.value='watch'; w.dispatchEvent(new Event('change'));`);
  assert.match(await evaluate('document.querySelector("#review-tally").textContent'),/2 to watch/);
  await evaluate('document.querySelector("#download-watchlist").click()');
  const watch=await until(async()=>JSON.parse(await readFile(join(root,'last-watch-people.json'),'utf8')));
  assert.deepEqual(watch,{schema_version:1,watch:[
    {id:'101',name:'Maya Example',review_record_ids:['101','101b']},
    {id:'102',name:'Riley Example',review_record_ids:['102','102b']},
  ]});
  await evaluate(`Array.from(document.querySelectorAll('#people-list button')).find(b=>b.textContent==='Review separately').click()`);
  assert.equal(await evaluate('document.querySelectorAll("#people-list select").length'),2);
  assert.deepEqual(await evaluate('Array.from(document.querySelectorAll("#people-list select"), x=>x.value)'),['watch','watch']);
  await evaluate(`(() => {const f=document.querySelector('#people-filter'); document.querySelector('#people-search').value=''; f.value='suggested'; f.dispatchEvent(new Event('change')); document.querySelector('#people-list button').click();})()`);
  assert.deepEqual(await evaluate(`Array.from(document.querySelectorAll('#people-list select'),el=>el.dataset.person)`),['101','101b']);
  console.log('Chrome verified: prefilled site, network selection, custom site, credential rejection, reload persistence, and JSON download.');
} finally {
  if(ws) ws.close();
  chrome.kill();
  await exited;
  await rm(root,{recursive:true,force:true,maxRetries:5,retryDelay:125});
}
