import {icon,mark} from './icons.js';
import {bindSidebar} from './sidebar.js';
import {presets,typeInfo,leaf,split,leaves,visibleNodes,reachable,update} from './model.js';
import {loadWorkspace,storeWorkspace,currentCanvas,canvasLeaves} from './workspace.js';
import {workspaceNavigation} from './workspace-ui.js';
import {workspaceActions} from './workspace-actions.js';
import {createPalette} from './command-palette.js';
import {requestClient} from './requests.js';
import {showTree,groupBar} from './layout-tree.js';
import {pluginHost,mountPlugin,decodePacket} from './plugin-host.js';
import {readable} from './commands.js';
import {shortcutEditor} from './shortcuts.js';
import {accountDialog} from './account.js';
import {computeZMap,normalizeZ,nextFloatRect,clampFloatRect,createFloatingController} from './floating.js';

const $=s=>document.querySelector(s),dialog=$('#dialog'),popup=$('#pane-menu');
const title=n=>typeInfo(n.type)[0];
const response=await fetch('/api/bootstrap',{cache:'no-store'});
if(!response.ok){location.replace('/');throw Error('登录已失效');}
const boot=await response.json();
sessionStorage.removeItem('fielddeck.token');
let ws,hello,retry=500,toastTimer,ending=false,defaultHostId='local';
let workspace,canvasModel,tree,floats=[],focused,zoomed,actions,palette,floatingCtrl;
const panes=new Map(),latest=new Map(),hosts=new Map();
function cloneHost(h){
  const copy={...h,endpoints:(h.endpoints||[]).map(e=>({...e})),capabilities:[...(h.capabilities||[])],link:{...(h.link||{})}};
  if(h.missingRequirements&&typeof h.missingRequirements==='object'){
    copy.missingRequirements=Object.fromEntries(
      Object.entries(h.missingRequirements).map(([k,v])=>[k,Array.isArray(v)?v.map(i=>({...i})):[]])
    );
  }
  if(Array.isArray(h.remotePlugins))copy.remotePlugins=[...h.remotePlugins];
  return copy;
}
function formatHostTooltip(hostObj){
  const parts=['主机: '+hostObj.name];
  if(hostObj.site)parts.push(hostObj.site);
  const path=hostObj.link?.path;
  if(path&&path!=='unknown')parts.push(path);
  if(typeof hostObj.link?.rttMs==='number'&&Number.isFinite(hostObj.link.rttMs)){
    parts.push(Math.round(hostObj.link.rttMs)+'ms');
  }
  parts.push(hostObj.online?'在线':'离线');
  if(hostObj.missingRequirements&&Object.keys(hostObj.missingRequirements).length){
    parts.push('缺少依赖: '+Object.keys(hostObj.missingRequirements).join(','));
  }
  return parts.join(' · ');
}
function refreshHostBadges(hostId){
  const hostObj=hosts.get(hostId)||null;
  for(const rec of panes.values()){
    if((rec.hostId||'local')!==hostId)continue;
    const badge=rec.el?.querySelector('.pane-host');
    if(!badge||badge.hidden)continue;
    badge.classList.toggle('offline',!hostObj||!hostObj.online);
    badge.title=hostObj?formatHostTooltip(hostObj):('主机未配置或无访问权限 · '+hostId);
  }
}
function updateHostButton(){
  const btn=$('#host-btn');if(!btn)return;
  btn.hidden=hosts.size<=1;
  if(btn.hidden)return;
  const cur=hosts.get(defaultHostId)||hosts.get('local');
  btn.innerHTML=icon('host',14);btn.append(' '+(cur?.name||defaultHostId));
  btn.title='默认目标主机：'+(cur?.name||defaultHostId)+'（点击切换）';
  btn.classList.toggle('offline',!cur?.online);
}
function syncHosts(list){
  const entries=Array.isArray(list)&&list.length
    ?list
    :[{id:'local',name:boot.hostname,site:'',transport:'local',online:true,generation:1,endpoints:[],capabilities:[],link:{path:'local',rttMs:0,loss:0,bandwidthMbps:null,state:'direct',updatedAt:null}}];
  hosts.clear();
  for(const item of entries){if(item?.id)hosts.set(item.id,cloneHost(item));}
  if(!hosts.has('local')){
    hosts.set('local',{id:'local',name:boot.hostname,site:'',transport:'local',online:true,generation:1,endpoints:[],capabilities:[],link:{path:'local',rttMs:0,loss:0,bandwidthMbps:null,state:'direct',updatedAt:null}});
  }
  if(defaultHostId!=='local'&&!hosts.has(defaultHostId))defaultHostId='local';
  updateHostButton();
}
syncHosts(boot.hosts);
const hostList=()=>Array.from(hosts.values(),cloneHost);
const getHost=(id='local')=>{const h=hosts.get(id);return h?cloneHost(h):null;};
const activeTab=()=>workspace.tabs.find(t=>t.id===workspace.activeTab);
const isConnected=()=>!!hello&&ws?.readyState===WebSocket.OPEN;
function send(msg){if(isConnected()){ws.send(JSON.stringify(msg));return true;}return false;}
const rpc=requestClient(send);
function notify(text){const t=$('#toast');t.textContent=text;t.hidden=false;clearTimeout(toastTimer);toastTimer=setTimeout(()=>t.hidden=true,3400);}
function open(title,html,reset=true){
  popup.hidden=true;if(reset)host.reset('dialog');
  $('.dialog-head h2').textContent=title;
  const body=$('#dialog-body');body.onchange=null;
  if(typeof html==='string')body.innerHTML=html;else body.replaceChildren(html);
  if(!dialog.open)dialog.showModal();
  return dialog;
}
const visible=()=>Array.from(panes,([id,p])=>p.view?{id,type:p.type}:null).filter(Boolean);
const layout=()=>[...(tree?leaves(tree):[]),...floats];
const findFloat=id=>floats.find(f=>f.id===id);
const findNode=id=>findFloat(id)||reachable(tree,id);
const allVisibleIds=()=>[...visibleNodes(tree).map(n=>n.id),...floats.map(f=>f.id)];
const editing=target=>!!document.querySelector('dialog[open]')||!popup.hidden||
  !!target?.closest?.('input,textarea,select,[contenteditable=true],iframe,[data-input-owner]');
function url(path){
  const u=new URL(path,location.href);
  if(u.origin!==location.origin)throw Error('只允许连接当前设备');
  u.protocol=location.protocol==='https:'?'wss:':'ws:';return u.href;
}
function status(value){
  const {mode,protocol,domain,streams}=value??{mode:'',protocol:'Fielddeck',domain:boot.version,streams:hello?host.loaded.length+' 个插件':'等待连接'};
  if(mode!==undefined){$('#mode').textContent=mode;$('#mode').hidden=!mode;}
  if(protocol!==undefined)$('#protocol').textContent=protocol||'Fielddeck';
  if(domain!==undefined)$('#domain').textContent=domain;
  if(streams!==undefined)$('#stream-count').textContent=streams;
}
function publish(key,data){
  latest.set(key,data);
  for(const {view} of panes.values())view?.sample(key,data);
}
function openPane(type,options={}){
  const def=host.panes.get(type);
  if(!def)throw Error('窗口不可用');
  const hostId=options.hostId??defaultHostId;
  return actions.openPane(type,{title:def.title,icon:def.icon,...options,hostId});
}
function paneType(id){
  if(panes.has(id))return panes.get(id).type;
  for(const t of workspace?.tabs||[])for(const canvas of t.canvases){
    const node=canvasLeaves(canvas).find(n=>n.id===id);
    if(node)return node.type;
  }
}
function activeHost(){
  const n=findNode(focused);
  if(n&&!n.axis)return n.hostId||'local';
  return defaultHostId;
}
function setPaneHost(id,nextHostId){
  const n=findNode(id);
  if(!n||n.axis)return false;
  const target=nextHostId||'local';
  if(target!=='local'&&!hosts.has(target)){notify('目标主机不可用 · '+target);return false;}
  const prev=n.hostId||'local';
  if(prev===target)return true;
  if(!guard([n]))return false;
  dispose(id,true,n.type);
  if(target==='local')delete n.hostId;
  else n.hostId=target;
  host.reset('host-changed');
  render();
  return true;
}
async function reportLink(telemetry){
  if(!telemetry||typeof telemetry!=='object'||!isConnected())return null;
  const targetId=telemetry.hostId||'local';
  if(!hosts.has(targetId))return null;
  try{
    const resp=await rpc.request('hosts.reportLink',telemetry);
    const h=hosts.get(targetId);
    if(h&&resp?.link){
      h.link={...h.link,...resp.link};
      refreshHostBadges(targetId);
    }
    return resp;
  }catch{
    return null;
  }
}
const context=()=>({id:focused,type:paneType(focused),hostId:activeHost(),editing:editing(document.activeElement)});
const services={send,request:rpc.request,notify,editing,isConnected,visible,layout,paneType,context,
  hosts:hostList,host:getHost,activeHost,setPaneHost,reportLink,
  getSample:key=>latest.get(key),publish,url,status,openPane,
  palette:prefix=>palette.open(prefix),extension:id=>hello?.extensions?.[id]||{},
  dialog:(title,el)=>open(title,el)};
const host=pluginHost(boot,services);
function guard(nodes){
  return !nodes.some(n=>host.dirty(n.id))||window.confirm('存在未保存的更改，仍要丢弃并关闭吗？');
}
function account(){
  accountDialog(boot,open,notify,()=>{
    host.reset('logout');ending=true;ws?.close();location.replace('/');
  },()=>guard(workspace.tabs.flatMap(t=>t.canvases.flatMap(c=>canvasLeaves(c)))));
}
function settings(){
  const container=document.createElement('div');
  container.innerHTML='<div class="setting">外观<button class="quiet-button" style="width:auto" id="setting-theme"></button></div>';
  open('全局设置',container);
  $('#setting-theme').onclick=()=>{toggleTheme();settings();};
  $('#setting-theme').textContent=document.documentElement.dataset.theme==='dark'?'深色模式':'浅色模式';
  for(const item of host.settings){
    const section=document.createElement('section'),heading=document.createElement('h3');
    heading.textContent=item.title;container.append(heading,section);item.mount(section);
  }
  const meta=document.createElement('p');meta.className='auth-help';
  meta.textContent='Fielddeck '+boot.version+' · 已加载 '+host.loaded.join(' / ');
  if(host.failures.length)meta.textContent+=' · 加载失败 '+host.failures.join(' / ');
  const missing=Object.entries(boot.pluginMeta||{}).flatMap(([id,m])=>(m?.missingRequirements||[]).map(r=>id+': '+r.name));
  if(missing.length)meta.textContent+=' · 缺少外部依赖 '+missing.join(' / ');
  container.append(meta);
}
let shortcuts;
function pick(id){
  const target=findNode(id);
  if(!target||target.axis){notify('请先展开窗口组并选中一个窗口');return;}
  open('选择窗口类型','<div class="picker"></div>');const list=$('.picker');
  for(const [key,def] of host.panes){
    const b=document.createElement('button');
    b.innerHTML=icon(def.icon,19)+'<div><b></b><small></small></div>';
    b.querySelector('b').textContent=def.title;b.querySelector('small').textContent=def.description||'';
    b.onclick=()=>{
      const n=findNode(id);
      if(!n||n.axis||n.type!==key&&!guard([n]))return;
      dialog.close();
      if(n.type!==key){dispose(id,true,n.type);delete n.params;}
      n.type=key;n.folded=false;focusPane(id);render();
    };list.append(b);
  }
  if(!list.childElementCount)list.textContent='当前账号没有可用窗口';
}
function renderHostPicker(titleText,currentId,onSelect){
  open(titleText,'<div class="picker"></div>');const list=$('.picker');
  for(const h of hosts.values()){
    const b=document.createElement('button');
    if(h.id===currentId)b.className='active';
    b.innerHTML=icon('host',19)+'<div><b></b><small></small></div>';
    b.querySelector('b').textContent=h.name+(h.id===currentId?'（当前）':'');
    const parts=[h.id,h.transport,h.online?'在线':'离线'];
    if(h.site)parts.splice(1,0,h.site);
    b.querySelector('small').textContent=parts.join(' · ');
    b.onclick=()=>{dialog.close();onSelect(h);};
    list.append(b);
  }
}
function pickPaneHost(id=focused){
  const target=findNode(id);
  if(!target||target.axis){notify('请先展开窗口组并选中一个窗口');return;}
  renderHostPicker('切换窗口所属主机',target.hostId||'local',h=>setPaneHost(id,h.id));
}
function pickDefaultHost(){
  renderHostPicker('切换默认目标主机',defaultHostId,h=>{
    defaultHostId=h.id;
    updateHostButton();
    notify('默认目标主机已切换为 '+h.name);
  });
}
function theme(mode){
  document.documentElement.dataset.theme=mode;localStorage.setItem('fielddeck.theme',mode);
  $('#theme').innerHTML=icon(mode==='dark'?'sun':'moon',16);$('#theme').title=mode==='dark'?'切换至浅色':'切换至深色';
  host.emit('theme',mode);window.dispatchEvent(new Event('resize'));
}
function toggleTheme(){theme(document.documentElement.dataset.theme==='dark'?'light':'dark');}
function toolButton(ic,label,fn,container){
  const b=document.createElement('button');b.className='nav-item';b.title=label;
  b.innerHTML=icon(ic,17)+'<span>'+label+'</span>';b.onclick=fn;container.append(b);
}
function cycle(step){
  if(zoomed)return;
  const ids=allVisibleIds();if(!ids.length)return;
  focusPane(ids[(ids.findIndex(id=>id===focused)+step+ids.length)%ids.length],true);
}
function registerCore(){
  const add=(id,title,icon,run,keys,extra={})=>host.catalog.add({id,title,icon,run,keys,allowEditing:true,...extra});
  add('workbench.palette','命令面板','command',()=>palette.open(),['Ctrl+Shift+KeyP','Meta+Shift+KeyP'],{hidden:true});
  for(const [direction,name] of Object.entries({up:'上',down:'下',left:'左',right:'右'})){
    const arrow='Arrow'+direction[0].toUpperCase()+direction.slice(1);
    const keys=direction==='right'?['Alt+Shift+Equal','Alt+Shift+NumpadAdd']:direction==='down'?['Alt+Shift+Minus','Alt+Shift+NumpadSubtract']:null;
    add('split.'+direction,'向'+name+'拆分窗口',['up','down'].includes(direction)?'splitY':'splitX',()=>divide(direction),keys);
    add('focus.'+direction,'焦点向'+name+'移动','overview',()=>focusDirection(arrow),'Alt+'+arrow);
    add('resize.'+direction,'向'+name+'调整分隔位置','splitX',()=>resizeFromFocus(arrow),'Alt+Shift+'+arrow,{repeat:true});
  }
  add('split.auto','自动拆分窗口','splitX',()=>divide('auto'),'Alt+Shift+KeyD');
  add('float.new','新建浮动窗口','float',()=>addFloating('empty'));
  add('pane.pin','固定或取消固定浮动窗口','pin',()=>togglePin(focused));
  add('pane.float','将当前窗口转为浮动窗口','float',()=>floatFromCanvas(focused));
  add('close.pane','关闭当前窗口','close',closePane,'Ctrl+Shift+KeyW');
  add('focus.next','下一个窗口','overview',()=>cycle(1),'Alt+PageDown');
  add('focus.previous','上一个窗口','overview',()=>cycle(-1),'Alt+PageUp');
  add('pane.zoom','放大或还原窗口','overview',zoom,'Alt+Shift+KeyZ');
  add('pane.fold','折叠或展开窗口','minus',()=>fold(focused));
  add('layout.saveAs','保存当前窗口布局为…','overview',()=>actions.saveAs(),null,{aliases:['另存为','save layout as']});
  add('layout.switch','切换到窗口布局…','overview',()=>palette.open('layouts'),null,{aliases:['切换布局','switch layout']});
  add('tab.switch','切换标签页','library',()=>palette.open('tabs'));
  add('tab.new','新建标签页','plus',()=>actions.newTab());
  add('window.pick','更换窗口类型','library',()=>pick(focused));
  add('pane.host','切换当前窗口所属主机…','host',()=>pickPaneHost(focused),null,{aliases:['switch host','host','主机']});
  add('host.default','切换默认目标主机…','host',pickDefaultHost,null,{aliases:['default host','target host','默认主机']});
  add('workbench.settings','全局设置','settings',settings);
  add('workbench.keys','快捷键','keyboard',()=>shortcuts(),null,{aliases:['keybindings','shortcuts','热键']});
  add('workbench.theme','切换深浅色','sun',toggleTheme);
  add('account.profile','账号与登录','key',account,null,{aliases:['退出登录','修改密码','logout']});
}
registerCore();
await host.load();
workspace=loadWorkspace();canvasModel=currentCanvas(activeTab());
({tree,focused,zoomed}=canvasModel);
floats=Array.isArray(canvasModel.floats)?canvasModel.floats:(canvasModel.floats=[]);
actions=workspaceActions({state:workspace,open,dialog,saveActive,activate,dropCanvas,refresh:render,notify,guard,openFloating:addFloating});
const drawNavigation=workspaceNavigation({state:workspace,...actions});
for(const [key,[name,ic]] of Object.entries(presets)){
  host.catalog.add({id:'preset.'+key,title:'打开预设布局 · '+name,icon:ic,
    description:'在新标签页中打开',aliases:[key,'模板'],run:()=>actions.openPreset(key)});
}
function binding(id){return readable(host.catalog.get(id)?.bindings[0]||'');}
shortcuts=shortcutEditor(host.catalog,open,notify,()=>{
  $('#commands-btn').title='命令面板（'+binding('workbench.palette')+'）';
});
palette=createPalette({
  commands:()=>host.catalog.all().filter(c=>!c.hidden&&(!c.when||c.when(context()))).map(c=>({
    ...c,tag:c.bindings.length?readable(c.bindings[0]):c.plugin||'命令',run:()=>c.run(context())})),
  layouts:()=>activeTab().canvases.map(c=>({id:c.id,title:c.name,icon:c.icon,description:c===canvasModel?'当前画布':''})),
  tabs:()=>workspace.tabs.map((t,i)=>({id:t.id,title:currentCanvas(t).name,icon:currentCanvas(t).icon,description:'标签页 '+(i+1)+' · '+t.canvases.length+' 个画布'})),
  tasks:async()=> (await Promise.all(host.tasks.map(load=>load()))).flat(),providers:host.providers,
  selectLayout:actions.selectCanvas,selectTab:actions.selectTab,
  onOpen:()=>{popup.hidden=true;host.reset('palette');}
});
$('#commands-btn').innerHTML=icon('command',17);$('#commands-btn').onclick=()=>palette.open();
toolButton('library','窗口库',()=>pick(focused),$('#tools'));toolButton('overview','窗口树',openTree,$('#tools'));
toolButton('keyboard','快捷键',shortcuts,$('#tools'));toolButton('settings','全局设置',settings,$('#tools'));
$('#mark').innerHTML=mark;$('.host-icon').innerHTML=icon('host',18);
$('#host-name').textContent=boot.hostname;$('#host-name').title=boot.hostname;
$('#host-meta').textContent='Fielddeck '+boot.version;
$('#auth-btn').innerHTML=icon('key',14);$('#auth-btn').append(' '+boot.user.name);$('#auth-btn').title='账号与登录';
$('#auth-btn').onclick=account;
if($('#host-btn')){$('#host-btn').onclick=pickDefaultHost;updateHostButton();}
for(const tool of host.tools){
  const b=document.createElement('button');b.id=tool.id;b.title=tool.title;
  b.className=tool.danger?'stop-action':'top-action';b.innerHTML=icon(tool.icon,14);b.append(' '+tool.title);
  b.onclick=tool.run;tool.button=b;$('#plugin-tools').append(b);
}
$('#sidebar-btn').innerHTML=icon('splitX',17);
bindSidebar($('#sidebar'),$('#sidebar-edge'),$('#sidebar-btn'));
$('#dismiss').innerHTML=icon('close',16);$('#dismiss').onclick=()=>dialog.close();
dialog.addEventListener('click',e=>{if(e.target===dialog){const r=dialog.getBoundingClientRect();if(e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom)dialog.close();}});
$('#theme').onclick=toggleTheme;
$('#add-pane').innerHTML=icon('plus',16)+' 添加窗口';$('#add-pane').onclick=()=>addFloating('empty');

function saveActive(){Object.assign(canvasModel,{tree,floats,focused,zoomed});}
function persist(){saveActive();try{storeWorkspace(workspace);}catch{$('#layout-status').textContent='浏览器存储不可用';}}
function nodeElement(id){return panes.get(id)?.el||document.querySelector('[data-group="'+id+'"]');}

function applyZOrder(){
  const zMap=computeZMap(floats);
  for(const f of floats){
    const rec=panes.get(f.id);
    if(rec?.el&&!rec.el.classList.contains('dragging'))rec.el.style.zIndex=String(zMap.get(f.id)??10);
  }
}

function bringToFront(id){
  const f=findFloat(id);if(!f)return;
  const max=normalizeZ(floats);
  if(f.z!==max||floats.filter(w=>w.z===max).length>1){
    f.z=max+1;
    applyZOrder();
    persist();
  }
}

function focusPane(id,move=false){
  if(!id)return;
  const isFloat=!!findFloat(id);
  if(!isFloat&&((zoomed&&zoomed!==id)||!visibleNodes(tree).some(n=>n.id===id)))return;
  if(isFloat)bringToFront(id);
  const changed=focused!==id;focused=id;if(changed)persist();
  for(const [key,v] of panes)v.el.classList.toggle('focused',key===id);
  for(const bar of document.querySelectorAll('[data-group]'))bar.classList.toggle('focused',bar.dataset.group===id);
  if(move)nodeElement(id)?.focus({preventScroll:true});
}

function addFloating(type='empty',{params,beforeOpen,hostId}={}){
  if(layout().length>=24){notify('此布局最多容纳 24 个窗口');return null;}
  const rect=nextFloatRect(floats,$('#floating-layer').getBoundingClientRect());
  const id='p'+crypto.randomUUID().slice(0,12);
  if(beforeOpen?.(id)===false)throw Error('连接尚未就绪，请重试。');
  const targetHost=hostId??defaultHostId;
  const win={id,type,folded:false,pinned:false,z:normalizeZ(floats)+1,...rect};
  if(targetHost&&targetHost!=='local')win.hostId=targetHost;
  if(params)win.params=structuredClone(params);
  floats.push(win);
  focused=win.id;
  render();
  return win.id;
}

function togglePin(id){
  const f=findFloat(id);if(!f)return;
  f.pinned=!f.pinned;
  f.z=normalizeZ(floats)+1;
  focusPane(f.id);
  render();
}

function detachToFloat(paneId,clientX,clientY,paneRect,grabRatioX,grabOffsetY){
  const node=reachable(tree,paneId);
  if(!node||node.axis)return null;
  const layerRect=$('#floating-layer').getBoundingClientRect();
  const cw=Math.max(320,layerRect.width);
  const ch=Math.max(240,layerRect.height);
  const w=Math.round(Math.max(320,Math.min(paneRect.width,cw*0.78)));
  const h=Math.round(Math.max(220,Math.min(paneRect.height,ch*0.78)));
  const x=Math.round(clientX-layerRect.left-w*grabRatioX);
  const y=Math.round(clientY-layerRect.top-grabOffsetY);
  const win=clampFloatRect({
    id:node.id,type:node.type,folded:false,pinned:false,
    z:normalizeZ(floats)+1,x,y,w,h,
    ...(node.hostId&&node.hostId!=='local'?{hostId:node.hostId}:{}),
    ...(node.params?{params:node.params}:{})
  },layerRect);
  tree=update(tree,paneId,()=>null);
  zoomed=null;
  floats.push(win);
  focused=win.id;
  render();
  return win;
}

function floatFromCanvas(id){
  const node=reachable(tree,id);
  if(!node||node.axis)return;
  const el=nodeElement(id);
  const layerRect=$('#floating-layer').getBoundingClientRect();
  const rect=el?.getBoundingClientRect()||{left:layerRect.left+60,top:layerRect.top+60,width:520,height:360};
  detachToFloat(id,rect.left+rect.width/2,rect.top+20,rect,0.5,18);
}

function dockFloat(floatId,targetId,zone){
  const idx=floats.findIndex(f=>f.id===floatId);
  if(idx<0)return;
  const win=floats[idx];
  const makeLeaf=src=>{
    const n={id:src.id,type:src.type,folded:false};
    if(src.hostId&&src.hostId!=='local')n.hostId=src.hostId;
    if(src.params)n.params=src.params;
    return n;
  };
  if(zone==='canvas'&&!tree){
    floats.splice(idx,1);
    tree=makeLeaf(win);
    focused=tree.id;
    zoomed=null;
    render();
    return;
  }
  const target=reachable(tree,targetId);
  if(!target||target.axis)return;
  if(zone==='center'){
    const incoming=makeLeaf(win);
    const outgoing={
      id:target.id,type:target.type,folded:false,
      pinned:win.pinned,z:win.z,x:win.x,y:win.y,w:win.w,h:win.h,
      ...(target.hostId&&target.hostId!=='local'?{hostId:target.hostId}:{}),
      ...(target.params?{params:target.params}:{})
    };
    tree=update(tree,targetId,()=>incoming);
    floats[idx]=outgoing;
    focused=incoming.id;
    zoomed=null;
    render();
    return;
  }
  const axis=(zone==='left'||zone==='right')?'x':'y';
  const before=zone==='left'||zone==='top';
  const incoming=makeLeaf(win);
  floats.splice(idx,1);
  tree=update(tree,targetId,n=>before?split(axis,.5,incoming,n):split(axis,.5,n,incoming));
  focused=incoming.id;
  zoomed=null;
  render();
}

floatingCtrl=createFloatingController({
  canvasEl:$('#canvas'),
  layerEl:$('#floating-layer'),
  overlayEl:$('#dock-overlay'),
  getTree:()=>tree,
  getFloats:()=>floats,
  getPaneEl:id=>panes.get(id)?.el,
  isZoomed:()=>!!zoomed,
  onFocusFloat:id=>focusPane(id),
  onResize:id=>panes.get(id)?.view?.resize?.(),
  onPersist:persist,
  onDragOut:detachToFloat,
  onDock:dockFloat,
});

function dispose(id,permanent=false,type){
  const rec=panes.get(id);try{rec?.view?.destroy?.();}catch(e){console.error(e);}
  if(permanent)host.emit('release',id,type||rec?.type);
  panes.delete(id);
}
function dropCanvas(c){for(const n of canvasLeaves(c))dispose(n.id,true,n.type);}
function activate(c){
  host.reset('canvas');
  for(const id of [...panes.keys()])dispose(id);
  canvasModel=c;tree=c.tree;
  floats=Array.isArray(c.floats)?c.floats:(c.floats=[]);
  focused=c.focused;zoomed=c.zoomed;
  popup.hidden=true;render();
}
function divide(axis,id=focused){
  const source=reachable(tree,id);
  if(!source){addFloating('empty');return;}
  if(layout().length>=24){notify('此布局最多容纳 24 个窗口');return;}
  const r=nodeElement(id)?.getBoundingClientRect();
  const next=leaf('empty',!source.axis&&source.hostId?source.hostId:defaultHostId);if(axis==='auto')axis=(r?.width||1)>(r?.height||1)?'x':'y';
  const before=axis==='up'||axis==='left';
  if(axis==='up'||axis==='down')axis='y';else if(axis==='left'||axis==='right')axis='x';
  zoomed=null;tree=update(tree,id,n=>before?split(axis,.5,next,n):split(axis,.5,n,next));focused=next.id;render();
}
function closePane(targetId=focused){
  const fIdx=floats.findIndex(f=>f.id===targetId);
  if(fIdx>=0){
    const f=floats[fIdx];if(!guard([f]))return;
    dispose(f.id,true,f.type);floats.splice(fIdx,1);
    if(!tree&&!floats.length)tree=leaf();
    focused=allVisibleIds()[0]||null;
    render();return;
  }
  const n=reachable(tree,targetId);if(!n)return;
  if(n.axis){notify('请先展开窗口组，再关闭其中的窗口');return;}
  if(!guard([n]))return;
  dispose(targetId,true,n.type);
  tree=update(tree,targetId,()=>null);
  if(!tree&&!floats.length)tree=leaf();
  focused=allVisibleIds()[0]||null;zoomed=null;render();
}
function fold(id){
  const f=findFloat(id);
  if(f){f.folded=!f.folded;render();return;}
  const n=reachable(tree,id);if(!n)return;
  const contained=!!reachable(n,focused);n.folded=!n.folded;zoomed=null;
  if(contained)focused=visibleNodes(n)[0].id;
  render();
}
function zoom(){
  const n=reachable(tree,focused);if(!n||n.axis)return;
  n.folded=false;zoomed=zoomed===focused?null:focused;render();
}
function openTree(){
  if(!tree&&!floats.length){notify('当前画布为空');return;}
  open('窗口树','<div id="layout-tree"></div>',false);
  drawTree();
}
function drawTree(){
  const container=$('#layout-tree');if(!container)return;
  const control=document.activeElement,previousId=control?.closest?.('[data-node]')?.dataset.node;
  const previousAction=control?.dataset?.action;
  showTree(container,tree,{
    fold,
    divide,
    floats,
    focusFloat:id=>{dialog.close();focusPane(id,true);},
    togglePin,
    closeFloat:closePane,
  });
  if(previousId&&previousAction)container.querySelector('[data-node="'+previousId+'"] [data-action="'+previousAction+'"]')?.focus({preventScroll:true});
}
function menu(id,button){
  focusPane(id);popup.replaceChildren();
  const f=findFloat(id),node=f||reachable(tree,id);
  const showHost=hosts.size>1||(node?.hostId&&node.hostId!=='local');
  const hostItem=showHost?[['pane.host','切换所属主机…']]:[];
  const items=f
    ?[['window.pick'],...hostItem,['pane.pin',f.pinned?'取消固定置顶':'固定置顶（Pin）'],['close.pane','关闭窗口']]
    :[['window.pick'],...hostItem,['pane.float','转为浮动窗口'],['split.right','向右拆分'],['split.down','向下拆分'],['pane.zoom',zoomed?'还原窗口':'放大窗口'],['close.pane','关闭窗口']];
  for(const [key,label] of items){
    const cmd=host.catalog.get(key),b=document.createElement('button');
    b.setAttribute('role','menuitem');b.innerHTML=icon(cmd.icon,15);
    const kbd=document.createElement('kbd');kbd.textContent=binding(key).replaceAll(' + ','+');
    b.append(label||cmd.title,kbd);
    b.onclick=()=>{popup.hidden=true;host.catalog.run(key,context());};popup.append(b);
  }
  popup.hidden=false;const r=button.getBoundingClientRect();popup.style.left=Math.max(4,Math.min(innerWidth-popup.offsetWidth-4,r.right-popup.offsetWidth))+'px';popup.style.top=Math.max(4,Math.min(innerHeight-popup.offsetHeight-4,r.bottom+3))+'px';popup.firstElementChild.focus();
}
document.addEventListener('pointerdown',e=>{if(!popup.hidden&&!popup.contains(e.target)&&!e.target.closest('[data-pane-menu]'))popup.hidden=true;});

function paneDom(n,visible,isFloat=false){
  let rec=panes.get(n.id);
  const paneHostId=n.hostId||'local';
  const hostObj=hosts.get(paneHostId)||null;
  if(!rec){
    const el=document.createElement('section');el.className='pane';el.tabIndex=-1;el.dataset.pane=n.id;
    el.innerHTML='<div class="pane-head"><span class="pane-type-icon"></span><span class="pane-title"></span><span class="pane-host" hidden></span><code class="pane-topic"></code><div class="pane-actions"><button class="pin" title="固定置顶" aria-label="固定置顶"></button><button class="fold"></button><button data-pane-menu title="窗口菜单" aria-label="窗口菜单"></button><button class="close-float" title="关闭窗口" aria-label="关闭窗口"></button></div></div><div class="pane-body"></div>';
    const pinBtn=el.querySelector('.pin');pinBtn.innerHTML=icon('pin',13);pinBtn.onclick=e=>{e.stopPropagation();togglePin(n.id);};
    const more=el.querySelector('[data-pane-menu]');more.innerHTML=icon('more',15);more.onclick=e=>{e.stopPropagation();menu(n.id,more);};
    el.querySelector('.fold').onclick=e=>{e.stopPropagation();fold(n.id);};
    const closeBtn=el.querySelector('.close-float');closeBtn.innerHTML=icon('close',13);closeBtn.onclick=e=>{e.stopPropagation();closePane(n.id);};
    el.onpointerdown=()=>focusPane(n.id);el.onfocusin=()=>focusPane(n.id);
    el.querySelector('.pane-head').ondblclick=e=>{if(!e.target.closest('button'))fold(n.id);};
    rec={el,body:el.querySelector('.pane-body'),type:n.type,hostId:paneHostId,view:null};panes.set(n.id,rec);
  }
  const {el,body}=rec;
  if(rec.hostId!==paneHostId&&rec.view){rec.view.destroy?.();rec.view=null;body.replaceChildren();}
  rec.type=n.type;
  rec.hostId=paneHostId;
  el.classList.toggle('floating-pane',isFloat);
  el.classList.toggle('pinned',isFloat&&!!n.pinned);
  el.classList.toggle('folded',!!n.folded);
  el.classList.toggle('focused',focused===n.id);
  el.dataset.type=n.type;
  el.dataset.host=paneHostId;

  const pinBtn=el.querySelector('.pin');
  pinBtn.classList.toggle('active',isFloat&&!!n.pinned);
  pinBtn.title=n.pinned?'取消固定置顶':'固定置顶（Pin）';
  pinBtn.setAttribute('aria-label',pinBtn.title);
  pinBtn.setAttribute('aria-pressed',String(!!n.pinned));

  if(isFloat){
    el.style.left=n.x+'px';
    el.style.top=n.y+'px';
    el.style.width=n.w+'px';
    el.style.height=n.h+'px';
    floatingCtrl.ensureHandles(el);
  }else{
    el.style.left='';el.style.top='';el.style.width='';el.style.height='';el.style.zIndex='';
    floatingCtrl.removeHandles(el);
  }

  el.querySelector('.pane-type-icon').innerHTML=icon(typeInfo(n.type)[1],16);
  el.querySelector('.pane-title').textContent=title(n);
  const hostBadge=el.querySelector('.pane-host');
  const showHost=paneHostId!=='local'||hosts.size>1;
  hostBadge.hidden=!showHost;
  if(showHost){
    hostBadge.textContent='@'+(hostObj?.name||paneHostId);
    const offline=!hostObj||!hostObj.online;
    hostBadge.classList.toggle('remote',paneHostId!=='local');
    hostBadge.classList.toggle('offline',offline);
    hostBadge.title=hostObj
      ?formatHostTooltip(hostObj)
      :('主机未配置或无访问权限 · '+paneHostId);
  }
  const def=host.panes.get(n.type);
  const extension=()=>services.extension(def?.plugin);
  const topic=rec.view?.topic?.()||(typeof def?.topic==='function'?def.topic(extension()):def?.topic)||typeInfo(n.type)[2];
  function setTopic(t){el.querySelector('.pane-topic').textContent=t;el.querySelector('.pane-head').title=t;}
  setTopic(topic);el.setAttribute('aria-label',title(n)+(showHost?' @'+(hostObj?.name||paneHostId):''));
  const fb=el.querySelector('.fold');fb.title=n.folded?'展开窗口':'折叠窗口';fb.setAttribute('aria-label',fb.title);fb.innerHTML=icon(n.folded?'plus':'minus',13);
  if(!visible||n.folded){if(rec.view){rec.view.destroy?.();rec.view=null;body.replaceChildren();}body.hidden=true;}
  else if(!rec.view){
    body.hidden=false;body.replaceChildren();
    if(!def){
      body.innerHTML='<div class="empty-pane">'+icon('empty',24)+'<span></span><button>选择窗口类型</button></div>';
      body.querySelector('span').textContent=n.type==='empty'?'':'插件未启用或权限不足 · '+n.type;
      body.querySelector('button').onclick=()=>pick(n.id);
    }else if(paneHostId!=='local'&&!hostObj){
      body.innerHTML='<div class="empty-pane">'+icon('host',24)+'<span></span><div class="empty-pane-actions"><button data-switch-host>切换主机</button><button data-close-pane>关闭窗口</button></div></div>';
      body.querySelector('span').textContent='主机未配置或无访问权限 · '+paneHostId;
      body.querySelector('[data-switch-host]').onclick=()=>pickPaneHost(n.id);
      body.querySelector('[data-close-pane]').onclick=()=>closePane(n.id);
    }else if(!isConnected()){
      body.innerHTML='<div class="empty-pane">正在连接设备…</div>';
    }else{
      const scopedRequest=(op,fields={})=>services.request(op,paneHostId==='local'?fields:{hostId:paneHostId,hostGeneration:hosts.get(paneHostId)?.generation,...fields});
      const scopedSend=msg=>services.send(paneHostId==='local'?msg:{hostId:paneHostId,hostGeneration:hosts.get(paneHostId)?.generation,...msg});
      const ctx={...services,can:host.can,id:n.id,type:n.type,hostId:paneHostId,host:()=>getHost(paneHostId),
        request:scopedRequest,send:scopedSend,params:n.params||{},extension,
        setParams:params=>{n.params=structuredClone(params);persist();},
        status:t=>{el.querySelector('.pane-head').title=t||topic;},setTopic};
      try{rec.view=mountPlugin(def,body,ctx);}
      catch(err){body.textContent='此窗口加载失败 · '+err.message;console.error(err);}
    }
  }
  return el;
}
const mobile=matchMedia('(max-width:620px)');
function actualAxis(n){return mobile.matches?'y':n.axis;}
function foldExtent(n,axis){
  if(n.folded)return axis==='y'?38:(n.axis?158:135);
  if(!n.axis)return null;
  const a=foldExtent(n.a,axis),b=foldExtent(n.b,axis);if(a==null||b==null)return null;
  return actualAxis(n)===axis?a+b+8:Math.max(a,b);
}
function size(node,first,second){
  const axis=actualAxis(node),a=foldExtent(node.a,axis),b=foldExtent(node.b,axis);
  first.style.flex=a===null?node.ratio+' 1 0px':'0 1 '+a+'px';second.style.flex=b===null?(1-node.ratio)+' 1 0px':'0 1 '+b+'px';
  if(a!==null&&b===null)second.style.flex='1 1 0px';if(a===null&&b!==null)first.style.flex='1 1 0px';
}
function treeDom(n){
  if(!n.axis)return paneDom(n,true,false);
  if(n.folded){const el=groupBar(n,tree,focusPane,fold);el.classList.toggle('focused',focused===n.id);return el;}
  const el=document.createElement('div'),a=document.createElement('div'),b=document.createElement('div'),g=document.createElement('div');
  el.className='tree '+n.axis;a.className=b.className='slot';g.className='gutter';g.setAttribute('role','separator');g.tabIndex=0;g.setAttribute('aria-label','调整窗口大小');
  a.append(treeDom(n.a));b.append(treeDom(n.b));el.append(a,g,b);size(n,a,b);
  const limit=v=>Math.max(.09,Math.min(.91,v));
  g.onpointerdown=e=>{if(e.button!==0)return;e.preventDefault();g.setPointerCapture(e.pointerId);const axis=actualAxis(n),r=el.getBoundingClientRect();
    g.onpointermove=e=>{n.ratio=limit(axis==='x'?(e.clientX-r.left)/r.width:(e.clientY-r.top)/r.height);size(n,a,b);};};
  g.onlostpointercapture=()=>{g.onpointermove=null;persist();};
  g.onkeydown=e=>{if(!['ArrowLeft','ArrowRight','ArrowUp','ArrowDown'].includes(e.key)||e.altKey)return;e.preventDefault();n.ratio=limit(n.ratio+(['ArrowLeft','ArrowUp'].includes(e.key)?-.04:.04));size(n,a,b);persist();};return el;
}
function render(){
  drawNavigation();
  const visibleCanvas=visibleNodes(tree);
  const enlarged=zoomed&&visibleCanvas.find(n=>n.id===zoomed&&!n.axis);
  if(!enlarged)zoomed=null;
  const allIds=[...visibleCanvas.map(n=>n.id),...floats.map(f=>f.id)];
  if(!allIds.includes(focused))focused=allIds[0]||null;
  const active=new Set([
    ...(enlarged?[enlarged]:visibleCanvas).filter(n=>!n.axis&&!n.folded).map(n=>n.id),
    ...floats.filter(f=>!f.folded).map(f=>f.id)
  ]);
  for(const [id,p] of panes)if(p.view&&!active.has(id)){p.view.destroy?.();p.view=null;p.body.replaceChildren();p.body.hidden=true;}
  if(enlarged){
    $('#canvas').replaceChildren(paneDom(enlarged,true,false));
  }else if(tree){
    $('#canvas').replaceChildren(treeDom(tree));
  }else{
    const empty=document.createElement('div');empty.className='canvas-empty-drop';
    empty.innerHTML=icon('overview',28)+'<span>画布为空</span><small>按住 Shift 将浮动窗口拖入此处停靠，或点击右上角「添加窗口」</small>';
    $('#canvas').replaceChildren(empty);
  }
  const layer=$('#floating-layer');
  const layerRect=layer.getBoundingClientRect();
  const floatEls=floats.map(f=>{
    if(layerRect.width>0&&layerRect.height>0)clampFloatRect(f,layerRect);
    return paneDom(f,true,true);
  });
  layer.replaceChildren(...floatEls);
  applyZOrder();
  for(const {view} of panes.values())view?.resize?.();
  for(const tool of host.tools)tool.button.hidden=!!tool.when&&!tool.when(context());
  host.emit('visibility',services.visible());persist();if(dialog.open)drawTree();
}
function focusDirection(key){
  const el=nodeElement(focused);if(!el||zoomed||findFloat(focused))return;
  const center=el=>{const r=el.getBoundingClientRect();return [r.left+r.width/2,r.top+r.height/2];};
  const [x,y]=center(el),h=key==='ArrowRight'||key==='ArrowLeft',sign=key==='ArrowRight'||key==='ArrowDown'?1:-1;
  const candidates=visibleNodes(tree).filter(n=>n.id!==focused).map(n=>{const [a,b]=center(nodeElement(n.id));const forward=sign*(h?a-x:b-y),side=Math.abs(h?b-y:a-x);return [n.id,forward>1&&forward>=side*.45?forward+2*side:Infinity];}).sort((a,b)=>a[1]-b[1]);
  if(Number.isFinite(candidates[0]?.[1]))focusPane(candidates[0][0],true);
}
function resizeFromFocus(key){
  if(zoomed||findFloat(focused))return;const axis=['ArrowLeft','ArrowRight'].includes(key)?'x':'y';let match;
  function walk(n){if(!n)return false;if(n.id===focused)return true;if(!n.axis||n.folded)return false;const contains=walk(n.a)||walk(n.b);if(contains&&actualAxis(n)===axis&&!match)match=n;return contains;}
  walk(tree);if(match){match.ratio=Math.max(.09,Math.min(.91,match.ratio+(['ArrowLeft','ArrowUp'].includes(key)?-.04:.04)));render();}
}
window.addEventListener('keydown',event=>{
  if(palette.isOpen()||dialog.open)return;
  if(event.key==='Escape'){popup.hidden=true;return;}
  const ctx=context();
  if(host.catalog.handle(event,ctx)||ctx.editing||event.isComposing||event.defaultPrevented)return;
  host.router.route('handle',event);
},true);
function clampFloatsToLayer(){
  if(!floats.length)return;
  const layer=$('#floating-layer');if(!layer)return;
  const layerRect=layer.getBoundingClientRect();
  if(layerRect.width<=0||layerRect.height<=0)return;
  let changed=false;
  for(const f of floats){
    const {x,y,w,h}=f;
    clampFloatRect(f,layerRect);
    if(f.x!==x||f.y!==y||f.w!==w||f.h!==h){
      changed=true;
      const rec=panes.get(f.id);
      if(rec?.el){
        rec.el.style.left=f.x+'px';rec.el.style.top=f.y+'px';
        rec.el.style.width=f.w+'px';rec.el.style.height=f.h+'px';
      }
      rec?.view?.resize?.();
    }
  }
  if(changed)persist();
}
window.addEventListener('resize',clampFloatsToLayer);
window.addEventListener('blur',()=>host.reset('blur'));
window.addEventListener('pagehide',()=>host.reset('pagehide'));
document.addEventListener('visibilitychange',()=>{if(document.hidden)host.reset('hidden');});
document.addEventListener('focusin',e=>{if(editing(e.target))host.reset('editing');});
window.addEventListener('beforeunload',e=>{
  if(!ending&&workspace.tabs.some(t=>t.canvases.some(c=>canvasLeaves(c).some(n=>host.dirty(n.id))))){
    e.preventDefault();e.returnValue=true;
  }
});
function updateConnection(){
  $('#connection').textContent=hello?'网关在线':'正在重连';
  for(const el of [$('#connect-light'),$('#host-light'),$('.foot-protocol .dot')])el.classList.toggle('live',!!hello);
  status({protocol:'Fielddeck',domain:boot.version,streams:hello?host.loaded.length+' 个插件':'等待连接',mode:''});
}
function connect(){
  if(ending)return;
  ws=new WebSocket(url('/ws'));
  ws.binaryType='arraybuffer';
  ws.onmessage=e=>{
    if(e.data instanceof ArrayBuffer){
      const packet=decodePacket(e.data);
      if(packet&&hello)host.emit('binary',packet);
      return;
    }
    let msg;try{msg=JSON.parse(e.data);}catch{return;}
    if(msg.op==='hello'){
      if(msg.version!==boot.version||msg.user.name!==boot.user.name||JSON.stringify(msg.plugins)!==JSON.stringify(boot.plugins)){
        ending=true;location.reload();return;
      }
      if(Array.isArray(msg.hosts))syncHosts(msg.hosts);
      hello=msg;retry=500;updateConnection();
      host.emit('connect',msg.extensions);render();return;
    }
    if(rpc.receive(msg))return;
    if(msg.op==='error')notify(msg.message);
    host.emit('message',msg);
    const msgHost=typeof msg.hostId==='string'?msg.hostId:'local';
    for(const p of panes.values())if((p.hostId||'local')===msgHost)p.view?.message?.(msg);
  };
  ws.onclose=async e=>{
    hello=null;latest.clear();rpc.disconnect();host.reset('disconnect');host.emit('disconnect');
    for(const id of [...panes.keys()])dispose(id);
    if(ending||document.documentElement.dataset.accountChange)return;
    updateConnection();render();
    if(e.code===4001){ending=true;location.replace('/');return;}
    try{
      const r=await fetch('/api/bootstrap',{cache:'no-store'});
      if(r.status===401){ending=true;location.replace('/');return;}
    }catch{}
    if(!ending)setTimeout(connect,retry);retry=Math.min(5000,retry*1.7);
  };
}
function tick(){$('#clock').textContent=new Date().toLocaleTimeString('en-GB',{hour12:false});host.emit('tick');}
mobile.addEventListener('change',render);
host.emit('start');host.router.start();theme(localStorage.getItem('fielddeck.theme')==='light'?'light':'dark');
render();updateConnection();tick();setInterval(tick,1000);connect();
if(host.failures.length)notify('插件加载失败 · '+host.failures.join(' / '));
