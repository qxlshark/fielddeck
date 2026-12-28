# Fielddeck 部署与运维

0.3.0 测试版 · 目标系统 Linux、Python 3.10 以上。示例实例位于 `<host>` 的 `~/fielddeck`。PC 打开 `https://<host>:8765/`（示例 `https://device.local:8765/`），在目标主机上运行 HTTPS 网关。核心默认仅启用 4 个内置基础设施插件（`system`、`services`、`terminal`、`files`），不依赖 ROS 2 或其他领域运行环境。

## 第一次访问目标主机

先使用可信 SSH 连接核对自签证书的 SHA-256 指纹。第二条命令仅在初始化后、管理员首次改密前显示初始密码。由管理员本人在自己的终端执行，避免将输出写入聊天、日志和文档。

```powershell
ssh <host> "openssl x509 -in ~/.config/fielddeck/server.crt -noout -fingerprint -sha256"
ssh <host> "cat ~/.config/fielddeck/identity/initial-password"
```

用账号 `admin` 登录，按页面提示设置至少 10 位的新密码。首次改密前的受限会话为 10 分钟。首次改密成功后初始文件自动删除。已设置密码后如需重置，使用下方账号命令。原有访问令牌不再生效。

登录后可查看 `https://<host>:8765/api/health`。`plugins` 列出当前身份获准使用的插件与能力，`extensions` 包含各启用插件上报的健康元数据。未登录请求应返回 HTTP 401。不要把会话 Cookie 写入 URL 或脚本。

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

1. 将发布包解压为 `~/fielddeck`，保留 `VERSION`、`LICENSE`、`requirements.txt`、`server/`、`web/`、`scripts/`、`.fdeck/`。前端包含本地 xterm.js 与 CodeMirror 6，运行时无需 Node 或 CDN。请使用普通 Linux 用户。管理员的终端有该 Linux 用户的完整系统权限。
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

4. 安装并启动用户级服务。如须注销 SSH 后继续使用，由主机管理员允许该账号使用 lingering。限制监听地址和防火墙范围，只向受信网段提供服务。示例设备通过有线网口的 8765/tcp 提供访问。

```bash
cd ~/fielddeck
mkdir -p ~/.config/systemd/user
install -m 644 scripts/fielddeck@.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now fielddeck@gateway
systemctl --user status fielddeck@gateway
```

> 兼容说明：旧版 `robot-console@.service` 已由 `scripts/fielddeck@.service` 取代。现有机器可继续运行旧单元或迁移至 `fielddeck@gateway`。

## 配置插件、外部插件目录与启动前钩子

配置目录默认为 `~/.config/fielddeck/`（不存在且存在 `~/.config/robot-console/` 时自动回退）。启动脚本从 `plugins` 文件读取一行逗号分隔的插件名。没有该文件时默认启用 4 个内置插件 `system,services,terminal,files`。空文件仅启动内核。更改后重启网关才生效，重启会结束网页 Bash 会话，应先保存工作。

| 位置 | 用途及示例 |
| --- | --- |
| `plugins` | 一行逗号分隔的启用插件列表，如 `system,services,terminal,files`；接入外部插件时追加其 ID（如 `,ros2` 或 `,mc`）。 |
| `plugin-dirs` | 可选的外部插件目录列表（每行一个绝对路径，忽略空行与 `#` 注释），供启动脚本拼装为 `FIELDDECK_PLUGIN_DIRS`。 |
| `pre-start.sh` | 可选的启动前环境初始化脚本。`scripts/serve.sh` 在 `set -u` 与启动 Python 进程前自动 `source` 该文件，适合为外部插件加载 ROS 2、Conda 等运行环境。 |
| `hosts.json` | 可选的多主机预登记目录（Layer 1 SSH/SFTP 与 Layer 2 `remote-server`）。 |
| `presets.json` | 可选的声明式画布预设配置。 |
| `managed-units` | 允许操作的服务清单，例如 `user:fielddeck-ros2-sim.service`。用逗号分隔，按范围和完整服务名单独授权。未设置时全部只读。 |
| `environment` | 可选的 systemd 环境文件，每行一个 `NAME=value`。例如 `FIELDDECK_ROOT=/home/<user>/project`。目录必须存在且不能包含认证目录。 |
| 环境变量 | `FIELDDECK_PLUGINS`、`FIELDDECK_PLUGIN_DIRS`、`FIELDDECK_MANAGED_UNITS` 优先于文件。其他可选项包括 `FIELDDECK_HOST`、`FIELDDECK_PORT`、`FIELDDECK_RUNTIME`、`FIELDDECK_DEPS`、`FIELDDECK_STATE`、`FIELDDECK_MODE`、`FIELDDECK_ROOT`（未设置时仍兼容读取旧 `ROBOT_CONSOLE_*` 变量）。 |

默认操作目录为 `~/fielddeck`，浏览、搜索、`.fdeck/tasks.json` 与 Bash 目录保持一致。生产使用时建议单独指定工作目录。账号管理命令若使用自定义 `FIELDDECK_STATE`，手动执行时也要传入相同的值。

只允许管理员在二次确认后操作清单内的服务。网关自身受保护。系统级服务需要主机已有的相应权限。插件不会调用 sudo、变更 polkit 或放宽系统授权。日志按主机现有的 journal 读取权限获取，用户日志同时限制 unit 和 UID。常见凭据模式会被遮蔽，自定义日志仍可能含敏感内容。进程命令行、连接详情和日志仅向管理员开放。

## 挂载外部领域插件

领域插件（如 `fielddeck-plugin-ros2`、`fielddeck-plugin-mc`）作为独立 Plugin API 2 仓库维护。将外部插件仓库路径写入 `~/.config/fielddeck/plugin-dirs` 并在 `~/.config/fielddeck/plugins` 中启用对应插件 ID 即可：

```bash
cat <<'EOF' > ~/.config/fielddeck/plugin-dirs
/opt/fielddeck-plugins/fielddeck-plugin-ros2
/opt/fielddeck-plugins/fielddeck-plugin-mc
EOF
printf '%s\n' system,services,terminal,files,ros2,mc > ~/.config/fielddeck/plugins
```

若外部插件需要额外环境变量或运行库（例如 ROS 2 的 `/opt/ros/humble/setup.bash` 与 `ROS_DOMAIN_ID`），请写入 `~/.config/fielddeck/pre-start.sh`（权限 `600`）：

```bash
cat <<'EOF' > ~/.config/fielddeck/pre-start.sh
source "/opt/ros/${ROS_DISTRO:-humble}/setup.bash"
export ROS_DOMAIN_ID="${ROS_DOMAIN_ID:-72}"
export FIELDDECK_MODE="${FIELDDECK_MODE:-simulation}"
if [[ $FIELDDECK_MODE == simulation ]]; then
    export ROS_LOCALHOST_ONLY=1
fi
EOF
chmod 600 ~/.config/fielddeck/pre-start.sh
systemctl --user restart fielddeck@gateway
```

ROS 2 仓库仿真器（`fielddeck-ros2-sim.service`）、体素建图节点与 Jetson 原生 EGL 相机编译步骤见 `fielddeck-plugin-ros2` 仓库 README；Minecraft 服务端托管配置见 `fielddeck-plugin-mc` 仓库 README。

## PC 访问路径与代理

有线局域网可以直接打开 `https://<host>:8765/`。从外网访问时，在 PC 的 PowerShell 中打开 SSH 本地转发并保留该会话。SSH 使用你配置好的远程别名（示例 `<remote-host>`），PC 端口只绑定到本机回环地址。

```powershell
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:18765:127.0.0.1:8765 <remote-host>
```

转发建立后打开 `https://127.0.0.1:18765/`。页面、控制 WebSocket 与插件扩展流共用该 HTTPS 端口。结束 SSH 会话即可关闭转发。

PC 启用系统 HTTP 代理时，可为上位机单独启动一个直连 Chrome 进程。独立的用户数据目录使启动参数作用于这份浏览器实例。独立浏览器目录需要单独登录。

```powershell
$chromeExe = 'C:\Program Files\Google\Chrome\Application\chrome.exe'
$fielddeckProfile = Join-Path $env:LOCALAPPDATA 'Fielddeck\ChromeDirect'
& $chromeExe "--user-data-dir=$fielddeckProfile" '--no-proxy-server' 'https://192.0.2.10:8765/'
```

命令行探测也可以单次直连。下面的命令通过已知 SSH 主机读取 TLS 公钥证书供 curl 校验。未传入登录会话时预期返回 401。

```powershell
$fielddeckCert = Join-Path $env:TEMP 'fielddeck-server.crt'
ssh <host> cat ~/.config/fielddeck/server.crt | Set-Content -Encoding ascii $fielddeckCert
curl.exe --noproxy '*' --cacert $fielddeckCert 'https://192.0.2.10:8765/api/health'
```

### 服务管理

在目标设备的运行用户（`<user>`）下操作。开启 lingering 后，服务在退出 SSH 后继续运行，开机自动启动。

```bash
systemctl --user status fielddeck@gateway
systemctl --user restart fielddeck@gateway
systemctl --user stop fielddeck@gateway
systemctl --user start fielddeck@gateway
curl --cacert ~/.config/fielddeck/server.crt https://127.0.0.1:8765/api/health
journalctl --user -u fielddeck@gateway -n 60
```

## 验证和回滚

在有依赖的 Linux 主机上，从项目根目录执行下列回归。浏览器测试使用独立 Chrome 数据目录。未配置系统 Chrome 路径时通过 `FIELDDECK_CHROME` 指定。Windows 可运行 JS 与大部分网关测试，真实 PTY 和文件描述符相关测试需要 Linux。

```bash
python3 checks/identity_smoke.py
python3 checks/kernel_smoke.py
python3 checks/plugin_api2_smoke.py
python3 checks/hosts_smoke.py
python3 checks/presets_smoke.py
python3 checks/ssh_transport_smoke.py
python3 checks/remote_transport_smoke.py
python3 checks/system_plugins.py
python3 checks/dev_plugins.py
python3 checks/workspace_smoke.py
node checks/plugin_smoke.mjs
node checks/plugin_api2_smoke.mjs
node checks/hosts_smoke.mjs
node checks/link_selector_smoke.mjs
node checks/presets_smoke.mjs
node checks/floating_smoke.mjs
node checks/dev_plugins.mjs
node checks/shell_smoke.mjs
node checks/shell_smoke.mjs --example
node checks/system_plugins_ui.mjs
```

设备集成检查使用独立端口、独立的 `FIELDDECK_STATE` 和临时测试账号。用 `checks/operations_smoke.py --port 端口 --no-ros` 测纯核心运维组合。仅在创建了专用测试服务后追加 `--fixture`。Chrome 测试读取 `FIELDDECK_URL` 与 `FIELDDECK_SSH_HOST`（兼容旧 `ROBOT_CONSOLE_URL`、`ROBOT_SSH_HOST`）。账号密码只用临时凭据，通过标准输入提供，不放到命令参数。详细边界见[验收记录](../docs/verification.md)。

打包可用 `python3 scripts/package_release.py release.tgz --revision HEAD`。在备用目录核对 manifest.json 中每个文件的 SHA-256，备份当前程序及工作目录，确认没有正在使用的终端，再切换并重启网关。保留主机配置与认证目录，不将凭据打包。升级失败时先停止异常网关，恢复上一份通过检查的程序与对应依赖。回退到引入统一登录之前的程序会重新启用旧授权方式，必须先隔离访问范围，确认不会把健康详情或遥测重新公开。
