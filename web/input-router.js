// Input devices live for the page, independent of mounted pane renderers.
// A consumer or control target can declare an exclusive group. Ambiguous groups deliver nothing.
export function inputRouter(inputs,services,defaultHostId='local'){
  const sources=new Map([['gamepads',{read:()=>Array.from(navigator.getGamepads?.()||[]).filter(p=>p?.connected)}]]);
  const targets=new Map(),mappers=new Map();
  const active=new Set(),faults=new Set(),conflicts=new Set();
  let started=false;

  function call(item,method,...args){
    try{return item[method]?.(...args);}
    catch(err){
      if(faults.has(item))return;
      faults.add(item);
      if(method!=='reset')call(item,'reset','error');
      console.error(item.id,err);
      services.notify('输入已暂停 · '+item.id);
    }
  }
  function makeLease(target){
    return Object.freeze({hostId:target.currentHostId,targetId:target.id,owner:target.owner,seq:target.seq});
  }
  function resetTarget(target,reason){
    call(target,'reset',reason);
    if(target.active||target.seq>0)target.seq+=1;
    target.active=false;
  }
  function resolveHostId(target){
    try{
      const value=typeof target.hostId==='function'?target.hostId():(target.hostId||defaultHostId);
      return typeof value==='string'&&value?value:null;
    }catch(err){
      if(!faults.has(target)){
        faults.add(target);
        resetTarget(target,'error');
        console.error(target.id,err);
        services.notify('输入已暂停 · '+target.id);
      }
      return null;
    }
  }
  function reset(reason){
    for(const input of inputs.values())call(input,'reset',reason);
    active.clear();
    for(const target of targets.values())resetTarget(target,reason);
  }
  function selectState(){
    const owners=new Map(),eligibleInputs=[],eligibleTargets=[],resolvedHosts=new Map(),justResetTargets=new Set();
    for(const input of inputs.values()){
      if(faults.has(input)||input.when&&!call(input,'when'))continue;
      eligibleInputs.push(input);
      if(input.exclusive)owners.set(input.exclusive,owners.has(input.exclusive)?null:input);
    }
    for(const target of targets.values()){
      if(faults.has(target))continue;
      const nextHost=resolveHostId(target);
      if(target.active&&nextHost&&target.currentHostId!==null&&nextHost!==target.currentHostId){
        resetTarget(target,'host-changed');
        target.currentHostId=nextHost;
        justResetTargets.add(target);
      }
      if(!nextHost||target.when&&!call(target,'when'))continue;
      resolvedHosts.set(target,nextHost);
      eligibleTargets.push(target);
      if(target.exclusive)owners.set(target.exclusive,owners.has(target.exclusive)?null:target);
    }
    for(const group of conflicts)if(owners.get(group)!==null)conflicts.delete(group);
    for(const [group,owner] of owners)if(!owner&&!conflicts.has(group)){
      conflicts.add(group);services.notify('多个插件请求同一组输入，已暂停 · '+group);
    }
    const nextInputs=eligibleInputs.filter(i=>!i.exclusive||owners.get(i.exclusive)===i);
    for(const input of active)if(!nextInputs.includes(input))call(input,'reset','inactive');
    active.clear();for(const input of nextInputs)active.add(input);

    const nextTargets=eligibleTargets.filter(t=>!t.exclusive||owners.get(t.exclusive)===t);
    for(const target of targets.values()){
      if(target.active&&!nextTargets.includes(target)){
        const reason=target.exclusive&&owners.get(target.exclusive)===null?'conflict':'inactive';
        resetTarget(target,reason);
      }
    }
    for(const target of nextTargets){
      const nextHost=resolvedHosts.get(target);
      if(!target.active){
        if(target.seq===0)target.seq=1;
        target.currentHostId=nextHost;
        target.active=true;
      }else{
        target.currentHostId=nextHost;
      }
    }
    return {activeInputs:nextInputs,activeTargets:nextTargets,justResetTargets};
  }
  function select(){
    return selectState().activeInputs;
  }
  function read(id){
    const src=sources.get(id);
    if(!src)return;
    try{return src.read();}catch{return undefined;}
  }
  function deliver(target,intent){
    const lease=makeLease(target);
    try{
      target.apply(intent,lease);
      return true;
    }catch(err){
      if(!faults.has(target)){
        faults.add(target);
        resetTarget(target,'error');
        console.error(target.id,err);
        services.notify('输入已暂停 · '+target.id);
      }
      return false;
    }
  }
  function tick(now=performance.now()){
    const {activeInputs,activeTargets,justResetTargets}=selectState();
    for(const input of activeInputs)call(input,'poll',now);
    if(!mappers.size)return;
    const activeTargetSet=new Set(activeTargets);
    for(const mapper of mappers.values()){
      if(faults.has(mapper))continue;
      if(mapper.when&&!call(mapper,'when'))continue;
      const target=targets.get(mapper.target);
      if(!target||!activeTargetSet.has(target)||justResetTargets.has(target))continue;
      if(!sources.has(mapper.source))continue;
      const sample=read(mapper.source);
      if(sample===undefined)continue;
      let intent;
      try{
        intent=mapper.map(sample,{now,hostId:target.currentHostId,context:services.context?.()});
      }catch(err){
        if(!faults.has(mapper)){
          faults.add(mapper);
          if(target.active)resetTarget(target,'error');
          console.error(mapper.id,err);
          services.notify('输入已暂停 · '+mapper.id);
        }
        continue;
      }
      if(intent!==null&&intent!==undefined)deliver(target,intent);
    }
  }
  function emitIntent(targetId,intent){
    if(intent===null||intent===undefined)return false;
    const target=targets.get(targetId);
    if(!target)return false;
    const {activeTargets}=selectState();
    if(!activeTargets.includes(target))return false;
    return deliver(target,intent);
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
  function hasActiveTargets(){
    for(const target of targets.values())if(target.active)return true;
    return false;
  }
  function start(){
    if(started)return;
    if(!inputs.size&&!targets.size&&!mappers.size)return;
    started=true;
    if(inputs.size){
      const release=e=>{for(const input of inputs.values())call(input,'release',e);};
      // A release must reach the original consumer even after focus has changed.
      for(const name of ['keyup','pointerup','pointercancel','pointerout'])
        window.addEventListener(name,release,true);
      if([...inputs.values()].some(i=>i.pointer)){
        for(const name of ['pointerdown','pointermove','contextmenu'])window.addEventListener(name,e=>{
          if(name==='pointermove'||!services.editing(e.target))route('pointer',e);
        },true);
      }
    }
    if([...inputs.values()].some(i=>i.poll)||mappers.size||targets.size){
      setInterval(()=>{
        if(document.hidden||!document.hasFocus()||services.editing(document.activeElement)){
          if(active.size||hasActiveTargets())reset('inactive');
          return;
        }
        // Poll all eligible consumers and run 3-stage input mappers.
        tick(performance.now());
      },50);
    }
  }
  return {
    sources,targets,mappers,reset,start,route,tick,emitIntent,read,
    owns(id){
      const {activeInputs,activeTargets}=selectState();
      return activeInputs.some(input=>input.id===id)||activeTargets.some(target=>target.id===id);
    },
    lease(targetId){
      const target=targets.get(targetId);
      if(!target)return null;
      const {activeTargets}=selectState();
      return activeTargets.includes(target)?makeLease(target):null;
    }
  };
}
