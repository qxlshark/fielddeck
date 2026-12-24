# Fielddeck 单机部署与运维

0.1.1 测试版 · 目标系统 Linux、Python 3.10 以上。示例实例位于 `<host>` 的 `~/fielddeck`。PC 打开 `https://<host>:8765/`（示例 `https://device.local:8765/`），在目标主机上运行 HTTPS 网关。默认的运维安装不依赖 ROS 2。

## 第一次访问目标主机

先使用可信 SSH 连接核对自签证书的 SHA-256 指纹。第二条命令仅在初始化后、管理员首次改密前显示初始密码。由管理员本人在自己的终端执行，避免将输出写入聊天、日志和文档。

```powershell
ssh <host> "openssl x509 -in ~/.config/fielddeck/server.crt -noout -fingerprint -sha256"
ssh <host> "cat ~/.config/fielddeck/identity/initial-password"
```

用账号 `admin` 登录，按页面提示设置至少 10 位的新密码。首次改密前的受限会话为 10 分钟。首次改密成功后初始文件自动删除。已设置密码后如需重置，使用下方账号命令。原有访问令牌不再生效。

登录后可查看 `https://<host>:8765/api/health`。`plugins` 列出当前身份获准使用的插件与能力，`extensions.ros2` 中的 `mode`、`domain`、`sensors`、`media.clients` 和 `media.streams` 反映仿真及媒体状态。Jetson 示例使用 ROS 2 Humble、`ROS_DOMAIN_ID=72`、`ROS_LOCALHOST_ONLY=1`。未登录请求应返回 HTTP 401。不要把会话 Cookie 写入 URL 或脚本。

## 账号和权限

在主机上以网关所属 Linux 用户执行。口令采用交互提示输入。账号数据库与会话默认在项目外的 `~/.config/fielddeck/identity/`（兼容旧路径 `~/.config/robot-console/identity/`），这个目录必须只有所属用户可读写。需要备份时在网关已停止的情况下单独保护该目录。

```bash
cd ~/fielddeck
bash scripts/serve.sh accounts list
bash scripts/serve.sh accounts add observer --role viewer
bash scripts/serve.sh accounts role observer --role operator
bash scripts/serve.sh accounts revoke observer
bash scripts/serve.sh accounts disable observer
bash scripts/serve.sh accounts enable observer
bash scripts/serve.sh accounts password admin
```

管理命令中的账号名为示例。修改角色、重置密码和禁用账号会撤销该账号的已有会话。需删除账号时用 `accounts delete 用户名`。系统保留至少一个有效管理员。浏览器登出只注销当前会话。默认勾选保持登录 7 天，取消勾选为 12 小时。网关每 2 秒复核已打开的连接。

## 新主机安装

1. 将发布包解压为 `~/fielddeck`，保留 `VERSION`、`requirements.txt`、`server/`、`web/`、`scripts/`、`.fdeck/`。前端包含本地 xterm.js 与 CodeMirror 6，运行时无需 Node 或 CDN。请使用普通 Linux 用户。管理员的终端有该 Linux 用户的完整系统权限。
2. 用系统 Python 安装依赖。下面给出用户目录隔离安装方式。已有部署若仍使用 `~/robot-console-runtime` 和 `~/.config/robot-console`，在未创建新目录时启动脚本会自动回退兼容。身份认证直接使用 Python 标准库 `sqlite3` 与 `hashlib.scrypt`（无需 Django），运行时仅需在 `~/fielddeck-runtime/deps` 安装 `aiohttp` 与 `psutil`（也可沿用系统 `psutil`）。从旧版 Django 认证库升级时，首次启动会自动迁移已有账号并兼容原有密码校验。

```bash
cd ~/fielddeck
umask 077
install -d -m 700 ~/.config/fielddeck ~/fielddeck-runtime
/usr/bin/python3 -m pip install --target "$HOME/fielddeck-runtime/deps" -r requirements.txt
bash scripts/serve.sh accounts init
```

3. 优先使用访问地址与证书匹配的受信 TLS 证书，详细方案（`mkcert`、Tailscale HTTPS、反向代理与 `wss://` 排查）见 [TLS 与自签证书指南](../docs/tls-guide.md)。若在独立局域网手动使用自签证书，请根据实际主机替换示例地址。已有证书和私钥时不要覆盖。

```bash
cd ~/.config/fielddeck
umask 077
test ! -e server.key && test ! -e server.crt && \
  openssl req -x509 -newkey rsa:3072 -nodes -days 365 -sha256 \
    -subj '/CN=device.local' \
    -addext 'subjectAltName=DNS:device.local,DNS:localhost,IP:127.0.0.1,IP:192.0.2.10' \
    -addext 'extendedKeyUsage=serverAuth' -keyout server.key -out server.crt
```

4. 配置可选插件并安装用户级服务。默认仅启动网关。如须注销 SSH 后继续使用，由主机管理员允许该账号使用 lingering。限制监听地址和防火墙范围，只向受信网段提供服务。示例设备通过有线网口的 8765/tcp 提供访问。

```bash
cd ~/fielddeck
mkdir -p ~/.config/systemd/user
install -m 644 scripts/fielddeck@.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now fielddeck@gateway
systemctl --user status fielddeck@gateway
```

> 兼容说明：旧版 `robot-console@.service` 已由 `scripts/fielddeck@.service` 取代。现有机器可继续运行旧单元或迁移至 `fielddeck@gateway`（与 `fielddeck@sim`）。

## 选择插件与工作目录

配置目录默认为 `~/.config/fielddeck/`（不存在且存在 `~/.config/robot-console/` 时自动回退）。启动脚本从 `plugins` 文件读取一行逗号分隔的插件名。没有该文件时默认启用 `system,services,terminal,files`。空文件仅启动内核。更改后重启网关才生效，重启会结束网页 Bash 会话，应先保存工作。

| 位置 | 用途及示例 |
| --- | --- |
| `plugins` | `system,services,terminal,files,ros2` 启用本机五个插件。无 ROS 2 的主机省略最后一项。 |
| `managed-units` | 允许操作的服务清单，例如 `user:fielddeck@sim.service`。用逗号分隔，按范围和完整服务名单独授权。未设置时全部只读。 |
| `environment` | 可选的 systemd 环境文件，每行一个 `NAME=value`。例如 `FIELDDECK_ROOT=/home/<user>/project`。目录必须存在且不能包含认证目录。 |
| 环境变量 | `FIELDDECK_PLUGINS`、`FIELDDECK_MANAGED_UNITS` 优先于文件。其他可选项包括 `FIELDDECK_HOST`、`FIELDDECK_PORT`、`FIELDDECK_RUNTIME`、`FIELDDECK_DEPS`、`FIELDDECK_STATE`、`FIELDDECK_MODE`、`FIELDDECK_ROOT`（未设置时仍兼容读取旧 `ROBOT_CONSOLE_*` 变量）。 |

默认操作目录为 `~/fielddeck`，浏览、搜索、`.fdeck/tasks.json` 与 Bash 目录保持一致。生产使用时建议单独指定工作目录。账号管理命令若使用自定义 `FIELDDECK_STATE`，手动执行时也要传入相同的值。

只允许管理员在二次确认后操作清单内的服务。网关自身受保护。系统级服务需要主机已有的相应权限。插件不会调用 sudo、变更 polkit 或放宽系统授权。日志按主机现有的 journal 读取权限获取，用户日志同时限制 unit 和 UID。常见凭据模式会被遮蔽，自定义日志仍可能含敏感内容。进程命令行、连接详情和日志仅向管理员开放。

## 选装 ROS 2 与仓库仿真

Ubuntu 22.04 示例需要 ROS 2 Humble、rclpy、geometry_msgs、sensor_msgs、nav_msgs、tf2_ros、NumPy 和 Pillow。Jetson GPU 仿真相机可按下文编译。安装相应依赖后再启用插件。

```bash
printf '%s\n' system,services,terminal,files,ros2 > ~/.config/fielddeck/plugins
systemctl --user enable --now fielddeck@sim
systemctl --user restart fielddeck@gateway
```

### PC 访问路径与代理

有线局域网可以直接打开 `https://<host>:8765/?video=lan`。从外网访问时，在 PC 的 PowerShell 中打开 SSH 本地转发并保留该会话。SSH 使用你配置好的远程别名（示例 `<remote-host>`），PC 端口只绑定到本机回环地址。

```powershell
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:18765:127.0.0.1:8765 <remote-host>
```

转发建立后打开[隧道 WAN 档工作台](https://127.0.0.1:18765/?video=wan)。页面、控制 WebSocket 和二进制视频 WebSocket 共用该 HTTPS 端口。结束 SSH 会话即可关闭转发。

PC 启用系统 HTTP 代理时，可为上位机单独启动一个直连 Chrome 进程。独立的用户数据目录使启动参数作用于这份浏览器实例。把最后一个 URL 换成隧道地址可测试 FRP。独立浏览器目录需要单独登录。

```powershell
$chromeExe = 'C:\Program Files\Google\Chrome\Application\chrome.exe'
$fielddeckProfile = Join-Path $env:LOCALAPPDATA 'Fielddeck\ChromeDirect'
& $chromeExe "--user-data-dir=$fielddeckProfile" '--no-proxy-server' 'https://192.0.2.10:8765/?video=lan'
```

命令行探测也可以单次直连。下面的命令通过已知 SSH 主机读取 TLS 公钥证书供 curl 校验。将 URL 换成 `https://127.0.0.1:18765/api/health` 可以复核已打开的隧道。未传入登录会话时预期返回 401。浏览器和 curl 的这些选项仅对各自进程生效，系统级 TUN 或 VPN 仍按其路由规则转发数据。

```powershell
$fielddeckCert = Join-Path $env:TEMP 'fielddeck-server.crt'
ssh <host> cat ~/.config/fielddeck/server.crt | Set-Content -Encoding ascii $fielddeckCert
curl.exe --noproxy '*' --cacert $fielddeckCert 'https://192.0.2.10:8765/api/health'
```

### 隔离视频性能复测

在 ROS 2 Humble 下执行 `python3 -B checks/packed_samples.py` 核对点云和栅格的新旧数据。PC 上用 `node checks/packed_samples.mjs`、`node checks/video_queue.mjs` 验证二进制解析及绘制队列。使用 `checks/video_bench.mjs` 测量时，设置 `BENCH_JSON_TELEMETRY=1` 可强制仅使用旧版地图 JSON 订阅来做对照。默认路径协商二进制地图。两组相机都使用同一 H.264 专用视频连接。输出的 `receiveFps`、`decodeFps` 和 `fps` 分别统计接收、解码和真实画布提交。`BENCH_UNLOCK_CHROME=1` 仅解除基准浏览器帧率限制，仿真器源帧率另行设置。

性能复测使用独立的回环 ROS 域。标准运行固定为 LAN 60 Hz、WAN 30 Hz。额外的满载采集测试可使用以下命令，`--ros` 会启动独立仓库仿真并在测试期间产生运动。

```bash
source /opt/ros/humble/setup.bash
cd ~/fielddeck
export ROS_DOMAIN_ID=96 ROS_LOCALHOST_ONLY=1 FIELDDECK_BENCH_UNCAPPED=1
python3 checks/camera_source_bench.py --render-only --seconds 25
python3 checks/camera_source_bench.py --ros --seconds 25
```

### 服务管理

在目标设备的运行用户（`<user>`）下操作。两个实例分别启动，任何一个退出都由 systemd 独立重启。开启 lingering 后，服务在退出 SSH 后继续运行，开机自动启动。

```bash
systemctl --user status fielddeck@sim fielddeck@gateway
systemctl --user restart fielddeck@gateway     # 更新网关
systemctl --user restart fielddeck@sim         # 重置仿真世界
systemctl --user stop fielddeck@sim fielddeck@gateway
systemctl --user start fielddeck@sim fielddeck@gateway
curl --cacert ~/.config/fielddeck/server.crt https://127.0.0.1:8765/api/health
```

调试 ROS 话题时，从同一域和发现范围进入。

```bash
source /opt/ros/humble/setup.bash
export ROS_DOMAIN_ID=72 ROS_LOCALHOST_ONLY=1
ros2 topic list
ros2 topic hz /lidar/points
ros2 topic echo --once /odom
```

### 编译 Jetson 仿真相机

在 JetPack 6.2 的 Jetson Orin NX 上使用系统的 NVIDIA EGL、OpenGL ES 3 和 GStreamer。编译需要 `g++`、`pkg-config`、EGL/GLES 开发头以及 GStreamer core/app 开发包。项目路径中要保留 `server/native/warehouse.vert` 和 `warehouse.frag`，运行时会从这里读取着色器。

```bash
cd ~/fielddeck
pkg-config --modversion egl glesv2 gstreamer-app-1.0
gst-inspect-1.0 nvvidconv >/dev/null
gst-inspect-1.0 nvv4l2h264enc >/dev/null
gst-inspect-1.0 h264parse >/dev/null
bash scripts/build-camera.sh
```

脚本以 C++17 编译共享库，输出位于 `~/fielddeck-runtime/native/libfielddeck_camera.so`（若旧目录存在且新目录未创建，则回退至 `~/robot-console-runtime/native/libfielddeck_camera.so`）。使用自定义位置时，把路径作为脚本的第一个参数，并将相同绝对路径写入环境文件的 `FIELDDECK_CAMERA_LIB`。安装或重新编译后重启 `fielddeck@sim`。该服务使用无头 EGL 设备上下文，运行用户需要有访问 Jetson 图形设备和视频编码器的权限，通常由 `render`、`video` 组提供。

渲染器按当前机器人位姿在 GPU 上绘制仓库。它从帧缓冲读回 RGBA，通过 GStreamer 的 `nvvidconv` 转成 NV12，再由 `nvv4l2h264enc` 输出带周期性 IDR 的 H.264。原生相机初始化失败时，仿真器会在日志中说明原因并提供 CPU JPEG 兼容源。[NVIDIA Jetson 加速 GStreamer 指南](https://docs.nvidia.com/jetson/archives/r36.4.3/DeveloperGuide/SD/Multimedia/AcceleratedGstreamer.html)

实际检查时先在网页中展开相机，并选择要查看的档位，再执行相应的 `ros2 topic hz`。H.264 话题按订阅需求发布，手工测频本身也会创建 ROS 订阅。检查两档编码、相机时间戳和网关活动流可用以下命令。

```bash
source /opt/ros/humble/setup.bash
export ROS_DOMAIN_ID=72 ROS_LOCALHOST_ONLY=1
ros2 topic info -v /camera/front/h264
ros2 topic hz /camera/front/h264/wan
# Ctrl+C 结束测频后继续
ros2 topic echo --once /camera/front/h264 --field header --qos-reliability best_effort
curl --noproxy '*' --cacert ~/.config/fielddeck/server.crt https://127.0.0.1:8765/api/health
journalctl --user -u fielddeck@sim -u fielddeck@gateway -n 60
```

### 视频连接与兼容源

浏览器连接同一主机的 `/video?profile=lan&codec=h264` 或同格式的 WAN/JPEG 路径。每个二进制消息含一帧图像或一个完整 AVC 访问单元，附有 ROS 采集、网关接收与发送时间。浏览器将 H.264 访问单元送入有界解码队列后向网关确认接收，再在绘制回调中提交画面。窗口隐藏时关闭视频连接。每个可见相机面板的 `fielddeck:video-frame` 浏览器事件包含时标、码率、呈现帧数和最低往返时延样本的时钟校准值，事件数据仅包含数值与元数据。

网关优先转发当前档位已有的 H.264 ROS 话题。只有 JPEG/PNG 或缺少所选档位时，可按需启动转码。转码使用系统 Python 的 `gi`、`Gst` 和 GStreamer 图像编解码插件。Jetson H.264 硬件转码使用 `nvvidconv`、`nvv4l2h264enc` 及适用的输入解码器。软件路径使用 `x264enc`、`avdec_h264`、`jpegenc` 等组件。可以用 `gst-inspect-1.0` 逐项检查本机插件，或用下面的命令检查 Python 绑定。浏览器 H.264 解码不可用时可以接收二进制 JPEG。PC 端调试时可直接打开 `https://<host>:8765/?video=wan&videoCodec=jpeg`。

```bash
/usr/bin/python3 -c "import gi; gi.require_version('Gst','1.0'); from gi.repository import Gst; Gst.init(None); print(Gst.version_string())"
```

### 接入实际 ROS 图

先停止演示仿真器，再把网关连接到实际机器人的 ROS 域。以下为用户服务环境文件示例。

```ini
FIELDDECK_MODE=robot
ROS_DOMAIN_ID=42
ROS_LOCALHOST_ONLY=0
```

```bash
systemctl --user disable --now fielddeck@sim
systemctl --user restart fielddeck@gateway
```

`42` 为示例域号。同机接入时也可以使用 `ROS_LOCALHOST_ONLY=1`。各类型与默认话题见 [ROS 话题定义](../server/plugins/ros2/ros_data.py)。部署其他话题名时，可用 `systemctl --user edit fielddeck@gateway` 覆盖启动命令，或先手动运行以下命令验证映射（先停止占用同一端口的网关）。

```bash
FIELDDECK_MODE=robot ROS_DOMAIN_ID=42 ROS_LOCALHOST_ONLY=0 \
    bash ~/fielddeck/scripts/serve.sh gateway --ros-args \
    -r /lidar/points:=/velodyne_points -r /cmd_vel:=/base_controller/cmd_vel_unstamped
```

速度输出使用 `geometry_msgs/Twist`，目标点使用 `map` 坐标系的 `geometry_msgs/PoseStamped`。网关按当前手动控制客户端维护运动租约，连接断开或超过 450 ms 未收到刷新时发布零速度。实机底盘控制器也应具备自己的指令超时停车机制。GNSS、里程计与地图坐标需要来自实际设备的同一组定位/建图系统。

实机可用 `-r /camera/front/image_raw/compressed:=/实际相机话题` 接入 JPEG/PNG。原生 H.264 使用 `/camera/front/h264` 和 `/camera/front/h264/wan`，载体均为 `sensor_msgs/msg/CompressedImage`。每条消息的 `format` 为 `h264`，`data` 放一个完整 Annex B 访问单元，关键帧应携带 SPS、PPS 和 IDR。`header.stamp` 使用与网关可比较的实际采集时间。真实硬件时钟可以先同步到 ROS 所在主机。浏览器另行估计 PC 与网关之间的时差。

## 验证和回滚

在有依赖的 Linux 主机上，从项目根目录执行下列回归。浏览器测试使用独立 Chrome 数据目录。未配置系统 Chrome 路径时通过 `FIELDDECK_CHROME` 指定。Windows 可运行 JS 与网关测试，真实 PTY 和文件描述符相关测试需要 Linux。

```bash
python3 checks/kernel_smoke.py
python3 checks/system_plugins.py
python3 checks/dev_plugins.py
python3 checks/workspace_smoke.py
python3 checks/ros2_plugin_smoke.py --browser
node checks/plugin_smoke.mjs
node checks/dev_plugins.mjs
node checks/shell_smoke.mjs
node checks/shell_smoke.mjs --example
node checks/system_plugins_ui.mjs
```

设备集成检查使用独立端口、独立的 `FIELDDECK_STATE` 和临时测试账号。用 `checks/operations_smoke.py --port 端口 --no-ros` 测纯运维组合，启用 ROS 2 后去掉 `--no-ros`。仅在创建了专用测试服务后追加 `--fixture`。仿真回归 `checks/simulation_smoke.py --port 端口 --domain 域号` 和 `checks/browser_smoke.mjs` 会产生运动与目标点，必须使用隔离仿真域。Chrome 测试读取 `FIELDDECK_URL`、`FIELDDECK_SSH_HOST` 和 `ROS_DOMAIN_ID`（兼容旧 `ROBOT_CONSOLE_URL`、`ROBOT_SSH_HOST`）。账号密码只用临时凭据，通过标准输入提供，不放到命令参数。详细边界见[验收记录](../docs/verification.md)。

打包可用 `python3 scripts/package_release.py release.tgz --revision HEAD`。在备用目录核对 manifest.json 中每个文件的 SHA-256，备份当前程序及工作目录，确认没有正在使用的终端，再切换并重启网关。保留主机配置与认证目录，不将凭据打包。升级失败时先停止异常网关，恢复上一份通过检查的程序与对应依赖。回退到引入统一登录之前的程序会重新启用旧授权方式，必须先隔离访问范围，确认不会把健康详情或遥测重新公开。
