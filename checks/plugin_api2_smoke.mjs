import assert from 'node:assert/strict';
import {pluginHost,decodePacket} from '../web/plugin-host.js';

function makeFdp1(headerObj,payloadBytes){
  const header=new TextEncoder().encode(JSON.stringify(headerObj));
  const offset=8+Math.ceil(header.length/8)*8;
  const wire=new ArrayBuffer(offset+payloadBytes.length);
  const dv=new DataView(wire);
  dv.setUint32(0,0x46445031);
  dv.setUint32(4,header.length,true);
  new Uint8Array(wire,8).set(header);
  new Uint8Array(wire,offset).set(payloadBytes);
  return wire;
}

// 1. API version negotiation & server-only / custom clientEntry handling
assert.throws(()=>pluginHost({apiVersion:3,plugins:{}},{notify(){}}));
const notices=[];
const boot={
  apiVersion:2,
  hostId:'robot-a',
  hostname:'field-node',
  user:{name:'operator',role:'operator'},
  plugins:{
    srv_only:['srv_only.read'],
    bad_entry:['bad_entry.read'],
    pub:['pub.write'],
    sub:['sub.read']
  },
  pluginMeta:{
    srv_only:{version:'1.0.0',apiVersion:2,scope:'server',title:'Server Only',clientEntry:null,missingRequirements:[]},
    bad_entry:{version:'1.0.0',apiVersion:2,scope:'both',title:'Bad',clientEntry:'./plugins/bad_entry/../escape.js',missingRequirements:[]}
  }
};

// Verify server-only is skipped and path-traversal clientEntry is rejected by load()
const loadHost=pluginHost({
  apiVersion:2,
  plugins:{srv_only:['srv_only.read'],bad_entry:['bad_entry.read']},
  pluginMeta:boot.pluginMeta
},{notify:t=>notices.push(t)});
await loadHost.load();
assert.deepEqual(loadHost.loaded,[]);
assert.deepEqual(loadHost.failures,['bad_entry']);
console.log('PASS: API 2 negotiation, server-only skip, unsafe clientEntry rejection');

// 2. Cross-plugin Topic Bus (exact, wildcard, disposer, failed plugin cleanup, FDP1 binary routing)
const host=pluginHost(boot,{notify:t=>notices.push(t),extension:()=>({}),paneType:()=>'empty'});
const exactEvents=[],wildEvents=[],binaryOwnerEvents=[],binaryTopicEvents=[],metaFallbackEvents=[];
let disposeWild,pubApi;

await host.install('pub',api=>{
  assert.equal(api.version,2);
  pubApi=api;
  api.on('binary',(meta,bytes)=>binaryOwnerEvents.push({meta,bytes:[...bytes],aligned:bytes.byteOffset%8===0}));
});
await host.install('sub',api=>{
  api.onTopic('telemetry.odom',(data,meta)=>exactEvents.push({data,meta}));
  disposeWild=api.onTopic('telemetry.*',(data,meta)=>wildEvents.push({data,meta}));
  api.onTopic('pub.cloud',(bytes,meta)=>binaryTopicEvents.push({bytes:[...bytes],meta,aligned:bytes.byteOffset%8===0}));
  api.onTopic('pub.legacy',(bytes,meta)=>metaFallbackEvents.push({bytes:[...bytes],meta}));
});
await host.install('broken_sub',api=>{
  api.onTopic('telemetry.odom',()=>{throw Error('should have been cleaned up');});
  throw Error('activation failed');
});
assert.ok(host.failures.includes('broken_sub'));

pubApi.publishTopic('telemetry.odom',{x:1.5,y:-2},{unit:'m'});
assert.equal(exactEvents.length,1);
assert.deepEqual(exactEvents[0].data,{x:1.5,y:-2});
assert.equal(exactEvents[0].meta.topic,'telemetry.odom');
assert.equal(exactEvents[0].meta.plugin,'pub');
assert.equal(exactEvents[0].meta.unit,'m');
assert.equal(wildEvents.length,1);

// Wildcard telemetry.* must not match telemetryx.odom
pubApi.publishTopic('telemetryx.odom',{x:9});
assert.equal(wildEvents.length,1);

// Manual disposer removes wildcard listener
disposeWild();
pubApi.publishTopic('telemetry.imu',{gz:0.3});
assert.equal(wildEvents.length,1);

// FDP1 binary packet with top-level topic routes to BOTH owning plugin on('binary') and cross-plugin onTopic()
const fdpWire=makeFdp1({plugin:'pub',topic:'pub.cloud',meta:{points:2}},[10,20,30,40]);
const decoded=decodePacket(fdpWire);
assert.equal(decoded.topic,'pub.cloud');
host.emit('binary',decoded);
assert.equal(binaryOwnerEvents.length,1);
assert.deepEqual(binaryOwnerEvents[0],{meta:{points:2},bytes:[10,20,30,40],aligned:true});
assert.equal(binaryTopicEvents.length,1);
assert.deepEqual(binaryTopicEvents[0].bytes,[10,20,30,40]);
assert.equal(binaryTopicEvents[0].aligned,true);
assert.equal(binaryTopicEvents[0].meta.plugin,'pub');
assert.equal(binaryTopicEvents[0].meta.topic,'pub.cloud');
assert.equal(binaryTopicEvents[0].meta.binary,true);
assert.equal(binaryTopicEvents[0].meta.points,2);

// FDP1 packet with meta.topic fallback also routes to onTopic
const fallbackWire=makeFdp1({plugin:'pub',meta:{topic:'pub.legacy',tag:'v1'}},[7,8]);
host.emit('binary',decodePacket(fallbackWire));
assert.equal(metaFallbackEvents.length,1);
assert.deepEqual(metaFallbackEvents[0].bytes,[7,8]);
assert.equal(metaFallbackEvents[0].meta.topic,'pub.legacy');
console.log('PASS: cross-plugin Topic Bus (exact, wildcard, dispose, cleanup, FDP1 topic routing)');

// 3. Three-stage input pipeline: Source -> Mapper -> Target + Host Lease
const pipeNotices=[];
let currentHost='robot-a';
let primaryReady=true;
let secondaryReady=false;
let stickSample={vx:0.5,wz:-0.2};
const applied=[],resets=[];
let emitIntentFn;

const pipeHost=pluginHost({
  apiVersion:2,
  hostId:'robot-a',
  plugins:{ctrl:['ctrl.drive'],rival:['rival.drive']}
},{
  notify:t=>pipeNotices.push(t),
  editing:()=>false,
  context:()=>({id:'pane-1',type:'drive',editing:false})
});

await pipeHost.install('ctrl',api=>{
  emitIntentFn=api.emitIntent;
  api.inputSource({id:'ctrl.stick',read:()=>stickSample});
  api.inputTarget({
    id:'ctrl.drive',
    permission:'ctrl.drive',
    exclusive:'drive',
    hostId:()=>currentHost,
    when:()=>primaryReady,
    apply(intent,lease){applied.push({intent,lease});},
    reset(reason){resets.push(reason);}
  });
  api.inputMapper({
    id:'ctrl.stick_to_drive',
    permission:'ctrl.drive',
    source:'ctrl.stick',
    target:'ctrl.drive',
    map(sample,ctx){
      if(!sample)return null;
      return {vx:sample.vx*2,wz:sample.wz,hostSeen:ctx.hostId,pane:ctx.context.id};
    }
  });
});

await pipeHost.install('rival',api=>{
  api.inputTarget({
    id:'rival.drive',
    permission:'rival.drive',
    exclusive:'drive',
    when:()=>secondaryReady,
    apply(){throw Error('rival should not apply while conflicted');}
  });
});

// Normal poll cycle
pipeHost.router.tick(100);
assert.equal(applied.length,1);
assert.deepEqual(applied[0].intent,{vx:1.0,wz:-0.2,hostSeen:'robot-a',pane:'pane-1'});
assert.deepEqual(applied[0].lease,{hostId:'robot-a',targetId:'ctrl.drive',owner:'ctrl',seq:1});
assert.equal(pipeHost.router.owns('ctrl.drive'),true);

// Mapper returning null skips delivery
stickSample=null;
pipeHost.router.tick(150);
assert.equal(applied.length,1);
stickSample={vx:0.25,wz:0};

// Exclusive conflict suspends both targets, calls reset('conflict'), bumps lease seq
secondaryReady=true;
pipeHost.router.tick(200);
assert.equal(resets.at(-1),'conflict');
assert.equal(applied.length,1);
assert.equal(pipeHost.router.owns('ctrl.drive'),false);
assert.equal(emitIntentFn('ctrl.drive',{estop:true}),false);
assert.ok(pipeNotices.some(n=>n.includes('drive')));

// Resolving conflict restores ownership with bumped seq
secondaryReady=false;
pipeHost.router.tick(250);
assert.equal(applied.length,2);
assert.equal(applied[1].lease.hostId,'robot-a');
assert.ok(applied[1].lease.seq>applied[0].lease.seq);
const seqBeforeHostSwitch=applied[1].lease.seq;

// Host change immediately triggers reset('host-changed'), bumps seq, skips stale poll delivery on transition tick
currentHost='robot-b';
pipeHost.router.tick(300);
assert.equal(resets.at(-1),'host-changed');
assert.equal(applied.length,2);

// Subsequent tick delivers to new host with bumped lease seq
pipeHost.router.tick(350);
assert.equal(applied.length,3);
assert.equal(applied[2].lease.hostId,'robot-b');
assert.ok(applied[2].lease.seq>seqBeforeHostSwitch);
const seqOnRobotB=applied[2].lease.seq;

// Discrete emitIntent works through exclusive + host lease guard (and handles host switch)
currentHost='robot-c';
assert.equal(emitIntentFn('ctrl.drive',{brake:true}),true);
assert.equal(resets.at(-1),'host-changed');
assert.equal(applied.length,4);
assert.deepEqual(applied[3].intent,{brake:true});
assert.equal(applied[3].lease.hostId,'robot-c');
assert.ok(applied[3].lease.seq>seqOnRobotB);

// when() becoming false triggers reset('inactive') and blocks emitIntent
primaryReady=false;
pipeHost.router.tick(400);
assert.equal(resets.at(-1),'inactive');
assert.equal(emitIntentFn('ctrl.drive',{brake:true}),false);

// Global reset('disconnect') resets targets and bumps seq
primaryReady=true;
pipeHost.router.tick(450);
const seqBeforeDisconnect=applied.at(-1).lease.seq;
pipeHost.reset('disconnect');
assert.equal(resets.at(-1),'disconnect');
pipeHost.router.tick(500);
assert.ok(applied.at(-1).lease.seq>seqBeforeDisconnect);

// Verify router.start() activates polling when only targets/mappers exist (no legacy api.input)
let intervalMs=null,intervalCb=null;
const origSetInterval=globalThis.setInterval;
const origDocument=globalThis.document;
globalThis.document={hidden:false,hasFocus:()=>true,activeElement:null};
globalThis.setInterval=(cb,ms)=>{intervalCb=cb;intervalMs=ms;return 1;};
try{
  pipeHost.router.start();
  assert.equal(intervalMs,50);
  assert.equal(typeof intervalCb,'function');
  const countBefore=applied.length;
  intervalCb();
  assert.equal(applied.length,countBefore+1);
}finally{
  globalThis.setInterval=origSetInterval;
  if(origDocument===undefined)delete globalThis.document;else globalThis.document=origDocument;
}
console.log('PASS: 3-stage input pipeline (Source -> Mapper -> Target + Host Lease, conflict, host-changed, emitIntent, polling start)');
