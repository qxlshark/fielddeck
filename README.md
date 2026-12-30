# Fielddeck 0.3.1 · 多主机设备工作台

从局域网浏览器打开 `https://<host>:8765/`（示例 `https://device.local:8765/`）。在同一页组合多台主机的设备监控、服务、项目文件（含同机复制、跨窗格拖拽与递归文件夹上传）、终端以及外部领域插件视图。0.3.1 在 0.3.0 多主机与插件 API 2 基线之上补齐了 **通用递归容器窗口（Container）** 与 **完整外观/主题系统**（`--fd-*` 语义 Design Tokens、3 档密度预设、自定义 CSS 编辑器、主机主题目录与插件 `api.theme` 生命周期钩子），并将领域插件彻底解耦到独立外部仓库。参考[部署说明](scripts/DEPLOY.md)、[TLS 与自签证书指南](docs/tls-guide.md)、[插件接口与最小示例](docs/plugins.md)、[版本路线](docs/roadmap.md)和[多主机组网规划](docs/networking.md)。

## 画廊 / Gallery

![Fielddeck Visual Gallery](gallery/showcase.png)

<details>
<summary>查看全部 10 张全分辨率原图（4:3 / 16:9 / 21:9 / 32:9 / 9:16 · 深浅双色）</summary>

| 编号 | 比例 | 主题 | 场景说明 | 原图 |
| --- | --- | --- | --- | --- |
| **a** | 4:3 | 深色 | 系统运维总览（设备概述、htop 进程监控、网络吞吐曲线与 systemd 实时日志） | [a-dark-4x3-system-ops.png](gallery/a-dark-4x3-system-ops.png) |
| **b** | 21:9 | 浅色 | 代码编辑与终端调试（CodeMirror 6、GNU GDB-TUI 源码断点视图与服务管理） | [b-light-21x9-dev-gdb-tui.png](gallery/b-light-21x9-dev-gdb-tui.png) |
| **c** | 16:9 | 深色 | 浮动窗口置顶层叠（Pin）与按住 Shift 触发的五区拆分/互换停靠辅助覆盖层 | [c-dark-16x9-floating-shift-dock.png](gallery/c-dark-16x9-floating-shift-dock.png) |
| **d** | 4:3 | 浅色 | 双窗格文件管理（栅格图片在线预览、CodeMirror 6 编辑、共享剪贴板与跨窗格拖放提示） | [d-light-4x3-files-preview-dnd.png](gallery/d-light-4x3-files-preview-dnd.png) |
| **e** | 32:9 | 深色 | 跨 `@edge-node-01` / `@compute-rack-02` / `@rover-sim-03` 三主机全景运维画布 | [e-dark-32x9-multihost-panoramic.png](gallery/e-dark-32x9-multihost-panoramic.png) |
| **f** | 9:16 | 深色 | 副屏竖屏调试栈（GDB-TUI 断点堆栈 + CodeMirror 6 源码 + 紧凑 htop） | [f-dark-9x16-portrait-debug.png](gallery/f-dark-9x16-portrait-debug.png) |
| **g** | 16:9 | 浅色 | 展开左侧工作站导航与画布列表，叠加 `Ctrl+Shift+P` 命令面板快捷搜索 | [g-light-16x9-palette-sidebar.png](gallery/g-light-16x9-palette-sidebar.png) |
| **h** | 4:3 | 深色 | 双独立 PTY 终端 TUI 套件（GDB-TUI 源码断点调试 + lazygit 分栏差异视图） | [h-dark-4x3-terminal-tui-suite.png](gallery/h-dark-4x3-terminal-tui-suite.png) |
| **i** | 16:9 | 深色 | 外部插件 `fielddeck-plugin-ros2` 联调视图（三维点云、前视相机流、全局代价图与遥控） | [i-dark-16x9-plugin-ros2.png](gallery/i-dark-16x9-plugin-ros2.png) |
| **j** | 16:9 | 深色 | 外部插件 `fielddeck-plugin-mc` 联调视图（多实例管理、配置编辑与双共享控制台） | [j-dark-16x9-plugin-mc.png](gallery/j-dark-16x9-plugin-mc.png) |

</details>

## 首次登录

在具有目标主机 SSH 权限的 PC 终端执行以下命令，第一条用于核对当前自签证书的 SHA-256 指纹，第二条只在初始化后、首次改密前可用。

```powershell
ssh <host> "openssl x509 -in ~/.config/fielddeck/server.crt -noout -fingerprint -sha256"
ssh <host> "cat ~/.config/fielddeck/identity/initial-password"
```

初始账号为 `admin`。首次登录只允许更换密码，修改成功后初始密码文件自动删除。勾选“保持登录”后有效期为 7 天，取消勾选为 12 小时。右上角账号菜单可改密码或退出。登录一次，当前浏览器同一站点中的各窗口共用会话。原先的配对令牌已停用。

**各角色权限**

| 角色 | 可执行的操作 |
| --- | --- |
| viewer 只读用户 | 查看设备、进程基本信息、网络概览、服务清单及已启用外部插件的只读视图 |
| operator 操作员 | 只读权限及已启用外部插件授予操作员的控制能力（如 `ros2.drive`、`mc.control`） |
| admin 管理员 | 操作员权限、进程命令行、网络连接详情、日志、白名单服务操作、文件读写、Bash、项目任务及外部插件管理能力 |

管理员可以使用网关运行账号的 Bash，会拥有该 Linux 用户能访问的资源。文件根目录及可管理服务清单仅约束相应插件的操作。只给受信任的用户分配管理员。布局以浏览器站点为单位共用，窗口存在不代表当前账号有权读取内容。

## 内置核心插件与外部插件

Fielddeck 核心内置 4 个通用基础设施插件，默认全部启用；业务与领域插件作为独立外部插件仓库维护，通过 `FIELDDECK_PLUGIN_DIRS` 或 `~/.config/fielddeck/plugin-dirs` 按需装载。

| 插件标识 | 预设和窗口 | 行为 |
| --- | --- | --- |
| `system` | 设备监控 · 设备概述、任务管理器、网络监控、资源监控 (htop) | 查看 CPU、每核使用率、GPU、温度、内存、文件系统、网卡与吞吐历史；提供紧凑类 `htop` 实时监控窗格。点击表头排序，可筛选和暂停进程列表。管理员可查看系统允许读取的进程命令行和连接端点。 |
| `services` | 服务管理 | 切换系统服务、用户服务，搜索名称并点选服务。管理员可以跟随日志，确认后启动、停止、重启、启用或禁用白名单中的服务。切换自启不会同时启动或停止服务。 |
| `terminal` | 终端与文件 · Bash 终端 | 独立 Linux PTY，xterm.js 按需加载。可跟文件插件一起或单独使用。 |
| `files` | 终端与文件 · 文件浏览 | 浏览、搜索、新建目录、重命名、删除、同机文件/目录复制、跨窗格拖拽复制（按住 `Shift` 移动）、跨窗格共享剪贴板、递归文件夹拖拽上传及同源 HTTPS 流式上传/下载；支持 CodeMirror 6 查看编辑与 Ctrl + S 原子保存、安全栅格图片在线预览及二进制/大文件信息下载卡片；跨主机无缝经 SFTP 透明执行。 |

**独立外部插件仓库（Plugin API 2）**：

- `fielddeck-plugin-ros2`：ROS 2 遥测、点云与代价图 `FDP1` 二进制打包、独立 `/video` H.264/JPEG 视频流、键鼠/手柄运动控制、仓库仿真器、体素建图节点与 Jetson 原生 EGL 相机。
- `fielddeck-plugin-mc`：基于 `tmux` 的多实例 Minecraft 服务端托管、崩溃自动重启、多窗格共享日志终端与非阻塞目录磁盘统计。
- `fielddeck-plugin-jikimao`：纯前端（`scope: "client"`）主题与趣味互动示例插件，通过 `api.theme` 注入动态主题与装饰层，并提供纯本地点击回弹音效窗格。

加载需要特定运行时环境的外部插件（例如 ROS 2 或 Conda）时，可在 `~/.config/fielddeck/pre-start.sh` 中编写环境初始化脚本，`scripts/serve.sh` 会在启动网关前自动 `source` 该钩子，核心代码无需硬编码任何领域环境。

首次打开默认进入“设备监控”。旧工作区保留标签页、命名、焦点与分栏，新增预设首次加入第一个标签页。通过命令面板搜索“打开预设布局”可在新标签中打开原始模板。权限不足或禁用插件时，旧窗口保留原位置并显示不可用。

**声明式画布预设（`presets.json`）**：可在 `~/.config/fielddeck/presets.json`（或通过 `--presets` / `FIELDDECK_PRESETS` 指定）以 JSON 声明机器专属画布模板（支持分栏树 `tree`、跨主机 `hostId`、初始 `params` 与浮动窗口 `floats`，并可按 `order` 排序或覆盖同名插件预设）：

```json
{
  "presets": [
    {
      "key": "ops_console",
      "title": "运维看板",
      "icon": "pulse",
      "order": 10,
      "tree": {
        "axis": "x",
        "ratio": 0.45,
        "a": { "type": "htop" },
        "b": { "type": "files", "params": { "path": "/", "type": "dir" } }
      }
    }
  ]
}
```

**文件编辑**支持已有、可安全替换的 UTF-8 普通文件，最多 256 KiB。较大的文本可查看开头部分。符号链接、硬链接、敏感文件名等受限。保存前检查文件版本，变化时保留草稿供用户处理。写入使用同目录临时文件和原子替换。草稿存于内存，折叠、切画布或临时断线后仍可恢复，刷新、退出及会话失效后不能依靠它恢复内容。项目有专门的 Git 工具需求时将另设插件。

## 安装与 CLI

可通过 `pyproject.toml` 在开发环境中以可编辑方式安装，获得 `fielddeck` 命令：

```bash
python3 -m pip install -e .
fielddeck version
fielddeck gateway --host 127.0.0.1 --port 8765 --hosts ~/.config/fielddeck/hosts.json
fielddeck accounts list
fielddeck remote-server --plugins system,files --root /srv/project --port 0
```

也支持直接运行 `python3 -m server.cli <command>` 或现有 `bash scripts/serve.sh <gateway|accounts>`。身份认证仅依赖 Python 标准库 `sqlite3` 与 `hashlib.scrypt`（无需 Django），运行时仅需 `aiohttp` 与 `psutil`。

## 多主机运维与分层传输

在网关配置目录提供 `hosts.json`（或通过 `--hosts` / `FIELDDECK_HOSTS` 指定）后，即可在同一画布中为任意窗格绑定独立目标主机（`@<主机名>`），禁止静默回退到本机：

- **Layer 1（`transport: "ssh"`）**：目标机无需安装 Fielddeck。网关直接通过严格配置的 OpenSSH（`BatchMode=yes`、`StrictHostKeyChecking=yes`、`ForwardAgent=no`）与 SFTP 提供远端设备监控、Bash PTY 终端、文件浏览/编辑/管理与流式上传下载。
- **Layer 2（`transport: "remote"` / `"peer"`）**：类 VS Code Remote 模式。网关通过 SSH 本地端口转发按需拉起回环监听的无头 `fielddeck remote-server`，仅通过 `stdin` 传递单次临时令牌（不入命令行参数或环境变量），父进程/隧道断开时经 `stdin` EOF 看门狗自动退出；仅加载服务端插件，缺少外部依赖时以结构化 `missingRequirements` 与安装提示回报，绝不自动安装外部软件。
- **多链路端点选择**：视频/流媒体/遥测插件可调用 `api.linkSelector(hostId, options)`，结合优先级（`lan` > `direct` > `tailscale` > `frp` > `relay`）、实测 RTT 与防抖迟滞策略择优并自动故障切换，同时通过 `hosts.reportLink` 将当前链路路径与时延上报至工作台角标提示。

## 画布与分窗

顶栏显示工作站标签页。点标签旁的 **+** 打开空白标签页。每个标签页有自己的画布列表、窗口树、焦点和布局名称。切换标签页时，后台 Bash 会继续运行，返回时可看到期间产生的输出。终端在页面关闭、账号退出或网关断链后释放。

悬停左边缘展开侧栏，点画布旁的铅笔改名，点列表末尾的 **+ 新建** 创建画布。新画布可从空窗口或内置预设开始。编辑会保存在此浏览器。同名画布可以存在于不同标签页。关闭整个标签页时，会一并关闭其中的画布和终端。

支持将窗口拖出为**浮动窗口**、置顶层叠以及按住 **Shift** 拖回分栏或交换位置；内置**递归容器窗口（Container）**可将任意一组窗格（甚至子容器）成组移动、折叠、浮动或分栏停靠（按住 `Shift` 拖至容器内部与子窗口交互，悬停容器标题栏 1 秒切换为容器整体外层交互）。点击窗格标题栏的减号折叠窗口，或在窗口菜单里放大显示。点 **添加窗口** 或使用拆分热键会得到一个空窗口，可以从窗口库选择内容。拖动分隔线可调整大小。左侧 **窗口树** 可对根窗口或任意窗口组进行拆分、整组折叠与还原。

## 外观与主题

在右上角设置（**外观与主题**）或命令面板中可切换内置深浅主题、3 档布局密度（`紧凑` / `标准` / `宽松`）或编写即时生效的自定义 CSS（支持导入/导出 `.css`）；也支持在 `~/.config/fielddeck/themes/`（或 `FIELDDECK_THEME_DIRS`）放置主机主题目录，或通过插件 `api.theme` 注入完整动态主题与生命周期装饰。

| 操作 | 桌面快捷键 |
| --- | --- |
| 打开命令面板 | Ctrl + Shift + P |
| 向右 / 向下拆分 | Alt + Shift + 加号 / 减号 |
| 自动选择拆分方向 | Alt + Shift + D |
| 关闭当前窗口 | Ctrl + Shift + W |
| 聚焦相邻窗口 | Alt + 方向键 |
| 循环焦点 | Alt + PageUp / PageDown |
| 调整大小 | Alt + Shift + 方向键 |
| 放大 / 还原 | Alt + Shift + Z |

在侧栏或命令面板打开 **快捷键**。输入功能名、插件名或按键即可搜索。点击右侧键位录制新的组合，Esc 取消，点“还原”恢复默认。新绑定会保存在当前浏览器。插件快捷键冲突时，命令仍能在面板运行。部分系统或浏览器会抢占快捷键，此时可以改绑或使用窗口菜单。拆分、定向焦点和调宽沿用 [Windows Terminal 窗格约定](https://learn.microsoft.com/en-us/windows/terminal/panes)。

## 命令面板

按 **Ctrl + Shift + P** 或点顶栏的命令按钮。用方向键选择，Enter 执行，Esc 关闭。

| 输入 | 操作 |
| --- | --- |
| 普通文字，如 `向左拆分`、`另存为`、`检查工作目录磁盘空间` | 匹配内置命令和项目任务的标题、简介等字段 |
| `> pwd` | 打开新的 Bash 标签页，在项目工作目录执行命令 |
| `?tasks.json` | 搜索目标主机项目根目录下的文件名及路径。选择文件会在当前画布的浮动窗口预览文本，选择目录会展开其内容 |

内置命令包括向四个方向拆分、关闭当前窗口、布局另存为、布局搜索、账号与登录、打开预设、切换标签页。**保存当前窗口布局为…** 在本标签页创建独立副本，并保留原画布为当前画布。重名时会询问是否覆盖。布局搜索仅列出当前标签页的画布，标签页搜索列出所有工作站标签。

在网关的文件根目录编辑 [`.fdeck/tasks.json`](.fdeck/tasks.json)。重新打开命令面板即可读取修改。每个 Bash 任务可指定标题、简介和命令。可选的 `requires` 字段填写单个能力名称（例如 `services.read` 或外部插件能力 `ros2.read`），用于在不具备对应功能时隐藏任务。以下示例适用于任何启用终端的部署。

```json
{
  "tasks": [
    {
      "type": "bash",
      "title": "查看当前目录",
      "description": "列出项目根目录中的文件。",
      "command": "pwd && ls -la"
    }
  ]
}
```

项目任务和手输命令均使用独立 PTY 与 Bash 进程，从服务账户的初始环境启动。已有终端中的 `cd` 或 `export` 只影响该终端。重新载入页面会恢复标签和布局，Bash 命令仅在手动选中执行时运行。文件搜索使用项目根下的相对路径，文本预览支持 UTF-8。

项目中的任务可以执行任意 Bash 命令。运行前请检查命令内容与项目来源。

## 模块与扩展

- [网关](server/bridge.py)负责 TLS、身份检查和连接，[服务端内核](server/kernel.py)分发经过授权的操作，[插件清单与加载器](server/manifest.py)负责内置与外部插件发现、依赖排序与外部依赖只读检测。[前端宿主](web/plugin-host.js)、[命令表](web/commands.js)和[输入路由](web/input-router.js)不依赖任何特定业务窗口。
- 业务与领域插件（如 `fielddeck-plugin-ros2`、`fielddeck-plugin-mc`）通过 `FIELDDECK_PLUGIN_DIRS` / `~/.config/fielddeck/plugin-dirs` 挂载，并可通过 `~/.config/fielddeck/pre-start.sh` 准备运行时环境。
- [操作与发布](scripts/DEPLOY.md)列出插件选择、外部插件挂载、服务白名单、账号管理、环境要求与隔离测试。开发新插件时按[插件 API 2](docs/plugins.md)分别注册清单、后端能力、跨插件主题与窗口，避免将业务逻辑添加到工作台入口。

## 许可证

本项目基于 [MIT License](LICENSE) 开源。
