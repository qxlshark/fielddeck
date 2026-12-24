import assert from 'node:assert/strict';
import {createLinkSelector} from '../web/link-selector.js';
import {pluginHost} from '../web/plugin-host.js';

// Controlled virtual clock
let clock=0;
const now=()=>clock;

const hostsMap=new Map([
  ['robot-a',{
    id:'robot-a',
    name:'Robot A',
    endpoints:[
      {kind:'frp',url:'https://relay.example.invalid:8443',priority:50},
      {kind:'tailscale',url:'https://robot-a.example.invalid:8765',priority:20},
      {kind:'lan',url:'https://192.0.2.10:8765',priority:10}
    ]
  }],
  ['robot-b',{
    id:'robot-b',
    name:'Robot B',
    endpoints:[
      {kind:'lan',url:'https://192.0.2.20:8765',priority:10}
    ]
  }],
  ['dual-direct',{
    id:'dual-direct',
    name:'Dual Direct Host',
    endpoints:[
      {kind:'direct',url:'https://192.0.2.31:8765',priority:10},
      {kind:'direct',url:'https://192.0.2.32:8765',priority:10}
    ]
  }]
]);

// 1. Priority selection (lan > tailscale > frp) + failover + anti-flapping hysteresis + reportLink
const probeState={
  'https://192.0.2.10:8765':{ok:true,rttMs:3.1},
  'https://robot-a.example.invalid:8765':{ok:true,rttMs:18.4},
  'https://relay.example.invalid:8443':{ok:true,rttMs:72.0}
};
const reports=[];
const changes=[];

const sel=createLinkSelector({
  hostId:'robot-a',
  getHost:id=>hostsMap.get(id)||null,
  probe:async ep=>probeState[ep.url]||{ok:false},
  reportLink:t=>reports.push(t),
  onChange:e=>changes.push(e),
  minHoldMs:10000,
  hysteresisMs:1500,
  switchMarginMs:15,
  switchStreak:2,
  now
});

// Initial evaluation picks lan (priority 10) over tailscale (20) and frp (50)
let active=await sel.evaluate();
assert.equal(active.kind,'lan');
assert.equal(active.url,'https://192.0.2.10:8765');
assert.equal(changes.at(-1).reason,'initial');
assert.equal(reports.at(-1).hostId,'robot-a');
assert.equal(reports.at(-1).path,'lan');
assert.equal(reports.at(-1).rttMs,3.1);
assert.equal(reports.at(-1).state,'direct');
console.log('PASS: endpoint priority selects lan > tailscale > frp and reports link');

// Failover: lan goes offline at t=1000 (< minHoldMs!) -> immediate failover to tailscale
clock=1000;
probeState['https://192.0.2.10:8765']={ok:false};
active=await sel.evaluate();
assert.equal(active.kind,'tailscale');
assert.equal(active.url,'https://robot-a.example.invalid:8765');
assert.equal(changes.at(-1).reason,'failover');
assert.equal(reports.at(-1).path,'tailscale');
assert.equal(reports.at(-1).rttMs,18.4);

// Failover to frp when tailscale also drops
clock=2000;
probeState['https://robot-a.example.invalid:8765']={ok:false};
active=await sel.evaluate();
assert.equal(active.kind,'frp');
assert.equal(changes.at(-1).reason,'failover');
assert.equal(reports.at(-1).path,'frp');
assert.equal(reports.at(-1).state,'relay');
console.log('PASS: immediate failover lan -> tailscale -> frp on active link failure');

// Anti-flapping: lan blips online once at t=5000 (< minHoldMs since t=2000) -> must NOT flap
clock=5000;
probeState['https://192.0.2.10:8765']={ok:true,rttMs:2.8};
active=await sel.evaluate();
assert.equal(active.kind,'frp');

// Even after minHoldMs (t=13000), a SINGLE observation of lan must not switch if hysteresis/streak not satisfied
clock=13000;
probeState['https://192.0.2.10:8765']={ok:false}; // transient drop resets pending streak
active=await sel.evaluate();
assert.equal(active.kind,'frp');

// First sustained observation after minHoldMs (t=14000): pending count=1 -> still on frp
clock=14000;
probeState['https://192.0.2.10:8765']={ok:true,rttMs:2.9};
active=await sel.evaluate();
assert.equal(active.kind,'frp');

// Second observation within hysteresisMs (t=14500, elapsed=500 < 1500) -> still on frp
clock=14500;
active=await sel.evaluate();
assert.equal(active.kind,'frp');

// Sustained observation after hysteresisMs (t=16000, elapsed=2000 >= 1500, count>=2, held>=10000) -> switches smoothly to lan!
clock=16000;
active=await sel.evaluate();
assert.equal(active.kind,'lan');
assert.equal(changes.at(-1).reason,'upgrade');
assert.equal(reports.at(-1).path,'lan');
console.log('PASS: anti-flapping hysteresis holds healthy link until sustained superiority + minHoldMs');

// 2. Equal-priority RTT jitter test (single spike must NOT flap; small margin < switchMarginMs must NOT switch)
clock=0;
const dualState={
  'https://192.0.2.31:8765':{ok:true,rttMs:20},
  'https://192.0.2.32:8765':{ok:true,rttMs:22}
};
const dualSel=createLinkSelector({
  hostId:'dual-direct',
  getHost:id=>hostsMap.get(id)||null,
  probe:async ep=>dualState[ep.url]||{ok:false},
  minHoldMs:5000,
  hysteresisMs:1000,
  switchMarginMs:15,
  switchStreak:2,
  now
});
assert.equal((await dualSel.evaluate()).url,'https://192.0.2.31:8765');

// Margin too small (20 vs 12 -> 8ms < 15ms): never switches even after minHoldMs
clock=10000;
dualState['https://192.0.2.32:8765']={ok:true,rttMs:12};
assert.equal((await dualSel.evaluate()).url,'https://192.0.2.31:8765');
clock=12000;
assert.equal((await dualSel.evaluate()).url,'https://192.0.2.31:8765');

// Single jitter spike on active (90ms vs 12ms): streak=1 -> does NOT switch!
clock=13000;
dualState['https://192.0.2.31:8765']={ok:true,rttMs:90};
assert.equal((await dualSel.evaluate()).url,'https://192.0.2.31:8765');

// Recovers on next tick -> still on .31, zero flap!
clock=14500;
dualState['https://192.0.2.31:8765']={ok:true,rttMs:21};
assert.equal((await dualSel.evaluate()).url,'https://192.0.2.31:8765');
console.log('PASS: single RTT jitter spike and sub-margin delta never flap equal-priority links');

// 3. Strict single-host boundary: when ALL robot-a endpoints are offline, NEVER falls back to robot-b!
clock=20000;
probeState['https://192.0.2.10:8765']={ok:false};
probeState['https://robot-a.example.invalid:8765']={ok:false};
probeState['https://relay.example.invalid:8443']={ok:false};
const offlineRes=await sel.evaluate();
assert.equal(offlineRes,null);
assert.equal(sel.current(),null);
assert.equal(changes.at(-1).reason,'offline');
assert.equal(reports.at(-1).hostId,'robot-a');
assert.equal(reports.at(-1).state,'offline');

// Even if getHost mistakenly returns another host's object, selector refuses it
const poisonedSel=createLinkSelector({
  hostId:'robot-a',
  getHost:()=>hostsMap.get('robot-b'),
  probe:async()=>({ok:true,rttMs:1})
});
assert.equal(await poisonedSel.evaluate(),null);
console.log('PASS: strict single-host boundary enforced (never falls back to another host)');

// 4. Integration with pluginHost api.linkSelector(hostId, options)
const reportedViaRpc=[];
const boot={
  apiVersion:2,
  hostId:'local',
  hostname:'deck-local',
  hosts:[
    {id:'local',name:'deck-local',transport:'local',online:true,generation:1,endpoints:[],link:{path:'local',rttMs:0}},
    {
      id:'robot-a',
      name:'Robot A',
      transport:'remote',
      online:true,
      generation:1,
      endpoints:[
        {kind:'lan',url:'https://192.0.2.10:8765',priority:10}
      ],
      link:{path:'unknown',rttMs:null}
    }
  ],
  user:{name:'operator',role:'operator'},
  plugins:{streamer:['streamer.use']}
};
const host=pluginHost(boot,{
  notify(){},
  isConnected:()=>true,
  request:async(op,fields)=>{
    reportedViaRpc.push({op,fields});
    return {hostId:fields.hostId,link:{path:fields.path,rttMs:fields.rttMs}};
  }
});
let pluginSelector;
await host.install('streamer',api=>{
  pluginSelector=api.linkSelector('robot-a',{
    probe:async()=>({ok:true,rttMs:4.2})
  });
});
const picked=await pluginSelector.evaluate();
assert.equal(picked.hostId,'robot-a');
assert.equal(picked.kind,'lan');
assert.equal(reportedViaRpc.length,1);
assert.equal(reportedViaRpc[0].op,'hosts.reportLink');
assert.equal(reportedViaRpc[0].fields.hostId,'robot-a');
assert.equal(reportedViaRpc[0].fields.path,'lan');
assert.equal(reportedViaRpc[0].fields.rttMs,4.2);
pluginSelector.destroy();
sel.destroy();
dualSel.destroy();
poisonedSel.destroy();
console.log('PASS: pluginHost api.linkSelector wires host lookup and hosts.reportLink');
