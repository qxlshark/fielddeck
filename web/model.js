export const types=Object.assign(Object.create(null),{
  empty:['空窗口','empty','','选择此窗口的内容'],
  container:['容器','container','','可打包一组窗口的通用容器（支持嵌套与成组拖放/浮动）'],
});
export const presets=Object.create(null);
export const typeInfo=type=>types[type]||['窗口不可用','empty',type,'插件未启用或权限不足'];
export const HOST_ID=/^[a-z][a-z0-9_-]{0,31}$/;
export const MAX_DEPTH=20;
export const MAX_PANES=24;
export function validHostId(id) {return typeof id==='string'&&HOST_ID.test(id);}
export function isContainer(n) {return !!(n&&!n.axis&&n.type==='container');}
export function validContainerTitle(title) {
  return typeof title==='string'&&!/[\x00-\x1f\x7f]/.test(title)&&title.trim().length<=64;
}
export function leaf(type='empty',hostId) {
  const n={id:'p'+crypto.randomUUID().slice(0,12),type,folded:false};
  if(hostId!==undefined&&hostId!=='local'){
    if(!validHostId(hostId))throw Error('无效的主机标识 '+hostId);
    n.hostId=hostId;
  }
  return n;
}
export function container(child=null,title) {
  const n={id:'p'+crypto.randomUUID().slice(0,12),type:'container',child:child??null,folded:false};
  if(title!==undefined&&title!==null){
    if(!validContainerTitle(title))throw Error('无效的容器标题');
    const clean=title.trim();
    if(clean)n.title=clean;
  }
  return n;
}
export function split(axis,ratio,a,b) {return {id:'g'+crypto.randomUUID().slice(0,12),axis,ratio,a,b,folded:false};}
export function leaves(n) {
  if(!n)return [];
  if(n.axis)return [...leaves(n.a),...leaves(n.b)];
  if(isContainer(n))return leaves(n.child);
  return [n];
}
export function allPanes(n) {
  if(!n)return [];
  if(n.axis)return [...allPanes(n.a),...allPanes(n.b)];
  if(isContainer(n))return [n,...allPanes(n.child)];
  return [n];
}
// Focus targets are leaf title bars, container title bars (+ visible descendants), and collapsed group title bars.
export function visibleNodes(n) {
  if(!n)return [];
  if(n.axis)return n.folded?[n]:[...visibleNodes(n.a),...visibleNodes(n.b)];
  if(isContainer(n))return n.folded?[n]:[n,...visibleNodes(n.child)];
  return [n];
}
export function findInNode(n,id,includeFolded=true) {
  if(!n||!id)return null;
  if(n.id===id)return n;
  if(n.axis&&(includeFolded||!n.folded))return findInNode(n.a,id,includeFolded)||findInNode(n.b,id,includeFolded);
  if(isContainer(n)&&(includeFolded||!n.folded))return findInNode(n.child,id,includeFolded);
  return null;
}
export function reachable(n,id) {return findInNode(n,id,false);}
export function containsNode(ancestor,targetId) {return !!findInNode(ancestor,targetId,true);}
function searchWithParent(n,id,includeFolded,parentContainer) {
  if(!n||!id)return null;
  if(n.id===id)return {node:n,parentContainer};
  if(n.axis&&(includeFolded||!n.folded)){
    return searchWithParent(n.a,id,includeFolded,parentContainer)
      ||searchWithParent(n.b,id,includeFolded,parentContainer);
  }
  if(isContainer(n)&&(includeFolded||!n.folded)){
    return searchWithParent(n.child,id,includeFolded,n);
  }
  return null;
}
export function findInCanvas(tree,floats,id,includeFolded=true) {
  if(!id)return null;
  if(Array.isArray(floats)){
    for(const f of floats){
      const hit=searchWithParent(f,id,includeFolded,null);
      if(hit)return {...hit,scope:'float',floatRoot:f};
    }
  }
  const hit=searchWithParent(tree,id,includeFolded,null);
  if(hit)return {...hit,scope:'canvas',floatRoot:null};
  return null;
}
export function nodeDepth(n) {
  if(!n)return 0;
  if(n.axis)return 1+Math.max(nodeDepth(n.a),nodeDepth(n.b));
  if(isContainer(n))return n.child?1+nodeDepth(n.child):0;
  return 0;
}
export function updateNode(n,id,fn) {
  if(!n)return null;
  if(n.id===id)return fn(n);
  if(n.axis){
    const a=updateNode(n.a,id,fn), b=updateNode(n.b,id,fn);
    return a && b ? (a===n.a&&b===n.b?n:{...n,a,b}) : a || b;
  }
  if(isContainer(n)){
    if(!n.child)return n;
    const child=updateNode(n.child,id,fn);
    if(child===n.child)return n;
    return {...n,child:child??null};
  }
  return n;
}
export const update=updateNode;
export function updateCanvas(tree,floats,id,fn) {
  const nextTree=updateNode(tree,id,fn);
  const nextFloats=[];
  for(const f of Array.isArray(floats)?floats:[]){
    const updated=updateNode(f,id,fn);
    if(updated)nextFloats.push(updated);
  }
  return {tree:nextTree,floats:nextFloats};
}
export function valid(n,depth=0,ids=new Set()) {
  if (!n || typeof n!=='object' || depth>23 || ids.size>60 || (n.folded!==undefined&&typeof n.folded!=='boolean')) return false;
  if (n.axis) {
    if(n.id!==undefined){if(typeof n.id!=='string'||!/^g[\w-]{1,32}$/.test(n.id)||ids.has(n.id))return false;ids.add(n.id);}
    return ['x','y'].includes(n.axis) && n.ratio>=.06 && n.ratio<=.94 && valid(n.a,depth+1,ids) && valid(n.b,depth+1,ids);
  }
  if (typeof n.type!=='string'||!/^[a-zA-Z][\w.-]{0,63}$/.test(n.type)||typeof n.id!=='string'||!/^p[\w-]{1,32}$/.test(n.id)||ids.has(n.id)) return false;
  ids.add(n.id);
  if (n.type==='container') {
    if (n.hostId!==undefined) return false;
    if (n.title!==undefined&&!validContainerTitle(n.title)) return false;
    if (n.child!==undefined&&n.child!==null&&!valid(n.child,depth+1,ids)) return false;
    return true;
  }
  if (n.hostId!==undefined&&!validHostId(n.hostId)) return false;
  return true;
}
export function validFloat(f,ids=new Set()) {
  if (!f || typeof f!=='object') return false;
  if (typeof f.type!=='string'||!/^[a-zA-Z][\w.-]{0,63}$/.test(f.type)||typeof f.id!=='string'||!/^p[\w-]{1,32}$/.test(f.id)||ids.has(f.id)) return false;
  if (![f.x,f.y,f.w,f.h].every(v=>typeof v==='number'&&Number.isFinite(v))) return false;
  if (f.w<120||f.h<80) return false;
  if (f.pinned!==undefined&&typeof f.pinned!=='boolean') return false;
  if (f.folded!==undefined&&typeof f.folded!=='boolean') return false;
  if (f.z!==undefined&&(typeof f.z!=='number'||!Number.isFinite(f.z))) return false;
  ids.add(f.id);
  if (f.type==='container') {
    if (f.hostId!==undefined) return false;
    if (f.title!==undefined&&!validContainerTitle(f.title)) return false;
    if (f.child!==undefined&&f.child!==null&&!valid(f.child,1,ids)) return false;
    return true;
  }
  if (f.hostId!==undefined&&!validHostId(f.hostId)) return false;
  return true;
}
export function unpackPreset(raw) {
  if (raw && typeof raw==='object' && !raw.axis && !raw.type && ('tree' in raw || 'floats' in raw)) {
    return {tree:raw.tree??null,floats:Array.isArray(raw.floats)?raw.floats:[]};
  }
  return {tree:raw??null,floats:[]};
}
export function loadLayout(key) {
  function upgrade(n){
    if(!n)return n;
    if(n.axis){n.id??='g'+crypto.randomUUID().slice(0,12);n.folded??=false;upgrade(n.a);upgrade(n.b);}
    else if(isContainer(n)){n.folded??=false;n.child??=null;if(n.child)upgrade(n.child);}
    return n;
  }
  try {const n=JSON.parse(localStorage.getItem('fielddeck.layout.'+key)); if(valid(n))return upgrade(n);}catch{}
  return presets[key][2]();
}
