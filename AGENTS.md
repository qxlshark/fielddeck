# Fielddeck 工程约定

## 项目定位与架构边界

- **Fielddeck** 是一款零构建、可分窗的通用设备工作台，坚持 **一切窗口皆插件**。
- **前端**：零构建 vanilla ES Modules + CSS 变量（无 React/Vue/打包器），依赖本地随包静态资源（如 xterm.js、CodeMirror 6），不依赖外部 CDN 或运行时 Node。
- **后端**：轻量 Python 3.10+、`aiohttp`、标准库与 `psutil`（身份认证直接使用标准库 `sqlite3` 与 `hashlib.scrypt`，不引入重型 Web 框架）。
- **解耦原则**：核心外壳与网关（`web/` 顶层、`server/bridge.py`、`server/kernel.py`、`server/identity.py`）禁止直接导入或耦合任何业务插件（如 `ros2`、`mc`）或特定硬件代码（如 Jetson）。核心仓库仅保留 4 个内置基础设施插件（`system`、`services`、`terminal`、`files`），业务领域插件（`fielddeck-plugin-ros2`、`fielddeck-plugin-mc`）独立存放在外部插件仓库中，经由 `FIELDDECK_PLUGIN_DIRS` 装载。插件被物理移除或禁用时，内核仍须能独立登录、分窗、使用命令面板与快捷键。

## 命名规范

- 规范名称统一使用：
  - 项目 / 命令 / 服务名：`fielddeck`、`fielddeck@.service`（如 `fielddeck@gateway`）
  - 环境变量：`FIELDDECK_*`（如 `FIELDDECK_CONFIG_DIR`、`FIELDDECK_RUNTIME`、`FIELDDECK_DEPS`、`FIELDDECK_HOST`、`FIELDDECK_PORT`、`FIELDDECK_ROOT`、`FIELDDECK_MODE`、`FIELDDECK_STATE`、`FIELDDECK_PLUGINS`、`FIELDDECK_PLUGIN_DIRS`、`FIELDDECK_MANAGED_UNITS`、`FIELDDECK_URL`、`FIELDDECK_SSH_HOST`）
  - 默认目录：`~/.config/fielddeck`、`~/fielddeck-runtime`
- 历史遗留名（`robot-console`、`ROBOT_CONSOLE_*`、`ROBOT_SSH_HOST`、`~/.config/robot-console`、`~/robot-console-runtime`）仅允许作为**兼容回退**保留，新代码、文档与配置示例一律使用 `fielddeck` / `FIELDDECK_*`。

## 编码规范

- **换行符**：所有新建与修改的文本文件统一使用 LF（`\n`）。
- **Python 异步**：禁止在事件循环中直接执行阻塞 I/O 或子进程调用；慢查询与阻塞操作设置 `background=True` 并使用 `asyncio.to_thread` 隔离。面向用户的错误通过 `RequestError(code, message)` 返回安全提示。
- **前端**：坚持 vanilla ESM 与 CSS 变量（`web/styles.css`），样式选择器限定在所属插件或组件前缀下；优先复用核心提供的 `api.*` 契约，不引入重型 UI 框架。
- **采集方式**：系统监控与设备数据必须通过结构化接口 / 库 / `/proc` / `psutil` / `systemd` 获取，禁止以抓取交互式 TUI（如 `htop`、`btop`）输出作为后端数据源。

## 隐私与安全红线

- **严禁**将以下真实信息提交到仓库的任何文件（文档、脚本、测试、样例、前端或后端代码）：
  - 真实局域网/公网 IP（如实机私有网段地址）
  - 真实个人/实验室主机名或设备名
  - 个人 SSH 配置别名
  - 路由器型号、Wi-Fi / 校园网名称
  - 个人用户名、密钥、令牌、口令、证书私钥
- 示例与文档统一使用 RFC 5737 / 中性占位符（如 `<host>`、`<user>`、`device.local`、`192.0.2.10`、`192.0.2.20`、`198.51.100.0/24`）。
- 权限校验必须在后端对每项操作与流独立执行；仅前端隐藏入口不足以授权。

## 测试与 Git 约定

- **原子提交**：按里程碑或独立改动保持提交小而清晰，避免混入无关格式化变动。
- **提交前校验**：
  - Python 改动执行 `python -m py_compile` 及相关 `checks/*.py`。
  - JS/MJS 改动执行 `node --check` 及相关 `checks/*.mjs`（至少覆盖 `floating_smoke.mjs`、`plugin_smoke.mjs`、`plugin_api2_smoke.mjs`、`dev_plugins.mjs`、`hosts_smoke.mjs`、`link_selector_smoke.mjs`、`presets_smoke.mjs` 中受影响项）。
  - 涉及隐私敏感路径时复查无真实 IP、主机名、别名与凭据残留。
- **文档同步**：插件 API、生命周期或窗口打开行为变更时，同步更新 `docs/plugins.md` 及对应检查脚本。
