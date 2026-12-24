// Correlate one-shot requests independently of the telemetry and terminal streams.
export function requestClient(send) {
  const pending=new Map();
  function request(op,fields={}) {
    const id='req-'+crypto.randomUUID();
    return new Promise((resolve,reject)=>{
      const timer=setTimeout(()=>{pending.delete(id);reject(new Error('网关请求超时，请重试。'));},12000);
      pending.set(id,{op,resolve,reject,timer});
      if(!send({...fields,id,op})){
        clearTimeout(timer);pending.delete(id);reject(new Error('网关离线，请在重新连接后重试。'));
      }
    });
  }
  function receive(m){
    const match=pending.get(m.id);
    if(!match||(m.op!==match.op&&m.op!=='error'))return false;
    pending.delete(m.id);clearTimeout(match.timer);
    if(m.op==='error')match.reject(Object.assign(new Error(m.message||'网关请求失败'),{code:m.code}));else match.resolve(m);
    return true;
  }
  function disconnect(){
    for(const {reject,timer} of pending.values()){clearTimeout(timer);reject(new Error('网关连接已断开。'));}
    pending.clear();
  }
  return {request,receive,disconnect};
}
