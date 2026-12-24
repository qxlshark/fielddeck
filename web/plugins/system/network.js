import {unknown,element,bytes,rate,number,chart,dataGrid,filterBox} from './ui.js';

function sum(record,key,selected){
  const rows=record.network.filter(row=>selected?row.name===selected:!row.loop);
  const values=rows.map(row=>row[key]).filter(Number.isFinite);
  return values.length?values.reduce((a,b)=>a+b,0):null;
}

export function network(root,ctx,api){
  const detail=ctx.can('system.details');
  root.classList.add('sys-network');
  root.innerHTML='<div class="sys-toolbar"><select aria-label="选择网络接口"></select>'+
    '<input type="search" aria-label="筛选连接" placeholder="地址、协议、状态或 PID" hidden>'+
    '<button class="sys-addresses" hidden>网卡地址</button>'+
    '<button class="sys-switch" aria-pressed="false">连接明细</button></div>'+
    '<div class="sys-throughput"><div class="sys-rates"><span class="sys-cpu">↓ 接收 <b></b></span>'+
      '<span class="sys-memory">↑ 发送 <b></b></span></div>'+
      '<div class="sys-net-chart"><div class="sys-chart"></div><span class="sys-scale"></span></div>'+
      '<div class="sys-axis"><span>−60 s</span><span>−30 s</span><span>现在</span></div>'+
      '<div class="sys-interfaces"></div></div>'+
    '<div class="sys-table sys-connections" aria-label="网络连接" hidden></div>'+
    '<div class="sys-foot"></div>';
  const $=s=>root.querySelector(s),selector=$('select'),input=$('input'),toggle=$('.sys-switch');
  const rates=$('.sys-throughput'),table=$('.sys-connections'),foot=$('.sys-foot');
  let selection=typeof ctx.params?.interface==='string'?ctx.params.interface:'';
  let connections=false,sample,records,filter='',names='';
  toggle.hidden=!detail;
  function detailList(title,items){
    const list=element('dl','sys-facts sys-address-list');
    for(const [label,value] of items){
      list.append(element('dt','',label),element('dd','',value||unknown));
    }
    if(!items.length)list.append(element('dt','','无可用地址'));
    api.dialog(title,list);
  }
  $('.sys-addresses').onclick=()=>detailList('网卡地址',Object.entries(sample?.addresses||{})
    .map(([name,values])=>[name,values.join('\n')]));
  const list=dataGrid(table,[['protocol','协议'],['local','本机'],['remote','远端',x=>x||unknown],
    ['status','状态',x=>x==='NONE'?unknown:x],['pid','PID']],null,
    row=>detailList(row.protocol+' 连接',[['本机',row.local],['远端',row.remote],
      ['状态',row.status==='NONE'?unknown:row.status],['PID',row.pid]]));
  function showConnections(){
    if(!sample||!('connections' in sample)){
      list.set([],'正在读取连接…');foot.textContent='';return;
    }
    const rows=(sample.connections||[]).filter(row=>!filter||
      Object.values(row).join(' ').toLowerCase().includes(filter));
    list.set(rows,sample.connections?'没有匹配的连接':'网关无权读取连接或系统不支持');
    foot.textContent=number(rows.length)+' / '+number(sample.connectionCount)+' 条可见连接  ·  仅含网关账号可读取的套接字';
    ctx.setTopic('TCP / UDP');
  }
  function showRates(){
    if(!sample)return;
    const keys=JSON.stringify(sample.network.map(row=>row.name));
    if(keys!==names){
      names=keys;
      selector.replaceChildren(new Option('所有接口 · 不含回环',''));
      for(const row of sample.network)selector.add(new Option(row.name,row.name));
      if(!sample.network.some(row=>row.name===selection))selection='';
      selector.value=selection;
    }
    const inbound=s=>sum(s,'inbound',selection),outbound=s=>sum(s,'outbound',selection);
    $('.sys-cpu b').textContent=rate(inbound(sample));
    $('.sys-memory b').textContent=rate(outbound(sample));
    const peak=Math.max(1,...records.flatMap(row=>[inbound(row)||0,outbound(row)||0]));
    const scale=Math.max(1024,2**Math.ceil(Math.log2(peak)));
    $('.sys-scale').textContent=rate(scale);
    chart($('.sys-chart'),records,[['cpu',inbound],['memory',outbound]],scale);
    const group=$('.sys-interfaces');
    const visible=sample.network.filter(row=>selection?row.name===selection:!row.loop);
    const parts=visible.map(row=>{
      const item=element('div','sys-if');
      item.dataset.up=String(row.up);
      item.append(element('span','',row.name),
        element('span','sys-if-speed',row.up===false?'断开':row.speed?number(row.speed)+' Mb/s':row.up?'在线':unknown),
        element('span','','↓ '+rate(row.inbound)),element('span','','↑ '+rate(row.outbound)));
      item.title=row.name+' · 累计接收 '+bytes(row.rx)+' · 发送 '+bytes(row.tx)+
        ' · 丢包 '+number(row.drops)+' · 错误 '+number(row.errors);
      return item;
    });
    if(!parts.length)parts.push(element('div','sys-empty','未找到可用的网络接口'));
    group.replaceChildren(...parts);
    foot.textContent='累计接收 '+bytes(sum(sample,'rx',selection))+'　发送 '+bytes(sum(sample,'tx',selection));
    ctx.setTopic('近 60 秒');
  }
  selector.onchange=()=>{
    selection=selector.value;
    ctx.setParams({interface:selection});showRates();
  };
  filterBox(input,value=>{filter=value;list.reset();showConnections();});
  toggle.onclick=()=>{
    connections=!connections;
    selector.hidden=rates.hidden=connections;
    input.hidden=table.hidden=$('.sys-addresses').hidden=!connections;
    toggle.textContent=connections?'返回吞吐':'连接明细';
    toggle.setAttribute('aria-pressed',String(connections));
    if(connections){showConnections();api.refresh();}
    else showRates();
  };
  return {
    wants:()=>({connections}),
    resize(){if(connections)list.resize();},
    draw(current,history){
      sample=current;records=history;
      if(connections)showConnections();
      else showRates();
    }
  };
}
