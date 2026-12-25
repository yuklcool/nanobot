# SmartLight AI 控制台：落地交互场景清单

> 每个场景都按同一格式说明：**一线用户怎么说 → AI 怎么做（对应 SmartWeb 的真实接口与数据表）→ 界面交互 → 可落地性 → 本期是否实现**。
>
> 接口路径均以 SmartWeb 后端前缀 `/smartlight` 为基础（`lightai` 为 `/light-ai`）。"AI 怎么做"一栏列出的是该场景在 SmartWeb 中**真实存在、经代码审计确认**的接口和表；具体调用哪几个由实现决定，以最终代码为准。所有真实系统查询都必须带上单位范围（`organId` 或 `organroleId`），并显式分页（`pageNum≥1`、`pageSize≤50`），避免 SmartWeb 不分页时返回全表。

## 读懂"可落地性"

| 标记 | 含义 |
|---|---|
| **PURE-DB** | 只读写 SmartWeb 数据库，不经过 IoT 网关，不动现场设备。真实系统里可直接、安全地使用 |
| **PURE-DB 写入** | 只改数据库里的记录（如报警处置状态），不动设备；仍需确认卡 |
| **EXT-IOT** | 经 IoT 网关把命令送到现场设备。真实系统里需要管理员打开 `allowLiveControl`，且结果是异步的 |
| **演示 / 真实** | 演示环境（内置虚拟照明系统，操作后数据会变化）全部场景可用；真实系统按上面的条件可用 |

## 场景总览

| # | 场景 | 类型 | 本期 |
|---|---|---|---|
| 1 | 运行总览驾驶舱 | PURE-DB 只读 | ✅ |
| 2 | 未处置报警研判 + 下钻 + 批量处置 | PURE-DB 只读 + PURE-DB 写入 | ✅ |
| 3 | 道路亮灯率/在线率异常 → 异常灯杆证据 | PURE-DB 只读 | ✅ |
| 4 | 控制箱用电 → 分日用电 | PURE-DB 只读 | ✅ |
| 5 | 资产定位与单杆体检 | PURE-DB 只读 | ✅（不含实时巡测） |
| 6 | 黑灯区域根因诊断（箱跳闸 vs 单灯故障） | PURE-DB 只读 | ✅ |
| 7 | 安全控灯（单杆/道路开关灯调光，解除临时控制） | EXT-IOT | ✅ 演示可用；真实需开启控制开关 |
| 8 | RTU 支路开关（保护 24h 外接电） | EXT-IOT | ✅ 演示可用；真实需开启控制开关 |
| 9 | 数据健康体检（对齐 lightai 12 项） | PURE-DB 只读 | ✅ |
| 10 | 今晚开关灯时间与节能方案查看 | PURE-DB 只读 | ✅（仅查看） |

本期 AI 可用的工具与表格列（列名即界面表头）：

| 工具 | 表格列 |
|---|---|
| `smartlight_overview` 运行总览 | 指标、数值、单位、说明 |
| `smartlight_alarm_summary` 报警汇总 | 报警类型、报警条数、未处置条数 |
| `smartlight_alarm_list` 报警明细 | 报警编号、报警类型、设备编号、道路、报警时间、报警状态、报警信息 |
| `smartlight_lighting_rate` 亮灯率/在线率 | 道路、区域、单灯亮灯率(%)、单灯在线率(%) |
| `smartlight_energy` 控制箱用电 | 控制箱编号、道路、期间用电量(kWh) |
| `smartlight_daily_energy` 分日用电 | 日期、控制箱编号、日用电量(kWh)、数据状态 |
| `smartlight_query_poles` 灯杆查询 | 灯杆编号、道路、灯具、在线状态、开关状态、调光值(%)、功率(W)、末次上报时间 |
| `smartlight_rtu_status` RTU 状态 | RTU编号、控制箱、在线状态、支路状态、A相电压(V)、总电流(A)、当前报警、末次上报时间 |
| `smartlight_diagnose_dark_area` 黑灯诊断 | 诊断项、结论、涉及数量、建议 |
| `smartlight_data_health` 数据体检 | 体检项、异常数量、严重程度、说明 |
| `smartlight_schedule` 开关灯时间 | 对象、今日开灯、今日关灯、控制方式、状态 |
| `smartlight_propose_operation` 提议操作（不执行） | 序号、对象、当前状态、变更后 |

每张表最多 50 行；超过时会标明"已截断"，不会把前 50 行冒充全部结果。AI 在回答里不会出现这些工具名、表名或 SQL，只用业务语言。

---

## 场景 1：运行总览驾驶舱

**一线用户怎么说**
> "现在全区亮灯和设备运行情况怎么样？有哪些异常？"
> "今晚运行总览。"

**AI 怎么做**
- RTU 运行概况：`/rOverviewReport/getDataByRtuRunStatistical`、`/rRtu/getRtuStateCountDataByConditionNew`（RTU 总数、在线、离线、报警、停用；表 `r_rtu`、`r_coplog`、`r_hitch_alarm`）
- 单灯概况：`/lLamppost/getTotalStatus` 或 `/lCoplog/getTotalCount`（亮、灭、离线、故障；表 `l_lamppost`、`l_alonelamp`、`l_coplog`）
- 综合指标：`/dashboard/getOverviewRate`（RTU 在线率、单灯在线率、亮灯率、节能率）
- 报警数：`/rHitchAlarm/countHitchAlarm`（今日、昨日、未清除报警）
- 今日开关灯时间：`/lProgramDetailResults/getBeginAndLastTimeByDate` 或 `/systemOverview/getLightOnOffTimeByDateNew`

**界面交互**：指标卡（总灯数、在线率、亮灯率、未处置报警数）+ 总览表（指标/数值/单位/说明）+ 报警分类图；末尾给出"我可以继续……"的下一步选项（如"查看未处置报警"）。

**可落地性**：PURE-DB，演示与真实均可用。替代 SmartWeb 默认的假数据首页，并合并"RTU 运行统计"和"单灯运行统计"两个分散看板。白天时 AI 会主动说明"单灯离线多为白天断电，夜间数据更有参考价值"。

**本期**：✅ 实现。

---

## 场景 2：未处置报警研判 + 下钻 + 批量处置

**一线用户怎么说**
> "列出还没处置的报警，按类型汇总。"
> "今天的 RTU 漏电和白天亮灯报警有哪些？把已经恢复的批量标记为已处置。"

**AI 怎么做**
- 汇总：`/rHitchAlarm/countHitchAlarmByReason`、`/lHitchAlarmReport/getAlarmReportTypeCount`
- RTU 报警明细：`/rHisHitchAlarm/getDataByRtuAlarm`（按 `conductStatue` 处置状态、`hitchDicId` 报警类型、时间范围筛选；表 `r_his_hitch_alarm`、`b_hitch_dic`）
- 单灯报警明细：`/lHitchAlarmReport/getDataByCondition`（按 `isConduct`、道路、灯杆筛选；表 `l_hitch_alarm_report`）
- 批量处置（需确认）：RTU 报警 `/rHisHitchAlarm/setRtuConductStatusDisposed`（**正确地把报警编号放进请求体**，修复 SmartWeb 处置按钮失效的缺陷）；单灯报警 `/lHitchAlarmReport/handlingAlarm`
- 报警类型对照 `b_hitch_dic`：如 htch008 电源停电、htch007 异常灭灯、htch006 异常亮灯、htch047 支路漏电报警、htch019 灯源故障、htch028 单灯不在线等

**界面交互**
1. 汇总表（报警类型/报警条数/未处置条数），每行有 **"查看明细"** 按钮；
2. 明细表（报警编号/类型/设备/道路/时间/状态/信息），每行有 **"分析这条报警"** 按钮；时间、道路等条件沿下钻自动带入；
3. 用户要求处置时，AI 生成 **确认卡**：列出将处置的报警（最多显示 20 条样例 + 总数）、提示"仅修改处置状态，不会操作现场设备"；点击"确认执行"后显示回执。

**可落地性**：查询为 PURE-DB；处置为 PURE-DB 写入（只改数据库处置状态）。演示与真实均可。

> [!NOTE]
> 报警处置不动设备，但它会改变 SmartWeb 中的业务记录，所以同样走确认卡。真实系统下是否要求打开 `allowLiveControl` 才允许处置，按合同属于"真实写入"一律受该开关约束。

**本期**：✅ 实现（下钻能力沿用交互实例已验证的"查看明细/分析这条报警"）。

---

## 场景 3：道路亮灯率/在线率异常 → 异常灯杆证据

**一线用户怎么说**
> "昨晚哪些道路亮灯率低于 95%？"
> "人民路在线率为什么不到 100%？"

**AI 怎么做**
- 道路亮灯率：`/openRate/getReportDetailByConditionWithStreet`、`/openRate/getDataByCondition`（表 `open_rate`）
- 单灯在线率：`/lLampOnlineRate/getDataByCondition`、`/lLampOnlineRate/getAvgRateByDate`（表 `l_lamp_online_rate`）
- 证据下钻：`/openRate/getOpenRateDetail`、`/openRate/getOffLampNum_realtime`（未亮灯杆）、`/lLampOnlineRate/getLightNotOnlineInfoByCondition`（离线灯杆）、`/lCoplog/getLampDetialList`（实时状态，表 `l_coplog`）
- 不参与考核的灯：`/openRate/summaryNonCalcReason`（施工、断电等排除原因）
- **不会**调用 `/openRate/preview`、`/lLampOnlineRate/preview`（这两个依赖外部报表服务）

**界面交互**：道路排名表（道路/区域/单灯亮灯率(%)/单灯在线率(%)）+ 柱状图；亮灯率或在线率低于 100% 的行自动出现 **"查看异常灯杆"** 按钮，点开得到灯杆表（灯杆编号/道路/灯具/在线状态/开关状态/调光值/功率/末次上报时间），并区分"未亮""离线""缺数据"。

**可落地性**：PURE-DB，演示与真实均可。结果为空时如实显示"该时段无数据"——**绝不**像 SmartWeb 那样填充 2021 年演示数据，也不截断为 7 天。AI 会把分析锚定在夜间亮灯时段，区分白天断电与夜间真实故障。

**本期**：✅ 实现。

---

## 场景 4：控制箱用电 → 分日用电

**一线用户怎么说**
> "上周各控制箱用电量排名？"
> "3 号控制箱这个月每天用了多少电，有没有哪天数据缺失？"

**AI 怎么做**
- 期间用电：`/rEnergyReport/getDataByCondition`、`/rEnergyReport/getDateEnergySum`、`/rEnergyReport/getMonthOrYearEnergySum`（表 `r_energy_report`，含起止表码）
- 异常统计：`/rEnergyReport/getCountDataByCondition`（抄表失败数、突变数）
- 分支路用电（后续可扩展）：`/rtuRelayEnergyReport/getDataByCondition`（表 `r_rturelay_energy_report`）

**界面交互**：控制箱用电表（控制箱编号/道路/期间用电量(kWh)）+ 排名图；每行有 **"查看分日用电"** 按钮，点开得到分日表（日期/控制箱编号/日用电量(kWh)/数据状态）+ 折线图。"数据状态"明确区分"缺数"与"实测为 0"，且不会把累计表码当成用电量相加。

**可落地性**：PURE-DB，演示与真实均可。

**本期**：✅ 实现（沿用交互实例已验证的"查看分日用电"下钻，并扩展到本期工具返回的表格）。

---

## 场景 5：资产定位与单杆体检

**一线用户怎么说**
> "查一下灯杆 人民路015 在哪、现在什么状态。"
> "3 号控制箱下面都有哪些灯杆？"

**AI 怎么做**
- 找灯杆：`/Web/LampPost/searchByLampPostCode`、`/lLamppost/getDataByConditionForFacility`（表 `l_lamppost`）
- 单杆运行视图：`/lLamppost/getLampDetialList`、`/lCoplog/getLampDetialList`（灯头、实时电参、当前报警；表 `l_coplog`、`l_alonelamp`、`l_hitch_alarm`）
- 最近一次亮灯时的电参：`/lAlonelampLastElecparam/getDataByCondition`
- 上游追溯：`/devicesearch/getControlCabinetDataByLamppostId`、`/lLamppost/getMapLamppostDetailById`（所属控制箱、回路、坐标）
- 控制箱下的灯杆：`/rControlCabinet/getControlCabineLamppost`
- 历史曲线（按需）：`/lHisCoplog/getDataByCondition`

**界面交互**：灯杆表（灯杆编号/道路/灯具/在线状态/开关状态/调光值(%)/功率(W)/末次上报时间），多灯头灯杆按灯头分行；回答中说明所属控制箱、回路与位置；下一步选项如"诊断这条路的黑灯原因""给这根灯杆调光（预览后确认）"。

**可落地性**：PURE-DB，演示与真实均可。展示的是**最近一次上报**的数据，并显示上报时间。

> [!NOTE]
> "立即巡测"（让设备马上上报一次）在 SmartWeb 中走 IoT 网关（`/singlelamp/tourMeasuringByCondition` 等），结果靠异步推送返回，本期不做，列入后续阶段。

**本期**：✅ 实现（不含实时巡测）。

---

## 场景 6：黑灯区域根因诊断（控制箱/支路跳闸 vs 单灯故障）

**一线用户怎么说**
> "华夏大道为什么有一片灯没亮？是控制箱跳闸还是单灯坏了？"

**AI 怎么做**
1. 找出该路段未亮/离线的灯杆：`/lCoplog/getLampDetialList`（按道路、亮灭状态、在线状态筛选）
2. 按所属控制箱/RTU/回路分组，查看上游供电状态：`/rHisCoplogPhase/getRtuRealTimeStatusList` 或 `/streetLight/getRtuCurrentStatus`（RTU 在线、支路状态、三相电压电流；表 `r_coplog`）
3. 查上游报警：`/rHisHitchAlarm/getDataByRtuAlarm`（如 htch008 电源停电、htch009 缺相、htch007/htch053 异常灭灯、htch017 回路断路、htch012 接触器失效）
4. 查成片停灯事件：`/lBatchAlarm/getDataByCondition`
5. 查单灯故障：`/lHitchAlarmReport/getDataByCondition`（如 htch019 灯源故障、htch025 熔断器故障、htch027 进线无电、htch028 单灯不在线）
6. 判断：黑灯集中在同一支路/回路且该支路断开或有停电/缺相报警 → **箱/支路问题**；黑灯分散、上游供电正常 → **单灯问题**；白天时段 → 先提示可能是正常断电

**界面交互**：诊断表（诊断项/结论/涉及数量/建议），例如"上游供电：3 号控制箱支路 2 断开｜涉及 18 杆｜建议现场检查接触器或合闸"；附受影响灯杆表；下一步选项如"查看该 RTU 状态""合上该支路（预览后确认）"。

**可落地性**：PURE-DB，演示与真实均可。诊断本身只读，任何后续操作仍走确认卡。

**本期**：✅ 实现。

---

## 场景 7：安全控灯（单杆/道路开关灯与调光、预览 → 确认 → 回执、解除临时控制）

**一线用户怎么说**
> "把人民路的主道灯调光到 60%。"
> "关掉灯杆 人民路015 的人行道灯。"
> "恢复人民路的计划控制。"（解除临时控制）

**AI 怎么做**
1. 解析目标（道路/灯杆、灯头用途、动作、调光值），调用"提议操作"工具（操作类型 `lamp.control` 或 `lamp.cancel_override`）。这一步**不产生任何副作用**。
2. 网关在单位范围内核对目标，计算影响范围（灯杆/灯头数量、当前状态），生成状态指纹，并附注意事项：
   - 白天时段且灯杆为"白天断电"类型 → "当前为白天，多数灯杆无电，命令可能要到夜间通电后才生效"；
   - 存在离线灯 → "其中 N 盏离线，命令无法送达"；
   - 多灯头灯杆 → 只改目标灯头，其他灯头保持不变。
3. 用户点击"确认执行"后，网关重新核对状态，再调用：
   - 开关灯/调光：`POST /singlelamp/switch`，`controlMode=LAMPPOST`（按灯杆）或 `STREET`（按道路），参数中开灯=100%、关灯=0%、调光=1–100%；
   - 解除临时控制：`POST /singlelamp/cancelSwitch`（恢复按计划运行）。
4. 若目标状态在预览后发生变化 → 返回"冲突"，要求重新预览。

**界面交互**：**确认卡**——标题（如"人民路 主道灯 调光至 60%"）、影响说明、风险等级（低/中/高）、注意事项、目标样例（最多 20 行，其余显示"另有 N 个"）、来源标记（演示环境/真实系统）、按钮"确认执行""取消"；预览表格列为 序号/对象/当前状态/变更后。执行后卡片变为回执（已受理/失败/冲突/已取消/结果未知），结果未知时提供"查询结果"按钮。

**可落地性**：EXT-IOT。
- 演示环境：完整可用，执行后再查询会看到灯的状态已改变。
- 真实系统：需要管理员配置单位范围并显式打开 `allowLiveControl`；"已受理"表示 SmartWeb 已接受并转发命令，**现场是否已执行需稍后查询灯杆状态确认**（NB-IoT/Cat.1 设备结果异步回报）。

**相比 SmartWeb 改进**：增加影响范围预览与人工确认（SmartWeb 批量控灯一键执行）；修复双臂灯杆误关缺陷；不使用 SmartWeb 中不校验单位与权限、且忽略执行结果的 `/Web/LamppostAI/openCloseLamppost` 接口。

**本期**：✅ 实现（真实控制默认关闭）。

---

## 场景 8：RTU 支路开关（保护 24 小时外接电）

**一线用户怎么说**
> "3 号控制箱支路 1 和支路 3 合闸。"
> "把 RTU 03712012 的支路 2 断开。"

**AI 怎么做**
1. 查当前状态：`/rRtu/getRtusByConditionNew`、`/rHisCoplogPhase/getRtuRealTimeStatusList`、`/rRtu/getRtuRelayListAndRoadList`（支路、接触器、回路接线；表 `r_rturelay`、`r_road_switch`、`r_rturoad`）
2. 调用"提议操作"（`rtu.switch`），网关计算：涉及哪些支路、每条支路下挂哪些回路/灯杆、当前通断状态；若目标支路是 24 小时外接电支路，预览中明确标注"已排除，不会断电"。
3. 确认后调用 `POST /rtuCommand/rtuSwitch`：`operateType=on/off`，`operateParam=[{"rtuCode":…,"rturelayNumberList":[…]}]`，**固定带 `excludeExtPower=1`**，并带单位范围。

**界面交互**：确认卡（同场景 7）。断开支路通常标为**高风险**，注意事项会写明"该支路下所有回路将一起断电，影响约 N 根灯杆"。表格为 RTU 状态表（RTU编号/控制箱/在线状态/支路状态/A相电压/总电流/当前报警/末次上报时间）。

**可落地性**：EXT-IOT。演示环境完整可用；真实系统条件同场景 7。RTU 执行结果在 SmartWeb 里是异步推送的，AI 控制台以"已受理"回执记录，并建议稍后查看 RTU 状态核实支路是否真的合上/断开。

> [!IMPORTANT]
> 只能按"支路"开关，不能单独开关某条"回路"——这是硬件接线决定的，不是软件限制。

**本期**：✅ 实现（真实控制默认关闭）。

---

## 场景 9：数据健康体检（对齐 lightai 12 项规则）

**一线用户怎么说**
> "做一次设备数据健康体检。"
> "有没有关灯后还有电流、或者功率明显偏差的灯？"

**AI 怎么做**（体检口径对齐 `lightai` 的 12 个只读接口）

| 体检项 | lightai 接口 | 发现什么 |
|---|---|---|
| 灯杆台账完整性 | `/inspect/LampPostInfoCheck`（type 1–7） | 缺杆号、缺道路/路侧、装了控制器却无灯头、灯头重复 |
| 控制器沉默 | `/inspect/LampPostCoplogCheck` | 装了从未上报、30 天无上报 |
| 控制箱拓扑重复 | `/inspect/RtuInfoCheck` | RTU 编号、接触器号、支路号、回路号重复 |
| 电量异常 | `/inspect/RtuEnergyCheck` | 缺电量数据、日电量骤降 |
| 灯杆编号重复（普查表） | `/inspect/lampppostcode/repeatdata` | 普查数据重复编号 |
| 功率偏差 | `/lampPowerDeviation/getDeviationLamp` | 满亮时实际功率与额定功率偏差过大 |
| 电流异常 | `/ops/abnormal-device` | 实际电流显著低于理论值、零电流、零电压 |
| 关灯仍有电流 | `/ops/dimming-zero-current` | 调光 0 却有电流（继电器粘连等） |
| 时钟漂移 | `/ops/time-deviation` | 控制器时钟偏差过大，导致计划错时执行 |
| 漏电跳闸后仍漏电 | `/outageElectricLeakageRtu/getOutageElectricLeakageRtu` | 安全隐患 |
| 回路额定电流缺失 | `/roadRatingIspParam/getRoadRatingIspParamErrorRtu` | 过流/欠流报警失效 |
| 短路保护参数缺失 | `/roadShortCircuitOutageParam/getRoadShortCircuitOutageParamErrorRtu` | 短路保护失效 |

**界面交互**：体检汇总表（体检项/异常数量/严重程度/说明）+ 严重程度分布图；下一步选项如"列出功率偏差最大的灯杆"。

**可落地性**：PURE-DB，演示环境完整可用。

> [!NOTE]
> - `lightai` 有 3 处已知缺陷（台账检查 type 5 与 RTU 重复检查 type 1 的 SQL 错误、漏电接口不传时间时出错），实现需绕开或显式传参。
> - `lightai` 是独立服务（`/light-ai`），与 SmartWeb 主后端地址不同；本期配置只有 SmartWeb 的 `apiBase`。真实模式下各体检项的数据来源以最终实现为准，未接入的项会如实说明，不会编造结果。

**本期**：✅ 实现。

---

## 场景 10：今晚开关灯时间与节能方案查看

**一线用户怎么说**
> "今晚几点开灯、几点关灯？"
> "人民路现在用的是什么节能方案？"

**AI 怎么做**
- 今日开关灯时间：`/lProgramDetailResults/getBeginAndLastTimeByDate`、`/systemOverview/getLightOnOffTimeByDateNew`
- 各支路计划时间：`/rRturelay/getRtuRelayOnOffTime`、`/rOnoffRealTime/getDataByCondition`（表 `r_onoff_real_time`、`b_work_model` 全夜灯/半夜灯/景观灯）
- 日出日落：`/sunRiseAndSunSet/getSunRiseAndSunSetInfo`、`/bSunriseSet/getDataByCondition`
- 单灯节能方案：`/lOnoffPlan/getDataByCondition`（表 `l_onoff_plan`、`l_onoff_time`、`l_control_unit`）
- 方案时间轴预览：`/lProgramDetailResults/getTimeDataByStreetId`

**界面交互**：开关灯时间表（对象/今日开灯/今日关灯/控制方式/状态），控制方式如"经纬度控制（日落后 10 分钟）""时控""节能方案"；可附夜间时间轴说明。

**可落地性**：PURE-DB，演示与真实均可。**只查看**，不修改、不下发。

**本期**：✅ 实现（仅查看）。

---

## 暂不做 / 后续阶段

以下功能 SmartWeb 中确实存在或确实缺失，但本期**不做**，原因如下。

| 功能 | SmartWeb 现状（真实接口） | 不做的原因 | 可能的后续做法 |
|---|---|---|---|
| **节能方案/开关灯计划编译并下发到硬件** | `/lProgramDetailResults/generateOnOffProgram`（经消息队列批量下发）、`/rtuCommand/rtuOnoffPlan`、`/rShortPlan/planIssue` | 一次可覆盖成百上千台设备的计划；异步下发、超时跟踪复杂；SmartWeb 自身此处也无确认 | 先做"方案冲突检查＋时间轴预览"（`checkOnOffPlanConflict`、`checkSunRiseAndSetTime` 均为 PURE-DB），再单独设计多级确认的下发流程 |
| **设备注册 / 替换** | `/device/registerDevice` 等（THIoT 设备平台）、`/lAlonelampControl/lAlonelampControlReplace`、RTU 替换 8 个并发写参接口 | 涉及外部设备平台和出厂数据库；SmartWeb 的替换流程依赖 10 秒超时的脆弱逻辑 | 后续以"新旧硬件对比确认表"方式实现，先在演示环境验证 |
| **固件升级** | RTU 升级页面在 SmartWeb 中只是界面空壳 | 源系统本身没有可用的业务流程 | 待设备厂商提供升级接口后再评估 |
| **工单系统** | **SmartWeb 没有**：公众报障页是空模板；外部工单推送 `isSendWorkOrder` 默认关闭；仅有巡检工单查询 `/inspectionOrder/getDataByCondition` | 无法"对接"一个不存在的系统；需要新建并明确派单/销单流程和责任人 | 作为独立项目设计（可先用表单收集派单信息，再决定落地到哪个系统） |
| **设备参数读写** | `/rDeviceProperty/*`、`/rtuCommand/setRTUCommunicationParam` 等，结果靠 WebSocket 推送 | 风险高（写错参数可能导致设备失联），且异步 | 后续先做只读参数查看 |
| 实时巡测 | `/singlelamp/tourMeasuringByCondition`、`/rDeviceProperty/getRtuCoplogByCode` | 需 IoT 网关且结果异步推送，本期没有接入推送通道 | 后续阶段，用"发起巡测→稍后刷新"方式实现 |
| 漏电/水浸应急断电 | `*ElectricLeakageLightlog/lightOff`、`WaterOut*/controlOffLight` | 应急场景需要专门的安全流程 | 后续评估 |
| 资产台账增删改、批量导入 | `/lLamppost/insertLamppostAllInfo`、`/lLamppost/batchAddLampPost` 等 | 部分会联动外部设备平台/出厂库；本期聚焦日常运维 | 继续在 SmartWeb 中操作，后续可做"导入前数据校验" |
| 报表导出 Excel | 13 个可用导出接口，部分页面导出按钮失效 | 本期聚焦查询与操作 | 后续用文件附件方式提供下载 |
| 值班总结写入 | `/bOndutyRemark/insertData` | 非本期重点 | 后续可在处置报警后顺带生成 |
| 漏电/电流曲线分析 | `/rHisCoplogPhase/getLeakCurrentDataListByCondition` 等（PURE-DB） | 本期工具范围未包含 | 后续加入只读工具即可，难度低 |
