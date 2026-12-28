# 统一实例路径多配置与柔性支链受限试算

保持 30 个正式 MCP 工具，不新增平行 `*_review` 字段或单模型特例参数：

- **多配置子装配只读边界**：`assembly_brief.configuration_inventory` 同时报告非活动配置实例（`nonactive_occurrences`）与活动配置匹配实例（`matched_active_occurrences`）；`flexible_review.branches[]` 按实例路径逐项记录 `active_configuration`、`mate_inventory_scope`（`active_document_observed` / `non_active_configuration_unobserved`）、`read_only_reasons` 与 `trial_drive_scope`（`scoped_flexible_rotary_trial_candidate` / `read_only_review_required`）。非活动配置不切换配置、不复用活动配置内部配合数，且一律保持只读。
- **基准轴四杆与多柔性支链受限试算（旋转与直线）**：柔性支链的铰轴与导向同时识别健康未锁转同心配合（`concentric`）与健康双基准轴重合配合（`datum_axis_coincident`）。当多柔性总装全部子装配配置匹配、全部柔性分支健康时，在顶层根装配通过现有 `motion` 任务支持四类有界受限试算，且均保持只写根装配、子文件逐字节不变：（1）两子零件直接角度限位或对向四杆（`bound_angle_limits`，≤ 6°、1 s）；（2）指向子装配根基准面的角度限位（`root_plane_angle_limits`，`assembly_root_indices` 关联至局部固定基准铰点，≤ 6°、1 s）；（3）无角度/距离限位的单一固定机座连续旋转执行器（`continuous_rotary_pivots`，如步进电机与滚珠丝杠，≤ 6°、1 s）；（4）同轴导向配对健康距离限位的柔性直线执行器（`bound_distance_limits` -> `scoped_flexible_branch_linear_trial`，如气缸与弹簧柱塞，≤ 5 mm、1 s）。当柔性父装配在根层固定时，其直接子件的可动性以所属子装配文档内的 `parent_document_fixed_component` 为准，不因父装配根固定而被误判为固定件。
- **只写根装配与全量核验边界**：含柔性层装配的检查点与求解快照仅保存根装配体，驱动前后逐字节校验全部子装配与共享零件文件不变；逐帧核验总装接地机架（含根固定柔性子装配内的局部固定基准件）及同文档未驱动共享副本的世界位姿静止（`<= 0.01 mm / 0.01°`），并按 SolidWorks 行向量变换约定（`R_local = R_world * R_parent^T`）在目标柔性子装配局部坐标系下核验其局部固定基准静止（`<= 0.01 mm / 0.01°`）；上层浮动柔性载体与相邻耦合柔性支链的位移如实报告，但不认证未声明输出、全行程或全局自由度（`output_certified=false`、`whole_travel_certified=false`、`global_DOF_certified=false`）。
- **最小变更排序与集中一次澄清**：`assembly_brief.planning_guidance` 按“零写入试算 → 单配合最小补齐 → 多配合补齐 → 整机补齐 / 只读阻断”排序当前适用路线（`minimal_change_order`），并将全部技术阻断与机械歧义按主题去重聚合在 `clarifications` 中供 AI 单轮集中澄清，始终保持 `write_authorized=false`。公开 MCP 工具冻结为 30 项，不再新增平行 `*_review` 顶层字段或单模型特例参数。

# 限位端点单向有界试验

独立连接试验中，当装配体初态恰好位于健康、未压缩且已入签名的原生角度限位（`limit_angle`）或距离限位（`limit_distance`，跨度非零）上下限时，推入限位一侧触发 `swAddMateError_OverDefinedAssembly` 不再一律判为补齐失败，前提是同时满足以下全部证据：

1. 同关节离开限位方向的相反允许试验已通过全部位姿、旧约束与固定状态核对；
2. 该通过试验的 `before → after` 实测位姿证明至少一项处于端点的原生限位配合自身的两个组件确实发生了耦合运动（角度限位相对转角大于 `1e-5 rad`，距离限位相对位移大于 `1e-7 m`）；
3. 被拦截试验的原生落盘工件（`probe_id`、`model_id`、`component_id`、请求目标哈希）一致，且 `restoration_status="restored"` 与全部组件位姿已核对复原；
4. 全部禁止方向试验继续逐项执行并通过。

满足上述条件时，该试验记录 `boundary_limit_stop_observed=true`、`bidirectional_allowed_travel_verified=false`、`travel_verification_mode="one_sided_at_native_limit_stop"` 及 `blocking_limit_mates`，总结论同步记录 `boundary_limit_stop_observed=true` 与 `bidirectional_allowed_travel_verified=false`，不得声称双向可动、全局自由度或全行程通过。无关未动限位、内部位置限位、双侧均被拦截或恢复状态未知时仍按原规则阻断。

# 隔离副本重开

保名导入且有副本准备记录（`gear-copy-preparation.json`）的受管装配在冷重开与运动快照恢复（`OwnedMotionSnapshot.Restore`）时，均使用与导入一致的标准件本地搜索策略（`OwnedAssemblyOpen.UsesLocalReferences` + `WithLocalReferences`），打开后核对文档及引用归属。普通 `motion` 任务在不外部化虚拟组件时亦采用保名导入（`_import_gear_assembly`），避免标准件在导入或恢复时被本地 Toolbox 库静默替换。搜索选项切换或恢复核验失败时返回 `MODEL_PREFLIGHT_FAILED`。检查点实例清单不符时仍返回 `CHECKPOINT_COMPONENT_SET_MISMATCH`，原生诊断包含 `expected_count`、`observed_count`、`missing_count`、`unexpected_count`、`missing_instances`、`unexpected_instances`、`details_truncated`。各清单至多列 12 项，不允许自动重试写入。

若保名导入中断，原生已保留副本编号但会话尚无模型，只有在专用进程退出、原执行器空闲、未完成的副本登记、调用及失败响应与来源证据一致时才允许确认失败收尾。`retirement_proof.failed_import_model_id` 仅标记失败副本，不登记为有效模型，不清除原失败日志。

内部组件所属装配的活动配置与引用配置不匹配时，保留 `CONNECTION_SCOPE_UNSUPPORTED`，原生诊断 `reason=parent_configuration_mismatch` 报告实例路径、引用配置、活动配置、同文档实例总数及前 12 项，不切换配置，不推定内部固定。

# 双铰点联合预演

`assembly_brief.concentric_repair.scope=two_distinct_linkage_pivots` 表示两对已保留轴向定位、具有不同平行轴线的候选转动副。每个动作单独给出零件对、材料半径、保留特征号和几何覆盖状态。仅适用于顶层、无非线性限位且两处都能经另一条路径闭合的机构。未纳入线性计算的特征见 `omitted_feature_ids`。

联合规划必须保留旧关节自由度，每处仅增加一项同心。若不能验证匹配与保留条件，禁止将失败的双目标拆成两个默认写入。仅在有 `plan_arguments` 时可在核实机械用途后联合预演。方案需按原契约确认。此建议不证明缺项，也不证明全程运动。

# 刚性滑座的滚轮导向和柔性文档观察

`assembly_brief.roller_guide_review` 仅在两组分站滚轮与正交导向面相切、移动刚性组和固定支承唯一、存在相符的单一距离限位及两侧内部基准零件时提供方向线索。直线任务未给出两侧名称时可使用该组合，有明确指定时仍以用户为准。运动建议范围 `roller_guide_trial_only` 不证明正负方向、余量、接触、自由度或无干涉。选中平面的朝向仍以原生面为准。嵌套零件使用 `list_drive_candidates` 注册平面，归零后重读同一参考。新增原生直线验证范围限定为顶层刚性子装配的直接零件，须绑定同一已登记的算例、驱动零件、原生面和参考实例，且不得作为配合方案验证的替代路径。配合写入范围不变。

`flexible_review.branches[].definition_limits` 是当前子文档配置的只读尺寸，距离以米、角度以弧度计，最多展示前四条。根基准由原生 IsRoot 确认，`assembly_root_indices` 为从零开始的端点序号，不能当成固定零件。未锁转配合摘要中的 `coaxial_surfaces_observed` 仅描述两圆柱面轴线是否已在该实例观测为重合。均不授权写入或宣告可运动。

# 双侧实例与限位支链回装

两套柔性夹具各两层，逐层共享相同文档和配置时，限位可位于手柄与机架之间。仅在存在两条经可转同心副到达机架的路径、驱动与相邻杆件有唯一同心轴且原生检查通过时，允许在根装配进行不超过 7°、1 秒的相对旋转试算。执行时核对所有非选中支链、柔性分支基座和机架的采样位姿，限差 0.01 mm 和 0.01°。导入后的子文件在驱动前后必须逐字节相同。该核对不授权修改共享配合，也不证明未声明的输出。

在 `assembly_constraints` 下按 `limited_leaf_review.arguments` 选择非共享限位层，复核 `limit_pivot_review.connection_intent` 后单独提交。仅接受这一项建议，保留当前姿态、限位和固定状态。补齐验证通过后可单独提交 `reassembled_motion`。传入 `relative_degrees`（有符号，绝对值 0.01 至 6）、`output_component`、`output_axis`（x、y、z）、`minimum_signed_mm`（有符号，绝对值 0.001 至 50）和 `stationary_component`。两个实例路径都从原总装体检取得。核对父级重建和原始位姿后，在同一任务重新读取轴线，按唯一建议重新规划并确认。旧令牌不可执行，总装复验采用 1 秒 30 fps，恢复仍绑定最初的总装检查点。

内部写入仍要求目标文档的完整配合签名。受限柔性层的外层保护策略 `byte_frozen_documents_and_live_feature_owners` 比对未编辑文档文件哈希及在场特征、参数、引用归属、可读状态、配置、健康和位姿。根装配自身的不可读面只允许出现在不涉及目标支链的健康双实体同心或重合配合中。保护策略不授予外层配合编辑权限。若外层复核失败且退出条件满足，`task_outcome=failed_outer_verification`、`finish.restoration.restoration_status=unverified`，正常退出不表示试验或恢复验证通过。

# 角度限位与柔性层级

体检中的 `angle_limit_review` 记录角度限位证据。当前处于近共线位置时，补齐后的瞬时约束秩仍需报告。`limit_pivot_review.connection_intent` 仅供复核，不授权写入。只有匹配单个同心缺项且原生限位证据充分的临界四杆，才用双向相对马达试算替代叠加角度约束。分别检查铰点闭合、机架、联动和恢复。

柔性层级报告按组件实例区分文档与位置。共享文档不能据单侧记录推断另一侧运动。层级检查不授权写入内部配合。根文档中的受限旋转试算要求驱动、参考同属一条无共享的柔性路径，当前配置匹配，两个活动零件之间存在可转同心和角度限位。上限 6°、1 秒。驱动验证不自动代表用户指定输出或全程通过。

回放包中 `02_播放成果` 仅接受平铺的已校验 CAD 文件。有多个装配时，清单必须绑定根目录 `主装配.txt`，其内容为精确匹配的单个 SLDASM 文件名（UTF-8，可带 BOM 和行尾）。启动前校验所有列项。打开后核对实际加载路径、装配引用与输入清单。

# 专用实例启动与日志提示

正式任务、交付包回放及专项运动在导入前核对新建进程的身份、空文档清单及原生启动完成状态。只有专用空实例的 PID、进程创建时间、简体中文提示全文、窗口和控件结构均匹配，且没有正在执行的命令时，才尝试一次确认无法创建日志的通知。不会操作其他提示或已有实例。自动恢复不可用仅指这次专用实例，保留独立副本、检查点和源文件校验。没有提示不代表自动恢复已验证。

任务启动回执 `cad_startup` 包含 `startup_completed`、`document_count`、`pid`、`wait_ms` 与 `journal_notice_ack_attempted`。若有 `warning`，AI 应向用户说明。等待时间只覆盖原生启动状态复核。发送通知确认不证明启动完成，进程退出另看 `finish.native_exit`。如果 `COM_STARTUP_NOT_READY` 附带已返回的空文档检查且允许收尾，按 `next_action` 结束原任务，退出前再次核对文档。调用未返回或身份不明时保留现场，不自动重试。

# 闭环圆边配合复核

若摘要提供 `preview`，可单独用 `candidate_id="loop-hinge-probe"` 预演首组最多四项告警重合。仅适用于完整调查的单配置平坦副本，排除镜向、虚拟件及激活算例。存在阵列成员时只接受种子与全部成员均可核对的局部线性阵列，候选不使用种子或成员。每次恢复与保存重开均需核对阵列归属。第一次确认只允许每次临时压缩一项、重建、记录并还原。每次恢复须核对原配合参数、齿轮比、压缩状态、组件约束状态、位姿、引用和历史时钟。任一次失败即停止。若只有一项能清除全部配合告警和无效组件，任务生成新令牌并再次等待确认，旧令牌失效。无唯一候选时按指引收尾。

第二次确认后只在该副本压缩所列原重合，保留同一对圆边并建立未锁转同心。核对重建、保存和重开后，`scope=loop_joint_structure_only` 表示结构通过。需保留结果时用 `finish_mechanism_task(keep_result=true)`，随后另开运动任务核实铰接与输出。未确认可默认恢复收尾。此操作不修复缺失的外部建模引用。

播放包允许直接装配零件依赖其他包内零件。额外零件须已加载且可从直接零件沿文档依赖逐级追溯，清单外路径、孤立文件、无法追溯的引用会阻断播放。

对根装配执行 `assembly_constraints` 的完整原生调查后，使用 `get_mechanism_task(summary_only=true)` 读取 `assembly_brief.loop_hinge_review`。若有候选，按返回的 `query.arguments` 分页取 `loop_hinges`。这些页面只读冻结证据。仅对活动且告警的整圆边重合、两端非固定且有其他平行轴圆边定位路径的受支持情形提出假设。按原生特征 ID 查看路径，`first_probe_group` 可以并列。告警清零也可能源于断链。候选不能授权压缩或替换配合，改造须独立确认。

单驱动 `motion` 的完整检查若识别到同一对圆边上已压缩的重合与启用的未锁转同心，求解后另报 `verification.hinge_observation`。按原生帧逐帧测量相对运动。轴向间隙或径向偏差超过 0.01 mm、轴向夹角超过 0.01° 记为 `drift`，同时记录首个超限帧。没有超限但相对转角未达到 0.01° 记为 `rotation_not_observed`。满足这组采样判据才记为 `within_tolerance`。轨迹、时间网格或身份核验失败记为 `inconclusive`。未发现可比关节时可以没有此字段。摘要优先展示超限项，最多两项，完整记录见任务详情。这组观测独立于驱动通过结论，不证明原设计意图、全局自由度或连续行程无干涉。

# 双转轴同步往复

AI 先通过 `assembly_constraints` 核对机构布局、已有同心配合、固定机体和刚性随动件。两个独立驱动共用一条角位移指令，不能据此认定单台电机能带动两侧。旧角度配合若锁死输出，需要单独预演和确认压缩，保存重开后重新体检。仅对单独压缩操作，在模型标签下允许保留未激活的非零动画时钟，原有时钟和配合参数在重建、保存和重开后必须一致。

使用 `plan_mechanism_task` 的 `drive_recipe_path` 单独传入 AI 生成的本地 JSON 绝对路径。下列实例名仅示意，须与当前体检逐一匹配。

```json
{
  "schema": "clashmate-paired-rotary-v1",
  "ground": "固定座-1",
  "swing_deg": 30,
  "branches": [
    {"moving": "摇臂-1", "reference": "舵机-1", "outputs": ["左翼-1"]},
    {"moving": "摇臂-2", "reference": "舵机-2", "outputs": ["右翼-1"]}
  ]
}
```

仅支持单配置、顶层已解析的外部零件，两个独立舵机壳体和固定座须保持静止。每侧摇臂与壳体之间需要唯一可读、未锁旋转的同心轴。首侧按材料面轴向取正，第二侧按两轴点积校正后反向。角行程绝对值为 1° 至 45°，两轴单位向量点积绝对值须大于 0.7。每侧声明 1 至 6 个刚性随动件，所有实例互异。预演后确认方向和范围，执行一次 2 秒余弦往复，15 fps，共 31 个原生帧。

每帧检查驱动件及随动件角度和空间位姿、固定座及壳体漂移。角度容差 0.1°，位置容差 0.05 mm。对单次相交体积大于 0.001 mm³ 的结果按组件对合计，相对初态增加超过 0.01 mm³ 即拒绝验收。仅核验采样点，不证明连续无干涉或设计极限。通过后可用 `keep_result=true` 保留副本。旧 `clashmate-rotary-replay-v1` 仍只做临时复算。

如用户明确要求保留带警告的运动展示副本，可以单独在同步清单加入 `kinematic_only_peak_limits_mm3`。该字典用初始干涉表中的精确组件对名称作键，指定各对的相交体积峰值上限（mm³）。必须先披露初始重叠、实测峰值和允许的范围。未列出的超差、超过上限或任意运动核对失败均不可保留。仅展示时 `scope=paired_rotary_kinematics_only`，仍应单独报告 `sampled_interference_passed` 和每对峰值，不能将运动通过解释为消除干涉。

# 装配体检、旧配合复核与材质

- `inspect_model` 默认读取紧凑体检，返回冻结几何和组件、配合、镜向依赖、冗余候选的分页入口。显式 `full` 保留原有详细结构。`summary_only=true` 和 `progress_only=true` 适用于各类受管任务。
- `plan_mechanism_task(task_id=..., mate_changes=[...])` 可独立预演最多 16 项基础配合状态变更。每项携带 `native_feature_id`，以及单个布尔动作 `suppressed` 或 `lock_rotation`。已有同心配合的锁旋转需有原生锁态读回，只支持独立改造。保存重开时核对原生参考、配合清单、位姿与锁态，并返回发生的特征 ID 替换。运动效果需另行验证。与显式连接目标合用的压缩调整仍按原有作用范围执行。
- `plan_mechanism_task(task_id=..., independentize_mirrors=true)` 单独预演完整镜向链独立化。AI 先复核镜向特征与受影响实例，取得确认再执行。当前限定单一装配配置、顶层已解析外部零件和完整镜向依赖。镜向派生件仍可随完整源件链声明为刚性组成员，由原生运动验证关系。
- `plan_mechanism_task(task_id=..., component_setup={...})` 在根装配体检中单独预演一个浮动顶层零件接地和最多 16 个顶层刚性子装配切换为柔性。用 `ground_component_id` 和 `flexible_subassembly_ids` 指定其中一项或两项，AI 从组件体检取得实例标识。当前限单一顶层配置、最多 128 个已解析外部组件，不操作阵列或封套目标。明确确认后写入隔离副本，重建和保存重开时核对配合、姿态及组件属性，并核验引用文件字节；原生异常状态未知时保留检查点。此回执认证组件设置，通用补配合及运动求解仍各自验证。
- `plan_mechanism_task(task_id=..., drive_recipe_path=...)` 在 `assembly_constraints` 根装配体检中单独预演多马达复算。清单绑定全部输入文件 SHA-256、初始位姿、接地件、柔性实例、已校验驱动圆柱面与原始轨迹。当前范围为 2 至 18 台位移旋转马达、2 秒、15 fps、31 个采样点。执行时需要有效 `plan_token`、`confirmed=true` 和 `scope_confirmed=true`。MCP 在隔离副本中重建临时算例并求解，逐帧核对各关节角和输出轨迹，输出带 SHA-256 的 CSV。用默认 `finish_mechanism_task` 恢复导入检查点并结束。原生算例保存后直接重开复算及碰撞认证仍需独立验收。
- 两类改造只操作装配体检任务的根层副本，要求历史算例处于零时刻。确认后核对配合、姿态、固定状态、零件引用及保存重开。默认收尾恢复导入检查点。确认保留后，AI 使用成果路径继续体检、补配合和运动验证。改造通过表示装配状态通过核对，运动仍需独立验收。
- `inspect_model(detail_level="materials")` 返回零件引用配置及材质库名。`inspect_model(detail_level="material_names", material_database=...)` 同步查询一个已登记材质库，可按 `material_query` 筛选并原样传回 `next_cursor`。后续页沿用同一副本、库和筛选词，库文件变化后从首页重查。材质名错误时，任务摘要最多给出五个名称候选。只有精确且唯一的材质名可用于 `plan_mechanism_task(material_assignments=...)`，须明确确认后写入并读回。`mass_properties` 返回原生质量、体积、质心和主惯量。`native_material_review_required` 指示核对材质盘点、读回和恢复证据。
- `RESULTS_STALE` 与时间轴不完整分别报告。出现 `RESULTS_STALE` 时，完整错误与任务摘要和进度均可读取 `solver_context`，核对已观察的配合路径、镜向依赖、局部秩结果和候选冗余。它记录约束线索，求解器根因仍未确定。`axial_mate_variations` 可分页核对轴向定位差异。若任务处于 `closed_with_cleanup_warning`，进度查询返回清理状态和本次原生进程退出记录。
- 受管恒速运动遇到 `MOTION_RESULTS_INCOMPLETE` 时，`incomplete_travel` 返回请求时长、最后原生帧时间、帧数及指令总行程。时间轴明确为请求网格的有效前缀时，附恒速推算行程，实体实测位移仍缺失。配合路径和局部秩用于复核。若可做方向对照，先恢复并正常结束原任务，再另行确认同初态、同轴线、同参考、同预算的反向任务。反向结果只作为对照，原方向失败继续保留。相同停时只能触发进一步核查。已确认设备目标为闭合再张开时，可用现有 `target_openings_mm` 规划往复。
- 局部配合试验的结果按声明范围展示。局部任务的整机结论为 `not_verified`，完整任务记录保存已执行的试验。若有有界装配试验失败，摘要显示对应连接、试验方向、请求量和观测量。
- 开合试算首帧和末帧分别核对保存姿态，门限为 `1e-7 m` 和 `1e-6 rad`。超差时任务诊断列出帧、最大偏差、平移与转角偏差最大的组件及试算恢复状态，并引用原生证据文件。超差位置可用于复核支链，配合缺失与运动分支仍需独立证据。恒速驱动校验也显示实测偏轴运动、相对转角和超差倍数。
- 安装租约冲突时，持有旧任务的恢复入口仍可读取旧任务与离线证据。旧任务须按原生退出和恢复条件核对，失败阶段本身不会标记关闭。确认资源结束且用户明确同意后才能异常归档，新任务仍须取得原有租约。
- 同一安装的旧宿主仍存活、进程与桌面会话身份匹配时，版本切换期间可通过原宿主查询任务和显式收尾。新建任务、执行旧方案和保留成果须走正常版本准入，失败状态本身不等于原生已退出。
- 独立体检或根装配的冻结快照可分页读取 `connection_variations`，对照相同零件配置组合上已观察到的有效配合类型及数量。镜向身份仅依据原生证据。末帧不回位时还可查看已列出的偏差实例之间的直接配合。连接差异和局部偏移提供复核线索，仍须核对设计意图、全局自由度和求解因果。

# alpha.52 装配复核与受管闭合

- `get_mechanism_task(snapshot_cursor=..., snapshot_page_size=50)` 可在集合首页指定 1 至 100 行。实际行数受 14,000 字节结果上限约束。后续使用原样返回的游标，累积各集合，页尾只代表该集合后缀。原游标和原查询仍可使用。运行中可按 `progress_only=true` 查看紧凑状态。
- 已验证局部批次如提示 `continue_in_same_copy`，单独调用 `plan_mechanism_task(task_id=..., continue_verified_batch=true)` 核对原副本的姿态、配合和固定状态。待同一任务进入 `constraint_review_ready` 后提交本批目标，复核最新方案并取得独立确认。支持的平坦装配每批最多 8 个目标，累计至多 128 个。后续批次的秩和原生小位移检查保护已验证连接。默认收尾恢复最初的导入检查点。保留成果仍须明确授权，并以最后一批验证结论为准。分层序列在当前层保存并关闭后，单独调用 `assembly_sequence="continue"`，使用返回的下一层任务 ID 继续。
- `coaxial_groups` 用 `name`、`axis_component` 和 `members` 指定材料轴和成员，每个成员给出 `component` 和 `axial`。 `free` 保留绕轴转动和轴向滑移，`located` 保留绕轴转动和现有轴向位置。名称或几何有歧义时可用当前快照中的方向和材料点作为提示，必要时集中向用户澄清。
- COM 诊断中的 `rot_registered_pids` 是可见 PID moniker，`process_snapshot` 是进程枚举，`selected_pid` 是选择值，`returned_com_object_pid` 是对象回报，`verified_attached_pid` 仅在完成身份和版本核验后填写。旧字段继续返回。
- 普通直线 `motion` 的 `target_openings_mm=[上限A,上限B]` 使用已保存的起始姿态和两个对向输出。AI 先提出目标开口方案，执行后核对四指、相对开口、干涉及正常收尾。末帧全组件回位超差时，保留末帧轨迹与干涉工件。诊断分别列出驱动杆、对向开口、四个输出件和其余组件的回位偏差。认证范围以实际通过的行程为准。
- 装配任务 `assembly_constraints` 在完整原生调查与已验四指爪样本匹配时返回 `verified_sample_option`。单独传 `candidate_id="four-finger-101"` 生成只读原生预演和 `verified_sample_plan`。复核新增配合、旧配合状态、行程和开口上限后，用当前令牌确认执行。`verification` 分别返回正程达成、回程开口、干涉、原生算例和测量表。默认收尾恢复导入检查点，明确要求保留副本时使用 `keep_result=true`。

# alpha.51 圆柱副、既有配合调整及引用身份

保持30个正式工具和AI对话入口。连接目标新增`cylindrical`：保留材料轴线上的平移及转动，约束径向偏移与轴线倾斜。独立试验检查正反平移、正反转动及禁止方向；主输入闭环路线仍检查全部声明关节、输出和恢复，不宣称每个局部副能独立驱动。

AI可从`get_mechanism_task`返回的`mates`保存快照分页读取原配合名称、组件、类型、压缩状态及身份，不让用户填写ID。需要调整时，只在显式`whole_assembly`方案使用最多16项`mate_changes`（`native_feature_id`、布尔`suppressed`）；仅已观察健康基础配合、当前配置，不包含限位等高级配合，不删除特征，不混用自动草案、层选择或初态平移。`mate_changes`复核集合列出前后状态，原生预演绑定完整配合参数和参考签名，确认令牌冻结首批载荷。执行后检查完整原配合清单、仅允许的掩码变化及姿态；失败仍恢复整体导入检查点。

新检查点记录完整配合参数和特征名称，保存前后比较；恢复后再核对。仅当原生身份及其余参数均匹配记录时，才恢复检查点的配置压缩掩码，再验证完整姿态。旧检查点缺少此字段时明示未覆盖，不能把历史恢复当作新范围通过。

空材料轴线候选返回`axis_reference_unavailable`和径向差／几何范围，不让用户从空列表选择。严格同轴公差不放宽；微量初态对齐仍单独预演和确认。闭环锁死给出主输入秩及首个闭合目标见证，见证不等于应删除的配合。

马达方向和位置参考，须将请求的持久引用在当前文档解析成功，并通过原生实体及其组件的`IsSame`核对；字节规范化差异不等于实体改变。不同面、不同实例、过期引用或原生异常不按几何相似度放行，不自动改绑登记。速度、类型、反向和相对组件检查，以及真实求解后的驱动验证仍保留。

新实例启动时，只读身份及空文档检查观察同一个原生请求最多120秒，避免仍在处理启动消息的实例因旧30秒窗口被过早拒绝。超过上限仍保留未知状态和原请求，不重发、不继续导入、不强制结束；配合写入、求解和退出预算不随此项扩大。候选机械方案的可动性试验不替代用户对连接用途的确认，不根据通过试验自动改变刚性／滑动／转动／圆柱副设计意图。

# AI 客户端与开发者契约

## 已验证整机成果的工作行程复验

保持30个工具。普通`motion="linear"`任务可在`plan_mechanism_task`传`validated_assembly_task_id`，复用同一任务历史中已通过`driven_loop`、正常收尾并明确保留的整机成果。AI选择该历史任务，不要求用户抄ID或重新填写全部关节。必须使用该任务返回的原保存成果路径及精确文件字节；首版不接受任意复制、改名、改配置或修改后的装配体自动套用旧机械目标。

绑定检查全部保存依赖SHA、原生导入来源／副本路径／唯一实例序号、全部组件初态和固定状态、引用配置与原配合数量；只支持原平层外部零件范围。方向与原主直线输入、接地参考必须一致。任务的绑定文件、历史记录及证据在执行前和采样后再次校验；变化拒绝，不查询死亡COM或重建旧会话。复用的是机械目标与已验证起点，不是旧执行令牌，新行程仍有具体方案和一次性确认。

工作行程单方向最多20毫米，继续受普通motion的5秒／601帧预算；所有组件位移最多50毫米、转角15度。这是另一个显式的有限运动验证范围，原配合补齐正反0.1毫米及5毫米／1度小幅守卫不变，不自动扩大。AI依据几何和用途建议分段行程，仅当前级两个方向及恢复收尾通过后，才建议下一更大级；几何线索不证明设计限位、无碰撞或安全工作范围。

每个实际原生帧核对全部原声明刚性／转动／滑动关系、全部组件位姿预算、接地组静止、主输入完整有符号波形和每个指定输出确实运动。原生马达通过不足以判定整机通过；某一中间帧关节失败、缺组件、欠帧、方向不符或输出不动都会保留诊断并阻断整机通过，不能通过改大预算或重复求解消除记录。曲线与`working_stroke`证据分别报告，恢复沿用完整导入检查点和正常退出核对。`whole_travel_certified`、`global_DOF_certified`、`contact_or_force_validated`保持false；无设计行程时只能报告已采样验证区间。

## 主驱动闭环验证与零配合微量初态对齐

沿用30个正式工具。AI已明确整机机械目标时，可在普通`assembly_constraints`方案使用`verification_mode="driven_loop"`，用`moving_component_hint`、`reference_component_hint`及`output_component_hints`绑定主直线输入、接地参考和各输出。限完整声明、已解析隔离的平层基础关节机构；默认独立关节验证路线及其冲突门禁不变。原生未知约束、缺失/截断参考、未覆盖组件、锁死的主输入和不相容目标仍拒绝。AI集中解释方案，只向用户询问真正的机械歧义及写入授权，无需额外网页。

闭环按主输入正反各0.1毫米、1秒、30fps进行临时原生Motion试验，必须取得每方向31帧、全部组件的实际姿态，逐帧核对全部声明刚性/转动/滑动关系、接地件静止、输入有符号行程及每个指定输出确实运动。每方向恢复成果检查点，移除临时算例并核对旧配合、固定状态、时钟和全部姿态。闭环中的关节可以受其他支路联动，不能将它们均可独立驱动作为通过条件；也不能因此跳过全部关节检查。小幅通过不认证全行程、全局自由度、接触、抓取力或任意装配自动补齐。原生失败/未知仍保留现场，不改参数重算凑通过。

规划先核对完整声明目标与候选方程的相互覆盖，再在完整新约束集合中删除冗余的新配合整束，并重新核对覆盖和主输入；不删除既有原生配合，不把某一步的局部增秩当作整机非冗余证明。具体新增数和被省略的新候选在方案复核记录中列明。该线性筛选仍须原生预演、实际写入和整机运动验证，不能充当有限运动证明。

仅零既有配合、完整平层刚体模型可显式使用`alignment_mode="small_translation"`，预测保持原旋转的微量平移；`initial_translation_limit_mm`默认0.001毫米、最高0.01毫米。每件原姿态、预期姿态、固定标志及平移量绑定在方案和首批精确载荷中；需要另行`alignment_confirmed=true`，不能由一般配合写入确认代替。不自动放宽预算、旋转零件、移动固定件或向后续批次重放初始化。

初始化命令本身仍严格核对无旋转。后续配合求解的数值读回使用原预测基线：组件原点误差加观测包围盒半径乘旋转矩阵差的Frobenius范数，作为全部材料点误差的保守上界，须不超过2纳米；原机械角度容差、固定件严格核对和用户授权的绝对平移预算同时保持。不按矩阵系数统一放行，不逐批重绑基线；无有效尺寸观察时不允许借微小转角放行。

平面的`axis_global`继续表示解析曲面法向。`face_in_surface_sense`和`face_normal_global`另记录原生拓扑面朝向：IFace2.FaceInSurfaceSense为true表示与曲面法向相反。直线马达在求解前按该面朝向绑定正反。普通托管运动的`reverse_direction`仍相对于选定解析轴线；内部将它转换为原生面的反向开关，不把面朝向相反造成的反向运动改判为正确。方案的`direction_binding`及`motor_direction_axis_global`明确记录用户方向、实际原生开关和测量轴；低层`create_motion_study`的开关仍为原生值。已有曲线按所记录的测量轴报告符号，不据结果符号反向修改预期，也不把同轴/平行曲面等价当作同向马达。缺失或不一致的朝向证据拒绝创建驱动。

临时Motion算例创建后，在完整文件检查点恢复前，通过原连接核对未播放、切回既有模型上下文，再检查全部姿态、旧配合参数／数量、固定和历史时钟没有因该准备步骤改变。准备阶段的原生批处理标志必须恢复；COM异常后放弃批次，不继续写回或重放。准备失败不声称恢复完成。每方向的采样证据可先落盘，但只有后续恢复与收尾通过才构成任务通过。`driven_loop`保留成果只保留已验证配合和原算例，移除临时验证算例；轨迹工件单独保存。

## 启动缓存与导入前失败收尾

`startup_process_review_required_no_write_retry` 区分本机子进程创建问题与已派发的CAD请求。错误码包括 EXECUTOR_MISSING、EXECUTOR_SPAWN_DENIED、EXECUTOR_SPAWN_FAILED，及对应 SOLIDWORKS 前缀；原始 Win32 错误和每次创建结果落盘。仅 CreateProcess 明确失败时最多退避重试3次（1/2/4秒）；已经创建的进程、COM调用、超时或配合写入不走此重试。

每个隔离运行目录保持独立日志和模型；只复用经源码、控制辅助源码、编译器、框架支持文件、Interop及编译选项哈希绑定的二进制缓存。缓存和复制后的产物逐字节校验；失效或损坏保留旧产物并重新编译。启动CAD前的 --startup-self-test 不访问COM、互斥体或模型。

自检子进程等待超时仍受未知状态保护；不能仅凭尚未启动CAD就声称全部资源已结束。该异常分支不重试进程或自动结束任务。

只在当前活会话记录了明确的进程创建失败、尚未派发导入、没有模型/Bridge/配合成果时，finish_mechanism_task允许专门收尾。未启动CAD时仅关闭记录；已启动时只使用保留的本次进程句柄与明确PID，控制器要求实例完全无文档才正常退出，不关闭任何已打开文档。控制失败、等待超时或出现文档即保留未知状态并禁用再次尝试。收尾保留原失败，restoration_status=not_required仅表示不存在已导入模型；不是恢复成功或运动通过。历史null字段、PID消失、TTL、崩溃锁均不能代替该证据，不增加无条件门禁复位工具。

## alpha.43 普通局部组的完整阵列种子链

assembly_constraints普通rigid_groups新增有界准入，不增工具或参数。局部组仍最多32成员，展开最多8连接目标，机械归属须明确；AI可从group_seeds返回的已观察种子归属假设组合完整局部组，不能由几何接近或固定标志推断用途。

新局部路径只支持原生LocalLPattern/LocalCirPattern。结构特征扫描完整、issues为空、组件身份/布尔阵列标志齐全且唯一；每个派生件的父特征与阵列子特征双向一致，原生种子非空、无陌生成员、同组且无循环。递归种子须完整，同一共享链只检查一次；GetParents取到64、GetChildren取到256上限时保守拒绝，不冒充完整。未知/被压缩类型、种子跨组、缺失与截断返回CONNECTION_SCOPE_UNSUPPORTED及pattern_group_requires_seed_scope_review，诊断给出scope_reason和可识别种子名称；AI先核对同用途范围，不让用户抄实体ID、不重试写派生件。原整装配路径和覆盖要求不变。

pattern_scope_reviews记录种子和特征身份，不是刚性证明。派生件不生成单独配合动作，只保留group_bindings；每项真实有界试验核对全部绑定、旧连接、固定状态与全组件恢复。verification.declared_pattern_bindings_checked_per_trial明确数量。已有刚性种子的零新增方案须包含明确验证目标才执行试验；纯只读“无需新增”答复不能记作运动认证。默认finish恢复导入状态，仅明确要求才保留已验证副本。

整件轴承的静止归属来自此前明确机械目标，本例4件不是内外圈分别建模，不认证滚动接触、摩擦或受力；其他模型不能按bearing名称自动归静止。没有放宽原生全约束冲突、旧配合保护、姿态预算或未知状态恢复门禁。

## alpha.42 通用命名运动组的只读推荐

`plan_mechanism_task(group_seeds={组名:[代表件名称,...],...})`仅用于assembly_constraints的只读归属查询。AI应自行从已明确机械用途选择代表件，可参考assembly_assessment.group_seed_suggestions；疑义才集中问用户，不要求用户逐件选零件或抄ID。支持1–128个命名组，每组1–128个不重叠代表件，当前只限平层装配或已选内部层的平层清单；普通具体rigid_groups仍为最多8组。多个独立运动件可各为单件组，不强行锁成刚性组。片段超过8个非单件组时明确plan_fragment_blockers，不截断输出部分计划。

此查询不能混用connection_intent、rigid_groups、固定释放、completion_scope、层选择、序列或auto_plan。不访问CAD，不创建令牌；待确认方案不被撤销或改写。返回group_recommendation及持久证据路径，完整结果亦保存在任务记录；观察来自prepare快照，不是当前原生预检。名称歧义给可理解的实例选择；真正规划仍重新核对当前原生引用、参数、健康和姿态。

传播只使用健康、已识别的原生参考拓扑和已有内部刚性观察，固定标志或名称本身不产生附件归属。原方程不能支持时仍保留其拓扑及不确定性，不能删除该边后虚构唯一组路径；无完整参考、健康故障或多组路径继续待定。已连到代表件的内部刚性观察可先保留；它不是有限运动或设计用途证明。名称仅用于对疑似整件轴承增加否定性歧义提示，不能据此正向归静止/轴组。跳过的未定轴承或参考边界仍保留阻断，不能把它另一侧的零件误判为唯一归属。全部轴承和定距环的具体用途可复用当前对话此前的明确确认。

原生阵列的同组种子只传播归属假设，不证明阵列运动。不支持种子或冲突不自动消除。group_membership_reviews逐组列出建议和可能被消除的现有相对运动；mechanical_questions集中列出待定归属，支持分别保留独立运动。all_memberships_proposed只表示每件都有草案；membership_confirmed、motion_verified仍false，不是配合完善或用户已确认。

plan_input_fragment只给普通rigid_groups的待审核片段，不自动推断组间运动、宣称whole_assembly、释放固定或派发补齐。AI结合已明确用途补全普通connection_intent，获得具体原生方案和精确范围确认后再execute。80件分组完整不代表应在一次事务中全部写入；本轮真实减速器仅验证单盖板局部补齐和两轴运动保留，整机附件补齐未认证。原安全门禁、原始配合保留、位姿预算、失败恢复和未知状态不重试规则不变。

## alpha.41 首轮分类、自动预演及退出后异常归档

`prepare_mechanism_task(task_kind="assembly_constraints")`返回`assembly_assessment`：组件逐项状态、category_counts、完整记账、剩余候选游标、未决连接对、集中用途问题和受限已有耦合路线。它是确认前观察，不认证机械意图、运动、缺项或全局自由度。组件有其他目标仍可能存在未决连接对；候选缺席不证明不需约束。只读参考身份失败继续报告全部结构，但保持写入禁止。

`plan_mechanism_task(auto_plan=true)`是新增布尔参数，不是新增工具。仅用于尚未有待确认方案的普通assembly_constraints整装配任务；可用connection_intent补充局部机械用途并复用其他建议目标，不能混用组、固定释放名单、层选择或序列动作。最多8页候选、16个自动目标，超预算给出技术原因，不让用户猜参数；原普通整装配规划上限不变。不满足完整搜索、支持组合、全部组件及待定连接处理条件时返回分类和澄清/范围原因，不派发CAD、不创建令牌。满足条件时仍走原普通规划、当前原生状态核对和whole_assembly原生预演；确认机械用途、精确补项和试验范围后方可execute。零新增并不证明运动通过。`assembly_assessment.observation_stage`及native_verified/confirmed字段表达快照阶段，不能将预演前分类冒充执行结论；执行结果读verification和finish。

丝杆已有耦合仍只能以声明范围独立检查，整装配自动组合不混入它。固定标志不直接构成刚性组；直接支持秩不足的瞬时投影不充当机械用途。大型、未知参考、复杂耦合、健康故障等仍可能仅报告或需要澄清，不自动批量锁死、删除或修复原配合。

原生螺旋/限位距离的对齐签名统一读取一次`IMate2.Alignment`，仅接受swMateAlign_e的0/1/2，同时作为该配合外层与参数层的对齐值；不再依赖本机限位定义`MateAlignment`返回的越界整数。上下界、比例、方向等仍逐项读取保护；不是忽略对齐或放宽签名。依据为原生实际配合Alignment接口及本机前后读回，不据此推断所有COM异常根因。

`get_mechanism_task`可提供`dead_native_retirement`。仅同一保留CAD Popen已观察退出、当前owner/创建身份/模型/运行目录绑定、原请求已结束、无pending/quarantine且完整响应哈希匹配时eligible；不采用裸PID存活或心跳替代证据。默认finish要求ORPHAN_CLOSE_CONFIRMATION_REQUIRED；明确`close_unrestored=true`后再次核对，只stdin EOF并等待本执行器退出，保持未知日志和副本，不调用CAD、不恢复或强杀。结束为closed_unverified、failed_native_exited_resources_released、previous_task_passed=false、restoration_status=not_verified；原失败保留。执行器退出不确认则继续持有任务和租约。CAD仍活、请求未结束或身份不明仍拒绝。

真实CAD的已退出资源归档采用“空闲执行器先EOF，再正常ExitApp”的受控中断安排；不是实际崩溃复现，也未原生覆盖“CAD先退出而执行器仍活”的顺序，后者仅离线夹具覆盖。历史崩溃根因未消除。本机通过、失败保留和未验证范围须分别报告。

alpha.31整装配间接约束：`connection_review.assembly_constraint_graph`在完整清单内构造受支持瞬时约束模型，列出内部刚性组、地面约束观察、配合连接分区、阵列依赖和未知项。分区只包含已观察的配合边，不是整机断连证明；阵列依赖不是刚性运动证明。未知方程不加入受支持矩阵，但必须保留其存在与不确定性，不能据此认定额外自由度或缺配合。`global_DOF_certified`和`motion_verified`仍为false。

草案保留`supported_direct_rank`和`supported_whole_inventory_effective_rank`，逐个选项的`supported_whole_inventory_missing_coordinates_if_goal_chosen`只在该目标成立时表示所需独立增补数。它与规划器共用秩判据，并在独立副本矩阵中计算，不修改共享快照；全部候选的`missing_connection_proven`仍为false。间接约束已充分时不添加冗余配合，与间接链冲突时在原生预演前返回`CONNECTION_GOAL_CONFLICT`及`existing_indirect_constraints_conflict_with_declared_motion`。这些线性关系不能取代原生预演、小位移验证和恢复。

装配根参考仅在原生`IComponent2.IsRoot`确认且真实几何已读出时标记`reference_owner_scope=assembly_root, root_reference_verified=true`，不按名称或库存外ID猜地面，也不据此注册创建参考。`nonlinear_constraints`保留限位距离的SI长度及螺旋配合的原生RevolutionType、RevolutionVal、Reverse、Alignment；螺旋原始数值未经单位／类型解释，不直接冒充已求出的导程或耦合运动。未知或无法读取保持unavailable，观察成功不等于运动通过。

目标冲突诊断附`component_state_observations`、`nonlinear_constraints_observed`及`constraint_graph_path`。非线性列表是完整清单观察，不是被证明的根因；AI不得把列表中无关配合直接当作应删除项。alpha.31阶段导轨保留全约束冲突门禁，不以增加约束、解除固定或重复plan解决未认证的原生运动路径；完整Motion任务的历史成绩不替代本次通用模式验证。

alpha.30只读恢复核对：完整检查点关闭重开结束后，使用重新取得的组件对象，在一个`NativeCommandBatch`内读取全组件位姿、旧配合健康与参数、配合数量和固定状态。检查点恢复本身在批处理之外，不缓存跨重开的COM对象，不删除检查项。探针工件的`native_timings`记录顺序阶段及尚未归属的耗时，计时在最后一个已结束阶段冻结；工件写入、冻结后阶段、外层序列化、运输和整个任务准备不在总计内。`post_restore_native_batch`仅证明该批处理进入及恢复标志，不能单独证明机械检查通过。客户端仍读取任务结论和原始工件。

alpha.30候选保留现有转动／滑动为首选，同时列出`source=alternative_only_if_rigid_mechanical_goal_confirmed`的刚性备选。它仅方便AI表达已确认的机械用途，仍为`requires_goal_confirmation=true, executable=false`；不把现有自由度当成缺配合证据。不得默认选刚性、删除旧配合或用“轴承”等名称替代机械目标确认；已有刚性连接不据此推荐释放自由度。

alpha.29基础连接工件：`request_target_sha256`必须匹配解析前实际接收的`target_json` UTF-8字节；继续核对探针、模型、组件及工件哈希。数值目标允许最多4个binary64 ULP且受位置1e−12米、其他系数1e−14绝对封顶的表示往返误差，缺失哈希不自动兼容为已验证请求。该规则只用于请求身份核对，机械位姿、允许行程、固定件及恢复判据不变。失败后的原工件与收尾记录保留，不把原失败补记成功。

迟到退出：`get_mechanism_task`返回`native_close_pending=true`时，原退出请求已经发出，AI应继续查询原任务，不再次恢复、退出或prepare。仅原宿主仍保留同一个进程句柄、执行器结束且既有恢复/成果核对充分时，实际退出后补齐`finish.late_exit_observation`及退出码，释放任务；非零退出和源文件变化仍分别报告。该等待标志不表示另一次写入正在排队，也不代表会强制取消原生操作。宿主重启后的孤儿归档仍按原确认与证据规则执行。

本文件随源码包交付。正式入口为 `motion_server.py`，协议握手名称为 `SolidWorks ClashMate MechDog`，推荐配置键为 `solidworks-clashmate-mechdog`，共30项工具。实际字段、枚举和默认值以当前连接的 `tools/list` 为准；不要用历史发布说明替代当前 schema。

alpha.28通用草案：`prepare_mechanism_task(task_kind="assembly_constraints")`返回`connection_draft`；`plan_mechanism_task`不传`connection_intent`只读返回同类候选，不创建或撤销已有令牌。候选按已知约束及当前几何列出名称式输入、依据、歧义及只读阻断。明显长轴且横向包围盒相交只能支持导向假设，不能断言设计用途；同轴的转动/滑动/刚性等备选须与用户目标核对，不能把所有浮动件改刚性。每页扫描最多64对、返回最多8组；`next_cursor`原样传`get_mechanism_task(task_id=...,draft_cursor=...)`，不得与`collect_evidence`混用。游标绑定任务目录及完整调查快照，续查不访问COM，可读持久快照；按`pair_range_start/end_exclusive`累计前页，`complete_for_remaining_suffix`只表示该后缀结束。几何截断、未知约束和轴线选项截断分别保留，候选缺席不证明无需配合。草案来自prepare时刻，实际plan必须传具体`connection_intent`或alpha.32的明确`rigid_groups`，展开后合计1至8项目标并重新核对原生引用、状态与机械目标；仍经具体方案确认才执行。

升级维护：`upgrade.ps1`继承宿主Python环境，不为完成升级清除`PYTHONPATH`、禁用`sitecustomize`、替换文件API或调用另一种删除入口。alpha.27在包与目标校验后、预检和租约前，以及正式租约内观察`Path.unlink`实现来源；外部包装或无法确认时，仅用宿主原API检查自建32字节文件及实际移除结果，允许且通过才继续，不一概拒绝包装器。拒绝、退出或静默不执行时返回`UPGRADE_FILE_API_CHECK_FAILED`、`python_runtime`、`file_api_checks`和`target_mutation_started=false`；托管源码及备份未写，自建`runs/upgrade-api-checks`预检记录和被拒绝的文件保留。这是单文件能力检查，不是对所有运行时钩子或未来批量操作的认证。AI应核对宿主支持的授权维护渠道，不能据此自动关闭其保护。事务中`SystemExit`及键盘中断进入逐文件回滚：先恢复所有可恢复旧文件，再清理新增托管文件，保留每项拒绝的类型/路径；任何残留仍是`UPGRADE_FAILED_ROLLBACK_INCOMPLETE`。回执写入失败单列`UPGRADE_RECOVERY_RECEIPT_FAILED`，旧回执与真实字节结论分别保留，不自动重试或宣称可启动MCP。历史执行器PID只作线索，租约和原生互斥体才用于当前占用核对，不删除陈旧恢复日志。

## 输入与单位

所有工具输入均为封闭 JSON 对象（`additionalProperties=false`）；未知键拒绝，不改名、不丢弃。原始 JSON 按 schema 校验，布尔值不能代替数字，字符串不能代替数值，枚举非法值及非有限数值拒绝，返回 `INVALID_ARGUMENT` 或相应专用参数码。只有 schema 明确允许时才可传 null；空字符串与 null 不等价。

alpha.12起，`prepare_mechanism_task`在核对宿主源码身份后、获取安装租约前，先执行共享的只读输入校验（任务类型、固定圆边测试卡、运动范围/网格、绝对路径、文件存在及SLDASM扩展名）。输入错误不因另一服务持锁而变成停服提示，也不创建任务、访问COM或运行原生启动门禁。输入有效后仍须通过旧会话收尾、租约、未完成任务和启动门禁；不能将校验通过当成可执行证明。任务引擎自身再次使用同一校验器，防止绕过正式入口时规则不同。

alpha.12的直线候选保留全部原生轴线，利用已读取的健康同轴配合实体给出`axis_evidence`；只有唯一候选与一致的配合轴线平行时才给出`suggested_candidate_id`。该线索指向局部关节，相邻件仍可能共同运动，`degrees_of_freedom_status=unknown`，不能据此宣称整机只剩一自由度，也不覆盖用户明确指定的方向。等价平面方向分组优先选择真实存在且符号稳定的原生面，不能凭坐标字母或零件名猜纵向，不修改原生面法向。每次方案仍须确认并核对实际有符号行程。

运动验证返回原生失败码时，任务层保留原码、run_id、report_path及完整运动验证文件路径；失败任务不再读取未生成的姿态CSV或导出成功曲线。原生判据不通过与系统调用成功分别报告；原生声称成功但缺少姿态文件返回`MOTION_POSE_EVIDENCE_UNAVAILABLE`，仍不宣告运动通过。完整诊断读取和安全恢复先于任何新方案，不自动换轴重算。`finish_motion_session`正常释放旧执行器后保留新建Bridge对象；临时恢复/回放桥接在操作完成后还原，旧请求或恢复状态不明时不替换连接或启动下一轮。

| 范围 | 约束 |
| --- | --- |
| 对话 `task_kind` / `motion` | `motion`或`concentric` / `rotary`或`linear` |
| 对话运动 | `0 < duration_s <= 5`，整数 `5 <= output_fps <= 120`，`duration_s * output_fps <= 600`，最多601帧；还须满足原生网格准入规则 |
| 对话速度 | 旋转 `0 < speed <= 6000` rpm；直线 `0 < speed <= 500` mm/s；方向用布尔 `reverse_direction` |
| 对话最低行程 | 0至理论行程；0采用理论行程95%；旋转为度、直线为毫米 |
| 圆边同轴任务 | 固定12rpm、1秒、30fps；一个浮动件与一个固定件，默认保留旋转；其他运动参数明确拒绝 |
| 几何查询 `geometry_scan_budget_s` | 默认10，1–60秒有限数值 |
| 几何查询 `mate_context_budget_s` | 默认10，1–30秒有限数值 |
| 几何查询 `limit` / `face_offset` / `edge_offset` | limit为1–50整数；偏移为非负整数，edge_offset仅配合引用查询可用；字节预算可能缩页 |
| 任务ID | 32位小写十六进制；AI管理；未知时不传ID查询现有任务，不猜造ID |
| 原有低层工具 | 各自还有参数与预算校验；不能把对话5秒预算外推给低层工具，也不能把低层预算用于对话任务 |

短网格拒绝保留完整诊断及建议，AI核对帧数、帧对齐和实际时长后再提出参数；不自行改参数重跑。方向只证明相对所选原生轴线及反向开关的符号，不推断未说明的机械意图。

## 对话任务、授权与恢复

`get_mechanism_task`查找或读取任务；无任务时`prepare_mechanism_task`创建专用实例与副本；`plan_mechanism_task`生成方案；人工明确确认后`execute_mechanism_task`一次执行；`finish_mechanism_task`默认恢复导入检查点并核对资源退出。一次性令牌只绑定该任务和方案；缺少任一确认不得消耗令牌、排队求解或写入。

prepare/plan/execute/finish可能返回 `{ok:true,result:{task_id,accepted:true,next_tool:"get_mechanism_task"}}`。**受理不等于执行或验证成功**。get返回任务快照，检查`busy`、`phase`、`verification`、`error`和`finish`。常见阶段为`preparing`、`proposal_ready`、`awaiting_component_selection`、`planning`、`awaiting_confirmation`、`running`、`verified`、`verification_failed`、`failed`、`recovered`、`finishing`、`closed`、`closed_with_cleanup_warning`、`closed_unverified`；阶段清单不是放行规则，须同时检查具体证据。

后台失败位于成功查询的`result.error`，采用与同步`error`相同的分类与`next_action`；不能只检查外层`ok=true`。名称歧义可进入`awaiting_component_selection`，AI解释候选后将自然语言选择交给plan复用副本。几何排序不证明意图。

`confirmed`和`scope_confirmed`默认false。不得因工具返回了查询提示、存在候选、或已有旧授权，就自行把它们改为true。`keep_result`仅适用于已验证成果；与`close_unrestored`互斥。关闭失败记录需另行明确同意；旧资源身份、退出与日志绑定未证明时继续阻断。旧日志的空闲状态只用于完整恢复收尾证明，不作为全部资源已结束后的异常归档门槛。归档失败不等于恢复成功。

客户端重连可继续原宿主的活任务；宿主丢失时只能读旧记录，不能从JSON重建COM或复用旧令牌。`get_recovery_state`与`restore_model_checkpoint`仅可对原受管活连接、已结束旧请求、原实例身份与导入检查点一致的任务恢复。恢复独立核对姿态、固定状态和配合数，并撤销旧确认。超时不代表CAD已停止。新源码不得接管活任务。

## 错误信封与下一步

alpha.14的圆边任务默认`alignment_mode=strict`，严格卡不重定位及原容差不变。初始径向偏差超限但适合受限横移时，任务进入`alignment_choice_required`，保留具体拒绝码与实测值；AI可调用`plan_mechanism_task(alignment_mode="small_translation")`只读规划，说明预计世界位移、0.01mm上限、仅选中件横移及不纠正倾斜。须另取得用户对初态调整的明确同意，才可在execute传`alignment_confirmed=true`；一般confirmed/scope_confirmed不能代替，不确认不消费令牌。此模式仅一个浮动件、其余固定，执行后审核初态调整和对齐后两次独立12rpm/1秒/30fps旋转。`pre_alignment_motion_preservation_certified=false`、`full_trajectory_equivalent=null`不能补记为对齐前轨迹等价。默认finish恢复原导入检查点；未知结果仍保护。普通motion任务不接受小幅对齐参数，严格模式不接受多余的对齐授权。

alpha.13将输入完整性、运动验证和原生收尾分别报告。源文件校验绑定原生导入的冻结依赖，不将工作区CSV/日志/说明当作CAD输入；`finish.source_integrity`及`源文件核对.json`保留变化、缺失、不可读和额外文件。真实源CAD变化仍是`SOURCE_CHANGED`，`closed_source_changed`表示资源已结束而输入完整性失败，不能将`closed=true`当作整体通过，也不能忽略`next_round_allowed=false`；AI先说明变化原因和收尾结论。

`finish`收据按阶段保存，不因之后文件核验错误抹掉。旧失败记录若已有完整的恢复、正常退出、身份和空闲日志证据，可在明确授权后用`close_unrestored=true`只读核对归档；完整既有恢复收据标记其来源，不冒称进行了新的恢复，`previous_task_passed=false`仍保留。若证据不全，恢复继续按未验证报告，不能仅凭PID不存在解除保护。`get`发现已结束收据时不再探测死连接；受管恢复查询拒绝带阻塞任务及阶段。仍存活的旧代码宿主不能热替换，不能编辑任务JSON或强杀来绕过门禁。

任务同步拒绝及后台失败保留：`code`、`message`、`assertion`、`restoration_status`、`document_context_restoration_status`、`diagnostics`、`next_action`。`next_action`包含`automatic_retry:false`、`options:[]`、`options_status`、自然语言`instruction`，必要时给出`tool`、`arguments`和恢复查询。**出现tool只是路由提示，不代表参数需要用户输入，也不表示已经获准执行。人工确认分类优先于工具提示和选项。**

`assertion`为`pass`、`fail`或`inconclusive`；派发前输入/授权拒绝可为`not_applicable`。任务错误不据错误码推断已经恢复：`restoration_status=unknown`仍保留；`diagnostics.cad_dispatched`和`job_created`在结果未知时为null，不得解读为false。确认/参数门禁已证明当前请求未派发时为false，也不证明之前任务已恢复。后台错误不能因名字像参数错误就声称未触及CAD。

低层运行结果仍分别报告执行、采样断言、恢复和源文件状态。`verification.declared_scope_passed=true`不代表完整轨迹等价、整机自由度或物理接触精度通过。原生退出码非零的清理警告不等于正常退出。历史低层离线工件读取错误仍可能只有code/message/assertion/restoration_status；客户端应检查字段是否存在，不补造缺失的恢复或下一步证据。

分类表由`sw_mcp/task_errors.py`与`sw_mcp/errors.py`实现；新增任务错误出口由AST穷举测试守护。任务分类如下（同一分类有多个错误码）：

| options_status | AI处理原则 |
| --- | --- |
| `explicit_human_confirmation_required` | 向用户解释具体方案、机械范围与恢复或保留方式，取得明确授权；不得自行把确认字段改为true，不自动重试写入。 |
| `user_parameter_correction_required` | AI核对工具声明、字段范围及原调用；定位文件或修正参数后显式调用。仅机械选择或授权确有必要时询问用户，不要求用户手抄ID或命令。 |
| `mechanical_selection_required` | AI用现有候选的名称、角色、位置及轴线解释歧义，请用户以机械用途或名称澄清；复用当前副本，不把几何排名当设计意图。 |
| `task_state_review_required_no_write_retry` | AI读取已有任务的阶段、busy和结果；运行中只查询，完成后安全收尾。不要重复prepare或execute，也不通过重启绕过一次性执行保护。 |
| `fresh_task_plan_required_no_write_retry` | AI核对原任务、已选零件对、引用和一次性令牌；旧方案失效。先读取现场并按安全收尾结论决定重新规划，新方案须重新确认，不换绑旧基线或重放写入。 |
| `task_record_selection_required` | AI不传task_id调用get_mechanism_task查找现有记录；不猜测ID，不因找不到记录就重复创建或执行任务。 |
| `task_owner_recovery_review_required` | AI读取旧任务、原资源身份和恢复记录；不能从JSON重建COM、重放令牌或自动关闭失败记录。仅明确授权且完整准入证据通过时归档；无完成收据时恢复未验证，已有完整收据则标记其来源，不能补记原任务通过。 |
| `native_outcome_review_required_no_write_retry` | AI读取原请求、归属和恢复日志；超时或进程存在都不证明请求结束。未知状态不重试写入、不自动恢复或强制结束；原请求结束且同一活连接核对通过后才提出恢复。 |
| `mechanical_evidence_review_required_no_parameter_change` | AI读取已有初态、轨迹、组件身份和验证证据，报告不完整或不一致；不是简单参数错误，不放宽容差、改绑基线或为补诊断重复求解。 |
| `supported_mechanical_scope_review_required` | AI说明当前受支持的零件、引用及验证范围，依据现有证据推荐可行方案；不自动解固定、替换几何或声称任意机构可用。必要时请用户澄清机械目标。 |
| `geometry_completeness_review_required` | AI读取已保存的扫描范围、预算及续查待办；不把截断当完成，不循环使用自指游标，不为补材料重跑运动求解。 |
| `installation_and_evidence_review_required` | AI核对现有安装、路径、构建或证据收集回执并自动整理诊断；不要求用户手工改配置，不删除现场或任意放宽路径保护。 |
| `host_infrastructure_review_required_no_parameter_change` | AI离线整理已有宿主回执和任务诊断，核对契约、SID及源码身份；这不是用户参数错误。不循环查询不可用宿主、不删除未知记录或重建活会话。 |
| `legacy_session_finish_required` | AI先读取旧工具任务及恢复状态；确认无执行中或未知请求后使用finish_motion_session释放本服务执行器，再准备受管任务，不结束其他进程。 |
| `checkpoint_recovery_review_required` | AI读取原检查点和恢复证据；核对设置、时间和全组件姿态，不自动换检查点或重试写入。 |
| `fresh_geometry_reference_required` | AI重新只读查询该组件的引用并核对归属；旧引用和游标不可重用，新的写入方案需要重新确认。 |
| `mechanical_initial_state_review_required` | AI核对当前算例时间与机械姿态，明确归零或恢复方案后再操作；不因时钟为零就认定姿态正确。 |
| `model_and_study_review_required` | AI读取模型、算例和预检阻断项，确认存在且适用后再提出方案，不猜测或忽略重建失败。 |
| `native_result_evidence_review_required` | AI先读取已保存时间轴、采样和失败工件；不把不完整结果记为通过，不为补诊断重复求解。 |
| `native_session_identity_review_required` | AI核对SolidWorks实例与COM身份；仅在明确、安全的会话选择条件下重新选择，不能把进程存在当作COM可用。 |
| `registered_model_selection_required` | AI从已有任务或登记清单核对model_id；不能用文件路径或其他会话ID冒充，也不自动重复导入。 |
| `component_scope_narrowing_required` | 几何分页响应超出 16 KB 预算；请显式指定 `component_id` 按单组件缩小查询范围（可优先采用 `next_action.options` 或 `diagnostics.details.suggested_component_ids`），不自动重试。 |

低层通用分类还包括：`explicit_user_selection_required`（从明确选项选择）、`tool_identified_arguments_require_user_input`（例如无配合方案ID，先preview并提供所需参数，绝不覆盖人工确认）、`manual_service_disconnect_required_no_parameter_change`（执行器占用，停止重复启动，由AI明确引导停用冲突服务）、`manual_constraint_review_required_no_safe_geometry_inferred`（过定义，核对真实约束）、`explicit_diagnostic_read_choice_not_verification`（只读失败工件）、`no_safe_parameter_change_inferred_from_error_code`（未识别错误，不猜测安全参数）。未识别错误采用保守分类，不自动重试；不能把本表当成永不扩展的SDK枚举。

## 分页、摘要与工件

几何查询有两层待办：当前冻结快照分页的`next_cursor`，以及`geometry_scan.next_queries`中的组件/偏移续查。保留父查询的所有兄弟待办；单组件`scope_geometry_complete`或`scope_pending_query_count=0`不能清空全模型队列。`next_queries_truncated`时结合`inspect_model`组件清单继续核对遗漏；仍有skipped/unresolved则报告不完整。缺席不证明没有几何。游标须推进且不能自指；更改筛选、预算、分组或详情时清空游标重新查询。配合关联`mate_context_complete=false`不代表没有配合，`mate_context_next_query`是额外重扫建议，不得覆盖几何队列。

长任务返回`job_id`，`get_job`查询不新增COM调用。摘要可能按16KB预算缩减；`summary_degraded`表明摘要降级，省略字段不等于结果不存在或通过。优先读取失败码、结论、复核提示及完整结果指针；通过`get_run_artifacts`、`read_run_poses`和已有最终响应/哈希取回证据，不为补材料重新求解。读完整结果时校验实际路径、SHA256、游标与范围。历史输入哈希和基线绑定仍须验证，不能静默换绑。

`get_mechanism_task(collect_evidence=true)`在前端离线整理已有文件，即使宿主启动失败也可调用；无CAD求解、不包含模型与IPC认证密钥。证据可能含文件名、路径，应按实际范围分享。保存失败、恢复未知、原请求结果未知均保留证据。

`get_mechanism_task(task_id=...)`对`source_workspace_files`仅展示前20项，`source_workspace_files_summary`给出总数、实际返回数、truncated及完整任务记录路径/JSON指针；不能将展示清单当作完整输入集合。完整清单仍保存在任务记录并随证据ZIP提供，源文件核验和新增文件判定不使用裁剪后的视图。

## 安装、升级与开发验收

`prepare_mechanism_task(task_kind="gear_transmission")`为独立的两轴泵模板，使用既有五项受管工具。首版要求18个解析的顶层零件、0既有配合，名称/空间角色为长轴、短轴、泵体及各两件齿轮和键。名称线索仅可留空或长轴/泵体，不忽略其他选择。限rotary、60rpm、2秒、30或60fps，minimum_travel保持0；比例为方案中明确的外齿轮1∶1反向，不从圆柱面直径推断齿数。plan只读，列出解除固定范围、四刚性连接、两同轴、两轴向、一齿轮及0.01mm/1e-6rad装配位姿预算。execute须取得整套装配写入与比例试算的明确授权；不借用small_translation确认，不改变原严格卡。

内部原生方案不作为额外公开工具，绑定模型签名、一次性原生plan及可恢复检查点。只驱动长轴；两次独立求解验证六件同步、刚性组相对姿态、固定件、材料轴线及反向比例，导出带符号转角。成功结论不认证齿形、接触、摩擦、受力、整机DOF或装配前运动保留。默认finish恢复导入状态；keep_result只限已验证结果副本，退出非零如实单列。未知请求不重放。

AI核验官方ZIP与SHA256并解压到独立目录，使用**新包内**`upgrade.ps1`，`TargetDir`指向原安装。包装脚本按`$PSScriptRoot/scripts/upgrade.py`定位自己的Python入口，**不按TargetDir定位入口**。回执的`upgrade_entry`和`path_policy_source=running_upgrade_entry`证明实际升级器。不能从“备份脚本预演通过”推断旧校验器变得前向兼容；应核对实际文件与入口。

升级前AI先读取已有任务并正常收尾；`get_environment`会连接CAD并启动本服务执行器，不能用它充当无副作用的空闲探针。WinError 5保持`UPGRADE_LEASE_ACCESS_FAILED`和原生码，不单凭错误号认定权限不足或占用；先核对同安装已有服务、宿主和恢复记录，仅在无活动受管任务/运行中旧任务、恢复确认空闲时才调用`finish_motion_session`，安全收尾后停用相关客户端并显式预检。仍失败才继续检查属性、ACL或过滤器，不改名/删除锁、不改权限、不强杀或自动重试。`ORPHAN_EXECUTOR_GATE_NOT_IDLE`的条件式收尾提示仅适用于本服务的已知空闲旧执行器，不能据此结束其他客户端或未知进程。

`upgrade-backups`是升级器管理的恢复快照，不是完整独立的安装或降级工具。不要从任意备份目录启动旧包装脚本或先覆盖校验器。不同入口、缺失先决条件或租约占用可能先报不同门禁，只有真实入口回执能证明走了哪条路径。

alpha.11起，宿主登记/启动、OwnerClient及owner入口在创建会话前核对路径：精确的`upgrade-backups`路径段或祖先`.clashmate-recovery-snapshot.json`标记返回`HOST_BACKUP_TREE_REFUSED`，属于宿主基础设施问题。AI应回到正式安装，不删除标记绕过保护。查询/注销仍可由可信维护器对旧契约执行。新恢复快照包含`managed-files.zip`、`backup-index.json`和收据；ZIP保留旧受管文件及执行器字节，索引校验成员、长度和SHA256。回滚直接读取经核验的成员写回原位置，不执行/导入备份代码，不解压为独立安装。旧快照原样保留。

维护器`scripts/host_maintenance.py`由AI离线操作，默认只检查，`--retire-idle`才申请条件式退出。调度器枚举是只读的；可操作范围严格限于所选正式安装`upgrade-backups/<快照ID>`下的精确任务，必须核对名称散列、marker、单一action、当前用户SID和路径。运行实例还须核对PID创建身份、同一桌面会话、launch及原始源码指纹证明，通过已有认证IPC查询`status`、确认无活动任务/未完成现场后申请`shutdown_idle`。旧owner再次检查空闲；确认原进程和调度包装器退出后才注销并查询确认。不调用Task.Stop，不强杀、不启动旧宿主/执行器，不批量删除`ClashMate-*`，不触碰正常安装或其他安装任务。维护请求持久记录，结果未知时读取原响应，不重复排队退出。

完整安装模式升级在受管文件写入前执行上述维护，无法核实或存在活动任务则返回`UPGRADE_BACKUP_HOSTS_REQUIRE_REVIEW`，保留原文件与证据。提交后再次核对；此时收尾不确定单独记为`host_cleanup_status=review_required`，不能伪称源码回滚。`retired_host_tasks`、`backup_host_review`记录实际范围。DryRun仅检验任务契约并列出待核对宿主，不请求退出；DryRun通过不保证运行中宿主可以安全退役。源码校验专用的`install=False`模式不检查本机宿主，不能冒充完整升级。宿主存在并不证明执行器或全局互斥锁被占用；须分别读取原归属和租约证据。

开发者由AI执行`unittest discover`、`tests/run_offline_policies.py`、干净包`verify_release.py`、升级预演/真实升级及自己的真实CAD样本。CI运行离线和无CAD宿主契约；Session0不能启动交互宿主时显式跳过，不能称为通过。真实CAD、离线夹具、跨机与真人WorkBuddy结论分别记录。普通用户无需配置专门测试MCP、输入命令或收集散落日志。

## alpha.16 旧工具与受管任务交接

prepare先完成参数与路径校验，再检查旧工具状态。仅本宿主保留的Popen、成功握手、无队列/待答/隔离请求、idle且派生字段一致的日志可自动交接；有已派发请求时还须核对日志owner及executor身份。向这个子进程发送EOF并确认退出后才替换Bridge，保留交接收据、历史日志和已有CAD副本，不调用CAD退出或恢复。未完成受管任务不走此交接；其他进程、未知日志和未确认退出仍阻断，不创建新任务。

get_recovery_state.session_admission是离线观察：idle只表示上次请求结束，不证明姿态，也不允许已使用的连接换PID。STARTUP_SELECTION_NOT_ALLOWED附连接使用、待答及隔离原因；读取原连接时省略solidworks_pid，不以auto重置活连接。仅历史idle日志不证明持有旧执行器，不自动标记为升级残留或删除。

齿轮任务motion_parameters.requested_minimum_travel保留请求值0；signed_target_travel_deg表达带方向目标。verification_criterion为完整带符号输入波形与外齿轮比例，input_waveform_tolerance_deg=0.1、external_ratio_tolerance_deg=0.0001，不以95%门槛验证。普通motion任务的minimum_travel语义不变。

get_job要求原样32位小写十六进制：格式错为INVALID_JOB_ID，格式有效但本安装记录不存在为JOB_NOT_FOUND，存在但不可核验为JOB_RECORD_INVALID。均不改写标识、不自动重放任务；缺少旧版本原始响应时不声称已定位job_前缀的生成来源。


## alpha.17 普通两轴外齿轮推荐与补配合

`prepare_mechanism_task(task_kind="external_gear_pair")`复用正式30工具入口。初始请求限旋转60rpm、2秒、整数5–120fps，minimum_travel=0，须帧对齐及至少10间隔；补齐方案可另行明确推荐精确原生子集采样率（本例50fps），必须在执行前确认。读取隔离副本的设计属性、原生圆柱材料轴线、固定支承及既有配合，生成角色、两侧刚性组与传动比建议，不从孔径/齿轮外径推断分度圆。明确齿数、相同零件配置、圆周阵列建议与开发试算权重分别标注来源；后两者不得冒充实测齿数。外齿轮假设、角色、比例和具体修改始终需要方案授权。

`plan_mechanism_task`可用四个`input/output_shaft/gear_hint`消除名称歧义，用户无需提供实体ID；比例参数`gear_ratio_numerator/denominator`同时留0采用推荐，同时正值为显式覆盖。缺少比例保留任务并返回机械澄清，不排队写入。高倍率为避免采样混叠需降低试算转速时，方案明确原请求、建议值与原因，确认后才使用建议值。额外角色/比例选项不得在其他任务中被静默忽略。

本轮要求不超过128个已解析、隔离的顶层零件，两侧组各最多6件，无未归属浮动件；支承必须固定并有同轴圆柱参考。可用齿轮自身轴线作为一体齿轮轴。plan逐项列出新增、复用、同轴旋转锁修改；支承复用可核验的健康同轴及轴向距离/重合；组内已有刚性锁定复用，若只有健康同轴/轴向关系，方案明确列出原特征名称和ID，确认后在当前配置保留压缩，新增一项刚性连接。不以LockRotation属性回读代替实际跟转证明；未知关系拒绝自动改写，不删除原配合。默认恢复会还原原压缩状态，保留成果则原特征以压缩状态一并保存。解除固定只限确认的两侧成员；装配前后0.01mm/1e-6rad预算、非目标固定状态与姿态必须通过。新齿轮关系只加一项，已有匹配比例关系复用；模型、引用或签名变动使旧方案失效。

execute要求confirmed与scope_confirmed，令牌仅消费一次。创建单输入马达，两次独立求解，核对每帧输入目标、输出反向比例、两侧刚性跟转、材料轴线的径向/倾斜/轴向稳定、固定件不动及重复性；输出带符号转角CSV。结果不证明齿形匹配、齿面无穿透、接触力或完整自由度正确。默认finish恢复导入检查点，keep_result仅保留本次验证的副本。原减速器若Toolbox将零件重定向到隔离目录外，仍按外部引用保护拒绝；开发对照不等于原装配已通过。

## 令牌输入纠正与长任务观察（alpha.18）

`task_plan_token_readback_required_no_write_retry`：PLAN_TOKEN_MISMATCH不等于方案失效。只有同步拒绝携带`current_plan_still_valid=true`、`execution_consumed=false`时，当前方案未消费；AI先get_mechanism_task读回当前令牌，核对同一任务、具体方案和已有明确授权后才可提交。不猜测令牌、不自动重试；方案/授权改变仍须重新确认。已消费优先返回TASK_ALREADY_EXECUTED，无有效方案返回TASK_NOT_READY_FOR_EXECUTION。未知归属/原生结果仍保留现场，不能借纠错路径重放。

`round_index/round_total`表示一项任务内部的独立求解轮次，并非正反方向两项任务。`progress`保留当前operation/run_id、stage_started_at、stage_elapsed_s、heartbeat_at、last_native_update_at与native_update_age_s；后台只读本次执行器进度文件，不新增COM调用。只有capture_solver_poses阶段可披露局部sampling_fraction；overall_fraction及estimated_remaining_s无可靠依据时为null。心跳不证明原生调用有进展，文件长时间无变化也不自动判定挂起、取消、结束进程或重试写入。整项verification只有全部独立求解、审计和重复性通过后才能标记verified；第一轮原生返回不是整个任务成功。

progress.stage_source区分task_owner_stage、task_verification、executor_progress_file及owner_wait_heartbeat_only。切换到审计或收尾时，不把上一阶段原生观察标成当前原生进展。verification_passed表示完整运动审计结论；native_completion_proven_by_observer固定为false，观察线程不能独立证明原生调用完成，两字段不可混用。

## 齿轮导入健康与静止侧声明（alpha.19）

仅受管external_gear_pair使用专用空实例保名导入；重复依赖文件名拒绝，不覆盖。Toolbox默认搜索设置在原生调用finally中恢复核验；只移除已核验副本的Toolbox标记，不更改原文件和全局库。全部实际加载文档须属于副本。普通重建失败时最多一次ForceRebuild3(false)，保存前核对全部姿态（最大变换系数差不超过1e-7）、固定标志、原生配合参数与组件绑定、算例设置以及源文件哈希。持久参考重建变化单列记录，不冒充同字节参考身份。无法证明时保留错误，不反复重建；成功不等于运动或接触通过。

原导入预检的重建、特征、解析错误优先MODEL_PREFLIGHT_FAILED；只有ALL_COMPONENTS_FIXED可作为后续显式解除固定的准备输入，不能借此忽略其他错误。完整分类工件区分fixed_component与IComponent2.GetConstrainedStatus，remaining_DOF未知保留null，不从同轴配合数量推断实际自由度。

静止侧范围阻断保留EXTERNAL_GEAR_SCOPE_UNSUPPORTED，唯一两轴组合的该码不被EXTERNAL_GEAR_SELECTION_REQUIRED覆盖。发现阶段进入scope_review_required并保存scope_review；plan可在该阶段接收stationary_component_hints，仅允许完整、唯一匹配的名称，不模糊补全，不与转子组交叉，不忽略未声明的轴系外浮动件。声明只形成待确认方案，execute仍需要当前令牌、confirmed及scope_confirmed，逐项固定动作列入原生actions，受同一回滚及全组件轨迹审核保护。

## 通用装配约束检查与配合补齐——减速器首例

目标是检查、复用并补齐必要配合，不能以批量固定附件代替配合补齐。通用分析、分组意图和约束补足规划与齿轮机构适配分离；通用层允许任意命名运动组，不写死减速器组件名称、数量或齿轮拓扑。首个执行适配仍限已声明范围的两轴外齿轮。

inspect_model(full)的assembly_constraint_review来自本次原生检查响应的离线计算，并在持久化终态响应之前绑定完整证据工件与哈希；components模式不扫描配合。分析或工件写入失败保留原生检查结果，不把它变成COM故障，不自动重查CAD。未加载、压缩、SpeedPak或子装配不宣告完整。

局部线性化分析只处理已观察健康且未压缩的受支持配合。相同配合数量不代表独立约束数，线性相关也不证明某项原生配合可删除。IsFixed、GetConstrainedStatus、设计意图、分析中的局部秩和真实运动结论分别记录。原生阵列依赖不等同于刚性关系；阵列实例不因缺少直接配合就单独加约束。锥面轴线和基准轴仅增加只读证据，不暗中注册或改绑为可创建的普通面参考。

plan_mechanism_task的assembly_intent仅用于external_gear_pair，包含完整、精确、不交叉的stationary/input/output名称分组，由AI根据用户机械意图填入；不得与stationary_component_hints的固定简化语义混用。组归属不是已有刚性证明，也不是写入授权。规划按受支持约束模型选择独立补充，不声称已求得全局最少配合数。无法补齐时整项不写入。

补齐模式保留原配合与压缩状态，保留静止侧原固定标志。已有旋转副先补必要的方向约束；完全没有配合且非阵列实例的种子件可用单项刚性配合连接声明组，不固定到世界坐标。基准面采用组件上下文持久引用，AddMate5前核对原生选择数量、类型及组件归属；不直接把失去组件归属的IRefPlane传入CreateMate。

若采用当前保存姿态建立新运动初态，完整方案须明确说明在试验副本舍弃非零历史算例，并明确切到已核验的模型标签创建模型级补充配合，原文件及原检查点保留；这不是旧算例归零或缓存重建通过。仅在完整文件检查点的原生恢复、重开、全部姿态、固定标志、旧配合参数和算例状态均验证后进入事务。新增配合逐项核对健康和全部姿态，旧配合参数/绑定/压缩状态不得改变。RPC等未知原生异常停止再次派发恢复写入，保留现场；已知失败才按检查点恢复。

执行仍需一次性令牌和具体方案确认；补齐完成不等于运动通过。整机运动须另由两次独立求解、全组件轨迹、传动比、组内相对运动及静止组审核认证，并验证收尾与再次执行。该节是alpha.20的受限执行契约，实际交付结论以冻结验收记录为准；不得回写为alpha.19已有能力或扩大为任意装配已通过。

新建Motion算例前后必须保留当前配合ID、启用/压缩状态及全部初始姿态；算例局部配合不能通过盲目解除压缩移植到另一算例。发现差异返回STUDY_CONSTRAINT_STATE_UNVERIFIED，不开始求解；仅已知失败执行检查点回退，原生COM异常返回STUDY_CREATION_NATIVE_UNKNOWN并保留现场。正式齿轮任务在求解前另将完整配合状态与补齐成果逐项比较。完整inspect_model查询采用原生批处理并报告分段计时，计时边界明确排除作用域退出及传输序列化。

补齐方案可携带native_grid_recommendation：依据已读取的高帧率历史，显式推荐其整数约数作为采样帧率，并在一次性确认前解释请求/推荐采样率与原生输出率的区别。仅受管补齐任务按明确列出该规则的已确认方案启用exact_grid_or_exact_native_subset；普通低层调用默认exact_grid_only。可接受的密集原生网格必须完整、均匀、有限、严格递增，原生帧率为请求采样率整数倍，全部采样时间在原生数组中以原1e-7秒门限匹配；不插值、不近邻取整。time-axis.json保留完整native_time_s、selected_native_indices、selected_time_s和诊断。output_fps在该显式模式下表示实际采集的姿态帧率，原生求解帧率另见solver_settings_after_calculate。冻结回放仅沿用原成功记录绑定的规则；任何缺点、错点、姿态或恢复失败仍拒绝。

补齐模式的支承测量可使用IsFixed=false且由约束保持静止的参考件：须以完整当前采样轨迹逐帧核验1e-7m/1e-6rad静止容差，并记录reference_stationarity_evidence；声明或名称本身不构成证据，不改写固定标志。参考件实际移动、归入转动组或缺采样均拒绝。旧圆边测试卡默认准入保持固定参考要求。


## alpha.21 孤儿记录的异常归档

`get_mechanism_task`在原owner丢失时只读返回`orphan_review`，保持持久失败原文，并用`error_context/historical_errors`说明当前查询成功、错误来自历史任务。时间字段仅标注原记录更新时间，不伪造错误产生时刻。缺失或损坏证据仍返回可读的阻断条件；不能据`native_stage=restored`自动迁移为通过。

完整恢复收尾仍走既有严格收据核对。没有完整收据时，须明确授权`close_unrestored=true, keep_result=false`；按PID及创建身份逐一确认原owner、CAD和执行器均已退出或PID已复用，并核对同模型归属、原日志PID绑定及当前门禁空闲。任何仍存活或身份未知的资源、启动中缺失身份、日志不匹配或门禁占用均拒绝。只有明确未启动原生资源且历史干净的任务才允许仅核对owner退出。

全部资源已结束后，日志即使保留active/unknown/recovery_required，也不要求死亡进程回写idle；日志不修改，失败、待处理请求和已执行标志均保留。只关闭元数据并撤销旧令牌，`phase=closed_unverified`、`restoration_status=not_verified`、`previous_task_passed=false`，不调用CAD、恢复、保存或结束进程。源文件变化单独记录为`closed_source_changed`，不能抹掉资源退出事实或宣告原任务通过。新任务必须使用新副本、方案和明确授权。

`get_mechanism_task(collect_evidence=true)`自动采集绑定原任务的外置运行日志和只读资源观测；不借用当前主安装日志，不把诊断采集当成原子原生审计。旧宿主不能热更新；更新前的活动或未知现场继续受保护。


## alpha.22 两轴保存初态与历史归零的分离

external_gear_pair的initial_state=saved表示采用导入保存姿态建立新的运动。普通stationary_component_hints分支与assembly_intent补齐分支共用已核验的保存态准备：只读预览列出initial_state_preparation.nonzero_copy_studies_to_remove；确认后先创建内部检查点、完整恢复重开核对组件姿态、固定标志、原配合参数和所有算例状态，再仅在副本移除列出的非零历史算例并进入核验的模型作用域。未确认不能删除算例、建配合或马达。移除前后的全部姿态与原配合核对失败即拒绝，不以清时钟当作姿态恢复。原文件、原导入检查点及历史证据保留，默认finish恢复原导入状态。

普通分支无非零历史且非补齐模式时，保留既有零时刻检查和检查点探测；任意配合工具的初时刻门禁未放宽。受管任务不转交公共create_model_checkpoint/reset_study_time，不跨模型命名空间或另一执行器。initial_state=study_zero在两轴任务仍拒绝，并提供保留角色、比例、分组后以saved重新只读规划的指引；保存姿态不等于历史算例的零时刻，拒绝不能被解释为已经获准自动改用saved执行。

普通分支也复用补齐分支的精确原生子集采样建议。已知2500fps历史输入在2秒卡上可推荐50fps；方案显示请求30fps与推荐50fps，需确认，不插值、不取最近时间点。未来原生结果网格仍需实际求解审计；推荐不等于兼容证明。低层reset_study_time重建分支的原生健康拒绝仍保留，本修订不声称已修复所有历史零时刻重建失败。

run_user_study主等待预算仍默认为600秒。仅当该预算到期时，当前请求的job映射、run_id及派发后进度时间戳全部匹配，且阶段已经是restore_solve_scope或finalize_solve_evidence，才记录审计并对同一个原请求额外等待最多60秒；不重派发、不重新求解、不替换连接、不改变原生结果与恢复判据。其他阶段、过期或不匹配的进度、不能写入等待审计时不延长。额外等待到期仍返回CAD_TIMEOUT并保留隔离、最终响应查询和禁止重复写入。已经失败的旧任务不会因迟到成功而自动改记通过。额外等待的记录保存在runs/request-waits，原生响应记录保持原样；成功结果可附transport_restoration_wait，明确区分传输等待观测与原生认证。

### 原生时间轴的载体与失败证据

已登记驱动的算例优先以该驱动件的原生面读取结果时间轴，记录native_read_timings.carrier_component/carrier_selection；登记引用无效、驱动件固定/压缩或没有可读面时拒绝，不静默换成附件。无登记驱动的旧算例保持首个活动未固定实体零件的兼容选择，不能因此声称已验证驱动身份。载体选择不改变实际驱动、配合、原生时间数组或严格网格校验，不生成或拼接时间轴。

求解后的引用刷新只重新获取同路径、同配置、同名活动算例，核对成功后才替换当前文档和算例引用；不激活另一个文档或算例来继续。Calculate成功、结果未过期、原生时间轴完整、采样、驱动与恢复校验仍须分别通过。

原生时间轴读取阶段单独报告verify_native_time_axis。读取失败时，若尚无真实time-axis.json则写入verified=false的部分诊断，包含失败时的父/子阶段、载体选择、读取完成状态及原生错误；native_time_s保持null，不用期望网格填充。若真实时间轴已经写入，不覆盖它。错误信封通过time_axis_read_failure保留工件指针，原COM异常类型及HRESULT不因诊断包装改变；工件写入失败也不覆盖首个错误。不自动重试读取、重新求解、改马达或换连接。

## alpha.23：原请求等待与跨层收尾

受管任务后台每次原生调用累计等待上限3600秒；底层CAD_TIMEOUT保留为等待证据，原请求仍活跃时不重派发，心跳持续而不宣称原生推进。严格绑定迟到原响应、原owner、参数及保留的进程句柄，恢复状态已核对才能返回原执行栈，继续原验证。两轮完成并审计后才verified。等待上限后任务不继续原执行栈；迟到结果仅可使原连接允许正常恢复收尾，任务标记incomplete_after_late_response，历史超时和不完整验证保留。低层工具默认预算不变，不自动加速、换连接或提升结果判据。
现役宿主的进度观察使用归属持久记录成功提交后的内存快照，避免Windows轮询读句柄与原子替换争用；当前无调用时不得把旧原请求等待标记作为仍在执行。该观察快照不授予写入或恢复权限，原连接、磁盘日志、请求身份和恢复核验仍为准入依据。
alpha.24：budget_matrix.new_solve仅表示底层创建/求解上限，managed_tasks列出各对话卡实际准入。external_gear_pair请求整数5–120fps（含50），最多60rpm/2秒，须满足现有最小网格及帧对齐；gear_transmission仍限30/60fps。prepare通过不证明原生网格可用；plan可建议精确原生子集，仍须具体方案确认，禁止插值或静默改请求。机械分组校验的missing/unexpected/ambiguous/overlaps由AI读取修正；遗漏不解释为静止，不自动选择重名候选。校验失败保留原任务，不派发后续CAD操作。


alpha.25：范围复核可返回assembly_group_recommendation，含assembly_intent_draft、mechanical_questions及当前证据绑定。支持的局部约束关系和阵列种子只用于推荐；不同组的可达证据冲突、无依据组件和整件轴承不自动归组。AI解释推荐并补齐已有明确意图，必要时集中询问，禁止默认把所有剩余件归静止。规划和执行仍分别需要完整互斥清单与具体方案授权，未知归属不部分派发。

外齿轮推荐复用完整原生survey的组件/配合/姿态作为恢复对照，跳过重复full inspect；预检失败或survey不完整仍保留原独立检查。求解后从采样到名称身份核验、总览和驱动读取共用局部CommandInProgress批处理；嵌套读取保留true，在finally恢复调用前原值，范围不跨Calculate、配合创建、原生保存或快照恢复。所有组件、逐帧姿态、持久身份解析及恢复检查继续执行，不跨请求缓存。总耗时包含进入和退出批处理，不以阶段耗时转移声称提速。
# 通用基础连接任务

`prepare_mechanism_task(task_kind="assembly_constraints")` 创建隔离副本并体检。`plan_mechanism_task.connection_intent` 是严格对象列表，默认声明范围1至8项；alpha.33整装配范围见下文：`component_a`、`component_b` 为实例名称线索，`kind` 为 `rigid/revolute/prismatic/cylindrical`，可选 `axis_hint` 装配全局坐标系中的三维非零方向及 `candidate_id`。AI优先采用已有轴线证据；方向本身不能生成材料转轴。不能混用齿轮分组、圆边对齐或马达参数。

原生全约束观察与运动目标冲突时返回 `CONNECTION_GOAL_CONFLICT`，不是要求操作者改工具参数。只读不完整、未知几何、已有锁定配合的移动后端边界均保持可见，不等于无配合。新方案撤销旧令牌；确认仍不授权执行未列出的补充。

补齐后验证小幅允许运动与禁止方向、固定件及原有受支持连接，并逐次核对全部恢复。临时距离试验约束以成果检查点恢复移除，原配合不变，固定标志仅允许具体方案中的解除名单。`verification.declared_scope_passed` 限本次声明的小位移范围；`native_motion_study_solved=false`，不声称全局DOF或完整Motion求解。默认finish恢复导入检查点；明确保留已验证副本才keep_result。


alpha.29旋转允许方向可使用自动选择的临时角度约束：两组件基准面须对已确认转轴具有足够灵敏度，避开0／π分支，参考仍由原生组件选择身份核验。直线允许方向仍可使用临时距离约束；每项之后恢复成果检查点移除临时特征。禁止方向使用原装配移动求解，不添加驱动去制造拒绝。所有转动试验逐项重新载入成果检查点，校验全组件位姿、原配合参数、数量和固定标志；不以反向移动位姿相同推断求解器状态已恢复。没有合适参考时不生成虚构基准，不在遇错后自动切换后端或降低行程要求。大装配恢复成本可很高，调用方查询原任务；前端等待到期不授权重放execute，收尾和成果保存仍须原任务验证完成。


## alpha.32 整组目标与受控解除固定

在已prepare为`assembly_constraints`的任务中，`plan_mechanism_task`可传`rigid_groups`：1至8组严格对象，每组`name`、2至32项完整组件实例名`members`，可选组内`anchor`。不新增MCP工具。可不传`connection_intent`仅规划刚性组；也可与刚性／转动／滑动目标组合，展开后总共最多8项目标、64项新增配合。不能在一个刚性组内声明相对转动或滑动。分组不证明机械意图，AI从用户目标和证据提出建议，必要歧义才集中澄清；未分配组件仍列为unassigned，不推断静止归属。

自动锚点优先已声明运动端，再选保留的原固定件，否则为稳定坐标参考。锚点选择不授权固定它；已受间接关系充分约束的成员不重复加配合，其刚性绑定仍进入每项试验核对。组合后的约束若锁住其他已声明移动目标，预演前拒绝，不能以各局部方案分别可行作为组合可行证明。

`release_fixed_components`为1至16项完整实例名，仅允许解除调查时明确固定、且绑定本次目标或组成员的零件。最后一个原固定参考不得释放，阵列成员和子装配范围不支持。没有传名单而固定状态妨碍已声明运动时，只读返回`fixed_release_review_required`及建议名单，不自动写入、不生成执行令牌。展开超8项返回`group_goal_budget_review_required`，保留完整展开清单，不截断或部分执行。

固定状态变更以`fixed_state_changes`逐项before=true/after=false列入具体方案。plan使用假设解除后的受支持模型做检查，但原生preview仍绑定原调查签名，尚未改变固定状态。execute先建立并验证原检查点，再仅解除名单、重建并独立核对全部固定标志、全组件初态、旧配合、健康和原生状态；移动目标仍全约束则回退，不自动删除、压缩旧配合或关闭锁转。只支持解除固定这一种受控修复。

每项试验恢复成果检查点时保持已确认的结果固定状态；默认finish恢复导入检查点时恢复原始固定状态。`verification.fixed_state_changes_verified`表示成果状态的独立读回核对，`declared_group_bindings_checked_per_trial`为每项试验检查的声明组绑定数；它们都不等于全行程或整机构运动认证。当前泵样本仅验证两组刚性关系，轴仍固定，不据此宣称完整齿轮传动通过。

## alpha.33 整装配组件核对与冻结批次

prepare及只读plan的`assembly_overview`逐项登记完整组件、内部刚性与已观察关节、阵列依赖和未知约束。`accounting_complete`只表示没有遗漏已调查组件，不表示用途已理解、配合已补齐或运动已通过。相同地面固定标志不把互不相关零件合并为一个转子。AI先复用用户已确认的机械目标，必要时集中澄清未知用途。

`completion_scope`仅供`assembly_constraints`，枚举`declared`（默认）和`whole_assembly`。默认保留alpha.32的展开上限。整装配模式每个刚性组可至128名成员、展开合计最多128项目标、512项新增配合；每个组件必须能追溯到具体目标或组绑定，否则在首次原生预演前拒绝，不静默视为静止。参数schema上限不代表默认范围也扩大。观察到的阵列成员仅在完整种子依赖位于同一明确组内时保留并验证，不单独解除固定或加约束。

一次确认绑定全部批次的精确UTF-8载荷哈希及事务ID。每批至多8项目标、64项新增配合，后批签名通过专用原配合签名读取，不使用几何查询游标签名。后批启动前核对前批完整姿态、固定标志及配合参数；跳批、换事务或载荷变更均拒绝。最后一批结束前不运行有界验证。`batch_progress`显示进度，单批写入成功不代表整项任务成功。

所有批次完成后才建立成果检查点并验证全部声明目标、组绑定、已有受支持连接及每次恢复。只有完整通过才能置`verification.whole_assembly_declared_targets_passed=true`。已知写入或验证失败恢复原始导入检查点，包含先前已提交批次；失败原码及整体恢复结论保留。原生状态未知时不重放写入或强行恢复。旧执行令牌不能复用。正常收尾、源文件未变和保留成果分别以实际回执为准，不能从验证通过推断退出或保存成功。

整装配模式下，已明确要求刚性的成员若原生已全约束而受支持数学模型仍有缺口，可保留旧配合、不追加动作，并显式返回`preserved_native_full_constraint_observation=true`、`supported_target_fulfilment_certified=false`；仍须真实有界验证，不能借此放行要求转动或滑动的全约束组件。组内几何参考不足时，只能选同一确认组内已有原生连接邻居，不创建虚构几何，也不凭名称选择机械关系。

首批仍限完整解析的顶层外部零件、单位尺度，普通刚性子装配是独立后续开发范围。未知配合、全局自由度、全行程、传动比波形、接触及力学结果均不由本功能认证。最终验收及发布状态以版本说明为准。

## alpha.34 普通刚性子装配的外部连接

沿用30工具和`assembly_constraints`，新增范围为完整解析的外部刚性子装配。总计最多128个组件节点，包含所有子装配和子件，深度最多8；依赖保名隔离要求同一导入中的文件基名唯一。只对顶层零件或顶层刚性子装配整体规划和写入，内部子件、内部配合及刚性／柔性模式保持原状；不把内部浮动标志自动解释成需要补配合。

`fixed_component`保留顶层上下文的原生`IsFixed`读数；`fixed_flag_observation_scope`为`assembly_root`或`root_context_only`。内部真实固定状态独立放在`parent_document_fixed_component`，从所属子装配文档的顶层组件、匹配的引用配置读取。顶层节点该字段为null，内部节点必须为原生bool；缺失、错配置或无法按完整实例路径／文档／配置对应时拒绝，不把false猜成内部浮动。依据：[官方IsFixed说明](https://help.solidworks.com/2024/english/api/sldworksapi/SolidWorks.Interop.sldworks~SolidWorks.Interop.sldworks.IComponent2~IsFixed.html?format=P&value=)。

约束图不使用后代的顶层上下文标志推断地面固定。所属文档的固定标志只形成子件—父级相对关系；已观察的刚性求解模式形成全部子件随父级的绑定。推荐以顶层刚性体为对象，几何来自真实刚性后代材料，分别记录逻辑目标和实际引用所有者，并核对祖先链及原生选择身份。子件单独配合或解除固定不在本范围，不自动改为柔性来满足新目标。

完整目标覆盖可由明确的顶层刚性体目标向已核验的刚性后代继承。此继承不代表内部配合已补齐，也不证明子装配单独打开或改为柔性后仍具有正确自由度。内部问题需在相应装配文档作用域另行规划，不能将外部连接通过标记为递归内部修复完成。

每批、每项有界试验及恢复核对层级、引用配置、内部固定状态、配合参数及材料引用身份、父子相对姿态。`verification.native_rigid_subassembly_binding_checks`给出额外父子绑定数；每份位姿工件的`fixed_reference_parents`必须匹配原生父级映射，`internal_subassembly_state_unchanged`为执行器内部守卫结论。独立审计另核对保存检查点和收尾后的内部装配／子件文件字节；不要将其误写成逐项独立重算了原生内部配合参数。

首批拒绝柔性、虚拟、压缩、SpeedPak、未解析或不完整层级，以及活动配置与引用配置不一致的内部文档。内部参数先支持重合、同轴、垂直、平行、距离、角度、齿轮和锁定；其他内部配合明确拒绝，不静默丢弃。原有默认8目标／64新增、整装配128目标／512新增、受控解除名单及最少一个原固定根参考等门禁保持。

本机四节点夹具三任务21项已通过，包含同宿主恢复／保留成果两轮及已有一项内部锁定配合的对照。夹具生成实例退出非0另保留为告警；正式MCP三任务CAD／执行器退出0分别记录。完整平面结构五任务424项及跨批失败整体回滚另已通过；发布须通过精确源码资产升级及CI，不据此宣称大部分装配、全局自由度、全行程或接触力学已认证。


## alpha.35 分层范围与内部基础连接

`assembly_constraints`在prepare返回`assembly_layers`。每层的组件数、内部固定数、配合数、配置及刚性状态仅为原生观察，父级刚性随动不证明内部配合充分。AI依据已有机械目标推荐；唯一可选层可直接推荐，名称歧义集中澄清。

`assembly_scope_hint`仅用于plan。首次选择范围时须单独传该参数，不混用外层连接目标；异步进入`selecting_assembly_layer`，返回`constraint_review_ready`后再用内部名称、rigid_groups或connection_intent规划。选择不授权写配合，旧外层确认令牌在范围选择前撤销；内部具体方案仍需确认。一个事务只能绑定一个唯一外部刚性文档及当前匹配配置；不能在活方案中切换范围，也不自动改变刚性／柔性、共享文档其他实例或配置。首批要求完整解析的刚性树及健康原配合，未知冲突不自行删除或压缩。

内部的方向、坐标、`axis_hint`及`axis_global`均以所选装配文档为参考；AI优先解释零件中心线、导向等机械方向，不能把内部XYZ直接当作总装XYZ。明确要求总装方向且坐标关系未核定时先澄清，不猜方向。

登记内层组件、创建全文件检查点并读取对应内层快照后，一并提交检查点与比较帧；随后几何调查即使失败，恢复也不能混用总装快照。`selected_assembly_layer.scope_import_checkpoint_id`明确给出本任务恢复点，`scope_checkpoint_includes_all_import_files`必须为true。非目标层参数／固定、总装全组件姿态和零件文件持续守卫，内部临时试验恢复后另核对总装，最终重建再核对并保存。输入签名变化仍拒绝，附具体变化字段；不重试写入，不以缓存变化为由放松门禁。

默认恢复整棵导入树；保留成果只允许已验证任务，返回原导入总装路径，不能仅把内部文档当作完整交付。下一层可由AI从已保存总装启动新任务继续，不代表跨所有层的一次原子事务。声明目标、小幅验证、未分配层和数学模型缺口分别报告。

收尾遵循现有产品契约：实际资源结束、输入未变与原生退出0分别记录。非0退出保留warning，不称正常0；只有已验证保存成果、源文件未变、执行器退出0、原生关闭及文档清空证据完整、原进程句柄确认结束，才可作为后续只读重开输入。未知、待退出、强制结束、缺少关闭证据或源变化均不能复用为成功成果。


## 分层连续任务（alpha.36）

plan_mechanism_task 增加 assembly_sequence=start/continue/stop，不能混用单层目标参数。start从新总装体检启动，按子文档先于父文档、根文档最后的顺序安排最多32个内部文档。仅处理原有支持范围；不以浮动数判断缺项。每层仍有具体方案和一次性令牌，必须确认后执行；已确认的用途可复用，但新写入授权不由旧令牌继承。finish keep_result=True 核对并保存后，AI通过已关闭任务continue准备绑定成果的下一层，不重放先前写入。原生、执行器和源文件收据未通过时停止。get无CAD调用读取持久序列；客户端重连复用活owner，不从JSON重建COM。前层成果保留、当前层恢复和全局完成分开报告；只有所有受支持层完成才登记该范围，存在拒绝层或目标未覆盖全部组件时不登记all_layers_completed。原输入不改，不实现所有层一次原子回滚。


## alpha.37 只读结构与配合写入分离

`connection_review.mode=readonly_structure`、`write_scope_allowed=false`且`all_mates_sufficient=null`。空候选表示没有开展候选搜索，不表示没有缺配合；`complete=false`保留总体未认证结论。`constraint_structure`给出已冻结组件／层级、当前根文档配合健康、写入阻断及续查入口。原生完整检查可能读取现有配合引用；未进行候选面遍历，不声称完全没有几何读取。

组件和层级每页16行，游标绑定任务和快照。跨任务、错集合、非法页边界、丢失或篡改快照明确拒绝，不访问COM重新生成。`all_structure_pages_completed`不通过单页置真。前端断开再连接保持同一正式宿主及冻结快照；AI累计两类清单的前页，并在检查完成后恢复收尾。不把分页结果用作完整恢复基线；恢复使用保存的全组件位姿、全部原配合及原文件检查点。

同一只读任务的scope选择、几何目标、顺序启动和执行明确拒绝，未派发CAD写入。需要内部补齐时，先finish并单独准备受支持子文档；不自动修改柔性、共享实例、配置或固定状态。已有普通刚性小装配流程保持。没有新增工具、测试服务或用户配置。

`COPY_REFERENCE_REDIRECT_FAILED`保持原错误码，details.reason区分`direct_dependency_outside_traversed_input_set`与`native_replace_returned_false`，并附引用双方路径。前一情况的`source_documents_opened=false`及`native_replace_dispatched=false`描述该失败边，不表示此前没有对其他已关闭副本成功重定向。外部建模引用不是被证明丢失的组件；不以删引用、猜路径或忽略隔离来放行。

只读上限500节点、每页16行；触发条件为预检节点数超过128或原生柔性阻断。保持完整inspect_model结果作为恢复基线，不能用分页压缩字段替代。报告仅认证已捕获的组件／层级清单及当前根文档原生健康观察；子文档递归健康、几何缺项、全局自由度、完整运动均未认证。已有写入仍限128节点及原受支持范围。


## alpha.38 未认证原生配合参考的只读转接

`diagnostics.details.reason=native_mate_reference_identity_unavailable`说明本次写入身份不完整。details指向首次不可读的参考；完整只读检查另保留全部已观察的根文档未解析配合。`reference_object_available`区分参考对象不可读与对象可读但持久字节不可用；不把原生错误计数0解释为引用齐全或可安全写入。

prepare返回`connection_review.mode=readonly_structure`、`write_scope_allowed=false`和`all_mates_sufficient=null`。原始参考诊断在`constraint_structure.native_reference_identity_issue`，同时进入写入阻断清单。组件／层级仍是冻结分页快照，结构完整不代表几何缺项、全局自由度、递归子文档健康或完整运动已认证。只读上限500、写入原128节点及唯一刚性文档边界保持。预演、范围选择、序列启动、执行和保留未经验证成果均拒绝；AI解释已有结果后finish恢复收尾。

低层配合预演、检查点和其他调用仍要求完整身份，返回明确错误后由AI核对证据；没有普遍吞掉异常或自动改引用。相同错误码但其他reason、缺少明确未写入声明、未知原生状态和COM故障继续原失败流程，不进入只读转接。不可读取不是“已证明引用丢失”，没有自动删除、压缩、猜测替换或补冗余配合。


## alpha.39 单次同步快照与读取契约

`ImportMateParameters`和`ProbeWorkingState.MateIdentity`共用字段读取实现；只在单次同步调用内部复用原生配合对象、类型以及按原生组件对象索引的名称。每个新快照独立建立清单和名称表，不按文件路径合并不同实例，不跨请求、写入、配置或重开复用。未知配合类型、对齐、锁旋转、距离、角度、组件绑定、抑制、齿轮比例与方向保持原字段；身份模式仍核验每项持久参考。显式要求计算参考但不返回参考的参数模式也保持原校验。

原生getter失败仍使整个快照失败。持久参考对象或字节为空仍为`CONNECTION_REFERENCE_INVALID`和`native_mate_reference_identity_unavailable`，保留原诊断；只读转接条件不变，不把未观察字段当成已通过。每次扰动前后及恢复后全部原配合、固定状态、数量和姿态检查不删减；检查点恢复路径未改。

冻结的alpha.38读取器仅供已有、显式故障测试开关保护的内部对照入口，不增加公开MCP工具；正常任务调用新读取器。同文档交替读取比较完整JSON字节而非少量字段，另验证一次原生状态变化和恢复后输出。读取器计时和整项任务耗时分开，不能将局部加速比乘到整条链路，也不能把受控缺项开发变体计为独立真实新机构。


## alpha.40 既有耦合的零新增受限验证

原生全约束观察原样保留。仅在完整、健康的当前约束清单中，受支持的滑动目标秩5、参考接地秩6、螺母刚性随动、轴相对接地为转动、恰一条已认证丝杆关系、全部其他非等式仅为已认证安全限位时，允许`coupled_verification_only=true`。丝杆仅解释`RevolutionType=1`的正有限SI每转距离；0.1mm试验对应轴转角不得超过既有1度预算。未知、混合增补、整组／整装配写入、近限位或缺失参数仍拒绝；不将螺旋方程插入受支持线性矩阵，也不自动新建螺旋配合。圆边只作为已存在丝杆参考观察，须已认证整圆和原生持久参考回读；不放开任意边缘／草图写入。

草案可自动区分已有联动，推荐零新增检查；实际plan仍冻结当前原生状态、驱动面、轴线、参考及具体试验。正反允许方向各用0.1mm/s、1秒、30fps临时线性马达；31帧全部组件按材料参考核对方向、位移、丝杆比例、限位、接地和其他受支持连接，位姿仍受5mm／1度封顶。原生返回成功或位移绝对值均不足以判定通过。丝杆带符号关系依据实际观测一致性，不冒充未知设计意图或Reverse枚举语义。禁止方向仍用原生装配移动求解。每个允许方向之后核验原配合参数、数量、固定状态、全部姿态和历史算例状态恢复，再开始下一项。

`linear_allowed_trial_strategy`在此模式明确为临时Motion；`native_motion_study_solved`仅在真实Motion分支通过时为true。`global_DOF_certified`、`whole_travel_certified`继续为false。失败不改换驱动重算，已知状态可恢复；原生未知不得恢复或重试写入。恢复时发生原生崩溃仍是失败，不将早先成功的局部求解升级为整任务通过。

螺旋原生模式、数值、Reverse和Alignment，以及限位最小／最大距离、Flip和Alignment在身份与参数快照中保护。参数模式仅排除限位的可变当前距离；身份模式继续记录当前距离，实际全部位姿门禁保留。非线性参数不可读取返回`CONNECTION_REFERENCE_INVALID`与`native_nonlinear_parameters_unavailable`，不以空值认证签名。完整普通参数、持久参考和健康校验不删减，旧读取对照器保持冻结。额外配合参数／数量／固定／算例状态证据只在内部`verification_details=true`时采集，不增加公开工具或日常批次的重复读取。

局部用途澄清：`plan_mechanism_task(auto_plan=true, connection_intent=[...])` 允许 AI 只补充少量明确的连接用途，复用当前首轮体检的其他建议目标。同一零件对只能出现一次；未澄清连接、未覆盖组件、候选搜索未完成、原生不支持项仍会阻断，不生成执行令牌。不可同时传分组、解除固定、范围或替换已有待确认方案。合并方案仍须原普通规划及原生预演，并确认全部机械目标及精确补项后执行。该能力不依据被删配合 ID，也不证明任意设计意图可自动推断。


alpha.45发布状态：局部用途合并及三类缺项补齐/保存重开通过；完整运动对照7/8，第三套成果反向原生时间轴结果获取断连，失败恢复及资源退出已核对。按用户要求先行预发布，不解除原完整Motion验收要求，不认证任意装配或另机启动问题已修复。


## alpha.47 整机摘要、解析几何快照与方案复核

原30工具保持。assembly_constraints任务可用get_mechanism_task(task_id=..., summary_only=true)读取保存阶段、assembly_brief及assembly_plan_review，summary_only是布尔值；其他任务仍用原get。它不访问CAD，也不执行迟到请求/退出的重新协调；busy或失败时next_action指向完整get读取原请求。摘要不代替当前原生准入、恢复核对或具体方案确认。默认get保持兼容。

snapshot_cursor与draft_cursor、structure_cursor、summary_only、collect_evidence互斥。每个快照游标绑定任务目录、模型、原生调查签名、源文件SHA及集合；只读保存证据，不重建COM、重新调查或撤销令牌。每页最多16行且完整UTF8页不超过8000字节，动态页边界只能向前；末页只说明当前集合后缀，其他集合与此前页仍需累计。篡改/丢失或跨任务游标明确拒绝，不回退重扫CAD。

原生调查另外保存加载、受支持且已隔离组件的圆柱/平面解析几何观察：世界坐标点、方向、半径和面积，最多20000行，截断和非法行明确记录。它不包含任意BRep/草图几何，不注册写入实体，不扩大原每件24圆柱/16平面规划参考预算。geometry_complete_for_captured_scope与planner_reference_geometry_complete独立；观察读全不等于可安全补齐。只读结构范围未增加几何读取。观察无持久参考字符串；完整原生写入参考保留服务端原调查文件。

AI优先读取摘要中的goals、questions和必要候选/组件；用户已说明的用途可复用，只集中澄清真实歧义。需要时再读geometry。归组仍用原group_seeds一次只读推荐与明确用途，不默认固定浮动件。原自动建议上限16目标、8页候选，以及普通整装配128目标/512新增、每原生批8目标/64新增均保持。调查内部仅在同一冻结快照内复用候选图和配对排序，签名/任务变化拒绝；不跨原生修改复用。

具体plan经过原生预演后生成令牌绑定的复核快照：全部目标、逐项动作及SI值/翻转/参考种类和哈希、全部组成员、固定变化。AI累计所有非空复核集合，解释完整机械目标与变更、原约束保留及有限试验范围，取得具体确认后一次execute，由原流程执行内部批次。快照阅读不授权执行，旧owner/关闭任务/消费令牌的复核页标记非当前。默认finish恢复，只有明确要保留已验证成果才keep_result=true。技术阻断、未覆盖组件、搜索或几何不完整继续保留，不能用摘要掩盖。

三个托管工具描述与总说明缩短，分阶段细节由当前任务next_action、具体方案和本契约提供。没有增加网页、测试服务或让用户手填引用ID。

## 双爪连杆的小幅往返

当单层装配体检识别到唯一固定件、直线输入、滑块和两条有支承的夹片支链时，读取 `assembly_brief.opposed_jaws`。有未认证根参考时，仅在固定件侧的圆边与根端缓存参数匹配且原生未报告配合错误或警告时提供提示。缓存不能证明引用身份，不能据此改写配合。只有在只读范围内，单独请求 `auto_plan=true` 可返回此提示，不生成令牌。

结束体检后，用同一装配路径和 `prepare_arguments` 建立直线任务。核对推荐轴和闭合方向，按 `plan_arguments` 单独选择 `candidate_id=opposed-jaws`。初态须为保存的零时刻，平均速度 0.25 mm/s，4 秒、10 fps，默认运动阈值。方向或拓扑不唯一时停止。向用户说明原配合保持不变、试算范围和未确认项，确认后执行。

驱动行程 0.5 mm 后回位。以两夹片前端四分之一区域内侧的实体顶点作测点，检查两侧向内运动、投影间距缩小至少 0.1 mm、回程、支承和铰点。41 帧中任一组件对相对初始重叠体积增加超过 0.01 mm³ 即不保留算例。报告初始重叠，投影间距不代表实体最小间隙。该试算不认证全行程、无干涉、夹持力或全局自由度。

## 缺件定位与就地配合

导入前遇到 `SOURCE_REFERENCE_MISSING` 时，AI 从完整任务错误的 `diagnostics.details` 读取 `missing_references` 和 `referencing_documents`。按磁盘遍历清单统计缺件，最多显示 16 件。直接引用追溯优先检查装配文件，最多检查 32 份文档。检查范围、查询失败数及未检查数单列。所有文件名仅用于定位，不能证明组件在活动配置中未被压缩。遇缺件不自动跳过、重命名或替代零件。先核对原生状态和原任务收尾，再基于完整模型新建任务。

根装配配合组中无法通过 IMate2 读取的 `MateInPlace` 另记于 `in_place_mates`。普通配合数 `mate_count` 保持原口径。体检的 `assembly_brief.in_place_review` 分列就地配合数、两类合计、原生父组件与逐件归属。两种归属均指向同一对实例时可确认其连接对象，不能推断其可旋转、可删除或与普通配合等价。普通配合健康统计不含这些特征。未建模的就地配合不生成写入签名，自动补齐保持只读。核验已有运动副与修改装配关系分开记录。

## 0.4.3-alpha.84 间接定位邻接铰链的只读诊断

对顶层单处保留轴向定位、材料轴线一致且存在半径相符圆柱面、邻接转动副依靠其他连接补足定位的候选，`assembly_brief.concentric_repair` 可返回 `status=review_required`。其中 `suspected_missing_kind` 是疑点，`indirect_neighbor_mate_ids` 指邻接配合，`projected_alignment.offset_mm` 是转轴中心在轴线法平面上到相邻两轴中心连线的距离。共线只描述当前姿态。若保护已有运动时线性约束秩从 5 上升至 6，`affected_joint` 指向首个受影响关节。这些分支不给 `plan_arguments`，不证明死点或全程运动。已有明确用途的独立预演和原生验证仍按原流程操作。

连接草案同时存在转动选项时，仅凭长宽比得到的滑动方向不再设置为首选。仍保留备选和已有约束支持的运动建议。

## 0.4.3-alpha.83 单处铰链同心缺项

在顶层装配完成候选范围读取后，`assembly_brief.concentric_repair` 可返回一对直接参加运动链、已观测到同轴等半径圆柱面的零件。保留已有轴向定位。整处连接缺失还需同类铰链或相邻的转动与垂直导向证据。多个可疑对、不能成链、配合面不匹配等情况不给可执行参数。无建议也不能推断整机完整。

`conditional_preview_available` 仅提供 `plan_mechanism_task` 的 `plan_arguments`。必须先核对纯转动用途及 `indirect_support_effects`，再复核原生预演并取得具体授权。`geometry_complete_for_pair`、`omitted_feature_ids` 表示覆盖边界。互相同轴不能证明设计意图。小幅试验和完整 Motion 的结果分别记录。未新增工具。

## 0.4.3-alpha.82 条件式轴向定位方案

在 assembly_constraints 的准备快照中，读取 assembly_brief.axial_location_review.minimal_repair。仅有轴向缺项候选时才尝试计算。已有同心、直接及有效秩均为 4，且在已识别的关节链内部，才纳入转动铰假设。批次必须保持既有直接转动、滑动关节的相对约束空间。若固定件与有原生根重合约束的支承之间仅有秩 3 的直接约束，因其他支链表现成与候选轴平行的间接滑动，另算整批修复后的相对秩。预计间接滑动消失时，在 indirect_support_effects 中列明受影响组件与对应配合，要求核对静止用途，绝不额外固定该支承。每个目标须新增且仅新增一个独立距离约束。最小性限于给定目标和受支持的当前约束，不承诺几何唯一或全局最优。similar_hinge_evidence_only 表示平行轴、半径与圆柱面面积相似的独立铰链，不能推断设计用途或直接复制该处配合。

conditional_preview_available 时，AI 在核对用途后把 plan_arguments 与 task_id 交给 plan_mechanism_task 做原生预演。actions 按 connection_intent 同序给出当前参考面间距 reference_spacing_mm。omitted_feature_ids 保留未参与约束计算的原生项。若应保留滑移，不可把该连接按转动铰预演。review_required 时读取 reason 及轴向快照，不用部分方案替代整批。体检不签发令牌，不修改模型。执行仍须绑定原生预演、确认及验证。

## 0.4.3-alpha.81 只读关系识别

在 assembly_constraints 的准备阶段，读取 assembly_brief.motion_layout 和快照 motion_members。role_basis 区分现有约束下的支承、已核验根参考约束带来的支承候选、仅有固定标记和仍需复核的组件。support_candidate 不自动获得驱动参考资格。supported_ground_rank 是当前姿态下受支持等式的约束秩，缺失信息和不等式仍需单独检查。

当支承、输入及现有关系能唯一解析，移去支承后的运动组构成树时，motion_branches 按组编号给出从同一分叉点经相同关节类型序列回到支承的无分叉路径。并列输入、未解关系或路径不满足条件时不报告重复支链。

零配合平层装配读取 assembly_brief.mounting_review，沿 snapshot.queries 中的 mounting_hosts 分页取证。以至少三站共线等径、每站两个独立圆柱面及承载件逐孔同轴与厚度中心匹配为限。observed_match 表示所查范围内单个候选，ambiguous 为多解，unmatched 为未发现匹配，incomplete 为证据不全。比较预算超限时丢弃部分结果。几何快照索引不作为写入引用。推荐不触发解固定或配合写入，不扩大预演范围。

## 0.4.3-alpha.80 对置齿板与滑座往返

- 装配规划沿用 whole_assembly、small_planar 和 driven_loop。零配合、两个已分组输出时，可在 release_fixed_components 中指定待释放的齿板而省略其 rigid_groups 成员声明。每个附件至少有三处共线等径安装孔，每处有两个不同的同轴圆柱面引用。按观察到的孔列一一匹配，径差不超过 0.0001 毫米，径向偏差和厚度中心偏差不超过 0.01 毫米。此处仅筛选建议，原生配合公差不变。attachment_review 给出来源及建议。冲突或多解返回 attachment_review_required，无令牌。没有足够证据时仍须明确归属，不能靠省略解除固定。
- 保留整机通过的原生副本后，以其确切路径发起 motion，linear、保存初态、4 秒、10 fps、默认最低行程。plan_mechanism_task 同传 candidate_id、validated_assembly_task_id 和 verify_jaw_cycle=true。speed 按往返平均速率解释，输入总路程上限为 speed × 4 毫米，单程上限为 speed × 2 毫米，须在 0.01 至 10 毫米内。普通单向最低行程判据由本模式的输出门槛代替。方向须为张开方向。不能混用目标开口或四指参数。
- 首版仅支持一排或两排对置等节距齿板，要求附件与相应输出有已验证刚性关系，可依据滑座中心辨认前端，齿板局部坐标轴接近机构轴。读取真实顶点后将同一批局部齿顶点绑定至全程。每排前端开口增量至少 0.1 毫米，两排增量差不超过 0.05 毫米，两边分别运动且前端及整排最小投影间距随张开增大、回程减小。逐帧检查全部声明关系、接地件、50 毫米和 15° 姿态预算及整机回位。
- 先按单程上限的 10%、50%、100% 试算，每档 9 帧，最低 0.01 毫米。碰到原生干涉增量、姿态或投影边界时，可在该档和上个通过档之间再二分两次。只对选定档做完整 41 帧复核。采样干涉采用同一零件对较初态增加超过 0.01 立方毫米的判据。未知原生状态不重放。复核失败不保留算例。
- verification 中 requested_limit_reached 单列是否达到上限，stroke_mm 为最终试算行程，baseline_interference_pairs 为既有干涉对数，measurement_table 提供 CSV 路径和哈希。最终成功仅代表该行程的采样验证。通过后仍需明确 keep_result=true 才保留副本。

## 0.4.3-alpha.79 零配合整机

- 显式整机方案允许最多 128 件解除固定，局部方案仍限 16 件。每件须对应已指定目标或合法组成员。至少保留一个原有接地参考。无归属的解除固定请求返回 `unbound_instances`。顶层方案直接传 `completion_scope=whole_assembly` 和具体目标，`assembly_scope_hint` 只用于选择内部装配层。
- 显式零配合整机可用 `small_translation` 只预测平移。新增 `small_planar` 仅用于 `driven_loop`，要求单层、平行铰轴、单一接地直线输入及明确输出。刚性组按组计算目标位姿。对于原始姿态为单位旋转、原点在轴线上、仅有一项刚性连接的无定向圆套，若完整实体仅有两同轴圆柱与两个环形端面，且面积逐面相符，则保留原始周向姿态，平移到位后再锁定。清单列在 preserved_sleeve_orientations。先按材料圆柱线消歧，求解刚体闭合残差，再以原有严格同轴公差规划。多解、欠约束、缺失边界或超限时停止。未确认设计用途时不把几何拟合计为传动成立。
- 初态平移默认 0.001 mm，最大 0.01 mm。平面模式转角上限 0.01°，原包围盒八个角点位移上限 0.02 mm。微调必须单独取得 `alignment_confirmed`。首次原生预演只检查当前批次。需要预先解除固定时，首批通过哈希绑定后续目标，各批次顺序核对。锁定配合限于该模式的显式刚性目标。
- 平面模式在两方向分别使用 0.05 mm/s、1 s、30 fps 临时直线马达。保留全组件和关节核验。其他闭环模式仍为 0.1 mm/s。临时算例逐次恢复。保留补齐副本与交付持久运动算例分别验收。
- 旧接口启动失败只在受管服务持有本机租约、握手明确报告无可用会话、子进程已退出、未派发请求且无未完成恢复时允许自动交接。仍禁止两个执行器同时改写装配。

## 保留配合的运动试算

装配体检的 assembly_brief.motion_layout 汇总当前支持约束下的组数、关节和疑点。snapshot.queries 的 motion_members 和 motion_links 分页分别保存组成员、支承关系、关节原始归属与世界坐标轴线。group_id 只在该次快照内有效。moving_path_steps 是排除支承后的最少组间连接数，不表示动力方向。轴线正负不确定实际驱动方向。mate_ids 最多列前 16 个，完整数量看 mate_count。

preserve_motion_trial 是独立的只读建议，可与 automatic_plan_available=false 及自动目标超限同时出现。结束体检并核对恢复后，才可从同一输入另建 motion 任务，重新绑定原生轴线并确认。该字段不产生令牌、不声明配合充分或运动通过。已有明确输入优先，禁止因排序覆盖用户的机械用途。输出与行程仍须单独验证。

重开已验证的单层整机成果时，工作行程验证保留原连接目标和额外的刚性组内关系。按组件对去重，规划时检查组件覆盖和原验收数量，每帧核对附加关系。返回字段 `joint_targets`、`additional_group_binding_checks` 和 `checks_per_frame` 分别给出目标数、额外组内检查数和每帧合计。

## 轴向定位与四件闭环复核

`assembly_brief.axial_support_review` 仅在观察到宽度或两基准轴重合时出现。摘要最多四个示例，原生模式 `width_observation` 和几何判读 `axial_support_observation` 随 `mates` 返回。宽度方向是全局单位向量，间隙及轴线上参考点单位为米。只承认健康、激活且原生模式为居中的双平面对或平面对圆柱。宽度证据不作为新增平面重合，未计入可执行约束秩。核实共线的两条重合基准轴提供四个局部约束，不限制轴向移动或绕轴自转，不登记写入实体。

可选的 `loop_review` 只针对当前独立文档内单固定支承的四件组合。四根平行轴最多提示两处，保留一根横向基准轴时最多提示一处平行轴。候选须完成组件对分页，存在唯一已观察材料轴线和对应转动选项，保留原有阻断原因。即使 `axes_observed` 也只表示该环已有四处轴线关系。`geometry_truncated` 标记几何采样不完整，任何情况下均不证明全局唯一、实际缺项或运动成功。没有独立写入授权。

### 居中宽度四杆的局部预演

体检的 `assembly_brief.axial_support_review.loop_review.conditional_preview_available=true` 表示当前任务支持按铰接用途预演。读取 `next_action.arguments` 作为同一任务的 `plan_mechanism_task` 输入，作用域为 `declared`。仅在目标与铰接一致时采用。该建议不表示整机自动方案可用、设计意图已证明或写入已授权。几何缺页、存在另一条共同轴线、非唯一身份、已有更优先路线或受限范围时，不能仅凭疑似缺轴列表自动写入。预演与执行沿用原有原生检查和确认。

## 轴向定位与行程保护

装配体检沿用 assembly_brief.axial_location_review。indirectly_located_count 表示其他约束已提供轴向定位的候选数量。minimal_repair 中 candidate_count 统计需核对的关节数，expected_added_mates 统计预计实际新增项数。shared_axial_effects 逐项列出随其他目标一并定位的关节，不能从 plan_arguments.connection_intent 删去这些验证目标。未确认两端都不需要滑动时不可执行。

protected_slide_count 和 protected_slide_examples 分别记录原生同心及同轴限距支持的滑动保护数量与前 3 个示例。limits_mm 是原生设置范围。冲突目标返回 CONNECTION_GOAL_CONFLICT，原因 active_axial_stroke_requires_preservation，未进入写入。

## 直线运动测量与可选双向探索

普通直线任务的 verification.linear_measurement 单列 signed_net_travel、axial_travel_samples_mm、radial_offset_mm、axis_tilt_deg、spin_signed_deg、spin_peak_abs_deg 和 spin_permitted。位移单位为 mm，角度为度，坐标系为所选参考件。严格平移保留 0.1° 总转角容差。唯一同心导向可用时按轴心测量，guide_feature_id 为子装配内的特征编号。spin_basis 说明许可或拒绝依据，anti_rotation_feature_id 标出识别到的子装配基准面防转平行配合。moving_global_orientation_peak_deg 和 reference_global_orientation_peak_deg 分别是两个组件相对于各自首帧的最大空间姿态差（0–180°），不代表累计转角。仅在明确未锁且无其他防转证据时允许绕轴自转，倾斜上限 0.1°，径向偏移上限 0.01 mm。有限帧不能排除采样间的整周自转。

在 motion、linear、initial_state=saved 的 plan_mechanism_task 传 verification_mode=linear_bidirectional，10–30 个原生采样间隔，每方向 0.005–5 mm。解释正反向与最多四次临时求解后再确认。按请求方向优先，恢复核验后反向。逐帧比较初态已有干涉与新增或增大干涉，命中时每方向最多一次按同一时间网格降速缩程至最后通过点，首帧即碰撞时取首个失败位移的一半，低于 0.005 mm 则停止。证据不足或恢复失败不重试。verification.trials 给出各次原生报告、方向、步长和离散边界，directions 区分请求与缩短行程。只在原两方向均通过时认定目标达成。使用默认 finish 恢复，不允许 keep_result。无连续扫掠、设计极限或接触力结论。

### 直线试算诊断（v0.7.1）

普通直线运动在 get_mechanism_task 的 motion_diagnosis 返回 findings 与 repair_plan。双向试算按方向汇总重复出现的首个异常采样零件对，原始测量、证据及复核建议在 verification.trials[].diagnosis。progress_only 在任务停止忙碌后可读取 motion_findings。诊断不授予写入权限，不自动重试或改变任务成败。

- incomplete_grid 只报告实际停帧和已观测行程。stop_frame_only 仅说明该帧相对初态出现的变化，不能推导首次碰撞点。每次至多列 5 对，余项查原报告。
- anti_rotation_mismatch 需已识别防转配合和超差的相对转角证据。stop_relative_lower_bound 是停帧时两件相对各自首帧姿态角之差的绝对值，扣除舍入余量后作为下界，无符号且不代表累计角度。
- reference_rotation_observed 表示参考件有明显的全局姿态变化，不能独立证明支链错误。protected_frame_drift 只引用受保护组件核对失败的实例、所属基准、首个异常帧和位姿偏差。
- 在明确选择 linear_bidirectional 时，顶层仅有两个零件、参考件固定、另一件浮动、唯一生效配合为两者之间的健康未锁同心且与驱动同向或反向，可按导向轴心测量，允许相对自转。额外配合、锁转、轴向不符或证据不足均沿用严格平移。此项不放宽普通单向任务。

### 装配体打开与失败导入的执行器释放（v0.7.2）

保名隔离导入的进度依次区分 open_registered_copy、open_resolved_assembly 或 open_native_assembly、assembly_open_returned、resolve_import_components 和 inspect_import_components。轮询按最新证据返回，可能略过很快完成的阶段。完整解析选项仅在隔离清单为一个装配体和两个独立零件文件且没有已加载文档时启用。不会重试打开。
同一调用的原生打开阶段持续至少 90 秒时，完整与 progress_only 视图可返回 import_wait。open_returned=false 仅表示暂未观测到返回，不证明进程卡死。导入超时后的托管等待仅在原总预算内为 CAD 退出后的原回执保留最多 8 秒，不放宽进程、日志或待响应检查。
准备阶段失败且原 CAD 已退出时，只有完整的失败导入回执、未完成的隔离登记、双方进程身份和无待处理请求等证据匹配，才允许给本任务执行器发送 EOF。failed_import_cleanup.status=executor_released 表示执行器正常退出，不自动归档。用户确认后仍须通过 finish_mechanism_task(close_unrestored=true) 复核原回执。未能确认退出、活实例、已创建模型和缺失回执都不按此路径解除阻断。
