const MIN_W = 240;
const MIN_H = 140;
const DRAG_THRESHOLD = 4;
const DETACH_THRESHOLD = 8;

const ZONE_LABELS = {
  left: '向左拆分',
  right: '向右拆分',
  top: '向上拆分',
  bottom: '向下拆分',
  center: '互换窗口内容',
  canvas: '停靠到画布',
};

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

function renderDockOverlay(overlayEl, rect, zone) {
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

  const badge = '<div class="dock-badge">' + (ZONE_LABELS[zone] || '') + '</div>';
  if (zone === 'canvas') {
    overlayEl.innerHTML =
      '<svg viewBox="0 0 100 100" preserveAspectRatio="none">' +
      '<rect class="dock-zone active" x="0" y="0" width="100" height="100"/>' +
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
}) {
  let activeDrag = null;

  function hitTestDock(clientX, clientY) {
    const panes = canvasEl.querySelectorAll('.pane[data-pane]');
    for (const el of panes) {
      if (el.classList.contains('floating-pane')) continue;
      const rect = el.getBoundingClientRect();
      if (clientX >= rect.left && clientX <= rect.right && clientY >= rect.top && clientY <= rect.bottom) {
        const zone = computeZone(clientX, clientY, rect);
        if (zone) return { targetId: el.dataset.pane, rect, zone };
      }
    }
    if (!getTree()) {
      const rect = canvasEl.getBoundingClientRect();
      if (clientX >= rect.left && clientX <= rect.right && clientY >= rect.top && clientY <= rect.bottom) {
        return { targetId: null, rect, zone: 'canvas' };
      }
    }
    return null;
  }

  function updateDockPreview() {
    if (!activeDrag || !activeDrag.started) return;
    const { el, shift, lastX, lastY } = activeDrag;
    if (shift) {
      const hit = hitTestDock(lastX, lastY);
      activeDrag.dock = hit;
      el.classList.add('dock-preview');
      renderDockOverlay(overlayEl, hit?.rect, hit?.zone);
    } else {
      activeDrag.dock = null;
      el.classList.remove('dock-preview');
      renderDockOverlay(overlayEl, null, null);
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

      document.body.classList.remove('window-dragging');
      el.classList.remove('dragging', 'dock-preview');
      el.style.zIndex = prevZ;
      renderDockOverlay(overlayEl, null, null);

      if (!wasStarted) return;
      if (e?.type === 'pointerup' && drag.shift && dock) {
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

  // Handle drag on floating pane headers and resize handles
  layerEl.addEventListener('pointerdown', e => {
    if (e.button !== 0) return;
    const paneEl = e.target.closest('.floating-pane[data-pane]');
    if (!paneEl) return;
    const win = getFloats().find(f => f.id === paneEl.dataset.pane);
    if (!win) return;

    const handle = e.target.closest('.resize-handle[data-dir]');
    if (handle) {
      startFloatResize(win, paneEl, handle.dataset.dir, e);
      return;
    }

    const head = e.target.closest('.pane-head');
    if (head && !e.target.closest('button')) {
      e.preventDefault();
      onFocusFloat(win.id);
      startFloatDrag(win, paneEl, e.clientX, e.clientY, e.shiftKey, false);
    }
  });

  // Handle drag-out from docked canvas pane headers
  canvasEl.addEventListener('pointerdown', e => {
    if (e.button !== 0 || isZoomed()) return;
    const head = e.target.closest('.pane-head');
    if (!head || e.target.closest('button')) return;
    const paneEl = head.closest('.pane[data-pane]');
    if (!paneEl || paneEl.classList.contains('floating-pane')) return;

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
  });

  return {
    ensureHandles(el) {
      if (el.querySelector('.resize-handle')) return;
      for (const dir of ['n', 's', 'e', 'w', 'ne', 'nw', 'se', 'sw']) {
        const h = document.createElement('div');
        h.className = 'resize-handle ' + dir;
        h.dataset.dir = dir;
        el.append(h);
      }
    },
    removeHandles(el) {
      for (const h of el.querySelectorAll('.resize-handle')) h.remove();
    },
  };
}
