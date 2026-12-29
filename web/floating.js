import {isContainer, containsNode} from './model.js';

const MIN_W = 240;
const MIN_H = 140;
const DRAG_THRESHOLD = 4;
const DETACH_THRESHOLD = 8;
export const CONTAINER_HOVER_MS = 1000;

const ZONE_LABELS = {
  left: '向左拆分',
  right: '向右拆分',
  top: '向上拆分',
  bottom: '向下拆分',
  center: '互换窗口内容',
  canvas: '停靠到画布',
  into: '放入容器',
};

const CONTAINER_ZONE_LABELS = {
  left: '向左拆分（容器）',
  right: '向右拆分（容器）',
  top: '向上拆分（容器）',
  bottom: '向下拆分（容器）',
  center: '与容器互换',
  into: '放入容器',
};

function pointInRect(x, y, rect) {
  return !!(rect && rect.width > 0 && rect.height > 0 && x >= rect.left && x <= rect.right && y >= rect.top && y <= rect.bottom);
}

export function computeZMap(floats) {
  const unpinned = floats.filter(f => !f.pinned).sort((a, b) => (a.z || 0) - (b.z || 0));
  const pinned = floats.filter(f => f.pinned).sort((a, b) => (a.z || 0) - (b.z || 0));
  const map = new Map();
  unpinned.forEach((f, i) => map.set(f.id, 10 + i));
  pinned.forEach((f, i) => map.set(f.id, 1010 + i));
  return map;
}

export function normalizeZ(floats) {
  let max = 0;
  for (const f of floats) if (typeof f.z === 'number' && f.z > max) max = f.z;
  if (max > 100000) {
    const sorted = [...floats].sort((a, b) => (a.z || 0) - (b.z || 0));
    sorted.forEach((f, i) => { f.z = i + 1; });
    return sorted.length;
  }
  return max;
}

export function nextFloatRect(floats, canvasRect) {
  const cw = Math.max(360, canvasRect?.width || window.innerWidth - 20);
  const ch = Math.max(260, canvasRect?.height || window.innerHeight - 80);
  const w = Math.round(Math.min(Math.max(460, cw * 0.46), Math.max(MIN_W, cw - 36)));
  const h = Math.round(Math.min(Math.max(340, ch * 0.56), Math.max(MIN_H, ch - 36)));
  const step = 28;
  const slot = floats.length % 7;
  const baseX = Math.max(12, Math.round((cw - w) / 2) - 48 + slot * step);
  const baseY = Math.max(12, Math.round((ch - h) / 2) - 48 + slot * step);
  const x = Math.max(8, Math.min(cw - w - 8, baseX));
  const y = Math.max(8, Math.min(ch - Math.min(h, 120) - 8, baseY));
  return { x, y, w, h };
}

export function clampFloatRect(win, canvasRect) {
  const cw = Math.max(300, canvasRect?.width || window.innerWidth);
  const ch = Math.max(200, canvasRect?.height || window.innerHeight - 80);
  win.w = Math.round(Math.max(MIN_W, Math.min(win.w, cw)));
  win.h = Math.round(Math.max(MIN_H, Math.min(win.h, ch)));
  win.x = Math.round(Math.max(-win.w + 96, Math.min(cw - 96, win.x)));
  win.y = Math.round(Math.max(0, Math.min(ch - 40, win.y)));
  return win;
}

export function computeZone(clientX, clientY, rect) {
  if (!rect || rect.width <= 0 || rect.height <= 0) return null;
  const rx = (clientX - rect.left) / rect.width;
  const ry = (clientY - rect.top) / rect.height;
  if (rx < 0 || rx > 1 || ry < 0 || ry > 1) return null;
  const dx = rx - 0.5;
  const dy = ry - 0.5;
  if (Math.abs(dx) <= 0.22 && Math.abs(dy) <= 0.22) return 'center';
  if (Math.abs(dx) > Math.abs(dy)) return dx < 0 ? 'left' : 'right';
  return dy < 0 ? 'top' : 'bottom';
}

export function hitTestSubtree(node, {
  x, y, draggedNode, outerLockId, inParentTree, getRect, getHeadRect, getBodyRect,
}) {
  if (!node) return null;
  if (draggedNode && containsNode(draggedNode, node.id)) return null;

  if (node.axis) {
    if (node.folded) return null;
    return hitTestSubtree(node.a, { x, y, draggedNode, outerLockId, inParentTree, getRect, getHeadRect, getBodyRect })
      || hitTestSubtree(node.b, { x, y, draggedNode, outerLockId, inParentTree, getRect, getHeadRect, getBodyRect });
  }

  const rect = getRect?.(node.id);
  if (!pointInRect(x, y, rect)) return null;

  if (isContainer(node)) {
    if (outerLockId === node.id && inParentTree) {
      const zone = computeZone(x, y, rect);
      return {
        targetId: node.id,
        rect,
        zone,
        targetIsContainer: true,
        outerLocked: true,
        hoverHeaderId: null,
      };
    }

    const headRect = getHeadRect?.(node.id);
    const onOwnHead = !!(inParentTree && pointInRect(x, y, headRect));

    if (node.folded) {
      if (!inParentTree) return null;
      const zone = computeZone(x, y, rect);
      return {
        targetId: node.id,
        rect,
        zone,
        targetIsContainer: true,
        outerLocked: false,
        hoverHeaderId: null,
      };
    }

    if (!node.child) {
      const bodyRect = getBodyRect?.(node.id);
      const overlayRect = (bodyRect && bodyRect.width > 0 && bodyRect.height > 0) ? bodyRect : rect;
      return {
        targetId: node.id,
        rect: overlayRect,
        zone: 'into',
        targetIsContainer: true,
        outerLocked: false,
        hoverHeaderId: onOwnHead ? node.id : null,
      };
    }

    const inner = hitTestSubtree(node.child, {
      x, y, draggedNode, outerLockId, inParentTree: true, getRect, getHeadRect, getBodyRect,
    });
    if (inner) return inner;

    return {
      targetId: null,
      rect: null,
      zone: null,
      targetIsContainer: false,
      outerLocked: false,
      hoverHeaderId: onOwnHead ? node.id : null,
    };
  }

  if (!inParentTree) return null;
  const zone = computeZone(x, y, rect);
  return {
    targetId: node.id,
    rect,
    zone,
    targetIsContainer: false,
    outerLocked: false,
    hoverHeaderId: null,
  };
}

export function resolveDockTarget({
  x, y, draggedNode, tree, floats = [], outerLockId = null,
  getRect, getHeadRect, getBodyRect, getCanvasRect,
}) {
  const zMap = computeZMap(floats);
  const sortedFloats = [...floats].sort((a, b) => (zMap.get(b.id) || 0) - (zMap.get(a.id) || 0));

  for (const f of sortedFloats) {
    if (draggedNode && containsNode(draggedNode, f.id)) continue;
    if (!isContainer(f) || f.folded) continue;
    const hit = hitTestSubtree(f, {
      x, y, draggedNode, outerLockId, inParentTree: false, getRect, getHeadRect, getBodyRect,
    });
    if (hit) return hit;
  }

  if (tree) {
    return hitTestSubtree(tree, {
      x, y, draggedNode, outerLockId, inParentTree: true, getRect, getHeadRect, getBodyRect,
    });
  }

  const canvasRect = getCanvasRect?.();
  if (pointInRect(x, y, canvasRect)) {
    return {
      targetId: null,
      rect: canvasRect,
      zone: 'canvas',
      targetIsContainer: false,
      outerLocked: false,
      hoverHeaderId: null,
    };
  }

  return null;
}

export function createContainerHoverController({
  hoverMs = CONTAINER_HOVER_MS,
  setTimer = setTimeout,
  clearTimer = clearTimeout,
  onStateChange,
} = {}) {
  let armingId = null;
  let outerLockId = null;
  let timer = null;
  let lastArgs = null;
  let lastHit = null;

  function clearArming() {
    if (timer !== null) {
      clearTimer(timer);
      timer = null;
    }
    armingId = null;
  }

  function reset() {
    const hadState = armingId !== null || outerLockId !== null || lastHit !== null;
    clearArming();
    outerLockId = null;
    lastArgs = null;
    lastHit = null;
    if (hadState) onStateChange?.({ armingId: null, outerLockId: null, hit: null });
  }

  function update(args) {
    if (!args || !args.shift) {
      reset();
      return null;
    }
    lastArgs = args;
    const { x, y, getRect } = args;

    if (outerLockId && !pointInRect(x, y, getRect?.(outerLockId))) {
      outerLockId = null;
    }

    let hit = resolveDockTarget({ ...args, outerLockId });

    if (outerLockId && (!hit || hit.targetId !== outerLockId || !hit.outerLocked)) {
      outerLockId = null;
      if (!hit) hit = resolveDockTarget({ ...args, outerLockId: null });
    }

    if (outerLockId) {
      clearArming();
    } else if (hit?.hoverHeaderId) {
      if (armingId !== hit.hoverHeaderId) {
        clearArming();
        const targetId = hit.hoverHeaderId;
        armingId = targetId;
        timer = setTimer(() => {
          timer = null;
          if (armingId !== targetId || !lastArgs?.shift) return;
          armingId = null;
          outerLockId = targetId;
          const lockedHit = resolveDockTarget({ ...lastArgs, outerLockId });
          if (!lockedHit || lockedHit.targetId !== outerLockId || !lockedHit.outerLocked) {
            outerLockId = null;
          }
          lastHit = outerLockId ? lockedHit : resolveDockTarget({ ...lastArgs, outerLockId: null });
          onStateChange?.({ armingId, outerLockId, hit: lastHit });
        }, hoverMs);
      }
    } else {
      clearArming();
    }

    lastHit = hit;
    onStateChange?.({ armingId, outerLockId, hit });
    return hit;
  }

  return {
    update,
    reset,
    getState: () => ({ armingId, outerLockId, hit: lastHit }),
  };
}

function renderDockOverlay(overlayEl, hit) {
  const rect = hit?.rect;
  const zone = hit?.zone;
  if (!rect || !zone) {
    overlayEl.hidden = true;
    overlayEl.replaceChildren();
    return;
  }
  overlayEl.style.left = rect.left + 'px';
  overlayEl.style.top = rect.top + 'px';
  overlayEl.style.width = rect.width + 'px';
  overlayEl.style.height = rect.height + 'px';
  overlayEl.hidden = false;

  const label = (hit.targetIsContainer ? CONTAINER_ZONE_LABELS[zone] : ZONE_LABELS[zone]) || ZONE_LABELS[zone] || '';
  const badge = '<div class="dock-badge">' + label + '</div>';
  if (zone === 'canvas' || zone === 'into') {
    overlayEl.innerHTML =
      '<svg viewBox="0 0 100 100" preserveAspectRatio="none">' +
      '<rect class="dock-zone active' + (zone === 'into' ? ' dock-into' : '') + '" x="0" y="0" width="100" height="100"/>' +
      '</svg>' + badge;
    return;
  }
  const cls = name => 'dock-zone' + (zone === name ? ' active' : '');
  overlayEl.innerHTML =
    '<svg viewBox="0 0 100 100" preserveAspectRatio="none">' +
    '<polygon class="' + cls('top') + '" points="0,0 100,0 72,28 28,28"/>' +
    '<polygon class="' + cls('bottom') + '" points="28,72 72,72 100,100 0,100"/>' +
    '<polygon class="' + cls('left') + '" points="0,0 28,28 28,72 0,100"/>' +
    '<polygon class="' + cls('right') + '" points="72,28 100,0 100,100 72,72"/>' +
    '<rect class="' + cls('center') + '" x="28" y="28" width="44" height="44"/>' +
    '</svg>' + badge;
}

export function createFloatingController({
  canvasEl,
  layerEl,
  overlayEl,
  getTree,
  getFloats,
  getPaneEl,
  isZoomed,
  onFocusFloat,
  onResize,
  onPersist,
  onDragOut,
  onDock,
  hoverMs = CONTAINER_HOVER_MS,
}) {
  let activeDrag = null;
  let armingHeadEl = null;
  let lockedPaneEl = null;

  function syncHoverVisuals(armingId, outerLockId) {
    const nextArmingHead = armingId ? getPaneEl(armingId)?.querySelector(':scope > .pane-head') || null : null;
    if (armingHeadEl && armingHeadEl !== nextArmingHead) {
      armingHeadEl.classList.remove('container-outer-arming');
      armingHeadEl.style.removeProperty('--container-hover-ms');
    }
    if (nextArmingHead && nextArmingHead !== armingHeadEl) {
      nextArmingHead.style.setProperty('--container-hover-ms', hoverMs + 'ms');
      nextArmingHead.classList.add('container-outer-arming');
    }
    armingHeadEl = nextArmingHead;

    const nextLockedPane = outerLockId ? getPaneEl(outerLockId) || null : null;
    if (lockedPaneEl && lockedPaneEl !== nextLockedPane) {
      lockedPaneEl.classList.remove('container-outer-locked');
    }
    if (nextLockedPane && nextLockedPane !== lockedPaneEl) {
      nextLockedPane.classList.add('container-outer-locked');
    }
    lockedPaneEl = nextLockedPane;
  }

  const hoverCtrl = createContainerHoverController({
    hoverMs,
    onStateChange({ armingId, outerLockId, hit }) {
      syncHoverVisuals(armingId, outerLockId);
      if (activeDrag && activeDrag.started) {
        activeDrag.dock = hit?.zone ? hit : null;
        renderDockOverlay(overlayEl, activeDrag.dock);
      } else {
        renderDockOverlay(overlayEl, null);
      }
    },
  });

  const getRect = id => getPaneEl(id)?.getBoundingClientRect() || null;
  const getHeadRect = id => getPaneEl(id)?.querySelector(':scope > .pane-head')?.getBoundingClientRect() || null;
  const getBodyRect = id => getPaneEl(id)?.querySelector(':scope > .pane-body')?.getBoundingClientRect() || null;
  const getCanvasRect = () => canvasEl.getBoundingClientRect();

  function updateDockPreview() {
    if (!activeDrag || !activeDrag.started) return;
    const { win, el, shift, lastX, lastY } = activeDrag;
    if (shift) {
      el.classList.add('dock-preview');
      hoverCtrl.update({
        x: lastX,
        y: lastY,
        shift: true,
        draggedNode: win,
        tree: getTree(),
        floats: getFloats(),
        getRect,
        getHeadRect,
        getBodyRect,
        getCanvasRect,
      });
    } else {
      activeDrag.dock = null;
      el.classList.remove('dock-preview');
      hoverCtrl.reset();
      renderDockOverlay(overlayEl, null);
    }
  }

  function startFloatDrag(win, el, startX, startY, initialShift = false, alreadyStarted = false) {
    const layerRect = layerEl.getBoundingClientRect();
    const origX = win.x;
    const origY = win.y;
    const prevZ = el.style.zIndex;

    const drag = {
      win,
      el,
      startX,
      startY,
      lastX: startX,
      lastY: startY,
      shift: initialShift,
      started: alreadyStarted,
      dock: null,
    };
    activeDrag = drag;

    if (alreadyStarted) {
      document.body.classList.add('window-dragging');
      el.classList.add('dragging');
      el.style.zIndex = '3000';
      updateDockPreview();
    }

    function onMove(e) {
      drag.lastX = e.clientX;
      drag.lastY = e.clientY;
      drag.shift = e.shiftKey;
      const dx = e.clientX - drag.startX;
      const dy = e.clientY - drag.startY;
      if (!drag.started) {
        if (Math.hypot(dx, dy) < DRAG_THRESHOLD) return;
        drag.started = true;
        document.body.classList.add('window-dragging');
        el.classList.add('dragging');
        el.style.zIndex = '3000';
      }
      win.x = origX + dx;
      win.y = origY + dy;
      clampFloatRect(win, layerRect);
      el.style.left = win.x + 'px';
      el.style.top = win.y + 'px';
      updateDockPreview();
    }

    function onKey(e) {
      if (e.key !== 'Shift') return;
      drag.shift = e.type === 'keydown';
      updateDockPreview();
    }

    function finish(e) {
      window.removeEventListener('pointermove', onMove, true);
      window.removeEventListener('pointerup', finish, true);
      window.removeEventListener('pointercancel', finish, true);
      window.removeEventListener('keydown', onKey, true);
      window.removeEventListener('keyup', onKey, true);

      const wasStarted = drag.started;
      const dock = drag.dock;
      activeDrag = null;

      hoverCtrl.reset();
      syncHoverVisuals(null, null);
      document.body.classList.remove('window-dragging');
      el.classList.remove('dragging', 'dock-preview');
      el.style.zIndex = prevZ;
      renderDockOverlay(overlayEl, null);

      if (!wasStarted) return;
      if (e?.type === 'pointerup' && drag.shift && dock && dock.zone && (dock.targetId || dock.zone === 'canvas')) {
        onDock(win.id, dock.targetId, dock.zone);
      } else {
        onPersist();
      }
    }

    window.addEventListener('pointermove', onMove, true);
    window.addEventListener('pointerup', finish, true);
    window.addEventListener('pointercancel', finish, true);
    window.addEventListener('keydown', onKey, true);
    window.addEventListener('keyup', onKey, true);
  }

  function startFloatResize(win, el, dir, e) {
    if (e.button !== 0 || win.folded) return;
    e.preventDefault();
    e.stopPropagation();
    onFocusFloat(win.id);

    const layerRect = layerEl.getBoundingClientRect();
    const startX = e.clientX;
    const startY = e.clientY;
    const orig = { x: win.x, y: win.y, w: win.w, h: win.h };
    document.body.classList.add('window-dragging');

    function onMove(ev) {
      const dx = ev.clientX - startX;
      const dy = ev.clientY - startY;
      let { x, y, w, h } = orig;

      if (dir.includes('e')) w = Math.max(MIN_W, orig.w + dx);
      if (dir.includes('s')) h = Math.max(MIN_H, orig.h + dy);
      if (dir.includes('w')) {
        const nw = Math.max(MIN_W, orig.w - dx);
        x = orig.x + (orig.w - nw);
        w = nw;
      }
      if (dir.includes('n')) {
        const nh = Math.max(MIN_H, orig.h - dy);
        y = Math.max(0, orig.y + (orig.h - nh));
        h = orig.y + orig.h - y;
        if (h < MIN_H) { h = MIN_H; y = orig.y + orig.h - MIN_H; }
      }

      win.x = Math.round(x);
      win.y = Math.round(Math.max(0, y));
      win.w = Math.round(Math.min(w, Math.max(MIN_W, layerRect.width)));
      win.h = Math.round(Math.min(h, Math.max(MIN_H, layerRect.height)));
      el.style.left = win.x + 'px';
      el.style.top = win.y + 'px';
      el.style.width = win.w + 'px';
      el.style.height = win.h + 'px';
      onResize(win.id);
    }

    function finish() {
      window.removeEventListener('pointermove', onMove, true);
      window.removeEventListener('pointerup', finish, true);
      window.removeEventListener('pointercancel', finish, true);
      document.body.classList.remove('window-dragging');
      onResize(win.id);
      onPersist();
    }

    window.addEventListener('pointermove', onMove, true);
    window.addEventListener('pointerup', finish, true);
    window.addEventListener('pointercancel', finish, true);
  }

  function startDetachGesture(paneEl, e) {
    const paneId = paneEl.dataset.pane;
    const startX = e.clientX;
    const startY = e.clientY;
    const paneRect = paneEl.getBoundingClientRect();
    const grabRatioX = Math.max(0.08, Math.min(0.92, (startX - paneRect.left) / Math.max(1, paneRect.width)));
    const grabOffsetY = Math.max(4, Math.min(34, startY - paneRect.top));

    function onMove(ev) {
      if (Math.hypot(ev.clientX - startX, ev.clientY - startY) < DETACH_THRESHOLD) return;
      cleanup();
      const win = onDragOut(paneId, ev.clientX, ev.clientY, paneRect, grabRatioX, grabOffsetY);
      if (!win) return;
      const newEl = getPaneEl(win.id);
      if (newEl) startFloatDrag(win, newEl, ev.clientX, ev.clientY, ev.shiftKey, true);
    }

    function cleanup() {
      window.removeEventListener('pointermove', onMove, true);
      window.removeEventListener('pointerup', cleanup, true);
      window.removeEventListener('pointercancel', cleanup, true);
    }

    window.addEventListener('pointermove', onMove, true);
    window.addEventListener('pointerup', cleanup, true);
    window.addEventListener('pointercancel', cleanup, true);
  }

  // Handle drag on floating pane headers, child detach inside floating containers, and resize handles
  layerEl.addEventListener('pointerdown', e => {
    if (e.button !== 0) return;
    const floatEl = e.target.closest('.floating-pane[data-pane]');
    if (!floatEl) return;
    const win = getFloats().find(f => f.id === floatEl.dataset.pane);
    if (!win) return;

    const handle = e.target.closest('.resize-handle[data-dir]');
    if (handle && handle.parentElement === floatEl) {
      startFloatResize(win, floatEl, handle.dataset.dir, e);
      return;
    }

    const head = e.target.closest('.pane-head');
    if (!head || e.target.closest('button')) return;
    const ownerPane = head.closest('.pane[data-pane]');
    if (!ownerPane) return;

    if (ownerPane === floatEl) {
      e.preventDefault();
      onFocusFloat(win.id);
      startFloatDrag(win, floatEl, e.clientX, e.clientY, e.shiftKey, false);
    } else {
      // Child pane (or nested sub-container) inside a floating container -> drag out to detach!
      onFocusFloat(ownerPane.dataset.pane);
      startDetachGesture(ownerPane, e);
    }
  });

  // Handle drag-out from docked canvas pane headers (leaves and containers alike)
  canvasEl.addEventListener('pointerdown', e => {
    if (e.button !== 0 || isZoomed()) return;
    const head = e.target.closest('.pane-head');
    if (!head || e.target.closest('button')) return;
    const paneEl = head.closest('.pane[data-pane]');
    if (!paneEl || paneEl.classList.contains('floating-pane')) return;
    startDetachGesture(paneEl, e);
  });

  return {
    ensureHandles(el) {
      if (el.querySelector(':scope > .resize-handle')) return;
      for (const dir of ['n', 's', 'e', 'w', 'ne', 'nw', 'se', 'sw']) {
        const h = document.createElement('div');
        h.className = 'resize-handle ' + dir;
        h.dataset.dir = dir;
        el.append(h);
      }
    },
    removeHandles(el) {
      for (const h of el.querySelectorAll(':scope > .resize-handle')) h.remove();
    },
  };
}
