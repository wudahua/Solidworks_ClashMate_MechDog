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

    static string FlexiblePinTrialMode(bool paired,int flexibleLayers,int ancestorFlexibleLayers,int sharedDocumentInstances,int limits,int pins,bool referenceFixed,bool oppositeLink,double requestedDegrees) {
        if(!(requestedDegrees>0)||pins!=1||flexibleLayers<1||ancestorFlexibleLayers<1||sharedDocumentInstances<1)return null;
        if(paired) {
            if(requestedDegrees>7||limits!=0||referenceFixed||!oppositeLink)return null;
            return "paired_flexible_opposite_link_trial";
        }
        if(requestedDegrees>6)return null;
        bool direct=limits==1;
        bool fourBar=limits==0&&!referenceFixed&&oppositeLink;
        if(!direct&&!fourBar)return null;
        if(direct&&flexibleLayers==ancestorFlexibleLayers&&sharedDocumentInstances==1)
            return "single_flexible_limited_pivot_trial";
        return "scoped_flexible_branch_rotary_trial";
    }

    static object PoseDifference(Dictionary<string,double[]> before,Dictionary<string,double[]> after) {
        OwnedAssemblyOpen.RequireSameInstances(before.Keys,after.Keys);
        return new{translation_m=before.Count==0?0:before.Max(p=>Math.Sqrt(Enumerable.Range(9,3).Sum(i=>Math.Pow(p.Value[i]-after[p.Key][i],2)))),rotation_coefficient_delta=before.Count==0?0:before.Max(p=>Enumerable.Range(0,9).Max(i=>Math.Abs(p.Value[i]-after[p.Key][i]))),maximum_transform_delta=before.Count==0?0:before.Max(p=>p.Value.Zip(after[p.Key],(a,b)=>Math.Abs(a-b)).Max())};
    }
}
