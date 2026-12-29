const BACKLOG=256*1024;
const colors={
  dark:{background:'#14181c',foreground:'#d2dce2',cursor:'#7fd6bc',selectionBackground:'#344d50',black:'#172027',red:'#ed927f',green:'#86c6a5',yellow:'#e0bd78',blue:'#81aed9',magenta:'#cba4d0',cyan:'#7bd1cf',white:'#dce2e5'},
  light:{background:'#ffffff',foreground:'#26363e',cursor:'#20756b',selectionBackground:'#c3e1dd',black:'#253039',red:'#a14639',green:'#327650',yellow:'#8a6b22',blue:'#376993',magenta:'#8b558e',cyan:'#22777a',white:'#dae0e2'}
};
function readTermTheme(scheme){
  const fallback=colors[scheme]||colors.dark;
  if(typeof getComputedStyle!=='function'||typeof document==='undefined'||!document.documentElement)return {...fallback};
  const style=getComputedStyle(document.documentElement);
  const pick=(token,key)=>style.getPropertyValue(token)?.trim()||fallback[key];
  return {
    background:pick('--fd-term-bg','background'),
    foreground:pick('--fd-term-fg','foreground'),
    cursor:pick('--fd-term-cursor','cursor'),
    selectionBackground:pick('--fd-term-selection','selectionBackground'),
    black:pick('--fd-term-black','black'),
    red:pick('--fd-term-red','red'),
    green:pick('--fd-term-green','green'),
    yellow:pick('--fd-term-yellow','yellow'),
    blue:pick('--fd-term-blue','blue'),
    magenta:pick('--fd-term-magenta','magenta'),
    cyan:pick('--fd-term-cyan','cyan'),
    white:pick('--fd-term-white','white')
  };
}
let libraries;
function loadScript(path){
  return new Promise((resolve,reject)=>{
    const node=document.createElement('script');node.src=new URL('./vendor/'+path,import.meta.url).href;
    node.onload=resolve;node.onerror=()=>{node.remove();reject(Error(path+' 加载失败'));};
    document.head.append(node);
  });
}
function loadXterm(){
  if(window.Terminal&&window.FitAddon)return Promise.resolve();
  libraries??=Promise.all([loadScript('xterm.js'),loadScript('xterm-addon-fit.js')])
    .catch(e=>{libraries=null;throw e;});
  return libraries;
}
function output(s,data){
  if(s.active&&s.term){s.term.write(data);return;}
  s.queue+=data;
  if(s.queue.length>BACKLOG)s.queue='\r\n[已截断较早的终端输出]\r\n'+s.queue.slice(-BACKLOG+80);
}

export function activate(api){
  api.style('vendor/xterm.css');
  api.style();
  const sessions=new Map();
  function sendFor(s,msg){
    if(s.send)return s.send(msg);
    const hostId=s.hostId||'local';
    if(hostId==='local')return api.send(msg);
    const h=api.host?.(hostId);
    const payload={hostId,...msg};
    if(h?.generation!=null)payload.hostGeneration=h.generation;
    return api.send(payload);
  }
  function session(id,hostId='local'){
    if(!sessions.has(id))sessions.set(id,{id,hostId,send:null,queue:'',active:false,status:'idle'});
    return sessions.get(id);
  }
  function open(s,command){
    if(s.status==='opening'||s.status==='open')return false;
    s.cols=s.term?.cols||80;s.rows=s.term?.rows||24;
    const msg={op:'pty-open',id:s.id,cols:s.cols,rows:s.rows};
    if(command!==undefined)msg.command=command;
    if(sendFor(s,msg)){s.status='opening';return true;}
    s.status='exited';output(s,'\r\n[连接不可用，按 Enter 打开 Bash]\r\n');
    return false;
  }
  function launch(command,title='Bash'){
    if(typeof command!=='string'||!command.trim()||command.length>8192||command.includes('\0'))
      throw Error('请输入有效的 Bash 命令，最多 8192 字符');
    const targetHost=api.activeHost?.()||'local';
    // Never put Bash source in pane params, a tab title or the retained session.
    return api.openPane('terminal',{
      title,
      ...(targetHost!=='local'?{hostId:targetHost}:{}),
      beforeOpen:id=>{
        if(sessions.has(id))return false;
        if(open(session(id,targetHost),command))return true;
        sessions.delete(id);return false;
      }
    });
  }
  function syncSize(s){
    if(!s.active||s.status!=='open'||!s.term)return;
    const {cols,rows}=s.term;
    if(cols===s.cols&&rows===s.rows)return;
    if(sendFor(s,{op:'pty-resize',id:s.id,cols,rows})){s.cols=cols;s.rows=rows;}
  }
  api.on('message',m=>{
    const s=sessions.get(m.id);
    if(!s)return;
    const msgHost=typeof m.hostId==='string'?m.hostId:'local';
    if((s.hostId||'local')!==msgHost)return;
    if(m.op==='pty-data'&&typeof m.data==='string')output(s,m.data);
    if(m.op==='pty-open'){s.status='open';syncSize(s);}
    if(m.op==='pty-exit'){
      s.status='exited';
      output(s,'\r\n[Bash 已退出'+(Number.isInteger(m.code)?' · '+m.code:'')+'，按 Enter 重启]\r\n');
    }
    if(m.op==='error'&&m.request?.startsWith('pty-')){
      if(m.request==='pty-open'||m.code==='closed')s.status='exited';
      output(s,'\r\n['+m.message+(s.status==='exited'?'，按 Enter 打开 Bash':'')+']\r\n');
    }
  });
  api.on('disconnect',()=>{
    for(const s of sessions.values()){
      if(s.status==='opening'||s.status==='open')output(s,'\r\n[与主机的会话已断开]\r\n');
      s.status='idle';
    }
  });
  api.on('release',(id,type)=>{
    const s=sessions.get(id);
    if(type!=='terminal'||!s)return;
    if(s.status==='opening'||s.status==='open')sendFor(s,{op:'pty-close',id});
    s.term?.dispose();s.holder?.remove();sessions.delete(id);
  });
  api.on('theme',mode=>{
    const next=readTermTheme(mode);
    for(const s of sessions.values())if(s.term)s.term.options.theme=next;
  });
  function mount(el,ctx){
    const hostId=ctx.hostId||'local';
    const s=session(ctx.id,hostId),root=document.createElement('div'),waiting=document.createElement('span');
    s.hostId=hostId;
    s.send=ctx.send||null;
    root.className='rv-terminal';root.dataset.inputOwner='terminal';
    waiting.className='terminal-wait';waiting.textContent='正在加载终端…';
    root.append(waiting);el.append(root);
    function resize(){
      if(ctx.signal.aborted||!s.active||!s.fit||root.clientWidth<34||root.clientHeight<24)return;
      s.fit.fit();syncSize(s);
    }
    async function attach(){
      await loadXterm();
      if(ctx.signal.aborted)return;
      const theme=readTermTheme(document.documentElement.dataset.theme);
      if(!s.term){
        s.holder=document.createElement('div');s.holder.className='rv-xterm';root.append(s.holder);
        s.term=new window.Terminal({fontFamily:'"Cascadia Code","Cascadia Mono",Consolas,"Liberation Mono",monospace',
          fontSize:13,lineHeight:1.18,cursorBlink:true,scrollback:2500,theme,allowProposedApi:false});
        s.fit=new window.FitAddon.FitAddon();s.term.loadAddon(s.fit);s.term.open(s.holder);
        s.term.onData(data=>{
          if(!s.active||!api.isConnected())return;
          if(s.status==='exited'&&data==='\r')open(s);
          else if(s.status==='open')sendFor(s,{op:'pty-input',id:s.id,data});
        });
        s.term.onResize(()=>syncSize(s));
      }else{
        root.append(s.holder);s.term.options.theme=theme;
      }
      waiting.hidden=true;s.active=true;
      if(s.queue){s.term.write(s.queue);s.queue='';}
      resize();
      if(s.status==='idle')open(s);
    }
    attach().catch(e=>{if(!ctx.signal.aborted){waiting.hidden=false;waiting.textContent=e.message;}});
    return {resize,destroy(){s.active=false;s.send=null;s.holder?.remove();root.remove();}};
  }
  api.pane({type:'terminal',title:'Bash 终端',icon:'terminal',topic:'PTY',permission:'terminal.run',
    description:'在设备工作目录中打开交互式 Bash',mount});
  if(!api.hasPane('files')){
    api.preset('developer',api.can('files.read')?'终端与文件':'Bash 终端','terminal',()=>
      api.hasPane('files')?api.split('x',.59,api.leaf('terminal'),api.leaf('files')):api.leaf('terminal'),20);
  }
  api.provider({prefix:'>',label:'运行 Bash 命令',short:'Bash',placeholder:'> Bash 命令',icon:'terminal',
    empty:'输入要在远端 Bash 中运行的命令',permission:'terminal.run',
    query:command=>[{icon:'terminal',tag:'Bash',title:command,description:'在新终端中运行',action:()=>launch(command)}]});
  api.tasks(async()=>{
    const targetHost=api.activeHost?.()||'local';
    const {tasks}=await api.request('tasks',targetHost==='local'?{}:{hostId:targetHost});
    return tasks.map(task=>({...task,icon:'terminal',description:task.description||task.command,
      action:()=>launch(task.command,task.title)}));
  });
}
