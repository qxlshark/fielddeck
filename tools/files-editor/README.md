# Fielddeck 文件编辑器

此目录只用于构建 CodeMirror 6。网关运行时直接提供已打包的 `web/plugins/files/editor.js` 和 `editor.LICENSE`，浏览器首次打开文件时从当前主机加载。部署无需 Node.js 或公网连接。

在仓库根目录重建时运行以下命令。

```sh
npm --prefix tools/files-editor ci --ignore-scripts
npm --prefix tools/files-editor run build
node checks/dev_plugins.mjs
```

修改依赖时同步更新 `package-lock.json`。构建脚本根据 esbuild 实际打包的模块收集许可证。请把两个生成文件与构建源一起提交。

Linux 主机可用 `python3 checks/dev_plugins.py` 检查权限、临时目录读写与终端生命周期。已安装 Chromium 时可加跑 `node checks/dev_plugins_browser.mjs`，通过 `FIELDDECK_PYTHON` 和 `FIELDDECK_CHROME` 指定可执行文件。Windows 使用本机 Chrome 和 WSL 时，运行 `node checks/dev_plugins_browser.mjs --wsl`，并保证默认 WSL 发行版的 Python 可导入仓库依赖。浏览器测试会创建隔离的本地账号和临时工作目录，不访问机器人。
