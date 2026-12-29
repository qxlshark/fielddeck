import assert from 'node:assert/strict';
import {
  CONTAINER_HOVER_MS,
  computeZMap,
  normalizeZ,
  nextFloatRect,
  clampFloatRect,
  computeZone,
  resolveDockTarget,
  createContainerHoverController,
} from '../web/floating.js';
import {
  types,
  leaf,
  container,
  split,
  isContainer,
  leaves,
  allPanes,
  visibleNodes,
  findInNode,
  reachable,
  containsNode,
  findInCanvas,
  nodeDepth,
  update,
  updateNode,
  updateCanvas,
  valid,
  validFloat,
  presets,
} from '../web/model.js';
import {canvasLeaves, canvasPanes, makeCanvas, makeTab, copyCanvas, loadWorkspace, storeWorkspace} from '../web/workspace.js';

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

// --- Container model, forest helpers, validation, nesting & workspace persistence ---
{
  assert.equal(types.container[0], '容器');
  assert.equal(types.container[1], 'container');

  // Container creation & title validation
  const emptyC = container();
  assert.equal(isContainer(emptyC), true);
  assert.equal(emptyC.child, null);
  assert.equal(emptyC.folded, false);
  assert.equal(emptyC.title, undefined);
  assert.equal(valid(emptyC), true);

  const titledC = container(null, '  运维终端组  ');
  assert.equal(titledC.title, '运维终端组');
  assert.equal(valid(titledC), true);
  assert.throws(() => container(null, 'bad\x07title'));
  assert.throws(() => container(null, 'x'.repeat(65)));

  // Nested containers ("套娃") + floating containers
  const t1 = leaf('terminal', 'edge-01');
  const t2 = leaf('files');
  t2.params = {path: '/srv'};
  const innerC = container(split('x', 0.5, t1, t2), '子容器');
  const outerC = container(innerC, '外层容器');
  const sideLeaf = leaf('htop');
  const canvasTree = split('x', 0.6, outerC, sideLeaf);

  const fLeaf = leaf('network', 'edge-02');
  const floatSub = container(fLeaf, '浮动子容器');
  const floatContainer = {
    ...container(floatSub, '浮动容器'),
    x: 40, y: 50, w: 500, h: 360, pinned: true, z: 3,
  };
  const emptyFloatContainer = {
    ...container(null, '空浮动容器'),
    x: 80, y: 90, w: 320, h: 240, pinned: false, z: 1,
  };

  assert.equal(valid(canvasTree), true);
  assert.equal(validFloat(floatContainer), true);
  assert.equal(validFloat(emptyFloatContainer), true);

  // Reject invalid containers
  assert.equal(valid({...emptyC, hostId: 'edge-01'}), false);
  assert.equal(valid({...emptyC, title: 'bad\ntitle'}), false);
  assert.equal(valid({...emptyC, title: 'a'.repeat(65)}), false);
  assert.equal(valid({...emptyC, child: 'not-a-node'}), false);
  assert.equal(valid({...emptyC, child: {id: 'bad', type: 'empty'}}), false);
  assert.equal(validFloat({...floatContainer, hostId: 'edge-01'}), false);
  assert.equal(validFloat({...floatContainer, title: '\x00'}), false);
  assert.equal(validFloat({...floatContainer, child: 123}), false);

  // Cycle rejected by valid() & validFloat()
  const cyclic = container();
  cyclic.child = cyclic;
  assert.equal(valid(cyclic), false);
  const cyclicFloat = {...container(), x: 0, y: 0, w: 300, h: 200};
  cyclicFloat.child = cyclicFloat;
  assert.equal(validFloat(cyclicFloat), false);

  // Depth > 23 rejected
  let deepC = leaf('empty');
  for (let i = 0; i < 24; i++) deepC = container(deepC);
  assert.equal(valid(deepC), false);
  assert.equal(nodeDepth(deepC), 24);

  // leaves() vs allPanes() vs canvasLeaves() vs canvasPanes()
  assert.deepEqual(leaves(emptyC), []);
  assert.deepEqual(allPanes(emptyC).map(n => n.id), [emptyC.id]);
  assert.deepEqual(leaves(outerC).map(n => n.id), [t1.id, t2.id]);
  assert.deepEqual(allPanes(outerC).map(n => n.id), [outerC.id, innerC.id, t1.id, t2.id]);

  const cModel = makeCanvas('容器测试', canvasTree, 'overview', [floatContainer, emptyFloatContainer]);
  assert.deepEqual(canvasLeaves(cModel).map(n => n.id), [t1.id, t2.id, sideLeaf.id, fLeaf.id]);
  assert.deepEqual(canvasPanes(cModel).map(n => n.id), [
    outerC.id, innerC.id, t1.id, t2.id, sideLeaf.id,
    floatContainer.id, floatSub.id, fLeaf.id, emptyFloatContainer.id,
  ]);

  // visibleNodes(), reachable(), findInNode(), containsNode()
  assert.deepEqual(visibleNodes(outerC).map(n => n.id), [outerC.id, innerC.id, t1.id, t2.id]);
  innerC.folded = true;
  assert.deepEqual(visibleNodes(outerC).map(n => n.id), [outerC.id, innerC.id]);
  assert.equal(reachable(outerC, t1.id), null);
  assert.equal(findInNode(outerC, t1.id, true), t1);
  assert.equal(containsNode(outerC, t1.id), true);
  assert.equal(containsNode(outerC, sideLeaf.id), false);
  innerC.folded = false;

  // findInCanvas() returns exact scope, floatRoot & parentContainer
  const hitCanvasLeaf = findInCanvas(canvasTree, [floatContainer], t1.id);
  assert.equal(hitCanvasLeaf.scope, 'canvas');
  assert.equal(hitCanvasLeaf.floatRoot, null);
  assert.equal(hitCanvasLeaf.parentContainer, innerC);

  const hitInnerC = findInCanvas(canvasTree, [floatContainer], innerC.id);
  assert.equal(hitInnerC.scope, 'canvas');
  assert.equal(hitInnerC.parentContainer, outerC);

  const hitFloatRoot = findInCanvas(canvasTree, [floatContainer], floatContainer.id);
  assert.equal(hitFloatRoot.scope, 'float');
  assert.equal(hitFloatRoot.floatRoot, floatContainer);
  assert.equal(hitFloatRoot.parentContainer, null);

  const hitFloatChild = findInCanvas(canvasTree, [floatContainer], fLeaf.id);
  assert.equal(hitFloatChild.scope, 'float');
  assert.equal(hitFloatChild.floatRoot, floatContainer);
  assert.equal(hitFloatChild.parentContainer, floatSub);

  // updateNode / updateCanvas invariants:
  // 1. Removing one leaf of a split inside a container collapses the split inside that container
  const step1 = updateCanvas(canvasTree, [floatContainer], t1.id, () => null);
  const innerAfter1 = findInCanvas(step1.tree, step1.floats, innerC.id).node;
  assert.equal(innerAfter1.child.id, t2.id);

  // 2. Removing the LAST child of a container keeps the container alive with child: null!
  const step2 = updateCanvas(step1.tree, step1.floats, t2.id, () => null);
  const innerAfter2 = findInCanvas(step2.tree, step2.floats, innerC.id).node;
  assert.equal(isContainer(innerAfter2), true);
  assert.equal(innerAfter2.child, null);

  // 3. Removing the ONLY child inside a floating sub-container keeps floating sub-container alive with child: null!
  const step3 = updateCanvas(step2.tree, step2.floats, fLeaf.id, () => null);
  const floatSubAfter3 = findInCanvas(step3.tree, step3.floats, floatSub.id).node;
  assert.equal(floatSubAfter3.child, null);
  assert.equal(step3.floats[0].x, 40);

  // 4. Ungrouping inner container replaces it in-place with its child
  const ungrouped = updateCanvas(canvasTree, [floatContainer], innerC.id, n => n.child);
  const outerAfterUngroup = findInCanvas(ungrouped.tree, ungrouped.floats, outerC.id).node;
  assert.equal(outerAfterUngroup.child.axis, 'x');
  assert.equal(outerAfterUngroup.child.a.id, t1.id);

  // 5. Removing top-level floating container removes it from floats
  const removedFloat = updateCanvas(canvasTree, [floatContainer, emptyFloatContainer], floatContainer.id, () => null);
  assert.deepEqual(removedFloat.floats.map(f => f.id), [emptyFloatContainer.id]);

  // 6. Splitting a leaf inside a floating container preserves float geometry
  const extraLeaf = leaf('htop');
  const splitFloat = updateCanvas(canvasTree, [floatContainer], fLeaf.id, n => split('y', 0.5, n, extraLeaf));
  assert.equal(splitFloat.floats[0].w, 500);
  assert.equal(splitFloat.floats[0].child.child.axis, 'y');
  assert.equal(splitFloat.floats[0].child.child.b.id, extraLeaf.id);

  // copyCanvas deep-copies nested canvas & floating containers with fresh IDs and preserves focused/zoomed
  cModel.focused = fLeaf.id;
  cModel.zoomed = t2.id;
  const copied = copyCanvas(cModel, '容器副本');
  assert.equal(valid(copied.tree), true);
  assert.equal(validFloat(copied.floats[0]), true);
  assert.equal(copied.tree.a.title, '外层容器');
  assert.equal(copied.tree.a.child.title, '子容器');
  assert.equal(copied.floats[0].title, '浮动容器');
  assert.equal(copied.floats[0].child.title, '浮动子容器');
  assert.notEqual(copied.tree.a.id, outerC.id);
  assert.notEqual(copied.tree.a.child.id, innerC.id);
  assert.notEqual(copied.floats[0].id, floatContainer.id);
  assert.notEqual(copied.floats[0].child.child.id, fLeaf.id);
  assert.equal(copied.focused, copied.floats[0].child.child.id);
  assert.equal(copied.zoomed, copied.tree.a.child.child.b.id);
  assert.deepEqual(copied.tree.a.child.child.b.params, {path: '/srv'});
  assert.notEqual(copied.tree.a.child.child.b.params, t2.params);

  // Workspace restore & upgrade with nested containers + legacy fileTarget inside container
  const storage = new Map();
  globalThis.localStorage = {getItem: k => storage.get(k) ?? null, setItem: (k, v) => storage.set(k, v)};
  for (const k of Object.keys(presets)) delete presets[k];
  presets.fallback = ['默认布局', 'overview', () => leaf('empty')];

  const legacyNestedLeaf = {id: 'pNestLeg1', type: 'files', folded: false, fileTarget: {path: '/inside.txt'}};
  const legacyC = {id: 'pNestC1', type: 'container', title: '嵌套区', folded: false, child: legacyNestedLeaf};
  const missingChildC = {id: 'pNoChild1', type: 'container', folded: false, x: 10, y: 10, w: 300, h: 200};
  const cTab = makeTab([makeCanvas('嵌套工作区', legacyC, 'overview', [missingChildC])]);
  storeWorkspace({tabs: [cTab], activeTab: cTab.id, knownPresets: ['fallback']});
  const restoredC = loadWorkspace();
  assert.equal(restoredC.tabs[0].canvases[0].name, '嵌套工作区');
  assert.equal(restoredC.tabs[0].canvases[0].tree.title, '嵌套区');
  assert.deepEqual(restoredC.tabs[0].canvases[0].tree.child.params, {path: '/inside.txt'});
  assert.equal(restoredC.tabs[0].canvases[0].tree.child.fileTarget, undefined);
  assert.equal(restoredC.tabs[0].canvases[0].floats[0].child, null);

  // Duplicate ID inside nested container rejected on restore
  const dupChild = {...leaf('empty'), id: legacyC.id};
  const dupContainer = {id: 'pDupOut1', type: 'container', folded: false, child: dupChild};
  const badTab = makeTab([makeCanvas('重复嵌套ID', legacyC, 'overview', [{...dupContainer, x: 0, y: 0, w: 300, h: 200}])]);
  storeWorkspace({tabs: [badTab], activeTab: badTab.id, knownPresets: ['fallback']});
  assert.equal(loadWorkspace().tabs[0].canvases[0].name, '默认布局');
}
console.log('PASS: container model, nesting, forest primitives, update invariants, copyCanvas & restore');

// --- Shift D&D Z-order hit-testing & 1s container header hover state machine ---
{
  assert.equal(CONTAINER_HOVER_MS, 1000);

  // Deterministic fake timer harness
  let now = 0;
  let nextTimerId = 1;
  const timers = new Map();
  const fakeSetTimer = (fn, delay) => {
    const id = nextTimerId++;
    timers.set(id, {fn, runAt: now + delay});
    return id;
  };
  const fakeClearTimer = id => { timers.delete(id); };
  function advance(ms) {
    now += ms;
    while (true) {
      const due = [...timers.entries()].filter(([, t]) => t.runAt <= now).sort((a, b) => a[1].runAt - b[1].runAt);
      if (!due.length) break;
      const [id, task] = due[0];
      timers.delete(id);
      task.fn();
    }
  }

  const mkRect = (left, top, width, height) => ({left, top, width, height, right: left + width, bottom: top + height});

  // Layout geometry:
  // Canvas tree: split x between outerC (0..600, 0..400) and emptyC (600..900, 0..400)
  // outerC header: (0..600, 0..36)
  // outerC contains nested innerC (10..590, 42..390) with header (10..590, 42..78)
  // innerC contains split x: leafA (20..295, 84..380) and leafB (305..580, 84..380)
  // emptyC header: (600..900, 0..36), emptyC body: (600..900, 36..400)
  // Floats:
  //   draggedWin (type: container containing draggedChild)
  //   floatLow (empty floating container at 500..760, 150..350, z=2)
  //   floatHigh (floating container with fLeaf1 at 520..780, 170..370, z=5, pinned=true)
  //   floatFolded (folded floating container at 520..780, 170..208, z=99, pinned=true)
  const leafA = leaf('terminal');
  const leafB = leaf('files');
  const innerC = container(split('x', 0.5, leafA, leafB), '内层');
  const outerC = container(innerC, '外层');
  const emptyC = container(null, '空容器');
  const tree = split('x', 0.66, outerC, emptyC);

  const draggedChild = leaf('htop');
  const draggedWin = {...container(draggedChild, '拖动中'), x: 0, y: 0, w: 300, h: 200, z: 100};
  const floatLow = {...container(null, '低层浮动容器'), x: 500, y: 150, w: 260, h: 200, pinned: false, z: 2};
  const fLeaf1 = leaf('network');
  const floatSubC = container(fLeaf1, '浮动内嵌容器');
  const floatHigh = {...container(floatSubC, '高层浮动容器'), x: 520, y: 170, w: 260, h: 200, pinned: true, z: 5};
  const floatFolded = {...container(null, '折叠浮动容器'), x: 520, y: 170, w: 260, h: 38, folded: true, pinned: true, z: 99};
  const floats = [draggedWin, floatLow, floatHigh, floatFolded];

  const rects = new Map([
    [outerC.id, mkRect(0, 0, 600, 400)],
    [innerC.id, mkRect(10, 42, 580, 348)],
    [leafA.id, mkRect(20, 84, 275, 296)],
    [leafB.id, mkRect(305, 84, 275, 296)],
    [emptyC.id, mkRect(600, 0, 300, 400)],
    [draggedWin.id, mkRect(0, 0, 300, 200)],
    [draggedChild.id, mkRect(10, 40, 280, 150)],
    [floatLow.id, mkRect(500, 150, 260, 200)],
    [floatHigh.id, mkRect(520, 170, 260, 200)],
    [floatSubC.id, mkRect(528, 210, 244, 152)],
    [fLeaf1.id, mkRect(536, 250, 228, 104)],
    [floatFolded.id, mkRect(520, 170, 260, 38)],
  ]);
  const headRects = new Map([
    [outerC.id, mkRect(0, 0, 600, 36)],
    [innerC.id, mkRect(10, 42, 580, 36)],
    [emptyC.id, mkRect(600, 0, 300, 36)],
    [floatLow.id, mkRect(500, 150, 260, 36)],
    [floatHigh.id, mkRect(520, 170, 260, 36)],
    [floatSubC.id, mkRect(528, 210, 244, 36)],
  ]);
  const bodyRects = new Map([
    [emptyC.id, mkRect(600, 36, 300, 364)],
    [floatLow.id, mkRect(500, 186, 260, 164)],
  ]);

  const baseArgs = {
    draggedNode: draggedWin,
    tree,
    floats,
    getRect: id => rects.get(id) || null,
    getHeadRect: id => headRects.get(id) || null,
    getBodyRect: id => bodyRects.get(id) || null,
    getCanvasRect: () => mkRect(0, 0, 900, 400),
  };

  // 1. Default interior hit-test + cycle guard (draggedWin & draggedChild ignored!)
  const hitLeafA = resolveDockTarget({...baseArgs, x: 60, y: 200});
  assert.equal(hitLeafA.targetId, leafA.id);
  assert.equal(hitLeafA.zone, 'left');
  assert.equal(hitLeafA.targetIsContainer, false);

  // 2. Empty canvas container body -> 'into' zone using bodyRect
  const hitEmptyBody = resolveDockTarget({...baseArgs, x: 820, y: 200});
  assert.equal(hitEmptyBody.targetId, emptyC.id);
  assert.equal(hitEmptyBody.zone, 'into');
  assert.deepEqual(hitEmptyBody.rect, bodyRects.get(emptyC.id));

  // 3. Z-order aware hit-testing: floatFolded skipped, floatHigh (pinned z=5) beats floatLow (z=2) & canvas!
  const hitFloatHighLeaf = resolveDockTarget({...baseArgs, x: 650, y: 300});
  assert.equal(hitFloatHighLeaf.targetId, fLeaf1.id);
  assert.equal(hitFloatHighLeaf.zone, 'center');

  // Overlap region covered only by floatLow (not floatHigh) hits floatLow with 'into'
  const hitFloatLow = resolveDockTarget({...baseArgs, x: 510, y: 200});
  assert.equal(hitFloatLow.targetId, floatLow.id);
  assert.equal(hitFloatLow.zone, 'into');

  // 4. Hover state machine: <1s stays interior; >=1s locks outer container across entire rect; leaving rect unlocks!
  const states = [];
  const ctrl = createContainerHoverController({
    hoverMs: CONTAINER_HOVER_MS,
    setTimer: fakeSetTimer,
    clearTimer: fakeClearTimer,
    onStateChange: s => states.push(s),
  });

  // Move onto outerC header at t=0 -> arms outerC, no dock target yet
  ctrl.update({...baseArgs, x: 200, y: 18, shift: true});
  assert.equal(ctrl.getState().armingId, outerC.id);
  assert.equal(ctrl.getState().outerLockId, null);

  // Wait 999ms (< 1s) -> still arming, NOT locked!
  advance(999);
  assert.equal(ctrl.getState().armingId, outerC.id);
  assert.equal(ctrl.getState().outerLockId, null);

  // Move down onto leafA before 1s elapses -> cancels arming, targets leafA!
  ctrl.update({...baseArgs, x: 60, y: 200, shift: true});
  assert.equal(ctrl.getState().armingId, null);
  assert.equal(ctrl.getState().outerLockId, null);
  assert.equal(ctrl.getState().hit.targetId, leafA.id);
  advance(2000);
  assert.equal(ctrl.getState().outerLockId, null, 'cancelled timer must never fire later');

  // Move back onto outerC header and hold for full 1000ms -> locks outerC!
  ctrl.update({...baseArgs, x: 300, y: 18, shift: true});
  assert.equal(ctrl.getState().armingId, outerC.id);
  advance(1000);
  assert.equal(ctrl.getState().armingId, null);
  assert.equal(ctrl.getState().outerLockId, outerC.id);
  assert.equal(ctrl.getState().hit.targetId, outerC.id);
  assert.equal(ctrl.getState().hit.zone, 'top');
  assert.equal(ctrl.getState().hit.targetIsContainer, true);
  assert.equal(ctrl.getState().hit.outerLocked, true);

  // Move pointer into center of outerC (directly over leafA/leafB) -> STAYS locked on outerC!
  ctrl.update({...baseArgs, x: 300, y: 200, shift: true});
  assert.equal(ctrl.getState().outerLockId, outerC.id);
  assert.equal(ctrl.getState().hit.targetId, outerC.id);
  assert.equal(ctrl.getState().hit.zone, 'center');

  // Move pointer to left edge inside outerC (over leafA) -> STAYS locked on outerC!
  ctrl.update({...baseArgs, x: 40, y: 200, shift: true});
  assert.equal(ctrl.getState().outerLockId, outerC.id);
  assert.equal(ctrl.getState().hit.targetId, outerC.id);
  assert.equal(ctrl.getState().hit.zone, 'left');

  // Move pointer OUTSIDE outerC's bounding rect (onto emptyC at x=820) -> IMMEDIATELY unlocks!
  ctrl.update({...baseArgs, x: 820, y: 200, shift: true});
  assert.equal(ctrl.getState().outerLockId, null);
  assert.equal(ctrl.getState().hit.targetId, emptyC.id);
  assert.equal(ctrl.getState().hit.zone, 'into');

  // Move back inside outerC over leafA -> default interior interaction restored!
  ctrl.update({...baseArgs, x: 60, y: 200, shift: true});
  assert.equal(ctrl.getState().outerLockId, null);
  assert.equal(ctrl.getState().hit.targetId, leafA.id);

  // 5. Nested container ("套娃"): hover innerC's header for 1s locks innerC, NOT outerC!
  ctrl.update({...baseArgs, x: 200, y: 60, shift: true});
  assert.equal(ctrl.getState().armingId, innerC.id);
  advance(1000);
  assert.equal(ctrl.getState().outerLockId, innerC.id);
  assert.equal(ctrl.getState().hit.targetId, innerC.id);
  assert.equal(ctrl.getState().hit.outerLocked, true);
  // Move inside innerC (over leafA) -> stays locked on innerC
  ctrl.update({...baseArgs, x: 300, y: 215, shift: true});
  assert.equal(ctrl.getState().outerLockId, innerC.id);
  assert.equal(ctrl.getState().hit.targetId, innerC.id);
  assert.equal(ctrl.getState().hit.zone, 'center');
  // Leave innerC's rect (move onto outerC's header at y=18) -> unlocks innerC and starts arming outerC!
  ctrl.update({...baseArgs, x: 300, y: 18, shift: true});
  assert.equal(ctrl.getState().outerLockId, null);
  assert.equal(ctrl.getState().armingId, outerC.id);

  // 6. Releasing Shift while arming resets cleanly and cancels timer
  ctrl.update({...baseArgs, x: 300, y: 18, shift: false});
  assert.equal(ctrl.getState().armingId, null);
  assert.equal(ctrl.getState().outerLockId, null);
  assert.equal(ctrl.getState().hit, null);
  advance(2000);
  assert.equal(ctrl.getState().outerLockId, null);

  // 7. Empty container header: <1s stays 'into' while arming; >=1s switches to 5-zone container mode!
  ctrl.update({...baseArgs, x: 750, y: 18, shift: true});
  assert.equal(ctrl.getState().armingId, emptyC.id);
  assert.equal(ctrl.getState().hit.targetId, emptyC.id);
  assert.equal(ctrl.getState().hit.zone, 'into');
  advance(1000);
  assert.equal(ctrl.getState().outerLockId, emptyC.id);
  assert.equal(ctrl.getState().hit.targetId, emptyC.id);
  assert.equal(ctrl.getState().hit.zone, 'top');
  assert.equal(ctrl.getState().hit.outerLocked, true);
  // Release Shift while locked -> resets immediately
  ctrl.update({...baseArgs, x: 750, y: 18, shift: false});
  assert.equal(ctrl.getState().outerLockId, null);

  // 8. Top-level float container header does NOT arm outer lock,
  //    but nested container inside floatHigh (floatSubC) DOES arm & lock!
  ctrl.update({...baseArgs, x: 650, y: 188, shift: true});
  assert.equal(ctrl.getState().armingId, null, 'top-level float container header cannot arm outer split');
  ctrl.update({...baseArgs, x: 650, y: 228, shift: true});
  assert.equal(ctrl.getState().armingId, floatSubC.id, 'nested container inside float arms outer split');
  advance(1000);
  assert.equal(ctrl.getState().outerLockId, floatSubC.id);
  assert.equal(ctrl.getState().hit.targetId, floatSubC.id);
  assert.equal(ctrl.getState().hit.outerLocked, true);
  ctrl.reset();
}
console.log('PASS: Shift D&D Z-order hit-testing, cycle guard, and 1s container header hover state machine');
