const sign=document.querySelector('#sign-in'),change=document.querySelector('#change');
const error=document.querySelector('#error');
document.documentElement.dataset.theme=localStorage.getItem('fielddeck.theme')==='light'?'light':'dark';
sessionStorage.removeItem('fielddeck.token');
let initial='';
for(const form of [sign,change])form.onsubmit=async event=>{
  event.preventDefault();
  const data=Object.fromEntries(new FormData(form));
  const button=form.querySelector('button');
  button.disabled=true;error.textContent='';
  try {
    if(form===change&&data.password!==data.confirm)throw Error('两次密码不一致');
    const result=await fetch(form===change?'/api/password':'/api/login',{
      method:'POST',headers:{'Content-Type':'application/json','X-Fielddeck':'1'},
      body:JSON.stringify(form===change?{current:initial,password:data.password}:{...data,remember:data.remember==='on'})
    });
    const reply=await result.json();
    if(!result.ok){
      if(result.status===401&&form===change){initial='';change.hidden=true;sign.hidden=false;change.reset();}
      throw Error(reply.error||'登录失败');
    }
    form.reset();
    if(reply.changeRequired){
      initial=data.password;sign.hidden=true;change.hidden=false;
      change.querySelector('input').focus();
    }else{initial='';location.reload();}
  }catch(e){error.textContent=e.message||'连接失败，请重试';}
  finally{button.disabled=false;}
};
for(const form of [sign,change])form.querySelector('button').disabled=false;
