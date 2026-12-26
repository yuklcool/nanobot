# SmartLight AI 智慧照明工作台（V2）：隔离部署、贺州实测库接入与回滚指南

> 面向运维与部署人员。本指南说明如何构建并部署包含 **左侧 AI 副驾 + 右侧 5-Tab 动态照明画布** 的 SmartLight V2 镜像，接入贺州生产只读 SQL 服务与 `:5100` 诊断引擎，并通过 `allowLiveControl` 严格管控硬件写入权限。
>
> **安全铁律：严禁在代码、配置文件模板、日志或工单记录中明文写入任何 API Key、登录口令或 Token。**

> [!CAUTION]
> **绝对禁止触碰 `10.10.50.167` 上的现网生产主容器 `nanobot-webui`（以及共享基础设施容器 `nanobot-http-sql-server`、`nanobot-gpt-vis-ssr`、`nanobot-smartlight-rating-mcp`）！**
>
> 在 `10.10.50.167` 上部署前后，必须记录并核对上述容器的 `Container ID` 与 `StartedAt` 完全一致；仅允许更新与重建隔离的交互实例 **`nanobot-interactive`（监听 `10.10.50.167:8766 -> 8765/tcp`）**。

---

## 一、V2 配置项说明（`config.json`）

### 1.1 `tools.smartlight`

| 配置项（camelCase / snake_case） | 默认值 | 说明 |
|---|---|---|
| `enabled` | `false` | 总开关。设为 `true` 后启用 12 个 `smartlight_*` 工具与右侧 5-Tab 动态照明画布 |
| `mode` | `"hezhou"` | 数据源模式：<br/>- `"hezhou"`（默认）：直连贺州 `sqlQueryUrl` + `diagnosisBaseUrl` 生产实测数据<br/>- `"auto"`：配置了 `sqlQueryUrl` 时走 `"hezhou"`，否则配置了 `apiBase` 时走 `"live"`，两者均空则报错（**绝不静默回退假数据**）<br/>- `"live"`：仅通过 SmartWeb HTTP 接口取数（需配置 `apiBase` 与 `organId`/`organroleId`）<br/>- `"demo"`：仅用于单元测试或纯离线沙箱演练 |
| `sqlQueryUrl` / `sql_query_url` | `"http://http-sql-server:8787/v1/query"` | 贺州只读 PostgreSQL HTTP 查询网关地址（单次上限 `max_rows<=500`，只读事务） |
| `sqlLoginId` / `sql_login_id` | `"hezhou"` | **必填**：作为 HTTP 请求头 `X-Login-Id` 发送，用于激活 PostgreSQL 行级安全策略（RLS 租户 `org934271147826487296`）；缺失时 RLS 将返回 0 行 |
| `sqlApiToken` / `sql_api_token` | `""` | 若只读 SQL 服务启用了 Bearer 鉴权则通过环境变量注入，日志中自动脱敏 |
| `diagnosisBaseUrl` / `diagnosis_base_url` | `"http://10.10.50.138:5100"` | 贺州照明 28 项亚健康诊断服务地址（超时或不可达时画布自动降级至 SQL 指标，不阻塞主流程） |
| `apiBase` / `api_base` | `""` | SmartWeb 后端地址（如 `http://123.232.113.241:4304/smartlight`），供开启 `allowLiveControl` 时下发受控指令 |
| `organId` / `organ_id` | `"org934271147826487296"` | SmartWeb 租户单位编号（贺州市本级） |
| `organroleId` / `organrole_id` | `""` | SmartWeb 数据角色编号（可选） |
| `headers` | `{}` | 附加 SmartWeb 认证请求头（日志脱敏） |
| `timeoutSeconds` / `timeout_seconds` | `15` | 上游接口超时秒数，范围 `(0, 120]` |
| `allowLiveControl` / `allow_live_control` | `false` | **真实硬件控制总开关（默认关闭）**。为 `false` 时，所有控灯确认与告警消警仅写入本地持久化账本 `sessions/smartlight_ops.sqlite3` 并生成「预演回执」，绝不触碰现场电闸 |

### 1.2 `channels.websocket`

```json
{
  "channels": {
    "websocket": {
      "enabled": true,
      "openuiEnabled": true,
      "openui": {
        "generation": "model",
        "defaultMode": "auto"
      }
    }
  }
}
```

当 `tools.smartlight.enabled=true` 且 `openuiEnabled=true` 时，WebSocket `ready` 握手帧会在 `openui.smartlight` 中通告：
`{"enabled": true, "source_mode": "live", "operations": true, "canvas": true, "live_control": false}`，前端据此自动挂载右侧 5-Tab 照明工作台。

---

## 二、`10.10.50.167`（`nanobot-interactive`）标准部署步骤

### 1. 本地全量构建与门禁校验

前后端代码与静态资源必须来自同一 Git 提交（分支 `codex/smartlight-ai-console`）：

```bash
# 1) 构建最新前端静态产物到 nanobot/web/dist/
cd webui
node scripts-openui-manifest.mjs --check
bun scripts/check-locale-copy.mjs
bun run check:imports
bun run typecheck
bun run build

# 2) 构建包含 nanobot/web/dist/ 的 Python wheel
cd ..
python -m build --wheel
```

### 2. 部署前记录现网容器基线（只读）

登录 `10.10.50.167`，记录 `nanobot-webui`、`nanobot-http-sql-server`、`nanobot-gpt-vis-ssr`、`nanobot-smartlight-rating-mcp` 的完整 `Id` 与 `State.StartedAt`。

### 3. 基于交互底座构建新镜像并同步 `start.sh`

在 `nanobot-interactive:develop-13a87bf7` 底座（保留 Node 24、`openpyxl`、`chart-mcp-seed` 等既有技能依赖）之上安装新构建的 wheel，产出镜像 `nanobot-interactive:smartlight-<short_sha>`，并将 wheel 与 `SHA256SUMS` 放入 `/opt/ai/nanobot/nanobot-interactive/artifacts/<short_sha>/`，同步更新 `/opt/ai/nanobot/nanobot-interactive/start.sh` 中的校验哈希与路径，清理 `/tmp` 临时构建目录。

### 4. 更新 `nanobot-interactive/data/config.json`（保留既有 Provider / Auth / MCP）

在保留原有模型凭据、WebUI 鉴权密钥、`mcpServers` 与 `openui.tables` 的前提下，更新 `tools.smartlight` 为贺州实测数据 + 安全预演模式：

```json
{
  "tools": {
    "smartlight": {
      "enabled": true,
      "mode": "hezhou",
      "sqlQueryUrl": "http://http-sql-server:8787/v1/query",
      "sqlLoginId": "hezhou",
      "diagnosisBaseUrl": "http://10.10.50.138:5100",
      "apiBase": "http://123.232.113.241:4304/smartlight",
      "organId": "org934271147826487296",
      "allowLiveControl": false
    }
  }
}
```

### 5. 仅重建 `nanobot-interactive` 并执行真数验收

仅删除并按完全一致的网络（`nanobot-net`）、端口映射（`10.10.50.167:8766:8765`、`127.0.0.1:18791:18790`）、挂载卷与 `runtime.env` 重建 `nanobot-interactive`：
1. 核对 `nanobot-webui` 等其余 4 个容器 `Container ID` 与 `StartedAt` **零变化**；
2. 校验未携带 Token 访问受保护 API / WebSocket 返回 `401`，首页 `GET http://10.10.50.167:8766/` 返回 `200` 且包含新版 `SmartLightCanvasPane` 前端包；
3. 通过鉴权 WebSocket 实测全部 8 个 `smartlight.canvas.*` RPC（核对贺州 99 路 / 131 箱 / 6,276 杆 / 11,454 灯、GCJ-02 拓扑与 9 层因果链、景观大道控灯预演与回滚、告警漏斗与消警持久化、`:5100` 功率偏离明细、`.xlsx` 抢修单 `PK\x03\x04` 导出）以及 1 轮真实中文排障对话联动推送 `smartlight.canvas_focus`。

---

## 三、受控开启实控与应急回滚

| 运维动作 | 修改项 | 生效与影响 |
|---|---|---|
| **按书面授权开启夜间实控** | `tools.smartlight.allowLiveControl: true`，重启 `nanobot-interactive` | 需确保 SmartWeb 会话/接口鉴权就绪且夜间有人值守；画布顶部变为红色「真实数据·实控已开启」 |
| **紧急锁回安全预演（推荐日常状态）** | `tools.smartlight.allowLiveControl: false`，重启 `nanobot-interactive` | 立即切断一切现场控灯下发，保留 100% 贺州实时查询、9 层诊断、Excel 导出与本地预演回执 |
| **完全关闭照明工作台** | `tools.smartlight.enabled: false`，重启 `nanobot-interactive` | 卸载全部照明工具与右侧画布，恢复普通 nanobot / OpenUI 对话界面，历史会话无损保留 |
