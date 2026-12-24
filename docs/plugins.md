# Fielddeck 插件 API 1

工作台负责登录、授权、连接、事件分发、标签页、分窗、快捷键、全局输入生命周期。默认包由可分离的本地插件组成。服务端和前端插件都是受信任的应用代码，享有同进程权限。禁止把未审核的脚本直接交给用户安装。安装、升级和远端设备连接留给第六阶段。对于需要用到的全局配置项，优先通过显式提案统一加入接口。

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
- `peer.user.username`、`peer.user.role`、`peer.root`、`peer.can(permission)`、`peer.ws`、`peer.state`（字典，使用插件名作键）、`peer.spawn(coro)`（连接释放时取消）、`await peer.send(dict)`、`await peer.send_text(json_str)`。
- `api.on(event, async_fn)` 支持 startup()、shutdown()、connect(peer)、disconnect(peer)。断开时先执行清理回调再取消剩余任务，后台输出必须停止。驱动的独立看门狗不能依赖浏览器回调。
- `api.metadata(hello=fn, health=fn)` 用无参同步函数提供纯数据字典，在 `extensions[pluginId]` 内返回，仅包含对本插件所有可用用户开放的字段。
- `api.stream('/video', permission, async_handler)` 供独立二进制 WebSocket 使用，接口做来源与会话检查，`handler(request)` 在 `await ws.prepare(request)` 后即可流式传输，完成后返回 ws。网关在准备响应时自动登记已鉴权的 WebSocket，保留 `request['track'](ws)` 作为显式登记方式。登出与撤权同时关闭各通道。

### 可选的二进制数据包

从 0.1.1 起，主 WebSocket 可以承载低频的大块数组。插件先用 `api.metadata` 声明能力，前端在有权限的订阅操作中显式选择。后端通过 `packet = api.packet(metadata, payload)` 生成不可变字节串，再由 `await peer.send_packet(packet)` 发送。前端用 `api.on('binary', (meta, bytes) => …)` 接收当前插件的数据，`bytes` 是 Uint8Array 视图。发送前仍须校验订阅者权限、可见性和当前订阅。插件 ID 来自注册上下文。分发范围不提供同进程安全隔离。

包头是 ASCII 字符串 `FDP1`、小端 uint32 头长、UTF-8 JSON 对象 `{"plugin":"example","meta":{}}` 和补至 8 字节对齐的零值字节，后接原始负载。JSON 头最多 64 KiB，负载最多 8 MiB。插件定义元数据和数组元素类型，并检查长度、形状、范围。没有协商时保持 JSON 兼容。相机仍使用专用的鉴权视频连接，避免连续视频帧挤占控制消息。

ROS 2 插件协商 `packed: true` 后，用 X、Y、Z、强度四列小端 int32 表示点云，各列数值除以 1000 即得到原有三位小数。坐标过大时整包改用 float64。代价图使用有符号 int8，保留未知值 −1。数据与上次相同时复用绘制几何，仍更新消息时间戳。

## 前端契约

- `activate(api)` 可以异步，但应尽快完成注册。长驻逻辑放在 `api.on('start',fn)`。样式通过 `api.style('style.css')` 载入插件目录中的文件，选择器限定在插件下。图标使用 `api.icon(name,size)`。可动态导入较重的编辑器或渲染器。不能依赖其他可选插件始终启用。
- `api.pane({type,title,description,icon,topic,permission,mount,dirty,detailWidth,detailHeight})` 注册窗口，自动生成 `pane.<type>` 命令。type 全局唯一、稳定。topic 可为字符串或 `(extension)=>string`。可选 `dirty(id)` 用于关闭和覆盖前的未保存保护。`mount(el,ctx)` 同步返回带有可选 `destroy()`、`resize(width,height)`、`detail(level)`、`message(msg)`、`sample(key,data)`、`topic()` 的对象。折叠、切标签页、掉线时卸载视图并 abort 其 signal，永久关闭另触发 release。插件负责保存编辑草稿等短期状态。尺寸只有 `detail`、`summary` 两档，默认宽 440、高 240，任一不足即摘要。也可用 `.pane-body[data-detail=summary]`。尺寸变化不应重建整个会话。
- ctx 有 `id,type,params,signal,send,request,notify,can,setTopic,status,getSample,isConnected,extension`。params 用于可安全序列化的布局选项，旧版文件参数由工作区加载器迁入 `params`。通过 `ctx.setParams(object)` 持久化，不能放凭证、命令正文、草稿、终端缓冲等。
- `api.preset(key,title,icon,()=>tree,order=100)` 注册预制布局，使用 `api.split('x'|'y',ratio,a,b)` 和 `api.leaf(type)` 生成新树。工作台自动提供 `preset.<key>` 命令，保留此前画布并在新标签页打开该布局。`api.openPane(type,{title,params,beforeOpen})` 在当前画布打开浮动窗口（可固定置顶 Pin，或按住 Shift 拖入分窗区域停靠/交换，也可从画布标题栏按住 Shift 拖出为浮动窗口），beforeOpen(id) 同步返回 false 可取消。不得在恢复布局时自动执行已保存的命令。
- `api.command({id,title,description,icon,aliases,keys,permission,when,allowEditing,run})` 注册命令与快捷键。`keys` 可为 `'Ctrl+Shift+KeyU'` 或数组，按 KeyboardEvent.code 匹配，快捷键与已有命令冲突时保留新命令、提示重新分配按键。操作员可在“快捷键”里搜索命令、录制和还原绑定，覆盖项存储在 `fielddeck.shortcuts.v1`，默认键位保留供还原。`shortcut` 只用于连续按键或指针操作的说明。默认编辑时忽略。when(context) 判断上下文，run(context) 执行。`api.context()` 返回当前焦点的 `{id,type,editing}`。使用 `api.execute(id)` 调用，`api.palette(prefix)` 打开面板。插件命令 ID 应带插件前缀。
- `api.provider({prefix,label,short,placeholder,icon,empty,delay,permission,query})` 增加前缀搜索，`query(text)` 返回或解析为 `[{key,title,description,tag,icon,action}]` 或 `{rows,note}`。`api.tasks(async()=>rows)` 将同样格式的行添加到默认搜索。
- `api.request(op,fields={})` 返回 Promise，`api.send({op,...})` 返回是否已发送。`api.url('/video')` 生成同主机 WebSocket 地址。按 `api.hostId` 隔离资源。另有 hostname、user、can(permission)、hasPane(type)、isConnected()、editing(target)、notify(text)、extension()、getSample(key)、publish(key,data)。
- `api.visible()` 返回已挂载的 [{id,type}]，`api.layout()` 返回当前画布全部叶节点，含折叠窗口。`api.on(event,fn)` 支持 start()、connect(extension)、disconnect()、visibility(visible)、message(msg)、release(id,type)、tick()（每秒）、theme(mode)。消息仅在未被 request 消费时广播。全局状态和输入独立于窗口。每次重新连接先收到 connect 后重新挂载视图。
- `api.inputSource(...)` 与 `api.input(...)` 由输入路由分发，见下节。
- `api.settings({title,permission,mount(el)})` 注册设置区，`api.toolbar({id,title,icon,permission,run,danger,when})` 增加顶栏操作。`api.status({mode,protocol,domain,streams})` 设置运行标识与状态栏，`api.status(null)` 恢复通用工作台状态。只应在对应资源活跃时更新。通过 `api.dialog(title,HTMLElement)` 展示确认信息，返回 dialog 元素。

## 统一输入

设备的采集、控制权限与可视化分离。通过 `api.inputSource({id,permission,read})` 注册一个同步数据源，`api.readInput(id)` 取样，数据源不可用时返回 undefined。内核提供 `gamepads`，值是当前已连接的浏览器手柄数组。异步设备把最近一份样本缓存在插件中，并在断开或样本过期时失效。内核不把任意设备自动映射为控制命令。

`api.input({id,permission,exclusive,when,handle,pointer,release,poll,reset})` 注册输入消费者。各回调均为同步函数。

- `when()` 是纯条件，判断当前画布、权限、连接与目标。保持计算轻量，内部避免调用 `ownsInput`。若同一 `exclusive` 组有多个消费者同时符合条件，该组暂停接收，先前的消费者收到复位。可用 `api.ownsInput(id)` 检查是否能接收输入。
- `handle(event)` 处理命令分发后剩余的按键，`pointer(event)` 处理指针按下、移动与菜单事件。返回 true 表示消费该事件。移动处理仅跟踪本插件已捕获的指针。即使焦点移入编辑器，`release(event)` 仍接收 keyup、pointerup、pointercancel 与 pointerout，用于清除旧状态。
- `poll(now)` 约每 50 ms 接收一次单调时钟值，不能当作硬实时定时器。页面隐藏、焦点丢失和编辑期间暂停采样。`reset(reason)` 负责释放按键和已有控制，回调应可重复调用。画布切换、断链或出现竞争时需要回中，不能用恢复后的第一次采样重放旧指令。
- 输入状态独立于 `mount`。诊断窗口折叠时销毁绘制器，设备仍可工作。目标侧必须独立执行权限和超时检查。完整示例见 [ROS 2 注册](../web/plugins/ros2/index.js)与[运动映射](../web/plugins/ros2/input.js)。

## 组合验证

`node checks/plugin_smoke.mjs` 检查注册、热键冲突、输入组互斥、权限与画布迁移。`node checks/dev_plugins.mjs` 验证文件与终端以两种顺序装载或单独启用。`python checks/kernel_smoke.py` 在回环地址上启动独立 SQLite 认证数据库，验证操作鉴权、会话撤销和专用流。服务端测试、浏览器回归和受控实测的边界见[部署说明](../scripts/DEPLOY.md)。
