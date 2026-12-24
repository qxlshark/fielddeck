function lineNode(line){
  const row=document.createElement('div'),time=document.createElement('time'),text=document.createElement('span');
  row.className='svc-line';row.dataset.priority=line.priority;
  if(line.time){
    const date=new Date(line.time);
    time.textContent=date.toLocaleTimeString('en-GB',{hour12:false});
    time.title=date.toLocaleString();
  }
  text.textContent=line.message;row.append(time,text);
  return row;
}

export function journal(root,ctx,api){
  root.innerHTML='<div class="svc-logbar"><b>实时日志</b><input type="search" placeholder="筛选日志" aria-label="筛选日志">'+
    '<button class="svc-pause"></button><button class="svc-end">到底部</button></div>'+
    '<div class="svc-output" tabindex="0"><div class="svc-lines"></div><div class="svc-wait"></div></div>'+
    '<div class="svc-logfoot"></div>';
  const $=s=>root.querySelector(s);
  const pause=$('.svc-pause'),output=$('.svc-output'),rows=$('.svc-lines'),goEnd=$('.svc-end');
  const input=$('input'),notice=$('.svc-wait'),foot=$('.svc-logfoot');
  let scope,unit,stream,enabled=false,paused=false,failed='',dropped=0,pinned=true,filter='';
  function status(){
    pause.innerHTML=api.icon(paused||failed?'play':'pause',14)+'<span>'+(failed?'重试':paused?'继续':'暂停')+'</span>';
    pause.title=failed?'重新连接日志':paused?'继续读取日志':'停止读取并保留当前记录';
    pause.setAttribute('aria-label',pause.title);
    pause.setAttribute('aria-pressed',String(paused));
    notice.hidden=!!rows.querySelector('.svc-line:not([hidden])')&&!failed;
    notice.textContent=failed||(rows.childElementCount?'没有匹配的记录':paused?'已暂停':'尚无可读日志，等待新记录…');
    const state=failed?'已断开':paused?'已暂停':stream?'跟踪中':'未连接';
    foot.textContent=state+'  ·  保留最近 400 条'+(dropped?'  ·  限流省略 '+dropped+' 条':'')+'  ·  常见凭据已脱敏';
    goEnd.disabled=pinned;
  }
  function bottom(){
    pinned=true;goEnd.disabled=true;output.scrollTop=output.scrollHeight;
  }
  goEnd.onclick=bottom;
  output.onscroll=()=>{
    pinned=output.scrollTop+output.clientHeight>=output.scrollHeight-8;
    goEnd.disabled=pinned;
  };
  input.oninput=()=>{
    filter=input.value.toLowerCase().trim();
    for(const row of rows.children)row.hidden=!!filter&&!row.textContent.toLowerCase().includes(filter);
    status();if(pinned)bottom();
  };
  function stop(){
    if(stream)ctx.send({op:'services.unfollow',stream});
    stream=null;
  }
  function reset(){
    rows.replaceChildren();dropped=0;failed='';pinned=true;
  }
  async function sync(){
    if(!enabled||!unit||paused||document.hidden||ctx.signal.aborted){
      stop();status();return;
    }
    if(stream||failed)return;
    reset();
    const current=stream='j'+crypto.randomUUID();
    status();
    try{
      await ctx.request('services.follow',{scope,unit,stream});
    }catch(error){
      if(stream!==current)return;
      stop();failed=error.message;status();
    }
  }
  pause.onclick=()=>{
    paused=failed?false:!paused;
    failed='';sync();
  };
  document.addEventListener('visibilitychange',sync,{signal:ctx.signal});
  return {
    select(nextScope,nextUnit,visible){
      if(scope!==nextScope||unit!==nextUnit){
        stop();reset();paused=false;
        scope=nextScope;unit=nextUnit;
      }
      enabled=visible;sync();
    },
    message(m){
      if(m.op!=='services.log'||!stream||stream!==m.stream||m.unit!==unit||m.scope!==scope)return;
      if(m.error){failed=m.error;stream=null;status();return;}
      const fragment=document.createDocumentFragment();
      for(const line of m.lines){
        const row=lineNode(line);
        row.hidden=!!filter&&!row.textContent.toLowerCase().includes(filter);
        fragment.append(row);
      }
      rows.append(fragment);
      while(rows.childElementCount>400)rows.firstChild.remove();
      dropped+=m.dropped||0;status();
      if(pinned)bottom();
    },
    stop
  };
}
