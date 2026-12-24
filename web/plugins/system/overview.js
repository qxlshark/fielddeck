import {unknown,element,bar,bytes,frequency,percent} from './ui.js';

function elapsed(seconds){
  const days=Math.floor(seconds/86400);
  const time=[Math.floor(seconds/3600)%24,Math.floor(seconds/60)%60,seconds%60];
  return (days?days+' 天 ':'')+time.map(n=>String(n).padStart(2,'0')).join(':');
}

export function overview(root,ctx,api){
  root.classList.add('sys-overview');
  root.innerHTML='<div class="sys-ident"><div class="sys-chip">'+api.icon('host',25)+'</div>'+
    '<div class="sys-machine"><strong></strong><div></div></div>'+
    '<span class="sys-uptime">运行时间<b></b></span></div>'+
    '<dl class="sys-facts"></dl><div class="sys-capacity"></div>'+
    '<div class="sys-sensors"></div>';
  const $=s=>root.querySelector(s);
  const facts=$('.sys-facts'),capacity=$('.sys-capacity'),sensors=$('.sys-sensors');
  function fact(name,text,extra=false){
    const label=element('dt',extra?'sys-more':'',name);
    const value=element('dd',extra?'sys-more':'',text||unknown);
    value.title=value.textContent;facts.append(label,value);
  }
  function meter(label,data,kind,tip){
    const line=element('div','sys-cap');
    line.title=tip;
    const size=data?bytes(data.used)+' / '+bytes(data.total):'不可用';
    line.append(element('span','',label),bar(data?.percent,kind),
      element('span','sys-size',size),element('b','',percent(data?.percent,0)));
    capacity.append(line);
  }
  return {
    draw(sample){
      const {host:h,cpu,memory,swap,disk,gpu,temperatures:temps}=sample;
      $('.sys-machine strong').textContent=h.name;
      const model=h.model||h.os;
      $('.sys-machine div').textContent=model;
      $('.sys-machine div').title=model;
      $('.sys-uptime b').textContent=elapsed(sample.uptime);
      facts.replaceChildren();
      fact('系统',[h.os,h.l4t&&'L4T '+h.l4t].filter(Boolean).join(' · '));
      fact('内核',h.kernel+' · '+h.arch,true);
      fact('处理器',[h.processor,h.physical&&h.physical+' 核',
        h.logical&&h.logical+' 线程',cpu.mhz&&frequency(cpu.mhz)].filter(Boolean).join(' · '));
      fact('系统盘',[h.volume,h.fs,disk&&'可用 '+bytes(disk.free)].filter(Boolean).join(' · '),true);
      if(gpu.name||gpu.mhz){
        fact('图形处理',[gpu.name||'GPU',percent(gpu.percent),gpu.mhz&&frequency(gpu.mhz)]
          .filter(Boolean).join(' · '),true);
      }
      capacity.replaceChildren();
      meter('内存',memory,'memory','总量减去可用内存，当前可用 '+bytes(memory.available));
      meter('存储',disk,'disk','系统分区已使用空间');
      if(swap?.total)meter('交换',swap,'swap','交换空间不计入物理内存');
      sensors.replaceChildren();
      if(!temps.length){
        sensors.append(element('span','','温度传感器不可用'));
      }else{
        const sorted=[...temps].sort((a,b)=>Number(/^(cpu|gpu)/i.test(b.name))-Number(/^(cpu|gpu)/i.test(a.name)));
        for(const t of sorted.slice(0,4)){
          const pair=element('span','',t.name+' ');
          pair.append(element('b','',t.celsius.toFixed(1)+' °C'));sensors.append(pair);
        }
        if(temps.length>4){
          const more=element('button','', '+'+(temps.length-4));
          more.title='查看全部温度传感器';
          more.onclick=()=>{
            const list=element('dl','sys-facts sys-sensor-list');
            for(const t of sorted)list.append(element('dt','',t.name),element('dd','',t.celsius.toFixed(1)+' °C'));
            api.dialog('温度传感器',list);
          };
          sensors.append(more);
        }
      }
      if(gpu.percent==null)sensors.append(element('span','','GPU 负载不可用'));
      ctx.setTopic(h.arch);
    }
  };
}
