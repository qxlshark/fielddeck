import {types,presets,leaf,container,split,valid,validFloat,validHostId,validContainerTitle} from './model.js';
import {commands} from './commands.js';
import {icon} from './icons.js';
import {inputRouter} from './input-router.js';
import {createLinkSelector} from './link-selector.js';
import {validateThemeDef} from './themes.js';

const name=/^[a-zA-Z][a-zA-Z0-9_.-]{0,63}$/;
const presetKey=/^[a-z][a-z0-9_-]{0,47}$/;
const topicName=/^[a-z][a-z0-9_.:/-]{1,95}$/;
const topicWildcard=/^[a-z][a-z0-9_.:/-]{0,93}\.\*$/;
const decoder=new TextDecoder('utf-8',{fatal:true});
function materializeTree(node){
  if(node.axis){
    const s=split(node.axis,node.ratio,materializeTree(node.a),materializeTree(node.b));
    if(node.folded)s.folded=true;
    return s;
  }
  if(node.type==='container'){
    const c=container(node.child?materializeTree(node.child):null,node.title);
    if(node.folded)c.folded=true;
    return c;
  }
  const l=leaf(node.type,node.hostId);
  if(node.folded)l.folded=true;
  if(node.params!==undefined)l.params=structuredClone(node.params);
  return l;
}
function materializeFloats(list){
  if(!Array.isArray(list)||!list.length)return [];
  return list.map((f,idx)=>{
    const win={
      id:'p'+crypto.randomUUID().slice(0,12),
      type:f.type,
      x:f.x,y:f.y,w:f.w,h:f.h,
      pinned:!!f.pinned,
      folded:!!f.folded,
      z:idx+1
    };
    if(f.type==='container'){
      if(f.hostId!==undefined)throw Error('容器不支持 hostId');
      if(f.title!==undefined&&f.title!==null){
        if(!validContainerTitle(f.title))throw Error('无效的容器标题');
        const clean=f.title.trim();
        if(clean)win.title=clean;
      }
      win.child=f.child?materializeTree(f.child):null;
      return win;
    }
    if(f.hostId!==undefined&&f.hostId!=='local'){
      if(!validHostId(f.hostId))throw Error('无效的主机标识 '+f.hostId);
      win.hostId=f.hostId;
    }
    if(f.params!==undefined)win.params=structuredClone(f.params);
    return win;
  });
}
function validPresetResult(result){
  const ids=new Set();
  if(result&&typeof result==='object'&&!result.axis&&!result.type&&('tree' in result||'floats' in result)){
    const tree=result.tree??null;
    const floats=Array.isArray(result.floats)?result.floats:[];
    if(tree===null){if(!floats.length)return false;}
    else if(!valid(tree,0,ids))return false;
    for(const f of floats)if(!validFloat(f,ids))return false;
    return true;
  }
  return valid(result,0,ids);
}
export function decodePacket(buffer){
  if(!(buffer instanceof ArrayBuffer)||buffer.byteLength<8)return;
  const view=new DataView(buffer),length=view.getUint32(4,true);
  const offset=8+Math.ceil(length/8)*8;
  if(view.getUint32(0)!==0x46445031||length>65536||offset>buffer.byteLength||buffer.byteLength-offset>8*1024*1024)return;
  try{
    const {plugin,meta,topic}=JSON.parse(decoder.decode(new Uint8Array(buffer,8,length)));
    if(typeof plugin==='string'&&meta&&typeof meta==='object'&&!Array.isArray(meta)){
      const packet={plugin,meta,payload:new Uint8Array(buffer,offset)};
      if(typeof topic==='string'&&topic)packet.topic=topic;
      return packet;
    }
  }catch{}
}
function addUnique(map,key,value){
  if(typeof key!=='string'||!name.test(key)||map.has(key))throw Error('无效或重复的注册项 '+key);
  map.set(key,value);
  return ()=>map.delete(key);
}
function validClientEntry(id,entry){
  if(typeof entry!=='string')return false;
  if(entry.includes('..')||entry.includes('\\')||entry.includes('://')||/[?#\0]/.test(entry))return false;
  return entry.startsWith('./plugins/'+id+'/')||entry.startsWith('/plugins/'+id+'/');
}
function resolvePluginThemeCss(pluginId,css){
  if(css===undefined||css===null)return null;
  if(typeof css!=='string'||!css.trim())throw Error('主题样式路径无效');
  const trimmed=css.trim();
  if(trimmed.startsWith('/')||trimmed.includes('..')||trimmed.includes('\\')||trimmed.includes('://')||/[?#\0]/.test(trimmed)){
    throw Error('主题样式路径不可用 '+css);
  }
  const baseOrigin=globalThis.location?.origin||'https://localhost';
  const url=new URL(trimmed,baseOrigin+'/plugins/'+pluginId+'/');
  if(url.origin!==baseOrigin||!url.pathname.startsWith('/plugins/'+pluginId+'/')||!url.pathname.toLowerCase().endsWith('.css')){
    throw Error('主题样式路径不可用 '+css);
  }
  return url.pathname;
}
export function pluginHost(boot,services){
  if(boot.apiVersion!==1&&boot.apiVersion!==2)throw Error('当前插件协议不受支持');
  const catalog=commands(services.notify),panes=new Map(),layouts=new Map(),hooks=new Map(),disposers=new Map(),localThemes=new Map();
  const providers=new Map(),tasks=[],settings=[],tools=[],inputs=new Map(),topicSubs=[],loaded=[],failures=[];
  const router=inputRouter(inputs,services,boot.hostId||'local');
  const can=permission=>!permission||Object.values(boot.plugins).some(perms=>perms.includes(permission));
  const defaultHosts=Array.isArray(boot.hosts)&&boot.hosts.length
    ?boot.hosts.map(h=>({...h}))
    :[{id:boot.hostId||'local',name:boot.hostname||boot.hostId||'local',site:'',transport:'local',online:true,generation:1,endpoints:[],capabilities:[],link:{path:'local',rttMs:0,loss:0,bandwidthMbps:null,state:'direct',updatedAt:null}}];
  const listHosts=()=>typeof services.hosts==='function'?services.hosts():defaultHosts.map(h=>({...h}));
  const getHost=(hostId=boot.hostId||'local')=>{
    if(typeof services.host==='function')return services.host(hostId);
    return listHosts().find(h=>h.id===hostId)||null;
  };
  const activeHost=()=>typeof services.activeHost==='function'?services.activeHost():(boot.hostId||'local');
  const setPaneHost=(paneId,hostId)=>services.setPaneHost?.(paneId,hostId);
  function publishTopic(topic,data,meta={},sourcePlugin=null){
    if(typeof topic!=='string'||!topicName.test(topic))throw Error('无效的主题名 '+topic);
    const info={...(meta&&typeof meta==='object'?meta:{}),topic};
    if(sourcePlugin&&info.plugin===undefined)info.plugin=sourcePlugin;
    for(const sub of [...topicSubs]){
      if(sub.prefix?!topic.startsWith(sub.prefix):sub.pattern!==topic)continue;
      try{
        const result=sub.fn(data,info);
        if(result?.catch)result.catch(err=>services.notify?.(err.message));
      }catch(err){console.error('topic '+topic,err);services.notify?.(err.message);}
    }
  }
  function subscribeTopic(pattern,fn,pluginId=null){
    if(typeof fn!=='function')throw Error('主题订阅需要回调函数');
    if(typeof pattern!=='string'||(!topicName.test(pattern)&&!topicWildcard.test(pattern)))
      throw Error('无效的主题订阅模式 '+pattern);
    const entry={pattern,prefix:pattern.endsWith('.*')?pattern.slice(0,-1):null,fn,plugin:pluginId};
    topicSubs.push(entry);
    return ()=>{
      const idx=topicSubs.indexOf(entry);
      if(idx>=0)topicSubs.splice(idx,1);
    };
  }
  function emit(event,...args){
    for(const fn of hooks.get(event)||[]){
      try{
        const result=fn(...args);
        if(result?.catch)result.catch(err=>services.notify(err.message));
      }catch(err){console.error(event,err);services.notify(err.message);}
    }
    if(event==='binary'){
      const packet=args[0];
      const topic=typeof packet?.topic==='string'?packet.topic:
        (typeof packet?.meta?.topic==='string'?packet.meta.topic:null);
      if(topic&&topicName.test(topic)){
        publishTopic(topic,packet.payload,{...packet.meta,plugin:packet.plugin,binary:true},packet.plugin);
      }
    }
  }
  function dirty(id){
    const pane=panes.get(services.paneType(id));
    return !!pane?.dirty?.(id);
  }
  async function install(id,activate){
    const dispose=[];
    const contribute=(list,value)=>{list.push(value);dispose.push(()=>list.splice(list.indexOf(value),1));};
    const register=(map,key,value)=>dispose.push(addUnique(map,key,value));
    const api=Object.freeze({
      id,version:boot.apiVersion,user:boot.user,hostId:boot.hostId,hostname:boot.hostname,
      manifest:boot.pluginMeta?.[id]||null,
      ...services,hosts:listHosts,host:getHost,activeHost,setPaneHost,can,leaf,container,split,icon,emit,
      extension:()=>services.extension(id),
      hasPane:type=>panes.has(type),
      pane(def){
        if(!can(def.permission))return;
        if(!def.title||typeof def.mount!=='function'||def.type==='empty'||def.type==='container')throw Error('缺少窗口标题或挂载函数');
        const item={...def,plugin:id};
        register(panes,def.type,item);
        types[def.type]=[def.title,def.icon||'overview',typeof def.topic==='string'?def.topic:'',def.description||''];
        dispose.push(()=>delete types[def.type]);
        api.command({id:'pane.'+def.type,title:'打开'+def.title,icon:def.icon,description:def.description,
          aliases:[def.type,id,...def.aliases||[]],run:()=>services.openPane(def.type)});
      },
      preset(key,title,ic,build,order=100){
        if(!title||typeof build!=='function'||!Number.isFinite(order))throw Error('无效预设 '+key);
        register(layouts,key,{title,ic,build,order});
      },
      command(def){
        if(!can(def.permission))return;
        if(def.id?.startsWith('preset.'))throw Error('预设命令由工作台生成');
        try{dispose.push(catalog.add({...def,plugin:id}));}
        catch(error){
          if(error.code!=='keyConflict')throw error;
          dispose.push(catalog.add({...def,plugin:id,keys:[]}));
          services.notify(error.message+'，可在快捷键中重新设置「'+def.title+'」');
        }
      },
      execute:(key,context)=>catalog.run(key,context??services.context?.()),
      provider(def){
        if(!can(def.permission))return;
        if(!/^[^\sa-zA-Z0-9]$/.test(def.prefix)||providers.has(def.prefix)||typeof def.query!=='function')
          throw Error('命令前缀不可用 '+def.prefix);
        providers.set(def.prefix,def);dispose.push(()=>providers.delete(def.prefix));
      },
      tasks(load){contribute(tasks,load);},
      toolbar(def){if(can(def.permission))contribute(tools,{...def,plugin:id});},
      settings(def){if(can(def.permission))contribute(settings,{...def,plugin:id});},
      input(def){if(can(def.permission))register(inputs,def.id,def);},
      inputSource(def){
        if(typeof def.read!=='function')throw Error('输入源需要同步的 read()');
        if(can(def.permission))register(router.sources,def.id,def);
      },
      inputTarget(def){
        if(!can(def.permission))return;
        if(typeof def.apply!=='function')throw Error('控制目标需要同步的 apply(intent, lease)');
        if(def.hostId!==undefined&&typeof def.hostId!=='function'&&(typeof def.hostId!=='string'||!def.hostId))
          throw Error('控制目标需要有效的 hostId');
        const target={
          id:def.id,owner:id,exclusive:def.exclusive,
          hostId:def.hostId??(boot.hostId||'local'),
          when:def.when,apply:def.apply,reset:def.reset,
          seq:0,currentHostId:null,active:false
        };
        register(router.targets,def.id,target);
      },
      inputMapper(def){
        if(!can(def.permission))return;
        if(typeof def.source!=='string'||!def.source||typeof def.target!=='string'||!def.target||typeof def.map!=='function')
          throw Error('输入映射需要 source、target 与同步的 map(sample, ctx)');
        register(router.mappers,def.id,{
          id:def.id,owner:id,source:def.source,target:def.target,when:def.when,map:def.map
        });
      },
      emitIntent:router.emitIntent,
      readInput:router.read,ownsInput:router.owns,
      linkSelector(targetHostId,options={}){
        const hid=(typeof targetHostId==='string'&&targetHostId)?targetHostId:(activeHost()||boot.hostId||'local');
        const selector=createLinkSelector({
          ...options,
          hostId:hid,
          getHost:options.getHost||getHost,
          reportLink:options.reportLink||(telemetry=>{
            if(typeof services.reportLink==='function')return services.reportLink(telemetry);
            if(typeof services.request==='function'&&services.isConnected?.()){
              return services.request('hosts.reportLink',telemetry).catch(()=>{});
            }
          })
        });
        dispose.push(()=>selector.destroy());
        return selector;
      },
      publishTopic:(topic,data,meta={})=>publishTopic(topic,data,meta,id),
      onTopic(pattern,fn){
        const off=subscribeTopic(pattern,fn,id);
        dispose.push(off);
        return off;
      },
      on(event,fn){
        if(!hooks.has(event))hooks.set(event,[]);
        if(event==='connect')contribute(hooks.get(event),()=>fn(services.extension(id)));
        else if(event==='binary')contribute(hooks.get(event),packet=>{
          if(packet.plugin===id)return fn(packet.meta,packet.payload);
        });
        else contribute(hooks.get(event),fn);
      },
      style(file='style.css'){
        const url=new URL(file,location.origin+'/plugins/'+id+'/');
        if(url.origin!==location.origin||!url.pathname.startsWith('/plugins/'+id+'/'))throw Error('样式地址不可用');
        const tag=document.createElement('link');tag.rel='stylesheet';tag.href=url.href;
        document.head.append(tag);dispose.push(()=>tag.remove());
      },
      theme(def){
        if(!def||typeof def!=='object')throw Error('主题定义必须为对象');
        if(!can(def.permission))return;
        const cssUrl=resolvePluginThemeCss(id,def.css);
        const normalized=validateThemeDef({...def,cssUrl});
        if(typeof services.registerTheme==='function'){
          const off=services.registerTheme(normalized,'plugin',id);
          if(typeof off==='function')dispose.push(off);
          return off;
        }
        if(services.themes&&typeof services.themes.register==='function'){
          const off=services.themes.register(normalized,'plugin',id);
          dispose.push(off);
          return off;
        }
        if(localThemes.has(normalized.id))throw Error('重复的主题标识 '+normalized.id);
        localThemes.set(normalized.id,{...normalized,source:'plugin',pluginId:id});
        const off=()=>localThemes.delete(normalized.id);
        dispose.push(off);
        return off;
      }
    });
    try{
      await activate(api);
      disposers.set(id,dispose);
      loaded.push(id);
    }catch(e){
      for(const undo of dispose.reverse())undo();
      failures.push(id);console.error('Plugin '+id,e);
    }
  }
  function unload(id){
    const list=disposers.get(id);
    if(!list)return false;
    disposers.delete(id);
    const idx=loaded.indexOf(id);
    if(idx>=0)loaded.splice(idx,1);
    for(const undo of list.reverse()){
      try{undo();}catch(e){console.error('Unload '+id,e);}
    }
    return true;
  }
  async function load(){
    for(const id of Object.keys(boot.plugins)){
      if(!/^[a-z][a-z0-9_]{0,30}$/.test(id))throw Error('插件标识无效');
      const meta=boot.pluginMeta?.[id];
      if(meta?.scope==='server'||meta?.clientEntry===null)continue;
      const entry=meta?.clientEntry||('./plugins/'+id+'/index.js');
      try{
        if(!validClientEntry(id,entry))throw Error('插件入口地址不可用 '+entry);
        const mod=await import(entry);
        await install(id,mod.activate);
      }catch(e){failures.push(id);console.error('Plugin '+id,e);}
    }
    for(const spec of Array.isArray(boot.presets)?boot.presets:[]){
      try{
        if(!spec||typeof spec!=='object'||typeof spec.key!=='string'||!presetKey.test(spec.key)
            ||typeof spec.title!=='string'||!spec.title.trim()){
          throw Error('无效的配置预设');
        }
        const ic=typeof spec.icon==='string'&&spec.icon?spec.icon:'overview';
        const order=typeof spec.order==='number'&&Number.isFinite(spec.order)?spec.order:50;
        const build=()=>{
          const tree=spec.tree?materializeTree(spec.tree):null;
          const floats=materializeFloats(spec.floats);
          return floats.length||tree===null?{tree,floats}:tree;
        };
        layouts.set(spec.key,{title:spec.title.trim(),ic,build,order,fromConfig:true});
      }catch(e){console.error('Config preset '+(spec?.key||''),e);}
    }
    for(const [key,layout] of [...layouts].sort((a,b)=>a[1].order-b[1].order)){
      const {title,ic,build,fromConfig}=layout;
      const wrapped=()=>{
        try{
          const result=build();
          if(!validPresetResult(result))throw Error('窗口树无效');
          return result;
        }catch(err){
          console.error('Preset '+key,err);
          services.notify('预设加载失败 · '+title);
          return leaf();
        }
      };
      if(fromConfig)wrapped.fromConfig=true;
      delete presets[key];
      presets[key]=[title,ic,wrapped];
    }
  }
  return {
    catalog,panes,can,load,install,unload,inputs,router,tools,tasks,settings,providers,
    themes:services.themes||localThemes,
    emit,publishTopic,onTopic:subscribeTopic,reset:router.reset,dirty,loaded,failures
  };
}

// Detaching a view leaves the plugin and any background input source alive.
export function mountPlugin(def,body,context){
  const controller=new AbortController();
  let view,detail;
  try{
    view=def.mount(body,{...context,signal:controller.signal})||{};
    if(view.then){
      view.catch(err=>console.error(def.type,err));
      throw Error('mount 应同步返回生命周期对象');
    }
  }catch(err){controller.abort();throw err;}
  function call(method,...args){
    if(controller.signal.aborted)return;
    try{return view[method]?.(...args);}
    catch(err){
      destroy();
      console.error(def.type,method,err);
      body.textContent='窗口已暂停 · '+(err.message||'插件错误');
    }
  }
  const observer=new ResizeObserver(entries=>{
    const {width,height}=entries[0].contentRect;
    if(!width||!height||controller.signal.aborted)return;
    const next=width<(def.detailWidth??440)||height<(def.detailHeight??240)?'summary':'detail';
    if(next!==detail){detail=next;body.dataset.detail=detail;call('detail',detail);}
    call('resize',width,height);
  });
  function destroy(){
    if(controller.signal.aborted)return;
    observer.disconnect();controller.abort();
    try{view.destroy?.();}catch(e){console.error(def.type,e);}
    finally{delete body.dataset.detail;}
  }
  observer.observe(body);
  return {
    resize:()=>call('resize',body.clientWidth,body.clientHeight),message:m=>call('message',m),
    sample:(k,d)=>call('sample',k,d),topic:()=>call('topic'),destroy
  };
}
