using System;
using System.Collections.Generic;
using System.Linq;

// Shared by the live executor and offline tests. No COM objects or callbacks to CAD on input refusal.
public partial class Cad {
    sealed class SetupOccurrence {
        public string Name,Identity;
        public bool Fixed,TopLevel,Assembly,Pattern,Envelope;
        public int Solving;
    }
    sealed class SetupState {
        public Dictionary<string,SetupOccurrence> Components;
        public Dictionary<string,double[]> Poses;
        public string Configuration,ConfigurationParent,Mates,MateReferences,Studies;
    }
    sealed class SetupChange {
        public string component_id {get;set;}
        public string instance {get;set;}
        public string action {get;set;}
    }
    static void RequireSetup(bool condition,string reason) {
        if(!condition)throw new CadFault("COMPONENT_SETUP_UNVERIFIED","未核验组件设置的作用域或结果。",new{reason});
    }
    static void RequireOwnedSetupPath(HashSet<string> files,string path) {
        RequireSetup(files.Contains(path),"requires_resolved_owned_external_components");
    }
    static void VerifySetup(SetupState before,SetupState after,IEnumerable<SetupChange> changes,string stage) {
        var expected=changes.ToDictionary(c=>c.component_id,c=>c.action,StringComparer.Ordinal);
        RequireSetup(before.Configuration==after.Configuration&&before.ConfigurationParent==after.ConfigurationParent&&
            before.Mates==after.Mates&&before.MateReferences==after.MateReferences&&before.Studies==after.Studies,
            stage+"_configuration_mates_or_study_settings_changed");
        RequireSetup(before.Components.Count==after.Components.Count&&before.Components.All(pair=>{
            SetupOccurrence current;string action;expected.TryGetValue(pair.Key,out action);
            return after.Components.TryGetValue(pair.Key,out current)&&pair.Value.Identity==current.Identity&&
                current.Fixed==(pair.Value.Fixed||action=="ground")&&current.Solving==(action=="make_flexible"?1:pair.Value.Solving);
        }),stage+"_component_scope_or_state_changed");
        if(before.Poses.Count!=after.Poses.Count||!before.Poses.All(p=>after.Poses.ContainsKey(p.Key)&&PoseValidation.Matches(p.Value,after.Poses[p.Key])))
            throw new CadFault("COMPONENT_SETUP_UNVERIFIED","组件设置改变了装配初始姿态。",new{stage,difference=PoseDifference(before.Poses,after.Poses)});
    }
    static SetupChange SetupTarget(SetupState state,string id,string action) {
        SetupOccurrence row;
        if((action!="ground"&&action!="make_flexible")||id==null||!state.Components.TryGetValue(id,out row)||!row.TopLevel||row.Pattern||row.Envelope||
            (action=="ground"?(row.Assembly||row.Fixed):(!row.Assembly||row.Fixed||row.Solving!=0)))
            throw new CadFault("COMPONENT_SETUP_UNVERIFIED","目标须为可写入的顶层浮动零件或刚性子装配。",new{component_id=id,action,reason="invalid_or_already_applied_target",write_dispatched=false});
        return new SetupChange{component_id=id,instance=row.Name,action=action};
    }
    sealed class ConfigurationWriteScope {
        public string Active;
        public Dictionary<string,SetupState> OtherStates;
        public string[] OtherNames {get{return OtherStates.Keys.ToArray();}}
    }
    static void VerifyOtherConfigurations(ConfigurationWriteScope expected,ConfigurationWriteScope observed,string stage) {
        RequireSetup(expected.Active==observed.Active&&expected.OtherStates.Count==observed.OtherStates.Count&&
            expected.OtherNames.All(observed.OtherStates.ContainsKey),stage+"_configuration_inventory_changed");
        foreach(string name in expected.OtherNames) {
            try {VerifySetup(expected.OtherStates[name],observed.OtherStates[name],new SetupChange[0],stage);}
            catch(CadFault error) {
                throw new CadFault(error.Code,"其他配置的装配状态发生变化。",new{configuration=name,stage,cause=error.Diagnostics});
            }
        }
    }
    sealed class LoopHealth {
        public int[] affected {get;set;}
        public string[] invalid {get;set;}
        public string signature {get;set;}
    }
    static bool CleanLoopTrial(bool rebuilt,LoopHealth health) {
        return rebuilt&&health.affected.Length==0&&health.invalid.Length==0;
    }

    sealed class ReplayDrive {
        public string name, moving, reference, entity;
        public bool reverse;
        public double[] axis, point, radians;
        public double radius, area;
    }
    static void RequireReplay(bool accepted,string reason) {
        if(!accepted)throw new CadFault("MULTI_DRIVE_REPLAY_UNVERIFIED","多马达复算的输入或原生采样未通过核验。",new{reason});
    }
    static void ValidateReplayIdentity(ReplayDrive[] drives) {
        RequireReplay(drives!=null&&drives.Length>=2&&drives.Length<=18,"drive_count_outside_scope");
        RequireReplay(drives.All(d=>d!=null&&!String.IsNullOrWhiteSpace(d.name)&&!String.IsNullOrWhiteSpace(d.moving)
            &&!String.IsNullOrWhiteSpace(d.reference)&&d.reference!=d.moving&&d.radians!=null&&d.radians.Length==61
            &&d.radians.All(r=>Math.Abs(r)<=Math.PI/4))&&drives.Select(d=>d.name).Distinct().Count()==drives.Length
            &&drives.Select(d=>d.moving).Distinct().Count()==drives.Length,"invalid_or_duplicate_motor_identity");
    }
    static void CheckMotorReadback(ReplayDrive drive,string reference,bool reverse,Func<bool> sameReferences,Func<double,double> sample) {
        RequireReplay(reference==drive.reference&&reverse==drive.reverse&&sameReferences()&&
            drive.radians.Select((rad,k)=>Math.Abs(sample(k/30.0)-rad)).All(d=>d<1e-8),"native_input_readback_changed_"+drive.name);
    }

    static string FlexiblePinTrialMode(bool paired,int flexibleLayers,int ancestorFlexibleLayers,int sharedDocumentInstances,int limits,int pins,bool referenceFixed,bool oppositeLink,double requestedDegrees,bool continuousOrRootLimited=false,bool datumGroundedReference=false) {
        if(!(requestedDegrees>0)||pins!=1||flexibleLayers<1||ancestorFlexibleLayers<1||sharedDocumentInstances<1)return null;
        if(paired) {
            if(requestedDegrees>7||limits!=0||referenceFixed||!oppositeLink)return null;
            return "paired_flexible_opposite_link_trial";
        }
        if(requestedDegrees>6)return null;
        bool direct=limits==1;
        bool fourBar=limits==0&&!referenceFixed&&oppositeLink;
        bool continuousOrRoot=limits==0&&referenceFixed&&!oppositeLink&&continuousOrRootLimited;
        bool datumRotary=limits==0&&!referenceFixed&&!oppositeLink&&datumGroundedReference;
        if(!direct&&!fourBar&&!continuousOrRoot&&!datumRotary)return null;
        if(direct&&flexibleLayers==ancestorFlexibleLayers&&sharedDocumentInstances==1)
            return "single_flexible_limited_pivot_trial";
        return "scoped_flexible_branch_rotary_trial";
    }

    const int FlexibleTrialMaxComponents=256;

    static bool FlexibleTrialNodeBudgetAllowed(int componentCount) {
        return componentCount>0&&componentCount<=FlexibleTrialMaxComponents;
    }

    static string FlexibleLinearTrialMode(int flexibleLayers,int ancestorFlexibleLayers,int sharedDocumentInstances,int distanceLimits,int coaxialGuides,bool referenceFixed,double requestedTravelMm,bool unboundedCoaxialSlider=false,bool unboundedPrismaticSlider=false) {
        if(!(requestedTravelMm>0)||flexibleLayers<1||ancestorFlexibleLayers<1||sharedDocumentInstances<1||coaxialGuides<1)return null;
        if(distanceLimits==1&&requestedTravelMm<=5.0)return "scoped_flexible_branch_linear_trial";
        if(distanceLimits==0&&(unboundedCoaxialSlider||unboundedPrismaticSlider)&&requestedTravelMm<=3.0)return "scoped_flexible_branch_linear_trial";
        return null;
    }

    static double[] InferUnboundedPrismaticAxis(IEnumerable<double[]> normals) {
        if(normals==null)return null;
        var units=new List<double[]>();
        foreach(var n in normals) {
            if(n==null||n.Length!=3||n.Any(v=>double.IsNaN(v)||double.IsInfinity(v)))continue;
            double nn=Math.Sqrt(n.Sum(v=>v*v));
            if(nn<1e-12)continue;
            units.Add(new[]{n[0]/nn,n[1]/nn,n[2]/nn});
        }
        if(units.Count<2)return null;
        double bestNorm=0;double[] bestCross=null;
        for(int i=0;i<units.Count;i++)for(int j=i+1;j<units.Count;j++) {
            var a=units[i];var b=units[j];
            var cross=new[]{a[1]*b[2]-a[2]*b[1],a[2]*b[0]-a[0]*b[2],a[0]*b[1]-a[1]*b[0]};
            double cn=Math.Sqrt(cross[0]*cross[0]+cross[1]*cross[1]+cross[2]*cross[2]);
            if(cn>bestNorm){bestNorm=cn;bestCross=cross;}
        }
        if(bestCross==null||bestNorm<0.1)return null;
        var axis=new[]{bestCross[0]/bestNorm,bestCross[1]/bestNorm,bestCross[2]/bestNorm};
        foreach(var u in units)
            if(Math.Abs(u[0]*axis[0]+u[1]*axis[1]+u[2]*axis[2])>1e-4)return null;
        for(int k=0;k<3;k++)if(Math.Abs(axis[k])>1e-6){if(axis[k]<0)axis=new[]{-axis[0],-axis[1],-axis[2]};break;}
        return axis;
    }

    static Dictionary<string,object> SummarizeUnsupportedHierarchyNodes(IEnumerable<Tuple<string,string,string,bool,bool,bool,bool>> offending) {
        var list=(offending??Enumerable.Empty<Tuple<string,string,string,bool,bool,bool,bool>>()).ToList();
        int suppressed=0,speedpak=0,virt=0,unresolved=0;
        var examples=new List<object>();
        var sampleNames=new List<string>();
        foreach(var row in list) {
            var reasons=new List<string>();
            if(row.Item4){suppressed++;reasons.Add("suppressed");}
            if(row.Item5){speedpak++;reasons.Add("speedpak");}
            if(row.Item6){virt++;reasons.Add("virtual");}
            if(row.Item7){unresolved++;reasons.Add("unresolved_model");}
            if(sampleNames.Count<3)sampleNames.Add(row.Item1+"("+String.Join("/",reasons)+")");
            if(examples.Count<16) {
                string baseName=String.IsNullOrEmpty(row.Item3)?null:System.IO.Path.GetFileName(row.Item3);
                examples.Add(new{instance=row.Item1,parent_instance=row.Item2,path_basename=baseName,reasons=reasons.ToArray()});
            }
        }
        string msg="子装配层级要求完整解析的外部组件，未静默跳过缺失或虚拟节点（共"+list.Count+"项：压缩"+suppressed+"、虚拟"+virt+"、SpeedPak "+speedpak+"、未解析"+unresolved
            +(sampleNames.Count>0?"；示例："+String.Join("，",sampleNames):"")+"）。";
        return new Dictionary<string,object>{
            {"reason","unresolved_or_excluded_hierarchy_nodes"},
            {"total_offending_count",list.Count},
            {"suppressed_count",suppressed},
            {"speedpak_count",speedpak},
            {"virtual_count",virt},
            {"unresolved_model_count",unresolved},
            {"examples",examples.ToArray()},
            {"truncated",list.Count>16},
            {"skipped_silently",false},
            {"message",msg}
        };
    }

    static bool HasPlanarAntiRotationGuide(IEnumerable<double[]> normals,double[] axis) {
        if(normals==null||axis==null||axis.Length!=3||axis.Any(v=>double.IsNaN(v)||double.IsInfinity(v)))return false;
        double an=Math.Sqrt(axis.Sum(v=>v*v));
        if(an<1e-12)return false;
        var ax=axis.Select(v=>v/an).ToArray();
        foreach(var n in normals) {
            if(n==null||n.Length!=3||n.Any(v=>double.IsNaN(v)||double.IsInfinity(v)))continue;
            double nn=Math.Sqrt(n.Sum(v=>v*v));
            if(nn<1e-12)continue;
            var u=n.Select(v=>v/nn).ToArray();
            if(Math.Abs(u[0]*ax[0]+u[1]*ax[1]+u[2]*ax[2])<1e-4)return true;
        }
        return false;
    }

    static void DiffInterferencePairs(IDictionary<string,double> baseline,IDictionary<string,double> current,double thresholdMm3,out object[] added,out object[] increased) {
        if(baseline==null||double.IsNaN(thresholdMm3)||double.IsInfinity(thresholdMm3)||thresholdMm3<0)
            throw new CadFault("INVALID_INTERFERENCE_INPUT","干涉核验基线、帧列表或体积阈值无效。");
        double deltaMin=Math.Max(thresholdMm3,0.01);
        var cur=current??new Dictionary<string,double>();
        var addList=new List<object>();
        var incList=new List<object>();
        foreach(var kv in cur.OrderBy(p=>p.Key,StringComparer.Ordinal)) {
            double baseVol;
            bool existed=baseline.TryGetValue(kv.Key,out baseVol);
            if(!existed&&kv.Value>thresholdMm3)
                addList.Add(new{pair=kv.Key,parts=kv.Key.Split('|'),volume_mm3=Math.Round(kv.Value,6),baseline_volume_mm3=0.0});
            else if(existed&&kv.Value-baseVol>deltaMin)
                incList.Add(new{pair=kv.Key,parts=kv.Key.Split('|'),volume_mm3=Math.Round(kv.Value,6),baseline_volume_mm3=Math.Round(baseVol,6),delta_mm3=Math.Round(kv.Value-baseVol,6)});
        }
        added=addList.ToArray();
        increased=incList.ToArray();
    }

    static bool HasNewOrIncreasedInterference(IDictionary<string,double> baseline,IDictionary<string,double> current,double thresholdMm3) {
        object[] added,increased;
        DiffInterferencePairs(baseline,current,thresholdMm3,out added,out increased);
        return added.Length>0||increased.Length>0;
    }

    static int NextFirstClashBisectionFrame(int lastCleanFrame,int firstClashFrame) {
        if(lastCleanFrame<0||firstClashFrame<=lastCleanFrame)return -1;
        if(firstClashFrame-lastCleanFrame<=1)return -1;
        return lastCleanFrame+(firstClashFrame-lastCleanFrame)/2;
    }

    static Dictionary<string,object> SummarizeFirstClash(
        int totalFrames,int lastCleanFrame,int firstClashFrame,bool clashDetected,
        double[] times,double? speedPerSec,string travelUnit,
        int bisectionSteps,object[] firstClashNewPairs,object[] firstClashIncreasedPairs) {
        if(totalFrames<2||times==null||times.Length!=totalFrames)
            throw new CadFault("INVALID_INTERFERENCE_INPUT","首撞汇总时间轴长度与帧数不一致。");
        Func<int,object> travelAt=idx=>{
            if(!speedPerSec.HasValue||double.IsNaN(speedPerSec.Value)||double.IsInfinity(speedPerSec.Value)||idx<0||idx>=times.Length)return null;
            return Math.Round(Math.Abs(times[idx]*speedPerSec.Value),6);
        };
        if(!clashDetected) {
            int last=totalFrames-1;
            return new Dictionary<string,object>{
                {"clash_detected",false},
                {"first_clash_frame",null},
                {"first_clash_time_s",null},
                {"first_clash_travel",null},
                {"last_clean_frame",last},
                {"last_clean_time_s",Math.Round(times[last],6)},
                {"safe_travel_before_first_clash",travelAt(last)},
                {"travel_unit",travelUnit},
                {"bisection_performed",false},
                {"bisection_converged",false},
                {"bisection_steps",0},
                {"first_clash_new_interferences",new object[0]},
                {"first_clash_increased_interferences",new object[0]},
                {"claim","discrete_sampled_keyframes_only_not_continuous_swept_collision"}
            };
        }
        if(lastCleanFrame<0||firstClashFrame<=lastCleanFrame||firstClashFrame>=totalFrames)
            throw new CadFault("INVALID_INTERFERENCE_INPUT","首撞帧区间无效。");
        return new Dictionary<string,object>{
            {"clash_detected",true},
            {"first_clash_frame",firstClashFrame},
            {"first_clash_time_s",Math.Round(times[firstClashFrame],6)},
            {"first_clash_travel",travelAt(firstClashFrame)},
            {"last_clean_frame",lastCleanFrame},
            {"last_clean_time_s",Math.Round(times[lastCleanFrame],6)},
            {"safe_travel_before_first_clash",travelAt(lastCleanFrame)},
            {"travel_unit",travelUnit},
            {"bisection_performed",bisectionSteps>0},
            {"bisection_converged",firstClashFrame-lastCleanFrame==1},
            {"bisection_steps",bisectionSteps},
            {"first_clash_new_interferences",(firstClashNewPairs??new object[0]).Take(20).ToArray()},
            {"first_clash_increased_interferences",(firstClashIncreasedPairs??new object[0]).Take(20).ToArray()},
            {"claim","exact_discrete_frame_bisection_on_first_detected_bracket_not_continuous_swept_collision"}
        };
    }

    static Dictionary<string,object> EvaluateTrajectoryInterference(IDictionary<string,double> baseline,IEnumerable<KeyValuePair<int,Dictionary<string,double>>> frames,double thresholdMm3) {
        if(baseline==null||frames==null||double.IsNaN(thresholdMm3)||double.IsInfinity(thresholdMm3)||thresholdMm3<0)
            throw new CadFault("INVALID_INTERFERENCE_INPUT","干涉核验基线、帧列表或体积阈值无效。");
        double deltaMin=Math.Max(thresholdMm3,0.01);
        var frameRows=new List<object>();
        int totalNewOrIncreased=0;
        var checkedIndices=new List<int>();
        foreach(var entry in frames) {
            checkedIndices.Add(entry.Key);
            var current=entry.Value??new Dictionary<string,double>();
            object[] added,increased;
            DiffInterferencePairs(baseline,current,thresholdMm3,out added,out increased);
            totalNewOrIncreased+=added.Length+increased.Length;
            frameRows.Add(new{frame=entry.Key,total_pair_count=current.Count,new_count=added.Length,increased_count=increased.Length,new_interferences=added.Take(20).ToArray(),increased_interferences=increased.Take(20).ToArray()});
        }
        return new Dictionary<string,object>{
            {"status",totalNewOrIncreased==0?"pass_no_new_or_increased_clash":"clash_detected"},
            {"clash_detected",totalNewOrIncreased>0},
            {"engine","native_solidworks_interference_detection_manager"},
            {"claim","discrete_sampled_keyframes_only_not_continuous_swept_collision"},
            {"continuous_collision_checked",false},
            {"baseline_frame",0},
            {"volume_threshold_mm3",thresholdMm3},
            {"increase_delta_threshold_mm3",deltaMin},
            {"baseline_pair_count",baseline.Count},
            {"baseline_pairs",baseline.OrderBy(p=>p.Key,StringComparer.Ordinal).Take(20).Select(p=>new{pair=p.Key,volume_mm3=Math.Round(p.Value,6)}).ToArray()},
            {"checked_frame_indices",checkedIndices.ToArray()},
            {"checked_frame_count",checkedIndices.Count},
            {"new_or_increased_count",totalNewOrIncreased},
            {"frames",frameRows.ToArray()}
        };
    }

    static bool HasIndependentPlanarGuides(IEnumerable<double[]> normals,double[] axis) {
        if(normals==null||axis==null||axis.Length!=3||axis.Any(v=>double.IsNaN(v)||double.IsInfinity(v)))return false;
        double an=Math.Sqrt(axis.Sum(v=>v*v));
        if(an<1e-12)return false;
        var ax=axis.Select(v=>v/an).ToArray();
        var perp=new List<double[]>();
        foreach(var n in normals) {
            if(n==null||n.Length!=3||n.Any(v=>double.IsNaN(v)||double.IsInfinity(v)))continue;
            double nn=Math.Sqrt(n.Sum(v=>v*v));
            if(nn<1e-12)continue;
            var u=n.Select(v=>v/nn).ToArray();
            if(Math.Abs(u[0]*ax[0]+u[1]*ax[1]+u[2]*ax[2])>=1e-4)continue;
            foreach(var prev in perp)
                if(Math.Abs(u[0]*prev[0]+u[1]*prev[1]+u[2]*prev[2])<1-1e-3)return true;
            perp.Add(u);
        }
        return false;
    }

    static bool HasAxialPlanarLock(IEnumerable<double[]> normals,double[] axis) {
        if(normals==null||axis==null||axis.Length!=3||axis.Any(v=>double.IsNaN(v)||double.IsInfinity(v)))return false;
        double an=Math.Sqrt(axis.Sum(v=>v*v));
        if(an<1e-12)return false;
        var ax=axis.Select(v=>v/an).ToArray();
        foreach(var n in normals) {
            if(n==null||n.Length!=3||n.Any(v=>double.IsNaN(v)||double.IsInfinity(v)))continue;
            double nn=Math.Sqrt(n.Sum(v=>v*v));
            if(nn<1e-12)continue;
            var u=n.Select(v=>v/nn).ToArray();
            if(Math.Abs(u[0]*ax[0]+u[1]*ax[1]+u[2]*ax[2])>=1-1e-4)return true;
        }
        return false;
    }

    static bool ValidateMateChangeEntry(Dictionary<string,object> c,HashSet<int> ids,bool allowLockRotation) {
        if(c==null||c.Count!=6||!new[]{"native_feature_id","name","type","before","after","action"}.All(c.ContainsKey)||
           !(c["native_feature_id"] is int)||!(c["type"] is int)||!(c["before"] is bool)||!(c["after"] is bool)||
           !(c["name"] is string)||(bool)c["before"]==(bool)c["after"]||!ids.Add((int)c["native_feature_id"]))
            throw new CadFault("CONNECTION_REFERENCE_INVALID","既有配合修改字段、身份或前后状态无效。");
        bool lockChange=(c["action"] as string)=="set_lock_rotation";
        if((c["action"] as string)!="set_suppressed"&&(!lockChange||!allowLockRotation||(int)c["type"]!=1))
            throw new CadFault("CONNECTION_REFERENCE_INVALID","锁旋转只允许独立改造中已有的同心配合。");
        return lockChange;
    }

    static int VerifyLockRotationFeatureDelta(int id,IEnumerable<int> beforeIds,IEnumerable<int> afterIds) {
        var before=new HashSet<int>(beforeIds);var after=new HashSet<int>(afterIds);
        var added=after.Except(before).ToArray();var removed=before.Except(after).ToArray();
        if(added.Length==1&&removed.Length==1&&removed[0]==id)return added[0];
        if(added.Length==0&&removed.Length==0&&after.Contains(id))return id;
        throw new CadFault("CONNECTION_CREATE_FAILED","锁旋转后的原生配合增删超出确认范围。");
    }

    static void VerifyNewStudyMateMask(Dictionary<int,bool> expected,Dictionary<int,bool> observed,string stage) {
        if(observed.Count!=expected.Count||observed.Keys.Any(id=>!expected.ContainsKey(id)))
            throw new CadFault("STUDY_CONSTRAINT_STATE_UNVERIFIED","算例配合清单与记录不符。",new{stage,expected_count=expected.Count,observed_count=observed.Count});
        var changes=observed.Where(p=>p.Value!=expected[p.Key]).Select(p=>new{native_feature_id=p.Key,expected_suppressed=expected[p.Key],observed_suppressed=p.Value}).ToArray();
        if(changes.Length>0)
            throw new CadFault("STUDY_CONSTRAINT_STATE_UNVERIFIED","算例的配合压缩状态与记录不符。",new{stage,changed_count=changes.Length,examples=changes.Take(10).ToArray(),automatic_transfer_attempted=false});
    }

    static void VerifyStudyResetState(double timeS,bool active,bool requireActive,bool playing,int type,int fps,double durationS,int expectedType,int expectedFps,double expectedDurationS,string stage,string message) {
        if(Math.Abs(timeS)>1e-8||(requireActive&&!active)||playing||type!=expectedType||fps!=expectedFps||Math.Abs(durationS-expectedDurationS)>1e-8)
            throw new CadFault("STUDY_RESET_UNVERIFIED",message,new{stage,time_s=timeS,active,playing,type,fps,duration_s=durationS,expected_type=expectedType,expected_fps=expectedFps,expected_duration_s=expectedDurationS});
    }

    static void ValidateBasicMatePairRules(string type,bool lockRotation,string compA,string compB,bool fixedA,bool fixedB,bool refsValid) {
        if(!new[]{"coincident","concentric","distance","parallel","perpendicular"}.Contains(type))
            throw new CadFault("UNSUPPORTED_BASIC_MATE","仅支持同心、重合、距离、平行、垂直配合。");
        if(lockRotation&&type!="concentric")throw new CadFault("INVALID_MATE_OPTIONS","锁定旋转仅适用于同心配合。");
        if(compA==compB)throw new CadFault("MATE_SAME_COMPONENT","须选择两个不同零件实例。");
        if(fixedA&&fixedB)throw new CadFault("MATE_BOTH_COMPONENTS_FIXED","两个零件均固定，拒绝添加配合。");
        if(!refsValid)throw new CadFault("MATE_REFERENCE_TYPE_MISMATCH","同轴配合须选圆柱面或圆形边线；其余配合须选两个平面。");
    }

    static void ValidateExternalGearInputs(double numerator,double denominator,IDictionary<string,string> roles,IDictionary<string,string[]> groups,string[] stationary) {
        if(double.IsNaN(numerator)||double.IsInfinity(numerator)||double.IsNaN(denominator)||double.IsInfinity(denominator)||numerator<=0||denominator<=0||numerator>1000||denominator>1000)
            throw new CadFault("EXTERNAL_GEAR_RATIO_INVALID","齿轮比例必须为有限正数，分子分母各不超过1000。");
        if(roles==null||!roles.Keys.OrderBy(v=>v,StringComparer.Ordinal).SequenceEqual(new[]{"body","input_gear","input_shaft","output_gear","output_shaft"}))
            throw new CadFault("EXTERNAL_GEAR_REFERENCE_INVALID","角色集合无效。");
        if(groups==null||groups.Count!=2||!groups.ContainsKey("input")||!groups.ContainsKey("output")||
           groups.Values.Any(v=>v==null||v.Length<1||v.Length>6||v.Distinct().Count()!=v.Length)||
           groups["input"].Intersect(groups["output"]).Any()||groups.Values.Any(v=>v.Contains(roles["body"])))
            throw new CadFault("EXTERNAL_GEAR_REFERENCE_INVALID","两个轴系分组不能相交，且不能包含固定参考。");
        foreach(string side in new[]{"input","output"})
            if(!groups[side].Contains(roles[side+"_shaft"])||!groups[side].Contains(roles[side+"_gear"]))
                throw new CadFault("EXTERNAL_GEAR_REFERENCE_INVALID","轴和齿轮须在对应轴系中。");
        if(stationary==null||stationary.Length>128||stationary.Distinct().Count()!=stationary.Length||stationary.Intersect(groups.Values.SelectMany(v=>v)).Any())
            throw new CadFault("EXTERNAL_GEAR_REFERENCE_INVALID","静止侧与转子重叠或声明重复。");
    }

    static void ValidateConnectionApplyAuthorization(bool confirmed,bool requiresAlignment,bool alignmentConfirmed,bool consumed,bool testFault,int writeCount) {
        if(!confirmed)throw new CadFault("CONFIRMATION_REQUIRED","须确认基础连接方案和有界运动试验。");
        if(requiresAlignment&&!alignmentConfirmed)throw new CadFault("CONFIRMATION_REQUIRED","须单独确认当前方案中的初态微调及其预算，平面模式还须说明转角与零件边界位移。");
        if(!requiresAlignment&&alignmentConfirmed)throw new CadFault("CONNECTION_REFERENCE_INVALID","当前方案没有待授权的初态调整，未忽略额外授权。");
        if(consumed)throw new CadFault("TASK_ALREADY_EXECUTED","方案已消费。");
        if(testFault&&writeCount==0)throw new CadFault("CONNECTION_SCOPE_UNSUPPORTED","回滚夹具必须有待写入动作，不能将无写入当回滚验证。");
    }

    static bool ConnectionRigidTransform(double[] p) {
        if(p==null||p.Length!=16||p.Any(x=>double.IsNaN(x)||double.IsInfinity(x))||Math.Abs(p[12]-1)>1e-9||p.Skip(13).Any(x=>Math.Abs(x)>1e-9))return false;
        for(int i=0;i<3;i++)for(int j=0;j<3;j++)if(Math.Abs(Enumerable.Range(0,3).Sum(k=>p[3*i+k]*p[3*j+k])-(i==j?1:0))>1e-7)return false;
        double det=p[0]*(p[4]*p[8]-p[5]*p[7])-p[1]*(p[3]*p[8]-p[5]*p[6])+p[2]*(p[3]*p[7]-p[4]*p[6]);
        return Math.Abs(det-1)<1e-7;
    }

    static void RequireFrameAlignedClock(string studyName,bool active,double timeS,int fps) {
        if(active&&Math.Abs(timeS*fps-Math.Round(timeS*fps))>1e-5)
            throw new CadFault("ACTIVE_TIME_NOT_FRAME_ALIGNED","当前激活算例停在非输出帧时刻；请先显式 reset_study_time 归零，再求解或回放。",new{study=studyName,time_s=timeS,output_fps=fps,required_tool="reset_study_time",reason="native_sampling_stall_reproduced_on_revision_34_0_0"});
    }

    static string[] ExtractClashComponentNames(IDictionary<string,double> baseline,IDictionary<string,double> current,double thresholdMm3,int maxComponents=6) {
        if(baseline==null||current==null||maxComponents<=0)return new string[0];
        double deltaMin=Math.Max(thresholdMm3,0.01);
        var seen=new HashSet<string>(StringComparer.Ordinal);
        var names=new List<string>();
        foreach(var kv in current.OrderByDescending(p=>p.Value).ThenBy(p=>p.Key,StringComparer.Ordinal)) {
            double baseVol;
            bool existed=baseline.TryGetValue(kv.Key,out baseVol);
            bool hit=(!existed&&kv.Value>thresholdMm3)||(existed&&kv.Value-baseVol>deltaMin);
            if(!hit)continue;
            foreach(string part in kv.Key.Split('|')) {
                if(String.IsNullOrEmpty(part)||!seen.Add(part))continue;
                names.Add(part);
                if(names.Count>=maxComponents)return names.ToArray();
            }
        }
        return names.ToArray();
    }

    static double StopFrameTranslationMm(double[] a,double[] b) {
        if(a==null||b==null||a.Length<12||b.Length<12)return 0.0;
        double dx=b[9]-a[9],dy=b[10]-a[10],dz=b[11]-a[11];
        return Math.Sqrt(dx*dx+dy*dy+dz*dz)*1000.0;
    }

    static double StopFrameRotationDeg(double[] a,double[] b) {
        if(a==null||b==null||a.Length<9||b.Length<9)return 0.0;
        double trace=0.0;
        for(int i=0;i<9;i++)trace+=a[i]*b[i];
        double c=Math.Max(-1.0,Math.Min(1.0,(trace-1.0)/2.0));
        return Math.Acos(c)*180.0/Math.PI;
    }

    static void AttachIncompleteNativeTimes(CadFault fault,double[] times) {
        if(fault==null||times==null||times.Length<2)return;
        // .NET Framework Exception.Data requires [Serializable] values; never attach anonymous types.
        fault.Data["incomplete_native_times"]=(double[])times.Clone();
    }

    static double? FiniteRound(double v,int digits) {
        if(double.IsNaN(v)||double.IsInfinity(v))return null;
        return Math.Round(v,digits);
    }

    static Dictionary<string,object> BuildStopFrameObservation(
        IDictionary<string,double[]> pose0,
        IDictionary<string,double[]> poseLast,
        IDictionary<string,bool> roles,
        string drivenInstance,
        string referenceInstance,
        string driveKind,
        double? drivenSignedTravel,
        string travelUnit,
        int lastFrame,
        double lastTimeS,
        int expectedFrames,
        object[] stopMateHealth,
        Dictionary<string,object> stopInterference) {
        var moving=new List<Tuple<double,Dictionary<string,object>>>();
        double drivenMm=0.0,drivenDeg=0.0;
        bool drivenFound=false;
        if(pose0!=null&&poseLast!=null) {
            foreach(var kv in pose0) {
                double[] endPose;
                if(!poseLast.TryGetValue(kv.Key,out endPose))continue;
                double mm=StopFrameTranslationMm(kv.Value,endPose);
                double deg=StopFrameRotationDeg(kv.Value,endPose);
                if(double.IsNaN(mm)||double.IsInfinity(mm))mm=0.0;
                if(double.IsNaN(deg)||double.IsInfinity(deg))deg=0.0;
                bool isFixed=roles!=null&&roles.ContainsKey(kv.Key)&&roles[kv.Key];
                if(!String.IsNullOrEmpty(drivenInstance)&&kv.Key==drivenInstance) {
                    drivenMm=mm;drivenDeg=deg;drivenFound=true;
                }
                double score=Math.Max(mm,deg);
                if(score>1e-5||(!String.IsNullOrEmpty(drivenInstance)&&kv.Key==drivenInstance)) {
                    moving.Add(Tuple.Create(score,new Dictionary<string,object>{
                        {"instance",kv.Key},
                        {"translation_mm",FiniteRound(mm,6)},
                        {"rotation_deg",FiniteRound(deg,6)},
                        {"fixed",isFixed}
                    }));
                }
            }
        }
        var topMoving=moving.OrderByDescending(t=>t.Item1).ThenBy(t=>(string)t.Item2["instance"],StringComparer.Ordinal).Take(10).Select(t=>t.Item2).ToArray();
        int mateCount=0,mateErrors=0,mateWarnings=0;
        var mateIssues=new List<object>();
        if(stopMateHealth!=null) {
            mateCount=stopMateHealth.Length;
            foreach(var item in stopMateHealth) {
                if(item==null)continue;
                var type=item.GetType();
                var errProp=type.GetProperty("error");
                var warnProp=type.GetProperty("warning");
                int errVal=errProp!=null?Convert.ToInt32(errProp.GetValue(item,null)):0;
                bool warnVal=warnProp!=null&&Convert.ToBoolean(warnProp.GetValue(item,null));
                if(errVal!=0)mateErrors++;
                if(warnVal)mateWarnings++;
                if((errVal!=0||warnVal)&&mateIssues.Count<16)mateIssues.Add(item);
            }
        }
        var driven=new Dictionary<string,object>{
            {"instance",drivenInstance},
            {"reference_instance",referenceInstance},
            {"motion_kind",driveKind},
            {"found_in_poses",drivenFound},
            {"translation_mm",drivenFound?(object)FiniteRound(drivenMm,6):null},
            {"rotation_deg",drivenFound?(object)FiniteRound(drivenDeg,6):null},
            {"signed_travel",drivenSignedTravel.HasValue?(object)FiniteRound(drivenSignedTravel.Value,6):null},
            {"travel_unit",travelUnit}
        };
        var mateSummary=new Dictionary<string,object>{
            {"checked_mate_count",mateCount},
            {"error_count",mateErrors},
            {"warning_count",mateWarnings},
            {"issues",mateIssues.ToArray()}
        };
        return new Dictionary<string,object>{
            {"last_solved_frame",lastFrame},
            {"last_solved_time_s",FiniteRound(lastTimeS,6)},
            {"expected_frames",expectedFrames},
            {"driven_component",driven},
            {"top_moving_components",topMoving},
            {"moving_component_count",moving.Count},
            {"stop_frame_mate_health",mateSummary},
            {"stop_frame_interference",stopInterference},
            {"native_solver_stop_reason_api_available",false},
            {"cross_run_stop_point_variance_possible",true},
            {"scope","last_solved_native_frame_observation_not_proven_solver_root_cause"}
        };
    }

    static object PoseDifference(Dictionary<string,double[]> before,Dictionary<string,double[]> after) {
        OwnedAssemblyOpen.RequireSameInstances(before.Keys,after.Keys);
        return new{translation_m=before.Count==0?0:before.Max(p=>Math.Sqrt(Enumerable.Range(9,3).Sum(i=>Math.Pow(p.Value[i]-after[p.Key][i],2)))),rotation_coefficient_delta=before.Count==0?0:before.Max(p=>Enumerable.Range(0,9).Max(i=>Math.Abs(p.Value[i]-after[p.Key][i]))),maximum_transform_delta=before.Count==0?0:before.Max(p=>p.Value.Zip(after[p.Key],(a,b)=>Math.Abs(a-b)).Max())};
    }
}
