import fs from 'node:fs';
const PORT = process.argv[2] || '9241';
const ACTION = process.argv[3] || 'upload';
const FILE = process.argv[4] || '/tmp/jfattack2/web-upload-probe.bin';
const sleep = (ms) => new Promise(r => setTimeout(r, ms));
async function targets() { const r = await fetch(`http://127.0.0.1:${PORT}/json/list`); return r.json(); }
const list = await targets();
const page = list.find(t => t.type === 'page' && (t.url || '').includes('3000')) || list.find(t => t.type === 'page');
let ws, seq = 0; const pending = new Map();
ws = new WebSocket(page.webSocketDebuggerUrl);
await new Promise((res, rej) => { ws.addEventListener('open', res); ws.addEventListener('error', rej); });
ws.addEventListener('message', (ev) => { const m = JSON.parse(ev.data); if (m.id && pending.has(m.id)) { const {resolve,reject}=pending.get(m.id); pending.delete(m.id); m.error?reject(new Error(JSON.stringify(m.error))):resolve(m.result); } });
const send = (method, params={}) => new Promise((resolve,reject)=>{ const id=++seq; pending.set(id,{resolve,reject}); ws.send(JSON.stringify({id,method,params})); });
const ev = async (expr) => { const r = await send('Runtime.evaluate',{expression:expr,returnByValue:true,awaitPromise:true}); if (r.exceptionDetails) throw new Error(JSON.stringify(r.exceptionDetails).slice(0,300)); return r.result.value; };
const sleepMs = sleep;
console.log('page', page.url);
if (ACTION === 'upload') {
  // 确保在磁盘列表页
  let body = await ev('document.body.innerText');
  if (!body.includes(FILE.split('/').pop())) {
    // 进入 clean 磁盘（若在磁盘列表页）
    await ev(`(()=>{const els=[...document.querySelectorAll('div,button,a')].filter(e=>(e.innerText||'').trim().startsWith('clean')); if(els.length){els[els.length-1].click(); return 'clicked'} return 'notfound'})()`);
    await sleep(3000);
  }
  const doc = await send('DOM.getDocument', {depth: -1});
  const q = await send('DOM.querySelector', {nodeId: doc.root.nodeId, selector: 'input[type=file]'});
  console.log('file input nodeId', q.nodeId);
  await send('DOM.setFileInputFiles', {files: [FILE], nodeId: q.nodeId});
  await sleep(5000);
  body = await ev('document.body.innerText');
  console.log('after upload body contains filename:', body.includes(FILE.split('/').pop()));
  console.log(body.slice(0,300));
} else if (ACTION === 'download') {
  const name = FILE;
  // 进入 clean 磁盘
  const body0 = await ev('document.body.innerText');
  if (!body0.includes(name)) {
    await ev(`(()=>{const els=[...document.querySelectorAll('div,button,a')].filter(e=>(e.innerText||'').trim().startsWith('clean')); if(els.length){els[els.length-1].click(); return 'clicked'} return 'notfound'})()`);
    await sleep(3000);
  }
  fs.mkdirSync('/tmp/jfattack2/web_downloads', {recursive:true});
  try { await send('Browser.setDownloadBehavior', {behavior:'allow', downloadPath:'/tmp/jfattack2/web_downloads', eventsEnabled:true}); }
  catch(e) { try { await send('Page.setDownloadBehavior', {behavior:'allow', downloadPath:'/tmp/jfattack2/web_downloads'}); } catch(e2) { console.log('download behavior err', e2.message); } }
  const ok = await ev(`(()=>{const rows=[...document.querySelectorAll('.list-row')]; const row=rows.find(r=>r.innerText.includes(${JSON.stringify(name)})); if(!row) return 'row_not_found'; const r=row.getBoundingClientRect(); row.dispatchEvent(new MouseEvent('contextmenu',{bubbles:true,cancelable:true,clientX:r.left+20,clientY:r.top+10})); return 'contextmenu'})()`);
  console.log('ctx', ok);
  await sleep(800);
  const clicked = await ev(`(()=>{const els=[...document.querySelectorAll('[role=menuitem],button,div')].filter(e=>(e.innerText||'').trim()==='下载'); if(els.length){els[0].click(); return 'clicked_download'} return 'no_download_menu'})()`);
  console.log('download click', clicked);
  await sleep(4000);
  console.log('downloads', fs.readdirSync('/tmp/jfattack2/web_downloads'));
}
ws.close();
