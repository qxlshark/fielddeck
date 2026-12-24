import assert from 'node:assert/strict';
import {leaf,split,valid,validFloat,validHostId,presets} from '../web/model.js';
import {makeCanvas,makeTab,copyCanvas,loadWorkspace,storeWorkspace} from '../web/workspace.js';
import {pluginHost} from '../web/plugin-host.js';

// In-memory localStorage mock
const store=new Map();
globalThis.localStorage={
  getItem:k=>store.has(k)?store.get(k):null,
  setItem:(k,v)=>store.set(k,String(v)),
  removeItem:k=>store.delete(k),
  clear:()=>store.clear()
};

// 1. model.js hostId validation & leaf construction
assert.equal(validHostId('local'),true);
assert.equal(validHostId('robot-b_1'),true);
assert.equal(validHostId(''),false);
assert.equal(validHostId('RobotA'),false);
assert.equal(validHostId('1robot'),false);
assert.equal(validHostId('../local'),false);
assert.equal(validHostId('a'.repeat(33)),false);

const localLeaf=leaf('files');
assert.equal('hostId' in localLeaf,false);
const explicitLocal=leaf('files','local');
assert.equal('hostId' in explicitLocal,false);
const remoteLeaf=leaf('files','robot-b');
assert.equal(remoteLeaf.hostId,'robot-b');
assert.equal(valid(remoteLeaf),true);
assert.throws(()=>leaf('files','BAD HOST'));

// valid() and validFloat() reject bad hostId, accept unknown-but-valid hostId
const unknownLeaf={id:'p111111111111',type:'terminal',folded:false,hostId:'offline-node-9'};
assert.equal(valid(unknownLeaf),true);
assert.equal(valid({...unknownLeaf,hostId:'../escape'}),false);
assert.equal(valid({...unknownLeaf,hostId:42}),false);

const remoteFloat={id:'p222222222222',type:'files',x:20,y:30,w:420,h:300,hostId:'robot-b'};
assert.equal(validFloat(remoteFloat),true);
assert.equal(validFloat({...remoteFloat,hostId:'INVALID'}),false);
console.log('PASS: model.js hostId validation and leaf/float construction');

// 2. workspace.js preservation across store/load & copyCanvas (no silent local fallback)
presets.default=['默认','overview',()=>leaf('empty')];
const tree=split('x',0.5,leaf('files'),leaf('terminal','offline-node-9'));
const canvas=makeCanvas('多机画布',tree,'overview',[
  {id:'p333333333333',type:'system',x:40,y:40,w:400,h:280,pinned:true,z:2,hostId:'robot-b',params:{tab:'proc'}}
]);
const tab=makeTab([canvas]);
storeWorkspace({activeTab:tab.id,tabs:[tab],knownPresets:['default']});

const restored=loadWorkspace();
const restoredCanvas=restored.tabs[0].canvases[0];
assert.equal('hostId' in restoredCanvas.tree.a,false);
assert.equal(restoredCanvas.tree.b.hostId,'offline-node-9');
assert.equal(restoredCanvas.floats[0].hostId,'robot-b');

const copied=copyCanvas(restoredCanvas,'多机副本');
assert.notEqual(copied.id,restoredCanvas.id);
assert.equal('hostId' in copied.tree.a,false);
assert.equal(copied.tree.b.hostId,'offline-node-9');
assert.notEqual(copied.tree.b.id,restoredCanvas.tree.b.id);
assert.equal(copied.floats[0].hostId,'robot-b');
assert.notEqual(copied.floats[0].id,restoredCanvas.floats[0].id);
assert.deepEqual(copied.floats[0].params,{tab:'proc'});
console.log('PASS: workspace.js loadWorkspace & copyCanvas preserve hostId without rebinding unknown hosts');

// 3. pluginHost api.hosts(), api.host(id), activeHost, setPaneHost & inputTarget reset on host change
const dynamicHosts=[
  {id:'local',name:'deck-a',site:'lab',transport:'local',online:true,generation:1,endpoints:[],link:{path:'local'}},
  {id:'robot-b',name:'Robot B',site:'lab',transport:'ssh',online:true,generation:2,endpoints:[],link:{path:'lan',rttMs:2.1}}
];
let focusedHost='local';
const paneHostCalls=[];
const resets=[],applied=[];

const boot={
  apiVersion:2,
  hostId:'local',
  hostname:'deck-a',
  hosts:dynamicHosts,
  user:{name:'operator',role:'operator'},
  plugins:{demo:['demo.use']}
};

// 3a. Fallback mode when services doesn't provide hosts/host
const fallbackHost=pluginHost(boot,{notify(){}});
let fallbackApi;
await fallbackHost.install('demo',api=>{fallbackApi=api;});
assert.equal(fallbackApi.hosts().length,2);
assert.equal(fallbackApi.host('robot-b')?.name,'Robot B');
assert.equal(fallbackApi.host('missing'),null);

// 3b. Dynamic services mode + inputTarget reset on host switch
const wiredHost=pluginHost(boot,{
  notify(){},
  editing:()=>false,
  context:()=>({id:'p1',type:'demo',hostId:focusedHost,editing:false}),
  hosts:()=>dynamicHosts.map(h=>({...h})),
  host:id=>dynamicHosts.find(h=>h.id===id)||null,
  activeHost:()=>focusedHost,
  setPaneHost:(paneId,hostId)=>{
    paneHostCalls.push({paneId,hostId});
    focusedHost=hostId;
    wiredHost.reset('host-changed');
    return true;
  }
});

let wiredApi;
await wiredHost.install('demo',api=>{
  wiredApi=api;
  api.inputSource({id:'demo.src',read:()=>({v:1})});
  api.inputTarget({
    id:'demo.ctrl',
    permission:'demo.use',
    exclusive:'drive',
    hostId:()=>api.activeHost(),
    when:()=>true,
    apply(intent,lease){applied.push({intent,lease});},
    reset(reason){resets.push(reason);}
  });
  api.inputMapper({
    id:'demo.map',
    permission:'demo.use',
    source:'demo.src',
    target:'demo.ctrl',
    map:(sample,ctx)=>({v:sample.v,host:ctx.hostId})
  });
});

assert.equal(wiredApi.hosts().length,2);
assert.equal(wiredApi.host('robot-b').generation,2);
assert.equal(wiredApi.activeHost(),'local');

wiredHost.router.tick(100);
assert.equal(applied.length,1);
assert.equal(applied[0].lease.hostId,'local');
const seq1=applied[0].lease.seq;

// Switch pane host -> resets input target with 'host-changed' and bumps lease seq
assert.equal(wiredApi.setPaneHost('p1','robot-b'),true);
assert.deepEqual(paneHostCalls,[{paneId:'p1',hostId:'robot-b'}]);
assert.equal(resets.at(-1),'host-changed');
assert.equal(wiredApi.activeHost(),'robot-b');

wiredHost.router.tick(150);
assert.equal(applied.length,2);
assert.equal(applied[1].lease.hostId,'robot-b');
assert.ok(applied[1].lease.seq>seq1);
console.log('PASS: pluginHost api.hosts()/api.host()/activeHost/setPaneHost and inputTarget host-changed reset');
