import {icon} from './icons.js';

const modes = {
  commands: {label:'命令面板', placeholder:'搜索命令或项目任务', icon:'menu'},
  layouts: {label:'切换布局', placeholder:'搜索布局名称', icon:'overview'},
  tabs: {label:'切换标签页', placeholder:'搜索标签页名称', icon:'library'},
};

function element(tag, className, text) {
  const node=document.createElement(tag);
  if(className)node.className=className;
  if(text!==undefined)node.textContent=text;
  return node;
}

const normalize=value=>String(value??'').normalize('NFKC').toLowerCase();
function matchWord(text,word) {
  const at=text.indexOf(word);
  if(at===0)return 80+Math.min(8,word.length);
  if(at>0)return 60-Math.min(at,20);
  if(word.length<2)return 0;
  let last=-1,first=-1;
  for(const ch of word){
    last=text.indexOf(ch,last+1);
    if(last<0)return 0;
    if(first<0)first=last;
  }
  return Math.max(1,27-Math.min(20,last-first+1-word.length)-Math.min(6,first));
}
function matches(rows,query) {
  const words=normalize(query).trim().split(/\s+/).filter(Boolean);
  if(!words.length)return rows;
  const ranked=[];
  for(const row of rows){
    const title=normalize(row.title);
    const aliases=Array.isArray(row.aliases)?row.aliases.join(' '):row.aliases;
    const searchable=[row.id,aliases,row.description,row.command,row.path].map(normalize);
    let score=0;
    for(const word of words){
      const best=Math.max(matchWord(title,word)*1.4,...searchable.map(s=>matchWord(s,word)));
      if(!best){score=0;break;}
      score+=best;
    }
    if(score)ranked.push({score,row});
  }
  ranked.sort((a,b)=>b.score-a.score);
  return ranked.map(x=>x.row);
}

export function createPalette({commands,layouts,tabs,tasks,providers,selectLayout,selectTab,onOpen}) {
  const dialog=element('dialog','command-palette');
  dialog.id='command-palette';dialog.setAttribute('aria-label','命令面板');
  const bar=element('div','palette-bar'),symbol=element('span','palette-symbol');
  const input=element('input','palette-input');
  input.id='palette-input';input.autocomplete='off';input.autocapitalize='off';input.spellcheck=false;
  input.setAttribute('role','combobox');input.setAttribute('aria-controls','palette-results');
  input.setAttribute('aria-autocomplete','list');input.setAttribute('aria-expanded','true');
  const closeButton=element('button','palette-esc','Esc');closeButton.type='button';
  closeButton.setAttribute('aria-label','关闭命令面板');closeButton.onclick=close;
  bar.append(symbol,input,closeButton);
  const list=element('div','palette-results');list.id='palette-results';list.setAttribute('role','listbox');
  const info=element('p','palette-info');info.setAttribute('role','status');info.hidden=true;
  const foot=element('div','palette-footer');
  const quick=element('div','palette-quick');
  for(const {prefix,short:text} of providers.values()){
    const b=element('button','palette-shortcut');b.type='button';
    b.append(element('kbd','',prefix),text);
    b.onclick=()=>{baseMode='commands';input.value=prefix+' ';refresh();input.focus();};
    quick.append(b);
  }
  const hint=element('span','palette-key-hint');
  hint.append(element('kbd','','↑'),element('kbd','','↓'),' 选择 ',element('kbd','','↵'),' 确认');
  foot.append(quick,hint);dialog.append(bar,list,info,foot);document.body.append(dialog);

  let baseMode='commands',rows=[],active=-1,session=0,revision=0,timer;
  let taskRows=[],taskNote='',taskStarted=false,actionError='';

  function context() {
    const value=input.value.trimStart();
    if(baseMode==='commands'&&providers.has(value[0]))return {mode:value[0],query:value.slice(1).trimStart()};
    return {mode:baseMode,query:value.trim()};
  }
  function setNote(text) {
    info.textContent=actionError||text||'';info.hidden=!info.textContent;
  }
  function highlight(index,scroll=false) {
    const old=list.children[active];old?.setAttribute('aria-selected','false');
    active=index;
    const selected=list.children[index];
    if(!selected){input.removeAttribute('aria-activedescendant');return;}
    selected.setAttribute('aria-selected','true');input.setAttribute('aria-activedescendant',selected.id);
    if(scroll)selected.scrollIntoView({block:'nearest'});
  }
  function render(next,note='',keep=false) {
    const previous=keep?rows[active]?.key:null;
    rows=next;active=-1;
    const fragment=document.createDocumentFragment();
    rows.forEach((row,i)=>{
      const option=element('div','palette-option');option.id='palette-option-'+i;
      option.setAttribute('role','option');option.setAttribute('aria-selected','false');
      const mark=element('span','palette-row-icon');mark.innerHTML=icon(row.icon||'menu',16);
      const content=element('div','palette-row-text');content.append(element('span','palette-title',row.title));
      if(row.description)content.append(element('span','palette-description',row.description));
      option.append(mark,content);
      if(row.tag)option.append(element('span','palette-kind',row.tag));
      option.addEventListener('pointermove',()=>highlight(i));
      option.addEventListener('pointerdown',e=>{if(e.pointerType==='mouse')e.preventDefault();});
      option.addEventListener('click',()=>choose(row));
      fragment.append(option);
    });
    list.replaceChildren(fragment);list.hidden=!rows.length;
    const index=rows.findIndex(r=>r.key===previous);
    highlight(rows.length?Math.max(index,0):-1);
    if(!keep)list.scrollTop=0;
    setNote(note);
  }
  function items(mode) {
    const entries=mode==='commands'?commands():mode==='layouts'?layouts():tabs();
    return entries.map(item=>({
      ...item,key:mode+'/'+item.id,icon:item.icon||modes[mode].icon,
      tag:mode==='commands'?item.tag||'命令':'',
      action:mode==='commands'?item.run:()=>mode==='layouts'?selectLayout(item.id):selectTab(item.id),
    }));
  }
  function updateLocal(keep=false) {
    const {mode,query}=context();
    if(!['commands','layouts','tabs'].includes(mode))return;
    const source=items(mode);
    if(mode==='commands')source.push(...taskRows);
    const found=matches(source,query);
    const note=mode==='commands'?taskNote:'';
    render(found,note||(!found.length?'没有匹配的'+(mode==='layouts'?'布局':mode==='tabs'?'标签页':'命令或任务'):''),keep);
  }
  async function loadTasks() {
    const opened=session;
    taskStarted=true;taskNote='正在读取项目任务…';
    try{
      const found=await tasks();
      if(!dialog.open || opened!==session)return;
      taskRows=found.map((t,i)=>({...t,key:t.key||'task/'+i,tag:t.tag||'项目任务'}));
      taskNote='';
    }catch(e){
      if(!dialog.open || opened!==session)return;
      taskNote=e?.message||'项目任务读取失败';
    }
    if(context().mode==='commands')updateLocal(true);
  }
  function refresh() {
    clearTimeout(timer);actionError='';
    const serial=++revision;
    const {mode,query}=context(),details=providers.get(mode)||modes[mode];
    symbol.innerHTML=icon(details.icon,19);input.placeholder=details.placeholder;
    input.setAttribute('aria-label',details.label);list.setAttribute('aria-label',details.label+'结果');
    quick.hidden=baseMode!=='commands';
    if(providers.has(mode)){
      if(!query.trim()&&!details.allowEmpty){render([],details.empty||'请输入搜索内容');return;}
      render([],details.pending||'正在查询…');
      const lookup=async()=>{
        try{
          const result=await details.query(query);
          if(serial!==revision||!dialog.open)return;
          const rows=Array.isArray(result)?result:result.rows;
          render(rows.map((r,i)=>({...r,key:r.key||mode+i})),result.note||(!rows.length?'没有匹配的结果':''));
        }catch(e){if(serial===revision&&dialog.open)render([],e.message);}
      };
      if(details.delay)timer=setTimeout(lookup,details.delay);
      else lookup();
      return;
    }
    if(mode==='commands'&&!taskStarted)loadTasks();
    updateLocal();
  }
  function open(mode='commands',query='') {
    if(!providers.has(mode)&&!Object.hasOwn(modes,mode))mode='commands';
    session++;revision++;clearTimeout(timer);
    baseMode=['layouts','tabs'].includes(mode)?mode:'commands';
    taskRows=[];taskStarted=false;taskNote='';
    input.value=(providers.has(mode)?mode+' ':'')+query;
    onOpen?.();
    if(!dialog.open)dialog.showModal();
    refresh();input.focus();
  }
  function close() {
    session++;revision++;clearTimeout(timer);
    if(dialog.open)dialog.close();
  }
  async function choose(row) {
    if(!dialog.open || !row?.action)return;
    const previous=baseMode,previousValue=input.value;
    close();
    const closedSession=session;
    try{await row.action();}
    catch(e){
      if(session!==closedSession || document.querySelector('dialog[open]'))return;
      open(previous);input.value=previousValue;refresh();actionError=e?.message||'操作失败';setNote('');
    }
  }
  input.addEventListener('input',e=>{if(!e.isComposing)refresh();});
  input.addEventListener('compositionend',refresh);
  dialog.addEventListener('cancel',e=>{e.preventDefault();close();});
  dialog.addEventListener('click',e=>{
    if(e.target!==dialog)return;
    const r=dialog.getBoundingClientRect();
    if(e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom)close();
  });
  dialog.addEventListener('keydown',e=>{
    if(e.isComposing || e.keyCode===229)return;
    if(e.key==='Escape'){e.preventDefault();e.stopPropagation();close();return;}
    if(e.target!==input)return;
    if(e.key==='ArrowUp'||e.key==='ArrowDown'){
      e.preventDefault();e.stopPropagation();
      if(rows.length)highlight((active+(e.key==='ArrowDown'?1:-1)+rows.length)%rows.length,true);
    }else if(e.key==='Enter'){e.preventDefault();e.stopPropagation();if(!e.repeat)choose(rows[active]);}
  });
  return {open,close,isOpen:()=>dialog.open};
}
