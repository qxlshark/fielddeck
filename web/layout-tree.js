import {icon} from './icons.js';
import {leaves,isContainer,typeInfo} from './model.js';

const css=document.createElement('link');
css.rel='stylesheet';css.href=new URL('./layout-tree.css',import.meta.url).href;document.head.append(css);

export function groupTitle(node,root){
  return node===root?'根窗口':node.axis==='x'?'左右窗口组':'上下窗口组';
}

function action(label,symbol,callback){
  const b=document.createElement('button');b.type='button';b.title=label;b.setAttribute('aria-label',label);
  b.innerHTML=icon(symbol,16);b.onclick=callback;return b;
}

export function groupBar(node,root,focus,toggle){
  const el=document.createElement('section');el.className='group-bar';el.dataset.group=node.id;el.tabIndex=-1;
  const name=groupTitle(node,root);
  el.setAttribute('aria-label',name+'（已折叠）');
  el.onfocusin=el.onpointerdown=()=>focus(node.id);
  el.ondblclick=e=>{if(!e.target.closest('button'))toggle(node.id);};
  const heading=document.createElement('strong');heading.textContent=name;
  const detail=document.createElement('small');detail.textContent=leaves(node).length+' 窗口';
  const glyph=document.createElement('span');glyph.innerHTML=icon(node.axis==='x'?'splitX':'splitY',16);
  el.append(glyph,heading,detail,action('展开'+name,'plus',()=>toggle(node.id)));return el;
}

export function showTree(container,root,{fold,divide,floats=[],focusFloat,togglePin,closeFloat,renameContainer,ungroupContainer}){
  const parts=[];

  function nodeLabel(node,treeRoot){
    if(node.axis)return groupTitle(node,treeRoot);
    if(isContainer(node))return node.title||'容器';
    return typeInfo(node.type)[0];
  }

  function renderNode(node,position,depth,{treeRoot=null,isTopFloat=false}={}){
    const li=document.createElement('li');
    const row=document.createElement('div');row.className='layout-tree-row';row.dataset.node=node.id;
    // Limit indentation so deeply nested layouts remain usable on a small screen.
    row.style.setProperty('--level',Math.min(depth,5));
    const containerNode=isContainer(node);
    const label=nodeLabel(node,treeRoot);
    const glyph=document.createElement('span');glyph.className='layout-symbol';
    glyph.innerHTML=icon(node.axis?(node.axis==='x'?'splitX':'splitY'):(containerNode?'container':typeInfo(node.type)[1]),16);
    const title=document.createElement('span');title.className='layout-title';
    const caption=document.createElement('strong');caption.textContent=position?position+' · '+label:label;
    if(!node.axis&&!isTopFloat&&node===treeRoot)caption.textContent='根窗口 · '+label;
    title.append(caption);
    const meta=document.createElement('small');
    const count=node.axis||containerNode?leaves(node).length:0;
    meta.textContent=[
      node.axis?count+' 个窗口':'',
      containerNode?(count?count+' 个窗口':'空容器'):'',
      isTopFloat&&node.pinned?'已固定':'',
      node.folded?'已折叠':'',
    ].filter(Boolean).join(' · ');
    if(meta.textContent)title.append(meta);
    const controls=document.createElement('span');controls.className='layout-node-actions';
    const items=[];
    if(isTopFloat){
      if(focusFloat)items.push(['focus','聚焦窗口','gps',()=>focusFloat(node.id)]);
      if(togglePin)items.push(['pin',node.pinned?'取消固定置顶':'固定置顶','pin',()=>togglePin(node.id)]);
      if(containerNode&&renameContainer)items.push(['rename','重命名容器','edit',()=>renameContainer(node.id)]);
      if(containerNode&&node.child&&ungroupContainer)items.push(['ungroup','解散容器','ungroup',()=>ungroupContainer(node.id)]);
      items.push(['fold',node.folded?'展开':'折叠',node.folded?'plus':'minus',()=>fold(node.id)]);
      if(closeFloat)items.push(['close',containerNode?'关闭容器':'关闭窗口','close',()=>closeFloat(node.id)]);
    }else{
      items.push(['right','向右拆分','splitX',()=>divide('x',node.id)]);
      items.push(['down','向下拆分','splitY',()=>divide('y',node.id)]);
      if(containerNode&&renameContainer)items.push(['rename','重命名容器','edit',()=>renameContainer(node.id)]);
      if(containerNode&&node.child&&ungroupContainer)items.push(['ungroup','解散容器','ungroup',()=>ungroupContainer(node.id)]);
      items.push(['fold',node.folded?'展开':'折叠',node.folded?'plus':'minus',()=>fold(node.id)]);
      if(!node.axis&&closeFloat)items.push(['close',containerNode?'关闭容器':'关闭窗口','close',()=>closeFloat(node.id)]);
    }
    for(const [name,text,symbol,fn] of items){
      const b=action(text+' · '+caption.textContent,symbol,fn);b.dataset.action=name;
      if(name==='fold')b.setAttribute('aria-expanded',String(!node.folded));
      if(name==='pin'){b.setAttribute('aria-pressed',String(!!node.pinned));b.classList.toggle('active',!!node.pinned);}
      controls.append(b);
    }
    row.append(glyph,title,controls);li.append(row);
    if(node.axis&&!node.folded){
      const children=document.createElement('ul');
      children.append(
        renderNode(node.a,node.axis==='x'?'左侧':'上方',depth+1,{treeRoot}),
        renderNode(node.b,node.axis==='x'?'右侧':'下方',depth+1,{treeRoot}),
      );
      li.append(children);
    }else if(containerNode&&!node.folded&&node.child){
      const children=document.createElement('ul');
      children.append(renderNode(node.child,'内部',depth+1,{treeRoot:null}));
      li.append(children);
    }
    return li;
  }

  if(root){
    const list=document.createElement('ul');list.className='layout-tree-list';
    list.append(renderNode(root,'',0,{treeRoot:root}));
    parts.push(list);
  }else if(floats.length){
    const note=document.createElement('p');note.className='layout-tree-empty';
    note.textContent='画布暂无已停靠窗口';
    parts.push(note);
  }else{
    const note=document.createElement('p');note.className='layout-tree-empty';
    note.textContent='当前画布为空';
    parts.push(note);
  }
  if(floats.length){
    const section=document.createElement('section');section.className='layout-tree-section';
    const heading=document.createElement('h3');heading.className='layout-tree-heading';
    heading.textContent='浮动窗口（'+floats.length+'）';
    const list=document.createElement('ul');list.className='layout-tree-list';
    for(const f of floats){
      list.append(renderNode(f,'',0,{isTopFloat:true}));
    }
    section.append(heading,list);
    parts.push(section);
  }
  container.replaceChildren(...parts);
}
