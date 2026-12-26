import {leaf,presets,unpackPreset} from './model.js';
import {makeCanvas,makeTab,currentCanvas,copyCanvas,canvasLeaves} from './workspace.js';
import {canvasNameForm,confirmWorkspaceAction} from './workspace-ui.js';

export function workspaceActions({state,open,dialog,saveActive,activate,dropCanvas,refresh,notify,guard,openFloating}) {
  const tab=()=>state.tabs.find(t=>t.id===state.activeTab);
  const canvas=()=>currentCanvas(tab());
  const sameName=(a,b)=>a.normalize('NFKC').toLowerCase()===b.normalize('NFKC').toLowerCase();
  const duplicate=(name)=>tab().canvases.find(c=>sameName(c.name,name));
  function select(t,c){
    if(t.id===state.activeTab&&c.id===t.activeCanvas)return;
    saveActive();state.activeTab=t.id;t.activeCanvas=c.id;activate(c);
  }
  function selectTab(id){const t=state.tabs.find(t=>t.id===id);if(t)select(t,currentCanvas(t));}
  function selectCanvas(id){const t=tab(),c=t.canvases.find(c=>c.id===id);if(c)select(t,c);}
  function addTab(c){const t=makeTab([c]);state.tabs.push(t);select(t,c);}
  function openPreset(key){
    const [title,icon,build]=presets[key];
    const {tree,floats}=unpackPreset(build());
    addTab(makeCanvas(title,tree,icon,floats));
  }
  function newTab(){
    let n=state.tabs.length+1;
    const names=state.tabs.map(t=>currentCanvas(t).name);
    while(names.includes('标签页 '+n))n++;
    addTab(makeCanvas('标签页 '+n));
  }
  function newCanvas(){
    let n=tab().canvases.length+1;while(duplicate('画布 '+n))n++;
    canvasNameForm({open,dialog,title:'新建画布',value:'画布 '+n,template:true,submitLabel:'创建',submit:(name,key)=>{
      if(duplicate(name))return '此标签页已有同名画布。';
      const preset=presets[key];
      const {tree,floats}=preset?unpackPreset(preset[2]()):{tree:leaf(),floats:[]};
      const c=makeCanvas(name,tree,preset?preset[1]:'overview',floats);
      const t=tab();t.canvases.push(c);dialog.close();select(t,c);
    }});
  }
  function renameCanvas(c){
    canvasNameForm({open,dialog,title:'重命名画布',value:c.name,submit:name=>{
      const other=duplicate(name);if(other&&other!==c)return '此标签页已有同名画布。';
      c.name=name;dialog.close();refresh();
    }});
  }
  function saveAs(){
    saveActive();
    const source=canvas(),t=tab();
    canvasNameForm({open,dialog,title:'保存当前窗口布局为…',value:source.name+' 副本',submit:name=>{
      const existing=duplicate(name);
      function save(){
        if(!existing)t.canvases.push(copyCanvas(source,name));
        else if(existing!==source){
          const copy=copyCanvas(source,name);dropCanvas(existing);
          Object.assign(existing,{...copy,id:existing.id});
        }
        refresh();notify('布局已保存到当前标签页');
      }
      if(existing){
        let text='当前标签页中已有「'+existing.name+'」。覆盖后将使用当前窗口布局。';
        if(existing!==source&& !guard(canvasLeaves(existing)))return;
        if(existing!==source)text+='目标画布中已打开的会话会一并关闭。';
        confirmWorkspaceAction({open,dialog,title:'覆盖同名布局？',text,accept:'覆盖',overwrite:true,action:save});
      }else{dialog.close();save();}
    }});
  }
  function closeTab(id){
    const t=state.tabs.find(t=>t.id===id);if(!t||!guard(t.canvases.flatMap(c=>canvasLeaves(c))))return;
    confirmWorkspaceAction({open,dialog,title:'关闭标签页？',text:'「'+currentCanvas(t).name+'」中的 '+t.canvases.length+' 个画布及其会话将一起关闭。',accept:'关闭标签页',action:()=>{
      const index=state.tabs.indexOf(t),wasActive=t.id===state.activeTab;
      for(const c of t.canvases)dropCanvas(c);
      state.tabs.splice(index,1);
      if(!state.tabs.length)state.tabs.push(makeTab([makeCanvas('标签页 1')]));
      if(wasActive){
        const next=state.tabs[Math.min(index,state.tabs.length-1)];state.activeTab=next.id;activate(currentCanvas(next));
      }else refresh();
    }});
  }
  function openPane(type,{title,icon,params,beforeOpen,hostId}={}){
    if(openFloating)return openFloating(type,{title,icon,params,beforeOpen,hostId});
    const root=leaf(type,hostId);
    if(params)root.params=structuredClone(params);
    if(beforeOpen?.(root.id)===false)throw Error('连接尚未就绪，请重试。');
    addTab(makeCanvas(title,root,icon));return root.id;
  }
  return {selectTab,selectCanvas,newCanvas,newTab,renameCanvas,saveAs,closeTab,openPane,openPreset};
}
