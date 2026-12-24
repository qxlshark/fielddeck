# Fielddeck TLS 与自签证书指南

Fielddeck 网关默认通过 HTTPS 与 WSS 对外提供服务（仅回环地址 `127.0.0.1` / `::1` 允许纯 HTTP）。本文说明四种常见证书方案，以及浏览器或内嵌 WebView 拒绝 `wss://` 时的排查方式。

## 1. 快速生成带 SAN 的自签证书（OpenSSL）

适合隔离局域网的快速验证。生成前先确认不会覆盖已有证书，并将 `device.local`、`192.0.2.10` 替换为实际访问的主机名或 IP。现代浏览器会校验证书的 Subject Alternative Name（SAN），仅填写 `CN` 会直接被拒绝。

```bash
mkdir -p ~/.config/fielddeck
cd ~/.config/fielddeck
umask 077
test ! -e server.key && test ! -e server.crt && \
  openssl req -x509 -newkey rsa:3072 -nodes -days 365 -sha256 \
    -subj '/CN=device.local' \
    -addext 'subjectAltName=DNS:device.local,DNS:localhost,IP:127.0.0.1,IP:192.0.2.10' \
    -addext 'extendedKeyUsage=serverAuth' \
    -keyout server.key -out server.crt
```

首次访问前，建议先通过 SSH 核对证书的 SHA-256 指纹：

```bash
ssh <host> "openssl x509 -in ~/.config/fielddeck/server.crt -noout -fingerprint -sha256"
```

更新证书后重启网关生效：

```bash
systemctl --user restart fielddeck@gateway
```

## 2. 为什么浏览器与内嵌 WebView 会拒绝 `wss://`

访问未受信任的自签证书站点时，常见现象是页面无法加载，或页面勉强打开后控制台、终端和视频一直显示断开。原因包括：

- **同源加密要求**：浏览器不会在缺乏有效信任链的情况下静默放行 `wss://` WebSocket 连接；即便此前手动放行过 `https://`，切换 IP/端口、证书缺少匹配 SAN 或清除临时例外后，`wss://` 仍会被拦截。
- **内嵌 WebView 更严格**：VS Code Simple Browser、Electron、桌面端 WebView 或部分移动端 WebView 默认不提供“继续前往（不安全）”按钮，会直接拒绝未受信的自签证书及对应的 `wss://` 升级。
- **自签证书有效期与主机名变更**：设备 DHCP 更换 IP 后，原 SAN 不再覆盖新地址，浏览器会重新拦截。

在桌面版 **Chrome / Edge** 中临时信任单次自签证书的方式：

1. 直接用地址栏打开 `https://<host>:8765/`（不要只靠内嵌页面或子资源触发）。
2. 在安全警告页点击 **高级** → **继续前往 `<host>`（不安全）**，确保该主机和端口的会话例外被浏览器接受后再刷新。
3. 更好的做法是导入下文的本地 CA（`mkcert`），或改用 Tailscale / 反向代理证书，从根本上消除警告。

> 命令行调试（如 `curl`）不要关闭证书校验；应通过 `--cacert ~/.config/fielddeck/server.crt`（或导出的公钥证书副本）显式指定要信任的证书。

## 3. 推荐开发与局域网方案：`mkcert`

`mkcert` 会在开发机上创建本地 CA，并签发浏览器完全信任的 SAN 证书，适合多台测试机或需要频繁使用 `wss://`、WebCodecs、内嵌 WebView 的场景。

1. 在管理 PC 上安装 `mkcert` 并初始化本地根证书：

   ```bash
   mkcert -install
   ```

2. 为目标主机生成包含域名和 IP 的证书：

   ```bash
   mkcert -cert-file server.crt -key-file server.key device.local localhost 127.0.0.1 192.0.2.10
   ```

3. 将 `server.crt` 与 `server.key` 安全拷贝至目标主机 `~/.config/fielddeck/`，确保私钥权限为 `600`：

   ```bash
   scp server.crt server.key <host>:~/.config/fielddeck/
   ssh <host> "chmod 600 ~/.config/fielddeck/server.key"
   ssh <host> "systemctl --user restart fielddeck@gateway"
   ```

4. 其他需要访问该主机的 PC 或手机只需信任 `mkcert -CAROOT` 目录下的 `rootCA.pem`（**切勿分发 `rootCA-key.pem`**）。

## 4. Tailscale HTTPS 与反向代理 TLS 终止

### Tailscale HTTPS

若设备与客户端均在同一个 Tailscale tailnet 中，可使用 MagicDNS 自动签发公共 CA 证书，免去手动维护 CA：

```bash
tailscale cert device.example.ts.net
```

将生成的证书与私钥路径配置给网关（或放入 `~/.config/fielddeck/server.crt` 与 `server.key`），随后通过 `https://device.example.ts.net:8765/` 访问。

### 反向代理 TLS 终止

如果主机已有 Caddy、Nginx 或 Traefik 统一管理公网/内网证书，可以让代理终结 TLS，再转发到只监听回环地址的 Fielddeck 网关：

```bash
# 仅监听回环地址，无需在网关侧加载证书
fielddeck gateway --host 127.0.0.1 --port 8765
```

配置反向代理时请注意：

- 必须正确转发 WebSocket 升级头（`Upgrade`、`Connection`）以支持 `/ws` 与 `/video`。
- Fielddeck 网关会执行同源校验（比较 `Origin` 与请求 `Host` 及协议）。反向代理须保留客户端原始 `Host`（含端口）与真实协议（如通过 HTTPS 对外时让网关识别到正确的方案，或直接使用 HTTPS 回源）。
- 若网关本身仍直接暴露在局域网，不要省略 `--cert` / `--key`；网关会拒绝在非回环地址上以纯 HTTP 启动。
