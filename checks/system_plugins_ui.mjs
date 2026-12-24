// UI regression against the real shell and deterministic synthetic WebSocket data.
// No gateway, Linux commands, accounts, or network services are required.
import {openBrowser} from './chrome.mjs';
import {createServer} from 'node:http';
import {readFile} from 'node:fs/promises';
import {extname,join} from 'node:path';
import assert from 'node:assert/strict';
import {fileURLToPath} from 'node:url';

const web=fileURLToPath(new URL('../web/',import.meta.url));
const boot={apiVersion:1,version:'QA',hostname:'lab-device',hostId:'local',user:{name:'admin',role:'admin'},
  plugins:{system:['system.read','system.details'],services:['services.read','services.logs','services.manage']}};
const server=createServer(async(req,res)=>{
  try{
    if(req.url==='/api/bootstrap'){
      res.setHeader('Content-Type','application/json');res.end(JSON.stringify(boot));return;
    }
    const file=req.url==='/'?'index.html':req.url.slice(1);
    if(!/^[\w./-]+\.(js|html|css)$/.test(file)||file.includes('..'))throw Error();
    res.setHeader('Content-Type',({'.html':'text/html','.js':'text/javascript','.css':'text/css'})[extname(file)]);
    res.end(await readFile(join(web,file)));
  }catch{res.writeHead(404).end();}
});
await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
const base='http://127.0.0.1:'+server.address().port+'/';

function mockSocket(boot){
  const GiB=1024**3;
  let n=0;
  window.sent=[];
  window.WebSocket=class {
    static OPEN=1;
    readyState=1;
    constructor(){setTimeout(()=>this.emit({op:'hello',...boot,extensions:{}}),5);}
    emit(data){this.onmessage({data:JSON.stringify(data)});}
    send(data){
      const packet=JSON.parse(data),{op,id,scope,stream}=packet;
      window.sent.push(packet);
      const reply=result=>queueMicrotask(()=>this.emit({op,id,...result}));
      if(op==='system.snapshot'){
        ++n;
        const sample={timestamp:Date.now()+n*1700,uptime:9183+n,load:[1.3,.9,.4],
          host:{name:'lab-device',model:'NVIDIA Jetson Orin NX Seeed recomputer classic Super',
            os:'Ubuntu 22.04.5 LTS',kernel:'5.15.148-tegra',arch:'aarch64',processor:'Arm Cortex-A78AE',
            physical:8,logical:8,l4t:'36.4.3',volume:'/dev/nvme0n1p1',fs:'ext4'},
          cpu:{percent:40+Math.sin(n)*13,cores:[15,21,34,53,8,82,74,11],mhz:1920},gpu:{percent:17+n%24,mhz:306},
          memory:{total:15.3*GiB,used:5.7*GiB,available:9.6*GiB,percent:37.3+n%3},
          disk:{total:232*GiB,used:147*GiB,free:85*GiB,percent:63.4},
          swap:{total:7.6*GiB,used:.2*GiB,percent:2.6},
          temperatures:['cpu','gpu','soc0','soc1','soc2','tj'].map((name,i)=>({name,celsius:40.2+i})),
          network:['eth0','wlan0','docker0','lo'].map((name,i)=>({name,loop:i===3,up:i<2,speed:i===0?1000:null,
            inbound:i===0?1350000+n%6*125000:42,outbound:i===0?420000+n%4*54000:0,rx:2*GiB,tx:GiB,drops:0,errors:0}))};
        if(packet.processes){
          sample.processCount=426;
          sample.processes=Array.from({length:426},(_,i)=>({pid:821+i,name:['python3','systemd','worker','<img src=x>','node'][i%5],
            status:i%3?'sleeping':'running',created:1234,threads:1+i%12,cpu:74/(i+1),rss:2.9*GiB/(i+1)}));
        }
        if(packet.connections){
          sample.connections=[{protocol:'TCP',local:'127.0.0.1:8100',remote:'127.0.0.1:8101',pid:829,status:'ESTABLISHED'}];
          sample.connectionCount=1;
        }
        reply(sample);
      }else if(op==='system.process')reply({redacted:true});
      else if(op==='services.list'){
        const units=Array.from({length:130},(_,i)=>({
          unit:i===0?'fixture.service':'worker-'+i+'.service',description:'Local test service '+i,
          managed:scope==='user'&&!i&&boot.user.role==='admin',active:i===1?'failed':'active',enabled:i%3?'disabled':'enabled',
          sub:i===1?'failed':'running',load:'loaded'}));
        reply({scope,units});
      }else if(op==='services.follow'){
        reply({ok:true});
        queueMicrotask(()=>this.emit({...packet,id:undefined,op:'services.log',stream,scope,dropped:3,
          lines:Array.from({length:60},(_,i)=>({time:Date.now()-i*1000,priority:i%12?6:4,message:'Fixture record '+i+' <img src=x>'}))}));
      }else if(op==='services.action')reply({ok:true});
      else if(op!=='services.unfollow')throw Error('Unknown operation '+op);
    }
  };
}

let b;
try{
  b=await openBrowser();
  const js=b.js,wait=s=>b.until(()=>js(s));
  const click=s=>js('document.querySelector('+JSON.stringify(s)+').click();true');
  const shot=async key=>{
    if(process.env.FIELDDECK_SCREEN)await b.screenshot(join(process.env.FIELDDECK_SCREEN,'system_plugins_'+key+'.png'));
  };
  const type=(sel,value)=>js('(()=>{const input=document.querySelector('+JSON.stringify(sel)+');input.value='+
    JSON.stringify(value)+';input.dispatchEvent(new Event("input"));return true})()');
  async function visit(){
    await b.rpc('Page.addScriptToEvaluateOnNewDocument',{source:'('+mockSocket.toString()+')('+JSON.stringify(boot)+')'});
    await b.rpc('Page.navigate',{url:base});
    await wait('document.querySelector(".sys-row") && document.querySelector(".sys-if")');
  }
  await b.size();await visit();
  assert.equal(await js('document.querySelectorAll(".sys-core").length'),8);
  assert.equal(await js('document.querySelector(".sys-processes .sys-col-name button")!==null'),true);
  assert.equal(await js('document.querySelectorAll(".sys-processes .sys-row").length<50'),true);
  assert.equal(await js('document.querySelector(".sys-pane img")'),null);
  await js('document.querySelector(".sys-hold").click();true');
  await type('.sys-tasks input','python');
  assert.equal(await js('document.querySelector(".sys-grid-rows .sys-col-name button").textContent'),'python3');
  await click('.sys-grid-rows .sys-col-name button');await wait('document.querySelector(".sys-detail code")?.textContent.includes("已隐藏")');
  await click('#dismiss');await type('.sys-tasks input','');
  await click('.sys-hold');
  await click('.sys-processes .sys-columns .sys-col-pid button');
  assert.equal(await js('document.querySelector(".sys-processes .sys-col-pid").getAttribute("aria-sort")'),'descending');
  await click('.sys-switch');await wait('document.querySelector(".sys-connections .sys-row .sys-col-local")?.textContent.includes("8100")');
  await click('.sys-switch');
  await shot('desktop');
  await click('#theme');await b.size(1040,720);await wait('document.querySelector(".sys-overview").clientWidth<410');
  await shot('medium');
  await b.size(390,840);await wait('document.querySelector(".sys-tasks").parentNode.dataset.detail==="summary"');
  await shot('mobile');
  await b.size(1440,900);
  await click('#presets [title="服务管理"]');
  await wait('document.querySelector(".svc-line")!=null');
  await click('.svc-scopes [data-scope="user"]');
  await wait('document.querySelector(".svc-actions [data-action=restart]")!=null&&document.querySelector(".svc-line")!=null');
  assert.equal(await js('document.querySelector(".svc-unit .svc-state").textContent'),'运行中');
  assert.equal(await js('document.querySelector(".svc-line img")'),null);
  await shot('services');
  await click('.svc-actions [data-action=restart]');
  assert.equal(await js('sent.filter(m=>m.op==="services.action").length'),0);
  await click('.svc-confirm-actions button:first-child');
  await click('.svc-actions [data-action=restart]');await click('.svc-perform');
  assert.equal(await js('sent.find(m=>m.op==="services.action")?.confirm'),true);
  await click('.svc-pause');
  assert.equal(await js('sent.at(-1).op'),'services.unfollow');
  await click('.svc-pause');await wait('document.querySelector(".svc-line")!=null');
  await click('[data-type="services"] .fold');
  assert.equal(await js('sent.at(-1).op'),'services.unfollow');
  await click('[data-type="services"] .fold');await wait('document.querySelector(".svc-line")!=null');
  await b.size(390,840);await wait('document.querySelector(".svc-pane").parentNode.dataset.detail==="summary"');
  await click('.svc-row');await wait('document.querySelector(".svc-line")!=null');
  await shot('services_mobile');
  await click('.svc-back');
  assert.equal(await js('sent.at(-1).op'),'services.unfollow');
  await click('#presets [title="设备监控"]');
  await js('localStorage.clear();true');
  await b.size();
  boot.user.role='viewer';boot.plugins={system:['system.read'],services:['services.read']};
  await visit();
  assert.equal(await js('document.querySelector(".sys-switch").hidden'),true);
  assert.equal(await js('document.querySelector(".sys-processes .sys-row button")===null'),true);
  await click('#presets [title="服务管理"]');
  await wait('document.querySelector(".svc-row")!==null');
  assert.equal(await js('document.querySelector(".svc-log").hidden'),true);
  assert.equal(await js('sent.some(m=>m.op==="services.follow")'),false);
  assert.deepEqual(b.exceptions,[]);
  console.log('PASS system and services UI: shell, charts, sorting, filtering, responsive panes, permissions, confirmation, log lifecycle');
}finally{
  if(b?.exceptions.length)console.error(b.exceptions);
  if(b)await b.close();
  server.close();
}
