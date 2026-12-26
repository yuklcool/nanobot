# SmartLight AI 智慧照明工作台（V2）：落地交互场景与双栏接口清单

> 本文档说明一线值班员在 **V2 左右双栏协同界面**（左侧「小羲·照明 AI 助手」+ 右侧 5-Tab 动态照明画布）中的核心业务场景、真实数据源口径与安全边界。

## 一、数据源与安全执行分级

| 标记 | 含义 | V2 贺州生产实测接入方式 |
|---|---|---|
| **SQL 只读** | 100% 只读查询贺州 PostgreSQL `sl.*` 业务表，零设备副作用 | `POST http://http-sql-server:8787/v1/query`（强制带 `X-Login-Id: hezhou` 满足 PG RLS，`max_rows<=500`） |
| **诊断只读** | 调用照明亚健康分析服务快速接口（`<2s`），超时优雅降级 | `GET http://10.10.50.138:5100/api/v0/light/*`（使用 `pageNum` / `pageSize` 分页，跳过慢接口 `abnormal-device`） |
| **安全预演（默认）** | `allowLiveControl=false` 时，确认控灯与消警仅写入本地持久化账本 | 写入 `<sessions_dir>/smartlight_ops.sqlite3`，回执明确标注**「预演回执（实控开关未开启，未动现场电闸）」** |
| **受控实控** | `allowLiveControl=true` 且经人工两步确认后下发 SmartWeb | 调用 `SmartWeb`（`/singlelamp/switch`、`/singlelamp/cancelSwitch`、`/rtuCommand/rtuSwitch` 等），带状态指纹防冲突 |

---

## 二、左侧 12 个 AI 领域工具与右侧画布自动联动映射

无论浏览器界面语言设为中文还是英文，快捷卡片与画布联动按钮始终向小羲发送**标准中文市政照明指令**。当小羲调用任一 `smartlight_*` 工具完成取数时，网关自动向当前会话推送 `smartlight.canvas_focus`，右侧画布即时切换到对应标签页并定位焦点：

| AI 工具名称 | 联动右侧画布 Tab | OpenUI 表格列（中文表头） | 自动定位焦点（`focus`） |
|---|---|---|---|
| `smartlight_overview` | `briefing`（AI 值班总览） | 指标、数值、单位、说明 | 全城总览态势 |
| `smartlight_schedule` | `briefing`（AI 值班总览） | 对象、今日开灯、今日关灯、控制方式、状态 | `road` |
| `smartlight_query_poles` | `topology`（拓扑根因与空间台） | 灯杆编号、道路、灯具、在线状态、开关状态、调光值(%)、功率(W)、末次上报时间 | `road`, `cabinet_code`, `pole_code` |
| `smartlight_rtu_status` | `topology`（拓扑根因与空间台） | RTU编号、控制箱、在线状态、支路状态、A相电压(V)、总电流(A)、当前报警、末次上报时间 | `road`, `cabinet_code` |
| `smartlight_diagnose_dark_area` | `topology`（拓扑根因与空间台） | 诊断项、结论、涉及数量、建议 | `road`, `cabinet_code` |
| `smartlight_propose_operation` | `control`（智能控灯与策略沙盘） | 序号、对象、当前状态、变更后 | `road`, `pole_code`, `kind` |
| `smartlight_alarm_summary` | `alarms`（告警降噪处置台） | 报警类型、报警条数、未处置条数 | `road`, `source` |
| `smartlight_alarm_list` | `alarms`（告警降噪处置台） | 报警编号、报警类型、设备编号、道路、报警时间、报警状态、报警信息 | `road`, `cabinet_code`, `pole_code`, `alarm_type` |
| `smartlight_lighting_rate` | `audit`（能耗稽核与亚健康体检） | 道路、区域、单灯亮灯率(%)、单灯在线率(%) | `road` |
| `smartlight_energy` | `audit`（能耗稽核与亚健康体检） | 控制箱编号、道路、期间用电量(kWh) | `road`, `cabinet_code` |
| `smartlight_daily_energy` | `audit`（能耗稽核与亚健康体检） | 日期、控制箱编号、日用电量(kWh)、数据状态 | `cabinet_code` |
| `smartlight_data_health` | `audit`（能耗稽核与亚健康体检） | 体检项、异常数量、严重程度、说明 | `severity` |

---

## 三、右侧 8 个画布实时 WebSocket RPC 接口

所有画布动作均在 `WebUICommandRouter` 中并发无锁分发（不占用单连接串行队列、不做 5 分钟陈旧缓存回放、断线不自动重放控灯请求）：

1. **`smartlight.canvas.briefing`**：聚合日出日落与白天断电静默期状态（`sl.b_sunrise_set`）、全城 99 路/131 箱/6,276 杆/11,454 灯规模、最新夜间亮灯率（`sl.open_rate` `calc_mode=2`）与在线率、告警降噪漏斗指标及 3 条主动 AI 洞察。
2. **`smartlight.canvas.topology`**：按道路、配电箱/RTU 或关键词检索贺州实测 GCJ-02 配电箱与灯杆（含双臂 `JSON_AGG` 灯头功率与末次带电电参，通过 `l_lamppost.transformer_id = r_control_cabinet.control_cabinet_id` 100% 关联），并生成 9 层供电拓扑因果推理链。
3. **`smartlight.canvas.control_sim`**：按道路或单杆统计主道灯/辅道灯/其他灯具盏数与额定功率（kW），查询关联支路 `external_power_flag` 常电保护状态与既有分时方案（经 `sl.control_unit_filter` 关联 `sl.l_onoff_plan`），实时计算夜间功率曲线与每晚/每月节电量及电费。
4. **`smartlight.canvas.control_act`**：支持 `prepare`（生成带状态指纹的 `OperationProposal` 并落库 `smartlight_ops.sqlite3`）→ `confirm`（校验 `prepared` 状态后生成预演回执或下发 SmartWeb）→ `revert`（解除临时人工控制恢复原方案）。
5. **`smartlight.canvas.alarms`**：执行确定性三级因果聚类（Stage 1 合并 RTU 与单灯告警 → Stage 2 剥离停用箱噪音、`<72h` 白天断电瞬态离线与 `>=72h` 长离线 → Stage 3 按上游配电箱共现归并根因事件包与零散单灯故障），融合 `smartlight_ops.sqlite3` 已处置状态。
6. **`smartlight.canvas.alarms_dispose`**：支持按 `event_ids` 单条处置或 `recovered_only=true` 一键归档全部已自愈告警，持久化写入 `smartlight_ops.sqlite3` 并返回最新告警列表。
7. **`smartlight.canvas.audit`**：输出多日道路亮灯率/上线率对比排行、按 `(rtu_id, read_date_time)` `MAX` 去重后的配电箱日用电异动（识别较前 7 日均值 `>50%` 骤降或激增），以及 `:5100` 亚健康体检卡片与按需展开的节点明细行。
8. **`smartlight.canvas.export_xlsx`**：内存生成标准 OOXML `.xlsx` 工作簿（支持 `repair_sheet` 现场抢修单、`subhealth_sheet` 亚健康整改台账、`energy_audit` 能耗稽核报表），通过 Base64 在浏览器端直接触发无临时文件下载。

---

## 四、十大高频运维场景落地表现

1. **值班交接班总览驾驶舱**：打开页面右侧自动加载贺州全城 6 大实测 KPI 与 3 条主动洞察；也可点击左侧「今晚运行总览」快捷卡，生成结构化总览表并主动提示白天断电静默期规则。
2. **黑灯道路 9 层拓扑根因诊断**：例如询问「帮我排查桃源路昨晚为什么大面积不亮」，小羲调用 `smartlight_diagnose_dark_area` 识别出控制器在线率 95%+ 但支路未启用/欠流导致 111 盏灯连片不亮，同时右侧自动切到「拓扑根因与空间台」高亮桃源路与对应配电箱因果链。
3. **空间点位搜索与双臂单杆体检**：在右侧拓扑台选择「潇贺大道西段」或搜索杆号（如 `平安西路002`、`爱莲西路001`），点击圆点即可查看整杆电压电流与主/辅道双臂各自额定功率、实测功率及开关状态，一键「送入控灯沙盘」或「让小羲深度诊断」。
4. **人机共驾分臂控灯与夜间策略仿真**：在右侧控灯沙盘选择「景观大道」，保持主道灯 100% 勾选、辅道灯调至 50%（或取消勾选某侧灯臂锁定防误关），实时查看节电收益，点击「① 预览影响范围 → ② 确认执行」获取安全预演回执，随后可点「↺ 解除临时控制」。
5. **RTU 支路合分闸（24h 外接电保护）**：在对话中提议控制箱支路开关，网关自动识别并排除 `external_power_flag=1` 的 24 小时常电支路，必须经确认卡人工点击确认才执行。
6. **千条告警四级因果降噪与一键派修导出**：右侧告警台将 1,200+ 条原始告警自动压缩为数十起配电箱级根因包与百余条零散单灯故障；一键「批量消警已恢复项」，并点击「📋 导出 Excel 现场抢修单」直接下载 `.xlsx` 工单发给外业班组。
7. **道路亮灯率/上线率异常排行与下钻**：右侧体检台柱状条清晰标红低亮灯率路段，点击道路名即跳到空间拓扑台查看未亮灯杆分布，或点「问小羲」在左侧拉出异常灯杆明细表。
8. **配电箱去重日用电骤降/激增稽核**：自动克服源库日报表 4 倍重复记录陷阱，精准揪出昨日电量较前 7 日均值暴跌（疑似跳闸/缺相）或激增（疑似白天常亮/漏电）的控制箱。
9. **28 项规则硬件亚健康预防性体检**：联动 `:5100` 检出满亮有功功率严重偏离（如额定 220W 实测 8.59W）、夜间带电调光 0%、30 天沉默控制器、回路电流突变及坐标越界，点击卡片内联看明细并导出整改台账 `.xlsx`。
10. **开关灯时间与在运行节能方案核查**：实时读取贺州当日日出日落时间与 31 套在运行单灯分时方案步骤（如《4景观大道22点关辅道》），辅助值班员核对自动策略与人工临时控制关系。
