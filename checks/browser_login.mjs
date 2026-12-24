// For a disposable bench account only. Never print or persist the password.
import {readFileSync} from 'node:fs';
import {setTimeout as delay} from 'node:timers/promises';
export async function signIn(js,{preset='overview',username='bench'}={}){
  const password=process.env.FIELDDECK_BENCH_PASSWORD||readFileSync(0,'utf8').trim();
  if(!password)throw Error('Supply the temporary test password on stdin');
  const until=async (expr,reason)=>{
    for(let i=0;i<140;i++){
      try{if(await js(expr))return;}catch{}
      await delay(100);
    }
    throw Error(reason);
  };
  await until('!!document.querySelector("#sign-in")?.onsubmit','Missing login form');
  await js('(()=>{const form=document.getElementById("sign-in");form.username.value='+JSON.stringify(username)+';form.password.value='+JSON.stringify(password)+';form.remember.checked=false;localStorage.setItem("fielddeck.profile",'+JSON.stringify(preset)+');form.requestSubmit();return true;})()');
  await until('document.querySelector("#connection")?.textContent==="网关在线"','Login or WebSocket failed');
}
