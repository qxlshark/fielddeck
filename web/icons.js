const paths = {
  network:'<rect x="8" y="3" width="8" height="6" rx="1"/><path d="M12 9v4M5 16v-3h14v3"/><rect x="2" y="16" width="6" height="5" rx="1"/><rect x="16" y="16" width="6" height="5" rx="1"/>',
  services:'<rect x="3" y="3" width="18" height="7" rx="2"/><rect x="3" y="14" width="18" height="7" rx="2"/><path d="M7 6.5h2M7 17.5h2m7-11h1m-1 11h1"/>',
  refresh:'<path d="M20 10a8 8 0 0 0-14-4L3 9m0-6v6h6m-5 5a8 8 0 0 0 14 4l3-3m0 6v-6h-6"/>',
  pause:'<path d="M8 4v16M16 4v16"/>',play:'<path d="M6 4v16l14-8z"/>',
  edit:'<path d="m14 5 5 5M4 20l5-1 12-12-4-4L5 15z"/>',
  command:'<path d="m4 6 6 6-6 6m9-1h7"/>',
  overview:'<rect x="3" y="3" width="18" height="18" rx="2"/><path d="M14 3v18M3 15h11m0-5h7"/>',
  nav:'<path d="m4 6 5-3 6 3 5-3v15l-5 3-6-3-5 3zM9 3v15m6-12v15"/>',
  gamepad:'<path d="M8 7h8c3 0 4 3 5 8s-2 6-5 2l-1-1H9l-1 1c-3 4-6 3-5-2s2-8 5-8Z"/><path d="M6 11h5m-2.5-2.5v5m6.5-2h.01m2.49 1.8h.01"/>',
  terminal:'<rect x="2.8" y="4.2" width="18.4" height="15.6" rx="2"/><path d="m6.5 8.5 3.5 3.5-3.5 3.5M12 15.5h4.5"/>',
  keyboard:'<rect x="2" y="5" width="20" height="14" rx="2"/><path d="M5 9h1m2 0h1m2 0h1m2 0h1m2 0h1M5 12h1m2 0h1m2 0h1m2 0h1m2 0h1m-10 3h8"/>',
  settings:'<path d="M4 6h5m4 0h7M4 12h10m4 0h2M4 18h3m4 0h9"/><circle cx="11" cy="6" r="2"/><circle cx="16" cy="12" r="2"/><circle cx="9" cy="18" r="2"/>',
  library:'<rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/><path d="M14 17.5h7m-3.5-3.5v7"/>',
  host:'<rect x="5" y="5" width="14" height="14" rx="2"/><rect x="9" y="9" width="6" height="6" rx="1"/><path d="M8 2v3m4-3v3m4-3v3M8 19v3m4-3v3m4-3v3M2 8h3m-3 4h3m-3 4h3m14-8h3m-3 4h3m-3 4h3"/>',
  map3d:'<path d="m12 2 9 5v10l-9 5-9-5V7zm0 10 9-5m-9 5L3 7m9 5v10"/>',
  lidar:'<circle cx="12" cy="12" r="9"/><path d="M6 13a6 6 0 0 1 6-7m0 6 6-6"/><circle cx="12" cy="12" r="1"/>',
  camera:'<rect x="2.5" y="6" width="13" height="12" rx="2"/><path d="m15.5 10 6-3v10l-6-3"/>',
  globalCost:'<path d="m12 3 10 5-10 5L2 8zm-10 9 10 5 10-5M2 16l10 5 10-5"/>',
  gps:'<circle cx="12" cy="12" r="7"/><circle cx="12" cy="12" r="2"/><path d="M12 2v3m0 14v3M2 12h3m14 0h3"/>',
  files:'<path d="M3 7V5h7l2 2h9v12H3z"/>',
  plus:'<path d="M12 5v14M5 12h14"/>',minus:'<path d="M5 12h14"/>',more:'<circle cx="5" cy="12" r="1"/><circle cx="12" cy="12" r="1"/><circle cx="19" cy="12" r="1"/>',
  splitX:'<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M12 4v16"/>',splitY:'<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M3 12h18"/>',
  close:'<path d="m6 6 12 12M18 6 6 18"/>',down:'<path d="m6 9 6 6 6-6"/>',right:'<path d="m9 6 6 6-6 6"/>',
  moon:'<path d="M20 14A8.5 8.5 0 0 1 10 4a8.5 8.5 0 1 0 10 10Z"/>',sun:'<circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M2 12h2m16 0h2M5 5l2 2m10 10 2 2M5 19l2-2M17 7l2-2"/>',
  help:'<circle cx="12" cy="12" r="9"/><path d="M9 9a3 3 0 1 1 4.3 2.7c-1.2.6-1.3 1.5-1.3 2.3m0 3h.01"/>',
  stop:'<path d="M8 3h8l5 5v8l-5 5H8l-5-5V8z"/><path d="M9 9h6v6H9z"/>',
  key:'<circle cx="8" cy="9" r="4"/><path d="m11 12 8 8m-3-3 3-3m-6 0 2-2"/>',
  clock:'<circle cx="12" cy="12" r="9"/><path d="M12 6v6l4 2"/>',
  pulse:'<path d="M2 12h5l3-7 4 14 3-7h5"/>',menu:'<path d="M3 6h18M3 12h18M3 18h18"/>',
  arrow:'<path d="M4 12h16m-6-6 6 6-6 6"/>',plug:'<path d="m8 4 2 3m4-7 2 3M6 10l9-6 3 4-9 7zm5 4-2 4-5 3"/>',
  empty:'<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M8 12h8m-4-4v8"/>',
  pin:'<path d="M12 17v5M9 10.76a2 2 0 0 1-1.11 1.79l-1.78.9A2 2 0 0 0 5 15.24V16h14v-.76a2 2 0 0 0-1.11-1.79l-1.78-.9A2 2 0 0 1 15 10.76V7a1 1 0 0 1 1-1 2 2 0 0 0 0-4H8a2 2 0 0 0 0 4 1 1 0 0 1 1 1z"/>',
  float:'<rect x="3" y="5" width="14" height="12" rx="2"/><path d="M7 17v2a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V9a2 2 0 0 0-2-2h-2"/>'
};
export function icon(name, size=18) {
  return '<svg class="ico" width="'+size+'" height="'+size+'" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'+(paths[name] || paths.globalCost)+'</svg>';
}
export const mark = '<svg width="32" height="32" viewBox="0 0 32 32" fill="none" aria-hidden="true"><rect width="32" height="32" rx="7" fill="#f19361"/><path d="m6 10 10-5 10 5-10 5z" fill="#24201f"/><path d="m6 15 10 5 10-5m-20 5 10 5 10-5" stroke="#24201f" stroke-width="2.7" stroke-linejoin="round"/></svg>';
