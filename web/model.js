export const types=Object.assign(Object.create(null),{empty:['空窗口','empty','','选择此窗口的内容']});
export const presets=Object.create(null);
export const typeInfo=type=>types[type]||['窗口不可用','empty',type,'插件未启用或权限不足'];
export const HOST_ID=/^[a-z][a-z0-9_-]{0,31}$/;
export function validHostId(id) {return typeof id==='string'&&HOST_ID.test(id);}
export function leaf(type='empty',hostId) {
  const n={id:'p'+crypto.randomUUID().slice(0,12),type,folded:false};
  if(hostId!==undefined&&hostId!=='local'){
    if(!validHostId(hostId))throw Error('无效的主机标识 '+hostId);
    n.hostId=hostId;
  }
  return n;
}
export function split(axis,ratio,a,b) {return {id:'g'+crypto.randomUUID().slice(0,12),axis,ratio,a,b,folded:false};}
export function leaves(n) {return !n ? [] : n.axis ? [...leaves(n.a),...leaves(n.b)] : [n];}
// Canvas focus targets are leaf title bars and collapsed group title bars.
export function visibleNodes(n) {return !n ? [] : n.axis&&!n.folded ? [...visibleNodes(n.a),...visibleNodes(n.b)] : [n];}
export function reachable(n,id) {
  if(!n)return null;
  if(n.id===id)return n;
  if(n.axis&&!n.folded)return reachable(n.a,id)||reachable(n.b,id);
  return null;
}
export function update(n,id,fn) {
  if(!n)return null;
  if(n.id===id)return fn(n);
  if(!n.axis)return n;
  const a=update(n.a,id,fn), b=update(n.b,id,fn);
  return a && b ? {...n,a,b} : a || b;
}
export function valid(n,depth=0,ids=new Set()) {
  if (!n || depth>23 || ids.size>60 || (n.folded!==undefined&&typeof n.folded!=='boolean')) return false;
  if (n.axis) {
    if(n.id!==undefined){if(typeof n.id!=='string'||!/^g[\w-]{1,32}$/.test(n.id)||ids.has(n.id))return false;ids.add(n.id);}
    return ['x','y'].includes(n.axis) && n.ratio>=.06 && n.ratio<=.94 && valid(n.a,depth+1,ids) && valid(n.b,depth+1,ids);
  }
  if (typeof n.type!=='string'||!/^[a-zA-Z][\w.-]{0,63}$/.test(n.type)||typeof n.id!=='string'||!/^p[\w-]{1,32}$/.test(n.id)||ids.has(n.id)) return false;
  if (n.hostId!==undefined&&!validHostId(n.hostId)) return false;
  ids.add(n.id); return true;
}
export function validFloat(f,ids=new Set()) {
  if (!f || typeof f!=='object') return false;
  if (typeof f.type!=='string'||!/^[a-zA-Z][\w.-]{0,63}$/.test(f.type)||typeof f.id!=='string'||!/^p[\w-]{1,32}$/.test(f.id)||ids.has(f.id)) return false;
  if (f.hostId!==undefined&&!validHostId(f.hostId)) return false;
  if (![f.x,f.y,f.w,f.h].every(v=>typeof v==='number'&&Number.isFinite(v))) return false;
  if (f.w<120||f.h<80) return false;
  if (f.pinned!==undefined&&typeof f.pinned!=='boolean') return false;
  if (f.folded!==undefined&&typeof f.folded!=='boolean') return false;
  if (f.z!==undefined&&(typeof f.z!=='number'||!Number.isFinite(f.z))) return false;
  ids.add(f.id); return true;
}
export function unpackPreset(raw) {
  if (raw && typeof raw==='object' && !raw.axis && !raw.type && ('tree' in raw || 'floats' in raw)) {
    return {tree:raw.tree??null,floats:Array.isArray(raw.floats)?raw.floats:[]};
  }
  return {tree:raw??null,floats:[]};
}
export function loadLayout(key) {
  function upgrade(n){
    if(n.axis){n.id??='g'+crypto.randomUUID().slice(0,12);n.folded??=false;upgrade(n.a);upgrade(n.b);}
    return n;
  }
  try {const n=JSON.parse(localStorage.getItem('fielddeck.layout.'+key)); if(valid(n))return upgrade(n);}catch{}
  return presets[key][2]();
}
