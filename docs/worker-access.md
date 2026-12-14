# Hermes 子代理权限与联网研究

2026-12-14 在 hermes3 核对，Hermes Agent 为 `c0b3e123cf`。下列配置是待启用样例。它们不会随插件安装自动生效。

## 原生行为

| 层次 | 在哪决定 | 实际边界 |
| --- | --- | --- |
| 任务生命周期 | `agent/subagents/spawn.py`、`child_run.py` | 原生 Hermes 负责会话、进度、停止、worktree 和结果回收。两个 profile 已走这个流程 |
| 工具 | `agent/subagents/toolsets.py` | 原生工具循环从父代理继承，显式 toolsets 取交集，受禁用列表和子任务限制。请求收窄时还要注意 inherit_mcp_toolsets。子任务不能直接取得父代理的全部权限 |
| 运行时 | `agent/subagents/routes.py`、`agent/delegation_provider.py` | profile 自己解析模型、身份、凭据和终端策略。路由返回值没有网络或环境开关。Codex app-server 和 ACP 各自驱动整轮工具执行，父代理的工具名称不会因此自动注册到 CLI |
| 宿主登录 | `terminal_backends/local.py` | 原生本地终端可用相同系统用户的 HOME 和登录缓存。过滤已登记的环境变量无法隔离任意自定义密钥、磁盘或已登录 CLI 的令牌导出命令 |

现场只读验证使用了原生环境过滤函数和合成变量。已有宿主登录可完成受认证的只读请求，若干自定义哨兵变量仍可见。没有打印令牌。coder 的当前网络策略允许部分公共域名，限制访问认证目录。expert 的一条历史记录内，终端 DNS 失败与内置搜索返回链接同时出现。仅凭这一条记录无法确定所有过去失败的原因。

## 使用方式

1. 保留原来的 sandbox profile。对需要切换的路由，另建经过审查的 connected profile，保留目标模型、独立认证、只读限制和审批策略。在 [父配置](../examples/access.yaml) 中填写真实 profile 名。未配对的路由不受开关影响。既有 profile 的实际隔离由运行时负责，名称不会创建沙箱。
2. 需要公开网页检索时，可直接在受限 profile 配置研究工具，无需 full_access。下例使用同一个脚本，路径必须指向受信任且 worker 不可修改的安装目录。使用 Hermes 的 Python 解释器，保留 -I 隔离导入和 -B 禁写字节码。脚本依赖宿主 Hermes 的工具接口，无额外 Python 包。
3. 已登录操作优先由主代理在授权范围内调用现有工具，向 worker 提供必要的非敏感结果。若已有可信 MCP 服务，可按同样机制挂载限定操作的服务。认证由服务端管理。禁止把令牌写入 argv、prompt、返回内容或可读的配置。不要暴露任意命令执行、任意带认证的 URL 请求或凭据导出能力。主机没有登录或登录过期时应明确报告。
4. 若要求子代理直接运行任何宿主 CLI，同时保证它完全读不到宿主秘密，需要独立系统身份或隔离环境与受控的认证代理。允许同一系统用户任意读文件、执行命令和出网时，单靠路由、环境过滤或提示词无法实现这个保证。不要把完整 HOME、.env、认证目录或整个代理套接字转交子进程。

### ACP profile

在支持 stdio MCP 的 hermes-acp-runtime 版本中，合并到 `model.turn_runtimes.acp_session`。保留既有 command、sandbox 参数、env_passthrough 和权限策略。不要将 mcp_servers 放进父代理的任务参数。

```yaml
mcp_servers:
  hermes-web:
    - /opt/agent/.venv/bin/python
    - -I
    - -B
    - /opt/cli-coder/scripts/hermes_web.py
    - /opt/agent
    - parallel
```

### Codex app-server

在该运行时独立使用的受信任配置中加入下表。确认模型提供方所需的身份和登录配置仍由宿主维护。共享的全局配置会影响其他会话。

```toml
[mcp_servers.hermes-web]
command = "/opt/agent/.venv/bin/python"
args = ["-I", "-B", "/opt/cli-coder/scripts/hermes_web.py", "/opt/agent", "parallel"]
```

### 研究工具的范围

`scripts/hermes_web.py` 在临时 HOME 中启动原生 web 工具，使用独立配置，示例选择 Parallel 作为正文提取后端，搜索由 Hermes 自动选择。它不继承主 profile 的工具禁用项和供应商选择，仅在许可使用公共搜索与第三方页面提取时启用。查询词与 URL 会发到相应服务，禁止私有链接和敏感内容。脚本复用 Hermes 的 URL 安全检查，无任意 shell 和文件工具。返回的网页内容仍是不可信数据。服务端进程和宿主同用户，临时 HOME 只减少意外读取，不能充当 OS 隔离。

## 验收与回退

- 新会话先检查原生任务进度、终止与 worktree 归档。切换前确认两个 profile 都存在，核对实际选择的身份。指定执行者不可用时保持失败，不能静默改派。
- 在不传入真实密钥的测试环境用哨兵检查进程环境、文件可见性和返回内容。分别测试公开搜索、指定网页正文、已登录只读操作、拒绝越权命令。只用 HTTP 成功码无法证明登录复用。
- 现场分开验证了 AGY 的 ACP stdio 启动能力与脚本的 MCP 调用。空白临时配置下，公开 IANA 检索和 example.com 正文读取成功，终端调用被拒。现网自动选择的 openai-native 只支持搜索，未单配提取后端时 web_extract 返回错误。尚未进行真实模型端到端会话、切换生产 profile 或修改线上配置。
- 回退时将 access_mode 改回 sandbox，停止已有连接会话并启动新会话。也要移除直接添加在原有 profile 的 MCP 服务。路由开关无法撤销已经启动的进程或既有外部操作。
