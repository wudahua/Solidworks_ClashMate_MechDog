"""Public motion-first MCP entry point. All edits target registered copies."""
from __future__ import annotations

import asyncio
import atexit
import json
import math
import re
import os
from pathlib import Path
from typing import Annotated,Literal
from pydantic import BaseModel,ConfigDict,Field,StrictBool,model_validator

class ReassembledMotion(BaseModel):
    model_config=ConfigDict(extra='forbid')
    relative_degrees:float=Field(ge=-6,le=6,allow_inf_nan=False)
    output_component:str=Field(min_length=1,max_length=512)
    output_axis:Literal['x','y','z']
    minimum_signed_mm:float=Field(ge=-50,le=50,allow_inf_nan=False)
    stationary_component:str=Field(min_length=1,max_length=512)

class ConnectionIntent(BaseModel):
    model_config=ConfigDict(extra='forbid')
    component_a:str=Field(min_length=1,max_length=512)
    component_b:str=Field(min_length=1,max_length=512)
    kind:Literal['rigid','revolute','prismatic','cylindrical']
    axis_hint:list[float]|None=Field(default=None,min_length=3,max_length=3)
    candidate_id:str=Field(default='',max_length=40)

class PartMaterialAssignment(BaseModel):
    model_config=ConfigDict(extra='forbid')
    part_file:str=Field(min_length=1,max_length=255)
    configuration:str=Field(min_length=1,max_length=256)
    database:str=Field(min_length=1,max_length=255)
    material:str=Field(min_length=1,max_length=256)

class ScissorRebuild(BaseModel):
    model_config=ConfigDict(extra='forbid')
    hinge_mates:list[str]
    rail_mates:list[str]
    planar_components:list[str]
    rigid_followers:dict[str,str]
    hinge_axis:list[float]=Field(min_length=3,max_length=3)

    @model_validator(mode='after')
    def check_joint_plan(self):
        if not all(-1<=x<=1 for x in self.hinge_axis) or abs(sum(x*x for x in self.hinge_axis)-1)>1e-6:
            raise ValueError('hinge_axis_must_be_a_unit_vector')
        joints=self.hinge_mates+self.rail_mates
        if not joints or len(set(joints))!=len(joints) or len(set(self.planar_components))!=len(self.planar_components):
            raise ValueError('reconstruction_requires_unique_joints_and_planar_components')
        if any(follower==leader or leader in self.rigid_followers for follower,leader in self.rigid_followers.items()):
            raise ValueError('rigid_followers_must_use_independent_anchors')
        return self

class ScissorLiftRequest(BaseModel):
    model_config=ConfigDict(extra='forbid')
    assembly_path:str=Field(min_length=1)
    platform:str=''
    base:str=''
    up:list[float]=Field(default_factory=lambda:[0,1,0],min_length=3,max_length=3)
    upper_mm:float=Field(default=0,ge=0,le=500000)
    lower_mm:float=Field(default=0,ge=0,le=500000)
    actuator_mate:str=''
    actuator_moving:str=''
    actuator_relative:str=''
    reconstruction:ScissorRebuild|None=None
    ground_instances:list[str]=Field(default_factory=list)
    release_mates:list[str]=Field(default_factory=list)

    @model_validator(mode='after')
    def check_lift_request(self):
        if abs(sum(x*x for x in self.up)-1)>1e-6 or not all(-1<=x<=1 for x in self.up):
            raise ValueError('lift_direction_must_be_a_unit_vector')
        if not any((self.platform,self.base,self.upper_mm,self.lower_mm,self.reconstruction,
                    self.release_mates,self.ground_instances,self.actuator_mate,self.actuator_moving,self.actuator_relative)):
            return self
        if not self.platform or not self.base or self.platform==self.base or self.upper_mm+self.lower_mm<=0:
            raise ValueError('distinct_platform_base_and_positive_stroke_required')
        if (bool(self.actuator_mate or self.actuator_relative)!=bool(self.actuator_moving)
                or self.actuator_mate and self.actuator_relative
                or self.actuator_relative and self.actuator_relative==self.actuator_moving):
            raise ValueError('actuator_mate_and_moving_component_required_together')
        if self.reconstruction and (self.ground_instances or self.release_mates or self.actuator_relative
                or self.actuator_mate and self.actuator_mate not in self.reconstruction.hinge_mates):
            raise ValueError('reconstruction_requires_joint_based_actuator_and_no_legacy_edits')
        return self

class RadialSlotRequest(BaseModel):
    model_config=ConfigDict(extra='forbid')
    assembly_path:str=Field(min_length=1)
    pinion:str=Field(min_length=1)
    cam:str=Field(min_length=1)
    support:str=Field(min_length=1)
    rods:list[str]=Field(min_length=2,max_length=24)
    pinion_angle_deg:float=Field(default=60,ge=-170,le=170)

class MateChangeIntent(BaseModel):
    model_config=ConfigDict(extra='forbid')
    native_feature_id:int=Field(gt=0)
    suppressed:StrictBool|None=None
    lock_rotation:StrictBool|None=None

    @model_validator(mode='after')
    def check_action(self):
        if len(self.model_fields_set & {'suppressed','lock_rotation'}) != 1 or (self.suppressed is None and self.lock_rotation is None):
            raise ValueError('exactly_one_boolean_mate_change_required')
        return self

class ComponentSetupIntent(BaseModel):
    model_config=ConfigDict(extra='forbid')
    ground_component_id:str=Field(default='',pattern=r'^(?:component_[a-f0-9]{24})?$')
    flexible_subassembly_ids:list[Annotated[str,Field(pattern=r'^component_[a-f0-9]{24}$')]]=Field(default_factory=list,max_length=16)

    @model_validator(mode='after')
    def check_targets(self):
        ids=self.flexible_subassembly_ids
        if (not (self.ground_component_id or ids) or self.ground_component_id in ids
                or len(set(ids))!=len(ids)):
            raise ValueError('component_setup_requires_distinct_targets')
        return self

class RigidGroupIntent(BaseModel):
    model_config=ConfigDict(extra='forbid')
    name:str=Field(min_length=1,max_length=64)
    members:list[str]=Field(min_length=2,max_length=128)
    anchor:str=Field(default='',max_length=512)

class CoaxialMemberIntent(BaseModel):
    model_config=ConfigDict(extra='forbid')
    component:str=Field(min_length=1,max_length=512)
    axial:Literal['free','located']

class CoaxialGroupIntent(BaseModel):
    model_config=ConfigDict(extra='forbid')
    name:str=Field(min_length=1,max_length=64)
    axis_component:str=Field(min_length=1,max_length=512)
    members:list[CoaxialMemberIntent]=Field(min_length=2,max_length=16)
    axis_hint:list[float]|None=Field(default=None,min_length=3,max_length=3)
    axis_point_hint_m:list[float]|None=Field(default=None,min_length=3,max_length=3)

from sw_mcp.validation import StrictMCPServer, InputRefusal, refuse, packed
from sw_mcp.errors import operational_error
from sw_mcp.task_errors import task_failure
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, TextContent
from sw_mcp.bridge import Bridge, CadError
from sw_mcp.jobs import Jobs
from sw_mcp.native_grid import GridAdmissionError, require_grid
from sw_mcp.artifacts import Artifacts, ArtifactError

ROOT = Path(__file__).resolve().parent
bridge = Bridge(ROOT)
jobs = Jobs(bridge, ROOT)
artifacts = Artifacts(ROOT)
atexit.register(bridge.close)
mcp = StrictMCPServer("SolidWorks ClashMate MechDog", version="0.7.1", instructions='日常只用AI对话和现有30个MCP工具。先get_mechanism_task找回任务，无任务再prepare；任务期间按next_action读取、规划、确认、执行和finish，收尾后再开始下一轮。装配任务默认get读紧凑当前状态及assembly_brief，full_record=true读原文；summary_only=true仅保存摘要、不协调原请求。按snapshot.queries只读已保存组件、几何、候选、目标和集中问题，不让用户逐面选引用或抄ID。分页保留所有集合待办；未完整搜索、几何截断、未知用途与不支持项不能说成配合完善。复用用户已明确用途；需要时一次说明各运动组及必要改动，取得具体方案授权。只需运动时先核对preserve_motion_trial，读取motion_members与motion_links，建议不等于授权。零配合先读mounting_hosts附件候选及mechanical_groups几何建议，固定标记不能证明机架，motion_branches仅指同结构路径，按组复用或澄清用途；同轴不证明刚性。已明确完整连接、主直线输入和输出的闭环优先评估driven_loop，不把独立逐关节试验当唯一整机路线。整机completion_scope=whole_assembly一次确认后内部自动分批；不会批量固定未分配零件。方案复核快照与当前令牌绑定，读取全部非空集合后再解释和确认执行。只读结构仍受原写入门禁。需接地或柔性化时，AI依据明确机械用途和组件快照，单独提交component_setup，经确认后在副本执行并核对重开。motion支持旋转/直线；external_gear_pair为两平行轴比例联动，不认证齿面接触或受力。小幅配合试验不等于完整Motion。名称/轴线歧义用机械用途澄清，几何排名不证明设计意图。未知、超时或断连只读取原任务和恢复记录，不重放写入、强制清理或重建COM；已明确未导入的创建失败按任务指引安全收尾。默认finish恢复导入检查点；仅用户明确要保留已验证副本时keep_result=true。旧owner丢失须资源身份/退出证据及明确同意才异常归档，不能冒充恢复通过。低层工具需要时仍先import副本，再体检/查询/预演/确认写入；几何续查保留兄弟队列。所有结果区分本机/跨机、快照/当前原生、有限试验/全行程；失败证据保留。')

_task_engine=None
_formal_engine=None

async def dialogue_call(method,*args,**kwargs):
    if _task_engine is None:return packed({'ok':False,'error':task_failure('HOST_CONTEXT_REQUIRED','请通过正式motion_server.py入口运行；任务不在短连接进程内执行。')},True)
    if method in {'plan','execute','finish'} and args[0] not in _task_engine.tasks:
        return packed({'ok':False,'error':task_failure('TASK_NOT_IN_CURRENT_SERVER','没有该任务记录；AI先查询已有任务，不猜测或重建写入。')},True)
    try:return packed({'ok':True,'result':await asyncio.to_thread(getattr(_task_engine,method),*args,**kwargs)})
    except Exception as error:
        if not hasattr(error,'code'):raise
        return packed({'ok':False,'error':task_failure(error.code,str(error),getattr(error,'diagnostics',None),
            task_id=args[0] if method in {'plan','execute','finish','get'} and args else '')},True)

@mcp.tool()
async def prepare_mechanism_task(assembly_path:str,moving_component_hint:str='',reference_component_hint:str='',
        task_kind:Literal['motion','concentric','gear_transmission','external_gear_pair','assembly_constraints']='motion',motion:Literal['rotary','linear']='rotary',speed:float=12,
        duration_s:float=1,output_fps:int=30,reverse_direction:bool=False,minimum_travel:float=0):
    '创建一个受管任务并调查隔离副本，原文件不改。先用get_mechanism_task查找已有任务，避免重复prepare。装配检查用assembly_constraints；旋转/直线用motion；普通两轴外齿轮用external_gear_pair，泵模板用gear_transmission。读取返回的阶段、推荐和next_action，仅机械歧义集中澄清。未知原生状态不重试写入或更换实例。'
    return await dialogue_call('prepare',assembly_path,moving_component_hint,reference_component_hint,task_kind,motion,
                               speed,duration_s,output_fps,reverse_direction,minimum_travel)

@mcp.tool()
async def get_mechanism_task(task_id:str='',collect_evidence:bool=False,draft_cursor:str='',structure_cursor:str='',snapshot_cursor:str='',summary_only:bool=False,full_record:bool=False,progress_only:bool=False,snapshot_page_size:int|None=Field(default=None,ge=1,le=100)):
    '不传ID查找任务。progress_only=true配合task_id用于轮询阶段、耗时和原生观测；任务停止时再用默认查询核对结果和恢复。装配任务默认协调原请求后返回当前状态；full_record=true读取完整记录。summary_only=true只读保存摘要，适用于所有受管任务。snapshot_cursor读组件、候选、几何、问题或具体方案分页；累计各集合全部页。snapshot_page_size可在首页指定1至100，按返回游标续查。collect_evidence=true打包已有证据。各视图互斥。'
    if snapshot_page_size is not None and not snapshot_cursor:
        return packed({'ok':False,'error':task_failure('CONNECTION_INTENT_INVALID','snapshot_page_size须与快照游标一起使用。')},True)
    if progress_only:
        if not task_id or any((collect_evidence,draft_cursor,structure_cursor,snapshot_cursor,summary_only,full_record)):
            return packed({'ok':False,'error':task_failure('CONNECTION_INTENT_INVALID','进度查询需要task_id，且不能混用摘要、分页或证据收集。')},True)
        return await dialogue_call('get',task_id,progress_only=True)
    if full_record and (collect_evidence or draft_cursor or structure_cursor or snapshot_cursor or summary_only):
        return packed({'ok':False,'error':task_failure('CONNECTION_INTENT_INVALID','full_record不能混用摘要、证据收集或分页。')},True)
    if snapshot_cursor or summary_only:
        if collect_evidence or draft_cursor or structure_cursor or (snapshot_cursor and summary_only) or not task_id:
            return packed({'ok':False,'error':task_failure('CONNECTION_INTENT_INVALID','装配摘要/快照需要task_id且不能混用证据收集或其他分页。')},True)
        options={} if snapshot_page_size is None else {'snapshot_page_size':snapshot_page_size}
        return await dialogue_call('get',task_id,snapshot_cursor=snapshot_cursor,summary_only=summary_only,**options)
    if structure_cursor:
        if collect_evidence or draft_cursor or not task_id:return packed({'ok':False,'error':task_failure('CONNECTION_INTENT_INVALID','结构分页需要task_id，且不与草案游标或证据收集混用。')},True)
        return await dialogue_call('get',task_id,structure_cursor=structure_cursor)
    if draft_cursor:
        if collect_evidence or not task_id:return packed({'ok':False,'error':task_failure('CONNECTION_INTENT_INVALID','草案续查需要task_id，且不能与collect_evidence混用。')},True)
        return await dialogue_call('get',task_id,draft_cursor=draft_cursor)
    if collect_evidence:
        from sw_mcp.conversation.evidence_bundle import collect
        if _task_engine is None:return packed({'ok':False,'error':task_failure('HOST_CONTEXT_REQUIRED','任务工作目录未初始化。')},True)
        try:return packed({'ok':True,'result':await asyncio.to_thread(collect,_task_engine.work,task_id)})
        except Exception as error:
            if not hasattr(error,'code'):raise
            return packed({'ok':False,'error':task_failure(error.code,str(error),getattr(error,'diagnostics',None))},True)
    return await dialogue_call('get',task_id,compact=not full_record)

@mcp.tool()
async def plan_mechanism_task(task_id:str,candidate_id:str='',moving_component_hint:str='',reference_component_hint:str='',initial_state:Literal['saved','study_zero']='saved',alignment_mode:Literal['strict','small_translation','small_planar']='strict',
    gear_ratio_numerator:float=0,gear_ratio_denominator:float=0,input_shaft_hint:str='',output_shaft_hint:str='',input_gear_hint:str='',output_gear_hint:str='',stationary_component_hints:list[str]|None=None,assembly_intent:dict[str,list[str]]|None=None,connection_intent:list[ConnectionIntent]|None=Field(default=None,min_length=1,max_length=128),
    rigid_groups:list[RigidGroupIntent]|None=Field(default=None,min_length=1,max_length=8),release_fixed_components:list[str]|None=Field(default=None,min_length=1,max_length=128),completion_scope:Literal['declared','whole_assembly']='declared',assembly_scope_hint:str='',assembly_sequence:Literal['','start','continue','stop']='',auto_plan:bool=False,group_seeds:dict[str,list[str]]|None=None,
    verification_mode:Literal['independent_joint_trials','driven_loop','linear_bidirectional']=Field(default='independent_joint_trials',description='linear_bidirectional 仅用于已保存初态的直线运动，10至30个时间间隔。授权后从同一初态正反各试算一次，全帧检查相对初态的新增或增大干涉。命中干涉时每方向最多一次缩程复查。仅测量并恢复，不保留试算马达。'),output_component_hints:list[str]|None=Field(default=None,min_length=1,max_length=16),initial_translation_limit_mm:float=Field(default=.001,gt=0,le=.01),validated_assembly_task_id:str=Field(default='',pattern=r'^(?:[a-f0-9]{32})?$'),mate_changes:list[MateChangeIntent]|None=Field(default=None,min_length=1,max_length=16),
    target_openings_mm:list[float]|None=Field(default=None,min_length=2,max_length=2),aperture_output_hints:list[str]|None=Field(default=None,min_length=4,max_length=4),aperture_tip_end:Literal['axis_min','axis_max']='axis_min',
    coaxial_groups:list[CoaxialGroupIntent]|None=Field(default=None,min_length=1,max_length=16),continue_verified_batch:bool=False,
    material_assignments:list[PartMaterialAssignment]|None=Field(default=None,min_length=1,max_length=64),independentize_mirrors:bool=False,
    component_setup:ComponentSetupIntent|None=Field(default=None,description='独立预演接地和子装配柔性化。AI从装配体检取得顶层实例ID，只在机械意图有歧义时询问。确认前不写入，重开后核验组件状态，运动另行验证。'),
    verify_jaw_cycle:bool=Field(default=False,description='已保留的平面双输出整机可选。与validated_assembly_task_id同传，直线4秒10fps，speed为往返平均速率，单程上限为speed×2毫米。自动识别一至两排齿板，试算张开回位，受限时只保留完整复核通过的较小行程。'),
    reassembled_motion:ReassembledMotion|None=Field(default=None,description='非共享柔性夹具补齐并验证后单独传入。按所选轴有符号相对角度 ±6° 内，指定输出基准点的全局轴、有符号最小位移及静止件。总装方案需另行确认。'),
    drive_recipe_path:str|None=Field(default=None,description='根装配体检单独传入驱动清单绝对路径。clashmate-rotary-replay-v1 使用已有基线临时复算。clashmate-paired-rotary-v1 在平坦装配中使用两个已核对的同心轴与相反角度，核验同步输出和采样干涉后可保留往复算例。')):
    '只规划，不执行。按当前任务next_action和推荐填写，机械歧义集中澄清。体检返回opposed_jaws时，结束体检后按提示另建直线任务，用candidate_id=opposed-jaws规划双爪小幅往返，保留原配合。匹配49组件101配合的四指爪验收样本时，assembly_constraints可单独传candidate_id=four-finger-101，解释方案并确认后执行补配合和开合复验。匹配液压连杆的已验缺项样本时，可单独传candidate_id=hydraulic-cross-layer-hinge，预演移除旧Plot1、补轴向定位并复算原5秒算例。通用四指往复走motion任务，在plan传target_openings_mm和可选的aperture_output_hints。material_assignments随装配体检任务单独规划，按盘点的零件文件和配置选择本机材质库，写入前须明确确认。\n圆柱副cylindrical保留轴向移动及绕轴转动，须使用真实材料轴线。mate_changes可独立规划最多16项已有配合状态变更，每项仅传布尔suppressed或lock_rotation。已有同心的lock_rotation只用于独立改造，执行后核对保存重开和替换ID，运动需另行验证。压缩调整可与显式连接目标合用，declared仅调整目标零件对，跨零件对用whole_assembly。AI从mates快照取身份，按零件对解释后确认。单独传independentize_mirrors=true可在根装配预演镜向实例独立化，核对范围后确认，随后用保留的副本继续补配合。\n装配auto_plan可合并少量connection_intent；whole_assembly最多128目标/512新增，内部8/64分批。group_seeds只读推荐归组；rigid_groups及解除固定须明确用途，未分配件不默认静止。\ndriven_loop仅用于完整平坦基础关节机构：moving/reference_component_hint明确主直线输入和接地参考，output_component_hints明确各输出；正反各0.1mm临时Motion检查所有组件和关节，不承诺每个铰接能独立运动。显式整机可用small_translation预测零配合模型的无旋转微量初态平移，默认预算0.001mm、最高0.01mm。small_planar仅用于零配合平面闭环，保留接地参考，刚性组可用锁定配合，另限0.01度及包围盒角点0.02mm，正反各0.05mm。两者execute另需alignment_confirmed。\n普通linear motion可用validated_assembly_task_id复用已验证并保留的driven_loop整机成果，核对全部原目标；输入最多20mm、组件位移50mm/转角15度，不认证设计全行程或接触力。\ncoaxial_groups声明同一材料轴的两件以上成员，分别保留轴向自由free或轴向定位located，均保留转动；轴有歧义时AI核对材料点。已验证的declared平坦装配可单独调用continue_verified_batch=true复用同一副本；后续仍需新方案及明确确认。\n运动、齿轮初态和分层序列按阶段指引；small_translation和small_planar均另需初态调整确认。核对完整目标、逐项改动、组成员和验证范围后才确认执行。几何和局部秩不证明设计意图、全局自由度或运动通过。'
    options={} if target_openings_mm is None and aperture_output_hints is None and aperture_tip_end=='axis_min' else {
        'target_openings_mm':target_openings_mm,'aperture_output_hints':aperture_output_hints,'aperture_tip_end':aperture_tip_end}
    if coaxial_groups is not None:options['coaxial_groups']=[g.model_dump() for g in coaxial_groups]
    if continue_verified_batch:options['continue_verified_batch']=True
    if material_assignments is not None:options['material_assignments']=[a.model_dump() for a in material_assignments]
    if independentize_mirrors:options['independentize_mirrors']=True
    if component_setup is not None:options['component_setup']=component_setup.model_dump()
    if verify_jaw_cycle:options['verify_jaw_cycle']=True
    if reassembled_motion is not None:options['reassembled_motion']=reassembled_motion.model_dump()
    if drive_recipe_path is not None:options['drive_recipe_path']=drive_recipe_path
    return await dialogue_call('plan',task_id,candidate_id,moving_component_hint,reference_component_hint,initial_state,alignment_mode,
                               gear_ratio_numerator,gear_ratio_denominator,input_shaft_hint,output_shaft_hint,input_gear_hint,output_gear_hint,stationary_component_hints,assembly_intent,
                               [r.model_dump() for r in connection_intent] if connection_intent is not None else None,
                               [r.model_dump() for r in rigid_groups] if rigid_groups is not None else None,release_fixed_components,completion_scope,assembly_scope_hint=assembly_scope_hint,assembly_sequence=assembly_sequence,auto_plan=auto_plan,group_seeds=group_seeds,
                               verification_mode=verification_mode,output_component_hints=output_component_hints,initial_translation_limit_mm=initial_translation_limit_mm,validated_assembly_task_id=validated_assembly_task_id,mate_changes=[r.model_dump(exclude_none=True) for r in mate_changes] if mate_changes is not None else None,**options)

@mcp.tool()
async def execute_mechanism_task(task_id:str,plan_token:str,confirmed:bool=False,scope_confirmed:bool=False,alignment_confirmed:bool=False):
    """明确授权后一次执行方案。small_translation和small_planar必须另外取得初态调整授权并传alignment_confirmed=true。说明平移、转角和零件边界位移预算。整机平面模式检查正反各0.05毫米的主驱动及全部声明关节和输出。圆边卡按原有模式比较配合前后或对齐后两次旋转。token只消费一次；失败/断连不重试写入。"""
    return await dialogue_call('execute',task_id,plan_token,confirmed,scope_confirmed,alignment_confirmed)

@mcp.tool()
async def finish_mechanism_task(task_id:str,close_unrestored:bool=False,keep_result:bool=False):
    """仅关闭本任务自有的隔离 SolidWorks 实例并保留用户桌面原有 SolidWorks 窗口（绝不关闭用户实例）。原CAD已退出且原请求响应、进程创建身份、保留句柄及空闲执行器均核对后，close_unrestored=True可仅发送EOF正常释放本任务执行器并保留副本、按失败归档；不重连COM、不强杀、不声称恢复或任务通过。证据不足则保留现场。默认恢复导入检查点并核对退出；用户明确要求保留成果副本时才keep_result=True，限本次已验证成果，返回装配体路径；driven_loop移除临时验证算例，轨迹单独保留，源文件不改，不说成已恢复。原owner丢失时close_unrestored=True须明确同意且全部旧owner/CAD/执行器身份、退出及门禁证据通过；只保留现有文件并异常归档，不另存验证成果。旧日志可保留未知/未完成，不能冒充恢复成功。"""
    return await dialogue_call('finish',task_id,close_unrestored,keep_result)

@mcp.tool()
async def finish_motion_session():
    """AI结束旧版低层工具会话：仅无进行中任务、无未知恢复时释放本owner执行器；保留用户SolidWorks窗口和已保存副本。没有恢复副本，未证明姿态。受管任务须使用finish_mechanism_task。"""
    if _formal_engine is None:return packed({'ok':False,'error':task_failure('HOST_CONTEXT_REQUIRED','未连接正式任务持有进程。')},True)
    try:return packed({'ok':True,'result':await asyncio.to_thread(_formal_engine.finish_legacy)})
    except Exception as error:
        if not hasattr(error,'code'):raise
        return packed({'ok':False,'error':task_failure(error.code,str(error),getattr(error,'diagnostics',None))},True)


def grid_refusal(tool, arguments, duration_key="duration_s", fps_key="output_fps"):
    """Convert expected policy errors before the SDK masks ordinary exceptions."""
    try:
        require_grid(arguments[duration_key], arguments[fps_key])
    except GridAdmissionError as exc:
        options = [{"tool": tool, "arguments": {**arguments, duration_key: d, fps_key: f}}
                   for d, f in exc.alternatives]
        return refuse(exc.code, str(exc), {**exc.diagnostics, "model_id": arguments["model_id"],
            "example_kind": "callable_arguments", "example": options[0]}, {"instruction": "请用户选择调整参数；保留原目标与其余参数，不自动创建或求解。", "options": options})
    return None


async def call(operation, **params):
    try:
        result=await asyncio.to_thread(bridge.request, operation, **params)
        if operation=='get_environment' and isinstance(result,dict):
            from sw_mcp.conversation.motion_tasks import environment_prepare_limits
            result=environment_prepare_limits(result)
        return packed({"ok": True, "result": result})
    except CadError as exc:
        return packed({"ok": False, "error": operational_error(exc.code, str(exc), exc.restoration_status, exc.diagnostics, exc.document_context_restoration_status, job_created=False)}, True)


def enqueue(operation, params):
    try:
        return packed(jobs.submit(operation, params))
    except ValueError as exc:
        raise InputRefusal("INVALID_ARGUMENT", str(exc)) from exc


def history_refusal(exc, fallback, tool, arguments):
    error = operational_error(getattr(exc, 'code', fallback), str(exc), 'not_required',
                              {'cad_dispatched': False, 'job_created': False}, job_created=False)
    if error['code'] == 'RESULTS_UNVERIFIED':
        error['next_action'].update(
            instruction='先读工件；显式选择诊断读取不会把未验证结果改为通过，也不认证当前 CAD。',
            options=[{'tool': 'get_run_artifacts', 'arguments': {'run_id': arguments['run_id']}, 'example_kind': 'callable_arguments'},
                     {'tool': tool, 'arguments': {**arguments, 'allow_unverified_history': True}, 'example_kind': 'callable_arguments'}],
            options_status='explicit_diagnostic_read_choice_not_verification')
    return packed({'ok': False, 'error': error}, True)


@mcp.tool()
async def get_environment(solidworks_pid: str = "") -> CallToolResult:
    """读取环境；budget_matrix.new_solve是底层上限，managed_tasks列出各对话任务实际限制。可显式传正整数PID字符串或auto纠正首次连接：只允许本服务尚未派发任何CAD请求、无未知恢复且旧启动进程已结束时重新选择；不修改客户端配置，不自动换实例。"""
    if solidworks_pid:
        try:
            await asyncio.to_thread(bridge.select_startup_session, solidworks_pid)
        except CadError as exc:
            return packed({"ok": False, "error": operational_error(exc.code, str(exc), exc.restoration_status, exc.diagnostics, exc.document_context_restoration_status, job_created=False)}, True)
    return await call("get_environment")


@mcp.tool()
async def import_assembly(path: str, configuration: str = "", materialize_virtual_components: bool = False, backup_only: bool = False) -> CallToolResult:
    """复制已保存SLDASM和依赖。backup_only只归档同目录已保存的SLDASM和SLDPRT，校验SHA256，返回备份路径，外部依赖待CAD导入核对。普通导入返回job_id。显式materialize_virtual_components=True允许在隔离副本外部化顶层虚拟零件。"""
    if not Path(path).is_absolute():
        raise InputRefusal("INVALID_ASSEMBLY_PATH", "路径必须是绝对路径。")
    if Path(path).suffix.lower() != ".sldasm":
        raise InputRefusal("INVALID_ASSEMBLY_TYPE", f"仅支持 .SLDASM 装配文件；收到 {Path(path).suffix or '无扩展名'}。")
    if not Path(path).is_file():
        raise InputRefusal("ASSEMBLY_FILE_UNAVAILABLE", "装配文件不存在或无法读取，请核对路径。")
    if backup_only:
        from sw_mcp.conversation.source_backup import backup_folder
        return packed({"ok":True,"result":await asyncio.to_thread(backup_folder,Path(path),ROOT/'runs'/'source-backups')})
    return enqueue("import_assembly", {"path": path, "configuration": configuration, "materialize_virtual_components": materialize_virtual_components})


async def simulate_radial_slot_cycle(assembly_path, pinion, cam, support, rods, pinion_angle_deg):
    """隔离副本：用已有齿轮和槽配合、单一往复旋转马达求解径向杆机构，验收各杆径向行程及回程并保存正等轴测算例。"""
    from sw_mcp.conversation.radial_cycle import solve
    if len(set([pinion,cam,support]+rods)) != len(rods)+3 or abs(pinion_angle_deg)<1:
        raise InputRefusal('INVALID_ARGUMENT','零件实例必须不同，马达幅值至少 1 度。',{'field':'/radial_slot_cycle'})
    try:
        result=await asyncio.to_thread(solve,_formal_engine,assembly_path,
                                       dict(pinion=pinion,cam=cam,support=support,rods=rods,angle=pinion_angle_deg))
        return packed({'ok':True,'result':result})
    except Exception as error:
        return packed({'ok':False,'error':task_failure(getattr(error,'code','RADIAL_CYCLE_FAILED'),
                      str(error),getattr(error,'diagnostics',None))},True)


@mcp.tool()
async def list_models() -> CallToolResult:
    """列出本安装目录已登记的隔离模型；model_id 不能替换为任意路径。"""
    return await call("list_models")


@mcp.tool()
async def inspect_model(model_id: str, detail_level: Literal["full", "components", "materials", "material_names", "mass_properties", "summary", "page"] = "summary", wait_for_completion: bool = True,
        cursor:str="", page_size:Annotated[int,Field(ge=1,le=100)]=50,
        material_database:Annotated[str,Field(max_length=255)]="", material_query:Annotated[str,Field(max_length=256)]="") -> CallToolResult:
    """默认summary返回紧凑体检及分页入口，page使用原样返回的游标。full返回原有结构和约束复核；components跳过配合几何；materials盘点零件配置及本机已安装材质库；material_names在指定material_database中同步查询准确名称，可按material_query搜索并续传next_cursor；mass_properties读原生质量、体积、质心和主惯量。活跃任务须同步查询同一副本。page只读冻结快照；受支持顶层面核验并登记后可供配合或驱动，不隐式重建，不以局部秩证明全局自由度。"""
    if detail_level=='material_names':
        if not material_database.strip() or not wait_for_completion:
            raise InputRefusal('INVALID_ARGUMENT','材质名查询须同步调用，并使用材质盘点中的库文件名。')
        return await call('inspect_model',model_id=model_id,detail_level=detail_level,material_database=material_database,
                          material_query=material_query,cursor=cursor,page_size=page_size)
    if material_database or material_query:
        raise InputRefusal('INVALID_ARGUMENT','material_database 和 material_query 仅用于 material_names。')
    if detail_level in {'summary','page'}:
        from sw_mcp import inspection_snapshot
        if (detail_level=='page')!=bool(cursor) or (detail_level=='summary' and page_size!=50):
            raise InputRefusal('INVALID_ARGUMENT','分页需要原样传回游标，页大小仅用于分页。')
        if not wait_for_completion:
            if detail_level=='page':raise InputRefusal('INVALID_ARGUMENT','快照分页为同步只读查询。')
            return enqueue('inspect_model',{'model_id':model_id,'detail_level':'summary'})
        try:
            if detail_level=='page':
                return packed({'ok':True,'result':await asyncio.to_thread(inspection_snapshot.page,ROOT,model_id,cursor,page_size)})
            native=await call('inspect_model',model_id=model_id,detail_level='full')
            if native.is_error:return native
            return packed({'ok':True,'result':await asyncio.to_thread(inspection_snapshot.store,ROOT,native.structured_content['result'])})
        except (OSError,ValueError,KeyError) as error:
            raise InputRefusal('INVALID_ARGUMENT',str(error)) from error
    if cursor or page_size!=50:
        raise InputRefusal('INVALID_ARGUMENT','分页参数仅配合体检快照使用。')
    params = dict(model_id=model_id, detail_level=detail_level)
    return await call("inspect_model", **params) if wait_for_completion else enqueue("inspect_model", params)


@mcp.tool()
async def list_motion_studies(model_id: str, inspect_native_drives: bool = False) -> CallToolResult:
    """列出算例、时间、登记驱动及历史。inspect_native_drives=True显式回读有预算的原生马达组件、方向/位置参考及原始参数观测，不激活或求解；全装配观测不证明算例归属。发现一个马达不证明清单完整或登记身份已匹配，空特征不代表无驱动；历史独立核对见get_run_artifacts.drive_validation。输入匹配带脏标志诊断，unknown不等于已变化。"""
    return await call("list_motion_studies", model_id=model_id, inspect_native_drives=inspect_native_drives)


@mcp.tool()
async def preflight_motion(model_id: str, study: str = "", compatibility_probe: bool = False, probe_duration_s: float = 1.0, probe_output_fps: int = 30, checkpoint_id: str = "") -> CallToolResult:
    """基础预检不保证求解相容。探测至少10个输出间隔（11帧），短网格返回OUTPUT_GRID_TOO_SPARSE_FOR_NATIVE_ADAPTER及next_action.options，不自动改参；未对齐返回OUTPUT_GRID_NOT_FRAME_ALIGNED。显式compatibility_probe异步短算，默认1秒；显式最多5秒601帧；推荐传create_model_checkpoint返回的checkpoint_id，在独立SolidWorks实例验证该快照，不能证明当前未保存内存。原副本不隐式保存；用get_job读取结果。"""
    if compatibility_probe:
        if not study or not 0 < probe_duration_s <= 5 or not 5 <= probe_output_fps <= 120:
            raise InputRefusal("DURATION_OR_FPS_OUT_OF_RANGE", "指定算例和探测预算（默认1秒，显式最多5秒、601帧，时长乘fps须为整数）。")
        refusal = grid_refusal("preflight_motion", dict(model_id=model_id, study=study, compatibility_probe=True, probe_duration_s=probe_duration_s, probe_output_fps=probe_output_fps, checkpoint_id=checkpoint_id), "probe_duration_s", "probe_output_fps")
        if refusal is not None:
            return refusal
        return enqueue("probe_motion_compatibility", {"model_id": model_id, "study": study, "duration_s": probe_duration_s, "output_fps": probe_output_fps, "checkpoint_id": checkpoint_id})
    if checkpoint_id:
        raise InputRefusal("CHECKPOINT_ID_MISUSED", "checkpoint_id 仅用于 compatibility_probe=True 的快照探测。")
    return await call("preflight_motion", model_id=model_id, study=study)


@mcp.tool()
async def list_drive_candidates(model_id: str, component_id: str = "", kind: Literal["", "cylindrical_axis", "planar_normal"] = "", limit: int = 20, cursor: str = "", group_faces: bool = True, detail_level: Literal["full", "compact"] = "full", wait_for_completion: bool = True, face_offset: int = 0, mate_context_budget_s: float = 10, geometry_scan_budget_s: float = 10) -> CallToolResult:
    """几何扫描geometry_scan_budget_s默认10秒、显式可选1–60秒；改变预算须清空cursor，不自动扩大预算。配合关联扫描默认10秒，mate_context_budget_s显式可选1–30秒；mate_context_next_query是从头重扫建议，需明确调用且不能清空几何待办。几何驱动候选，不证明关节相容；几何不完整时必须按geometry_scan.next_queries保留父查询全部待办，逐组件续查直到客户端队列为空，不能用单组件scope_pending_query_count=0清空兄弟待办，并读完各页；缺席不证明没有圆柱面。wait_for_completion=False返回job_id，大装配先inspect_model(detail_level="components")再按component_id筛选；排除固定件并报告原因，容忍合法空体。默认分组，group_faces=False查看逐面；limit是1–50条上限，16KB字节预算可能缩页。compact省略冗余字段；改变筛选/分组/详情后重新分页。"""
    if not 1 <= limit <= 50:
        raise InputRefusal("LIMIT_OUT_OF_RANGE", "limit 须在 1–50。")
    if face_offset < 0 or (face_offset and not component_id):
        raise InputRefusal("INVALID_FACE_OFFSET", "非零 face_offset 需要 component_id；修改模型后从0重新查询。")
    if not math.isfinite(mate_context_budget_s) or not 1 <= mate_context_budget_s <= 30:
        raise InputRefusal("INVALID_MATE_CONTEXT_BUDGET", "mate_context_budget_s 须为1–30秒有限数值。", {"field": "mate_context_budget_s", "minimum": 1, "maximum": 30})
    if not math.isfinite(geometry_scan_budget_s) or not 1 <= geometry_scan_budget_s <= 60:
        raise InputRefusal('INVALID_GEOMETRY_SCAN_BUDGET', 'geometry_scan_budget_s 须为1–60秒有限数值。', {'field':'geometry_scan_budget_s','minimum':1,'maximum':60})
    params = dict(model_id=model_id, component_id=component_id, kind=kind, limit=limit, cursor=cursor, geometry_scan_budget_s=geometry_scan_budget_s, group_faces=group_faces, detail_level=detail_level, face_offset=face_offset, mate_context_budget_s=mate_context_budget_s)
    return await call("list_drive_candidates", **params) if wait_for_completion else enqueue("list_drive_candidates", params)


@mcp.tool()
async def create_motion_study(model_id: str, study: str, component_id: str, entity_id: str, motor_type: Literal["rotary", "linear"], speed: float, reverse_direction: bool = False, reference_component_id: str = "", duration_s: float = 1, output_fps: int = 30, wait_for_completion: bool = False) -> CallToolResult:
    """新建算例与单一恒速马达，默认异步job_id，用get_job查询；wait_for_completion=True兼容同步。study须为新名称，不向已有算例追加。时长/fps可选默认1s/30fps；当前适配至少10个输出间隔，0.1s须≥100fps；不足时返回OUTPUT_GRID_TOO_SPARSE_FOR_NATIVE_ADAPTER及next_action.options，不自动改参；未对齐返回OUTPUT_GRID_NOT_FRAME_ALIGNED。rotary选圆柱轴、rpm；linear选平面法向、mm/s。reference_component_id指定相对参考零件。创建不证明驱动相容，先建立检查点。"""
    limit = 6000 if motor_type == "rotary" else 500
    if not math.isfinite(speed) or not 0 < speed <= limit:
        raise InputRefusal("SPEED_OUT_OF_RANGE", f"速度须为有限正数，最大 {limit}。")
    if not math.isfinite(duration_s) or not 0 < duration_s <= 30 or not 5 <= output_fps <= 120 or round(duration_s*output_fps)+1 > 1801:
        raise InputRefusal("DURATION_OR_FPS_OUT_OF_RANGE", "创建时长须在(0,30]秒、帧率5–120并对齐输出帧，最多1801帧。")
    params = dict(model_id=model_id, study=study, component_id=component_id, entity_id=entity_id, motor_type=motor_type, speed=speed, reverse_direction=reverse_direction, reference_component_id=reference_component_id, duration_s=duration_s, output_fps=output_fps)
    refusal = grid_refusal("create_motion_study", {**params, "wait_for_completion": wait_for_completion})
    if refusal is not None:
        return refusal
    return await call("create_motion_study", **params) if wait_for_completion else enqueue("create_motion_study", params)


@mcp.tool()
async def list_mate_references(model_id: str, component_id: str = "", kind: Literal["", "cylindrical_axis", "planar_normal", "circular_edge"] = "", limit: int = 20, cursor: str = "", detail_level: Literal["full", "compact"] = "full", wait_for_completion: bool = True, face_offset: int = 0, mate_context_budget_s: float = 10, geometry_scan_budget_s: float = 10, edge_offset: int = 0) -> CallToolResult:
    """几何扫描geometry_scan_budget_s默认10秒、显式可选1–60秒；改变预算须清空cursor，不自动扩大预算。配合关联扫描默认10秒，mate_context_budget_s显式可选1–30秒；mate_context_next_query是从头重扫建议，需明确调用且不能清空几何待办。顶层配合面，包含固定支座；geometry_complete=false时必须按geometry_scan.next_queries保留父查询全部待办，逐组件续查至客户端队列为空，单组件scope_geometry_complete不代表全模型完成并读完各页，缺席不证明没有圆柱面；circular_edge支持顶层圆形边线用于同轴配合；仍不支持顶点或草图段，不自动换成邻面；wait_for_completion=False异步取job_id；空体/异常报告原因，不推断缺失配合。每零件最多128面并报告截断；limit条数上限与16KB预算同时限制。compact提供较短结果，改变详情后重查第一页。"""
    if not 1 <= limit <= 50:
        raise InputRefusal("LIMIT_OUT_OF_RANGE", "limit 须在1–50。")
    if face_offset < 0 or (face_offset and not component_id):
        raise InputRefusal("INVALID_FACE_OFFSET", "非零 face_offset 需要 component_id；修改模型后从0重新查询。")
    if not math.isfinite(mate_context_budget_s) or not 1 <= mate_context_budget_s <= 30:
        raise InputRefusal("INVALID_MATE_CONTEXT_BUDGET", "mate_context_budget_s 须为1–30秒有限数值。", {"field": "mate_context_budget_s", "minimum": 1, "maximum": 30})
    if not math.isfinite(geometry_scan_budget_s) or not 1 <= geometry_scan_budget_s <= 60:
        raise InputRefusal('INVALID_GEOMETRY_SCAN_BUDGET', 'geometry_scan_budget_s 须为1–60秒有限数值。', {'field':'geometry_scan_budget_s','minimum':1,'maximum':60})
    if edge_offset < 0 or (edge_offset and (kind != "circular_edge" or not component_id)):
        raise InputRefusal("INVALID_EDGE_OFFSET", "非零edge_offset需要circular_edge及component_id。")
    params = dict(edge_offset=edge_offset, model_id=model_id, component_id=component_id, kind=kind, limit=limit, cursor=cursor, geometry_scan_budget_s=geometry_scan_budget_s, detail_level=detail_level, face_offset=face_offset, mate_context_budget_s=mate_context_budget_s)
    return await call("list_mate_references", **params) if wait_for_completion else enqueue("list_mate_references", params)


@mcp.tool()
async def preview_mate(model_id: str, entity_a: str, entity_b: str, mate_type: Literal["concentric", "coincident", "distance", "parallel", "perpendicular"], alignment: Literal["aligned", "anti_aligned"] = "aligned", distance_mm: float = 0, lock_rotation: bool = False, baseline_run_id: str = "", maximum_translation_mm: float = 1, maximum_rotation_deg: float = 1) -> CallToolResult:
    """生成描述性配合方案，不移动零件、不保存或试算。同心选圆柱面或圆形边线，其余选平面。可绑定本会话当前模型的已验证运动基线。默认位姿预算1mm/1度，保护已有构型；装配对齐可能需要更大移动，请用户预先明确maximum_translation_mm/maximum_rotation_deg。仅描述预览不预测移动；超预算回滚后需新方案，原生配合成功不等于构型符合意图。方案在状态变化或重连后失效。"""
    if not math.isfinite(distance_mm) or not 0 <= distance_mm <= 10000 or (mate_type != "distance" and distance_mm != 0) or (lock_rotation and mate_type != "concentric"):
        raise InputRefusal("INVALID_MATE_PARAMETERS", "距离须在0–10000mm且仅用于距离配合；锁旋转仅适用于同心配合。")
    if not math.isfinite(maximum_translation_mm) or not 0 <= maximum_translation_mm <= 10000 or not math.isfinite(maximum_rotation_deg) or not 0 <= maximum_rotation_deg <= 180:
        raise InputRefusal("INVALID_POSE_BUDGET", "位姿预算须为有限数：平移0–10000mm，旋转0–180度。")
    return await call("preview_mate", model_id=model_id, entity_a=entity_a, entity_b=entity_b, mate_type=mate_type, alignment=alignment, distance_mm=distance_mm, lock_rotation=lock_rotation, baseline_run_id=baseline_run_id, maximum_translation_mm=maximum_translation_mm, maximum_rotation_deg=maximum_rotation_deg)


@mcp.tool()
async def apply_mate(plan_id: str, confirmed: bool = False, wait_for_completion: bool = False) -> CallToolResult:
    """先检查confirmed=True，否则返回CONFIRMATION_REQUIRED；随后校验plan_id须为preview_mate返回的32位小写十六进制，否则返回INVALID_MATE_PLAN_ID。用户确认具体方案后异步执行，返回job_id并轮询get_job；wait_for_completion=True兼容同步。默认方案预算1mm/1度，装配对齐等较大移动需在preview_mate显式选择maximum_translation_mm/maximum_rotation_deg后确认。建检查点、独立恢复预演、建配合并重建，超预算回滚后给retry_guidance；启动/插件开销不保证固定耗时。超时不重试写入，查询迟到最终响应；成功后另验运动。"""
    if not confirmed:
        raise InputRefusal("CONFIRMATION_REQUIRED", "须由用户明确确认配合方案后传入confirmed=True。")
    if re.fullmatch(r"[0-9a-f]{32}", plan_id) is None:
        return refuse("INVALID_MATE_PLAN_ID", "配合方案标识须为32位小写十六进制；请先调用preview_mate并确认返回的具体方案。", next_action={"tool": "preview_mate"})
    return await call("apply_mate", plan_id=plan_id, confirmed=confirmed) if wait_for_completion else enqueue("apply_mate", {"plan_id": plan_id, "confirmed": confirmed})


@mcp.tool()
async def verify_motion_preservation(model_id: str, study: str, component_id: str, entity_id: str, expected_motion: Literal["rotary", "linear"], minimum_travel: float, duration_s: float = 1, output_fps: int = 30, plan_id: str = "", reference_component_id: str = "") -> CallToolResult:
    """显式异步试算声明的运动要求（最低量deg/mm），至少10个输出间隔（11帧），短网格返回OUTPUT_GRID_TOO_SPARSE_FOR_NATIVE_ADAPTER及next_action.options，不自动改参；不是所有DOF证明。linear要求参考系中的直线平动；摆动液压杆须指定reference_component_id为缸体。返回verification_status=pass/fail/inconclusive，job succeeded只表示执行完成。指定已应用plan_id可比较基线并返回配合前检查点；独立验证返回试算前检查点。失败不自动删除新增配合。"""
    if not math.isfinite(minimum_travel) or minimum_travel <= 0:
        raise InputRefusal("MINIMUM_TRAVEL_OUT_OF_RANGE", "minimum_travel须为有限正数，旋转单位deg、直线单位mm。")
    if not math.isfinite(duration_s) or not 0 < duration_s <= 5 or not 5 <= output_fps <= 120 or round(duration_s*output_fps)+1 > 601:
        raise InputRefusal("DURATION_OR_FPS_OUT_OF_RANGE", "验证时长须在(0,5]秒、帧率5–120并对齐输出帧，最多601帧。")
    params = dict(model_id=model_id, study=study, component_id=component_id, entity_id=entity_id, expected_motion=expected_motion, minimum_travel=minimum_travel, duration_s=duration_s, output_fps=output_fps, plan_id=plan_id, reference_component_id=reference_component_id)
    refusal = grid_refusal("verify_motion_preservation", params)
    if refusal is not None:
        return refusal
    return enqueue("verify_motion_preservation", params)


@mcp.tool()
async def convert_motion_study(model_id: str, study: str, wait_for_completion: bool = False) -> CallToolResult:
    """显式转换副本算例为Motion Analysis，先建检查点，回读时长/fps及差异；默认异步job_id，wait_for_completion=True兼容同步。"""
    return await call("convert_motion_study", model_id=model_id, study=study) if wait_for_completion else enqueue("convert_motion_study", {"model_id": model_id, "study": study})


@mcp.tool()
async def run_motion_study(model_id: str = "", study: str = "", duration_s: float = 1, output_fps: int = 30, radial_slot_cycle:RadialSlotRequest|None=None, scissor_lift:ScissorLiftRequest|None=None) -> CallToolResult:
    """常规 Motion Analysis 异步求解至少10个输出间隔，最多30秒、1801帧、10万组件姿态。短网格返回OUTPUT_GRID_TOO_SPARSE_FOR_NATIVE_ADAPTER，未对齐返回OUTPUT_GRID_NOT_FRAME_ALIGNED。radial_slot_cycle 可在平坦副本中根据圆弧槽和种子杆的导向面展开圆周阵列，用小齿轮马达求解并验证逐杆行程。scissor_lift 仅传装配路径可取得剪叉装配体检，指定平台、底座、方向及驱动位移可在独立副本试算升降。液压缸模式下 upper_mm 和 lower_mm 表示马达的正反行程，平台位移由求解测得。关键帧干涉清单用于单独评估结构行程。"""
    if scissor_lift is not None:
        if radial_slot_cycle or model_id or study or duration_s!=1 or output_fps!=30:
            raise InputRefusal("INVALID_ARGUMENT","剪叉模式单独使用。",{'field':'/scissor_lift'})
        from sw_mcp.conversation.radial_cycle import solve
        fields=scissor_lift.model_dump()
        path=fields.pop('assembly_path')
        try:
            cycle=await asyncio.to_thread(solve,_formal_engine,path,fields,'scissor_cycle')
        except Exception as exc:
            return packed({'ok':False,'error':task_failure(getattr(exc,'code','SCISSOR_CYCLE_FAILED'),
                          str(exc),getattr(exc,'diagnostics',None))},True)
        return packed({'ok':True,'result':cycle})
    if radial_slot_cycle is not None:
        if model_id or study or duration_s!=1 or output_fps!=30:
            raise InputRefusal("INVALID_ARGUMENT","圆弧槽往复模式单独传 radial_slot_cycle。",{'field':'/radial_slot_cycle'})
        return await simulate_radial_slot_cycle(**radial_slot_cycle.model_dump())
    if not model_id or not study:
        raise InputRefusal("INVALID_ARGUMENT","常规运动求解需要 model_id 和 study。",{'field':'/model_id' if not model_id else '/study'})
    if not math.isfinite(duration_s) or not 0 < duration_s <= 30 or not 5 <= output_fps <= 120 or round(duration_s*output_fps)+1 > 1801:
        raise InputRefusal("DURATION_OR_FPS_OUT_OF_RANGE", "时长须在 (0,30] 秒、帧率5–120并对齐输出帧，总帧数不超过1801。")
    params = dict(model_id=model_id, study=study, duration_s=duration_s, output_fps=output_fps)
    refusal = grid_refusal("run_motion_study", params)
    if refusal is not None:
        return refusal
    return enqueue("run_user_study", params)


@mcp.tool()
async def get_job(job_id: str, response_artifact_id: str = "", offset: int = 0, limit: int = 2000, response_json_pointer: str = "") -> CallToolResult:
    """读取缓存状态/进度，不进入COM队列。超大响应保留根因链与完整控制令牌；response_artifact_id按SHA256核验完整工件；response_json_pointer可指定RFC6901子树，offset是该子树Unicode字符位置，limit为1–2000。succeeded只表示执行完成；运动是否通过看verification_status。超时后不可假定CAD已停止，恢复未确认时必须按检查点恢复。"""
    if response_json_pointer and not response_artifact_id:
        raise InputRefusal('INVALID_ARGUMENT', 'response_json_pointer 需要 response_artifact_id。',
                           {'field': 'response_artifact_id', 'required_when': {'field': 'response_json_pointer', 'present': True}})
    try:
        return packed(jobs.get(job_id, response_artifact_id, offset, limit, response_json_pointer))
    except ValueError as exc:
        raise InputRefusal(getattr(exc,'code','INVALID_ARGUMENT'), str(exc),getattr(exc,'diagnostics',None)) from exc


@mcp.tool()
async def get_motion_summary(run_id: str, allow_unverified_history: bool = False) -> CallToolResult:
    """默认离线读取已验证、完整、哈希正确且已恢复的历史采样摘要；支持verify后、重启和隔离状态。current_model_validity=not_checked_offline，不证明当前CAD适用性；不更新输入绑定。显式allow_unverified_history=True可读失败任务诊断。当前模型回放仍严格检查输入身份。"""
    try:
        data = await asyncio.to_thread(artifacts.summary, run_id) if allow_unverified_history else await asyncio.to_thread(artifacts.summary, run_id, True)
        return packed({"ok": True, "result": {**data, 'history_input_scope': 'recorded_run_inputs_not_current_model',
                       'verification_requirement': 'explicit_historical_diagnostic_read' if allow_unverified_history else 'verified_complete_sampling_and_restoration'}})
    except (ArtifactError, ValueError) as exc:
        return history_refusal(exc, 'INVALID_HISTORY_SUMMARY', 'get_motion_summary', {'run_id': run_id})


@mcp.tool()
async def export_motion_curve(run_id: str, component_id: str, quantity: Literal["position", "displacement", "linear_velocity", "angular_velocity"], axis: Literal["x", "y", "z", "magnitude"] = "magnitude", allow_unverified_history: bool = False) -> CallToolResult:
    """离线导出历史全局组件原点CSV，速度为采样数值导数。默认严格要求已验证完整采样、哈希和恢复通过；current_model_validity=not_checked_offline。显式allow_unverified_history=True只放宽历史结果结论，不放宽CSV哈希或时间轴。不会改绑旧结果，不证明当前CAD适用性。"""
    try:
        data = await asyncio.to_thread(artifacts.export_history_curve, run_id, component_id, quantity, axis, not allow_unverified_history)
        return packed({"ok": True, "result": data})
    except (ArtifactError, ValueError) as exc:
        return history_refusal(exc, 'INVALID_HISTORY_EXPORT', 'export_motion_curve', {'run_id': run_id, 'component_id': component_id, 'quantity': quantity, 'axis': axis})


@mcp.tool()
async def replay_motion_frame(run_id: str = "", frame: int | None = None, saved_image_only: bool = False, diagnostic_limit: int = 20, use_input_snapshot: bool = False, wait_for_completion: bool = True, delivery_package: str = "", study_name: str = "", recalculate_delivery: bool = False) -> CallToolResult:
    """播放已交付的算例时，单独传delivery_package（含文件校验.json的ZIP或解压目录），可选study_name。校验全部清单，自动识别唯一Motion算例，返回可打开的animation_path。显式recalculate_delivery=True可在独立副本重新计算，再导出动画和姿态。普通历史单帧模式：use_input_snapshot=True显式以本版本新run绑定的冻结输入在独立实例重算，不证明当前模型有效；支持重启后读取，有预算并核对全组件帧姿态，无绑定快照的旧run拒绝猜测。wait_for_completion=False异步返回job_id。默认仅回放本会话输入匹配的run：重算、全组件姿态核验、截图并恢复。diagnostic_limit默认20、范围1–100，字节预算可能缩短展示；全部组件仍核验，完整诊断可用get_run_artifacts(replay_diagnostics=True)离线分页。saved_image_only=True离线读取该帧已记录且哈希通过的历史BMP，不调用COM、不检查当前模型；未曾生成该帧图像则明确报缺失，不强行摆位。"""
    if delivery_package:
        if run_id or frame is not None or saved_image_only or use_input_snapshot or diagnostic_limit != 20 or not wait_for_completion:
            raise InputRefusal("INCOMPATIBLE_REPLAY_OPTIONS", "交付包回放单独传 delivery_package，可加 study_name。")
        from sw_mcp.conversation.delivery_playback import render
        try:
            return packed({"ok":True, "result":await asyncio.to_thread(render, _formal_engine, delivery_package, study_name, recalculate_delivery)})
        except Exception as error:
            return packed({"ok":False,"error":task_failure(getattr(error,'code','PLAYBACK_PACKAGE_OR_RENDER_FAILED'),
                          str(error),getattr(error,'diagnostics',None))},True)
    if not run_id or frame is None or study_name or recalculate_delivery:
        raise InputRefusal("INCOMPATIBLE_REPLAY_OPTIONS", "历史单帧需要 run_id 和 frame；播放交付包请传 delivery_package。")
    if saved_image_only and use_input_snapshot:
        raise InputRefusal("INCOMPATIBLE_REPLAY_OPTIONS", "saved_image_only与use_input_snapshot不能同时启用。")
    if saved_image_only:
        try:
            return packed({"ok": True, "result": await asyncio.to_thread(artifacts.saved_frame_image, run_id, frame)})
        except (ArtifactError, ValueError, OSError) as exc:
            return packed({"ok": False, "error": {"code": getattr(exc, "code", "SAVED_IMAGE_ACCESS_FAILED"), "message": str(exc), "assertion": "inconclusive", "restoration_status": "not_required"}}, True)
    if type(diagnostic_limit) is not int or not 1 <= diagnostic_limit <= 100:
        raise InputRefusal("LIMIT_OUT_OF_RANGE", "diagnostic_limit须为1–100整数。")
    params = dict(run_id=run_id, frame=frame, diagnostic_limit=diagnostic_limit, use_input_snapshot=use_input_snapshot)
    return await call("replay_motion_frame", **params) if wait_for_completion else enqueue("replay_motion_frame", params)


@mcp.tool()
async def create_model_checkpoint(model_id: str, wait_for_completion: bool = False) -> CallToolResult:
    """快照副本全部CAD文件、配置、算例与姿态，不自动归零；默认异步job_id，wait_for_completion=True兼容同步。"""
    return await call("create_model_checkpoint", model_id=model_id) if wait_for_completion else enqueue("create_model_checkpoint", {"model_id": model_id})


@mcp.tool()
async def reset_study_time(model_id: str, study: str, allow_recalculate: bool = False, wait_for_completion: bool = False, reset_output_fps: int = 0, create_new_model: bool = False, checkpoint_id: str = "") -> CallToolResult:
    """reset_output_fps与create_new_model=True、allow_recalculate=True组合，显式指定checkpoint_id，从冻结输入在新登记副本降帧归零，不保存当前脏内存，返回新model_id；保留原模型，新副本失败则隔离。归零并保存副本，先建立检查点。默认不求解；可显式allow_recalculate=True按原设置重建缓存后归零，预算同时限制30秒、1000fps、1801帧（5秒300fps允许；新建/运行仍最多120fps）。超预算在检查点前拒绝，查看逐算例指引；不忽略非零算例、不自动降fps。旧结果失效；隔离期间禁止。"""
    if reset_output_fps:
        if not create_new_model or not allow_recalculate or not 5 <= reset_output_fps <= 1000 or not re.fullmatch(r"[a-f0-9]{32}", checkpoint_id):
            raise InputRefusal("INVALID_RESET_OPTIONS", "reset_output_fps要求create_new_model=True、allow_recalculate=True、checkpoint_id和5–1000fps。原模型保留，成功后使用返回的新model_id。")
        return enqueue("reset_study_time", dict(model_id=model_id, study=study, allow_recalculate=True, reset_output_fps=reset_output_fps, create_new_model=True, checkpoint_id=checkpoint_id))
    if checkpoint_id and not reset_output_fps:
        raise InputRefusal("CHECKPOINT_ID_MISUSED", "checkpoint_id仅用于显式新副本降帧归零。")
    if create_new_model:
        raise InputRefusal("INVALID_RESET_OPTIONS", "create_new_model须同时指定reset_output_fps。")
    if allow_recalculate or not wait_for_completion:
        return enqueue("reset_study_time", {"model_id": model_id, "study": study, "allow_recalculate": allow_recalculate})
    return await call("reset_study_time", model_id=model_id, study=study, allow_recalculate=False)


@mcp.tool()
async def get_run_artifacts(run_id: str = "", model_id: str = "", operation_id: str = "", limit: int = 5, cursor: str = "", include_file_hashes: bool = False, replay_diagnostics: bool = False) -> CallToolResult:
    """离线：传run_id读求解摘要及已记录截图，摘要忽略limit；replay_diagnostics=True按limit（1–100）/cursor分页读取哈希绑定的完整回放诊断。或传model_id/operation_id分页读本次保存观测（operation_id为空选最近已记录操作）。完整哈希须include_file_hashes=True，限1–20条/16KB；大记录给受限摘要和文件路径。两种身份不可混用。重启/隔离可用，不证明当前CAD状态或物理精度。"""
    try:
        if model_id:
            if run_id:
                raise ValueError("run_id 与 model_id 保存观测查询不能混用。")
            if replay_diagnostics:
                raise ValueError("回放诊断分页须指定run_id，不能与model_id保存观测混用。")
            return packed(await asyncio.to_thread(artifacts.save_observations, model_id, operation_id, limit, cursor, include_file_hashes))
        if run_id:
            if replay_diagnostics:
                if operation_id or include_file_hashes:
                    raise ValueError("回放诊断查询不使用operation_id/include_file_hashes。")
                return packed(await asyncio.to_thread(artifacts.replay_diagnostics, run_id, limit, cursor))
            if operation_id or cursor or include_file_hashes:
                raise ValueError("run_id摘要不使用operation_id/cursor/include_file_hashes；保存观测分页请改用model_id，回放诊断分页请显式replay_diagnostics=True。")
            data = await asyncio.to_thread(artifacts.summary, run_id)
            return packed({**data, "query_scope": "run_summary", "limit_applied": False})
        if replay_diagnostics:
            raise ValueError("回放诊断分页须指定run_id。")
        if operation_id or cursor or include_file_hashes or limit != 5:
            raise ValueError("保存观测分页参数须同时指定 model_id。")
        return packed(await asyncio.to_thread(artifacts.summary, run_id))
    except ArtifactError as exc:
        return packed({"ok": False, "error": {"code": exc.code, "message": str(exc), "assertion": "inconclusive", "restoration_status": "not_required"}}, True)
    except (ValueError, OSError, KeyError) as exc:
        raise InputRefusal("INVALID_ARGUMENT", str(exc) if isinstance(exc, ValueError) else "结果文件无法读取；请核对文件格式和访问权限。") from exc


@mcp.tool()
async def read_run_poses(run_id: str, component_id: str = "", frame_start: int = 0, limit: int = 20, cursor: str = "") -> CallToolResult:
    """分页读取已保存的姿态 CSV，不调用 COM；未知恢复状态下可用。数据有效性与当前模型状态分别标示。"""
    try:
        return packed(await asyncio.to_thread(artifacts.poses, run_id, component_id, frame_start, limit, cursor))
    except ArtifactError as exc:
        return packed({"ok": False, "error": {"code": exc.code, "message": str(exc), "assertion": "inconclusive", "restoration_status": "not_required"}}, True)
    except (ValueError, OSError, KeyError) as exc:
        raise InputRefusal("INVALID_ARGUMENT", str(exc) if isinstance(exc, ValueError) else "姿态文件无法读取；请核对文件格式和访问权限。", getattr(exc,"diagnostics",None)) from exc


@mcp.tool()
async def get_recovery_state(request_id: str = "") -> CallToolResult:
    """离线读日志/迟到响应。status: idle=请求结束，active=记录执行中，unknown=未确认；不证明CAD姿态。current_request_state为completed/dispatching/unconfirmed。observed_dispatch_state保留旧原值；*_field_consistent核对派生字段，false不自动改日志或解除隔离。state_scope区分本owner执行中、idle和旧/未知请求；cad_request_policy为available/wait_for_current_request/recovery_only。恢复未知须显式恢复检查点。"""
    state = bridge.recovery_state()
    state['session_admission'] = bridge.session_admission(state)
    state['cad_request_policy_scope']='individual_request_only_not_managed_task_admission'
    if hasattr(bridge,'managed_admission'):
        state['managed_handoff']=bridge.managed_admission(state)
    if state.get('recovery_required'):
        prev_pid = state.get('solidworks_pid')
        prev_alive = bridge._pid_alive(prev_pid) if type(prev_pid) is int and prev_pid > 0 else None
        model_id = state.get('model_id') or ((state.get('params') or {}).get('model_id') if isinstance(state.get('params'), dict) else None)
        checkpoints = []
        if isinstance(model_id, str) and re.fullmatch(r'user_[a-f0-9]{32}', model_id):
            cp_dir = ROOT / 'experiments' / 'user_assemblies' / model_id[5:] / 'checkpoints'
            if cp_dir.is_dir():
                found = []
                for entry in cp_dir.iterdir():
                    if not entry.is_dir() or not re.fullmatch(r'[a-f0-9]{32}', entry.name):
                        continue
                    meta = entry / 'checkpoint.json'
                    if not meta.is_file():
                        continue
                    try:
                        parsed = json.loads(meta.read_text(encoding='utf-8'))
                        if isinstance(parsed, dict) and parsed.get('model_id') == model_id:
                            found.append((meta.stat().st_mtime, entry.name))
                    except (OSError, ValueError):
                        continue
                found.sort(key=lambda item: item[0], reverse=True)
                checkpoints = [cid for _, cid in found[:5]]
        from sw_mcp.conversation.process_identity import recovery_cli_fallback
        cli_fallback, running_sw_pids, replacement_sw_pids = recovery_cli_fallback(prev_pid)
        state['registered_checkpoints'] = checkpoints
        state['previous_solidworks_alive'] = prev_alive
        state['running_solidworks_pids'] = running_sw_pids
        state['replacement_solidworks_candidates'] = replacement_sw_pids
        state['next_action'] = {
            'tool': 'restore_model_checkpoint',
            'model_id': model_id if isinstance(model_id, str) and model_id else None,
            'available_checkpoint_ids': checkpoints,
            **({'allow_replacement_session': True} if prev_alive is False else {}),
            'optional_lease_release_tool': 'finish_motion_session',
            'cli_fallback': cli_fallback,
            'instruction': (
                f'存在未确认结束的隔离记录，unknown 日志未被清除。请先确认原 SolidWorks 已退出并启动健康实例；'
                f'可调用 restore_model_checkpoint(model_id=..., checkpoint_id=..., allow_replacement_session=true) 恢复检查点。'
                f'若需释放旧安装租约供 scripts/recover.py 接管，可先调用 finish_motion_session（仅 EOF 释放执行器，不清除 unknown 日志），再运行 {cli_fallback}。'
                if prev_alive is False else
                '存在未确认结束的隔离记录。请核对原 SolidWorks 进程状态与已登记检查点，再显式调用 restore_model_checkpoint 或 scripts/recover.py restore 恢复。'
            ),
        }
    if request_id:
        try:
            state["request_result"] = await asyncio.to_thread(bridge.get_request_result, request_id)
            state["current_model_validity"] = "not_checked_offline"
        except CadError as exc:
            return packed({"ok": False, "error": operational_error(exc.code, str(exc), exc.restoration_status, exc.diagnostics, exc.document_context_restoration_status, job_created=False)}, True)
    return packed(state)


@mcp.tool()
async def restore_model_checkpoint(model_id: str, checkpoint_id: str, allow_replacement_session: bool = False) -> CallToolResult:
    """关闭登记副本文档、恢复全部文件并核验配置、算例与姿态；旧结果失效。旧执行器必须停止，默认绑定原 SolidWorks 进程。"""
    return await call("restore_model_checkpoint", model_id=model_id, checkpoint_id=checkpoint_id, allow_replacement_session=allow_replacement_session)


def main():
    from sw_mcp.conversation.frontend import attach
    attach(mcp,ROOT)
    mcp.run(transport="stdio")

if __name__ == "__main__":
    main()
