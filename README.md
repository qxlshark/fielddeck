# Fielddeck 0.3.0 · 多主机设备工作台

从局域网浏览器打开 `https://<host>:8765/`（示例 `https://device.local:8765/`）。在同一页组合多台主机的设备监控、服务、项目文件（含上传下载与管理）、终端与机器人视图。0.3.0 在 0.2.0 单机测试版基础上交付 **插件 API 2**、**多主机目录（`hosts.json`）**、**Layer 1 零安装 OpenSSH/SFTP 传输层**、**Layer 2 按需无头远端工作进程（`fielddeck remote-server`）** 以及 **多链路端点选择器（`api.linkSelector` + `hosts.reportLink`）**。参考[部署说明](scripts/DEPLOY.md)、[TLS 与自签证书指南](docs/tls-guide.md)、[插件接口与最小示例](docs/plugins.md)、[版本路线](docs/roadmap.md)和[多主机组网规划](docs/networking.md)。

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
| viewer 只读用户 | 查看设备、进程基本信息、网络概览、服务清单及已启用的 ROS 2 视图 |
| operator 操作员 | 只读权限及 ROS 2 手动控制、停止和导航目标 |
| admin 管理员 | 操作员权限、进程命令行、网络连接详情、日志、白名单服务操作、文件读写、Bash 和项目任务 |

管理员可以使用网关运行账号的 Bash，会拥有该 Linux 用户能访问的资源。文件根目录及可管理服务清单仅约束相应插件的操作。只给受信任的用户分配管理员。布局以浏览器站点为单位共用，窗口存在不代表当前账号有权读取内容。

## 默认插件和起始画布

| 插件标识 | 预设和窗口 | 行为 |
| --- | --- | --- |
| `system` | 设备监控 · 设备概述、任务管理器、网络监控、资源监控 (htop) | 查看 CPU、每核使用率、GPU、温度、内存、文件系统、网卡与吞吐历史；提供紧凑类 `htop` 实时监控窗格。点击表头排序，可筛选和暂停进程列表。管理员可查看系统允许读取的进程命令行和连接端点。 |
| `services` | 服务管理 | 切换系统服务、用户服务，搜索名称并点选服务。管理员可以跟随日志，确认后启动、停止、重启、启用或禁用白名单中的服务。切换自启不会同时启动或停止服务。 |
| `terminal` | 终端与文件 · Bash 终端 | 独立 Linux PTY，xterm.js 按需加载。可跟文件插件一起或单独使用。 |
| `files` | 终端与文件 · 文件浏览 | 浏览、搜索、新建目录、重命名、删除及通过同源 HTTPS 流式上传/下载项目文件；支持 CodeMirror 6 查看编辑与 Ctrl + S 原子保存、安全栅格图片在线预览及二进制/大文件信息下载卡片；跨主机无缝经 SFTP 透明执行。 |
| `ros2` 可选 | 运行总览、导航与建图、输入调试 | 8 类窗口。示例主机启用仓库仿真，通用运维安装无需 ROS 2。 |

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

也支持直接运行 `python3 -m server.cli <command>` 或现有 `bash scripts/serve.sh <gateway|accounts|sim>`。身份认证仅依赖 Python 标准库 `sqlite3` 与 `hashlib.scrypt`（无需 Django），运行时仅需 `aiohttp` 与 `psutil`。

## 多主机运维与分层传输

在网关配置目录提供 `hosts.json`（或通过 `--hosts` / `FIELDDECK_HOSTS` 指定）后，即可在同一画布中为任意窗格绑定独立目标主机（`@<主机名>`），禁止静默回退到本机：

- **Layer 1（`transport: "ssh"`）**：目标机无需安装 Fielddeck。网关直接通过严格配置的 OpenSSH（`BatchMode=yes`、`StrictHostKeyChecking=yes`、`ForwardAgent=no`）与 SFTP 提供远端设备监控、Bash PTY 终端、文件浏览/编辑/管理与流式上传下载。
- **Layer 2（`transport: "remote"` / `"peer"`）**：类 VS Code Remote 模式。网关通过 SSH 本地端口转发按需拉起回环监听的无头 `fielddeck remote-server`，仅通过 `stdin` 传递单次临时令牌（不入命令行参数或环境变量），父进程/隧道断开时经 `stdin` EOF 看门狗自动退出；仅加载服务端插件，缺少外部依赖时以结构化 `missingRequirements` 与安装提示回报，绝不自动安装外部软件。
- **多链路端点选择**：视频/流媒体/遥测插件可调用 `api.linkSelector(hostId, options)`，结合优先级（`lan` > `direct` > `tailscale` > `frp` > `relay`）、实测 RTT 与防抖迟滞策略择优并自动故障切换，同时通过 `hosts.reportLink` 将当前链路路径与时延上报至工作台角标提示。

## 画布与分窗

顶栏显示工作站标签页。点标签旁的 **+** 打开空白标签页。每个标签页有自己的画布列表、窗口树、焦点和布局名称。切换标签页时，后台 Bash 会继续运行，返回时可看到期间产生的输出。终端在页面关闭、账号退出或网关断链后释放。

悬停左边缘展开侧栏，点画布旁的铅笔改名，点列表末尾的 **+ 新建** 创建画布。新画布可从空窗口或内置预设开始。编辑会保存在此浏览器。同名画布可以存在于不同标签页。关闭整个标签页时，会一并关闭其中的画布和终端。

支持将窗口拖出为**浮动窗口**、置顶层叠以及按住 **Shift** 拖回分栏或交换位置。点击窗格标题栏的减号折叠窗口，或在窗口菜单里放大显示。点 **添加窗口** 或使用拆分热键会得到一个空窗口，可以从窗口库选择内容。拖动分隔线可调整大小。左侧 **窗口树** 可对根窗口或任意窗口组进行拆分、整组折叠与还原。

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
| 普通文字，如 `向左拆分`、`另存为`、`ROS 2 环境` | 匹配内置命令和项目任务的标题、简介等字段 |
| `> pwd` | 打开新的 Bash 标签页，在项目工作目录执行命令 |
| `?tasks.json` | 搜索目标主机项目根目录下的文件名及路径。选择文件会在当前画布的浮动窗口预览文本，选择目录会展开其内容 |

内置命令包括向四个方向拆分、关闭当前窗口、布局另存为、布局搜索、账号与登录、打开预设、切换标签页。**保存当前窗口布局为…** 在本标签页创建独立副本，并保留原画布为当前画布。重名时会询问是否覆盖。布局搜索仅列出当前标签页的画布，标签页搜索列出所有工作站标签。

在网关的文件根目录编辑 [`.fdeck/tasks.json`](.fdeck/tasks.json)。重新打开命令面板即可读取修改。每个 Bash 任务可指定标题、简介和命令。可选的 `requires` 字段填写单个能力名称，例如 `ros2.read`，用于在不具备对应功能时隐藏任务。以下示例适用于任何启用终端的部署。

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

## ROS 2 遥控

以下功能要求启用 `ros2`，且当前画布至少含一个可用的 ROS 2 窗口。

| 输入 | 动作 |
| --- | --- |
| W / S、A / D | 前进 / 后退、左移 / 右移 |
| J / K | 逆时针 / 顺时针旋转 |
| Space 或顶部的停止运动 | 向 ROS 发布停车指令 |
| Shift | 键盘油门，3 倍基础速度 |
| 鼠标按住遥控面板键帽 | 与相应按键相同，松开即释放 |
| 在画布按住 Alt + 鼠标左键拖动 / 右键横拖 | 按位移比例平移 / 旋转，松开即释放。遥控面板可折叠 |
| 标准手柄左摇杆 | 平面平移 |
| 右摇杆左右 | 旋转，纵轴仅监视 |
| LT 左扳机 | 速度倍率为 1 − LT，完全按下停车 |
| RT 右扳机 | 速度倍率为 1 + 2 × RT，刹车时按 LT 计算 |

**全局设置**可以调整基础线速度、角速度、摇杆死区和启用的输入源。运动向量经过归一化，斜向平移保持相同的速度上限。键鼠和手柄同时给出方向时，键鼠优先，左扳机刹车仍有效。切到相机、折叠手柄窗或关闭遥控窗口后，只要仍在有 ROS 2 窗口的画布上，输入源就可继续工作。切换画布、进入编辑或打开命令面板会先复位输入，手柄需要回中。在 Bash 或输入框中打字会交给当前编辑器。浏览器失焦、页面隐藏或手动驾驶连接中断时会停止手动运动，服务端速度指令超时为 450 ms。

手柄接在访问网页的 PC 上。按一次手柄按键激活设备，输入调试页可观察摇杆、十字键、按钮和模拟扳机。首版运动控制采用浏览器的 standard 映射。物理手柄兼容性取决于浏览器、驱动和设备映射。[浏览器 Gamepad API](https://developer.mozilla.org/en-US/docs/Web/API/Gamepad_API/Using_the_Gamepad_API)

## 前视视频

相机右上角可以选 **自动**、**局域网** 或 **广域网**。下表给出仓库仿真器的 H.264 编码设置。相机右下角显示当前编解码格式、实际档位、解码分辨率、画布呈现帧率、接收的视频负载码率和估计延迟。实机接入时，分辨率和帧率取决于相机源和接收链路。

| 档位 | 原生图像 | 目标帧率 | 目标码率 |
| --- | --- | ---: | ---: |
| 局域网 LAN | 1920 × 1080 | 60 fps | 12 Mb/s |
| 广域网 WAN | 960 × 540 | 30 fps | 1.5 Mb/s |

自动模式首次通过私有 IPv4 地址访问时从局域网档开始，通过本机回环地址访问时从广域网档开始。随后根据首帧等待时间、视频连接的往返时延和实际呈现帧率升降档。手选档位会记录在当前浏览器中。可以用 `?video=lan`、`?video=wan` 或 `?video=auto` 指定本次打开页面的初始设置。广域网档也会减少同页点云和栅格的数据量。

从 0.1.1 起，点云和代价图按订阅协商二进制格式。新浏览器省去逐点 JSON 编解码，保留原精度。旧客户端可继续请求 JSON。

浏览器用 WebCodecs 解码 H.264。每个可见相机窗有独立的视频 WebSocket。冻结会保留最后一帧并关闭该连接，恢复时重新接收。折叠窗口、切走工作站画布或将浏览器标签页移入后台也会停止该视图的接收和解码。控制、终端和地图使用另一条连接。浏览器缺少 H.264 解码能力时自动切换至二进制 JPEG，也可以用 `?videoCodec=jpeg` 单独检查兼容流。

延迟从 ROS 相机消息的采集时间戳算至浏览器提交画布。页面定期通过视频连接与网关对时，鼠标悬停在延迟值上可以查看校准使用的往返时延。实机相机时间戳须与网关处于同一时间基准。这个数值覆盖采集、编码、传输、解码和等待绘制，显示面板扫描输出需要另外测量。FRP 转发和专用直连浏览器的启动方式见[部署说明](scripts/DEPLOY.md)。

## ROS 数据与坐标

| 功能 | 默认话题 | ROS 2 消息 |
| --- | --- | --- |
| 激光扫描 | `/lidar/points` | sensor_msgs/PointCloud2 |
| 全局累计点云 | `/map/points` | sensor_msgs/PointCloud2 |
| 全局、局部代价 | `/global_costmap/costmap`、`/local_costmap/costmap` | nav_msgs/OccupancyGrid |
| 前视 H.264 | `/camera/front/h264`、`/camera/front/h264/wan` | sensor_msgs/CompressedImage，每条消息一个 Annex B 访问单元 |
| 前视兼容图像 | `/camera/front/image_raw/compressed` | sensor_msgs/CompressedImage，JPEG 或 PNG |
| GNSS | `/fix` | sensor_msgs/NavSatFix |
| 位置和速度反馈 | `/odom` | nav_msgs/Odometry |
| 手动速度 | `/cmd_vel` | geometry_msgs/Twist |
| 导航目标 | `/goal_pose` | geometry_msgs/PoseStamped |

仿真域为 72。所有传感数据来自同一个仓库模型。扫描点按仿真位姿变换到 `map`，经体素去重后逐步累积。全局与局部代价图共享障碍物和膨胀代价，局部图随机器人移动。仿真 GNSS 使用局部东、北方向换算到经纬度，相机由同一位姿进行透视渲染。点击点云或代价地图的准星再点地面，可发布 `map` 坐标系目标。仿真器使用栅格搜索绕开货架，运动中收到手动速度或停止指令会退出自动导航。

### 从实际雷达建立全局点云图

机器人已有定位或里程计时，可以启动[体素建图节点](server/mapper.py)。它读取点云时间戳对应的 TF，将扫描投影到固定坐标系并累计。可使用已有 SLAM 节点提供的地图或 TF。下面的命令适用于已载入 ROS 环境、已设置机器人域号且有 `map ← 雷达坐标系` 变换的主机。

```bash
cd ~/fielddeck
/usr/bin/python3 server/mapper.py --ros-args -p fixed_frame:=map \
    -p voxel_size:=0.16 -r /lidar/points:=/velodyne_points
```

输出为 `/map/points`。体素边长默认 0.16 m，最多保留 120,000 个体素。每帧等待 TF 的时间上限为 0.45 s，超时会跳过该帧并记录提示。建图依赖外部位姿估计，定位精度会直接影响累计点云。默认仿真器已在发布累计地图，演示中测试独立建图节点时应重映射其输出话题。

## 模块与扩展

- [网关](server/bridge.py)负责 TLS、身份检查和连接，[服务端内核](server/kernel.py)分发经过授权的操作。[前端宿主](web/plugin-host.js)、[命令表](web/commands.js)和[输入路由](web/input-router.js)不依赖任何特定业务窗口。
- [ROS 2 插件](server/plugins/ros2/__init__.py)接入[话题适配](server/plugins/ros2/ros_data.py)、[二进制视频](server/plugins/ros2/media.py)与[前端视图](web/plugins/ros2/index.js)。[仓库仿真器](server/sim.py)作为独立 ROS 2 节点运行。
- [操作与发布](scripts/DEPLOY.md)列出插件选择、服务白名单、账号管理、环境要求与隔离测试。开发新插件时按[插件 API 2](docs/plugins.md)分别注册清单、后端能力、跨插件主题与窗口，避免将业务逻辑添加到工作台入口。
