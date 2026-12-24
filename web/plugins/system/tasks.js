import {unknown,element,bar,bytes,number,percent,frequency,chart,dataGrid,filterBox} from './ui.js';

const states={
  running:'运行',sleeping:'睡眠',disk_sleep:'等待 I/O','disk-sleep':'等待 I/O',
  idle:'空闲',stopped:'停止',zombie:'僵尸',dead:'已结束',parked:'挂起',waiting:'等待'
};
const status=s=>states[s]||s||unknown;

export function tasks(root,ctx,api){
  root.classList.add('sys-tasks');
  root.innerHTML='<div class="sys-load"></div>'+
    '<div class="sys-core-list"></div>'+
    '<div class="sys-toolbar"><input type="search" placeholder="筛选进程名、PID 或状态" aria-label="筛选进程">'+
    '<span class="sys-count"></span><button class="sys-hold"></button></div>'+
    '<div class="sys-table sys-processes" aria-label="进程"></div>'+
    '<div class="sys-foot"><span>单核满载为 100%</span><span class="sys-average"></span></div>';
  const $=s=>root.querySelector(s),load=$('.sys-load');
  const hold=$('.sys-hold'),average=$('.sys-average'),cores=$('.sys-core-list');
  let paused=false,sample,filter='';
  function metric(kind,title){
    const box=element('div','sys-metric');
    const value=element('b'),meta=element('small'),plot=element('div','sys-chart');
    const head=element('div','sys-metric-head');
    head.append(element('span','sys-'+kind,title),value,meta);
    box.append(head,plot);
    box.title='近 60 秒 · 0–100%';load.append(box);
    return (history,read,subtitle,visible=true)=>{
      box.hidden=!visible;
      if(!visible)return;
      value.textContent=percent(read(sample));
      meta.textContent=subtitle;
      chart(plot,history,[[kind,read]],100);
    };
  }
  const cpu=metric('cpu','CPU'),memory=metric('memory','内存'),gpu=metric('gpu','GPU');
  function showProcess(row){
    const content=element('div','sys-detail');
    content.append(element('b','',row.name||unknown));
    content.append(element('p','','PID '+row.pid+'  ·  '+status(row.status)+'  ·  CPU '+percent(row.cpu)+'  ·  RSS '+bytes(row.rss)));
    const command=element('code','','读取命令行…');content.append(command);
    api.dialog('进程详情',content);
    if(!row.pid||!row.created){command.textContent='命令行不可用';return;}
    ctx.request('system.process',{pid:row.pid,created:row.created}).then(result=>{
      command.textContent=result.redacted?'命令行含敏感信息，已隐藏':(result.command||'命令行不可用')+(result.truncated?'…':'');
    }).catch(error=>{command.textContent=error.message;});
  }
  const columns=[['name','进程名'],['pid','PID'],['status','状态',status],['threads','线程',number],
    ['cpu','CPU',n=>percent(n),'单核满载为 100%，多线程进程可能超过 100%'],
    ['rss','内存',n=>bytes(n),'常驻内存 RSS']];
  const list=dataGrid($('.sys-table'),columns,'cpu',ctx.can('system.details')?showProcess:null);
  function updateList(){
    if(!sample)return;
    const rows=(sample.processes||[]).filter(row=>!filter||
      [row.name,row.pid,status(row.status),row.status].join(' ').toLowerCase().includes(filter));
    const total=sample.processCount;
    $('.sys-count').textContent=(rows.length===total?'':number(rows.length)+' / ')+number(total)+' 进程';
    list.set(rows.map(row=>({...row,share:row.rss/sample.memory.total*100})),
      sample.processes?'没有匹配的进程':'无法读取进程列表');
  }
  filterBox($('input'),value=>{filter=value;list.reset();updateList();});
  function toggle(){
    hold.innerHTML=api.icon(paused?'play':'pause',14)+'<span>'+(paused?'继续':'暂停')+'</span>';
    hold.setAttribute('aria-label',hold.title=paused?'继续刷新进程':'暂停刷新进程');
    hold.setAttribute('aria-pressed',String(paused));
    ctx.setTopic(paused?'已暂停':'近 60 秒');
  }
  hold.onclick=()=>{paused=!paused;toggle();if(!paused)api.refresh();};
  toggle();
  return {
    wants:()=>paused?null:{processes:true},
    resize:list.resize,
    draw(current,history){
      if(paused||!current.processes)return;
      sample=current;
      cpu(history,s=>s.cpu.percent,frequency(sample.cpu.mhz));
      memory(history,s=>s.memory.percent,bytes(sample.memory.used)+' / '+bytes(sample.memory.total));
      gpu(history,s=>s.gpu.percent,frequency(sample.gpu.mhz),sample.gpu.percent!=null);
      average.textContent=sample.load?'平均负载  '+sample.load.map(n=>n.toFixed(2)).join('   '):'可用内存 '+bytes(sample.memory.available);
      average.title='最近 1、5、15 分钟';
      cores.replaceChildren();
      sample.cpu.cores.forEach((value,i)=>{
        const core=element('div','sys-core');
        core.title='逻辑核心 '+i+' · '+(value==null?'等待采样或未上线':percent(value));
        core.append(element('span','','#'+i),bar(value),element('b','',percent(value,0)));
        cores.append(core);
      });
      updateList();
    }
  };
}
