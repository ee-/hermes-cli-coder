# Worker 直接执行

`coder` 和 `expert` 保留各自的身份与原有 CLI 限制。主代理不参与工具授权。公开网页可用 `public_get` 读取，无需交给搜索引擎。只支持公开 IPv4 HTTPS 的默认端口、GET、64 KiB 内 UTF-8 正文。禁止重定向、调用者自定义请求头和携带敏感参数的 URL。该工具不会开放任意终端网络。

## 需要登录时

在已登录的 Hermes 本机所有者私聊里，让原 worker 用 `host_plan` 提交一批命令。发送它返回的 `/worker-approve <编号>`，核对角色和完整参数后点「批准这批命令」。回原对话发「继续」，由该角色使用 `host_cli` 携带编号和原参数执行。Main 不调用宿主 CLI。普通聊天文字不能批准。无需 Mac 签名。

每批最多十条，不允许重复。待确认请求和批准后的执行窗口分别为十分钟。取消、拒绝或超时后重新提案。执行资格在启动命令前消耗，发生超时或错误先检查实际结果。批准保存在网关内存中，重启即失效。编号绑定角色和参数，不绑定单一会话，请勿转发。信任边界包含网关及同一系统账号下能运行任意宿主代码的程序。

`chat_rules` 按参数逐项匹配，示例见 scripts/chat_rules.example.json。仅授予经过审查的命令格式、配置文件和输出字段。新增 CLI 需要审查规则，不能安全地自动开放任意已登录命令。PR 查询和合并在不同批次时分别确认。合并绑定提交 SHA，列表可能分页。不要在命令参数中写入密钥。

## 部署边界

- 运行时用绝对路径调用 Hermes Python 的 `-I -B scripts/worker_host.py POLICY SHA256`。两个角色分别配置，服务启动时检查策略摘要和文件权限。原生 Hermes 入口可安装 adapters/worker_host，其 server.json 只接受部署者设定的 script、policy、sha256 三个字段。
- 在网关对应配置中安装并启用 adapters/worker_approval 为 worker-approval。策略包含 worker、chat_rules、grants。grants 是固定的 argv、read_files、result 和可选 fields 数组组成的对象列表。可选的旧版离线签名使用 public_key 指定专用 SSH Ed25519 公钥。签名工具只在所有者 Mac 上使用 ~/.config/hermes-worker/owner。私钥不要上传，签名文件经 SSH 写入 hermes3 上 ~/.hermes/credentials/worker-approvals 下对应角色目录。
- 受限 CLI 使用 Linux x86_64 Landlock ABI 3 以上、独立空目录和最少环境变量。只运行 /usr/bin 下 root 拥有的程序。已批准程序能读取所选文件并联网，因而仍须信任其行为。Landlock 文件策略不能隔离 IPC 或证明程序不会外发已授权数据。密钥环、交互登录、OAuth 写回、仓库内写入和任意服务认证不保证可用。修改主机信任配置需重新加载服务。
- 这不是自然语言审批引擎。聊天中的授权文字不会自动变成宿主签名。没有可信审批来源时拒绝执行，不换模型、不代办、不盲重试。
