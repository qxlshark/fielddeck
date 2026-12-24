// Chrome integration against a disposable bench profile. --fixture edits only the staging test file.
import {openBrowser} from './chrome.mjs';
import {signIn} from './browser_login.mjs';
import {execFileSync} from 'node:child_process';
import {createHash,X509Certificate} from 'node:crypto';
import {existsSync,mkdirSync} from 'node:fs';
import {join} from 'node:path';
import assert from 'node:assert/strict';
import {setTimeout as delay} from 'node:timers/promises';
const url=new URL(process.env.FIELDDECK_URL||process.env.ROBOT_CONSOLE_URL);
const fixture=process.argv.includes('--fixture'),viewer=process.argv.includes('--viewer');
const hostOnly=process.argv.includes('--host-only');
if(url.protocol!=='https:'||fixture&&url.port==='8765')throw Error('Use an isolated HTTPS deployment for fixture checks');
const host=process.env.FIELDDECK_SSH_HOST||process.env.ROBOT_SSH_HOST;
if(!host)throw Error('Set FIELDDECK_SSH_HOST (legacy: ROBOT_SSH_HOST)');
const certificate=execFileSync('ssh',['-o','BatchMode=yes',host,'cat ~/.config/fielddeck/server.crt 2>/dev/null || cat ~/.config/robot-console/server.crt'],{windowsHide:true});
const pin=createHash('sha256').update(new X509Certificate(certificate).publicKey.export({type:'spki',format:'der'})).digest('base64');
const b=await openBrowser(['--ignore-certificate-errors-spki-list='+pin]);
const js=b.js;
const click=s=>js('document.querySelector('+JSON.stringify(s)+').click();true');
const wait=async (q,name)=>{try{await b.until(()=>js(q),12000)}catch{throw Error(name+' did not become ready')}};
const type=(s,t)=>js('(()=>{const i=document.querySelector('+JSON.stringify(s)+');i.value='+JSON.stringify(t)+';i.dispatchEvent(new InputEvent("input",{bubbles:true}));return true})()');
const nav=name=>js('Array.from(document.querySelectorAll("#presets .nav-item")).find(t=>t.textContent.trim()==='+JSON.stringify(name)+').click();true');
async function key(code,key,modifiers=0){
  for(const type of ['rawKeyDown','keyUp'])
    await b.rpc('Input.dispatchKeyEvent',{type,key,code,modifiers,windowsVirtualKeyCode:key.length===1?key.toUpperCase().charCodeAt(0):35});
}
const dir=process.env.FIELDDECK_SCREEN||'.test-results';
if(!existsSync(dir))mkdirSync(dir,{recursive:true});
const snap=name=>b.screenshot(join(dir,(hostOnly?'host-only-':'')+(viewer?'observer-':'')+name+'.png'));
try{
  await b.size(1440,900);
  await b.rpc('Page.navigate',{url:url.href});
  await signIn(js,{preset:'system',username:viewer?'viewer':'bench'});
  await wait('document.querySelectorAll(".sys-core").length===8&&document.querySelector(".sys-processes")?.textContent.length>80','CPU and processes');
  assert.equal(await js('document.querySelectorAll("#canvas .pane").length'),3);
  assert.equal(await js('!!document.querySelector("#stop-btn:not([hidden])")'),false);
  await delay(Number(process.env.FIELDDECK_CHART_WARMUP_MS)||2400);
  await snap('system');
  console.log('PASS 8 cores, processes and overview',await js('document.querySelectorAll(".sys-if").length'),'interfaces');
  if(hostOnly){
    assert.equal(await js('document.querySelector("#stop-btn")'),null);
    assert.equal(await js('performance.getEntriesByType("resource").some(e=>e.name.includes("/plugins/ros2/"))'),false);
    assert.equal(await js('document.querySelectorAll("#presets [data-canvas]").length'),viewer?2:3);
    await click('#commands-btn');
    await wait('document.querySelector("#command-palette").open&&!document.querySelector(".palette-info")?.textContent','load tasks');
    const titles=await js('Array.from(document.querySelectorAll(".palette-title"),e=>e.textContent)');
    assert.equal(titles.some(t=>t.includes('ROS 2')),false);
    assert.equal(titles.includes('检查工作目录磁盘空间'),!viewer);
    await click('.palette-esc');
    console.log('PASS no ROS dependencies, actions or tasks in the standalone configuration');
  }
  await click('.sys-processes .sys-col-pid button');
  assert.notEqual(await js('document.querySelector(".sys-processes .sys-col-pid").getAttribute("aria-sort")'),'none');
  assert.equal(await js('document.querySelector(".sys-switch").hidden'),viewer);
  if(!viewer){
    await click('.sys-switch');
    await wait('document.querySelectorAll(".sys-connections .sys-row").length>0','active network connections');
    await click('.sys-addresses');
    assert(await js('document.querySelectorAll(".sys-address-list dd").length>0'));
    await click('#dismiss');await click('.sys-switch');
  }
  console.log('PASS process ordering and network detail permissions');
  await type('.sys-tasks input','__NO_SUCH_PROCESS__');
  await delay(180);
  assert(!await js('document.querySelector(".sys-processes").innerText.includes("systemd")'));
  await type('.sys-tasks input','');
  await click('.sys-hold');
  assert.equal(await js('document.querySelector(".sys-hold").getAttribute("aria-pressed")'),'true');
  await click('.sys-hold');
  await click('#theme');await delay(360);await snap('system-light');
  await click('#theme');
  await b.size(1024,650);await delay(500);await snap('system-small');
  await b.size(420,860);await delay(500);await snap('system-mobile');
  await b.size(1440,900);await delay(350);
  await click('#commands-btn');await type('#palette-input','任务管理器');await delay(350);await snap('palette');
  await click('.palette-esc');
  await click('.pane.focused [data-pane-menu]');await click('#pane-menu button');await delay(220);
  assert(!await js('document.querySelector(".picker").textContent.includes("配对")'));
  assert.equal(await js('document.querySelector(".picker").textContent.includes("Bash")'),!viewer);
  await snap('library');
  await click('#dismiss');
  console.log('PASS filter, pause, dark/light, responsive layout, command search, role-specific library');
  if(fixture){
    await nav('服务管理');
    await click('[data-scope="user"]');await type('.svc-toolbar input','fielddeck-test');
    await wait('document.querySelector(".svc-row .svc-name")?.textContent==="fielddeck-test.service"','test service');
    await click('.svc-row');
    if(viewer){
      assert.equal(await js('document.querySelectorAll(".svc-actions button").length'),0);
      assert(await js('document.querySelector(".svc-log").hidden'));
    }else{
      await wait('document.querySelector(".svc-log").textContent.includes("FIELDDECK_QA_FIXTURE_STARTED")','user journal');
      await snap('services');
      await click('.svc-actions button:not([disabled])');
      assert(await js('document.querySelector(".svc-confirm").innerText.includes("fielddeck-test.service")'));
      await click('.svc-confirm-actions button');
    }
    console.log('PASS service inventory, journal permission and action confirmation');
  }
  if(!viewer&&fixture){
    await click('#commands-btn');await type('#palette-input','? qa-interface-check.txt');
    await wait('document.querySelector(".palette-title")?.textContent.includes("qa-interface-check.txt")','find fixture file');
    await click('.palette-option');
    await wait('document.querySelector(".cm-content")?.innerText.includes("Fielddeck")','CodeMirror 6');
    await js('document.querySelector(".cm-content").focus();true');
    await key('End','End',2);
    await b.rpc('Input.insertText',{text:' / saved'});
    await wait('document.querySelector(".file-dirty")?.hidden===false','modified state');
    await click('#canvas .fold');
    assert(!await js('!!document.querySelector(".cm-content")'));
    await click('#canvas .fold');
    await wait('document.querySelector(".cm-content")?.innerText.includes("saved")','restored draft');
    await js('document.querySelector(".cm-content").focus();true');
    await key('KeyS','s',2);
    await wait('document.querySelector(".file-dirty")?.hidden===true','Ctrl+S');
    await snap('files');
    console.log('PASS CodeMirror file search, edit, draft on fold and save');
  }
  assert.deepEqual(b.exceptions,[]);
  await click('#auth-btn');await click('.logout');
  await wait('!!document.querySelector("#sign-in")','logout');
} catch (e){
  await snap('dashboard-failure').catch(()=>{});
  console.error('Exception count', b.exceptions.length, 'UI notice',await js('document.getElementById("toast")?.textContent.slice(0,120)').catch(()=>''));
  throw e;
} finally {await b.close();}
