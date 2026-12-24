import assert from 'node:assert/strict';

const storageKey = 'fielddeck.workspace.v2';
const storedWorkspace = () => JSON.parse(localStorage.getItem('fielddeck.workspace.v2'));
const activeTab = workspace => workspace.tabs.find(tab => tab.id === workspace.activeTab);
const activeCanvas = tab => tab.canvases.find(canvas => canvas.id === tab.activeCanvas);
const expression = value => JSON.stringify(value);
const dom = selector => `document.querySelector(${expression(selector)})`;
const palette = '#command-palette';
const paletteInput = '#palette-input';

export async function migrateLegacyWorkspace({js, rpc, wait, nav}) {
  // This runs only in the temporary browser profile created by browser_smoke.
  const legacy = {
    axis:'x', ratio:.57, a:{id:'pLegacyLeft',type:'gps',folded:false},
    b:{id:'pLegacyRight',type:'globalCost',folded:true},
  };
  await js(`localStorage.removeItem(${expression(storageKey)});
    localStorage.setItem('fielddeck.layout.navigation', ${expression(JSON.stringify(legacy))});
    localStorage.setItem('fielddeck.profile','navigation')`);
  await rpc('Page.reload',{ignoreCache:true});
  await wait(`localStorage.getItem(${expression(storageKey)}) && document.querySelector('#canvas [data-type="globalCost"].folded') && window.testWire?.hello`,
    'legacy active layout and collapsed leaf restored after reload');
  const workspace = await js(`(${storedWorkspace})()`);
  const tab = activeTab(workspace), canvas = activeCanvas(tab);
  assert.equal(workspace.tabs.length,1);
  assert(tab.canvases.length>=4&&tab.canvases.some(c=>c.name==='运行总览'));
  assert.equal(canvas.name,'导航与建图');
  assert.equal(canvas.tree.axis,'x');
  assert.equal(canvas.tree.ratio,.57);
  assert.equal(canvas.tree.a.type,'gps');
  assert.equal(canvas.tree.b.folded,true);
  assert.equal(typeof canvas.tree.id,'string','pre-group-ID layout migration');
  await nav('运行总览');
  await wait('document.querySelector(".rv-feed")?.dataset.ready==="true" && document.querySelectorAll("#canvas .pane").length === 4',
    'other legacy presets remain available');
  console.log('PASS migration preserves the active canvas, four presets, split ratio and folded state');
}

export async function workspaceSmoke({js,rpc,wait,key,hoverDrawer,leaveDrawer,clickAt,centerOf}) {
  const state = () => js(`(${storedWorkspace})()`);
  const current = async () => activeCanvas(activeTab(await state()));
  const countTabs = () => js('document.querySelectorAll("#tabs [role=tab]").length');
  const textTarget = (selector,label,exact=true) =>
    `Array.from(document.querySelectorAll(${expression(selector)})).find(el=>${exact?
      'el.textContent.trim()==='+expression(label):
      'el.textContent.includes('+expression(label)+')'})`;
  async function clickElement(target) {
    await wait(`(()=>{const e=(${target});return e && e.getBoundingClientRect().width>0 && !e.disabled})()`,'visible button '+target);
    await js(`(${target}).scrollIntoView({block:'nearest',inline:'nearest'})`);
    await clickAt(await centerOf(target));
  }
  const click = selector => clickElement(dom(selector));
  async function press(k,code,mods=0) {
    await key('keyDown',k,code,mods);
    await key('keyUp',k,code,mods);
  }
  async function fill(selector,value) {
    await click(selector);
    await press('a','KeyA',2);
    await rpc('Input.insertText',{text:value});
    await wait(`${dom(selector)}.value===${expression(value)}`,'input editing');
  }
  async function openPalette(query,option) {
    await press('P','KeyP',10);
    await wait(`${dom(palette)}?.open && document.activeElement===${dom(paletteInput)}`,'Ctrl+Shift+P opens command palette with input focused');
    await fill(paletteInput,query);
    if(option) {
      const row=textTarget(palette+' .palette-option',option,false);
      await clickElement(row);
    } else {
      await wait(`Array.from(document.querySelectorAll('#command-palette .palette-option')).some(e=>!e.disabled)`,'matching palette option');
      await press('Enter','Enter');
    }
  }
  async function switchByName(name,tabId) {
    await openPalette('切换标签页');
    await fill(paletteInput,name);
    await wait(`document.querySelector('#command-palette .palette-option[aria-selected=true] .palette-title')?.textContent.includes(${expression(name)})`,
      'label search highlights the requested tab');
    await press('Enter','Enter');
    await wait(`!document.querySelector('#command-palette').open && (${storedWorkspace})().activeTab===${expression(tabId)}`,
      'search switches to matching existing tab');
  }
  async function selectTab(tabId) {
    const workspace = await state();
    const index = workspace.tabs.findIndex(t=>t.id===tabId);
    assert.ok(index>=0,'tab exists');
    await clickElement(`document.querySelectorAll('#tabs [role=tab]')[${index}]`);
    await wait(`(${storedWorkspace})().activeTab===${expression(tabId)}`,'tab activation');
  }
  async function submitName(name) {
    await fill('#dialog input[name=name]',name);
    await click('#dialog form button[type=submit]');
  }
  async function sidebarControl(selector) {
    await hoverDrawer();
    await click(selector);
  }
  async function rename(canvas,name) {
    await hoverDrawer();
    const target=`Array.from(document.querySelectorAll('#presets [data-rename]')).find(b=>b.dataset.rename===${expression(canvas.id)}||b.parentElement.textContent.includes(${expression(canvas.name)}))`;
    await clickElement(target);
    await submitName(name);
  }
  const workspace = await state();
  const main = activeTab(workspace);
  const original = structuredClone(activeCanvas(main).tree);
  const initialTabs = await countTabs();
  await click('#new-tab');
  await wait(`document.querySelectorAll('#tabs [role=tab]').length===${initialTabs+1} && document.querySelectorAll('#canvas .pane').length===1`,
    'empty independent tab');
  const extra = activeTab(await state());
  assert.notEqual(extra.id,main.id);
  assert.equal(activeCanvas(extra).tree.type,'empty');
  await rename(activeCanvas(extra),'验收 · 四向拆分');
  await wait('!document.querySelector("#dialog").open','rename finished');
  assert.equal((await current()).name,'验收 · 四向拆分');
  await leaveDrawer();

  // Verify each command places the new leaf on the named side of its source.
  for(const [name,axis,sign] of [['左','x',-1],['右','x',1],['上','y',-1],['下','y',1]]) {
    const oldId = (await current()).tree.id;
    await openPalette('向'+name+'拆分窗口','向'+name+'拆分窗口');
    await wait('document.querySelectorAll("#canvas .pane").length===2','split '+name);
    const centers = await js(`Array.from(document.querySelectorAll('#canvas .pane'),pane=>{
      const r=pane.getBoundingClientRect();return {id:pane.dataset.pane,x:r.x+r.width/2,y:r.y+r.height/2};
    })`);
    const old=centers.find(p=>p.id===oldId),fresh=centers.find(p=>p.id!==oldId);
    assert.ok(old&&fresh);
    assert.ok(sign*(fresh[axis]-old[axis])>20,'new pane appears on the '+name+' side');
    assert.equal(await js('document.querySelector(".pane.focused").dataset.pane'),fresh.id);
    await press('W','KeyW',10);
    await wait('document.querySelectorAll("#canvas .pane").length===1','close new pane');
  }
  await sidebarControl('#new-canvas');
  await submitName('独立副画布');
  await wait('!document.querySelector("#dialog").open','create named canvas');
  assert.equal((await current()).name,'独立副画布');
  await press('+','Equal',9);
  await wait('document.querySelectorAll("#canvas .pane").length===2','independent second canvas has distinct layout');
  const tabBeforeCollision=activeTab(await state());
  assert.equal(tabBeforeCollision.canvases.length,2);
  const collisionSource=activeCanvas(tabBeforeCollision);
  await rename(collisionSource,'验收 · 四向拆分');
  await wait('document.querySelector("#dialog .form-error")?.textContent.includes("同名")','duplicate canvas name rejected');
  assert.equal(activeTab(await state()).canvases.length,2);
  await click('#dialog .plain-action');
  await leaveDrawer();
  const savePrompt='保存当前窗口布局为';
  const firstTree=tabBeforeCollision.canvases.find(c=>c.id!==collisionSource.id).tree;
  await openPalette(savePrompt,savePrompt);
  await submitName('验收 · 四向拆分');
  await wait('document.querySelector("#confirm-overwrite") && document.querySelector("#cancel-overwrite")','saving onto an existing name requires explicit confirmation');
  await click('#cancel-overwrite');
  const cancelled=activeTab(await state());
  assert.equal(cancelled.canvases.length,2,'cancelled overwrite keeps both canvases');
  assert.deepEqual(cancelled.canvases.find(c=>c.id!==collisionSource.id).tree,firstTree,'cancel preserves destination contents');
  await openPalette(savePrompt,savePrompt);
  await submitName('验收 · 四向拆分');
  await click('#confirm-overwrite');
  await wait('!document.querySelector("#dialog").open','confirmed overwrite');
  const overwritten=activeTab(await state());
  assert.equal(overwritten.canvases.length,2);
  assert.equal(activeCanvas(overwritten).id,collisionSource.id,'overwrite keeps the source active');
  const destination=overwritten.canvases.find(c=>c.id!==collisionSource.id);
  assert.equal(destination.tree.axis,'x','destination now has the saved source layout');
  assert.notEqual(destination.tree.id,collisionSource.tree.id,'overwritten layout is an independent copy');
  await openPalette(savePrompt,savePrompt);
  await submitName('验收快照');
  await wait('!document.querySelector("#dialog").open','save a separate layout');
  const saved=activeTab(await state());
  const snapshot=saved.canvases.find(c=>c.name==='验收快照');
  assert.equal(saved.activeCanvas,collisionSource.id,'save as keeps the original canvas active');
  assert.ok(snapshot && snapshot.tree.axis==='x' && snapshot.tree.id!==collisionSource.tree.id,'saved copy has an independent split tree');
  await press('W','KeyW',10);
  await wait('document.querySelectorAll("#canvas .pane").length===1','edit original after saving a copy');
  assert.deepEqual(activeTab(await state()).canvases.find(c=>c.id===snapshot.id).tree,snapshot.tree);
  for(const [name,count] of [['验收快照',2],['独立副画布',1],['验收 · 四向拆分',2]]) {
    await openPalette('切换到窗口布局','切换到窗口布局');
    await fill(paletteInput,name);
    await clickElement(textTarget(palette+' .palette-option',name,false));
    await wait(`document.querySelectorAll('#canvas .pane').length===${count} && !document.querySelector('#command-palette').open`,
      'layout palette activates the named independent layout');
    assert.equal((await current()).name,name);
  }
  await switchByName(activeCanvas(main).name,main.id);
  assert.deepEqual((await current()).tree,original,'operations in another tab did not change the original layout');
  await switchByName('验收 · 四向拆分',extra.id);
  assert.equal(await js('window.testWire.authRequests'),0,'no legacy pairing');
  console.log('PASS independent tabs, canvas naming, overwrite cancellation/confirmation, four directional splits and tab search');

  const countFloats = () => js('document.querySelectorAll("#floating-layer .floating-pane").length');
  // The shell expands the answer, so terminal input echo alone cannot satisfy the assertion.
  const beforeCommand=await countTabs();
  const beforeFloats=await countFloats();
  const command='export HISTFILE=/dev/null; sleep 4; printf \'FIELDDECK_BACKGROUND_%d\\n\' "$((6*7))"';
  await openPalette('> '+command);
  await wait(`document.querySelectorAll('#tabs [role=tab]').length===${beforeCommand} && document.querySelectorAll('#floating-layer .floating-pane').length===${beforeFloats+1} && document.querySelector('#floating-layer .floating-pane[data-type=terminal] .xterm')`,
    'typed command opens floating Bash window');
  const shellTab=activeTab(await state());
  const shellId = await js('document.querySelector("#floating-layer .floating-pane[data-type=terminal]").dataset.pane');
  const shellPane = `#floating-layer .floating-pane[data-pane="${shellId}"]`;
  await wait(`testWire.commandPtys.includes(${expression(shellId)})`,'new PTY receives the task');
  await selectTab(main.id);
  await wait(`testWire.ptyOutput[${expression(shellId)}]?.includes('FIELDDECK_BACKGROUND_42')`,'background Bash completes after switching away');
  assert.equal(await js(`testWire.backgroundResultTabs[${expression(shellId)}]`),main.id,'the result arrived while another tab was active');
  assert.equal((await state()).activeTab,main.id);
  assert.ok(!(await js('testWire.closedPtys')).includes(shellId),'tab switching keeps Bash alive');
  await selectTab(shellTab.id);
  await wait(`window.testTerminalText(${expression(shellId)}).includes('FIELDDECK_BACKGROUND_42')`,'background output renders after reattaching terminal');
  // Send a real command through xterm. Keep it local to the shell process.
  await click(`${shellPane} .xterm-screen`);
  await wait('document.activeElement?.classList.contains("xterm-helper-textarea")','active Bash receives keyboard input');
  await rpc('Input.insertText',{text:' export FIELDDECK_SMOKE_PARENT_ONLY=42; printf \'PARENT_SCOPE_%s\\n\' "$FIELDDECK_SMOKE_PARENT_ONLY"'});
  await press('Enter','Enter');
  await wait(`window.testTerminalText(${expression(shellId)}).includes('PARENT_SCOPE_42')`,
    'interactive Bash uses its own exported variable');
  const beforeChild=await countFloats();
  // Invoke the palette from the focused terminal rather than leaving it first.
  await openPalette('> printf \'CHILD_SCOPE_%s\\n\' "${FIELDDECK_SMOKE_PARENT_ONLY-unset}"');
  await wait(`document.querySelectorAll('#floating-layer .floating-pane').length===${beforeChild+1} && document.querySelectorAll('#floating-layer .floating-pane[data-type=terminal] .xterm').length>=2`,
    'command invoked from Bash starts another floating terminal');
  const childId=await js(`document.querySelector('#floating-layer .floating-pane.focused[data-type=terminal]').dataset.pane`);
  assert.notEqual(childId,shellId);
  await wait(`window.testTerminalText(${expression(childId)}).includes('CHILD_SCOPE_unset')`,
    'fresh Bash does not inherit the source terminal exported variable');

  const beforeTask=await countFloats();
  await openPalette('ROS 2 环境','ROS 2 环境');
  await wait(`document.querySelectorAll('#floating-layer .floating-pane').length===${beforeTask+1} && document.querySelector('#floating-layer .floating-pane.focused[data-type=terminal] .xterm')`,
    'project task opens a floating Bash window');
  const configId=await js(`document.querySelector('#floating-layer .floating-pane.focused[data-type=terminal]').dataset.pane`);
  assert.notEqual(shellId,configId);
  await wait(`window.testTerminalText(${expression(configId)}).includes('ROS_DISTRO=humble') && window.testTerminalText(${expression(configId)}).includes('ROS_DOMAIN_ID=${Number(process.env.ROS_DOMAIN_ID||83)}')`,
    'configured task emits actual ROS environment');
  assert.equal(await js('testWire.authRequests'),0,'no pairing when launching PTYs');
  console.log('PASS typed Bash command and .fdeck task start separate floating PTYs, background execution and retained terminal output');

  const beforeFile=await countFloats();
  await openPalette('?README','README.md');
  await wait(`document.querySelectorAll('#floating-layer .floating-pane').length===${beforeFile+1} && document.querySelector('#floating-layer .floating-pane.focused .rv-text-preview')?.textContent.trim().length>20 && document.querySelector('#floating-layer .floating-pane.focused .rv-path')?.textContent.endsWith('/README.md')`,
    'selected file opens at its requested path with text preview in a floating window');
  const readmeId=await js(`document.querySelector('#floating-layer .floating-pane.focused[data-type=files]').dataset.pane`);
  const readmePane=`#floating-layer .floating-pane[data-pane="${readmeId}"]`;
  await click(`${readmePane} .rv-files-bar button[title="返回上一级"]`);
  await wait(`Array.from(document.querySelectorAll(${expression(readmePane+' .rv-file-entry')})).some(e=>e.textContent.includes('README.md'))`,'navigate from search result to its directory');
  await clickElement(textTarget(`${readmePane} .rv-file-entry`,'README.md',false));
  await wait(`document.querySelector(${expression(readmePane+' .rv-text-preview')})?.textContent.trim().length>20`,'reopen text file from its parent directory');
  await openPalette('?.fdeck','/.fdeck');
  await wait(`document.querySelectorAll('#floating-layer .floating-pane').length===${beforeFile+2} && document.querySelector('#floating-layer .floating-pane.focused .rv-path')?.textContent==='/.fdeck' && document.querySelector('#floating-layer .floating-pane.focused .rv-file-entry')`,
    'matched directory opens directly in its own floating window');
  const fdeckId=await js(`document.querySelector('#floating-layer .floating-pane.focused[data-type=files]').dataset.pane`);
  const fdeckPane=`#floating-layer .floating-pane[data-pane="${fdeckId}"]`;
  await clickElement(textTarget(`${fdeckPane} .rv-file-entry`,'tasks.json',false));
  await wait(`document.querySelector(${expression(fdeckPane+' .rv-text-preview')})?.textContent.includes('ROS 2 环境')`,
    'preview real project task definition inside the selected directory');
  const fileTab=activeTab(await state());
  const expectedCount=await countTabs();
  const expectedFloats=await countFloats();
  // Distinguish the new document from the still-visible page while reload is in flight.
  await js('window.reloadMarker=true');
  await rpc('Page.reload',{ignoreCache:true});
  await wait(`!window.reloadMarker && window.testWire?.hello && document.querySelectorAll('#tabs [role=tab]').length===${expectedCount} && document.querySelectorAll('#floating-layer .floating-pane').length===${expectedFloats} && document.querySelector('#auth-btn')?.textContent.includes('bench')`,'restored tabs, floating windows and session after reload');
  assert.equal((await state()).activeTab,fileTab.id);
  await wait(`!!document.querySelector(${expression(shellPane+' .xterm')})`,'restored previous command floating terminal');
  await wait(`!!document.querySelector('#floating-layer .floating-pane[data-pane=${expression(configId)}] .xterm')`,'restored previous task floating terminal');
  await wait(`!!document.querySelector('#floating-layer .floating-pane[data-pane=${expression(childId)}] .xterm')`,'restored isolated floating Bash terminal');
  assert.deepEqual(await js('testWire.commandPtys'),[],'configuration and raw commands never rerun upon reload or reactivation');
  await selectTab(main.id);
  console.log('PASS file search, text preview, parent navigation, persisted tabs/floats and no command replay after refresh');
}
