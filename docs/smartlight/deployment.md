# SmartLight AI 控制台：隔离部署、启用与回滚指南

> 面向运维与部署人员。本指南说明如何在**独立、隔离的 nanobot 实例**上启用 SmartLight AI 控制台，按照 **先演示（demo）→ 再真实只读（live）→ 最后按授权开启真实控制** 的顺序推进，以及如何一键回滚。
>
> **严禁在配置文件、脚本、文档或聊天记录中写入任何真实密钥、口令或令牌。** 所有凭据均通过环境变量占位符 `${...}` 注入。

> [!CAUTION]
> **严禁触碰 `10.10.50.167` 上的生产主实例 `nanobot-webui`（贺州主实例）！**
>
> `10.10.50.167` 上同时存在两个完全独立的容器：
> - **`nanobot-webui`（贺州主实例）**：现网生产实例，带独立挂载目录与定时巡检任务，**与本项目无关，任何情况下禁止停止、重启、改配置、换镜像或覆盖其数据目录**。
> - **`nanobot-interactive`（贺州交互实例）**：独立的交互式 OpenUI 实例，有独立的数据目录与启动脚本。
>
> 建议先在全新的本地或测试主机独立实例中完成验证；后续试点上线时，也只允许部署到**独立的隔离实例或 `nanobot-interactive`**，并先做好数据目录备份。

---

## 一、部署前提

1. **前后端版本必须一致**：SmartLight AI 控制台包含 Python 网关、内置 WebUI 静态资源与 OpenUI 组件清单，需从同一提交（分支 `codex/smartlight-ai-console` 或后续合并后的固定版本提交）构建 Docker 镜像或 Python wheel，切勿混用旧版 WebUI 与新版后端。
2. **独立数据目录与端口**：为新实例准备独立的数据目录（存放 `config.json`、`workspace/`、`sessions/` 及 `openui.sqlite3`）和独立端口，测试阶段建议只绑定到 `127.0.0.1`（通过 SSH 端口转发访问），不要直接暴露到公网。
3. **模型 Provider**：需准备可用的模型 API 凭据；若开启 `channels.websocket.openui.generation: "model"`，每轮交互视图会增加一次独立的 UI 模型请求（可改为 `"preview"` 仅展示表格与确认卡，不产生额外 UI 模型调用）。
4. **网络连通性（仅真实模式需要）**：若切换到真实模式，容器需能访问 SmartWeb 后端地址（`apiBase`，例如 `http://<smartweb-host>:9090/smartlight`）。如同时接入内网 HTTP MCP 服务（如只读 SQL MCP），还需按需在 `tools.ssrfWhitelist` 中放行对应单主机 CIDR（如 `127.0.0.1/32`）。

---

## 二、配置项说明

nanobot 配置支持驼峰（camelCase，推荐用于 `config.json`）和下划线（snake_case）两种写法，以下以 `config.json` 常用的驼峰写法为准：

### 2.1 `tools.smartlight`

| 配置项（camelCase / snake_case） | 默认值 | 说明 |
|---|---|---|
| `enabled` | `false` | 总开关。为 `false` 时不加载任何 SmartLight 工具，OpenUI 保持原有通用行为 |
| `mode` | `"auto"` | 数据源模式：`"demo"` 强制使用内置虚拟照明系统；`"live"` 强制连 SmartWeb；`"auto"` 在配置了 `apiBase` 时走真实系统，否则走演示环境 |
| `apiBase` / `api_base` | `""` | SmartWeb 后端根地址，必须为 `http://` 或 `https://` 开头（例：`http://<host>:9090/smartlight`） |
| `organId` / `organ_id` | `""` | SmartWeb 数据分组（单位）编号。**真实模式必填 `organId` 或 `organroleId` 至少其一**，否则系统拒绝运行（防止 SmartWeb 跳过租户过滤） |
| `organroleId` / `organrole_id` | `""` | SmartWeb 数据角色编号，与 `organId` 至少填其一 |
| `headers` | `{}` | 附加认证请求头（如 `{"x-Authentication-Token": "${SMARTLIGHT_API_TOKEN}"}`），运行日志中不打印 |
| `timeoutSeconds` / `timeout_seconds` | `15` | 调用 SmartWeb 接口超时时间（秒），范围 `(0, 120]` |
| `allowLiveControl` / `allow_live_control` | `false` | **真实系统写操作总开关，默认关闭**。为 `false` 时拒绝所有真实系统的开关灯、调光、支路开关和报警处置；演示环境的写操作始终允许以便演练 |

### 2.2 `channels.websocket` 与 `openui`

| 配置项 | 推荐值 | 说明 |
|---|---|---|
| `openuiEnabled` | `true` | 开启 OpenUI 交互组件层 |
| `openui.defaultMode` / `default_mode` | `"auto"` | 新浏览器/无本地偏好时的默认交互模式（默认为 `"markdown"`；设为 `"auto"` 后值班员首次登录即可自动看到表格、图表和确认卡） |
| `openui.generation` | `"model"` 或 `"preview"` | `"model"` 按内容自动生成图表/快捷选项/表单；`"preview"` 不调用额外 UI 模型，只展示预设表格与确认卡 |
| `openui.tables` | 可不填 | 开启 `tools.smartlight.enabled` 后，网关会自动合并内置的 SmartLight 表格预设；若手动配置同名条目，以手动配置为准 |

---

## 三、分步启用流程（先演示，再真实只读，最后受控放开）

### 第 1 步：演示模式上线（推荐所有新实例从这里开始）

不配置 `apiBase`，设置 `"mode": "demo"`、`"allowLiveControl": false`，使用内置的虚拟照明系统验证完整交互（包括控灯预览→确认→回执→再次查询状态变化）。

**配置片段示例（`config.json`）：**

```json
{
  "agents": {
    "defaults": {
      "workspace": "/home/nanobot/.nanobot/workspace",
      "model": "openai/gpt-4o-mini",
      "provider": "openai"
    }
  },
  "providers": {
    "openai": {
      "apiKey": "${LLM_API_KEY}"
    }
  },
  "channels": {
    "websocket": {
      "enabled": true,
      "host": "0.0.0.0",
      "port": 8765,
      "tokenIssueSecret": "${NANOBOT_WEB_TOKEN}",
      "openuiEnabled": true,
      "openui": {
        "generation": "model",
        "defaultMode": "auto"
      }
    }
  },
  "tools": {
    "restrictToWorkspace": true,
    "smartlight": {
      "enabled": true,
      "mode": "demo",
      "allowLiveControl": false
    }
  }
}
```

**启动隔离容器示例（Linux / macOS 测试主机）：**

```bash
# 1. 从验收通过的分支/提交构建镜像（记录 commit SHA）
git rev-parse HEAD
docker build --build-arg NANOBOT_CHANNELS= -t nanobot-smartlight:test .

# 2. 创建独立数据目录并放好上面的 config.json
mkdir -p "$HOME/nanobot-smartlight-data"
chmod 700 "$HOME/nanobot-smartlight-data"

# 3. 通过环境变量注入凭据（切勿写入仓库或明文留档）
read -rs -p 'LLM API Key: ' LLM_API_KEY; echo
export LLM_API_KEY
export NANOBOT_WEB_TOKEN="$(openssl rand -hex 32)"

# 4. 启动独立容器（仅绑定本机回环地址）
docker run -d --name nanobot-smartlight-test \
  -p 127.0.0.1:8765:8765 \
  -e LLM_API_KEY -e NANOBOT_WEB_TOKEN \
  -v "$HOME/nanobot-smartlight-data:/home/nanobot/.nanobot" \
  nanobot-smartlight:test \
  gateway --foreground --config /home/nanobot/.nanobot/config.json
```

**第 1 步验证清单：**
- 打开 `http://127.0.0.1:8765/`，用 `NANOBOT_WEB_TOKEN` 登录；
- 新建空白对话，能看到 **6 张照明快捷卡片**，顶部交互组件默认为 **自动**；
- 点击"今晚运行总览"、"未处置报警研判"、"道路亮灯率异常排查"，能看到表格、图表及行内下钻按钮；
- 测试一句"把人民路主道灯调光到 60%"：确认出现确认卡，来源标记显示 **演示环境**；点击"确认执行"后出现回执，再次查询人民路灯杆状态已更新为 60%。

---

### 第 2 步：切换到真实系统只读模式（仍禁止真实控制）

完成演示验证并获得项目负责人提供的 `apiBase`、单位范围（`organId` / `organroleId`）与访问凭据后，修改 `tools.smartlight` 节（**保持 `allowLiveControl: false`**）：

```json
  "tools": {
    "restrictToWorkspace": true,
    "smartlight": {
      "enabled": true,
      "mode": "live",
      "apiBase": "${SMARTLIGHT_API_BASE}",
      "organId": "${SMARTLIGHT_ORGAN_ID}",
      "organroleId": "${SMARTLIGHT_ORGANROLE_ID}",
      "headers": {
        "x-Authentication-Token": "${SMARTLIGHT_API_TOKEN}"
      },
      "timeoutSeconds": 15,
      "allowLiveControl": false
    }
  }
```

> [!NOTE]
> - `organId` 与 `organroleId` **至少配置一个**，未用的那个可留空字符串或省略；若两者皆空，服务会直接拒绝在真实模式下运行，防止跨单位越权查询。
> - 如 SmartWeb 接口不需要额外请求头，可省略 `headers` 字段。
> - 将 `SMARTLIGHT_API_BASE`、`SMARTLIGHT_ORGAN_ID`（或 `SMARTLIGHT_ORGANROLE_ID`）及 `SMARTLIGHT_API_TOKEN` 通过容器 `-e` 或部署系统的密钥管理传入，重建容器生效。

**第 2 步验证清单：**
- 新建对话查询"今晚运行总览""未处置报警""昨晚亮灯率"，核对来源标记为 **真实系统**，并与 SmartWeb 真实页面数据核对一致；
- 核对返回的道路、控制箱全部属于配置的单位范围；
- 故意发起一次控灯提议并点击"确认执行"，**应被网关拒绝**（提示真实控制未开启），确保安全开关生效。

---

### 第 3 步：按书面授权开启真实控制（高风险，谨慎执行）

仅在满足 [roadmap.md](roadmap.md) 阶段 1c 前提（已核对真实数据一致性、租户隔离通过、拿到控制授权范围、夜间窗口有人值守）后，才把 `allowLiveControl` 改为 `true` 并重建容器：

```json
      "allowLiveControl": true
```

**开启前必查：**
- 严格控制 `NANOBOT_WEB_TOKEN`（WebUI 登录口令）的知情范围——当前 WebUI 为实例共享权限，能登录的人即可点击确认执行；
- 先在授权的单个测试灯杆、单条测试道路、单个测试支路上验证，核对回执与稍后上报状态一致；
- 验证完毕若暂不需要继续控制，建议立刻把 `allowLiveControl` 改回 `false` 并重启。

---

## 四、应急关闭与回滚

回滚分三个层级，均**不会删除历史会话和 `openui.sqlite3` 快照数据**：

| 场景 | 操作 | 效果 |
|---|---|---|
| **仅紧急停用真实控灯**（保留只读查询） | 将 `tools.smartlight.allowLiveControl` 设为 `false`，重启该隔离容器 | 立即阻止所有真实系统的控灯、支路开关与报警处置；查询与看板不受影响 |
| **切回演示环境**（排查真实接口问题） | 将 `tools.smartlight.mode` 设为 `"demo"`、`allowLiveControl` 设为 `false`，重启容器 | 所有请求改走内置演示数据，界面标明"演示环境" |
| **完全关闭 SmartLight 功能** | 将 `tools.smartlight.enabled` 设为 `false`，重启容器 | 卸载全部 SmartLight 工具、快捷卡片与操作能力，恢复普通 nanobot/OpenUI 实例 |
| **连同 OpenUI 一并关闭** | 再将 `channels.websocket.openuiEnabled` 设为 `false`，重启容器 | 退回纯文字 WebUI 聊天；保留原会话与 sidecar 文件 |

**代码镜像回滚注意事项：**
- 如需回滚到旧版容器镜像，请保持 `tools.smartlight.enabled: false`，并确认旧镜像与当前 `openui.sqlite3` schema 兼容（详见 [openui-integration.md](../openui-integration.md)）。
- 无论执行哪一级回滚，都**只操作本隔离容器**，切勿触碰 `10.10.50.167` 上的 `nanobot-webui` 生产主实例。
