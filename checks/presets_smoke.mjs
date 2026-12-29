import assert from 'node:assert/strict';
import {pluginHost} from '../web/plugin-host.js';
import {leaves, presets, types, valid, validFloat, unpackPreset} from '../web/model.js';
import {makeTab, makeCanvas, loadWorkspace, storeWorkspace} from '../web/workspace.js';
import {workspaceActions} from '../web/workspace-actions.js';

globalThis.location = {origin: 'https://localhost'};
globalThis.document = {
  hidden: false,
  head: {append() {}},
  createElement: () => ({}),
  addEventListener() {},
};

for (const k of Object.keys(presets)) delete presets[k];
for (const k of Object.keys(types)) if (k !== 'empty' && k !== 'container') delete types[k];

// 1. pluginHost loads boot.presets, overrides same-key plugin preset, sorts by order, and materializes fresh IDs
{
  const notices = [];
  const host = pluginHost({
    apiVersion: 2,
    hostname: 'test-box',
    hostId: 'local',
    user: {name: 'admin', role: 'admin'},
    plugins: {system: ['system.read', 'system.details']},
    pluginMeta: {
      system: {
        version: '0.3.0',
        apiVersion: 2,
        scope: 'both',
        title: 'System',
        clientEntry: './plugins/system/index.js',
        missingRequirements: [],
      },
    },
    presets: [
      {
        key: 'system',
        title: '定制监控布局',
        icon: 'pulse',
        order: 15,
        tree: {
          axis: 'x',
          ratio: 0.4,
          a: {'type': 'htop', 'hostId': 'node-a'},
          b: {'type': 'tasks', 'folded': true, 'params': {'filter': 'python'}},
        },
        floats: [
          {'type': 'overview', 'x': 30, 'y': 40, 'w': 380, 'h': 260, 'pinned': true, 'params': {'compact': true}},
        ],
      },
      {
        key: 'ops_first',
        title: '运维看板',
        icon: 'overview',
        order: 5,
        tree: {
          axis: 'y',
          ratio: 0.55,
          a: {'type': 'files', 'params': {'path': '/srv', 'type': 'dir'}},
          b: {'type': 'tasks'},
        },
        floats: [],
      },
      {
        key: 'float_board',
        title: '浮动面板',
        icon: 'float',
        order: 30,
        tree: null,
        floats: [
          {'type': 'htop', 'x': 12, 'y': 16, 'w': 460, 'h': 300, 'hostId': 'node-b'},
        ],
      },
    ],
  }, {
    notify: msg => notices.push(msg),
    extension: () => ({}),
    paneType: () => 'htop',
    isConnected: () => false,
    openPane: () => 'p1',
  });

  await host.load();
  assert.deepEqual(host.failures, []);
  assert.deepEqual(notices, []);

  // Verify system plugin registered the htop pane
  assert.ok(host.panes.has('htop'), 'system plugin must register htop pane');
  const htopDef = host.panes.get('htop');
  assert.equal(htopDef.title, '资源监控 (htop)');
  assert.equal(htopDef.icon, 'pulse');
  assert.equal(htopDef.permission, 'system.read');
  assert.ok(htopDef.aliases.includes('htop') && htopDef.aliases.includes('top'));

  // Verify sorted preset keys and override of plugin 'system' preset
  assert.deepEqual(Object.keys(presets), ['ops_first', 'system', 'float_board']);
  assert.equal(presets.system[0], '定制监控布局');
  assert.equal(presets.system[1], 'pulse');

  // Verify materialization produces fresh IDs every time for tree + floats
  const a = presets.system[2]();
  const b = presets.system[2]();
  assert.ok(valid(a.tree) && valid(b.tree));
  assert.equal(a.floats.length, 1);
  assert.ok(validFloat(a.floats[0]) && validFloat(b.floats[0]));
  assert.notEqual(a.tree.id, b.tree.id);
  assert.notEqual(a.tree.a.id, b.tree.a.id);
  assert.notEqual(a.floats[0].id, b.floats[0].id);
  assert.equal(a.tree.a.hostId, 'node-a');
  assert.equal(a.tree.b.folded, true);
  assert.deepEqual(a.tree.b.params, {filter: 'python'});
  assert.notEqual(a.tree.b.params, b.tree.b.params);
  assert.equal(a.floats[0].pinned, true);
  assert.equal(a.floats[0].z, 1);

  // Verify tree-only config preset returns plain tree node (backward compatible)
  const plain = presets.ops_first[2]();
  assert.ok(valid(plain));
  assert.deepEqual(leaves(plain).map(n => n.type), ['files', 'tasks']);

  // Verify float-only config preset returns { tree: null, floats: [...] }
  const floatOnly = presets.float_board[2]();
  assert.equal(floatOnly.tree, null);
  assert.equal(floatOnly.floats.length, 1);
  assert.equal(floatOnly.floats[0].hostId, 'node-b');
  assert.ok(validFloat(floatOnly.floats[0]));
}
console.log('PASS: pluginHost boot.presets loading, override, order sorting, fresh IDs, and htop registration');

// 2. workspace.js discovers new config presets once on existing workspace (even if leaf types already existed)
{
  const storage = new Map();
  globalThis.localStorage = {getItem: k => storage.get(k) ?? null, setItem: (k, v) => storage.set(k, v)};

  // Case A: Existing workspace WITH knownPresets (already has files + tasks leaves)
  const existingCanvas = makeCanvas('旧画布', {
    id: 'gExisting1',
    axis: 'x',
    ratio: 0.5,
    folded: false,
    a: {id: 'pOldFiles1', type: 'files', folded: false},
    b: {id: 'pOldTasks1', type: 'tasks', folded: false},
  });
  const tab = makeTab([existingCanvas]);
  storeWorkspace({tabs: [tab], activeTab: tab.id, knownPresets: ['system']});

  const loaded = loadWorkspace();
  assert.deepEqual(loaded.tabs[0].canvases.map(c => c.name), ['旧画布', '运维看板', '浮动面板']);
  assert.equal(loaded.tabs[0].canvases[2].tree, null);
  assert.equal(loaded.tabs[0].canvases[2].floats.length, 1);

  // Second load does NOT duplicate discovered presets
  storeWorkspace(loaded);
  const reloaded = loadWorkspace();
  assert.deepEqual(reloaded.tabs[0].canvases.map(c => c.name), ['旧画布', '运维看板', '浮动面板']);

  // Case B: Legacy workspace WITHOUT knownPresets where all leaf types (files/tasks) already existed
  storeWorkspace({tabs: [tab], activeTab: tab.id});
  const legacyLoaded = loadWorkspace();
  assert.ok(legacyLoaded.tabs[0].canvases.some(c => c.name === '运维看板'),
    'config preset must be discovered even when legacy workspace has no knownPresets and already saw all leaf types');
  assert.ok(legacyLoaded.tabs[0].canvases.some(c => c.name === '定制监控布局'));
  assert.ok(legacyLoaded.tabs[0].canvases.some(c => c.name === '浮动面板'));

  // 3. workspaceActions.openPreset supports both plain tree and { tree, floats }
  let active = null;
  const actions = workspaceActions({
    state: reloaded,
    open() {},
    dialog: {close() {}},
    saveActive() {},
    activate(c) { active = c; },
    dropCanvas() {},
    refresh() {},
    notify() {},
    guard: () => true,
  });
  actions.openPreset('system');
  assert.equal(active.name, '定制监控布局');
  assert.ok(valid(active.tree));
  assert.equal(active.floats.length, 1);

  actions.openPreset('ops_first');
  assert.equal(active.name, '运维看板');
  assert.ok(valid(active.tree));
  assert.deepEqual(active.floats, []);

  actions.openPreset('float_board');
  assert.equal(active.name, '浮动面板');
  assert.equal(active.tree, null);
  assert.equal(active.floats.length, 1);

  const unpacked = unpackPreset(presets.system[2]());
  assert.ok(unpacked.tree && unpacked.floats.length === 1);
}
console.log('PASS: workspace config preset discovery (existing & legacy) and openPreset tree/floats support');

// 4. Container presets materialization (nested tree + floating containers) & reserved type guard
{
  for (const k of Object.keys(presets)) delete presets[k];
  const notices = [];
  const host = pluginHost({
    apiVersion: 2,
    hostname: 'test-box',
    hostId: 'local',
    user: {name: 'admin', role: 'admin'},
    plugins: {},
    pluginMeta: {},
    presets: [
      {
        key: 'container_pack',
        title: '容器工作台',
        icon: 'container',
        order: 10,
        tree: {
          type: 'container',
          title: '主容器',
          child: {
            type: 'container',
            title: '子容器',
            child: {
              axis: 'x',
              ratio: 0.5,
              a: {type: 'htop', hostId: 'edge-01'},
              b: {type: 'files', params: {path: '/var'}},
            },
          },
        },
        floats: [
          {
            type: 'container',
            title: '浮动容器',
            x: 20,
            y: 30,
            w: 440,
            h: 300,
            pinned: true,
            child: {type: 'terminal', hostId: 'edge-02'},
          },
          {
            type: 'container',
            x: 60,
            y: 60,
            w: 320,
            h: 220,
            child: null,
          },
        ],
      },
    ],
  }, {
    notify: msg => notices.push(msg),
    extension: () => ({}),
    paneType: () => 'empty',
    isConnected: () => false,
    openPane: () => 'p1',
  });

  await host.load();
  assert.deepEqual(notices, []);
  const m1 = presets.container_pack[2]();
  const m2 = presets.container_pack[2]();
  assert.equal(valid(m1.tree), true);
  assert.equal(valid(m2.tree), true);
  assert.equal(m1.floats.length, 2);
  assert.equal(validFloat(m1.floats[0]), true);
  assert.equal(validFloat(m1.floats[1]), true);
  assert.equal(m1.tree.type, 'container');
  assert.equal(m1.tree.title, '主容器');
  assert.equal(m1.tree.child.type, 'container');
  assert.equal(m1.tree.child.title, '子容器');
  assert.notEqual(m1.tree.id, m2.tree.id);
  assert.notEqual(m1.tree.child.id, m2.tree.child.id);
  assert.notEqual(m1.floats[0].id, m2.floats[0].id);
  assert.notEqual(m1.floats[0].child.id, m2.floats[0].child.id);
  assert.equal(m1.floats[0].title, '浮动容器');
  assert.equal(m1.floats[0].child.hostId, 'edge-02');
  assert.equal(m1.floats[1].child, null);
  assert.deepEqual(leaves(m1.tree).map(n => n.type), ['htop', 'files']);
  assert.deepEqual(leaves(m1.floats[0]).map(n => n.type), ['terminal']);

  // Plugins cannot override reserved 'container' built-in pane type
  await host.install('rogue', api => {
    api.pane({type: 'container', title: 'Hijack', mount() {}});
  });
  assert.ok(host.failures.includes('rogue'));
  assert.equal(host.panes.has('container'), false);
}
console.log('PASS: container preset materialization (nested tree + floats) and reserved container type guard');
