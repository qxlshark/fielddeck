import assert from 'node:assert/strict';
import {createThemeManager, BUILTIN_THEMES, STORAGE_KEYS} from '../web/themes.js';
import {pluginHost} from '../web/plugin-host.js';

function createMockDom() {
  const headChildren = [];
  function makeNode(tag) {
    const node = {
      tagName: tag.toUpperCase(),
      id: '',
      rel: '',
      href: '',
      textContent: '',
      parentNode: null,
      onload: null,
      onerror: null,
      remove() {
        const idx = headChildren.indexOf(node);
        if (idx >= 0) headChildren.splice(idx, 1);
        node.parentNode = null;
      },
    };
    return node;
  }
  const head = {
    children: headChildren,
    append(node) {
      node.remove?.();
      headChildren.push(node);
      node.parentNode = head;
    },
    insertBefore(node, ref) {
      node.remove?.();
      const idx = headChildren.indexOf(ref);
      if (idx >= 0) headChildren.splice(idx, 0, node);
      else headChildren.push(node);
      node.parentNode = head;
    },
  };
  const frame = {id: 'frame'};
  const canvas = {id: 'canvas'};
  const floatingLayer = {id: 'floating-layer'};
  const doc = {
    head,
    documentElement: {dataset: {}},
    body: {tagName: 'BODY'},
    createElement: tag => makeNode(tag),
    getElementById: id => headChildren.find(n => n.id === id) || null,
    querySelector: sel => ({'.frame': frame, '#canvas': canvas, '#floating-layer': floatingLayer}[sel] || null),
  };
  return {doc, headChildren, frame, canvas, floatingLayer};
}

function createMemoryStorage(initial = {}) {
  const map = new Map(Object.entries(initial));
  return {
    getItem: k => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => map.set(k, String(v)),
    dump: () => Object.fromEntries(map),
  };
}

// 1. Legacy theme migration ('light' -> 'default-light', 'dark' -> 'default-dark')
{
  const {doc} = createMockDom();
  const storage = createMemoryStorage({[STORAGE_KEYS.theme]: 'light'});
  const events = [];
  const mgr = createThemeManager({doc, storage, raf: null, onChange: info => events.push(info)});
  const cur = mgr.init();
  assert.equal(cur.id, 'default-light');
  assert.equal(cur.scheme, 'light');
  assert.equal(doc.documentElement.dataset.theme, 'light');
  assert.equal(doc.documentElement.dataset.themeId, 'default-light');
  assert.equal(doc.documentElement.dataset.density, 'comfortable');
  assert.equal(storage.getItem(STORAGE_KEYS.theme), 'default-light');
  assert.equal(events.length, 1);

  const storageDark = createMemoryStorage({[STORAGE_KEYS.theme]: 'dark'});
  const mgr2 = createThemeManager({doc: createMockDom().doc, storage: storageDark, raf: null});
  assert.equal(mgr2.init().id, 'default-dark');
  assert.equal(storageDark.getItem(STORAGE_KEYS.theme), 'default-dark');
}
console.log('PASS: legacy fielddeck.theme migration (light -> default-light, dark -> default-dark)');

// 2. Built-in themes, host themes, pair toggle, density auto/override, and custom user CSS cascade order
{
  const {doc, headChildren} = createMockDom();
  const storage = createMemoryStorage();
  const mgr = createThemeManager({doc, storage, raf: null});
  assert.equal(BUILTIN_THEMES.length, 4);

  const added = mgr.registerHostThemes([
    {
      id: 'host-nord',
      title: 'Nord 主机主题',
      scheme: 'dark',
      description: '来自主机配置',
      density: 'spacious',
      cssUrl: '/themes/host-nord/theme.css',
    },
    {id: 'BAD_ID', title: 'Invalid', scheme: 'dark', cssUrl: '/themes/bad/a.css'},
  ]);
  assert.deepEqual(added, ['host-nord']);

  mgr.init();
  assert.equal(mgr.current().id, 'default-dark');
  assert.equal(doc.getElementById('fd-theme-css'), null);

  // Switch to built-in engineering-sharp-dark (density recommends 'compact')
  mgr.apply('engineering-sharp-dark');
  assert.equal(doc.documentElement.dataset.theme, 'dark');
  assert.equal(doc.documentElement.dataset.themeId, 'engineering-sharp-dark');
  assert.equal(doc.documentElement.dataset.density, 'compact');
  assert.equal(doc.getElementById('fd-theme-css')?.href, './themes/engineering-sharp-dark.css');

  // Toggle scheme follows declared pair -> engineering-sharp-light
  mgr.toggleScheme();
  assert.equal(mgr.current().id, 'engineering-sharp-light');
  assert.equal(doc.documentElement.dataset.theme, 'light');
  assert.equal(doc.documentElement.dataset.density, 'compact');
  assert.equal(doc.getElementById('fd-theme-css')?.href, './themes/engineering-sharp-light.css');

  // Toggle back to dark pair
  mgr.toggleScheme();
  assert.equal(mgr.current().id, 'engineering-sharp-dark');

  // Host theme without pair falls back to default-light on toggleScheme
  mgr.apply('host-nord');
  assert.equal(doc.documentElement.dataset.density, 'spacious');
  assert.equal(doc.getElementById('fd-theme-css')?.href, '/themes/host-nord/theme.css');
  mgr.toggleScheme();
  assert.equal(mgr.current().id, 'default-light');
  assert.equal(doc.getElementById('fd-theme-css'), null);

  // Density override persists and overrides theme recommendation
  mgr.setDensity('spacious');
  assert.equal(storage.getItem(STORAGE_KEYS.density), 'spacious');
  assert.equal(doc.documentElement.dataset.density, 'spacious');
  mgr.apply('engineering-sharp-dark');
  assert.equal(doc.documentElement.dataset.density, 'spacious');
  mgr.setDensity('auto');
  assert.equal(doc.documentElement.dataset.density, 'compact');

  // Custom user CSS apply / cascade order / toggle / clear
  mgr.setUserCss(':root { --fd-radius-pane: 12px; }', true);
  assert.equal(storage.getItem(STORAGE_KEYS.userCssEnabled), '1');
  const styleEl = doc.getElementById('fd-user-css');
  const linkEl = doc.getElementById('fd-theme-css');
  assert.ok(styleEl && linkEl);
  assert.ok(headChildren.indexOf(linkEl) < headChildren.indexOf(styleEl),
    'fd-theme-css must precede fd-user-css in document.head');

  // Swapping theme keeps fd-theme-css BEFORE fd-user-css
  mgr.apply('host-nord');
  assert.ok(headChildren.indexOf(doc.getElementById('fd-theme-css')) < headChildren.indexOf(doc.getElementById('fd-user-css')));

  // Disabling removes style element but keeps CSS text stored
  mgr.setUserCss(':root { --fd-radius-pane: 12px; }', false);
  assert.equal(doc.getElementById('fd-user-css'), null);
  assert.equal(mgr.getUserCss().css, ':root { --fd-radius-pane: 12px; }');
  assert.equal(mgr.getUserCss().enabled, false);

  // Re-enabling restores style element, clearing removes it
  mgr.setUserCss(':root { --fd-gap: 10px; }', true);
  assert.equal(doc.getElementById('fd-user-css')?.textContent, ':root { --fd-gap: 10px; }');
  mgr.setUserCss('', false);
  assert.equal(doc.getElementById('fd-user-css'), null);
}
console.log('PASS: built-in/host themes, pair toggle, density auto/override, and user CSS cascade order');

// 3. Plugin api.theme() integration, dynamic mount/onLayout/destroy/AbortSignal, unload cleanup, and CSS path security
{
  globalThis.location = {origin: 'https://localhost'};
  const {doc, frame, canvas, floatingLayer} = createMockDom();
  const storage = createMemoryStorage();
  const themeEvents = [];
  const mgr = createThemeManager({
    doc,
    storage,
    raf: null,
    onChange: info => host.emit('theme', info.scheme, {id: info.id, scheme: info.scheme, density: info.density}),
  });
  const host = pluginHost({
    apiVersion: 2,
    hostname: 'test-host',
    hostId: 'local',
    user: {name: 'admin', role: 'admin'},
    plugins: {
      dyn: ['dyn.use'],
      bad_css: ['bad_css.use'],
      failing: ['failing.use'],
      listener: ['listener.use'],
    },
  }, {
    notify() {},
    extension: () => ({}),
    paneType: () => 'empty',
    themes: mgr,
  });

  await host.install('listener', api => {
    api.on('theme', (scheme, info) => themeEvents.push({scheme, info}));
  });

  let mountedCtx = null;
  let destroyCount = 0;
  let abortCount = 0;
  const layoutCalls = [];

  await host.install('dyn', api => {
    api.theme({
      id: 'dyn-nebula',
      title: '动态星云',
      scheme: 'dark',
      description: '带动态画布的插件主题',
      density: 'spacious',
      css: 'styles/nebula.css',
      mount(ctx) {
        mountedCtx = ctx;
        ctx.signal.addEventListener('abort', () => abortCount++);
        ctx.onLayout(payload => layoutCalls.push(payload));
        return {
          destroy() {
            destroyCount++;
          },
        };
      },
    });
  });

  assert.ok(mgr.get('dyn-nebula'));
  assert.equal(mgr.get('dyn-nebula').cssUrl, '/plugins/dyn/styles/nebula.css');
  assert.equal(mgr.get('dyn-nebula').source, 'plugin');

  // Activate dynamic plugin theme
  mgr.apply('dyn-nebula');
  assert.ok(mountedCtx);
  assert.equal(mountedCtx.id, 'dyn-nebula');
  assert.equal(mountedCtx.scheme, 'dark');
  assert.equal(mountedCtx.density, 'spacious');
  assert.equal(mountedCtx.root, doc.documentElement);
  assert.equal(mountedCtx.body, doc.body);
  assert.equal(mountedCtx.frame, frame);
  assert.equal(mountedCtx.canvas, canvas);
  assert.equal(mountedCtx.floatingLayer, floatingLayer);
  assert.equal(mountedCtx.signal.aborted, false);
  assert.equal(doc.getElementById('fd-theme-css')?.href, '/plugins/dyn/styles/nebula.css');

  // Verify theme event compatibility (1st arg is scheme string, 2nd arg is detail object)
  assert.deepEqual(themeEvents.at(-1), {
    scheme: 'dark',
    info: {id: 'dyn-nebula', scheme: 'dark', density: 'spacious'},
  });

  // onLayout dispatch
  mgr.notifyLayout();
  assert.equal(layoutCalls.length, 1);
  assert.equal(layoutCalls[0].id, 'dyn-nebula');
  assert.equal(layoutCalls[0].canvas, canvas);

  // Switch away -> aborts signal, invokes destroy(), removes <link id="fd-theme-css">, stops layout calls
  mgr.apply('default-dark');
  assert.equal(mountedCtx.signal.aborted, true);
  assert.equal(abortCount, 1);
  assert.equal(destroyCount, 1);
  assert.equal(doc.getElementById('fd-theme-css'), null);
  mgr.notifyLayout();
  assert.equal(layoutCalls.length, 1);

  // Re-activate dynamic theme, then unload plugin -> clean teardown + fallback to default-dark
  mgr.apply('dyn-nebula');
  assert.equal(doc.getElementById('fd-theme-css')?.href, '/plugins/dyn/styles/nebula.css');
  assert.equal(host.unload('dyn'), true);
  assert.equal(abortCount, 2);
  assert.equal(destroyCount, 2);
  assert.equal(mgr.get('dyn-nebula'), null);
  assert.equal(mgr.current().id, 'default-dark');
  assert.equal(doc.getElementById('fd-theme-css'), null);

  // Failed plugin activation rolls back registered theme
  await host.install('failing', api => {
    api.theme({id: 'rolled-back', title: 'Rollback', scheme: 'dark'});
    throw Error('boom');
  });
  assert.ok(host.failures.includes('failing'));
  assert.equal(mgr.get('rolled-back'), null);

  // Unsafe CSS paths rejected by api.theme()
  for (const badPath of ['../other/a.css', '/plugins/bad_css/a.css', 'https://evil.example/a.css', 'a\\b.css', 'script.js', 'theme.css?v=1', 'theme.css#x']) {
    let threw = false;
    await host.install('bad_css', api => {
      try {
        api.theme({id: 'bad-path-theme', title: 'Bad', scheme: 'dark', css: badPath});
      } catch {
        threw = true;
      }
    });
    assert.equal(threw, true, 'must reject unsafe css path: ' + badPath);
    host.unload('bad_css');
  }
}
console.log('PASS: plugin api.theme() dynamic mount/onLayout/destroy/AbortSignal, unload cleanup, rollback, and CSS path security');
