import {journal} from './log.js';

const states={active:'活动',inactive:'未运行',activating:'启动中',deactivating:'停止中',failed:'失败',
  reloading:'重载中',refreshing:'刷新中',unknown:'未加载'};
const enabled={enabled:'已启用',disabled:'已禁用',static:'静态',indirect:'间接',alias:'别名',masked:'已屏蔽',
  'enabled-runtime':'临时启用','masked-runtime':'临时屏蔽',generated:'自动生成',transient:'临时',unknown:'—'};
const actions={start:'启动',stop:'停止',restart:'重启',enable:'启用',disable:'禁用'};
const effects={
  start:'立即启动此服务。',stop:'立即停止此服务，依赖它的功能可能中断。',
  restart:'停止后重新启动此服务，未运行时会将其启动。',
  enable:'配置此服务随目标启动，当前运行状态保持不变。',
  disable:'移除此服务的启动链接，当前运行状态保持不变。'
};
const stateName=row=>row.active==='active'&&row.sub==='running'?'运行中':states[row.active]||row.active;
const scopeName=scope=>scope==='user'?'用户':'系统';

function node(tag,cls,text){
  const el=document.createElement(tag);
  if(cls)el.className=cls;
  if(text!==undefined)el.textContent=text;
  return el;
}

function mount(el,ctx,api){
  const root=node('div','svc-pane');el.append(root);
  root.innerHTML='<div class="svc-toolbar"><div class="svc-scopes" aria-label="服务范围">'+
    '<button data-scope="system">系统</button><button data-scope="user">用户</button></div>'+
    '<input type="search" aria-label="筛选服务" placeholder="筛选服务名或描述">'+
    '<select aria-label="按状态筛选"><option value="">全部状态</option><option value="active">活动</option>'+
    '<option value="inactive">未运行</option><option value="failed">失败</option>'+
    '<option value="enabled">已启用</option><option value="disabled">已禁用</option></select>'+
    '<button class="svc-refresh" aria-label="刷新服务" title="刷新服务">'+api.icon('refresh',15)+'</button></div>'+
    '<div class="svc-body"><div class="svc-inventory"><div class="svc-labels"><span>服务单元</span><span>状态</span><span>启动配置</span></div>'+
      '<div class="svc-rows"></div><div class="svc-blank" role="status"></div><div class="svc-summary"></div></div>'+
    '<div class="svc-detail"><button class="svc-back">‹ 返回列表</button>'+
      '<div class="svc-info"><div class="svc-unit"><strong></strong><span class="svc-state"></span></div>'+
        '<div class="svc-desc"></div><div class="svc-properties"></div><div class="svc-actions"></div></div>'+
      '<div class="svc-log"></div></div></div>';
  const $=s=>root.querySelector(s);
  const scopeButtons=[...root.querySelectorAll('[data-scope]')];
  const input=$('input'),select=$('select'),refresh=$('.svc-refresh'),blank=$('.svc-blank');
  const rows=$('.svc-rows'),detail=$('.svc-detail'),bar=$('.svc-actions');
  const canManage=ctx.can('services.manage'),canRead=ctx.can('services.logs');
  const log=canRead?journal($('.svc-log'),ctx,api):null;
  if(canManage)select.add(new Option('可管理','managed'));
  $('.svc-log').hidden=!canRead;
  root.classList.toggle('svc-readonly',!canRead);
  let scope=ctx.params.scope==='user'?'user':'system';
  let choice=ctx.params.unit||'',list=[],current=null,query='',error='';
  let fetching=false,busy=false,request=0,compact=false,inspecting=false;
  let topic='systemd',tick=0;
  function inspect(flag){
    inspecting=flag;
    root.classList.toggle('svc-inspect',flag);
    log?.select(scope,current?.unit,!!current&&(!compact||inspecting));
  }
  $('.svc-back').onclick=()=>{
    inspect(false);
    rows.querySelector('[aria-current=true]')?.focus();
  };
  function confirm(row,verb){
    if(!row.managed||busy||row!==current)return;
    const body=node('div','svc-confirm'),label=actions[verb];
    body.append(node('p','',scopeName(scope)+'服务'),node('code','',row.unit),node('p','',effects[verb]));
    const buttons=node('div','svc-confirm-actions');
    const cancel=node('button','','取消'),perform=node('button','svc-perform','确认'+label);
    cancel.autofocus=true;buttons.append(cancel,perform);body.append(buttons);
    const dialog=api.dialog('确认'+label+'服务',body);
    cancel.onclick=()=>dialog.close();
    perform.onclick=async()=>{
      if(ctx.signal.aborted||busy||current?.unit!==row.unit||!current?.managed)return;
      dialog.close();
      busy=true;controls();renderActions(current);
      try{
        await ctx.request('services.action',{scope,unit:row.unit,action:verb,confirm:true});
        if(!ctx.signal.aborted)ctx.notify('已'+label+' '+row.unit);
      }catch(err){
        if(!ctx.signal.aborted)ctx.notify(label+'失败 · '+err.message);
      }finally{
        busy=false;
        if(!ctx.signal.aborted)load();
      }
    };
    const close=()=>{if(dialog.open&&body.isConnected)dialog.close();};
    ctx.signal.addEventListener('abort',close,{once:true});
    dialog.addEventListener('close',()=>ctx.signal.removeEventListener('abort',close),{once:true});
  }
  function renderActions(row){
    bar.replaceChildren();
    if(!canManage||!row.managed){
      bar.append(node('span','',canManage?'只读 · 此服务未列入管理白名单':'只读 · 日志与管理操作需要管理员权限'));
      return;
    }
    for(const [verb,label] of Object.entries(actions)){
      const button=node('button','',label);
      button.dataset.action=verb;
      button.disabled=busy||verb==='start'&&row.active==='active'||verb==='stop'&&row.active==='inactive'||
        verb==='enable'&&row.enabled==='enabled'||verb==='disable'&&row.enabled==='disabled';
      button.title=effects[verb];
      button.onclick=()=>confirm(row,verb);bar.append(button);
    }
  }
  function choose(row,manual=false){
    current=row;
    detail.hidden=!row;
    root.classList.toggle('svc-empty',!row);
    if(!row){inspect(false);return;}
    if(manual){
      choice=row.unit;
      ctx.setParams({scope,unit:choice});
    }
    for(const button of rows.querySelectorAll('button[aria-current=true]'))button.setAttribute('aria-current','false');
    const selected=[...rows.children].find(el=>el.dataset.unit===row.unit);
    selected?.setAttribute('aria-current','true');
    $('.svc-unit strong').textContent=row.unit;
    $('.svc-unit .svc-state').dataset.state=row.active;
    $('.svc-unit .svc-state').textContent=stateName(row);
    $('.svc-desc').textContent=row.description;
    $('.svc-properties').textContent=[row.load,row.active,row.sub,row.enabled].filter(Boolean).join('  ·  ');
    renderActions(row);
    inspect(manual||inspecting);
    if(compact&&manual)$('.svc-back').focus({preventScroll:true});
  }
  function resize(){
    root.style.setProperty('--svc-scroll',(rows.offsetWidth-rows.clientWidth)+'px');
  }
  function render(){
    const filter=select.value;
    const visible=list.filter(row=>{
      if(filter==='managed'&&!row.managed)return false;
      if(filter&&filter!=='managed'&&row.active!==filter&&row.enabled!==filter)return false;
      return !query||[row.unit,row.description,row.active,row.sub,row.enabled].join(' ').toLowerCase().includes(query);
    });
    // Keep the selected unit and keyboard focus stable during periodic refresh.
    const previous=rows.scrollTop,focused=document.activeElement?.dataset.unit;
    const contents=document.createDocumentFragment();
    for(const row of visible){
      const button=node('button','svc-row');
      button.dataset.unit=row.unit;
      const name=node('span','svc-name',row.unit),state=node('span','svc-state',stateName(row));
      name.classList.toggle('svc-managed',row.managed);
      state.dataset.state=row.active;
      button.append(name,state,node('span','svc-enable',enabled[row.enabled]||row.enabled));
      button.title=[row.unit,row.description,row.active,row.sub,row.enabled].filter(Boolean).join(' · ');
      button.onclick=()=>choose(row,true);contents.append(button);
    }
    rows.replaceChildren(contents);
    rows.scrollTop=previous;
    if(focused)[...rows.children].find(b=>b.dataset.unit===focused)?.focus({preventScroll:true});
    blank.hidden=!!visible.length&&!error;
    blank.textContent=error||(fetching?'正在读取服务…':list.length?'没有匹配的服务':'此范围没有可见服务');
    const active=list.filter(row=>row.active==='active').length,failed=list.filter(row=>row.active==='failed').length;
    $('.svc-summary').textContent=visible.length+' / '+list.length+' 项  ·  '+active+' 活动  ·  '+failed+' 失败';
    choose(visible.find(row=>row.unit===choice)||visible[0]);
    resize();
  }
  function controls(){
    for(const b of scopeButtons){
      b.setAttribute('aria-pressed',String(b.dataset.scope===scope));
      b.disabled=busy;
    }
    refresh.disabled=busy||fetching;
    input.disabled=select.disabled=busy;
    topic='systemd · '+scopeName(scope);
    ctx.setTopic(topic);
  }
  async function load(){
    if(busy||ctx.signal.aborted)return;
    const seq=++request;
    fetching=true;error='';controls();
    if(!list.length)render();
    try{
      const result=await ctx.request('services.list',{scope});
      if(seq!==request||ctx.signal.aborted)return;
      list=result.units;
      list.sort((a,b)=>Number(b.managed)-Number(a.managed)||
        Number(b.active==='failed')-Number(a.active==='failed')||a.unit.localeCompare(b.unit));
    }catch(e){
      if(seq!==request||ctx.signal.aborted)return;
      error=e.message;list=[];
    }finally{
      if(seq===request&&!ctx.signal.aborted){fetching=false;controls();render();}
    }
  }
  for(const button of scopeButtons)button.onclick=()=>{
    if(button.dataset.scope===scope||busy)return;
    scope=button.dataset.scope;
    choice='';list=[];ctx.setParams({scope});rows.scrollTop=0;
    load();
  };
  input.oninput=()=>{query=input.value.toLowerCase().trim();rows.scrollTop=0;inspect(false);render();};
  select.onchange=()=>{rows.scrollTop=0;inspect(false);render();};
  refresh.onclick=()=>load();
  load();
  return {
    message:log?.message,
    topic:()=>topic,
    resize,
    detail(level){compact=level==='summary';inspect(inspecting);},
    tick(){
      if(++tick%10===0&&!document.hidden&&!busy&&!fetching)load();
    },
    destroy(){request++;log?.stop();}
  };
}

export function activate(api){
  api.style();
  const panes=new Set();
  api.on('tick',()=>{for(const pane of panes)pane.tick();});
  api.pane({type:'services',title:'服务管理',icon:'services',topic:'systemd',permission:'services.read',
    aliases:['systemctl','journalctl','日志','守护进程'],description:'检查系统和用户服务、跟踪日志并管理授权服务',
    detailWidth:760,detailHeight:305,
    mount(el,ctx){
      const pane=mount(el,ctx,api);
      panes.add(pane);
      return {...pane,destroy(){panes.delete(pane);pane.destroy();}};
    }});
  api.preset('services','服务管理','services',()=>api.leaf('services'),10);
}
