// Exercise the actual login and shell in Chrome, with zero or selected plugins.
import {openBrowser} from './chrome.mjs';
import {spawn,execFileSync} from 'node:child_process';
import {mkdtempSync,readFileSync,realpathSync,rmSync,existsSync,copyFileSync,mkdirSync,readdirSync,writeFileSync} from 'node:fs';
import {basename,dirname,join} from 'node:path';
import {tmpdir} from 'node:os';
import {randomBytes} from 'node:crypto';
import {fileURLToPath} from 'node:url';
import {createServer} from 'node:net';
import {setTimeout as delay} from 'node:timers/promises';
import assert from 'node:assert/strict';
const cwd=fileURLToPath(new URL('..',import.meta.url));
const python=process.env.FIELDDECK_PYTHON||[join(cwd,'.venv/Scripts/python.exe'),join(cwd,'.venv/bin/python')].find(existsSync)||'python3';
const root=realpathSync(tmpdir()),parent=mkdtempSync(join(root,'fielddeck-qa-')),state=join(parent,'identity');
const server=createServer();
await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
const port=server.address().port;
await new Promise(resolve=>server.close(resolve));
const example=process.argv[2]==='--example';
const plugins=example?'example':process.argv[2]||'';
// Physically exclude every bundled window, simulator, native driver and vendor
// asset. The documentation example must run against the published API alone.
function exampleApp(){
  const app=join(parent,'app');
  const doc=readFileSync(join(cwd,'docs/plugins.md'),'utf8');
  for(const [dir,language,target] of [['web','js','index.js'],['server','python','__init__.py']]){
    const plugin=join(app,dir,'plugins','example');
    mkdirSync(plugin,{recursive:true});
    for(const file of readdirSync(join(cwd,dir),{withFileTypes:true})){
      if(!file.isFile()||dir==='server'&&!['accounts.py','bridge.py','host_tools.py','hosts.py','kernel.py','identity.py','manifest.py','presets.py','remote_server.py'].includes(file.name))continue;
      copyFileSync(join(cwd,dir,file.name),join(app,dir,file.name));
    }
    const source=doc.replaceAll('\r','').split('```'+language+'\n')[1]?.split('\n```')[0];
    assert(source);writeFileSync(join(plugin,target),source+'\n');
  }
  mkdirSync(join(app,'server','transports'),{recursive:true});
  for(const file of ['VERSION','server/plugins/__init__.py','server/transports/__init__.py','server/transports/remote.py','server/transports/ssh.py'])
    copyFileSync(join(cwd,file),join(app,file));
  return app;
}
const base='http://127.0.0.1:'+port+'/';
let gateway,b;
try{
  const directory=example?exampleApp():cwd;
  execFileSync(python,['server/accounts.py','--state',state,'init'],{cwd:directory,windowsHide:true});
  gateway=spawn(python,['server/bridge.py','--state',state,'--host','127.0.0.1','--port',String(port),'--plugins',plugins],
    {cwd:directory,windowsHide:true,stdio:['ignore','ignore','inherit']});
  const stopped=new Promise(resolve=>gateway.once('exit',resolve));
  for(let i=0;i<50;i++){
    if(gateway.exitCode!==null)throw Error('gateway failed');
    if(await fetch(base).then(r=>r.ok).catch(()=>false))break;
    await delay(100);
  }
  b=await openBrowser();
  await b.rpc('Network.enable');
  b.on('Network.responseReceived',e=>{if(e.response.status>=400)console.warn('HTTP',new URL(e.response.url).pathname,e.response.status);});
  b.on('Network.webSocketHandshakeResponseReceived',e=>console.log('socket',e.response.status));
  b.on('Network.loadingFailed',e=>{if(e.errorText!=='net::ERR_ABORTED')console.log('failed',e.type,e.errorText,e.blockedReason)});
  const js=b.js;
  const wait=async(expr,stage)=>{try{await b.until(()=>js(expr));}catch{throw Error(stage+' failed ('+await js('document.title+" / "+(document.querySelector("#error")?.textContent||"")')+')');}};
  await b.size();
  await b.rpc('Page.navigate',{url:base});
  await wait('typeof document.querySelector("#sign-in")?.onsubmit==="function"','login form');
  if(process.env.FIELDDECK_SCREEN)await b.screenshot(join(process.env.FIELDDECK_SCREEN,'login.png'));
  const pass=readFileSync(join(state,'initial-password'),'utf8').trim();
  await js('(()=>{const f=document.querySelector("#sign-in");f.username.value="admin";f.password.value='+JSON.stringify(pass)+';f.requestSubmit();return true})()');
  await wait('!document.querySelector("#change")?.hidden && document.querySelector("#change")!==null','require change');
  const replacement=randomBytes(24).toString('base64url');
  await js('(()=>{const f=document.querySelector("#change");f.password.value=f.confirm.value='+JSON.stringify(replacement)+';f.requestSubmit();return true})()');
  await wait('document.querySelector("#connection")?.textContent==="网关在线"','connect');
  assert(!existsSync(join(state,'initial-password')));
  assert(!await js('document.cookie.includes("fielddeck")'));
  async function reload(){
    const loaded=new Promise(resolve=>b.on('Page.loadEventFired',resolve));
    await b.rpc('Page.reload',{ignoreCache:true});
    await Promise.race([loaded,delay(6000,null,{ref:false}).then(()=>{throw Error('reload timed out')})]);
  }
  await reload();
  await wait('document.querySelector("#connection")?.textContent==="网关在线"','reload with cookie');
  if(!plugins){
    assert.equal(await js('document.querySelectorAll(".pane").length'),1);
    assert(!await js('document.querySelector("#stop-btn")!==null'));
    assert(!await js('performance.getEntriesByType("resource").some(r=>r.name.includes("/plugins/"))'));
  }
  if(example){
    await js('document.querySelector("#commands-btn").click();true');
    await js('(()=>{const q=document.querySelector("#palette-input");q.value="打开示例";q.dispatchEvent(new InputEvent("input"));document.querySelector(".palette-option").click();return true})()');
    await wait('document.querySelector("#floating-layer .floating-pane[data-type=example] .pane-body")?.textContent==="Hello"','sample plugin RPC');
    assert.equal(await js('document.querySelectorAll("#tabs [role=tab]").length'),1);
    console.log('PASS: documented plugin running alone, browser command → floating window → authenticated backend → Hello');
  }
  await js('document.querySelector("#commands-btn").click();true');
  await wait('document.querySelector("#command-palette").open','palette');
  await js('(()=>{const q=document.querySelector("#palette-input");q.value="向右拆分窗口";q.dispatchEvent(new InputEvent("input"));document.querySelector(".palette-option").click();return true})()');
  await wait('document.querySelectorAll(".pane").length>=2','split');
  async function press(code,key,modifiers){
    for(const type of ['rawKeyDown','keyUp'])await b.rpc('Input.dispatchKeyEvent',{type,code,key,modifiers,windowsVirtualKeyCode:key.toUpperCase().charCodeAt(0)});
  }
  const openKeys=async()=>{
    await js('Array.from(document.querySelectorAll("#tools button")).find(b=>b.title==="快捷键").click();true');
    await wait('!!document.querySelector(".key-filter")','shortcut editor');
  };
  await openKeys();
  if(process.env.FIELDDECK_SCREEN)await b.screenshot(join(process.env.FIELDDECK_SCREEN,'shortcuts.png'));
  await js('(()=>{const q=document.querySelector(".key-filter");q.value="折叠";q.dispatchEvent(new InputEvent("input"));document.querySelector("[data-command=\\\"pane.fold\\\"] .key-bind").click();return true})()');
  await press('KeyD','D',9);
  assert.match(await js('document.querySelector(".key-note").textContent'),/已分配/);
  await press('KeyM','m',3);
  await wait('document.querySelector(".key-reset")!=null','rebind');
  await js('document.querySelector("#dismiss").click();true');
  await reload();
  await wait('document.querySelector("#connection")?.textContent==="网关在线"','reload key');
  await press('KeyM','m',3);
  await wait('document.querySelector(".pane.focused.folded")!=null','persisted binding');
  await openKeys();
  await js('document.querySelector(".key-reset").click();document.querySelector("#dismiss").click();true');
  await press('KeyM','m',3);
  assert.equal(await js('document.querySelector(".pane.focused.folded")!=null'),true);
  console.log('PASS Chrome: shortcut search, conflict feedback, remap, reload and reset');
  await js('document.querySelector("#auth-btn").click();document.querySelector(".logout").click();true');
  await wait('document.querySelector("#sign-in")!==null','logout');
  assert.equal(await js('fetch("/api/health").then(r=>r.status)'),401);
  assert.deepEqual(b.exceptions,[]);
  console.log('PASS Chrome: forced password change, HttpOnly, reload, plugin selection, palette, split, logout');
  gateway.kill();await stopped;
}finally{
  if(b?.exceptions.length)console.log(b.exceptions.map(x=>x?.split('\n').slice(0,3)));
  if(b)await b.close();
  if(gateway&&gateway.exitCode===null){gateway.kill();await delay(350);}
  const target=realpathSync(parent);
  if(dirname(target)===root&&/^fielddeck-qa-[a-z0-9]+$/i.test(basename(target)))
    rmSync(target,{recursive:true,force:true,maxRetries:5,retryDelay:250});
}
