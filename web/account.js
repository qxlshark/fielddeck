export function accountDialog(boot,open,notify,finish,guard){
  const body=document.createElement('div');
  body.className='account';
  body.innerHTML='<h3></h3><p></p><details><summary>修改密码</summary><form><label>当前密码<input type="password" name="current" required maxlength="512" autocomplete="current-password"></label><label>新密码<input type="password" name="password" required minlength="10" maxlength="512" autocomplete="new-password"></label><label>确认密码<input type="password" name="confirm" required minlength="10" maxlength="512" autocomplete="new-password"></label><button class="add-button">保存并重新连接</button></form></details><button class="logout stop-action">退出登录</button>';
  body.querySelector('h3').textContent=boot.user.name+' · '+({admin:'管理员',operator:'操作员',viewer:'只读用户'})[boot.user.role];
  body.querySelector('p').textContent=boot.hostname+' · Fielddeck '+boot.version;
  const dlg=open('账号与登录',body);
  const form=body.querySelector('form');
  const error=document.createElement('div');error.setAttribute('role','alert');
  error.className='form-error';body.append(error);
  const showError=message=>{if(dlg.open&&body.isConnected)error.textContent=message;else notify(message);};
  async function post(route,data){
    if(document.documentElement.dataset.accountChange||!guard())return;
    error.textContent='';
    document.documentElement.dataset.accountChange='true';
    try{
      const r=await fetch('/api/'+route,{method:'POST',headers:{'Content-Type':'application/json','X-Fielddeck':'1'},body:JSON.stringify(data)});
      if(!r.ok)throw Error((await r.json()).error);
      dlg.close();finish();
    }catch(e){
      delete document.documentElement.dataset.accountChange;
      showError(e.message||'操作失败');
    }
  }
  form.onsubmit=e=>{
    e.preventDefault();const {current,password,confirm}=Object.fromEntries(new FormData(form));
    if(password!==confirm){showError('两次密码不一致');return;}
    post('password',{current,password});
  };
  body.querySelector('.logout').onclick=()=>post('logout',{});
}
