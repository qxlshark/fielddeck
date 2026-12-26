import {overview} from './overview.js';
import {tasks} from './tasks.js';
import {network} from './network.js';
import {htop} from './htop.js';
import {element} from './ui.js';

export function activate(api){
  api.style();
  const buckets=new Map();
  function getBucket(hostId='local'){
    let b=buckets.get(hostId);
    if(!b){
      b={hostId,views:new Set(),history:[],pending:false,queued:false,generation:0};
      buckets.set(hostId,b);
    }
    return b;
  }
  function refresh(hostId){
    if(hostId!==undefined){
      const b=buckets.get(hostId);
      if(!b||b.queued)return;
      b.queued=true;
      queueMicrotask(()=>{b.queued=false;pollBucket(b);});
      return;
    }
    for(const b of buckets.values())refresh(b.hostId);
  }
  async function pollBucket(b){
    if(!b||!api.isConnected()||document.hidden||b.pending)return;
    const active=[...b.views].map(view=>[view,view.wants?view.wants():{}]).filter(([,want])=>want);
    if(!active.length)return;
    const generationAtRequest=b.generation;
    b.pending=true;
    const flags={
      processes:active.some(([,want])=>want.processes),
      connections:active.some(([,want])=>want.connections)
    };
    const requester=active[0][0].request||((op,fields)=>api.request(op,b.hostId==='local'?fields:{hostId:b.hostId,...fields}));
    try{
      const sample=await requester('system.snapshot',flags);
      if(generationAtRequest!==b.generation||buckets.get(b.hostId)!==b)return;
      const {timestamp,cpu,memory,gpu,network}=sample;
      b.history=b.history.filter(s=>s.timestamp<timestamp&&s.timestamp>=timestamp-60000);
      b.history.push({timestamp,cpu,memory,gpu,network});
      api.publish?.('system:'+b.hostId,sample);
      for(const [view] of active){
        if(!b.views.has(view))continue;
        view.notice.hidden=true;
        view.draw(sample,b.history);
      }
    }catch(e){
      if(buckets.get(b.hostId)!==b)return;
      for(const [view] of active){
        if(!b.views.has(view))continue;
        view.notice.textContent='采样失败 · '+e.message;
        view.notice.hidden=false;
      }
    }finally{b.pending=false;}
  }
  function pollAll(){
    for(const b of [...buckets.values()])pollBucket(b);
  }
  function mount(create){
    return (el,ctx)=>{
      const hostId=ctx.hostId||'local';
      const b=getBucket(hostId);
      const root=element('div','sys-pane'),notice=element('div','sys-notice','正在读取设备信息…');
      el.append(notice,root);
      let topic='';
      const view=create(root,{...ctx,hostId,setTopic(value){topic=value;ctx.setTopic(value);}},
        {...api,refresh:()=>refresh(hostId)});
      view.notice=notice;
      view.hostId=hostId;
      view.request=ctx.request;
      b.views.add(view);
      refresh(hostId);
      return {
        resize:view.resize,
        destroy(){
          b.views.delete(view);
          if(!b.views.size)buckets.delete(hostId);
        },
        topic:()=>topic
      };
    };
  }
  api.on('tick',pollAll);
  api.on('disconnect',()=>{
    for(const b of buckets.values()){b.generation++;b.history=[];}
  });
  document.addEventListener('visibilitychange',()=>{if(!document.hidden)refresh();});
  api.pane({type:'overview',title:'设备概述',icon:'host',permission:'system.read',aliases:['fastfetch','主机','系统'],
    description:'查看硬件、系统、运行时间、存储与传感器',mount:mount(overview),detailWidth:350,detailHeight:342});
  api.pane({type:'tasks',title:'任务管理器',icon:'pulse',permission:'system.read',aliases:['CPU','内存','进程','GPU'],
    description:'查看各核心负载、资源趋势与进程排行',mount:mount(tasks),detailWidth:505,detailHeight:342});
  api.pane({type:'network',title:'网络监控',icon:'network',permission:'system.read',aliases:['流量','网卡','吞吐','TCP'],
    description:'查看网卡状态、收发速率和历史趋势',mount:mount(network),detailWidth:375,detailHeight:225});
  api.pane({type:'htop',title:'资源监控 (htop)',icon:'pulse',permission:'system.read',aliases:['htop','top','性能监控','进程监控'],
    description:'紧凑多核 CPU、内存、核显、温度与实时进程表（类 htop 视图）',mount:mount(htop),detailWidth:420,detailHeight:240});
  api.preset('system','设备监控','host',()=>api.split('x',.38,
    api.split('y',.52,api.leaf('overview'),api.leaf('network')),api.leaf('tasks')),1);
}
