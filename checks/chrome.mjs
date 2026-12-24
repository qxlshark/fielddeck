import {spawn} from 'node:child_process';
import {existsSync,mkdtempSync, realpathSync, rmSync, writeFileSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {basename, dirname, join} from 'node:path';
import {setTimeout as delay} from 'node:timers/promises';
import {pathToFileURL} from 'node:url';

export async function openBrowser(extra=[]) {
  const temp=realpathSync(tmpdir());
  const profile=mkdtempSync(join(temp,'fielddeck-qa-'));
  const executable=process.env.FIELDDECK_CHROME||['C:/Program Files/Google/Chrome/Application/chrome.exe','/usr/bin/google-chrome','/usr/bin/chromium','/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'].find(p=>existsSync(p));
  if(!executable)throw Error('Set FIELDDECK_CHROME to a Chrome executable');
  const browser=spawn(executable,[
    '--headless=new','--incognito','--no-first-run','--disable-background-networking',
    '--disable-sync','--disable-extensions','--no-proxy-server','--remote-debugging-pipe',
    '--user-data-dir='+profile,...extra,'about:blank'
  ],{stdio:['ignore','ignore','ignore','pipe','pipe'],windowsHide:true});
  const exited=new Promise(resolve=>browser.once('close',resolve));
  let buffer='', next=1, session;
  const pending=new Map(), listeners=new Map(), exceptions=[];
  function on(name,callback){listeners.set(name,callback);}
  function rpc(method,params={}){
    const id=next++;
    return new Promise((resolve,reject)=>{
      const deadline=setTimeout(()=>{pending.delete(id);reject(Error('CDP timeout '+method));},15000);
      pending.set(id,msg=>{
        clearTimeout(deadline);
        if(msg.error)reject(Error(msg.error.message));else resolve(msg.result);
      });
      browser.stdio[3].write(JSON.stringify({id,method,params,sessionId:session})+'\0');
    });
  }
  browser.stdio[4].setEncoding('utf8');
  browser.stdio[4].on('data',chunk=>{
    buffer+=chunk;
    let end;
    while((end=buffer.indexOf('\0'))>=0){
      const msg=JSON.parse(buffer.slice(0,end));buffer=buffer.slice(end+1);
      if(msg.id){pending.get(msg.id)?.(msg);pending.delete(msg.id);}
      if(msg.method==='Runtime.exceptionThrown')exceptions.push(msg.params.exceptionDetails.exception?.description);
      listeners.get(msg.method)?.(msg.params);
    }
  });
  async function js(expression){
    const r=await rpc('Runtime.evaluate',{expression,returnByValue:true,awaitPromise:true});
    if(r.exceptionDetails)throw Error(r.exceptionDetails.exception?.description||r.exceptionDetails.text);
    return r.result.value;
  }
  async function until(predicate,timeout=8000){
    const done=performance.now()+timeout;
    while(performance.now()<done){
      if(await predicate())return;
      await delay(60);
    }
    throw Error('Timed out waiting for rendering');
  }
  async function size(width=1440,height=900,deviceScaleFactor=1){
    await rpc('Emulation.setDeviceMetricsOverride',{width,height,deviceScaleFactor,mobile:false});
  }
  async function navigate(path){
    const url=pathToFileURL(path).href;
    await rpc('Page.navigate',{url});
    await until(()=>js('location.href==='+JSON.stringify(url)+' && document.readyState==="complete"'));
    await js('document.fonts.ready.then(()=>true)');
  }
  async function screenshot(path,clip){
    const res=await rpc('Page.captureScreenshot',{format:'png',captureBeyondViewport:!!clip,clip});
    writeFileSync(path,Buffer.from(res.data,'base64'));
  }
  async function close(){
    await rpc('Browser.close').catch(()=>browser.kill());
    await exited;
    const target=realpathSync(profile);
    if(dirname(target)===temp&&/^fielddeck-qa-[a-z0-9]+$/i.test(basename(target)))
      rmSync(target,{recursive:true,force:true,maxRetries:4,retryDelay:250});
  }
  const target=(await rpc('Target.getTargets')).targetInfos.find(t=>t.type==='page');
  session=(await rpc('Target.attachToTarget',{targetId:target.targetId,flatten:true})).sessionId;
  await rpc('Page.enable');await rpc('Runtime.enable');
  return {rpc,js,on,until,navigate,size,screenshot,close,exceptions};
}
