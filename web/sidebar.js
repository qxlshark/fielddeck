export function bindSidebar(panel,edge,button) {
  let timer,keyboard=false;
  function show() {
    if(document.querySelector('dialog[open]'))return;
    clearTimeout(timer);
    panel.inert=false;
    button.setAttribute('aria-expanded','true');
  }
  function hide(returnFocus=false) {
    clearTimeout(timer);
    if(returnFocus)button.focus({preventScroll:true});
    panel.inert=true;
    button.setAttribute('aria-expanded','false');
  }
  function leave() {
    clearTimeout(timer);
    if(keyboard&&panel.contains(document.activeElement))return;
    timer=setTimeout(()=>hide(),180);
  }
  function hover(e) {
    if(e.pointerType==='mouse'&&!e.buttons){keyboard=false;show();}
  }
  edge.addEventListener('pointerenter',hover);
  button.addEventListener('pointerenter',hover);
  for(const el of [panel,button,edge]) {
    el.addEventListener('pointerenter',()=>clearTimeout(timer));
    el.addEventListener('pointerleave',leave);
  }
  button.addEventListener('click',e=>{
    if(e.detail===0){keyboard=true;show();panel.querySelector('[aria-current=page]')?.focus();}
    else if(e.pointerType==='touch'&&!panel.inert)hide();
    else show();
  });
  panel.addEventListener('focusout',e=>{if(keyboard&&!panel.contains(e.relatedTarget))leaveAfterFocus();});
  function leaveAfterFocus(){clearTimeout(timer);timer=setTimeout(()=>{if(!panel.contains(document.activeElement))hide();},0);}
  document.addEventListener('keydown',e=>{
    if(e.key==='Tab')keyboard=true;
    if(e.key==='Escape'&&!panel.inert&&!document.querySelector('dialog[open]'))hide(true);
  });
  document.addEventListener('pointerdown',e=>{
    keyboard=false;
    if(!panel.contains(e.target)&&!button.contains(e.target)&&e.target!==edge)hide();
  },true);
  panel.addEventListener('click',e=>{
    if(e.target.closest('button')&&(e.pointerType==='touch'||document.querySelector('dialog[open]')))hide();
  });
  window.addEventListener('blur',()=>hide());
}
