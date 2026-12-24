// One catalog drives key dispatch, command search and the editable reference.
const modifiers=['Ctrl','Alt','Shift','Meta'];
function parse(binding){
  const parts=binding.split('+'),code=parts.pop();
  if(!/^[A-Za-z][A-Za-z0-9]*$/.test(code)||!parts.every(p=>modifiers.includes(p)))
    throw Error('无效快捷键 '+binding);
  return [...modifiers.filter(k=>parts.includes(k)),code].join('+');
}
export function chord(event){
  if(!event.code||/^(Control|Alt|Shift|Meta)(Right|Left)$/.test(event.code))return '';
  return [event.ctrlKey&&'Ctrl',event.altKey&&'Alt',event.shiftKey&&'Shift',event.metaKey&&'Meta',event.code].filter(Boolean).join('+');
}
export function readable(binding){
  return binding.replace(/Key([A-Z])/g,'$1').replace(/Digit([0-9])/g,'$1').replace('Equal','＋').replace('Minus','−')
    .replace('ArrowRight','→').replace('ArrowLeft','←').replace('ArrowUp','↑').replace('ArrowDown','↓')
    .split('+').join(' + ');
}
// Disallow plain movement / typing keys. Do not record browser or OS shortcuts
// that would make the tab inaccessible or leave the editor without copy/paste.
function custom(binding){
  const key=parse(binding);
  if(!/^(Ctrl|Alt|Meta)\+|^Shift\+Meta\+|^F([1-9]|1[0-9]|2[0-4])$/.test(key))
    throw Error('请组合 Ctrl、Alt 或 Meta 键，或使用功能键。');
  if(/^(Ctrl|Meta)\+Key[ACLNRTVWXZ]$|^Alt\+(Tab|F4)$|^(Ctrl|Meta)\+Shift\+Key[TN]$|^(F1|F5|F11|F12)$|(^|\+)(Tab|Escape|Unidentified)$/.test(key))
    throw Error('此组合通常由浏览器或系统使用，请换一组。');
  return key;
}
export function commands(report){
  const byId=new Map(),keys=new Map(),defaults=new Map();
  function add(command){
    if(!command.id||!command.title||typeof command.run!=='function'||byId.has(command.id))
      throw Error('无效或重复的命令 '+command.id);
    const bindings=(Array.isArray(command.keys)?command.keys:command.keys?[command.keys]:[]).map(parse);
    for(const k of bindings)if(keys.has(k)||defaults.has(k)){
      const err=Error('快捷键冲突 '+readable(k)+' · '+(keys.get(k)||defaults.get(k)).title);
      err.code='keyConflict';throw err;
    }
    const entry={...command,bindings,defaults:bindings};
    byId.set(command.id,entry);
    for(const k of bindings){keys.set(k,entry);defaults.set(k,entry);}
    return ()=>{
      byId.delete(entry.id);
      for(const k of entry.bindings)keys.delete(k);
      for(const k of bindings)defaults.delete(k);
    };
  }
  function bind(id,binding){
    const cmd=byId.get(id);
    if(!cmd||cmd.shortcut)throw Error('此项由输入设备管理');
    const next=binding?custom(binding):'';
    const occupied=keys.get(next)||defaults.get(next);
    if(occupied&&occupied!==cmd)throw Error(readable(next)+' 已分配给「'+occupied.title+'」');
    for(const k of cmd.bindings)keys.delete(k);
    cmd.bindings=next&&next!==cmd.defaults[0]?[next]:cmd.defaults;
    for(const k of cmd.bindings)keys.set(k,cmd);
    return cmd;
  }
  function run(id,context={}){
    const cmd=byId.get(id);
    try{
      if(!cmd||cmd.when&&!cmd.when(context))return;
      return Promise.resolve(cmd.run(context)).catch(err=>report(err.message));
    }catch(err){report(err.message);}
  }
  function handle(event,context){
    if(event.isComposing||event.defaultPrevented)return false;
    const cmd=keys.get(chord(event));
    if(!cmd||context.editing&&!cmd.allowEditing||cmd.when&&!cmd.when(context))return false;
    event.preventDefault();event.stopImmediatePropagation();
    if(!event.repeat||cmd.repeat)run(cmd.id,context);
    return true;
  }
  return {add,run,handle,bind,get:id=>byId.get(id),all:()=>Array.from(byId.values())};
}
