const parentPath=path=>path.slice(0,path.lastIndexOf('/'))||'/';
const basename=path=>path.split('/').filter(Boolean).pop()||'/';
const formatSize=size=>size<1024?size+' B':(size/1024).toFixed(1)+' KiB';
const paths={
  back:'m15 5-7 7 7 7',refresh:'M20 10a8 8 0 1 0 .1 5M20 4v6h-6',
  find:'M15 15l6 6M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0Z',
  save:'M4 3h12l4 4v14H4zM8 3v6h7V3M8 21v-8h8v8',
  file:'M6 3h8l4 4v14H6V3Zm8 0v5h4M9 12h6m-6 4h6',
  dir:'M3 7V5h6l2 2h10v12H3V7Z'
};
function icon(name){
  return '<svg aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round"><path d="'+paths[name]+'"/></svg>';
}
function element(tag,cls,text){
  const e=document.createElement(tag);
  if(cls)e.className=cls;
  if(text!==undefined)e.textContent=text;
  return e;
}
function action(parent,ic,title,fn){
  const button=element('button','file-tool');
  button.type='button';button.title=title;button.setAttribute('aria-label',title);
  button.innerHTML=icon(ic);button.onclick=fn;parent.append(button);
  return button;
}
function cleanTarget(value){
  return value?.path&&typeof value.path==='string'&&['dir','file'].includes(value.type)
    ?{path:value.path,type:value.type}:{path:'/',type:'dir'};
}

export function activate(api){
  api.style();
  const panes=new Map();
  const dirty=id=>!!(panes.get(id)?.saving||panes.get(id)?.editor?.dirty);
  function openFile(target){
    api.openPane('files',{title:basename(target.path),params:cleanTarget(target)});
  }
  async function save(id){
    const m=panes.get(id);
    if(!m?.editor||m.saving||m.loading||m.editor.readOnly||!m.editor.dirty)return;
    // Keep the submitted snapshot separate from later edits and from the DOM.
    const doc=m.editor.doc;
    m.saving=true;m.error='';m.conflict=false;m.update?.();
    try{
      if(doc.length>256*1024)throw Error('保存内容超过 256 KiB');
      const text=doc.toString();
      if(new TextEncoder().encode(text).byteLength>256*1024)throw Error('保存内容超过 256 KiB');
      const reply=await api.request('write',{path:m.target.path,version:m.version,text});
      if(panes.get(id)!==m)return;
      m.editor.markSaved(doc);m.version=reply.version;m.size=reply.size;m.saved=true;
    }catch(e){
      if(panes.get(id)!==m)return;
      m.error='保存失败 · '+e.message;m.conflict=e.code==='conflict';
      if(!m.update)api.notify(basename(m.target.path)+' · '+m.error);
    }finally{
      m.saving=false;m.update?.();
    }
  }
  api.on('release',(id,type)=>{
    if(type==='files'){panes.get(id)?.editor?.detach();panes.delete(id);}
  });
  api.provider({prefix:'?',short:'文件',label:'查找工作区文件',placeholder:'? 文件名或路径',icon:'files',
    permission:'files.read',delay:150,pending:'正在查找文件…',empty:'输入文件名或路径片段',
    async query(query){
      const result=await api.request('search',{query:query.trim()});
      const rows=result.entries.map(f=>({
        key:f.path,icon:f.type==='dir'?'files':'library',tag:f.type==='dir'?'目录':'文件',
        title:basename(f.path),description:f.path,action:()=>openFile(f)
      }));
      return {rows,note:result.truncated?'结果已截断，请输入更具体的路径。':''};
    }});
  api.command({id:'files.search',title:'查找工作区文件',icon:'files',permission:'files.read',
    aliases:['搜索文件','search files'],run:()=>api.palette('?')});
  api.command({id:'files.save',title:'保存文件',icon:'edit',permission:'files.write',
    keys:['Ctrl+KeyS','Meta+KeyS'],allowEditing:true,
    when:({id,type})=>type==='files'&&!!panes.get(id)?.editor,run:({id})=>save(id)});

  function mount(el,ctx){
    const {id,signal}=ctx;
    if(!panes.has(id))panes.set(id,{target:cleanTarget(ctx.params)});
    const m=panes.get(id);
    const root=element('div','rv-files'),bar=element('div','rv-files-bar'),body=element('div','rv-file-content');
    root.dataset.inputOwner='files';
    const back=action(bar,'back','返回上一级',()=>load({type:'dir',path:parentPath(m.target.path)}));
    const crumb=element('span','rv-path'),dot=element('span','file-dirty','●');
    dot.title='未保存的更改';dot.setAttribute('aria-label',dot.title);bar.append(crumb,dot);
    action(bar,'find','查找工作区文件',()=>api.palette('?'));
    const refresh=action(bar,'refresh','重新载入',()=>load(m.target));
    const submit=action(bar,'save','保存文件 (Ctrl+S)',()=>save(id));
    const listing=element('div','file-list'),preview=element('div','rv-text-preview');
    const notice=element('div','rv-file-notice'),reason=element('span'),disk=element('button','','查看磁盘版本');
    notice.setAttribute('role','alert');disk.onclick=()=>openFile(m.target);notice.append(reason,disk);
    const foot=element('div','file-status'),status=element('span'),meta=element('span'),cursor=element('span');
    status.setAttribute('role','status');foot.append(status,cursor,meta);
    body.append(listing,preview);root.append(bar,notice,body,foot);el.append(root);
    let detail=false,siblingRequest=0;
    function topic(){
      return (dirty(id)?'● ':'')+(m.target.path==='/'?'FILESYSTEM':basename(m.target.path));
    }
    function update(edited=false){
      if(signal.aborted)return;
      if(edited)m.saved=false;
      crumb.textContent=m.target.path;crumb.title=m.target.path;
      back.disabled=m.loading||m.saving||m.target.path==='/';
      refresh.disabled=m.loading||m.saving;
      submit.hidden=!m.editor||m.editor.readOnly;
      submit.disabled=m.loading||m.saving||!m.editor?.dirty;
      dot.hidden=!m.editor?.dirty;
      notice.hidden=!m.error;reason.textContent=m.error||'';disk.hidden=!m.conflict;
      status.textContent=m.loading?'正在读取…':m.saving?'正在保存…':m.readOnly?'只读 · '+m.readOnly:
        m.editor?.dirty?'尚未保存':m.saved?'已保存':m.editor?'可编辑':'';
      status.title=status.textContent;
      foot.dataset.readonly=String(!!m.readOnly);
      meta.textContent=m.editor?[m.editor.language,formatSize(m.size),m.bom?'UTF-8 BOM':'UTF-8',m.eol].join('   '):'';
      cursor.textContent=m.editor?.position||'';
      foot.hidden=!m.editor&&!m.loading;
      listing.inert=!!(m.loading||m.saving);
      ctx.setTopic(topic());
    }
    m.update=update;
    function drawList(entries){
      const fragment=document.createDocumentFragment();
      for(const entry of entries){
        const isDir=entry.type==='dir',button=element('button','rv-file-entry');
        button.type='button';button.title=entry.path;
        const symbol=element('span',isDir?'rv-folder-icon':'rv-file-icon');
        symbol.innerHTML=icon(entry.type);
        button.append(symbol,element('span','rv-entry-name',entry.name),
          element('small','',isDir?'目录':formatSize(entry.size)));
        if(entry.path===m.target.path)button.setAttribute('aria-current','true');
        else button.onclick=()=>load(cleanTarget(entry));
        fragment.append(button);
      }
      if(!entries.length)fragment.append(element('p','file-empty','此目录为空'));
      listing.replaceChildren(fragment);
      listing.querySelector('[aria-current]')?.scrollIntoView({block:'nearest'});
    }
    async function siblings(){
      if(!m.editor||!detail||m.loading||listing.childElementCount)return;
      const request=++siblingRequest;
      listing.textContent='正在读取…';
      try{
        const {entries}=await ctx.request('files',{path:parentPath(m.target.path)});
        if(!signal.aborted&&request===siblingRequest)drawList(entries);
      }catch(e){
        if(!signal.aborted&&request===siblingRequest)listing.replaceChildren(element('p','file-empty',e.message));
      }
    }
    function display(){
      listing.replaceChildren();preview.replaceChildren();
      body.classList.toggle('with-editor',!!m.editor);
      preview.hidden=!m.editor;
      if(m.editor){
        m.editor.mount(preview,update);
        siblings();
      }else if(m.entries)drawList(m.entries);
      update();
    }
    async function load(target){
      if(m.loading||m.saving)return;
      if(dirty(id)&&!window.confirm('此文件有未保存的更改，仍要丢弃草稿并继续吗？'))return;
      // Preserve the previous buffer until a replacement has loaded successfully.
      m.loading=true;m.editor?.detach();siblingRequest++;update();
      try{
        const file=target.type==='file';
        const [result,engine]=await Promise.all([
          ctx.request(file?'read':'files',{path:target.path}),file?import('./editor.js'):null
        ]);
        if(signal.aborted)return;
        const readOnly=file&&(result.readOnly||(!ctx.can('files.write')||!result.version?'没有写入权限':''));
        const editor=file?engine.createEditor(result.path,result.text,!!readOnly):null;
        Object.assign(m,{target:{path:result.path,type:target.type},editor,readOnly,
          entries:result.entries,version:result.version,size:result.size,bom:result.bom,eol:result.eol,
          saved:false,error:'',conflict:false});
        ctx.setParams(m.target);
      }catch(e){
        if(!signal.aborted){m.error='读取失败 · '+e.message;m.conflict=false;}
      }finally{
        if(!signal.aborted){m.loading=false;display();}
      }
    }
    m.loading=false;
    if(m.editor)display();else load(m.target);
    return {
      topic,
      detail(level){detail=level==='detail';siblings();},
      destroy(){
        siblingRequest++;m.editor?.detach();m.update=null;m.entries=null;
        root.remove();
      }
    };
  }

  api.pane({type:'files',title:'文件浏览',description:'浏览目录、预览和编辑 UTF-8 文件',
    icon:'files',topic:'FILESYSTEM',aliases:['编辑器','CodeMirror'],permission:'files.read',
    detailWidth:600,detailHeight:250,dirty,mount});
  if(api.can('files.read')&&!api.hasPane('terminal')){
    api.preset('developer',api.can('terminal.run')?'终端与文件':'文件浏览',api.can('terminal.run')?'terminal':'files',()=>
      api.hasPane('terminal')?api.split('x',.59,api.leaf('terminal'),api.leaf('files')):api.leaf('files'),20);
  }
}
