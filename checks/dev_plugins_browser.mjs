// Run "node checks/dev_plugins_browser.mjs" with Linux Python, or add --wsl [PYTHONPATH] on Windows.
import {spawn} from 'node:child_process';
import {once} from 'node:events';
import {createInterface} from 'node:readline';
import {fileURLToPath} from 'node:url';
import {join} from 'node:path';
import assert from 'node:assert/strict';
import {openBrowser} from './chrome.mjs';

const cwd=fileURLToPath(new URL('..',import.meta.url));
const wsl=process.argv[2]==='--wsl';
const python=process.env.FIELDDECK_PYTHON||'python3';
const commands=wsl?['wsl.exe','--exec',...(process.argv[3]?['env','PYTHONPATH='+process.argv[3]]:[]),python]:[python];
const fixture=spawn(commands[0],[...commands.slice(1),'-B','checks/dev_plugins_fixture.py'],
  {cwd,windowsHide:true,stdio:['pipe','pipe','inherit']});
const stopped=once(fixture,'close');
const lines=createInterface({input:fixture.stdout})[Symbol.asyncIterator]();
let b;
async function receive(){
  const {value,done}=await lines.next();
  if(done)throw Error('Temporary Linux gateway exited');
  return JSON.parse(value);
}
async function inspect(){fixture.stdin.write('inspect\n');return receive();}
try{
  const {url,password}=await receive();
  b=await openBrowser();
  const {js,rpc}=b;
  const wait=async(expr,stage=expr)=>{
    try{await b.until(async()=>{
      try{return await js(expr);}
      catch(e){
        if(/execution context was destroyed|cannot find context with specified id/i.test(e.message))return false;
        throw e;
      }
    },12000);}
    catch{throw Error('Failed: '+stage+' · '+await js('document.body.innerText.slice(-500)')+' · '+b.exceptions.join(' / '));}
  };
  const click=sel=>js('document.querySelector('+JSON.stringify(sel)+').click();true');
  const key=async(code,key,modifiers=0)=>{
    for(const type of ['keyDown','keyUp'])await rpc('Input.dispatchKeyEvent',{type,code,key,modifiers});
  };
  const change=async(scope,text)=>{
    await js('document.querySelector('+JSON.stringify(scope+' .cm-content')+').focus();true');
    await key('KeyA','a',2);await rpc('Input.insertText',{text});
    await wait('!document.querySelector('+JSON.stringify(scope+' .file-dirty')+').hidden','editor marks a dirty document');
  };
  async function command(query,title){
    await key('KeyP','P',10);
    await wait('document.querySelector("#command-palette")?.open');
    await rpc('Input.insertText',{text:query});
    await wait('document.querySelector(".palette-option[aria-selected=true] .palette-title")?.textContent==='+JSON.stringify(title),'palette '+title);
    await key('Enter','Enter');
    await wait('!document.querySelector("#command-palette").open');
  }
  const selected='document.querySelector(".workspace-tab.selected .workspace-tab-select")';
  const tab=i=>js('document.querySelectorAll(".workspace-tab-select")['+i+'].click();true');
  const floatIds=()=>js('Array.from(document.querySelectorAll("#floating-layer .floating-pane"),el=>el.dataset.pane)');
  const paneSel=id=>'#floating-layer .floating-pane[data-pane='+JSON.stringify(id)+']';
  const countFloats=()=>js('document.querySelectorAll("#floating-layer .floating-pane").length');
  const dirty=scope=>'document.querySelector('+JSON.stringify(scope+' .file-dirty')+')?.hidden===false';
  const content=scope=>'document.querySelector('+JSON.stringify(scope+' .cm-content')+')?.textContent';
  let confirms=0,accept=false;
  b.on('Page.javascriptDialogOpening',event=>{
    if(event.type==='confirm')confirms++;
    rpc('Page.handleJavaScriptDialog',{accept}).catch(()=>{});
  });
  await b.size(1500,860);
  await rpc('Page.navigate',{url});
  await wait('typeof document.querySelector("#sign-in")?.onsubmit==="function"');
  await js('(()=>{const f=document.querySelector("#sign-in");f.username.value="admin";f.password.value='+JSON.stringify(password)+';f.requestSubmit();return true})()');
  await wait('document.querySelector(".xterm")&&document.querySelector(".rv-file-entry")','plugins attached');
  assert.equal(await js(selected+'.textContent'),'终端与文件');
  assert.equal(await js('document.querySelector(".rv-files").textContent.includes(".env")'),false);
  assert.equal(await js('performance.getEntriesByType("resource").some(e=>e.name.endsWith("/files/editor.js"))'),false);
  const initialTabs=await js('document.querySelectorAll(".workspace-tab").length');
  const screenshot=name=>process.env.FIELDDECK_SCREEN?b.screenshot(join(process.env.FIELDDECK_SCREEN,name+'.png')):null;
  await screenshot('developer');
  await command('?sample','sample.py');
  await wait('document.querySelectorAll("#floating-layer .floating-pane[data-type=files]").length===1','sample opens as floating window');
  const sampleId=await js('document.querySelector("#floating-layer .floating-pane.focused[data-type=files]").dataset.pane');
  const samplePane=paneSel(sampleId);
  assert.equal(await js('document.querySelectorAll(".workspace-tab").length'),initialTabs);
  await wait(content(samplePane)+'?.includes("hello")');
  await wait('document.querySelector('+JSON.stringify(samplePane+' .file-list [aria-current]')+')');
  await change(samplePane,'draft in memory');
  assert(!await js('JSON.stringify(localStorage).includes("draft in memory")'));
  await click(samplePane+' .fold');
  await wait('!document.querySelector('+JSON.stringify(samplePane+' .cm-content')+')');
  await click(samplePane+' .fold');
  await wait(content(samplePane)+'==="draft in memory"&&'+dirty(samplePane));
  await click('#new-tab');
  await wait('document.querySelectorAll(".workspace-tab").length==='+(initialTabs+1));
  await tab(0);
  await wait(content(samplePane)+'==="draft in memory"&&'+dirty(samplePane));
  await click(samplePane+' .rv-files-bar [title="返回上一级"]');
  await click(samplePane+' .close-float');
  assert.equal(confirms,2);
  assert.equal(await js(content(samplePane)),'draft in memory');
  fixture.stdin.write('drop\n');
  await wait('document.querySelector("#connection")?.textContent==="正在重连"','test disconnect');
  await wait(content(samplePane)+'==="draft in memory"&&'+dirty(samplePane),'draft after reconnect');
  await js('document.querySelector('+JSON.stringify(samplePane+' .cm-content')+').focus();true');await key('KeyS','s',2);
  await wait('document.querySelector('+JSON.stringify(samplePane+' .file-status')+')?.textContent.includes("已保存")');
  assert.equal((await inspect()).content,'draft in memory');
  await change(samplePane,"print('local edit')");
  await screenshot('editor-dark');
  await click('#theme');await screenshot('editor-light');
  await b.size(580,760);
  await wait('document.querySelector('+JSON.stringify(samplePane+' [data-detail=summary] .cm-editor')+')');
  assert.equal(await js('getComputedStyle(document.querySelector('+JSON.stringify(samplePane+' .file-list')+')).display'),'none');
  await screenshot('editor-summary');
  await b.size(1500,860);
  const beforeSecond=await floatIds();
  await command('?sample','sample.py');
  await wait('document.querySelectorAll("#floating-layer .floating-pane").length==='+(beforeSecond.length+1),'second sample opens as floating window');
  const secondId=(await floatIds()).find(id=>!beforeSecond.includes(id));
  const secondPane=paneSel(secondId);
  await wait(content(secondPane)+'==="draft in memory"');
  await change(secondPane,'second writer');await key('KeyS','s',2);
  await wait('document.querySelector('+JSON.stringify(secondPane+' .file-status')+')?.textContent.includes("已保存")');
  await js('document.querySelector('+JSON.stringify(samplePane+' .cm-content')+').focus();true');
  await wait(content(samplePane)+'?.includes("local edit")');
  await key('KeyS','s',2);
  await wait('document.querySelector('+JSON.stringify(samplePane+' .rv-file-notice')+')?.textContent.includes("已变更")');
  assert.equal((await inspect()).content,'second writer');
  assert(await js(dirty(samplePane)));
  await screenshot('editor-conflict');
  const beforeDisk=await floatIds();
  await click(samplePane+' .rv-file-notice button');
  await wait('document.querySelectorAll("#floating-layer .floating-pane").length==='+(beforeDisk.length+1),'disk version opens as floating window');
  const diskId=(await floatIds()).find(id=>!beforeDisk.includes(id));
  const diskPane=paneSel(diskId);
  await wait(content(diskPane)+'==="second writer"');
  await js('document.querySelector('+JSON.stringify(samplePane+' .cm-content')+').focus();true');
  await wait(content(samplePane)+'?.includes("local edit")');
  accept=true;await click(samplePane+' .rv-files-bar [title="重新载入"]');accept=false;
  await wait(content(samplePane)+'==="second writer"');
  await click(samplePane+' .rv-files-bar [title="返回上一级"]');
  await wait('!document.querySelector('+JSON.stringify(samplePane+' .cm-content')+')&&document.querySelector('+JSON.stringify(samplePane+' .rv-file-entry')+')');
  console.log('PASS Chrome: floating file search, lazy CodeMirror, buffers across fold/tab/disconnect, close protection, Ctrl+S, conflicts and themes');
  const beforeRaw=await floatIds();
  const raw="sleep 1; printf 'x' >> launches; printf 'BG_%s\\n' 42";
  await command('> '+raw,raw);
  await wait('document.querySelectorAll("#floating-layer .floating-pane").length==='+(beforeRaw.length+1),'raw command opens floating terminal');
  const rawId=(await floatIds()).find(id=>!beforeRaw.includes(id));
  const rawPane=paneSel(rawId);
  await wait('document.querySelector('+JSON.stringify(rawPane+' .xterm')+')');
  await click(rawPane+' .fold');
  await tab(initialTabs);
  await b.until(async()=> (await inspect()).launches==='x');
  await tab(0);await click(rawPane+' .fold');
  await wait('document.querySelector('+JSON.stringify(rawPane+' .xterm-rows')+')?.textContent.includes("BG_42")','background xterm output');
  await js('document.querySelector('+JSON.stringify(rawPane+' .xterm-helper-textarea')+').focus();true');
  const beforeTask=await floatIds();
  await command('Fixture task','Fixture task');
  await wait('document.querySelectorAll("#floating-layer .floating-pane").length==='+(beforeTask.length+1),'project task opens floating terminal');
  const taskId=(await floatIds()).find(id=>!beforeTask.includes(id));
  const taskPane=paneSel(taskId);
  await wait('document.querySelector('+JSON.stringify(taskPane+' .xterm-rows')+')?.textContent.includes("TASK_42")','project task');
  assert.equal(await js('document.querySelectorAll(".workspace-tab").length'),initialTabs+1);
  assert.equal(await countFloats(),5);
  assert.equal((await inspect()).launches,'xt');
  assert(!await js('JSON.stringify(localStorage).includes("launches")'));
  await screenshot('terminal-task');
  let reloaded=false;
  b.on('Page.loadEventFired',()=>{reloaded=true;});
  await rpc('Page.reload',{ignoreCache:true});
  await b.until(()=>reloaded);
  await wait('document.querySelectorAll(".workspace-tab").length==='+(initialTabs+1)+'&&document.querySelectorAll("#floating-layer .floating-pane").length===5&&document.querySelector('+JSON.stringify(taskPane+' .xterm-rows')+')?.textContent.trim().length>0');
  await wait('document.querySelector('+JSON.stringify(rawPane+' .xterm-rows')+')?.textContent.trim().length>0');
  assert.equal((await inspect()).launches,'xt');
  assert.deepEqual(b.exceptions,[]);
  console.log('PASS Chrome: local xterm, floating windows, background output, independent Bash/tasks, no command storage or replay');
}finally{
  if(b){
    if(b.exceptions.length)console.error(b.exceptions);
    await b.close();
  }
  fixture.stdin.end('stop\n');
  await stopped;
}
