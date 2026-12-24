import assert from 'node:assert/strict';
import {computeZMap, normalizeZ, nextFloatRect, clampFloatRect, computeZone} from '../web/floating.js';
import {leaf, split, leaves, visibleNodes, reachable, update, validFloat, presets} from '../web/model.js';
import {canvasLeaves, makeCanvas, makeTab, copyCanvas, loadWorkspace, storeWorkspace} from '../web/workspace.js';

// --- computeZMap & normalizeZ ---
{
  assert.equal(computeZMap([]).size, 0);
  const floats = [
    {id: 'pA', pinned: false, z: 50},
    {id: 'pB', pinned: true, z: 1},
    {id: 'pC', pinned: false, z: 999},
    {id: 'pD', pinned: true, z: 20},
    {id: 'pE', pinned: false, z: 10},
  ];
  const zMap = computeZMap(floats);
  // Ordering within unpinned tier
  assert.ok(zMap.get('pE') < zMap.get('pA'));
  assert.ok(zMap.get('pA') < zMap.get('pC'));
  // Ordering within pinned tier
  assert.ok(zMap.get('pB') < zMap.get('pD'));
  // All pinned strictly above all unpinned regardless of raw z
  for (const u of ['pA', 'pC', 'pE']) {
    for (const p of ['pB', 'pD']) {
      assert.ok(zMap.get(p) > zMap.get(u), `pinned ${p} must be above unpinned ${u}`);
    }
  }
  assert.equal(zMap.get('pE'), 10);
  assert.equal(zMap.get('pB'), 1010);

  // Bringing an unpinned window to top within its tier keeps it below pinned windows
  const max = normalizeZ(floats);
  assert.equal(max, 999);
  floats[0].z = max + 1;
  const raised = computeZMap(floats);
  assert.ok(raised.get('pA') > raised.get('pC'));
  assert.ok(raised.get('pA') < raised.get('pB'));

  // Bringing a pinned window to top within its tier raises it above other pinned windows
  floats[1].z = normalizeZ(floats) + 1;
  const raisedPinned = computeZMap(floats);
  assert.ok(raisedPinned.get('pB') > raisedPinned.get('pD'));
  assert.ok(raisedPinned.get('pD') > raisedPinned.get('pA'));

  // normalizeZ compacts values > 100000 preserving relative order
  const large = [
    {id: 'p1', z: 100005},
    {id: 'p2', z: 50000},
    {id: 'p3', z: 100001},
  ];
  assert.equal(normalizeZ(large), 3);
  assert.deepEqual(large.map(f => [f.id, f.z]), [['p1', 3], ['p2', 1], ['p3', 2]]);
  assert.equal(normalizeZ([]), 0);
}
console.log('PASS: computeZMap tiers, click-to-top within tier, pinned > unpinned, normalizeZ');

// --- computeZone ---
{
  const rect = {left: 100, top: 50, width: 400, height: 200};
  assert.equal(computeZone(300, 150, rect), 'center');
  assert.equal(computeZone(212, 150, rect), 'center'); // rx = 0.28 -> dx = -0.22
  assert.equal(computeZone(120, 150, rect), 'left');
  assert.equal(computeZone(480, 150, rect), 'right');
  assert.equal(computeZone(300, 60, rect), 'top');
  assert.equal(computeZone(300, 240, rect), 'bottom');
  // Outside bounds
  assert.equal(computeZone(99, 150, rect), null);
  assert.equal(computeZone(501, 150, rect), null);
  assert.equal(computeZone(300, 49, rect), null);
  assert.equal(computeZone(300, 251, rect), null);
  // Degenerate rects
  assert.equal(computeZone(10, 10, null), null);
  assert.equal(computeZone(10, 10, {left: 0, top: 0, width: 0, height: 100}), null);
  assert.equal(computeZone(10, 10, {left: 0, top: 0, width: 100, height: -5}), null);
}
console.log('PASS: computeZone 5-zone geometry, bounds and degenerate rects');

// --- nextFloatRect & clampFloatRect ---
{
  const canvas = {width: 1200, height: 800};
  const r0 = nextFloatRect([], canvas);
  const r1 = nextFloatRect([r0], canvas);
  assert.ok(r0.w >= 240 && r0.h >= 140);
  assert.ok(r0.x >= 8 && r0.y >= 8);
  assert.ok(r0.x + r0.w <= canvas.width - 8);
  assert.ok(r1.x > r0.x && r1.y > r0.y, 'consecutive floats stagger');
  // Slot wraps mod 7
  const r7 = nextFloatRect(Array.from({length: 7}, () => r0), canvas);
  assert.deepEqual(r7, r0);

  // Small viewport still produces valid bounded rect
  const small = nextFloatRect([], {width: 360, height: 260});
  assert.ok(small.w >= 240 && small.w <= 360);
  assert.ok(small.h >= 140 && small.h <= 260);
  assert.ok(small.x >= 8 && small.y >= 8);

  // Clamp enforces minimum size, viewport max size, and on-screen grip
  const tinyOff = clampFloatRect({x: -999, y: -50, w: 50, h: 40}, {width: 800, height: 600});
  assert.equal(tinyOff.w, 240);
  assert.equal(tinyOff.h, 140);
  assert.equal(tinyOff.x, -240 + 96);
  assert.equal(tinyOff.y, 0);

  const hugeOff = clampFloatRect({x: 2000, y: 2000, w: 1500, h: 1200}, {width: 800, height: 600});
  assert.equal(hugeOff.w, 800);
  assert.equal(hugeOff.h, 600);
  assert.equal(hugeOff.x, 800 - 96);
  assert.equal(hugeOff.y, 600 - 40);
}
console.log('PASS: nextFloatRect staggering/wrapping and clampFloatRect bounds');

// --- model.js null safety, tree collapse & validFloat ---
{
  assert.deepEqual(leaves(null), []);
  assert.deepEqual(visibleNodes(null), []);
  assert.equal(reachable(null, 'p1'), null);
  assert.equal(update(null, 'p1', n => n), null);

  // Detaching the only leaf returns null
  const single = leaf('empty');
  assert.equal(update(single, single.id, () => null), null);

  // Detaching one child of a root split promotes the sibling directly
  const a = leaf('empty'), b = leaf('camera');
  const root = split('x', 0.5, a, b);
  assert.equal(update(root, a.id, () => null), b);
  assert.equal(update(root, b.id, () => null), a);

  // Detaching inside a nested split collapses only that parent container
  const c = leaf('lidar');
  const inner = split('y', 0.4, b, c);
  const outer = split('x', 0.6, a, inner);
  const collapsed = update(outer, b.id, () => null);
  assert.equal(collapsed.axis, 'x');
  assert.equal(collapsed.ratio, 0.6);
  assert.equal(collapsed.a, a);
  assert.equal(collapsed.b, c);

  // validFloat checks
  const ids = new Set();
  assert.equal(validFloat({id: 'pFloat1', type: 'empty', x: -20, y: 0, w: 320, h: 240, pinned: true, folded: false, z: 5}, ids), true);
  assert.ok(ids.has('pFloat1'));
  // Duplicate ID rejected
  assert.equal(validFloat({id: 'pFloat1', type: 'empty', x: 0, y: 0, w: 320, h: 240}, ids), false);
  // Invalid cases
  assert.equal(validFloat(null), false);
  assert.equal(validFloat('bad'), false);
  assert.equal(validFloat({id: 'badId', type: 'empty', x: 0, y: 0, w: 320, h: 240}), false);
  assert.equal(validFloat({id: 'pOk1', type: '9bad', x: 0, y: 0, w: 320, h: 240}), false);
  assert.equal(validFloat({id: 'pOk2', type: 'empty', x: NaN, y: 0, w: 320, h: 240}), false);
  assert.equal(validFloat({id: 'pOk3', type: 'empty', x: 0, y: Infinity, w: 320, h: 240}), false);
  assert.equal(validFloat({id: 'pOk4', type: 'empty', x: 0, y: 0, w: 119, h: 240}), false);
  assert.equal(validFloat({id: 'pOk5', type: 'empty', x: 0, y: 0, w: 320, h: 79}), false);
  assert.equal(validFloat({id: 'pOk6', type: 'empty', x: 0, y: 0, w: 320, h: 240, pinned: 'yes'}), false);
  assert.equal(validFloat({id: 'pOk7', type: 'empty', x: 0, y: 0, w: 320, h: 240, folded: 1}), false);
  assert.equal(validFloat({id: 'pOk8', type: 'empty', x: 0, y: 0, w: 320, h: 240, z: NaN}), false);
  assert.equal(validFloat({id: 'pOk9', type: 'empty', x: 0, y: 0, w: 320, h: 240, z: 'top'}), false);
}
console.log('PASS: model null safety, detach tree collapse and validFloat validation');

// --- workspace.js floats creation, cloning & restore validation ---
{
  const f1 = {id: 'pF1', type: 'files', x: 20, y: 30, w: 400, h: 300, pinned: true, folded: false, z: 2, params: {path: '/a'}};
  const f2 = {id: 'pF2', type: 'terminal', x: 50, y: 60, w: 420, h: 280, pinned: false, folded: true, z: 1};
  const floatOnly = makeCanvas('仅浮动', null, 'overview', [f1, f2]);
  assert.equal(floatOnly.tree, null);
  assert.equal(floatOnly.focused, f1.id);
  assert.equal(canvasLeaves(floatOnly).length, 2);

  const emptyCanvas = makeCanvas('空', null, 'overview', []);
  assert.equal(emptyCanvas.focused, null);

  // copyCanvas clones docked tree and floats with fresh IDs and deep-copied params
  const docked = leaf('camera');
  docked.params = {profile: 'lan'};
  const src = makeCanvas('源画布', docked, 'overview', [f1]);
  src.focused = f1.id;
  src.zoomed = docked.id;
  const cloned = copyCanvas(src, '副本');
  assert.equal(cloned.name, '副本');
  assert.notEqual(cloned.tree.id, docked.id);
  assert.notEqual(cloned.floats[0].id, f1.id);
  assert.equal(cloned.focused, cloned.floats[0].id);
  assert.equal(cloned.zoomed, cloned.tree.id);
  assert.deepEqual(cloned.floats[0].params, {path: '/a'});
  assert.notEqual(cloned.floats[0].params, f1.params);
  assert.equal(cloned.floats[0].pinned, true);

  // copyCanvas handles tree: null
  const clonedFloatOnly = copyCanvas(floatOnly, '仅浮动副本');
  assert.equal(clonedFloatOnly.tree, null);
  assert.equal(clonedFloatOnly.floats.length, 2);
  assert.notEqual(clonedFloatOnly.floats[0].id, f1.id);
  assert.equal(clonedFloatOnly.focused, clonedFloatOnly.floats[0].id);

  // Restore validation via localStorage
  const storage = new Map();
  globalThis.localStorage = {getItem: k => storage.get(k) ?? null, setItem: (k, v) => storage.set(k, v)};
  for (const k of Object.keys(presets)) delete presets[k];
  presets.fallback = ['默认布局', 'overview', () => leaf('empty')];

  // Valid: tree: null + non-empty floats
  const validTab = makeTab([makeCanvas('浮动画布', null, 'overview', [f1])]);
  storeWorkspace({tabs: [validTab], activeTab: validTab.id, knownPresets: ['fallback']});
  const okLoaded = loadWorkspace();
  assert.equal(okLoaded.tabs[0].canvases[0].name, '浮动画布');
  assert.equal(okLoaded.tabs[0].canvases[0].tree, null);
  assert.equal(okLoaded.tabs[0].canvases[0].floats.length, 1);

  // Invalid: tree: null + empty floats -> falls back to default preset
  const emptyFloatTab = makeTab([makeCanvas('非法空画布', null, 'overview', [])]);
  storeWorkspace({tabs: [emptyFloatTab], activeTab: emptyFloatTab.id, knownPresets: ['fallback']});
  const fallbackLoaded = loadWorkspace();
  assert.equal(fallbackLoaded.tabs[0].canvases[0].name, '默认布局');

  // Invalid: duplicate pane ID across tree and floats -> falls back
  const dupLeaf = leaf('empty');
  const dupFloat = {...f1, id: dupLeaf.id};
  const dupTab = makeTab([makeCanvas('重复ID', dupLeaf, 'overview', [dupFloat])]);
  storeWorkspace({tabs: [dupTab], activeTab: dupTab.id, knownPresets: ['fallback']});
  assert.equal(loadWorkspace().tabs[0].canvases[0].name, '默认布局');

  // Invalid: float with w < 120 -> falls back
  const badFloatTab = makeTab([makeCanvas('过小浮动', null, 'overview', [{...f1, w: 80}])]);
  storeWorkspace({tabs: [badFloatTab], activeTab: badFloatTab.id, knownPresets: ['fallback']});
  assert.equal(loadWorkspace().tabs[0].canvases[0].name, '默认布局');

  // Invalid: floats is not an array -> falls back
  const badArrayCanvas = makeCanvas('非法数组', leaf('empty'));
  badArrayCanvas.floats = 'nope';
  const badArrayTab = makeTab([badArrayCanvas]);
  storeWorkspace({tabs: [badArrayTab], activeTab: badArrayTab.id, knownPresets: ['fallback']});
  assert.equal(loadWorkspace().tabs[0].canvases[0].name, '默认布局');

  // Upgrade migrates legacy fileTarget on floats and defaults missing floats to []
  const legacyFloat = {id: 'pLegacyF', type: 'files', x: 10, y: 10, w: 300, h: 200, fileTarget: {path: '/legacy.txt'}};
  const legacyCanvas = {id: 'cLegacy', name: '旧画布', icon: 'overview', tree: leaf('empty'), floats: [legacyFloat], focused: 'pLegacyF', zoomed: null};
  const noFloatsCanvas = {id: 'cNoFloats', name: '无浮动字段', icon: 'overview', tree: leaf('empty'), focused: null, zoomed: null};
  const legacyTab = makeTab([legacyCanvas, noFloatsCanvas]);
  storeWorkspace({tabs: [legacyTab], activeTab: legacyTab.id, knownPresets: ['fallback']});
  const upgraded = loadWorkspace();
  assert.equal(upgraded.tabs[0].canvases[0].floats[0].fileTarget, undefined);
  assert.deepEqual(upgraded.tabs[0].canvases[0].floats[0].params, {path: '/legacy.txt'});
  assert.deepEqual(upgraded.tabs[0].canvases[1].floats, []);
}
console.log('PASS: workspace makeCanvas, copyCanvas, restore validation (tree:null + floats) and migration');
