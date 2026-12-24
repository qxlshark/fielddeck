// Run on the operator PC with Node.js, Chromium and SSH access to the simulation host.
import {spawn,execFileSync} from 'node:child_process';
import {existsSync,mkdtempSync,realpathSync,rmSync,writeFileSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {basename,dirname,join} from 'node:path';
import assert from 'node:assert/strict';
import {createHash,X509Certificate} from 'node:crypto';
import {signIn} from './browser_login.mjs';
import {migrateLegacyWorkspace,workspaceSmoke} from './workspace_smoke.mjs';
const options=process.argv.slice(2);
const workspaceOnly=options.includes('--workspace-only');
const positional=options.filter(arg=>arg!=='--workspace-only');
if(positional.length>1||positional.some(arg=>arg.startsWith('--'))) {
  throw Error('Usage: node checks/browser_smoke.mjs [--workspace-only] [screenshot.png]');
}
const screenshot=positional[0];
const domain=Number(process.env.ROS_DOMAIN_ID||83);
const host=process.env.FIELDDECK_SSH_HOST||process.env.ROBOT_SSH_HOST;
const url=process.env.FIELDDECK_URL||process.env.ROBOT_CONSOLE_URL;
if(!host||!url)throw Error('Set FIELDDECK_SSH_HOST and FIELDDECK_URL (legacy: ROBOT_SSH_HOST, ROBOT_CONSOLE_URL)');
const executable=[process.env.FIELDDECK_CHROME,process.env.CHROME,'C:/Program Files/Google/Chrome/Application/chrome.exe','C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe','/usr/bin/chromium'].find(p=>p&&existsSync(p));
if(!executable)throw Error('Set FIELDDECK_CHROME or CHROME to the Chromium executable');
const certificate=execFileSync('ssh',['-o','BatchMode=yes',host,'cat ~/.config/fielddeck/server.crt 2>/dev/null || cat ~/.config/robot-console/server.crt'],{windowsHide:true});
const spki=new X509Certificate(certificate).publicKey.export({type:'spki',format:'der'});
const pin=createHash('sha256').update(spki).digest('base64');
const tempRoot=realpathSync(tmpdir()),profile=mkdtempSync(join(tempRoot,'fielddeck-ui-'));
const browser=spawn(executable,['--headless=new','--incognito','--remote-debugging-pipe','--no-first-run','--disable-extensions','--disable-background-networking','--disable-sync','--no-proxy-server','--ignore-certificate-errors-spki-list='+pin,'--user-data-dir='+profile,'about:blank'],{stdio:['ignore','ignore','ignore','pipe','pipe'],windowsHide:true});
const exited=new Promise(resolve=>browser.once('close',resolve));
let serial=0,pending=new Map(),buffer='',session;
const errors=[];
function rpc(method,params={},sessionId=session) {
  return new Promise((resolve,reject)=>{
    const id=++serial;const timeout=setTimeout(()=>{pending.delete(id);reject(Error('CDP timeout: '+method));},15000);
    pending.set(id,m=>{clearTimeout(timeout);if(m.error)reject(Error(method+': '+m.error.message));else resolve(m.result);});
    browser.stdio[3].write(JSON.stringify({id,method,params,sessionId})+'\0');
  });
}
browser.stdio[4].setEncoding('utf8');
browser.stdio[4].on('data',chunk=>{buffer+=chunk;let end;while((end=buffer.indexOf('\0'))!==-1){const msg=JSON.parse(buffer.slice(0,end));buffer=buffer.slice(end+1);if(msg.id){pending.get(msg.id)?.(msg);pending.delete(msg.id);}else if(msg.method==='Runtime.exceptionThrown')errors.push(msg.params.exceptionDetails.exception?.description||msg.params.exceptionDetails.text);}});
const sleep=ms=>new Promise(r=>setTimeout(r,ms));
async function js(expression){const r=await rpc('Runtime.evaluate',{expression,returnByValue:true,awaitPromise:true});if(r.exceptionDetails)throw Error(r.exceptionDetails.exception?.description||r.exceptionDetails.text);return r.result.value;}
async function wait(expr,msg){
  for(let n=0;n<90;n++){
    try {
      if(await js(expr))return;
    } catch(error) {
      if(!/execution context was destroyed|cannot find context with specified id/i.test(error.message))throw error;
    }
    await sleep(130);
  }
  const state=await js(`({cmd:window.testWire?.cmd,odom:window.testWire?.odom,
    pane:document.querySelector(".focused")?.dataset.type,dialog:document.querySelector("dialog[open]")?.id,
    tabs:document.querySelectorAll("#tabs [role=tab]").length,
    options:Array.from(document.querySelectorAll("#command-palette[open] .palette-title"),e=>e.textContent).slice(0,6)})`);
  throw Error('Timed out: '+msg+' '+JSON.stringify(state)+' '+errors.join(', '));
}
function click(sel){return js('document.querySelector('+JSON.stringify(sel)+').click()');}
async function mouseAt(point){await rpc('Input.dispatchMouseEvent',{type:'mouseMoved',...point,buttons:0});}
async function clickAt(point){
  await mouseAt(point);
  await rpc('Input.dispatchMouseEvent',{type:'mousePressed',...point,button:'left',buttons:1,clickCount:1});
  await rpc('Input.dispatchMouseEvent',{type:'mouseReleased',...point,button:'left',buttons:0,clickCount:1});
}
async function tapAt(point){
  await rpc('Input.dispatchTouchEvent',{type:'touchStart',touchPoints:[point]});
  await rpc('Input.dispatchTouchEvent',{type:'touchEnd',touchPoints:[]});
}
function centerOf(expression){return js(`(()=>{const r=(${expression}).getBoundingClientRect();return {x:r.left+r.width/2,y:r.top+r.height/2}})()`);}
const drawerClosed='document.querySelector("#sidebar").inert';
const canvasBounds='document.querySelector("#canvas").getBoundingClientRect().toJSON()';
async function hoverDrawer(){
  await mouseAt(await centerOf('document.querySelector("#sidebar-edge")'));
  // Wait for the opening animation before aiming at an item in the drawer.
  await wait(`!(${drawerClosed}) && (()=>{const s=document.querySelector('#sidebar'),r=s.getBoundingClientRect();return r.width>0&&r.left>=-1&&s.contains(document.elementFromPoint(r.left+r.width/2,r.top+r.height/2))})()`,'drawer opened by hovering the edge');
}
async function leaveDrawer(){
  await mouseAt(await centerOf('document.querySelector("#canvas")'));
  await wait(drawerClosed,'drawer closed after moving into the workspace');
}
async function nav(name){
  await hoverDrawer();
  const target=`Array.from(document.querySelectorAll('#sidebar .nav-item')).find(b=>b.textContent.trim()===${JSON.stringify(name)})`;
  const point=await centerOf(target);
  assert.equal(await js(`(${target}).contains(document.elementFromPoint(${point.x},${point.y}))`),true,'sidebar item receives the pointer: '+name);
  await clickAt(point);
  await leaveDrawer();
}
async function checkDesktopFrame(){
  assert.equal(await js(drawerClosed),true,'sidebar is collapsed on first load');
  const edge=await js('document.querySelector("#sidebar-edge").getBoundingClientRect().toJSON()');
  assert.ok(edge.left<=1&&edge.right<=8&&edge.width>0,'narrow left-edge hover target');
  const compact=await js(`(()=>{
    const header=document.querySelector('header');
    const title=header.querySelector('#tabs [role=tab][aria-selected=true]');
    if(!title)return false;
    const elements=[title,...['#sidebar-btn','#new-tab','#stop-btn'].map(s=>document.querySelector(s))];
    const rects=elements.map(e=>e.getBoundingClientRect());
    const gap=document.querySelector('#canvas').getBoundingClientRect().top-header.getBoundingClientRect().bottom;
    return rects.every(r=>r.width>0)&&Math.max(...rects.map(r=>r.top))<Math.min(...rects.map(r=>r.bottom))&&gap>=-1&&gap<=16;
  })()`);
  assert.equal(compact,true,'active tab and controls share one row directly above the canvas');
  const bounds=await js(canvasBounds);
  await hoverDrawer();
  assert.deepEqual(await js(canvasBounds),bounds,'opening overlay leaves every canvas edge fixed');
  await leaveDrawer();
  assert.deepEqual(await js(canvasBounds),bounds,'retracting overlay leaves every canvas edge fixed');
  await rpc('Emulation.setTouchEmulationEnabled',{enabled:true,maxTouchPoints:1});
  try{
    await tapAt(await centerOf('document.querySelector("#sidebar-btn")'));
    await wait(`!(${drawerClosed})`,'touch navigation button opens sidebar');
    await tapAt(await centerOf('document.querySelector("#clock")'));
    await wait(drawerClosed,'tap outside closes sidebar');
  }finally{await rpc('Emulation.setTouchEmulationEnabled',{enabled:false});}
}
async function key(type,key,code,modifiers=0){
  const special={Space:32,Enter:13,Escape:27,ArrowLeft:37,ArrowUp:38,ArrowRight:39,ArrowDown:40,Equal:187,Minus:189};
  const vk=code.startsWith('Key')?code.charCodeAt(3):special[code];
  await rpc('Input.dispatchKeyEvent',{type,key,code,modifiers,windowsVirtualKeyCode:vk});
}
const pane=type=>'[data-type="'+type+'"]';
const timeout=setTimeout(()=>{browser.kill();process.exit(2);},210000);
try{
  const targets=await rpc('Target.getTargets');const targetId=targets.targetInfos.find(t=>t.type==='page').targetId;
  session=(await rpc('Target.attachToTarget',{targetId,flatten:true})).sessionId;
  await rpc('Page.enable');await rpc('Runtime.enable');
  await rpc('Emulation.setDeviceMetricsOverride',{width:1440,height:900,deviceScaleFactor:1,mobile:false});
  await rpc('Emulation.setFocusEmulationEnabled',{enabled:true});
  await rpc('Page.addScriptToEvaluateOnNewDocument',{source:`
    window.testPad={connected:true,id:'Test standard controller',mapping:'standard',axes:[0,0,0,0],buttons:Array.from({length:17},()=>({value:0,pressed:false}))};
    Object.defineProperty(navigator,'getGamepads',{value:()=>[window.testPad]});
    const Native=window.WebSocket;
    window.testWire={authRequests:0,commandPtys:[],closedPtys:[],ptyOutput:{},backgroundResultTabs:{},videoSockets:new Set()};
    addEventListener('fielddeck:video-frame',e=>{testWire.lastFrame=e.detail;});
    const instances=[];
    let terminalConstructor;
    Object.defineProperty(window,'Terminal',{configurable:true,
      get:()=>terminalConstructor,set:value=>{
        terminalConstructor=new Proxy(value,{construct(fn,args,newTarget){
          const term=Reflect.construct(fn,args,newTarget);instances.push(term);return term;
        }});
      }
    });
    window.testTerminalText=id=>{
      const term=instances.find(t=>t.element?.isConnected&&t.element.closest('[data-pane]')?.dataset.pane===id);
      if(!term)return '';
      const b=term.buffer.active;
      return Array.from({length:b.length},(_,i)=>b.getLine(i)?.translateToString(true)||'').join('\\n');
    };
    window.WebSocket=class extends Native {
      constructor(...args){super(...args);
        if(new URL(this.url).pathname==='/video'){
          testWire.videoSockets.add(this);this.addEventListener('close',()=>testWire.videoSockets.delete(this));
        }
        this.addEventListener('message',e=>{
        if(typeof e.data!=='string')return;
        const m=JSON.parse(e.data);
        if(m.op==='hello')testWire.hello=m.extensions.ros2;
        if(m.key==='odom')testWire.odom=m.data;
        if(m.op==='pty-data'){
          testWire.ptyOutput[m.id]=((testWire.ptyOutput[m.id]||'')+m.data).slice(-32768);
          if(!testWire.backgroundResultTabs[m.id]&&testWire.ptyOutput[m.id].includes('FIELDDECK_BACKGROUND_42'))
            testWire.backgroundResultTabs[m.id]=document.querySelector('#tabs [role=tab][aria-selected=true]')?.dataset.tab;
        }
      });}
      send(m){const p=JSON.parse(m);
        if(${workspaceOnly}&&['cmd','goal','stop'].includes(p.op)){
          sessionStorage.setItem('fielddeck.test.blockedMotion','1');
          throw Error('Motion is disabled in workspace-only regression');
        }
        if(['cmd','subscribe','stop'].includes(p.op))testWire[p.op]=p;
        if(p.op==='auth')testWire.authRequests++;
        if(p.op==='pty-open'&&p.command)testWire.commandPtys.push(p.id);
        if(p.op==='pty-close')testWire.closedPtys.push(p.id);
        super.send(m);}
    };
  `});
  await rpc('Page.navigate',{url});await signIn(js);await wait('document.querySelector(".rv-feed")?.dataset.ready==="true" && testWire.lastFrame?.width>0 && document.querySelector(".rv-point-count")?.textContent.includes(",")','decoded camera and ROS point map');
  assert.equal(await js('testWire.hello.mode'),'simulation');assert.equal(await js('testWire.hello.domain'),domain);
  assert.equal(await js('window.isSecureContext'),true);assert.equal(await js('document.querySelectorAll(".pane").length'),4);
  await checkDesktopFrame();
  console.log('PASS single-row desktop toolbar, edge hover, automatic retraction, stable canvas geometry and touch navigation');
  if(screenshot){await sleep(900);const out=await rpc('Page.captureScreenshot',{format:'png'});writeFileSync(screenshot,Buffer.from(out.data,'base64'));}
  console.log('PASS PC LAN HTTPS, secure context, four live ROS panes and decoded camera');
  await migrateLegacyWorkspace({js,rpc,wait,nav});
  assert.equal(await js('testWire.hello.mode'),'simulation');
  assert.equal(await js('testWire.hello.domain'),domain);
  await workspaceSmoke({js,rpc,wait,key,hoverDrawer,leaveDrawer,clickAt,centerOf});
  assert.equal(await js('testWire.hello.mode'),'simulation');assert.equal(await js('testWire.hello.domain'),domain);
  if(workspaceOnly){
    assert.equal(await js('sessionStorage.getItem("fielddeck.test.blockedMotion")'),null,'workspace actions must not issue motion commands');
    console.log('PASS workspace-only regression completed with command, goal and stop frames disabled');
  } else {
  await click('#theme');assert.equal(await js('document.documentElement.dataset.theme'),'light');await click('#theme');
  await nav('窗口树');await click('.layout-tree-row [data-action=fold]');await js('document.querySelector("dialog").open && document.querySelector("#dismiss").click()');
  await wait('!!document.querySelector("#canvas [data-group]") && !testWire.subscribe.keys.length && !document.querySelector("#canvas canvas")','fold whole root and unsubscribe');
  await click('#canvas [data-group] button');await wait('document.querySelector(".rv-feed")?.dataset.ready==="true"','restore root renderers');
  await click('[aria-label="冻结图像"]');await wait('!testWire.videoSockets.size && document.querySelector(".rv-feed")?.dataset.ready==="true"','freezing stops the video channel and preserves the displayed frame');
  await click('[aria-label="恢复实时图像"]');await wait('testWire.videoSockets.size===1 && document.querySelector(".rv-stream-state")?.textContent==="实时"','resume the independent camera stream');
  await click(pane('camera')+' .fold');await wait('!testWire.videoSockets.size && !testWire.subscribe.keys.includes("camera") && !document.querySelector(".rv-feed")','fold unregisters camera renderer and subscription');await click(pane('camera')+' .fold');
  await click('#add-pane');assert.equal(await js('document.querySelectorAll(".pane").length'),5);assert.equal(await js('document.querySelectorAll("#floating-layer .floating-pane").length'),1);await click('#floating-layer .empty-pane button');await js('Array.from(document.querySelectorAll(".picker button")).find(b=>b.textContent.includes("雷达扫描")).click()');await wait('testWire.subscribe.keys.includes("lidar")','selecting content in floating pane');await key('keyDown','W','KeyW',10);await key('keyUp','W','KeyW',10);assert.equal(await js('document.querySelectorAll(".pane").length'),4);assert.equal(await js('document.querySelectorAll("#floating-layer .floating-pane").length'),0);
  await key('keyDown','+','Equal',9);await key('keyUp','+','Equal',9);await wait('document.querySelectorAll(".pane").length===5','Windows Terminal split');
  await key('keyDown','ArrowLeft','ArrowLeft',1);await key('keyUp','ArrowLeft','ArrowLeft',1);
  assert.notEqual(await js('document.querySelector(".focused").dataset.type'),'empty');
  const savedTree='(()=>{const w=JSON.parse(localStorage.getItem("fielddeck.workspace.v2"));const t=w.tabs.find(t=>t.id===w.activeTab);return t.canvases.find(c=>c.id===t.activeCanvas).tree})()';
  const before=await js(savedTree);await key('keyDown','ArrowRight','ArrowRight',9);await key('keyUp','ArrowRight','ArrowRight',9);
  assert.notDeepEqual(await js(savedTree),before);
  console.log('PASS fold/unsubscribe, panel library, splits, close, focus and resize shortcuts, light theme');
  await nav('输入调试');await click(pane('gamepad')+' .fold');await js('document.querySelector(\'[data-type="camera"]\').focus()');await wait('testWire.odom && document.hasFocus()','focused camera');
  await js('testPad.axes[1]=-.8;testPad.axes[2]=.4;testPad.buttons[7].value=.5');await wait('testWire.cmd?.x>.6 && testWire.cmd?.w<-.2 && testWire.odom.vx>.5','closed gamepad moves simulation while looking at camera');
  await js('testPad.buttons[6].value=.5');await wait('testWire.cmd?.x>.1 && testWire.cmd.x<.2','partial trigger brake overrides throttle');
  await js('testPad.buttons[6].value=1');await wait('testWire.cmd.x===0 && testWire.odom.vx===0','full trigger brake');await js('testPad.axes.fill(0);testPad.buttons.forEach(v=>v.value=0)');
  await click(pane('keyboard')+' .fold');await key('keyDown','w','KeyW');await wait('testWire.cmd.x>.4 && testWire.odom.vx>.4','keyboard drives with diagnostic folded');
  await key('keyDown',' ','Space');await wait('testWire.stop && testWire.odom.vx===0','keyboard stop');await key('keyUp',' ','Space');await key('keyUp','w','KeyW');
  await sleep(130); // Let the 20 Hz input loop observe neutral after releasing the stop key.
  const point=await js('(()=>{const r=document.querySelector(".rv-feed").getBoundingClientRect();return {x:r.x+r.width/2,y:r.y+r.height/2}})()');
  await rpc('Input.dispatchMouseEvent',{type:'mousePressed',...point,button:'left',buttons:1,modifiers:1,clickCount:1});
  await rpc('Input.dispatchMouseEvent',{type:'mouseMoved',x:point.x,y:point.y-50,buttons:1,modifiers:1});
  await wait('testWire.odom.vx>.25','proportional mouse drive over camera');
  await rpc('Input.dispatchMouseEvent',{type:'mouseReleased',x:point.x,y:point.y-50,button:'left',buttons:0,modifiers:1,clickCount:1});
  await wait('testWire.odom.vx===0','mouse release stops motion');
  console.log('PASS gamepad, keyboard and proportional mouse drive through ROS odometry while diagnostics are folded, brake priority and release-to-stop');
  await nav('导航与建图');await wait('document.querySelector(".rv-gnss-readout")?.textContent.includes("°")','GNSS map');await nav('终端与文件');
  await wait('document.querySelector(".xterm") && document.querySelector(".rv-file-entry")','authenticated Bash and files views');
  await click('.rv-file-entry');await wait('!document.querySelector(".rv-path").textContent.endsWith("/")','file browser directory change');
  await click(pane('terminal')+' .fold');await click(pane('terminal')+' .fold');await wait('document.querySelector(".xterm")','terminal reattach');
  console.log('PASS GNSS, authenticated Bash and directory listing');
  }
  assert.deepEqual(errors,[]);console.log('PASS no uncaught browser exceptions');
} finally {
  clearTimeout(timeout);await rpc('Browser.close',{},undefined).catch(()=>browser.kill());await exited;
  const target=realpathSync(profile);
  if(dirname(target)===tempRoot && /^fielddeck-ui-[a-z0-9]+$/i.test(basename(target))) {
    rmSync(target,{recursive:true,force:true,maxRetries:3,retryDelay:250});
  }
}
