import {unknown,element,bytes,number,percent,frequency,dataGrid,filterBox} from './ui.js';

const states={
  running:'运行',sleeping:'睡眠',disk_sleep:'I/O','disk-sleep':'I/O',
  idle:'空闲',stopped:'停止',zombie:'僵尸',dead:'结束',parked:'挂起',waiting:'等待'
};
const status=s=>states[s]||s||unknown;

function compactUptime(seconds){
  if(!Number.isFinite(seconds))return unknown;
  const days=Math.floor(seconds/86400);
  const hh=String(Math.floor(seconds/3600)%24).padStart(2,'0');
  const mm=String(Math.floor(seconds/60)%60).padStart(2,'0');
  const ss=String(Math.floor(seconds)%60).padStart(2,'0');
  return (days?days+'d ':'')+hh+':'+mm+':'+ss;
}

function usageLevel(value){
  if(!Number.isFinite(value))return 'normal';
  if(value>=90)return 'hot';
  if(value>75)return 'warn';
  return 'normal';
}

function meterTrack(value,kind='core'){
  const track=element('span','htop-bar');
  const fill=element('i','htop-fill htop-fill-'+kind);
  const clamped=Math.max(0,Math.min(100,Number.isFinite(value)?value:0));
  fill.style.width=clamped+'%';
  fill.dataset.level=usageLevel(value);
  track.append(fill);
  return track;
}

function sortTemperatures(temps){
  const score=name=>{
    if(/tctl|tdie|package|cpu|coretemp|k10temp/i.test(name))return 0;
    if(/gpu|amdgpu|nvidia|edge|junction/i.test(name))return 1;
    return 2;
  };
  return [...temps].sort((a,b)=>score(a.name)-score(b.name));
}

export function htop(root,ctx,api){
  root.classList.add('sys-htop');
  root.innerHTML='<div class="htop-head">'+
    '<div class="htop-cores" aria-label="多核 CPU 使用率"></div>'+
    '<div class="htop-meters"></div>'+
    '<div class="htop-summary"></div>'+
    '</div>'+
    '<div class="sys-toolbar htop-toolbar">'+
    '<input type="search" placeholder="筛选进程名、PID 或状态" aria-label="筛选进程">'+
    '<span class="sys-count"></span>'+
    '<button class="sys-hold"></button>'+
    '</div>'+
    '<div class="sys-table sys-processes htop-processes" aria-label="实时进程"></div>';

  const $=s=>root.querySelector(s);
  const coresEl=$('.htop-cores'),metersEl=$('.htop-meters'),summaryEl=$('.htop-summary');
  const hold=$('.sys-hold'),countEl=$('.sys-count');
  let paused=false,sample=null,filter='';

  function showProcess(row){
    const content=element('div','sys-detail');
    content.append(element('b','',row.name||unknown));
    content.append(element('p','','PID '+row.pid+'  ·  '+status(row.status)+'  ·  CPU '+percent(row.cpu)+'  ·  RSS '+bytes(row.rss)));
    const command=element('code','','读取命令行…');
    content.append(command);
    api.dialog('进程详情',content);
    if(!row.pid||!row.created){command.textContent='命令行不可用';return;}
    ctx.request('system.process',{pid:row.pid,created:row.created}).then(result=>{
      command.textContent=result.redacted?'命令行含敏感信息，已隐藏':(result.command||'命令行不可用')+(result.truncated?'…':'');
    }).catch(error=>{command.textContent=error.message;});
  }

  const columns=[
    ['pid','PID'],
    ['name','进程名'],
    ['status','状态',status],
    ['threads','线程',number],
    ['cpu','CPU%',n=>percent(n),'单核满载为 100%，多线程进程可能超过 100%'],
    ['rss','内存',n=>bytes(n),'常驻内存 RSS']
  ];
  const list=dataGrid($('.htop-processes'),columns,'cpu',ctx.can('system.details')?showProcess:null);

  function updateList(){
    if(!sample)return;
    const rows=(sample.processes||[]).filter(row=>!filter||
      [row.name,row.pid,status(row.status),row.status].join(' ').toLowerCase().includes(filter));
    const total=sample.processCount??rows.length;
    countEl.textContent=(rows.length===total?'':number(rows.length)+' / ')+number(total)+' 进程';
    const memTotal=sample.memory?.total||1;
    list.set(rows.map(row=>({...row,share:row.rss?row.rss/memTotal*100:0})),
      sample.processes?'没有匹配的进程':'无法读取进程列表');
  }

  filterBox($('input'),value=>{filter=value;list.reset();updateList();});

  function updateTopic(){
    if(paused){ctx.setTopic('已暂停');return;}
    if(!sample){ctx.setTopic('HTOP');return;}
    const parts=['CPU '+percent(sample.cpu?.percent,0),'MEM '+percent(sample.memory?.percent,0)];
    if(sample.gpu?.percent!=null)parts.push('GPU '+percent(sample.gpu.percent,0));
    ctx.setTopic(parts.join(' · '));
  }

  function toggle(){
    hold.innerHTML=api.icon(paused?'play':'pause',13)+'<span>'+(paused?'继续':'暂停')+'</span>';
    hold.setAttribute('aria-label',hold.title=paused?'继续刷新':'暂停刷新');
    hold.setAttribute('aria-pressed',String(paused));
    updateTopic();
  }
  hold.onclick=()=>{paused=!paused;toggle();if(!paused)api.refresh();};
  toggle();

  function addMeter(label,pct,text,kind,tip){
    const row=element('div','htop-meter');
    if(tip)row.title=tip;
    const lbl=element('span','htop-meter-label htop-label-'+kind,label);
    const val=element('span','htop-meter-val',text);
    row.append(lbl,meterTrack(pct,kind),val);
    metersEl.append(row);
  }

  return {
    wants:()=>paused?null:{processes:true},
    resize:list.resize,
    draw(current){
      if(paused||!current.processes)return;
      sample=current;

      coresEl.replaceChildren();
      const perCore=Array.isArray(sample.cpu?.cores)?sample.cpu.cores:[];
      perCore.forEach((value,i)=>{
        const cell=element('div','htop-core');
        cell.title='CPU '+i+' · '+(value==null?'等待采样':percent(value));
        const idx=element('span','htop-core-idx',String(i));
        const pct=element('b','htop-core-pct',percent(value,0));
        pct.dataset.level=usageLevel(value);
        cell.append(idx,meterTrack(value,'core'),pct);
        coresEl.append(cell);
      });

      metersEl.replaceChildren();
      const mem=sample.memory;
      if(mem){
        addMeter('Mem',mem.percent,bytes(mem.used)+' / '+bytes(mem.total)+' ('+percent(mem.percent,0)+')','mem',
          '物理内存已用 · 可用 '+bytes(mem.available));
      }
      if(sample.swap?.total){
        addMeter('Swp',sample.swap.percent,bytes(sample.swap.used)+' / '+bytes(sample.swap.total)+' ('+percent(sample.swap.percent,0)+')','swp',
          '交换空间使用率');
      }
      if(sample.gpu?.percent!=null){
        const gpuText=percent(sample.gpu.percent,0)+(sample.gpu.mhz?' · '+frequency(sample.gpu.mhz):'');
        addMeter('GPU',sample.gpu.percent,gpuText,'gpu',sample.gpu.name||'图形处理器负载');
      }

      summaryEl.replaceChildren();
      const addItem=(label,val,tip='')=>{
        const item=element('span','htop-stat');
        if(tip)item.title=tip;
        item.append(element('span','htop-stat-k',label),element('b','htop-stat-v',val));
        summaryEl.append(item);
      };
      if(Array.isArray(sample.load)&&sample.load.length){
        addItem('Load',sample.load.map(n=>n.toFixed(2)).join(' '),'1 / 5 / 15 分钟平均负载');
      }
      addItem('Up',compactUptime(sample.uptime),'系统运行时间');
      const running=(sample.processes||[]).filter(p=>p.status==='running').length;
      const totalTasks=sample.processCount??(sample.processes?.length||0);
      addItem('Tasks',number(totalTasks)+(running?' ('+running+' run)':''),'进程总数与运行中数量');

      const temps=Array.isArray(sample.temperatures)?sortTemperatures(sample.temperatures):[];
      if(temps.length){
        const topText=temps.slice(0,2).map(t=>t.name+' '+Math.round(t.celsius)+'°C').join(' · ');
        const tempItem=element('span','htop-stat htop-temps');
        tempItem.title=temps.map(t=>t.name+' '+t.celsius.toFixed(1)+'°C').join('\n');
        tempItem.append(element('b','htop-stat-v',topText));
        summaryEl.append(tempItem);
      }

      updateTopic();
      updateList();
    }
  };
}
