import {icon} from './icons.js';
import {currentCanvas} from './workspace.js';
import {presets} from './model.js';

const button=(className,label)=>{
  const b=document.createElement('button');b.type='button';b.className=className;
  b.title=label;b.setAttribute('aria-label',label);return b;
};
function labelText(name){const label=document.createElement('span');label.className='workspace-label';label.textContent=name;return label;}
export function workspaceNavigation({state,selectTab,selectCanvas,renameCanvas,newCanvas,newTab,closeTab}){
  const tablist=document.querySelector('#tabs'),list=document.querySelector('#presets');
  const addTab=document.querySelector('#new-tab');addTab.innerHTML=icon('plus',16);addTab.onclick=newTab;
  let previous='';
  function refresh() {
    const tab=state.tabs.find(t=>t.id===state.activeTab);
    const key=JSON.stringify([state.activeTab,tab.activeCanvas,state.tabs.map(t=>[t.id,currentCanvas(t).name,currentCanvas(t).icon]),tab.canvases.map(c=>[c.id,c.name,c.icon])]);
    if(key===previous)return;
    previous=key;
    tablist.replaceChildren();list.replaceChildren();
    for(const t of state.tabs){
      const c=currentCanvas(t),on=t===tab,wrap=document.createElement('div');
      wrap.className='workspace-tab'+(on?' selected':'');
      const b=button('workspace-tab-select',c.name);b.dataset.tab=t.id;
      b.setAttribute('role','tab');b.setAttribute('aria-selected',String(on));b.setAttribute('aria-controls','canvas');b.tabIndex=on?0:-1;
      b.innerHTML=icon(c.icon,14);b.append(labelText(c.name));b.onclick=()=>selectTab(t.id);
      const close=button('workspace-tab-close','关闭标签页「'+c.name+'」');close.innerHTML=icon('close',12);close.onclick=()=>closeTab(t.id);
      wrap.append(b,close);tablist.append(wrap);
    }
    tablist.querySelector('[aria-selected=true]')?.scrollIntoView({block:'nearest',inline:'nearest'});
    for(const c of tab.canvases){
      const row=document.createElement('div'),on=c.id===tab.activeCanvas;
      row.className='canvas-row'+(on?' selected':'');
      const b=button('nav-item'+(on?' active':''),c.name);b.dataset.canvas=c.id;
      b.setAttribute('aria-current',on?'page':'false');b.innerHTML=icon(c.icon,16);b.append(labelText(c.name));b.onclick=()=>selectCanvas(c.id);
      const edit=button('rename-canvas','重命名「'+c.name+'」');edit.dataset.rename=c.id;edit.innerHTML=icon('edit',14);edit.onclick=()=>renameCanvas(c);
      row.append(b,edit);list.append(row);
    }
    const add=button('nav-item new-canvas','新建画布');add.id='new-canvas';add.innerHTML=icon('plus',16);add.append(labelText('新建'));add.onclick=newCanvas;list.append(add);
  }
  tablist.addEventListener('keydown',e=>{
    if(!e.target.matches('[role=tab]')||e.altKey||e.ctrlKey||e.metaKey)return;
    const tabs=state.tabs,index=tabs.findIndex(t=>t.id===e.target.dataset.tab);
    const next={ArrowLeft:(index+tabs.length-1)%tabs.length,ArrowRight:(index+1)%tabs.length,Home:0,End:tabs.length-1}[e.key];
    if(next===undefined)return;
    e.preventDefault();selectTab(tabs[next].id);tablist.querySelector('[aria-selected=true]')?.focus();
  });
  return refresh;
}

// The callbacks own the workspace mutation so prompts never modify a different tab.
export function canvasNameForm({open,dialog,title,value,template=false,submitLabel='保存',submit}){
  open(title,'<form class="canvas-form"><label>画布名称<input name="name" required maxlength="100" autocomplete="off"></label><div class="form-options"></div><p class="form-error" role="status"></p><div class="form-actions"><button type="button" class="plain-action">取消</button><button type="submit" class="add-button"></button></div></form>');
  const form=dialog.querySelector('form'),input=form.elements.name;
  input.value=value;form.querySelector('button[type=submit]').textContent=submitLabel;
  if(template){
    const label=document.createElement('label');label.textContent='初始布局';
    const select=document.createElement('select');select.name='template';select.add(new Option('空窗口','empty'));
    for(const [key,[name]] of Object.entries(presets))select.add(new Option(name,key));
    label.append(select);form.querySelector('.form-options').append(label);
  }
  form.querySelector('.plain-action').onclick=()=>dialog.close();
  form.onsubmit=e=>{
    e.preventDefault();const name=input.value.trim();
    if(!name){input.setCustomValidity('请输入画布名称');input.reportValidity();return;}
    const error=submit(name,form.elements.template?.value);
    if(error){form.querySelector('.form-error').textContent=error;input.focus();input.select();}
  };
  input.oninput=()=>{input.setCustomValidity('');form.querySelector('.form-error').textContent='';};
  input.focus();input.select();
}
export function confirmWorkspaceAction({open,dialog,title,text,accept,cancel,action,overwrite=false}){
  open(title,'<p class="workspace-confirm"></p><div class="form-actions"><button class="plain-action"></button><button class="add-button"></button></div>');
  dialog.querySelector('.workspace-confirm').textContent=text;
  const yes=dialog.querySelector('.form-actions .add-button'),no=dialog.querySelector('.form-actions .plain-action');
  yes.textContent=accept;no.textContent='取消';if(overwrite){yes.id='confirm-overwrite';no.id='cancel-overwrite';}
  yes.onclick=()=>{dialog.close();action();};no.onclick=()=>{dialog.close();cancel?.();};no.focus();
}
