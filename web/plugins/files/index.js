const parentPath=path=>path.slice(0,path.lastIndexOf('/'))||'/';
const basename=path=>path.split('/').filter(Boolean).pop()||'/';
const joinPath=(dir,name)=>(dir==='/'?'':dir.replace(/\/+$/,''))+'/'+name;
const formatSize=size=>size<1024?size+' B':size<1024*1024?(size/1024).toFixed(1)+' KiB':(size/(1024*1024)).toFixed(2)+' MiB';
const paths={
  back:'m15 5-7 7 7 7',refresh:'M20 10a8 8 0 1 0 .1 5M20 4v6h-6',
  find:'M15 15l6 6M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0Z',
  save:'M4 3h12l4 4v14H4zM8 3v6h7V3M8 21v-8h8v8',
  file:'M6 3h8l4 4v14H6V3Zm8 0v5h4M9 12h6m-6 4h6',
  dir:'M3 7V5h6l2 2h10v12H3V7Z',
  newFile:'M6 3h8l4 4v14H6V3Zm8 0v5h4M12 11v6m-3-3h6',
  newFolder:'M3 7V5h6l2 2h10v12H3V7Zm9 4v6m-3-3h6',
  upload:'M12 16V4m0 0-4 4m4-4 4 4M4 17v3h16v-3',
  download:'M12 4v12m0 0-4-4m4 4 4-4M4 17v3h16v-3',
  rename:'M4 20h4l10-10-4-4L4 16v4Zm9-13 4 4',
  trash:'M4 7h16M10 11v6m4-6v6M6 7l1 13h10l1-13M9 7V4h6v3'
};
function icon(name,size=16){
  return '<svg aria-hidden="true" width="'+size+'" height="'+size+'" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round"><path d="'+paths[name]+'"/></svg>';
}
function element(tag,cls,text){
  const e=document.createElement(tag);
  if(cls)e.className=cls;
  if(text!==undefined)e.textContent=text;
  return e;
}
function action(parent,ic,title,fn,extraClass=''){
  const button=element('button','file-tool'+(extraClass?' '+extraClass:''));
  button.type='button';button.title=title;button.setAttribute('aria-label',title);
  button.innerHTML=icon(ic);button.onclick=fn;parent.append(button);
  return button;
}
function cleanTarget(value){
  return value?.path&&typeof value.path==='string'&&['dir','file'].includes(value.type)
    ?{path:value.path,type:value.type}:{path:'/',type:'dir'};
}
function validLeafName(raw){
  if(typeof raw!=='string')return '';
  const name=raw.trim();
  if(!name||name==='.'||name==='..'||name.includes('/')||name.includes('\\')||name.includes('\0'))return '';
  return name;
}
const IMAGE_EXTS=new Set(['.png','.jpg','.jpeg','.gif','.webp']);
function isRasterImage(filePath){
  const name=basename(filePath).toLowerCase();
  const dot=name.lastIndexOf('.');
  return dot>0&&IMAGE_EXTS.has(name.slice(dot));
}
function isBinaryOrLargeError(err){
  const code=err?.code;
  if(code==='binary'||code==='encoding'||code==='size')return true;
  const msg=String(err?.message||'');
  return /二进制|UTF-8|解码|过大|超过/.test(msg);
}
function downloadUrl(hostId,filePath,{inline=false}={}){
  const q=new URLSearchParams({hostId:hostId||'local',path:filePath});
  if(inline)q.set('inline','1');
  return '/api/files/download?'+q.toString();
}
async function uploadBinary(hostId,dirPath,filename,body,{overwrite=true}={}){
  const q=new URLSearchParams({hostId:hostId||'local',path:dirPath||'/',name:filename});
  if(!overwrite)q.set('overwrite','0');
  const res=await fetch('/api/files/upload?'+q.toString(),{
    method:'POST',
    credentials:'same-origin',
    headers:{'Content-Type':'application/octet-stream','X-Fielddeck':'1'},
    body
  });
  let data=null;
  try{data=await res.json();}catch{}
  if(!res.ok)throw Error(data?.error||('上传失败 ('+res.status+')'));
  return data;
}

export function activate(api){
  api.style();
  const panes=new Map();
  const dirty=id=>!!(panes.get(id)?.saving||panes.get(id)?.editor?.dirty);
  function requestFor(hostId,op,fields={}){
    if(!hostId||hostId==='local')return api.request(op,fields);
    const h=api.host?.(hostId);
    const payload={hostId,...fields};
    if(h?.generation!=null)payload.hostGeneration=h.generation;
    return api.request(op,payload);
  }
  function openFile(target,hostId){
    const opts={title:basename(target.path),params:cleanTarget(target)};
    if(hostId&&hostId!=='local')opts.hostId=hostId;
    api.openPane('files',opts);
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
      const reqFn=m.request||((op,fields)=>requestFor(m.hostId,op,fields));
      const reply=await reqFn('write',{path:m.target.path,version:m.version,text});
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
      const hostId=api.activeHost?.()||'local';
      const result=await requestFor(hostId,'search',{query:query.trim()});
      const rows=result.entries.map(f=>({
        key:f.path,icon:f.type==='dir'?'files':'library',tag:f.type==='dir'?'目录':'文件',
        title:basename(f.path),description:f.path,action:()=>openFile(f,hostId)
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
    const hostId=ctx.hostId||'local';
    const canWrite=ctx.can('files.write');
    const canRead=ctx.can('files.read');
    if(!panes.has(id))panes.set(id,{target:cleanTarget(ctx.params),hostId});
    const m=panes.get(id);
    m.hostId=hostId;
    m.request=ctx.request;
    const root=element('div','rv-files'),bar=element('div','rv-files-bar'),body=element('div','rv-file-content');
    root.dataset.inputOwner='files';
    const back=action(bar,'back','返回上一级',()=>load({type:'dir',path:parentPath(m.target.path)}));
    const crumb=element('span','rv-path'),dot=element('span','file-dirty','●');
    dot.title='未保存的更改';dot.setAttribute('aria-label',dot.title);bar.append(crumb,dot);
    action(bar,'find','查找工作区文件',()=>api.palette('?'));
    const newFileBtn=canWrite?action(bar,'newFile','新建文件',createFile):null;
    const newFolderBtn=canWrite?action(bar,'newFolder','新建文件夹',createFolder):null;
    const uploadBtn=canWrite?action(bar,'upload','上传文件',()=>fileInput.click()):null;
    const fileInput=document.createElement('input');
    fileInput.type='file';fileInput.multiple=true;fileInput.hidden=true;
    fileInput.onchange=()=>{
      if(fileInput.files?.length)uploadFiles(fileInput.files);
      fileInput.value='';
    };
    bar.append(fileInput);
    const refresh=action(bar,'refresh','重新载入',()=>load(m.target));
    const submit=action(bar,'save','保存文件 (Ctrl+S)',()=>save(id),'file-tool-save');
    const listing=element('div','file-list'),preview=element('div','rv-text-preview');
    const notice=element('div','rv-file-notice'),reason=element('span'),disk=element('button','','查看磁盘版本');
    notice.setAttribute('role','alert');disk.onclick=()=>openFile(m.target,hostId);notice.append(reason,disk);
    const foot=element('div','file-status'),status=element('span'),meta=element('span'),cursor=element('span');
    status.setAttribute('role','status');foot.append(status,cursor,meta);
    body.append(listing,preview);root.append(bar,notice,body,foot);el.append(root);
    let detail=false,siblingRequest=0;
    const currentDir=()=>m.target.type==='dir'?m.target.path:parentPath(m.target.path);
    function topic(){
      return (dirty(id)?'● ':'')+(m.target.path==='/'?'FILESYSTEM':basename(m.target.path));
    }
    function update(edited=false){
      if(signal.aborted)return;
      if(edited)m.saved=false;
      const busy=!!(m.loading||m.saving||m.uploading);
      crumb.textContent=m.target.path;crumb.title=m.target.path;
      back.disabled=busy||m.target.path==='/';
      refresh.disabled=busy;
      if(newFileBtn)newFileBtn.disabled=busy;
      if(newFolderBtn)newFolderBtn.disabled=busy;
      if(uploadBtn)uploadBtn.disabled=busy;
      submit.hidden=!m.editor||m.editor.readOnly;
      submit.disabled=busy||!m.editor?.dirty;
      dot.hidden=!m.editor?.dirty;
      notice.hidden=!m.error;reason.textContent=m.error||'';disk.hidden=!m.conflict;
      status.textContent=m.uploading?m.uploading:m.loading?'正在读取…':m.saving?'正在保存…':m.readOnly?'只读 · '+m.readOnly:
        m.editor?.dirty?'尚未保存':m.saved?'已保存':m.editor?'可编辑':
        m.preview?(m.preview.kind==='image'?'图片预览':'二进制 / 大文件预览'):'';
      status.title=status.textContent;
      foot.dataset.readonly=String(!!m.readOnly);
      meta.textContent=m.editor
        ?[m.editor.language,formatSize(m.size),m.bom?'UTF-8 BOM':'UTF-8',m.eol].join('   ')
        :m.preview
          ?[m.preview.kind==='image'?'IMAGE':'BINARY',m.preview.size!=null?formatSize(m.preview.size):'',m.preview.dims||''].filter(Boolean).join('   ')
          :'';
      cursor.textContent=m.editor?.position||'';
      foot.hidden=!m.editor&&!m.preview&&!m.loading&&!m.uploading;
      listing.inert=busy;
      ctx.setTopic(topic());
    }
    m.update=update;
    function triggerDownload(entry){
      const a=document.createElement('a');
      a.href=downloadUrl(hostId,entry.path);
      a.download=entry.name;
      a.rel='noopener';
      document.body.append(a);
      a.click();
      a.remove();
    }
    async function reloadCurrentDir(){
      if(m.editor||m.preview){
        listing.replaceChildren();
        siblings();
      }else{
        await load({type:'dir',path:currentDir()});
      }
    }
    async function createFile(){
      if(m.loading||m.saving||m.uploading)return;
      const raw=window.prompt('新建文件名（UTF-8 文本）','');
      if(raw===null)return;
      const name=validLeafName(raw);
      if(!name){m.error='文件名无效，不能包含路径分隔符';update();return;}
      const dir=currentDir();
      m.uploading='正在创建 '+name+'…';m.error='';m.conflict=false;update();
      try{
        const res=await uploadBinary(hostId,dir,name,new Uint8Array(0),{overwrite:false});
        if(signal.aborted)return;
        m.uploading='';
        await load({type:'file',path:res.path||joinPath(dir,name)});
      }catch(e){
        if(!signal.aborted){m.uploading='';m.error='新建文件失败 · '+e.message;update();}
      }
    }
    async function createFolder(){
      if(m.loading||m.saving||m.uploading)return;
      const raw=window.prompt('新建文件夹名称','');
      if(raw===null)return;
      const name=validLeafName(raw);
      if(!name){m.error='文件夹名称无效，不能包含路径分隔符';update();return;}
      const targetPath=joinPath(currentDir(),name);
      m.uploading='正在创建目录…';m.error='';m.conflict=false;update();
      try{
        await ctx.request('files.mkdir',{path:targetPath});
        if(signal.aborted)return;
        m.uploading='';
        await reloadCurrentDir();
      }catch(e){
        if(!signal.aborted){m.uploading='';m.error='新建文件夹失败 · '+e.message;update();}
      }
    }
    async function uploadFiles(fileList){
      if(!canWrite||m.loading||m.saving||m.uploading)return;
      const files=[...fileList];
      if(!files.length)return;
      const dir=currentDir();
      m.error='';m.conflict=false;
      let done=0;
      try{
        for(const file of files){
          if(signal.aborted)return;
          const name=validLeafName(file.name);
          if(!name)throw Error('无效文件名: '+file.name);
          m.uploading='正在上传 ('+(done+1)+'/'+files.length+') '+name+'…';
          update();
          await uploadBinary(hostId,dir,name,file,{overwrite:true});
          done++;
        }
        if(signal.aborted)return;
        m.uploading='';
        api.notify('已上传 '+done+' 个文件');
        await reloadCurrentDir();
      }catch(e){
        if(!signal.aborted){m.uploading='';m.error='上传失败 · '+e.message;update();}
      }
    }
    async function renameEntry(entry){
      if(!canWrite||m.loading||m.saving||m.uploading)return;
      const raw=window.prompt('重命名「'+entry.name+'」为：',entry.name);
      if(raw===null)return;
      const next=validLeafName(raw);
      if(!next){m.error='新名称无效，不能包含路径分隔符';update();return;}
      if(next===entry.name)return;
      const newPath=joinPath(parentPath(entry.path),next);
      m.uploading='正在重命名…';m.error='';m.conflict=false;update();
      try{
        await ctx.request('files.rename',{path:entry.path,newPath});
        if(signal.aborted)return;
        m.uploading='';
        if(m.target.path===entry.path){
          m.target={...m.target,path:newPath};
          if(m.preview)m.preview={...m.preview,path:newPath,name:next};
          ctx.setParams(m.target);
        }
        await reloadCurrentDir();
        if(m.preview&&m.target.path===newPath)display();
      }catch(e){
        if(!signal.aborted){m.uploading='';m.error='重命名失败 · '+e.message;update();}
      }
    }
    async function deleteEntry(entry){
      if(!canWrite||m.loading||m.saving||m.uploading)return;
      const label=entry.type==='dir'?'空目录':'文件';
      if(!window.confirm('确认删除'+label+'「'+entry.name+'」？此操作不可撤销。'))return;
      m.uploading='正在删除…';m.error='';m.conflict=false;update();
      try{
        await ctx.request('files.delete',{path:entry.path});
        if(signal.aborted)return;
        m.uploading='';
        if(m.target.path===entry.path){
          await load({type:'dir',path:parentPath(entry.path)});
        }else{
          await reloadCurrentDir();
        }
      }catch(e){
        if(!signal.aborted){m.uploading='';m.error='删除失败 · '+e.message;update();}
      }
    }
    if(canWrite){
      let dragDepth=0;
      listing.addEventListener('dragenter',e=>{
        if(!e.dataTransfer?.types?.includes('Files'))return;
        e.preventDefault();dragDepth++;listing.classList.add('drop-active');
      });
      listing.addEventListener('dragover',e=>{
        if(!e.dataTransfer?.types?.includes('Files'))return;
        e.preventDefault();e.dataTransfer.dropEffect='copy';
      });
      listing.addEventListener('dragleave',()=>{
        dragDepth=Math.max(0,dragDepth-1);
        if(!dragDepth)listing.classList.remove('drop-active');
      });
      listing.addEventListener('drop',e=>{
        e.preventDefault();dragDepth=0;listing.classList.remove('drop-active');
        if(e.dataTransfer?.files?.length)uploadFiles(e.dataTransfer.files);
      });
    }
    function drawList(entries){
      const fragment=document.createDocumentFragment();
      for(const entry of entries){
        const isDir=entry.type==='dir';
        const row=element('div','rv-file-row');
        const button=element('button','rv-file-entry');
        button.type='button';button.title=entry.path;
        const symbol=element('span',isDir?'rv-folder-icon':'rv-file-icon');
        symbol.innerHTML=icon(entry.type);
        button.append(symbol,element('span','rv-entry-name',entry.name),
          element('small','',isDir?'目录':formatSize(entry.size)));
        if(entry.path===m.target.path)button.setAttribute('aria-current','true');
        else button.onclick=()=>load(cleanTarget(entry),isDir?null:entry.size);
        row.append(button);
        if((!isDir&&canRead)||canWrite){
          const ops=element('div','rv-entry-actions');
          const addOp=(ic,label,fn,cls='')=>{
            const b=element('button','rv-entry-op'+(cls?' '+cls:''));
            b.type='button';b.title=label;b.setAttribute('aria-label',label+' '+entry.name);
            b.innerHTML=icon(ic,14);
            b.onclick=e=>{e.stopPropagation();fn();};
            ops.append(b);
          };
          if(!isDir&&canRead)addOp('download','下载',()=>triggerDownload(entry));
          if(canWrite)addOp('rename','重命名',()=>renameEntry(entry));
          if(canWrite)addOp('trash','删除',()=>deleteEntry(entry),'danger');
          row.append(ops);
        }
        fragment.append(row);
      }
      if(!entries.length)fragment.append(element('p','file-empty',canWrite?'此目录为空（可拖拽文件到此处上传）':'此目录为空'));
      listing.replaceChildren(fragment);
      listing.querySelector('[aria-current]')?.scrollIntoView({block:'nearest'});
    }
    async function siblings(){
      if(!(m.editor||m.preview)||!detail||m.loading||listing.childElementCount)return;
      const request=++siblingRequest;
      listing.textContent='正在读取…';
      try{
        const {entries}=await ctx.request('files',{path:parentPath(m.target.path)});
        if(!signal.aborted&&request===siblingRequest)drawList(entries);
      }catch(e){
        if(!signal.aborted&&request===siblingRequest)listing.replaceChildren(element('p','file-empty',e.message));
      }
    }
    function renderPreview(info){
      if(info.kind==='image'){
        const wrap=element('div','rv-media-preview');
        const head=element('div','rv-media-head');
        const metaBox=element('div','rv-media-meta');
        const nameEl=element('strong','',info.name);
        nameEl.title=info.path;
        const subParts=[];
        if(info.size!=null)subParts.push(formatSize(info.size));
        if(info.dims)subParts.push(info.dims);
        const subEl=element('small','',subParts.join(' · ')||info.path);
        metaBox.append(nameEl,subEl);
        const dl=element('button','rv-preview-btn');
        dl.type='button';
        dl.innerHTML=icon('download',14)+'<span>下载文件</span>';
        dl.onclick=()=>triggerDownload({path:info.path,name:info.name});
        head.append(metaBox,dl);

        const stage=element('div','rv-image-stage');
        const img=document.createElement('img');
        img.src=downloadUrl(hostId,info.path,{inline:true});
        img.alt=info.name;
        img.onload=()=>{
          if(signal.aborted||m.preview!==info)return;
          info.dims=img.naturalWidth+' × '+img.naturalHeight;
          const parts=[];
          if(info.size!=null)parts.push(formatSize(info.size));
          parts.push(info.dims);
          subEl.textContent=parts.join(' · ');
          update();
        };
        img.onerror=()=>{
          if(signal.aborted||m.preview!==info)return;
          const fallback=element('div','rv-binary-card');
          fallback.append(
            element('span','rv-binary-icon'),
            element('strong','',info.name),
            element('code','',info.path),
            element('p','','图片无法在线预览（文件可能已损坏或受限），请尝试下载查看。')
          );
          fallback.querySelector('.rv-binary-icon').innerHTML=icon('file',28);
          const btn=element('button','rv-preview-btn');
          btn.type='button';
          btn.innerHTML=icon('download',14)+'<span>下载到本地</span>';
          btn.onclick=()=>triggerDownload({path:info.path,name:info.name});
          fallback.append(btn);
          stage.replaceChildren(fallback);
        };
        stage.append(img);
        wrap.append(head,stage);
        preview.replaceChildren(wrap);
        return;
      }
      const wrap=element('div','rv-binary-stage');
      const card=element('div','rv-binary-card');
      const iconEl=element('span','rv-binary-icon');
      iconEl.innerHTML=icon('file',30);
      const titleEl=element('strong','',info.name);
      const pathEl=element('code','',info.path);
      const infoRow=element('div','rv-binary-meta');
      if(info.size!=null)infoRow.append(element('span','',formatSize(info.size)));
      const reasonEl=element('p','',info.reason||'二进制文件或超过文本编辑限制，无法在文本编辑器中打开。');
      const dl=element('button','rv-preview-btn');
      dl.type='button';
      dl.innerHTML=icon('download',15)+'<span>下载到本地</span>';
      dl.onclick=()=>triggerDownload({path:info.path,name:info.name});
      card.append(iconEl,titleEl,pathEl);
      if(infoRow.childElementCount)card.append(infoRow);
      card.append(reasonEl,dl);
      wrap.append(card);
      preview.replaceChildren(wrap);
    }
    function display(){
      listing.replaceChildren();preview.replaceChildren();
      const hasView=!!(m.editor||m.preview);
      body.classList.toggle('with-editor',hasView);
      preview.hidden=!hasView;
      if(m.editor){
        m.editor.mount(preview,update);
        siblings();
      }else if(m.preview){
        renderPreview(m.preview);
        siblings();
      }else if(m.entries)drawList(m.entries);
      update();
    }
    async function load(target,knownSize=null){
      if(m.loading||m.saving)return;
      if(dirty(id)&&!window.confirm('此文件有未保存的更改，仍要丢弃草稿并继续吗？'))return;
      const resolvedSize=knownSize??m.entries?.find(item=>item.path===target.path&&item.type==='file')?.size??null;
      // Preserve the previous buffer until a replacement has loaded successfully.
      m.loading=true;m.editor?.detach();siblingRequest++;update();
      try{
        const file=target.type==='file';
        if(file&&isRasterImage(target.path)){
          Object.assign(m,{target:{path:target.path,type:'file'},editor:null,readOnly:'',
            preview:{kind:'image',path:target.path,name:basename(target.path),size:resolvedSize,dims:''},
            entries:null,version:null,size:resolvedSize,bom:false,eol:'',
            saved:false,error:'',conflict:false});
          ctx.setParams(m.target);
          return;
        }
        const [result,engine]=await Promise.all([
          ctx.request(file?'read':'files',{path:target.path}),file?import('./editor.js'):null
        ]);
        if(signal.aborted)return;
        const readOnly=file&&(result.readOnly||(!ctx.can('files.write')||!result.version?'没有写入权限':''));
        const editor=file?engine.createEditor(result.path,result.text,!!readOnly):null;
        Object.assign(m,{target:{path:result.path,type:target.type},editor,preview:null,readOnly,
          entries:result.entries,version:result.version,size:result.size,bom:result.bom,eol:result.eol,
          saved:false,error:'',conflict:false});
        ctx.setParams(m.target);
      }catch(e){
        if(!signal.aborted){
          if(target.type==='file'&&isBinaryOrLargeError(e)){
            Object.assign(m,{target:{path:target.path,type:'file'},editor:null,readOnly:'',
              preview:{kind:'binary',path:target.path,name:basename(target.path),size:resolvedSize,
                reason:e.message||'二进制文件或超过文本编辑限制'},
              entries:null,version:null,size:resolvedSize,bom:false,eol:'',
              saved:false,error:'',conflict:false});
            ctx.setParams(m.target);
          }else{
            m.error='读取失败 · '+e.message;m.conflict=false;
          }
        }
      }finally{
        if(!signal.aborted){m.loading=false;display();}
      }
    }
    m.loading=false;
    if(m.editor||m.preview)display();else load(m.target);
    return {
      topic,
      detail(level){detail=level==='detail';siblings();},
      destroy(){
        siblingRequest++;m.editor?.detach();m.update=null;m.request=null;m.entries=null;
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
