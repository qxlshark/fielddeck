// Input devices live for the page, independent of mounted pane renderers.
// A consumer can declare an exclusive group. Ambiguous groups deliver nothing.
export function inputRouter(inputs,services){
  const sources=new Map([['gamepads',{read:()=>Array.from(navigator.getGamepads?.()||[]).filter(p=>p?.connected)}]]);
  const active=new Set(),faults=new Set(),conflicts=new Set();
  function call(input,method,arg){
    try{return input[method]?.(arg);}
    catch(err){
      if(faults.has(input))return;
      faults.add(input);
      if(method!=='reset')call(input,'reset','error');
      console.error(input.id,err);
      services.notify('输入已暂停 · '+input.id);
    }
  }
  function reset(reason){
    for(const input of inputs.values())call(input,'reset',reason);
    active.clear();
  }
  function select(){
    const owners=new Map(),eligible=[];
    for(const input of inputs.values()){
      if(faults.has(input)||input.when&&!call(input,'when'))continue;
      eligible.push(input);
      if(input.exclusive)owners.set(input.exclusive,owners.has(input.exclusive)?null:input);
    }
    for(const group of conflicts)if(owners.get(group)!==null)conflicts.delete(group);
    for(const [group,owner] of owners)if(!owner&&!conflicts.has(group)){
      conflicts.add(group);services.notify('多个插件请求同一组输入，已暂停 · '+group);
    }
    const next=eligible.filter(i=>!i.exclusive||owners.get(i.exclusive)===i);
    for(const input of active)if(!next.includes(input))call(input,'reset','inactive');
    active.clear();for(const input of next)active.add(input);
    return next;
  }
  function route(method,event){
    if(!inputs.size||event?.defaultPrevented)return false;
    for(const input of select()){
      if(call(input,method,event)===true){
        event?.preventDefault();event?.stopImmediatePropagation();return true;
      }
    }
    return false;
  }
  function start(){
    if(!inputs.size)return;
    const release=e=>{for(const input of inputs.values())call(input,'release',e);};
    // A release must reach the original consumer even after focus has changed.
    for(const name of ['keyup','pointerup','pointercancel','pointerout'])
      window.addEventListener(name,release,true);
    if([...inputs.values()].some(i=>i.pointer)){
      for(const name of ['pointerdown','pointermove','contextmenu'])window.addEventListener(name,e=>{
        if(name==='pointermove'||!services.editing(e.target))route('pointer',e);
      },true);
    }
    if([...inputs.values()].some(i=>i.poll)){
      setInterval(()=>{
        if(document.hidden||!document.hasFocus()||services.editing(document.activeElement)){
          if(active.size)reset('inactive');
          return;
        }
        // Poll all eligible consumers. Only discrete events can be consumed.
        for(const input of select())call(input,'poll',performance.now());
      },50);
    }
  }
  return {sources,reset,start,route,owns:id=>select().some(input=>input.id===id),
    read(id){
      const src=sources.get(id);
      if(!src)return;
      try{return src.read();}catch{return undefined;}
    }};
}
