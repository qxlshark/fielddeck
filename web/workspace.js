import {leaf,container,split,isContainer,presets,leaves,allPanes,visibleNodes,valid,validFloat,loadLayout,unpackPreset} from './model.js';

const storageKey='fielddeck.workspace.v2';
const id=prefix=>prefix+crypto.randomUUID();
export function canvasLeaves(c) {
  return [...(c?.tree?leaves(c.tree):[]),...(Array.isArray(c?.floats)?c.floats.flatMap(leaves):[])];
}
export function canvasPanes(c) {
  return [...(c?.tree?allPanes(c.tree):[]),...(Array.isArray(c?.floats)?c.floats.flatMap(allPanes):[])];
}
export function makeCanvas(name,tree=leaf(),icon='overview',floats=[]) {
  const first=tree?visibleNodes(tree)[0]?.id:floats[0]?.id||null;
  return {id:id('c'),name,icon,tree,floats,focused:first,zoomed:null};
}
export function makeTab(canvases) {
  return {id:id('t'),activeCanvas:canvases[0].id,canvases};
}
export function currentCanvas(tab) {return tab.canvases.find(c=>c.id===tab.activeCanvas);}
export function copyCanvas(source,name) {
  const ids=new Map();
  function copy(n) {
    if(!n)return null;
    let next;
    if(n.axis){
      next=split(n.axis,n.ratio,copy(n.a),copy(n.b));
    }else if(isContainer(n)){
      next=container(copy(n.child),n.title);
    }else{
      next=leaf(n.type,n.hostId);
    }
    next.folded=!!n.folded;
    if(n.params)next.params=structuredClone(n.params);
    ids.set(n.id,next.id);return next;
  }
  const floats=(source.floats||[]).map(f=>{
    const next={...f,id:'p'+crypto.randomUUID().slice(0,12)};
    if(isContainer(f)){
      next.child=copy(f.child);
      if(f.title)next.title=f.title;
      else delete next.title;
      delete next.hostId;
      delete next.params;
    }else if(f.params){
      next.params=structuredClone(f.params);
    }
    ids.set(f.id,next.id);return next;
  });
  const c=makeCanvas(name,copy(source.tree),source.icon,floats);
  c.focused=ids.get(source.focused)||c.focused;
  c.zoomed=ids.get(source.zoomed)||null;
  return c;
}
function restored(state) {
  if(!Array.isArray(state?.tabs)||!state.tabs.length)return false;
  const ids=new Set();
  function unique(key) {
    if(typeof key!=='string'||!key||ids.has(key))return false;
    ids.add(key);return true;
  }
  for(const t of state.tabs){
    if(!unique(t.id)||!Array.isArray(t.canvases)||!t.canvases.length)return false;
    for(const c of t.canvases){
      const paneIds=new Set();
      if(!unique(c.id)||typeof c.name!=='string'||!c.name.trim())return false;
      if(c.floats!==undefined&&!Array.isArray(c.floats))return false;
      const floats=Array.isArray(c.floats)?c.floats:[];
      if(c.tree===null){if(!floats.length)return false;}
      else if(!valid(c.tree,0,paneIds))return false;
      for(const f of floats)if(!validFloat(f,paneIds))return false;
      for(const key of paneIds)if(!unique(key))return false;
      c.floats=floats;
    }
    if(!currentCanvas(t))t.activeCanvas=t.canvases[0].id;
  }
  if(!state.tabs.some(t=>t.id===state.activeTab))state.activeTab=state.tabs[0].id;
  return true;
}
// Add newly available presets once. Never overwrite saved trees, including
// renamed layouts, or switch the active tab when plugins/permissions change.
function discover(state) {
  const seen=new Set(Array.isArray(state.knownPresets)?state.knownPresets:[]);
  const existing=state.tabs.flatMap(t=>t.canvases);
  const oldTypes=new Set(existing.flatMap(c=>canvasLeaves(c).map(n=>n.type)));
  const names=new Set(existing.map(c=>c.name.normalize('NFKC').toLowerCase()));
  for(const [key,[title,icon,build]] of Object.entries(presets)){
    if(seen.has(key))continue;
    seen.add(key);
    const normalizedName=title.normalize('NFKC').toLowerCase();
    if(names.has(normalizedName))continue;
    const {tree,floats}=unpackPreset(build());
    const builtLeaves=[...(tree?leaves(tree):[]),...floats.flatMap(leaves)];
    if(!state.knownPresets&&!build?.fromConfig&&builtLeaves.length&&builtLeaves.every(n=>oldTypes.has(n.type)))continue;
    names.add(normalizedName);
    state.tabs[0].canvases.push(makeCanvas(title,tree,icon,floats));
  }
  state.knownPresets=[...seen];
  return state;
}
export function loadWorkspace() {
  let state;
  try {state=JSON.parse(localStorage.getItem(storageKey));}catch{}
  if(restored(state))return upgrade(discover(state));
  const keys=Object.keys(presets);
  const canvases=keys.map(key=>{
    const {tree,floats}=unpackPreset(loadLayout(key));
    return makeCanvas(presets[key][0],tree,presets[key][1],floats);
  });
  if(!canvases.length)canvases.push(makeCanvas('工作区'));
  const tab=makeTab(canvases);
  const previous=keys.indexOf(localStorage.getItem('fielddeck.profile'));
  if(previous>=0)tab.activeCanvas=canvases[previous].id;
  return upgrade({activeTab:tab.id,tabs:[tab],knownPresets:keys});
}
function upgrade(state){
  // Pre-plugin releases used a dedicated field for the selected workspace path.
  for(const tab of state.tabs)for(const canvas of tab.canvases){
    if(!Array.isArray(canvas.floats))canvas.floats=[];
    for(const node of canvasPanes(canvas)){
      if(isContainer(node)&&node.child===undefined)node.child=null;
    }
    for(const node of canvasLeaves(canvas)){
      if(!node.fileTarget)continue;
      node.params??=node.fileTarget;
      delete node.fileTarget;
    }
  }
  return state;
}
export function storeWorkspace(state) {localStorage.setItem(storageKey,JSON.stringify(state));}
