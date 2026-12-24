export const KIND_PRIORITY=Object.freeze({
  lan:10,
  direct:20,
  tailscale:30,
  wan:40,
  frp:50,
  relay:60
});

function finiteOrNull(value){
  return typeof value==='number'&&Number.isFinite(value)?value:null;
}

function defaultStateForKind(kind){
  if(kind==='lan'||kind==='direct')return 'direct';
  if(kind==='frp'||kind==='relay')return 'relay';
  return 'online';
}

export function endpointPriority(ep){
  if(typeof ep?.priority==='number'&&Number.isFinite(ep.priority))return ep.priority;
  return KIND_PRIORITY[ep?.kind]??100;
}

export function kindRank(kind){
  return KIND_PRIORITY[kind]??100;
}

function compareCandidates(a,b){
  if(a.priority!==b.priority)return a.priority-b.priority;
  const kr=kindRank(a.kind)-kindRank(b.kind);
  if(kr!==0)return kr;
  const rttA=a.rttMs??Infinity;
  const rttB=b.rttMs??Infinity;
  if(rttA!==rttB)return rttA-rttB;
  return a.index-b.index;
}

function cloneSelection(entry){
  if(!entry)return null;
  return {
    hostId:entry.hostId,
    kind:entry.kind,
    url:entry.url,
    priority:entry.priority,
    ok:entry.ok,
    rttMs:entry.rttMs,
    loss:entry.loss,
    bandwidthMbps:entry.bandwidthMbps,
    state:entry.state,
    checkedAt:entry.checkedAt
  };
}

export function createLinkSelector(options={}){
  const {
    hostId,
    getHost,
    probe,
    reportLink,
    hysteresisMs=1500,
    switchMarginMs=15,
    minHoldMs=10000,
    switchStreak=2,
    now=()=>Date.now(),
    onChange
  }=options;

  if(typeof hostId!=='string'||!hostId.trim())throw Error('linkSelector requires a valid hostId');
  if(typeof getHost!=='function')throw Error('linkSelector requires getHost(hostId)');
  if(typeof probe!=='function')throw Error('linkSelector requires probe(endpoint, ctx)');

  const holdFloor=Math.max(0,Number.isFinite(minHoldMs)?minHoldMs:10000);
  const hystWindow=Math.max(0,Number.isFinite(hysteresisMs)?hysteresisMs:1500);
  const marginMs=Math.max(0,Number.isFinite(switchMarginMs)?switchMarginMs:15);
  const streakMin=Math.max(1,Number.isFinite(switchStreak)?Math.floor(switchStreak):2);

  let active=null;
  let selectedAt=0;
  let pendingSwitch=null;
  let lastSnapshot=[];
  let timer=null;
  let destroyed=false;
  let inFlight=null;

  function loadEndpoints(){
    const host=getHost(hostId);
    if(!host||host.id!==hostId||!Array.isArray(host.endpoints))return [];
    const list=[];
    for(let i=0;i<host.endpoints.length;i++){
      const ep=host.endpoints[i];
      if(!ep||typeof ep.url!=='string'||!ep.url||typeof ep.kind!=='string'||!ep.kind)continue;
      if(ep.hostId!==undefined&&ep.hostId!==hostId)continue;
      list.push({
        hostId,
        kind:ep.kind,
        url:ep.url,
        priority:endpointPriority(ep),
        index:i
      });
    }
    list.sort((a,b)=>a.priority-b.priority||kindRank(a.kind)-kindRank(b.kind)||a.index-b.index);
    return list;
  }

  function emitTelemetry(entry){
    if(typeof reportLink!=='function')return;
    const payload=entry
      ?{
        hostId,
        path:entry.kind,
        rttMs:entry.rttMs,
        ...(entry.loss!==null?{loss:entry.loss}:{}),
        ...(entry.bandwidthMbps!==null?{bandwidthMbps:entry.bandwidthMbps}:{}),
        state:entry.state||defaultStateForKind(entry.kind)
      }
      :{
        hostId,
        path:'unknown',
        rttMs:null,
        state:'offline'
      };
    try{
      const res=reportLink(payload);
      if(res&&typeof res.catch==='function')res.catch(()=>{});
    }catch{}
  }

  function isSuperior(candidate,current){
    if(candidate.priority<current.priority)return true;
    if(candidate.priority>current.priority)return false;
    const krDiff=kindRank(candidate.kind)-kindRank(current.kind);
    if(krDiff<0)return true;
    if(krDiff>0)return false;
    if(candidate.rttMs!==null&&current.rttMs!==null){
      return (current.rttMs-candidate.rttMs)>=marginMs;
    }
    return candidate.rttMs!==null&&current.rttMs===null;
  }

  function commit(next,reason,timestamp){
    const previous=cloneSelection(active);
    active=next?{...next}:null;
    selectedAt=next?timestamp:0;
    pendingSwitch=null;
    emitTelemetry(active);
    if(typeof onChange==='function'){
      try{
        onChange({
          hostId,
          active:cloneSelection(active),
          previous,
          reason,
          candidates:lastSnapshot.map(cloneSelection)
        });
      }catch{}
    }
  }

  async function evaluate({signal}={}){
    if(destroyed)return null;
    const controller=new AbortController();
    const onAbort=()=>controller.abort();
    if(signal){
      if(signal.aborted)return cloneSelection(active);
      signal.addEventListener('abort',onAbort,{once:true});
    }
    inFlight=controller;
    const endpoints=loadEndpoints();
    const checkedAt=now();

    let observations;
    try{
      observations=await Promise.all(endpoints.map(async ep=>{
        try{
          const res=await probe(
            {kind:ep.kind,url:ep.url,priority:ep.priority,hostId},
            {hostId,signal:controller.signal}
          );
          const ok=!!res?.ok;
          return {
            ...ep,
            ok,
            rttMs:ok?finiteOrNull(res.rttMs):null,
            loss:ok?finiteOrNull(res.loss):null,
            bandwidthMbps:ok?finiteOrNull(res.bandwidthMbps):null,
            state:ok?(typeof res.state==='string'&&res.state?res.state:defaultStateForKind(ep.kind)):'offline',
            checkedAt
          };
        }catch{
          return {
            ...ep,
            ok:false,
            rttMs:null,
            loss:null,
            bandwidthMbps:null,
            state:'offline',
            checkedAt
          };
        }
      }));
    }finally{
      if(signal)signal.removeEventListener('abort',onAbort);
      if(inFlight===controller)inFlight=null;
    }

    if(destroyed||controller.signal.aborted)return cloneSelection(active);

    const ranked=[...observations].sort((a,b)=>{
      if(a.ok!==b.ok)return a.ok?-1:1;
      return compareCandidates(a,b);
    });
    lastSnapshot=ranked;

    const reachable=ranked.filter(item=>item.ok);
    const evalTime=now();

    if(!reachable.length){
      if(active!==null){
        commit(null,'offline',evalTime);
      }else{
        pendingSwitch=null;
        emitTelemetry(null);
      }
      return null;
    }

    const best=reachable[0];

    // Initial selection when no active link exists.
    if(!active){
      commit(best,'initial',evalTime);
      return cloneSelection(active);
    }

    const currentObs=observations.find(item=>item.url===active.url)||null;

    // Immediate failover when the active link is removed or unreachable.
    if(!currentObs||!currentObs.ok){
      commit(best,'failover',evalTime);
      return cloneSelection(active);
    }

    // Active link is healthy: refresh its latest metrics.
    active={...currentObs};

    if(best.url===active.url||!isSuperior(best,active)){
      pendingSwitch=null;
      emitTelemetry(active);
      return cloneSelection(active);
    }

    // Candidate is meaningfully superior: apply anti-flapping hysteresis + minHoldMs.
    if(pendingSwitch&&pendingSwitch.url===best.url){
      pendingSwitch.count+=1;
    }else{
      pendingSwitch={url:best.url,since:evalTime,count:1};
    }

    const heldEnough=(evalTime-selectedAt)>=holdFloor;
    const sustainedEnough=pendingSwitch.count>=streakMin&&(evalTime-pendingSwitch.since)>=hystWindow;

    if(heldEnough&&sustainedEnough){
      commit(best,'upgrade',evalTime);
    }else{
      emitTelemetry(active);
    }

    return cloneSelection(active);
  }

  function markFailed(url=active?.url){
    if(destroyed||!active||!url||active.url!==url)return false;
    active={...active,ok:false,state:'offline',rttMs:null};
    pendingSwitch=null;
    return true;
  }

  function start(intervalMs=5000){
    if(destroyed)return;
    stop();
    const period=Math.max(250,Number.isFinite(intervalMs)?intervalMs:5000);
    timer=setInterval(()=>{evaluate().catch(()=>{});},period);
    evaluate().catch(()=>{});
  }

  function stop(){
    if(timer!==null){
      clearInterval(timer);
      timer=null;
    }
  }

  function destroy(){
    destroyed=true;
    stop();
    if(inFlight){
      inFlight.abort();
      inFlight=null;
    }
    pendingSwitch=null;
  }

  return Object.freeze({
    hostId,
    evaluate,
    current:()=>cloneSelection(active),
    candidates:()=>lastSnapshot.map(cloneSelection),
    markFailed,
    start,
    stop,
    destroy
  });
}
