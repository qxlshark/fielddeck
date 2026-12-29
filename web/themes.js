export const THEME_ID_RE = /^[a-z][a-z0-9_-]{0,47}$/;
export const VALID_SCHEMES = new Set(['dark', 'light']);
export const VALID_DENSITIES = new Set(['compact', 'comfortable', 'spacious']);
export const VALID_DENSITY_PREFS = new Set(['auto', 'compact', 'comfortable', 'spacious']);

export const STORAGE_KEYS = Object.freeze({
  theme: 'fielddeck.theme',
  density: 'fielddeck.density',
  userCss: 'fielddeck.userCss',
  userCssEnabled: 'fielddeck.userCssEnabled',
});

export const BUILTIN_THEMES = Object.freeze([
  Object.freeze({
    id: 'default-dark',
    title: '经典深色',
    scheme: 'dark',
    pair: 'default-light',
    description: 'Fielddeck 默认深色工作台',
    density: null,
    cssUrl: null,
  }),
  Object.freeze({
    id: 'default-light',
    title: '经典浅色',
    scheme: 'light',
    pair: 'default-dark',
    description: 'Fielddeck 默认浅色工作台',
    density: null,
    cssUrl: null,
  }),
  Object.freeze({
    id: 'engineering-sharp-dark',
    title: '锐角工程 · 深色',
    scheme: 'dark',
    pair: 'engineering-sharp-light',
    description: '零圆角高对比度技术网格界面',
    density: 'compact',
    cssUrl: './themes/engineering-sharp-dark.css',
  }),
  Object.freeze({
    id: 'engineering-sharp-light',
    title: '锐角工程 · 浅色',
    scheme: 'light',
    pair: 'engineering-sharp-dark',
    description: '零圆角亮色工程蓝图界面',
    density: 'compact',
    cssUrl: './themes/engineering-sharp-light.css',
  }),
]);

const SOURCE_ORDER = { builtin: 0, host: 1, plugin: 2 };

export function migrateStoredThemeId(raw) {
  if (raw === 'light') return 'default-light';
  if (raw === 'dark') return 'default-dark';
  return typeof raw === 'string' && raw ? raw : 'default-dark';
}

export function validateThemeDef(def) {
  if (!def || typeof def !== 'object') throw Error('主题定义必须为对象');
  if (typeof def.id !== 'string' || !THEME_ID_RE.test(def.id)) {
    throw Error('无效的主题标识 ' + def.id);
  }
  if (typeof def.title !== 'string' || !def.title.trim() || def.title.trim().length > 64) {
    throw Error('主题标题无效 ' + def.id);
  }
  if (!VALID_SCHEMES.has(def.scheme)) {
    throw Error('主题 scheme 必须为 dark 或 light');
  }
  if (def.density !== undefined && def.density !== null && !VALID_DENSITIES.has(def.density)) {
    throw Error('无效的主题密度建议 ' + def.density);
  }
  if (def.pair !== undefined && def.pair !== null) {
    if (typeof def.pair !== 'string' || !THEME_ID_RE.test(def.pair) || def.pair === def.id) {
      throw Error('无效的配对主题标识 ' + def.pair);
    }
  }
  if (def.mount !== undefined && def.mount !== null && typeof def.mount !== 'function') {
    throw Error('主题 mount 必须为函数');
  }
  if (def.cssUrl !== undefined && def.cssUrl !== null && typeof def.cssUrl !== 'string') {
    throw Error('主题样式地址必须为字符串');
  }
  return {
    id: def.id,
    title: def.title.trim(),
    scheme: def.scheme,
    description: typeof def.description === 'string' ? def.description.trim() : '',
    pair: def.pair || null,
    density: def.density || null,
    cssUrl: def.cssUrl || null,
    mount: def.mount || null,
  };
}

function safeRead(storage, key) {
  try {
    return storage?.getItem?.(key) ?? null;
  } catch {
    return null;
  }
}

function safeWrite(storage, key, value) {
  try {
    storage?.setItem?.(key, value);
  } catch {}
}

export function createThemeManager(options = {}) {
  const doc = 'doc' in options ? options.doc : globalThis.document;
  const storage = 'storage' in options ? options.storage : globalThis.localStorage;
  const onChange = typeof options.onChange === 'function' ? options.onChange : null;
  const onNotify = typeof options.onNotify === 'function' ? options.onNotify : null;
  const raf = 'raf' in options
    ? options.raf
    : (typeof globalThis.requestAnimationFrame === 'function'
      ? cb => globalThis.requestAnimationFrame(cb)
      : null);

  const themes = new Map();
  let activeId = 'default-dark';
  let mountedThemeId = null;
  let densityPref = 'auto';
  let userCss = '';
  let userCssEnabled = false;
  let activeMount = null;
  let layoutScheduled = false;
  let linkEl = null;
  let userStyleEl = null;
  let loadSeq = 0;

  function effectiveDensityFor(theme) {
    return densityPref === 'auto' ? (theme?.density || 'comfortable') : densityPref;
  }

  function snapshot() {
    const theme = themes.get(activeId) || themes.get('default-dark');
    return {
      id: theme.id,
      scheme: theme.scheme,
      density: effectiveDensityFor(theme),
      densityPref,
      theme: { ...theme },
    };
  }

  function teardownMount() {
    if (!activeMount) return;
    const prev = activeMount;
    activeMount = null;
    layoutScheduled = false;
    prev.layoutListeners.clear();
    try {
      prev.controller.abort();
    } catch {}
    try {
      prev.handle?.destroy?.();
    } catch (err) {
      console.error('Theme destroy failed ' + prev.id, err);
    }
  }

  function ensureUserStyleEl() {
    if (!doc?.head) return;
    const shouldShow = userCssEnabled && userCss.trim().length > 0;
    if (!shouldShow) {
      if (userStyleEl) {
        userStyleEl.remove?.();
        userStyleEl = null;
      }
      return;
    }
    if (!userStyleEl) {
      userStyleEl = doc.getElementById?.('fd-user-css') || doc.createElement('style');
      userStyleEl.id = 'fd-user-css';
    }
    userStyleEl.textContent = userCss;
    doc.head.append(userStyleEl);
  }

  function syncThemeLink(cssUrl, targetId) {
    if (!doc?.head) return;
    if (!cssUrl) {
      if (linkEl) {
        linkEl.onload = null;
        linkEl.onerror = null;
        linkEl.remove?.();
        linkEl = null;
      }
      return;
    }
    const seq = ++loadSeq;
    if (!linkEl) {
      linkEl = doc.getElementById?.('fd-theme-css') || doc.createElement('link');
      linkEl.id = 'fd-theme-css';
      linkEl.rel = 'stylesheet';
    }
    linkEl.onload = () => {
      if (seq !== loadSeq || activeId !== targetId) return;
      onChange?.(snapshot());
      notifyLayout();
    };
    linkEl.onerror = () => {
      if (seq !== loadSeq || activeId !== targetId) return;
      onNotify?.('主题样式加载失败 · ' + targetId);
    };
    linkEl.href = cssUrl;
    if (userStyleEl && userStyleEl.parentNode === doc.head && typeof doc.head.insertBefore === 'function') {
      doc.head.insertBefore(linkEl, userStyleEl);
    } else {
      doc.head.append(linkEl);
      if (userStyleEl && userCssEnabled && userCss.trim().length > 0) {
        doc.head.append(userStyleEl);
      }
    }
  }

  function syncDataset(theme, density) {
    if (!doc?.documentElement) return;
    const ds = doc.documentElement.dataset || (doc.documentElement.dataset = {});
    ds.theme = theme.scheme;
    ds.themeId = theme.id;
    ds.density = density;
  }

  function flushLayout() {
    layoutScheduled = false;
    if (!activeMount || activeMount.controller.signal.aborted || !activeMount.layoutListeners.size) return;
    const info = snapshot();
    const payload = {
      id: info.id,
      scheme: info.scheme,
      density: info.density,
      frame: doc?.querySelector?.('.frame') ?? null,
      canvas: doc?.querySelector?.('#canvas') ?? null,
      floatingLayer: doc?.querySelector?.('#floating-layer') ?? null,
    };
    for (const fn of [...activeMount.layoutListeners]) {
      if (activeMount?.controller.signal.aborted) break;
      try {
        fn(payload);
      } catch (err) {
        console.error('Theme onLayout failed ' + info.id, err);
      }
    }
  }

  function notifyLayout(immediate = false) {
    if (!activeMount || activeMount.controller.signal.aborted || !activeMount.layoutListeners.size) return;
    if (immediate || !raf) {
      flushLayout();
      return;
    }
    if (layoutScheduled) return;
    layoutScheduled = true;
    raf(() => flushLayout());
  }

  function mountDynamicTheme(theme, density) {
    if (typeof theme.mount !== 'function') return;
    const controller = new AbortController();
    const layoutListeners = new Set();
    const onLayout = fn => {
      if (typeof fn !== 'function' || controller.signal.aborted) return () => {};
      layoutListeners.add(fn);
      return () => layoutListeners.delete(fn);
    };
    const ctx = {
      id: theme.id,
      scheme: theme.scheme,
      density,
      root: doc?.documentElement ?? null,
      body: doc?.body ?? null,
      frame: doc?.querySelector?.('.frame') ?? null,
      canvas: doc?.querySelector?.('#canvas') ?? null,
      floatingLayer: doc?.querySelector?.('#floating-layer') ?? null,
      onLayout,
      signal: controller.signal,
    };
    try {
      const handle = theme.mount(ctx) || {};
      if (handle && typeof handle.then === 'function') {
        handle.catch?.(err => console.error('Theme mount async error ' + theme.id, err));
        throw Error('主题 mount 应同步返回生命周期对象');
      }
      activeMount = { id: theme.id, controller, handle, layoutListeners };
    } catch (err) {
      controller.abort();
      layoutListeners.clear();
      console.error('Theme mount failed ' + theme.id, err);
      onNotify?.('主题挂载失败 · ' + theme.title);
    }
  }

  function apply(themeId, { persist = true } = {}) {
    const theme = themes.get(themeId) || themes.get('default-dark');
    const switching = mountedThemeId !== theme.id;
    if (switching) teardownMount();
    activeId = theme.id;
    const density = effectiveDensityFor(theme);
    syncDataset(theme, density);
    syncThemeLink(theme.cssUrl, theme.id);
    ensureUserStyleEl();
    if (persist) safeWrite(storage, STORAGE_KEYS.theme, theme.id);
    if (switching) {
      mountedThemeId = theme.id;
      mountDynamicTheme(theme, density);
    }
    const info = snapshot();
    onChange?.(info);
    return info;
  }

  function register(def, source = 'plugin', pluginId = null) {
    const clean = validateThemeDef(def);
    if (themes.has(clean.id)) {
      throw Error('重复的主题标识 ' + clean.id);
    }
    const entry = { ...clean, source, ...(pluginId ? { pluginId } : {}) };
    themes.set(entry.id, entry);
    return () => {
      if (themes.get(entry.id) !== entry) return;
      themes.delete(entry.id);
      if (activeId === entry.id) {
        const fallback = entry.scheme === 'light' ? 'default-light' : 'default-dark';
        apply(fallback, { persist: true });
      }
    };
  }

  function registerHostThemes(list) {
    const added = [];
    for (const item of Array.isArray(list) ? list : []) {
      try {
        register(item, 'host');
        added.push(item.id);
      } catch (err) {
        console.error('Host theme skipped ' + (item?.id || ''), err);
      }
    }
    return added;
  }

  function init() {
    const storedThemeRaw = safeRead(storage, STORAGE_KEYS.theme);
    const migrated = migrateStoredThemeId(storedThemeRaw);
    const needsMigration = storedThemeRaw === 'light' || storedThemeRaw === 'dark';

    const storedDensity = safeRead(storage, STORAGE_KEYS.density);
    densityPref = VALID_DENSITY_PREFS.has(storedDensity) ? storedDensity : 'auto';

    const storedCss = safeRead(storage, STORAGE_KEYS.userCss);
    userCss = typeof storedCss === 'string' ? storedCss : '';
    userCssEnabled = safeRead(storage, STORAGE_KEYS.userCssEnabled) === '1';

    ensureUserStyleEl();
    const resolvedId = themes.has(migrated) ? migrated : 'default-dark';
    return apply(resolvedId, { persist: needsMigration });
  }

  function toggleScheme() {
    const cur = themes.get(activeId) || themes.get('default-dark');
    if (cur.pair && themes.has(cur.pair)) {
      return apply(cur.pair);
    }
    return apply(cur.scheme === 'dark' ? 'default-light' : 'default-dark');
  }

  function setDensity(pref) {
    if (!VALID_DENSITY_PREFS.has(pref)) {
      throw Error('无效的密度设置 ' + pref);
    }
    densityPref = pref;
    safeWrite(storage, STORAGE_KEYS.density, pref);
    const theme = themes.get(activeId) || themes.get('default-dark');
    const density = effectiveDensityFor(theme);
    syncDataset(theme, density);
    const info = snapshot();
    onChange?.(info);
    notifyLayout();
    return info;
  }

  function setUserCss(css, enabled) {
    userCss = typeof css === 'string' ? css : '';
    if (enabled !== undefined) userCssEnabled = !!enabled;
    safeWrite(storage, STORAGE_KEYS.userCss, userCss);
    safeWrite(storage, STORAGE_KEYS.userCssEnabled, userCssEnabled ? '1' : '0');
    ensureUserStyleEl();
    const info = snapshot();
    onChange?.(info);
    notifyLayout();
    return getUserCss();
  }

  function getUserCss() {
    return { css: userCss, enabled: userCssEnabled };
  }

  function list() {
    return [...themes.values()]
      .sort((a, b) => (SOURCE_ORDER[a.source] ?? 9) - (SOURCE_ORDER[b.source] ?? 9))
      .map(t => ({ ...t }));
  }

  function get(id) {
    const t = themes.get(id);
    return t ? { ...t } : null;
  }

  function destroy() {
    teardownMount();
    mountedThemeId = null;
    if (linkEl) {
      linkEl.onload = null;
      linkEl.onerror = null;
      linkEl.remove?.();
      linkEl = null;
    }
    if (userStyleEl) {
      userStyleEl.remove?.();
      userStyleEl = null;
    }
  }

  for (const builtin of BUILTIN_THEMES) {
    register(builtin, 'builtin');
  }

  return {
    register,
    registerHostThemes,
    init,
    apply,
    toggleScheme,
    setDensity,
    setUserCss,
    getUserCss,
    notifyLayout,
    list,
    get,
    current: snapshot,
    destroy,
  };
}
