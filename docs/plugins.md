# Fielddeck 插件 API 2（兼容 API 1）

工作台负责登录、授权、连接、事件分发、标签页、分窗、快捷键、全局输入生命周期。默认包由可分离的本地插件组成。服务端和前端插件都是受信任的应用代码，享有同进程权限。禁止把未审核的脚本直接交给用户安装。对于需要用到的全局配置项，优先通过显式提案统一加入接口。

API 2 完全向后兼容 API 1 插件：没有 `plugin.json` 的内置插件、旧版 `api.input(...)` 消费者以及不含 `topic` 的 `FDP1` 二进制数据包均可继续运行。

## 插件清单（`plugin.json`）与外部插件目录

每个 API 2 插件在其根目录提供 `plugin.json` 清单文件（内置插件位于 `server/plugins/<id>/plugin.json`，配对前端目录为 `web/plugins/<id>/`）：

```json
{
  "id": "example",
  "version": "0.3.0",
  "apiVersion": 2,
  "scope": "both",
  "title": "示例插件",
  "description": "查看网关返回内容",
  "requires": [],
  "externalRequirements": [
    {
      "name": "示例命令行工具",
      "check": "bin:example-cli",
      "hint": "请在目标主机安装 example-cli 后再启用该插件"
    }
  ]
}
```

清单字段说明：

- `id`：插件唯一标识，正则 `^[a-z][a-z0-9_]{0,30}$`。
- `version`：非空版本字符串。
- `apiVersion`：`1` 或 `2`，默认为 `2`。
- `scope`：`'both' | 'server' | 'client'`，声明插件是否包含服务端、前端或双端代码。`scope: "server"` 的插件不会在前端发起模块加载；`scope: "client"` 的插件无需服务端 `setup()`。
- `title` / `description`：展示名称与简介。
- `requires`：依赖的其他插件 ID 列表。内核按拓扑顺序装载插件，并在依赖缺失、未启用或存在循环依赖时抛出 `ValueError`。
- `externalRequirements`：外部运行时依赖列表，每项为 `{name, check, hint}`（可选 `required: true`）。`check` 支持：
  - `bin:<cmd>`：通过 `shutil.which` 检查可执行文件；
  - `module:<mod>`：通过 `importlib.util.find_spec` 检查 Python 模块（不触发导入）；
  - `file:<path>`：检查本地路径是否存在。
  内核仅做只读检测与结构化提示（写入 `pluginMeta[id].missingRequirements`），**绝不自动安装**外部依赖。单机网关模式下标记 `"required": true` 的缺失项会在加载时报错阻止启动；在多主机 Layer 2 无头远端工作进程（`fielddeck remote-server`）模式下，缺少必需外部依赖的插件不会导致整进程崩溃，而是记录在 `missingRequirements` 并在调用时返回 `RequestError('missing_requirement', ...)` 及对应的 `hint`。
- 在 `fielddeck remote-server` 中仅装载 `scope` 为 `'server'` 或 `'both'` 的插件，自动跳过 `'client'`-only 插件。
- 可选路径字段：`serverEntry`、`clientDir`、`clientEntry` 必须为相对 POSIX 路径，禁止 `..`、绝对路径及符号链接逃逸。

### 外部插件目录（`FIELDDECK_PLUGIN_DIRS`）与启动前钩子

核心内置 4 个基础设施插件（`system`、`services`、`terminal`、`files`），领域插件（如 `fielddeck-plugin-ros2`、`fielddeck-plugin-mc`）作为独立仓库维护。除内置 `server/plugins/` 与 `web/plugins/` 外，可通过环境变量 `FIELDDECK_PLUGIN_DIRS`（使用 `os.pathsep` 分隔多个路径）、`~/.config/fielddeck/plugin-dirs` 文件（每行一个路径）或命令行参数 `--plugin-dir`（可重复）加载外部插件目录。外部插件目录结构支持：

```text
<plugin_dir>/
  plugin.json
  server/__init__.py   # 或 __init__.py / server.py / 显式 serverEntry
  web/index.js         # 或 client/index.js / 显式 clientDir + clientEntry
```

若外部插件需要额外环境变量（例如 `source /opt/ros/humble/setup.bash`），可将其写入 `~/.config/fielddeck/pre-start.sh`，`scripts/serve.sh` 会在启动网关前自动加载该钩子。

网关统一通过 `/plugins/<id>/<subpath>` 提供外部插件的前端资源，复用登录鉴权与插件权限校验，并严格执行目录边界校验与符号链接拒绝。

`/api/bootstrap` 返回 `apiVersion: 2`、`plugins: { id: [permissions...] }`、`pluginMeta: { id: { version, apiVersion, scope, title, clientEntry, missingRequirements } }` 与 `topics`（当前用户有权订阅的命名主题）。

## 最小插件

新建 `server/plugins/example/__init__.py`，在服务端配置的 `FIELDDECK_PLUGINS` 列表中追加 `example`。插件 ID 使用小写字母、数字及下划线。新增插件无需修改内核分支。

```python
def setup(api):
    api.capability('example.read', roles=('viewer', 'operator'))
    async def read(peer, req):
        return {'text': 'Hello'}
    api.operation('example.read', 'example.read', read, background=True)
```

新建 `web/plugins/example/index.js`，只在登录用户持有本插件至少一项能力时加载。

```js
export function activate(api) {
  api.pane({
    type:'example', title:'示例', icon:'host', permission:'example.read',
    description:'查看网关返回内容',
    mount(el, ctx) {
      ctx.request('example.read').then(r=>{
        if (!ctx.signal.aborted) el.textContent=r.text
      }).catch(e=>{ if(!ctx.signal.aborted) el.textContent=e.message })
      return {destroy() { el.replaceChildren() }}
    }
  })
}
```

## 服务端契约

- `setup(api)` 同步声明，`api.id`、`api.args`（含 `mode` 和 `extra`）、`api.root`（Path，文件工作目录）。按需在启动回调中加载依赖。禁用插件不应引入其 Python 包、初始化驱动或打开流。
- `api.capability('example.read', roles=('viewer','operator'))`。能力名以插件 ID 和点号起始。管理员自动具备全部能力，默认仅管理员。所有操作与流先检查权限。只有前端隐藏按钮不足以授权。
- `api.operation(op, permission, handler, background=False)` 注册全局唯一消息名。异步 `handler(peer, req)` 返回字典时网关自动回填 op 和 id，返回 None 时由插件自行发送。旧操作名可继续使用。默认串行处理，慢查询用 `background=True` 并用 `asyncio.to_thread` 隔离阻塞。后台每连接最多 16 个请求，顺序敏感的操作需自行加锁。整条 JSON 请求最大 2 MiB。用 `from kernel import RequestError`，抛出 `RequestError(code, message)` 返回安全错误提示。
- `api.topic(name, permission, *, schema=None)` 注册受权限保护的跨插件数据主题（正则 `^[a-z][a-z0-9_.:/-]{1,95}$`）。有权限的用户在 `/api/bootstrap` 的 `topics` 中可见该主题元数据。
- `peer.user.username`、`peer.user.role`、`peer.root`、`peer.can(permission)`、`peer.ws`、`peer.state`（字典，使用插件名作键）、`peer.spawn(coro)`（连接释放时取消）、`await peer.send(dict)`、`await peer.send_text(json_str)`、`await peer.send_packet(packet)`。
- `api.on(event, async_fn)` 支持 startup()、shutdown()、connect(peer)、disconnect(peer)。断开时先执行清理回调再取消剩余任务，后台输出必须停止。驱动的独立看门狗不能依赖浏览器回调。
- `api.metadata(hello=fn, health=fn)` 用无参同步函数提供纯数据字典，在 `extensions[pluginId]` 内返回，仅包含对本插件所有可用用户开放的字段。
- `api.stream('/video', permission, async_handler)` 供独立二进制 WebSocket 使用，接口做来源与会话检查，`handler(request)` 在 `await ws.prepare(request)` 后即可流式传输，完成后返回 ws。网关在准备响应时自动登记已鉴权的 WebSocket，保留 `request['track'](ws)` 作为显式登记方式。登出与撤权同时关闭各通道。

### 二进制数据包与跨插件主题总线

从 0.1.1 起，主 WebSocket 可以承载低频的大块数组。插件先用 `api.metadata` 声明能力，前端在有权限的订阅操作中显式选择。后端通过 `packet = api.packet(metadata, payload, topic=None)` 生成不可变字节串，再由 `await peer.send_packet(packet)` 发送。前端用 `api.on('binary', (meta, bytes) => …)` 接收当前插件的数据，`bytes` 是 Uint8Array 视图。发送前仍须校验订阅者权限、可见性和当前订阅。插件 ID 来自注册上下文。分发范围不提供同进程安全隔离。

包头是 ASCII 字符串 `FDP1`、小端 uint32 头长、UTF-8 JSON 对象 `{"plugin":"example","topic":"example.sample","meta":{}}`（未指定 `topic` 时省略该字段）和补至 8 字节对齐的零值字节，后接原始负载。JSON 头最多 64 KiB，负载最多 8 MiB。插件定义元数据和数组元素类型，并检查长度、形状、范围。没有协商时保持 JSON 兼容。相机仍使用专用的鉴权视频连接，避免连续视频帧挤占控制消息。

跨插件主题总线（API 2）：

- 前端插件可通过 `api.publishTopic(topic, data, meta={})` 在页内发布结构化对象或 `Uint8Array` 数据。
- 前端插件可通过 `const off = api.onTopic(pattern, (data, meta) => ...)` 订阅精确主题（如 `telemetry.odom`）或前缀通配符（以 `.*` 结尾，如 `telemetry.*`）。返回注销函数，且插件卸载/初始化失败时自动清理。
- 当后端发送携带 `topic`（或 `meta.topic`）的 `FDP1` 二进制数据包时，`pluginHost` 同时触发所属插件的 `api.on('binary', ...)`（保持 API 1 兼容）以及匹配该主题的跨插件 `api.onTopic(topic, ...)` 订阅者。

ROS 2 插件协商 `packed: true` 后，用 X、Y、Z、强度四列小端 int32 表示点云，各列数值除以 1000 即得到原有三位小数。坐标过大时整包改用 float64。代价图使用有符号 int8，保留未知值 −1。数据与上次相同时复用绘制几何，仍更新消息时间戳。

## 前端契约

- `activate(api)` 可以异步，但应尽快完成注册。长驻逻辑放在 `api.on('start',fn)`。样式通过 `api.style('style.css')` 载入插件目录中的文件，选择器限定在插件下。图标使用 `api.icon(name,size)`。可动态导入较重的编辑器或渲染器。不能依赖其他可选插件始终启用。
- `api.pane({type,title,description,icon,topic,permission,mount,dirty,detailWidth,detailHeight})` 注册窗口，自动生成 `pane.<type>` 命令。type 全局唯一、稳定。topic 可为字符串或 `(extension)=>string`。可选 `dirty(id)` 用于关闭和覆盖前的未保存保护。`mount(el,ctx)` 同步返回带有可选 `destroy()`、`resize(width,height)`、`detail(level)`、`message(msg)`、`sample(key,data)`、`topic()` 的对象。折叠、切标签页、掉线时卸载视图并 abort 其 signal，永久关闭另触发 release。插件负责保存编辑草稿等短期状态。尺寸只有 `detail`、`summary` 两档，默认宽 440、高 240，任一不足即摘要。也可用 `.pane-body[data-detail=summary]`。尺寸变化不应重建整个会话。
- ctx 有 `id,type,hostId,host,params,signal,send,request,notify,can,setTopic,status,getSample,isConnected,extension`。其中 `ctx.hostId` 为当前窗口绑定的稳定主机标识，`ctx.host()` 返回对应的脱敏主机对象，`ctx.request` 与 `ctx.send` 对非 `local` 窗口自动附带 `hostId` 与当前 `hostGeneration`。params 用于可安全序列化的布局选项，旧版文件参数由工作区加载器迁入 `params`。通过 `ctx.setParams(object)` 持久化，不能放凭证、命令正文、草稿、终端缓冲等。
- `api.preset(key,title,icon,()=>tree,order=100)` 注册预制布局，使用 `api.split('x'|'y',ratio,a,b)` 和 `api.leaf(type,hostId?)` 生成新树。工作台自动提供 `preset.<key>` 命令，保留此前画布并在新标签页打开该布局。`api.openPane(type,{title,params,hostId,beforeOpen})` 在当前画布打开浮动窗口（可固定置顶 Pin，或按住 Shift 拖入分窗区域停靠/交换，也可从画布标题栏按住 Shift 拖出为浮动窗口），beforeOpen(id) 同步返回 false 可取消。不得在恢复布局时自动执行已保存的命令。
- `api.command({id,title,description,icon,aliases,keys,permission,when,allowEditing,run})` 注册命令与快捷键。`keys` 可为 `'Ctrl+Shift+KeyU'` 或数组，按 KeyboardEvent.code 匹配，快捷键与已有命令冲突时保留新命令、提示重新分配按键。操作员可在“快捷键”里搜索命令、录制和还原绑定，覆盖项存储在 `fielddeck.shortcuts.v1`，默认键位保留供还原。`shortcut` 只用于连续按键或指针操作的说明。默认编辑时忽略。when(context) 判断上下文，run(context) 执行。`api.context()` 返回当前焦点的 `{id,type,hostId,editing}`。使用 `api.execute(id)` 调用，`api.palette(prefix)` 打开面板。插件命令 ID 应带插件前缀。
- `api.provider({prefix,label,short,placeholder,icon,empty,delay,permission,query})` 增加前缀搜索，`query(text)` 返回或解析为 `[{key,title,description,tag,icon,action}]` 或 `{rows,note}`。`api.tasks(async()=>rows)` 将同样格式的行添加到默认搜索。
- `api.request(op,fields={})` 返回 Promise，`api.send({op,...})` 返回是否已发送。`api.url('/video')` 生成同主机 WebSocket 地址。按 `api.hostId` / `ctx.hostId` 隔离资源。多机辅助接口提供 `api.hosts()`（当前用户可见的脱敏主机列表，含已连接的 `remotePlugins` 与 `missingRequirements`）、`api.host(hostId)`、`api.activeHost()`、`api.setPaneHost(paneId, hostId)` 与 `api.linkSelector(hostId, options)`（零依赖多链路端点选择器，按优先级与实测 RTT 择优，内置 `minHoldMs` / `hysteresisMs` / `switchMarginMs` 防抖迟滞与断线即时切换，且严格限定单主机边界）。核心 WebSocket 内置 `hosts.list`、`hosts.link`、`hosts.probe` 与 `hosts.reportLink` 操作。另有 hostname、user、manifest、can(permission)、hasPane(type)、isConnected()、editing(target)、notify(text)、extension()、getSample(key)、publish(key,data)、publishTopic(topic,data,meta)、onTopic(pattern,fn)。
- `api.visible()` 返回已挂载的 [{id,type}]，`api.layout()` 返回当前画布全部叶节点，含折叠窗口。`api.on(event,fn)` 支持 start()、connect(extension)、disconnect()、visibility(visible)、message(msg)、release(id,type)、tick()（每秒）、theme(mode, info)（首参恒为 `'dark' | 'light'` 保持兼容，第二参提供 `{id, scheme, density}`）。消息仅在未被 request 消费时广播。全局状态和输入独立于窗口。每次重新连接先收到 connect 后重新挂载视图。
- `api.theme({id,title,scheme,description,pair,density,css,permission,mount})` 注册插件主题：校验 `id`（`^[a-z][a-z0-9_-]{0,47}$`）、`scheme`（`'dark' | 'light'`）与可选 `density`（`'compact' | 'comfortable' | 'spacious'`）；可选 `css` 为插件目录内相对 `.css` 路径（禁止 `..` 与跨源）；可选 `mount(ctx)` 提供动态主题生命周期钩子（含 `{id,scheme,density,root,body,frame,canvas,floatingLayer,onLayout,signal}`），切换主题或卸载插件时自动中止 `signal` 并调用 `handle.destroy()`。主机级主题也可经由 `FIELDDECK_THEME_DIRS` / `--theme-dir` / `~/.config/fielddeck/themes` 以 `theme.json` 发现。
- `api.inputSource(...)`、`api.input(...)`、`api.inputTarget(...)`、`api.inputMapper(...)` 与 `api.emitIntent(...)` 由输入路由分发，见下节。
- `api.settings({title,permission,mount(el)})` 注册设置区，`api.toolbar({id,title,icon,permission,run,danger,when})` 增加顶栏操作。`api.status({mode,protocol,domain,streams})` 设置运行标识与状态栏，`api.status(null)` 恢复通用工作台状态。只应在对应资源活跃时更新。通过 `api.dialog(title,HTMLElement)` 展示确认信息，返回 dialog 元素。

## 统一输入与三段式管线

设备的采集、映射、控制权限与可视化分离。通过 `api.inputSource({id,permission,read})` 注册一个同步数据源，`api.readInput(id)` 取样，数据源不可用时返回 undefined。内核提供 `gamepads`，值是当前已连接的浏览器手柄数组。异步设备把最近一份样本缓存在插件中，并在断开或样本过期时失效。内核不把任意设备自动映射为控制命令。

### 三段式管线（API 2：`Source -> Mapper -> Target + Host Lease`）

- `api.inputTarget({id, permission, exclusive, hostId, when, apply(intent, lease), reset(reason)})`：
  - 声明可寻址控制目标，绑定显式 `hostId`（字符串或同步函数，默认 `boot.hostId || 'local'`）。
  - 内核维护单调递增租约 `lease = { hostId, targetId, owner, seq }`，并与旧版 `api.input` 共享 `exclusive` 互斥组仲裁。
  - 当 `hostId` 变化（`'host-changed'`）、`when()` 变为 false（`'inactive'`）、互斥组冲突（`'conflict'`）或失焦/编辑/断连（`'blur' | 'editing' | 'disconnect'`）时，内核立即调用 `reset(reason)` 并递增租约 `seq`，防止旧主机指令跨切换泄漏。
- `api.inputMapper({id, permission, source, target, when, map(sample, ctx)})`：
  - 在 50 ms 轮询周期内读取 `source`，调用 `map(sample, { now, hostId, context })` 生成意图对象（返回 `null`/`undefined` 跳过），仅在目标拥有互斥组且未处于切换复位帧时，连同当前 `lease` 投递给 `target.apply(intent, lease)`。
- `api.emitIntent(targetId, intent)`：
  - 供按键或 UI 离散事件驱动的映射器直接投递意图，复用相同的权限、互斥组与主机租约保护。

### 兼容消费者（API 1：`api.input`）

`api.input({id,permission,exclusive,when,handle,pointer,release,poll,reset})` 注册输入消费者。各回调均为同步函数。

- `when()` 是纯条件，判断当前画布、权限、连接与目标。保持计算轻量，内部避免调用 `ownsInput`。若同一 `exclusive` 组有多个消费者同时符合条件，该组暂停接收，先前的消费者收到复位。可用 `api.ownsInput(id)` 检查是否能接收输入。
- `handle(event)` 处理命令分发后剩余的按键，`pointer(event)` 处理指针按下、移动与菜单事件。返回 true 表示消费该事件。移动处理仅跟踪本插件已捕获的指针。即使焦点移入编辑器，`release(event)` 仍接收 keyup、pointerup、pointercancel 与 pointerout，用于清除旧状态。
- `poll(now)` 约每 50 ms 接收一次单调时钟值，不能当作硬实时定时器。页面隐藏、焦点丢失和编辑期间暂停采样。`reset(reason)` 负责释放按键和已有控制，回调应可重复调用。画布切换、断链或出现竞争时需要回中，不能用恢复后的第一次采样重放旧指令。
- 输入状态独立于 `mount`。诊断窗口折叠时销毁绘制器，设备仍可工作。目标侧必须独立执行权限和超时检查。完整参考实现见外部插件仓库 `fielddeck-plugin-ros2`（`web/index.js` 与 `web/input.js`）。

## 组合验证

- `node checks/plugin_smoke.mjs` 检查 API 1 注册、热键冲突、输入组互斥、权限与画布迁移。
- `node checks/plugin_api2_smoke.mjs` 检查 API 2 协议协商、跨插件主题总线（精确/通配符/`FDP1` 二进制包路由）与三段式输入管线（互斥暂停、主机切换自动复位与租约递增、`emitIntent`）。
- `node checks/hosts_smoke.mjs` 检查 `model.js`、`workspace.js` 的 `hostId` 校验与保留，以及 `pluginHost` 的 `api.hosts()`/`api.host()`/`setPaneHost` 与输入目标切换复位。
- `node checks/link_selector_smoke.mjs` 检查 `web/link-selector.js` 的多链路优先级排序、断线即时切换、防抖迟滞、`reportLink` 上报与严格单主机边界。
- `node checks/dev_plugins.mjs` 验证文件与终端以两种顺序装载或单独启用。
- `node checks/themes_smoke.mjs` 验证内置/主机/插件主题注册、深浅配对切换、界面密度预设、自定义 CSS、动态主题 `mount`/`onLayout`/`destroy` 生命周期与路径安全校验。
- `python checks/themes_smoke.py` 验证 `server/themes.py` 发现与严格校验、符号链接/路径穿越/超大 CSS 拦截、`/api/bootstrap` 暴露与 `/themes/<id>/<file>` 鉴权分发。
- `python checks/kernel_smoke.py` 在回环地址上启动独立 SQLite 认证数据库，验证操作鉴权、会话撤销和专用流。
- `python checks/plugin_api2_smoke.py` 验证清单校验、拓扑依赖排序、循环/缺失依赖检测、外部依赖只读检测、`FIELDDECK_PLUGIN_DIRS` 外部插件双端加载与路径穿越/符号链接拦截，以及 `FDP1` 主题封包。
- `python checks/hosts_smoke.py` 验证 `hosts.json` 严格校验、SSH 选项注入拦截、公开视图脱敏、无回退跨主机路由、连接代次保护与传输适配器清理。
- `python checks/ssh_transport_smoke.py` 验证 Layer 1 零安装 SSH/SFTP 传输层、严格 OpenSSH 参数、远端系统采样、PTY 清理及 HTTP/SFTP 文件上传下载与管理。
- `python checks/remote_transport_smoke.py` 在回环地址拉起真实 `remote_server.py` 子进程，验证 stdin 令牌鉴权（401 拒绝无令牌/错令牌）、`missingRequirements` 提示、RPC 与 `FDP1` 二进制转发、`close_peer` 清理与 stdin EOF 看门狗退出。
- 服务端测试、浏览器回归和受控实测的边界见[部署说明](../scripts/DEPLOY.md)。
