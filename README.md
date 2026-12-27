# Solidworks_ClashMate_MechDog 0.6.3

![version](https://img.shields.io/badge/version-0.6.3-blue) ![license](https://img.shields.io/badge/license-MIT-green) ![platform](https://img.shields.io/badge/platform-Windows%20x64-lightgrey) ![python](https://img.shields.io/badge/python-3.12%2B-blue) ![SOLIDWORKS](https://img.shields.io/badge/SOLIDWORKS-2026%20(34.0.0)-orange) ![MCP](https://img.shields.io/badge/MCP-stdio-purple)

当前正式版 **0.6.3**（2026-12-27，公开工具 30 个，公开源码 490 份，本机 SOLIDWORKS 2026 SP0 `revision 34.0.0` 实测，离线回归 **1,505 项单测** + **447 项策略**全通过）。本版紧急修复 `v0.6.2` 实测反向截断时因 `Exception.Data` 写入非可序列化匿名对象导致的 `CAD_OPERATION_FAILED: 传入的参数不可序列化` 回归缺陷，改为仅附着可序列化的 `(double[])times.Clone()`、对停帧观测全部浮点数做 `NaN`/`Infinity` 清洗，并在停帧分支中**先保存 `initial`/`incomplete_stop` 截图再做辅助诊断**（每步独立 `try/catch`，永不覆盖 `MOTION_RESULTS_INCOMPLETE`）。本机 `000015` 反向 `-0.3 mm` 已真实命中第 `22` 帧（23/31）并完整打通停帧观测（实测 `-0.22 mm`、Top 活动件、38 配合健康、6 对新增+1 对增大干涉）、3 张零重算 PNG（含蓝高亮 `incomplete_stop_zoom`）与 `frame=0`/`22` 离线 `saved_image_only=true` 回放。并完整继承 `v0.6.2` 跨机已通过的问题 A（低层工具同会话可用）与 D-3（首撞蓝高亮局部放大图）能力。[版本说明](发布说明_v0.6.3.md) · [客户端契约](CONTRACT.md) · [GitHub Release](https://github.com/wudahua/Solidworks_ClashMate_MechDog/releases/tag/v0.6.3) · [上一版 0.6.2](发布说明_v0.6.2.md)

> 让 AI 客户端通过 MCP，直接在本机 SOLIDWORKS 中完成**隔离副本装配体检、受控配合补齐、原生 Motion Analysis 运动求解与轨迹干涉核验**——零改动原装配文件，不靠脑补，所有运动与碰撞结论均来自原生 CAD 实算与逐帧复核。

**Solidworks_ClashMate_MechDog** 是由 **[机械狗社区](https://mechdog.cn/about.html)** 发起并开源的本地 MCP 服务（stdio）。它把 SOLIDWORKS 官方 COM API 与 Motion Analysis 求解器封装成 30 个标准 MCP 工具（参数与状态机契约详见 [CONTRACT.md](CONTRACT.md)），让 **WorkBuddy、Claude Desktop、Cursor** 等 AI 客户端可以直接听懂你的自然语言，在独立隔离副本中自动体检装配结构、识别可动支链、预演确认后执行有界运动试算与干涉检查，并输出安全行程与关键帧截图。

- **适合**：工业工装与机械装配体的只读结构体检（≤500 组件）、缺项配合的受控预演与补齐（≤128 组件）、柔性子装配有界运动试算与声明输出联动核验（≤256 组件）、沿轨迹离散关键帧干涉检测与首撞前安全行程定位。
- **不适合**：没有本机 SOLIDWORKS 与 Motion Analysis 许可的「纯云端仿真」、未经确认的任意复杂整机全自动猜意图补配合、接触力学/受力精度认证或连续扫掠碰撞认证。

---

## 核心亮点

- **原生 Motion Analysis 实算与首撞二分定位**：直接驱动本机 SOLIDWORKS Motion Analysis 计算逐帧真实刚体姿态，在离散关键帧调用原生 `IInterferenceDetectionMgr`，以第 0 帧为基线自动剥离静态紧固件基线干涉，仅报新增或增大 `> 0.01 mm³` 的运动碰撞，并对首个碰撞区间自动执行最多 8 步原生二分，锁定精确 `first_clash_frame` 与 `safe_travel_before_first_clash`。
- **零重算高清 PNG 截图与输出联动认证**：复用同一次回放位姿核验窗口以 `1200×900` 零重算截取初始帧、首撞帧与末帧 PNG；支持通过 `output_component_hints` 逐帧核验声明输出件的真实刚体联动（驱动移动不等于输出联动，未动即诚实判失败）。
- **严格隔离副本与逐字节资产保护**：导入时在独立目录创建副本并重定向全部外部引用，全程不打开、不写回原始装配目录，结束前后核对原始 CAD 文件 SHA-256 逐字节零改动；有界柔性试算仅写根装配临时算例，逐字节校验全部子装配与零件文件未变；收尾默认恢复导入检查点并核验专用 CAD 正常退出。
- **纯 AI 对话 30 工具闭环与断线续接**：日常仅通过 AI 对话与 30 个 MCP 工具交互，无需额外网页或手填底层实体 ID；由 Windows 当前登录用户的按需宿主持有任务会话，客户端重启或重连后可安全找回进度、收集诊断包或恢复检查点，绝不强杀未知原生进程。

---

## 能力一览

| 场景类别 | 支持能力与代表工具 |
| --- | --- |
| **装配结构体检与只读盘点** | 最多 500 组件只读体检、原生配合健康、多配置实例对照、柔性支链候选优先排序、压缩组件显式只读纳管、零件材质与质量属性：`prepare_mechanism_task(task_kind="assembly_constraints")`、`get_mechanism_task`、`inspect_model` |
| **受控配合补齐与改造** | ≤128 节点隔离副本预演与确认后写入、基础配合（同心/重合/距离/平行/垂直）与圆柱副、整机自动分批、既有配合压缩/解压缩与镜向独立化：`plan_mechanism_task`、`execute_mechanism_task`、`list_mate_references`、`preview_mate`、`apply_mate` |
| **柔性子装配有界试算** | ≤256 节点零子文件写入试算，覆盖同轴/平面棱柱/`Width` 宽度导轨（有限位与无限位）、四杆/根面限位/连续旋转/轴承链/基准面定位旋转关节，以及同柔性父装并联耦合共享件：`prepare_mechanism_task(task_kind="motion")`、`plan_mechanism_task`、`execute_mechanism_task` |
| **输出认证、干涉二分与截图** | 声明输出联动认证（`output_component_hints`）、基线剥离离散关键帧干涉、最多 8 步原生首撞二分安全行程定位、零重算 `1200×900` PNG 关键帧截图：`plan_mechanism_task`、`execute_mechanism_task`、`verify_motion_preservation` |
| **专用机构与工作行程验证** | 两轴平行外齿轮传动补齐与验证、四指机械爪开口闭环、曲柄滑块/圆边同轴与保存成果的分段工作行程复验：`prepare_mechanism_task(task_kind="gear_transmission")`、`plan_mechanism_task` |
| **托管恢复与诊断证据** | 独立检查点创建/恢复、非零算例归零、一键打包会话诊断 ZIP、默认恢复导入状态与洁净退场核验：`get_mechanism_task(collect_evidence=true)`、`finish_mechanism_task`、`get_recovery_state`、`restore_model_checkpoint` |

> 完整 30 个工具清单、参数约束、状态机与错误码分类以 [客户端契约（CONTRACT.md）](CONTRACT.md) 与运行时 `get_environment` 为准。
>
> **工具分层与安全边界**：日常推荐仅使用 **6 个受管工具**（`prepare_mechanism_task`、`get_mechanism_task`、`plan_mechanism_task`、`execute_mechanism_task`、`finish_mechanism_task`、`finish_motion_session`），由服务自动隔离副本、绑定实例与收尾；`finish_mechanism_task` **仅关闭本任务自有的隔离 SolidWorks 实例，始终保留用户桌面原有 SolidWorks 窗口**。其余 **24 个低层工具**（如 `list_models`、`list_drive_candidates`、`import_assembly` 等）需先在客户端 `mcp.json` 配置 `SW_MCP_PROCESS_ID=auto`（或在首次连接前调用 `get_environment(solidworks_pid="auto")`）以绑定可用的本机 SolidWorks 实例；若变更了客户端环境变量，需待旧宿主空闲退出后重连生效。

---

## 3 步快速上手

### 1. 环境准备

| 项目 | 要求 |
| --- | --- |
| 操作系统 | Windows x64（当前登录桌面会话） |
| Python | 3.12+ x64 |
| CAD 与插件 | SOLIDWORKS 2026 SP0（`revision 34.0.0`，已启用 **SOLIDWORKS Motion** 插件并包含 `api/redist` Interop DLL） |
| C# 编译器 | Windows 自带 .NET Framework 4.x `csc.exe`（自动探测，用于本机编译 C# 原生执行器） |
| 许可 | 本机可用的 SOLIDWORKS 及 SOLIDWORKS Motion 许可 |

> SOLIDWORKS 软件、Interop API 与许可需自行取得；MIT 许可证仅覆盖本项目原创代码与文档。

### 2. 一键安装或安全升级

1. **首次安装**：从 [GitHub Releases](https://github.com/wudahua/Solidworks_ClashMate_MechDog/releases) 下载最新源码包（如 `Solidworks_ClashMate_MechDog_v0.6.3_source.zip`），解压到较短的可写目录（例如 `C:\MCP\ClashMateMechDog`），在解压目录运行：

   ```powershell
   .\初始化环境.ps1
   ```

   安装脚本会自动核验 Python 与 SOLIDWORKS 安装前提、创建独立 `.venv/` 并按锁定依赖安装环境，不触碰你的图纸文件。

2. **跨版本安全升级**：下载新版源码 ZIP 后，使用新版包内的 `upgrade.ps1` 先做只读预演，确认无残留冲突后再正式升级：

   ```powershell
   .\upgrade.ps1 -SourcePackage 'C:\Downloads\Solidworks_ClashMate_MechDog_v0.6.3_source.zip' -TargetDir 'C:\MCP\ClashMateMechDog' -DryRun
   ```

   若旧目录存在历史残留本地补丁，预演会先列出完整清单与校验摘要，确认后再携带 `-QuarantineDigest` 自动隔离备份并完成全量源码校验升级。

### 3. 接入 AI 客户端并开始对话

参考仓库根目录的 [mcp-config.example.json](mcp-config.example.json)，将配置填入你的 AI 客户端（WorkBuddy / Claude Desktop / Cursor 等，路径按实际安装目录修改）：

```json
{
  "mcpServers": {
    "solidworks-clashmate-mechdog": {
      "command": "C:\\MCP\\ClashMateMechDog\\.venv\\Scripts\\python.exe",
      "args": ["C:\\MCP\\ClashMateMechDog\\motion_server.py"],
      "env": {"SW_MCP_PROCESS_ID": "auto"}
    }
  }
}
```

连接成功后，直接用自然语言对 AI 说：

> **示例提示词**：「帮我体检一下这个装配体 `D:\CAD\fixture\_0002_Assy.SLDASM`，看看有哪些可动支链；然后按推荐做一次小步运动试算，检查有没有碰撞干涉，把安全行程和关键帧截图发给我看，结束后恢复收尾。」

<details>
<summary>查看 AI 实际执行的标准 5 步 MCP 闭环（点击展开）</summary>

1. 调用 `get_mechanism_task` 检查是否有未收尾的既有任务；无活跃任务时调用 `prepare_mechanism_task(assembly_path=..., task_kind="assembly_constraints")` 在隔离副本完成只读体检，读取 `assembly_brief.planning_guidance` 与 `flexible_review`。
2. 发起 `prepare_mechanism_task(assembly_path=..., task_kind="motion", motion="linear"|"rotary", ...)` 获取原生驱动候选面与轴线证据（支持可选 `output_component_hints` 声明输出件）。
3. 调用 `plan_mechanism_task(task_id=..., candidate_id=..., initial_state="saved")` 生成待确认方案与一次性 `plan_token`，向用户清楚说明拟驱动组件、方向、步幅与不改动原文件的范围。
4. 用户明确确认后，调用 `execute_mechanism_task(task_id=..., plan_token=..., confirmed=true, scope_confirmed=true)` 执行一次原生 Motion Analysis 求解、基线剥离离散关键帧干涉、8 步首撞二分与零重算 PNG 截图（长任务期间只用 `get_mechanism_task(task_id=..., progress_only=true)` 查询进度，绝不重复提交写入）。
5. 汇报实测行程、输出联动结论、首撞帧/安全行程与关键帧截图路径，最后调用 `finish_mechanism_task` 恢复导入检查点并核验专用 SOLIDWORKS 正常退出（如需保留已验证副本可显式传 `keep_result=true`，原装配始终零改动）。

</details>

---

## 关于我们 · 机械狗社区

本项目由 **[机械狗社区](https://mechdog.cn/about.html)** 发起人 **David（[@wudahua](https://github.com/wudahua)）** 发起维护。

**机械狗社区** 是一个专注于机械领域的互联网社群，通过分享「AI + 机械」工具与实践、设计图纸、技术文档、机械视频、招聘信息与采购/设计需求，已汇聚 **40 万+** 机械行业从业者。

### 社区平台矩阵（扫码入口见 [mechdog.cn/about.html](https://mechdog.cn/about.html)）

| 平台 | 名称 | 主要内容 |
| --- | --- | --- |
| **官网** | [机械狗社区（mechdog.cn）](https://mechdog.cn/) | 社区导航、AI+机械专题与官方扫码入口 |
| **微信公众号** | `机械图纸狗` / `机械视频狗` | 每日免费分享机械设计图纸、精选机械视频 |
| **微信小程序** | `极客共享` | 机械图纸搜索下载、视频学习、机械知识库 |
| **视频号 / 抖音 / B 站** | `机械狗社区` | 机械设计图纸与 AI+CAD 实战演示视频 |
| **微信交流群** | 社区微信群 | 每日图纸/视频分享与 AI 建模交流答疑 |
| **知识星球** | `机械狗 VIP 社区` | 机械加工、设备采购、委托设计等需求对接与深度资源 |

### 机械狗社区「AI + 机械」开源矩阵

| 方向 | 项目仓库 | 简介 |
| --- | --- | --- |
| **Creo 建模** | [MCP_CREO_MechDog](https://github.com/wudahua/MCP_CREO_MechDog) | 一句话生成可编辑原生特征树（草图/实体/钣金/装配/工程图/曲面），官方 Toolkit 驱动 |
| **SOLIDWORKS 建模** | [MCP_Solidworks_Mechdog](https://github.com/wudahua/MCP_Solidworks_Mechdog) | 逆向重建与三维建模：特征级 IR、确定性编译、装配与回环验证 |
| **SOLIDWORKS 仿真** | [Solidworks_ClashMate_MechDog](https://github.com/wudahua/Solidworks_ClashMate_MechDog)（本项目） | 本机自动运行 Motion Analysis 运动仿真、姿态核验与轨迹干涉检查 |
| **SOLIDWORKS 工程图** | [Solidworks_AssetMate_MechDog](https://github.com/wudahua/Solidworks_AssetMate_MechDog) | 一条命令出工程图，覆盖出图、标注、自检与原生 BOM 明细表 |
| **CATIA V5 建模** | [MCP_CATIA_MechDog](https://github.com/wudahua/MCP_CATIA_MechDog) | 一句话生成可编辑原生特征树，COM Automation 驱动 |

---

## 文档导航

| 我想… | 查看文档 |
| --- | --- |
| 查看 `v0.6.3` 最新变更与实测范围 | [发布说明_v0.6.3.md](发布说明_v0.6.3.md) |
| 查阅 30 个工具契约、错误分类与状态机 | [CONTRACT.md](CONTRACT.md) |
| 复制 MCP 客户端配置模板 | [mcp-config.example.json](mcp-config.example.json) |
| 查看首次安装与跨版本安全升级脚本 | [初始化环境.ps1](初始化环境.ps1)、[install.ps1](install.ps1)、[upgrade.ps1](upgrade.ps1) |
| 查看全部历史版本发布说明与源码包 | [GitHub Releases](https://github.com/wudahua/Solidworks_ClashMate_MechDog/releases) |

---

## 已知边界

- **CAD 版本校准**：原生马达方向回读与 Motion Analysis 适配当前在 **SOLIDWORKS 2026 SP0（`revision 34.0.0`）** 上校准并实机验证；其他版本未经同等实机验收。
- **节点预算与只读边界**：只读结构体检上限 **500** 组件；零子文件写入的有界柔性试算上限 **256** 组件（限位直线 `≤ 5 mm`、无限位滑轨/气弹簧 `≤ 3 mm`、旋转 `≤ 6°`，时长 `≤ 1 s`）；配合写入与局部补齐上限 **128** 组件。含压缩组件的装配体目前仅放通只读结构体检（显式列出 `omitted_suppressed_instances` 并保持只读阻断），不执行写入或柔性试算。
- **物理与验证口径**：离散关键帧干涉与 8 步首撞二分仅覆盖求解离散帧网格，**不构成**连续扫掠碰撞、设计全行程、全局自由度或接触/受力精度认证（`whole_travel_certified=false`、`global_DOF_certified=false`、`contact_or_force_validated=false`）。运动曲线来自求解器采样姿态与数值导数。
- **验收区分**：`v0.6.3` 已在本机 Windows / SOLIDWORKS 2026 完成全量离线回归及 `000015` 反向 `-0.3 mm` 截断全链路真机实测（真实命中第 `22` 帧，`MOTION_RESULTS_INCOMPLETE`、停帧观测、3 张含 `incomplete_stop_zoom` 蓝高亮 PNG、`frame=0`/`22` 离线回放、`51/51` 源文件零改动）；问题 A 与正向 D-3 已在 `v0.6.2` 跨机 WorkBuddy 实测通过；`v0.6.3` 尚未完成最终 WorkBuddy 确认复验；不承诺任意未知复杂装配体全自动理解设计意图。

---

## 参与开发与许可证

- **离线自检入口**（无需启动 SOLIDWORKS）：

  ```powershell
  .\.venv\Scripts\python.exe scripts\verify_release.py
  .\.venv\Scripts\python.exe tests\run_offline_policies.py
  .\.venv\Scripts\python.exe -m unittest discover -s tests
  ```

- **问题反馈**：欢迎在 [GitHub Issues](https://github.com/wudahua/Solidworks_ClashMate_MechDog/issues) 提交使用反馈、环境适配诊断或功能建议（可用 `get_mechanism_task(collect_evidence=true)` 自动整理脱敏诊断包，分享前请核对路径信息）。
- **许可证**：[MIT](LICENSE)。SOLIDWORKS 软件、Motion 插件、Interop API 与许可不包含在本项目中。
