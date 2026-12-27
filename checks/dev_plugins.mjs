// Registration, command and editor tests. DOM interactions are covered by dev_plugins_browser.mjs.
import assert from 'node:assert/strict';
import {pluginHost} from '../web/plugin-host.js';
import {leaves,presets,types} from '../web/model.js';
import {createEditor} from '../web/plugins/files/editor.js';
import {DRAG_MIME,activate as activateFiles,createFileTransferState,planTransfer} from '../web/plugins/files/index.js';

const caps={terminal:['terminal.run'],files:['files.read','files.write']};
globalThis.location={origin:'https://localhost'};
globalThis.document={head:{append(){}},createElement:()=>({})};
for(const names of [['files'],['terminal'],['terminal','files'],['files','terminal']]){
  delete presets.developer;
  delete types.terminal;delete types.files;
  const messages=[],opened=[];
  let online=true;
  const host=pluginHost({apiVersion:1,plugins:Object.fromEntries(names.map(name=>[name,caps[name]]))},{
    notify:assert.fail,paneType:()=>'files',extension:()=>({}),
    openPane(type,{title,beforeOpen,params}){
      const id='test-'+opened.length;
      if(beforeOpen?.(id)===false)throw Error('offline');
      opened.push({type,title,id,params});
      return id;
    },
    send(msg){if(!online)return false;messages.push(msg);return true;},
    request:async op=>op==='tasks'?{tasks:[{type:'bash',title:'Sample',command:'printf task'}]}:
      {entries:[{path:'/sample.py',type:'file'}]}
  });
  await host.load();
  assert.deepEqual(host.failures,[]);
  assert.deepEqual([...host.panes.keys()],names);
  assert.deepEqual(leaves(presets.developer[2]()).map(n=>n.type),names.length===1?names:['terminal','files']);
  assert.equal(host.providers.has('?'),names.includes('files'));
  assert.equal(host.providers.has('>'),names.includes('terminal'));
  if(host.providers.has('?')){
    const result=await host.providers.get('?').query('sample');
    result.rows[0].action();
    assert.deepEqual(opened.at(-1).params,{path:'/sample.py',type:'file'});
  }
  if(host.providers.has('>')){
    const command=host.providers.get('>').query('printf raw')[0];
    const task=(await host.tasks[0]())[0];
    const a=command.action(),b=task.action();
    assert.notEqual(a,b);
    assert.deepEqual(messages.map(m=>m.command),['printf raw','printf task']);
    assert(!JSON.stringify(opened).includes('printf'));
    host.emit('message',{op:'pty-open',id:a});
    host.emit('visibility',[]);
    assert.equal(messages.length,2);
    host.emit('release',a,'terminal');
    assert.deepEqual(messages.at(-1),{op:'pty-close',id:a});
    host.emit('disconnect');host.emit('connect');
    assert.equal(messages.length,3);
    online=false;
    assert.throws(()=>command.action(),/offline/);
    online=true;
    command.action();
    assert.equal(messages.length,4);
  }
}
const editor=createEditor('sample.py','line one\r\nline two\r\n',false);
assert.equal(editor.language,'Python');
assert.equal(editor.doc.toString(),'line one\nline two\n');
assert(!editor.dirty);

// --- Pure file transfer & clipboard state tests ---
{
  const srcFile={hostId:'robot-a',path:'/src/app.py',name:'app.py',type:'file'};
  const srcDir={hostId:'robot-a',path:'/src/pkg',name:'pkg',type:'dir'};

  const copyPlan=planTransfer({mode:'copy',source:srcFile,targetHostId:'robot-a',targetDir:'/dst'});
  assert.deepEqual(copyPlan,{
    ok:true,mode:'copy',op:'files.copy',
    params:{path:'/src/app.py',newPath:'/dst/app.py',autoRename:true},
    targetDir:'/dst',sourceParent:'/src'
  });

  // Same-directory copy allowed with autoRename; same-directory move is a no-op.
  assert.equal(planTransfer({mode:'copy',source:srcFile,targetHostId:'robot-a',targetDir:'/src'}).ok,true);
  assert.equal(planTransfer({mode:'move',source:srcFile,targetHostId:'robot-a',targetDir:'/src'}).reason,'same_dir_noop');

  const movePlan=planTransfer({mode:'move',source:srcFile,targetHostId:'robot-a',targetDir:'/dst'});
  assert.deepEqual(movePlan,{
    ok:true,mode:'move',op:'files.rename',
    params:{path:'/src/app.py',newPath:'/dst/app.py'},
    targetDir:'/dst',sourceParent:'/src'
  });

  // Self / descendant directory guards
  assert.equal(planTransfer({mode:'copy',source:srcDir,targetHostId:'robot-a',targetDir:'/src/pkg'}).reason,'self_descendant');
  assert.equal(planTransfer({mode:'copy',source:srcDir,targetHostId:'robot-a',targetDir:'/src/pkg/sub'}).reason,'self_descendant');
  assert.equal(planTransfer({mode:'move',source:srcDir,targetHostId:'robot-a',targetDir:'/src/pkg/sub'}).reason,'self_descendant');

  // Cross-host guard
  const cross=planTransfer({mode:'copy',source:srcFile,targetHostId:'robot-b',targetDir:'/dst'});
  assert.equal(cross.ok,false);
  assert.equal(cross.reason,'cross_host');

  // Shared transfer state subscription
  const state=createFileTransferState();
  const events=[];
  const unsub=state.subscribe(ev=>events.push(ev.kind));
  state.setClipboard({mode:'copy',...srcFile});
  state.setDrag(srcFile);
  state.clearDrag();
  state.clearClipboard();
  unsub();
  assert.deepEqual(events,['clipboard','drag','drag','clipboard']);
}

// --- Mounted multi-pane DOM interaction tests (clipboard Ctrl+C/X/V + cross-pane drag copy/Shift-move + cross-host reject) ---
{
  class FakeClassList{
    constructor(el){this.el=el;this.set=new Set();}
    sync(){this.el._className=[...this.set].join(' ');}
    setFrom(str){this.set=new Set(String(str||'').split(/\s+/).filter(Boolean));this.sync();}
    add(...cls){for(const c of cls)if(c)this.set.add(c);this.sync();}
    remove(...cls){for(const c of cls)this.set.delete(c);this.sync();}
    toggle(c,force){const on=force===undefined?!this.set.has(c):!!force;if(on)this.set.add(c);else this.set.delete(c);this.sync();return on;}
    contains(c){return this.set.has(c);}
  }
  class FakeElement{
    constructor(tag){
      this.tagName=tag.toUpperCase();
      this.children=[];
      this.parentElement=null;
      this.dataset={};
      this.attributes={};
      this.listeners=new Map();
      this.classList=new FakeClassList(this);
      this._className='';
      this.hidden=false;
      this.disabled=false;
      this.textContent='';
      this.innerHTML='';
      this.title='';
      this.draggable=false;
    }
    get className(){return this._className;}
    set className(v){this.classList.setFrom(v);}
    get childElementCount(){return this.children.length;}
    append(...nodes){
      for(const n of nodes){
        if(!n)continue;
        if(n.tagName==='#FRAGMENT'){
          for(const ch of n.children){ch.parentElement=this;this.children.push(ch);}
          n.children=[];
        }else if(typeof n==='string'){
          this.textContent+=n;
        }else{
          n.parentElement=this;this.children.push(n);
        }
      }
    }
    replaceChildren(...nodes){this.children=[];this.append(...nodes);}
    remove(){if(this.parentElement){this.parentElement.children=this.parentElement.children.filter(c=>c!==this);this.parentElement=null;}}
    setAttribute(k,v){this.attributes[k]=String(v);}
    getAttribute(k){return this.attributes[k];}
    addEventListener(type,fn){if(!this.listeners.has(type))this.listeners.set(type,[]);this.listeners.get(type).push(fn);}
    dispatch(type,ev={}){
      const event={type,target:this,defaultPrevented:false,propagationStopped:false,
        preventDefault(){this.defaultPrevented=true;},
        stopPropagation(){this.propagationStopped=true;},...ev};
      let cur=this;
      while(cur){
        for(const fn of cur.listeners.get(type)||[])fn(event);
        if(type==='click'&&cur.onclick)cur.onclick(event);
        if(event.propagationStopped)break;
        cur=cur.parentElement;
      }
      return event;
    }
    contains(node){let cur=node;while(cur){if(cur===this)return true;cur=cur.parentElement;}return false;}
    matches(sel){
      if(sel.includes(','))return sel.split(',').some(s=>this.matches(s.trim()));
      const parts=sel.match(/(\.[A-Za-z0-9_-]+|\[[^\]]+\]|[A-Za-z0-9_-]+)/g)||[];
      for(const p of parts){
        if(p.startsWith('.')){if(!this.classList.contains(p.slice(1)))return false;}
        else if(p.startsWith('[')){
          const m=p.match(/^\[([^=\]]+)(?:=["']?([^"'\]]*)["']?)?\]$/);
          if(!m)return false;
          const k=m[1],v=m[2];
          const actual=k.startsWith('data-')?this.dataset[k.slice(5)]:(k in this.attributes?this.attributes[k]:this[k]);
          if(v===undefined?actual===undefined:actual!==v)return false;
        }else if(this.tagName!==p.toUpperCase())return false;
      }
      return parts.length>0;
    }
    closest(sel){let cur=this;while(cur){if(cur.matches(sel))return cur;cur=cur.parentElement;}return null;}
    querySelectorAll(sel){
      const out=[];
      const walk=el=>{for(const c of el.children){if(c.matches(sel))out.push(c);walk(c);}};
      walk(this);
      return out;
    }
    querySelector(sel){return this.querySelectorAll(sel)[0]||null;}
    scrollIntoView(){}
  }
  globalThis.document={
    head:{append(){}},
    body:new FakeElement('body'),
    createElement:tag=>new FakeElement(tag),
    createDocumentFragment:()=>new FakeElement('#FRAGMENT'),
  };
  globalThis.window={getSelection:()=>({toString:()=>''})};

  let registeredPane=null;
  const notices=[],requests=[];
  const mockApi={
    style(){},on(){},provider(){},command(){},preset(){},
    can:()=>true,hasPane:()=>true,notify:msg=>notices.push(msg),
    openPane(){},palette(){},activeHost:()=>'robot-a',host:()=>null,
    request:async()=>{throw Error('unexpected');},
    pane(def){registeredPane=def;},
  };
  activateFiles(mockApi);
  assert.ok(registeredPane);

  const fsEntries={
    'robot-a:/src':[{name:'app.py',path:'/src/app.py',type:'file',size:42}],
    'robot-a:/dst':[{name:'sub',path:'/dst/sub',type:'dir',size:0}],
    'robot-b:/other':[{name:'notes.txt',path:'/other/notes.txt',type:'file',size:12}],
  };
  const mountPane=async (id,hostId,path)=>{
    const el=new FakeElement('div');
    const ac=new AbortController();
    const view=registeredPane.mount(el,{
      id,hostId,signal:ac.signal,params:{path,type:'dir'},
      can:()=>true,setTopic(){},setParams(){},
      request:async (op,fields={})=>{
        requests.push({pane:id,hostId,op,...fields});
        if(op==='files')return {path:fields.path,entries:fsEntries[hostId+':'+fields.path]||[]};
        if(op==='files.copy')return {ok:true,path:fields.newPath,type:'file',copied:1};
        if(op==='files.rename')return {ok:true,path:fields.path,newPath:fields.newPath};
        return {ok:true};
      }
    });
    await new Promise(r=>setTimeout(r,0));
    return {el,view,ac};
  };

  const paneA=await mountPane('pA','robot-a','/src');
  const paneB=await mountPane('pB','robot-a','/dst');
  const paneC=await mountPane('pC','robot-b','/other');
  const rowApp=paneA.el.querySelector('.rv-file-row[data-path="/src/app.py"]');
  assert.ok(rowApp&&rowApp.draggable===true);
  const pasteB=paneB.el.querySelector('.file-tool-paste');
  const pasteC=paneC.el.querySelector('.file-tool-paste');
  assert.equal(pasteB.hidden,true);

  // 1) Copy via row button on Pane A -> Paste button enabled on Pane B, disabled on Pane C (cross-host)
  const copyBtn=rowApp.querySelector('.rv-entry-op[title="复制"]');
  copyBtn.dispatch('click');
  assert.equal(pasteB.hidden,false);
  assert.equal(pasteB.disabled,false);
  assert.equal(pasteC.hidden,false);
  assert.equal(pasteC.disabled,true);
  assert.match(pasteC.title,/跨主机/);

  // Paste on Pane B triggers files.copy with autoRename: true
  requests.length=0;
  pasteB.dispatch('click');
  await new Promise(r=>setTimeout(r,0));
  assert.ok(requests.some(r=>r.hostId==='robot-a'&&r.op==='files.copy'&&r.path==='/src/app.py'&&r.newPath==='/dst/app.py'&&r.autoRename===true));

  // 2) Ctrl+X on Pane A + Ctrl+V on Pane B triggers files.rename & refreshes both panes
  requests.length=0;
  rowApp.dispatch('focusin');
  paneA.el.querySelector('.rv-files').dispatch('keydown',{key:'x',ctrlKey:true});
  assert.equal(rowApp.classList.contains('is-cut'),true);
  paneB.el.querySelector('.rv-files').dispatch('keydown',{key:'v',ctrlKey:true});
  await new Promise(r=>setTimeout(r,0));
  assert.ok(requests.some(r=>r.hostId==='robot-a'&&r.op==='files.rename'&&r.path==='/src/app.py'&&r.newPath==='/dst/app.py'));
  assert.ok(requests.some(r=>r.pane==='pA'&&r.op==='files'&&r.path==='/src'));
  assert.ok(requests.some(r=>r.pane==='pB'&&r.op==='files'&&r.path==='/dst'));
  assert.equal(pasteB.hidden,true);

  // 3) Cross-pane same-host drag-and-drop: default COPY without Shift
  requests.length=0;
  const freshRowA=paneA.el.querySelector('.rv-file-row[data-path="/src/app.py"]');
  const dragStore=new Map();
  const dt={setData:(k,v)=>dragStore.set(k,v),getData:k=>dragStore.get(k)||'',dropEffect:'',effectAllowed:'',types:[DRAG_MIME]};
  freshRowA.dispatch('dragstart',{dataTransfer:dt});
  const listB=paneB.el.querySelector('.file-list');
  const overEv=listB.dispatch('dragover',{dataTransfer:dt,shiftKey:false});
  assert.equal(overEv.defaultPrevented,true);
  assert.equal(dt.dropEffect,'copy');
  listB.dispatch('drop',{dataTransfer:dt,shiftKey:false});
  await new Promise(r=>setTimeout(r,0));
  assert.ok(requests.some(r=>r.hostId==='robot-a'&&r.op==='files.copy'&&r.path==='/src/app.py'&&r.newPath==='/dst/app.py'&&r.autoRename===true));

  // 4) Cross-pane same-host drag-and-drop onto directory row WITH Shift -> MOVE
  requests.length=0;
  const rowSubB=paneB.el.querySelector('.rv-file-row[data-path="/dst/sub"]');
  freshRowA.dispatch('dragstart',{dataTransfer:dt});
  const overDirEv=rowSubB.dispatch('dragover',{dataTransfer:dt,shiftKey:true});
  assert.equal(overDirEv.defaultPrevented,true);
  assert.equal(dt.dropEffect,'move');
  assert.equal(rowSubB.classList.contains('drop-target'),true);
  rowSubB.dispatch('drop',{dataTransfer:dt,shiftKey:true});
  await new Promise(r=>setTimeout(r,0));
  assert.ok(requests.some(r=>r.hostId==='robot-a'&&r.op==='files.rename'&&r.path==='/src/app.py'&&r.newPath==='/dst/sub/app.py'));

  // 5) Cross-host drag rejection (Pane A robot-a -> Pane C robot-b)
  requests.length=0;notices.length=0;
  const rowA2=paneA.el.querySelector('.rv-file-row[data-path="/src/app.py"]');
  const listC=paneC.el.querySelector('.file-list');
  rowA2.dispatch('dragstart',{dataTransfer:dt});
  listC.dispatch('dragover',{dataTransfer:dt,shiftKey:false});
  assert.equal(dt.dropEffect,'none');
  assert.match(paneC.el.querySelector('.rv-drop-banner').textContent,/不同主机/);
  listC.dispatch('drop',{dataTransfer:dt,shiftKey:false});
  await new Promise(r=>setTimeout(r,0));
  assert.equal(requests.length,0);
  assert.ok(notices.some(n=>/不同主机/.test(n)));

  paneA.view.destroy();paneB.view.destroy();paneC.view.destroy();
}

console.log('PASS: independent developer plugins and loading order, search, commands, no replay, CodeMirror state, clipboard and cross-pane drag-and-drop');
