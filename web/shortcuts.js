import {chord,readable} from './commands.js';

const storage='fielddeck.shortcuts.v1';
const normalize=text=>text.normalize('NFKC').toLowerCase().replace(/\s/g,'');
const node=(tag,cls,label='')=>{
  const el=document.createElement(tag);
  el.className=cls;el.textContent=label;
  return el;
};
export function shortcutEditor(catalog,open,notify,onChange){
  // Keep preferences for disabled plugins, and resolve conflicts after loading
  // every default so an old preference never prevents a new plugin starting.
  const overrides=new Map();
  try{
    for(const [id,key] of Object.entries(JSON.parse(localStorage.getItem(storage)||'{}'))){
      if(typeof key!=='string')continue;
      overrides.set(id,key);
      if(!catalog.get(id))continue;
      try{catalog.bind(id,key);}catch(e){overrides.delete(id);notify(e.message+'，已使用默认值');}
    }
  }catch{}
  onChange();
  return function shortcuts(){
    const root=node('div','key-editor'),search=node('input','key-filter');
    search.placeholder='搜索功能、插件或快捷键';search.type='search';
    search.setAttribute('aria-label',search.placeholder);
    const info=node('div','key-note'),list=node('div','key-list');
    info.setAttribute('role','status');
    root.append(search,info,list);
    open('快捷键',root);
    const help='点击快捷键重新录制，Esc 取消。修改保存在此浏览器。';
    let recording;
    function note(text=help,warning=false){
      info.textContent=text;info.classList.toggle('warning',warning);
    }
    function change(cmd,key){
      try{
        catalog.bind(cmd.id,key);
        if(cmd.bindings===cmd.defaults)overrides.delete(cmd.id);
        else overrides.set(cmd.id,cmd.bindings[0]);
        onChange();recording=null;draw(cmd.id);
        try{
          localStorage.setItem(storage,JSON.stringify(Object.fromEntries(overrides)));
          note('已'+(key?'设置':'还原')+'「'+cmd.title+'」');
        }catch{note('浏览器存储不可用，修改仅在本页面有效。',true);}
      }catch(e){note(e.message,true);}
    }
    function draw(focus){
      recording=null;note();list.replaceChildren();
      const words=search.value.toLowerCase().trim().split(/\s+/).map(normalize);
      let target;
      const all=catalog.all().sort((a,b)=>Number(!!(b.shortcut||b.bindings.length))-Number(!!(a.shortcut||a.bindings.length)));
      for(const cmd of all){
        const keys=cmd.shortcut||cmd.bindings.map(readable).join(' / ');
        const haystack=normalize([cmd.title,cmd.id,cmd.plugin||'工作台',keys,...cmd.aliases||[]].join(' '));
        if(!words.every(word=>haystack.includes(word)))continue;
        const row=node('div','shortcut'),label=node('span','key-label',cmd.title);
        label.append(node('small','',cmd.plugin||'工作台'));
        row.dataset.command=cmd.id;row.append(label);
        if(cmd.shortcut){
          const fixed=node('kbd','',keys);fixed.title='由输入设备处理';row.append(fixed);
        }else{
          const button=node('button','key-bind');
          button.append(node('kbd','',cmd.bindings.length?readable(cmd.bindings[0]):'设置'));
          button.title=keys||'点击录制快捷键';button.setAttribute('aria-label','设置「'+cmd.title+'」的快捷键');
          if(cmd.id===focus)target=button;
          button.onclick=()=>{
            button.focus();recording=cmd;button.classList.add('recording');
            button.firstChild.textContent='请按组合键';
            note('正在录制「'+cmd.title+'」，按 Esc 取消');
          };
          button.onblur=()=>{
            if(recording!==cmd)return;
            recording=null;button.classList.remove('recording');
            button.firstChild.textContent=cmd.bindings.length?readable(cmd.bindings[0]):'设置';note();
          };
          row.append(button);
          if(cmd.bindings!==cmd.defaults){
            const reset=node('button','key-reset','还原');
            reset.title='还原默认快捷键';reset.onclick=()=>change(cmd,'');row.append(reset);
          }
        }
        list.append(row);
      }
      if(!list.childElementCount)note('没有匹配的快捷键或命令');
      if(target)target.focus({preventScroll:true});
    }
    root.onkeydown=event=>{
      if(!recording||event.isComposing||event.key==='Tab')return;
      event.preventDefault();event.stopPropagation();
      if(event.key==='Escape'){draw(recording.id);return;}
      const key=chord(event);
      if(key&&!event.repeat)change(recording,key);
    };
    search.oninput=()=>draw();draw();search.focus();
  };
}
