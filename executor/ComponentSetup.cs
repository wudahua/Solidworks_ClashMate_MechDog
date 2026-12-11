using System;
using System.Collections.Generic;
using System.Linq;
using System.Runtime.InteropServices;
using SolidWorks.Interop.sldworks;
using SolidWorks.Interop.swconst;
using SolidWorks.Interop.swmotionstudy;

public partial class Cad {
    const int SetupLimit=128;
    const int SetupTargetLimit=16;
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
    sealed class SetupPlan {
        public string ModelId;
        public int Revision;
        public bool Consumed;
        public SetupState Before;
        public ConfigurationWriteScope ConfigurationScope;
        public SetupChange[] Changes;
        public Dictionary<string,string> Files;
    }
    readonly Dictionary<string,SetupPlan> componentSetupPlans=new Dictionary<string,SetupPlan>();

    static void RequireSetup(bool condition,string reason) {
        if(!condition)throw new CadFault("COMPONENT_SETUP_UNVERIFIED","未核验组件设置的作用域或结果。",new{reason});
    }
    SetupState ReadSetup(UserModel model,IModelDoc2 doc,HashSet<int> scopedNewMates=null,bool verifyConfiguration=false) {
        Fingerprint(doc,model.Path);
        var components=UserComponents(doc);
        RequireSetup(components.Length>1&&components.Length<=SetupLimit,"component_budget_required");
        var files=new HashSet<string>(model.Files,StringComparer.OrdinalIgnoreCase);
        var rows=new Dictionary<string,SetupOccurrence>(StringComparer.Ordinal);
        foreach(var component in components) {
            string path=component.GetPathName(),name=component.Name2;
            var referenced=component.GetModelDoc2() as IModelDoc2;
            bool assembly=path.EndsWith(".sldasm",StringComparison.OrdinalIgnoreCase);
            int suppression=component.GetSuppression2();
            RequireSetup(files.Contains(path)&&referenced!=null&&!component.IsSuppressed()&&!component.IsVirtual&&!component.IsSpeedPak&&
                (suppression==(int)swComponentSuppressionState_e.swComponentResolved||suppression==(int)swComponentSuppressionState_e.swComponentFullyResolved),
                "requires_resolved_owned_external_components");
            string id=GTComponentId(doc,component);var parent=component.GetParent() as IComponent2;
            bool root=parent==null||parent.IsRoot(),pattern=component.IsPatternInstance(),envelope=component.IsEnvelope();
            RequireSetup(!verifyConfiguration||(root&&!assembly&&!pattern&&!envelope),"configuration_write_requires_flat_external_parts");
            int solving=assembly?component.Solving:-1;
            RequireSetup(!assembly||solving==0||solving==1,"subassembly_solving_state_unavailable");
            rows.Add(id,new SetupOccurrence{Name=name,TopLevel=root,Assembly=assembly,Pattern=pattern,
                Envelope=envelope,Fixed=component.IsFixed(),Solving=solving,Identity=Json.Serialize(new{name,path,
                    parent_id=root?null:GTComponentId(doc,parent),configuration=component.ReferencedConfiguration,
                    suppression,visibility=component.Visible,excluded_from_bom=component.ExcludeFromBOM,pattern,envelope})});
        }
        var studies=StudyStates(doc);
        RequireSetup(studies.All(s=>Math.Abs(s.time_s)<1e-8),"historical_studies_must_be_at_zero_time");
        RequireMatesHealthy(doc);
        var configuration=doc.ConfigurationManager.ActiveConfiguration;
        var parentConfiguration=verifyConfiguration?configuration.GetParent() as IConfiguration:null;
        string parameters=ImportMateParameters(doc),references=null;
        if(verifyConfiguration) {
            var all=EGAllMates(doc);
            if(scopedNewMates!=null) {
                var newFeatures=all.Where(f=>scopedNewMates.Contains(f.GetID())).ToArray();
                RequireSetup(newFeatures.Length==scopedNewMates.Count&&newFeatures.All(EGSuppressed),
                    "scoped_mate_is_active_in_other_configuration");
                var rowsWithoutNew=Json.Deserialize<Dictionary<string,object>[]>(parameters)
                    .Where(row=>!scopedNewMates.Contains(Convert.ToInt32(row["id"]))).ToArray();
                parameters=Json.Serialize(rowsWithoutNew);
                all=all.Where(f=>!scopedNewMates.Contains(f.GetID())).ToArray();
            }
            references=ProbeWorkingState.MateIdentity(doc,all);
        }
        return new SetupState{Configuration=configuration.Name,ConfigurationParent=parentConfiguration==null?null:parentConfiguration.Name,
            Components=rows,Poses=Transforms(doc),Mates=parameters,MateReferences=references,
            Studies=Json.Serialize(studies.OrderBy(s=>s.name,StringComparer.Ordinal).Select(s=>new {s.name,s.time_s,s.fps,s.duration_s,s.type}).ToArray())};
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
        if(id==null||!state.Components.TryGetValue(id,out row)||!row.TopLevel||row.Pattern||row.Envelope||
            (action=="ground"?(row.Assembly||row.Fixed):(!row.Assembly||row.Fixed||row.Solving!=0)))
            throw new CadFault("COMPONENT_SETUP_UNVERIFIED","目标须为可写入的顶层浮动零件或刚性子装配。",new{component_id=id,action,reason="invalid_or_already_applied_target",write_dispatched=false});
        return new SetupChange{component_id=id,instance=row.Name,action=action};
    }
    void VerifySetupScope(UserModel model,IModelDoc2 doc,SetupPlan plan,IEnumerable<SetupChange> changes,string stage) {
        var scope=plan.ConfigurationScope;
        if(scope!=null)VerifyOtherConfigurations(scope,ReadConfigurationWriteScope(model,doc),stage);
        VerifySetup(plan.Before,ReadSetup(model,doc,null,scope!=null),changes,stage);
    }
    public object PreviewComponentSetup(string id,string groundId,string[] flexibleIds) {
        RequireSetup(flexibleIds.Length<=SetupTargetLimit&&flexibleIds.Distinct(StringComparer.Ordinal).Count()==flexibleIds.Length&&
            !flexibleIds.Contains(groundId)&&(!String.IsNullOrEmpty(groundId)||flexibleIds.Length>0),"invalid_or_duplicate_targets");
        var model=GetUserModel(id);
        using(var scope=new Scope(this,model.Path,null)) {
            VerifyUserSources(model);
            var doc=scope.Doc;
            ConfigurationWriteScope configurationScope=null;
            if(doc.GetConfigurationCount()!=1) {
                RequireSetup(!String.IsNullOrEmpty(groundId)&&flexibleIds.Length==0,"configuration_write_supports_ground_only");
                RequireSetup(Sw.RevisionNumber()==ConfigurationGroundRevision,"configuration_ground_revision_unverified");
                var original=ReadSetup(model,doc,null,true);
                configurationScope=ReadConfigurationWriteScope(model,doc);
                VerifySetup(original,ReadSetup(model,doc,null,true),new SetupChange[0],"after_configuration_observation");
            }
            var before=ReadSetup(model,doc,null,configurationScope!=null);
            var changes=new List<SetupChange>();
            if(!String.IsNullOrEmpty(groundId))changes.Add(SetupTarget(before,groundId,"ground"));
            changes.AddRange(flexibleIds.Select(v=>SetupTarget(before,v,"make_flexible")));
            var planId=Guid.NewGuid().ToString("N");
            componentSetupPlans.Add(planId,new SetupPlan{ModelId=id,Revision=model.Revision,Before=before,Changes=changes.ToArray(),ConfigurationScope=configurationScope,
                Files=model.Files.ToDictionary(p=>p,FileHash,StringComparer.OrdinalIgnoreCase)});
            return new{plan_id=planId,model_id=id,component_changes=changes,expected_added_mates=0,
                component_count=before.Components.Count,configuration=before.Configuration,
                protected_configurations=configurationScope==null?new string[0]:configurationScope.OtherNames,
                requires_explicit_confirmation=true,write_dispatched=false,motion_verified=false};
        }
    }
    void WriteSetupChange(IModelDoc2 doc,SetupChange change,bool configurationScoped) {
        var component=UserComponents(doc).SingleOrDefault(c=>GTComponentId(doc,c)==change.component_id);
        RequireSetup(component!=null,"native_target_identity_changed");
        var assembly=(IAssemblyDoc)doc;
        doc.ClearSelection2(true);
        bool uncertain=false;
        try {
            var selection=(ISelectionMgr)doc.SelectionManager;
            RequireSetup(component.Select4(false,null,false)&&selection.GetSelectedObjectCount2(-1)==1,"native_selection_failed");
            var selected=selection.GetSelectedObject6(1,-1) as IComponent2;
            RequireSetup(selected!=null&&GTComponentId(doc,selected)==change.component_id,"native_selection_identity_changed");
            if(change.action=="ground") {
                if(configurationScoped)WriteCurrentConfigurationGround(doc);
                else assembly.FixComponent();
            } else {
                bool accepted=assembly.CompConfigProperties5(component.GetSuppression2(),(int)swComponentSolvingOption_e.swComponentFlexibleSolving,
                    component.Visible!=(int)swComponentVisibilityState_e.swComponentHidden,true,component.ReferencedConfiguration,
                    component.ExcludeFromBOM,component.IsEnvelope());
                RequireSetup(accepted,"native_flexible_write_rejected");
            }
        } catch(COMException) {uncertain=true;throw;}
        catch(NativeCommandStateException) {uncertain=true;throw;}
        finally {if(!uncertain)doc.ClearSelection2(true);}
    }
    public object ApplyComponentSetup(string planId,bool confirmed,bool testFault=false) {
        SetupPlan plan;
        if(!componentSetupPlans.TryGetValue(planId,out plan)||plan.Consumed)throw new CadFault("CONNECTION_PLAN_STALE","组件设置方案已失效。");
        if(!confirmed)throw new CadFault("CONFIRMATION_REQUIRED","须确认具体的接地件或柔性子装配实例。");
        if(testFault&&System.Environment.GetEnvironmentVariable("SW_MCP_FAULT_TESTS")!="1")throw new Exception("FAULT_TESTS_DISABLED");
        var model=GetUserModel(plan.ModelId);var before=plan.Before;var none=new SetupChange[0];
        if(model.Revision!=plan.Revision||plan.Files.Any(f=>FileHash(f.Key)!=f.Value))
            throw new CadFault("CONNECTION_PLAN_STALE","组件设置方案的副本自预演后已变化。");
        using(var scope=new Scope(this,model.Path,null)) {
            VerifyUserSources(model);
            VerifySetupScope(model,scope.Doc,plan,none,"before_checkpoint");
        }
        var checkpoint=Json.Deserialize<Dictionary<string,object>>(Json.Serialize(CreateUserCheckpoint(model.Id)));
        string cp=(string)checkpoint["checkpoint_id"];
        plan.Consumed=true;
        LastOperationRestoration="pending";
        int completed=0;
        try {
            using(var scope=new Scope(this,model.Path,null)) {
                var doc=scope.Doc;
                try {
                    var manager=(IMotionStudyManager)doc.Extension.GetMotionStudyManager();
                    string language=Sw.GetCurrentLanguage(),tab=language=="english"?"Model":language=="chinese-simplified"||language=="chinese"?"模型":null;
                    RequireSetup(tab!=null&&!Names(manager).Contains(tab)&&manager.ActivateMotionStudy(tab)&&!StudyStates(doc).Any(s=>s.active),"model_tab_not_verified");
                    VerifySetupScope(model,doc,plan,none,"before_write");
                    foreach(var change in plan.Changes) {
                        Progress(activeJobId,"component_setup_write",completed,plan.Changes.Length,null);
                        WriteSetupChange(doc,change,plan.ConfigurationScope!=null);
                        completed++;
                    }
                    RequireSetup(doc.EditRebuild3(),"component_setup_rebuild_failed");
                    VerifySetupScope(model,doc,plan,plan.Changes,"after_rebuild");
                    Progress(activeJobId,"component_setup_save_reopen",completed,plan.Changes.Length,null);
                    doc.SetSaveFlag();Save(doc,model.Path);
                    VerifySetupScope(model,doc,plan,plan.Changes,"after_save");
                    if(testFault)throw new CadFault("COMPONENT_SETUP_TEST_FAULT","测试夹具在保存后触发回滚。");
                } catch(Exception error) {scope.DeferRestoration(error);throw;}
            }
            CloseUserDocuments(model.Files);
            using(var reopened=new Scope(this,model.Path,null)) {
                RequireSetup(reopened.Doc.EditRebuild3(),"reopened_rebuild_failed");
                VerifySetupScope(model,reopened.Doc,plan,plan.Changes,"after_reopen");
            }
            VerifyUserSources(model);
            RequireSetup(plan.Files.Where(f=>!String.Equals(f.Key,model.Path,StringComparison.OrdinalIgnoreCase)).All(f=>FileHash(f.Key)==f.Value),
                "dependent_files_changed");
            model.Revision++;SaveUserModel(model);LastOperationRestoration="restored";
            return new{model_id=model.Id,checkpoint_id=cp,component_changes=plan.Changes,added_mates=0,mate_inventory_verified=true,
                configuration=before.Configuration,protected_configurations=plan.ConfigurationScope==null?new string[0]:plan.ConfigurationScope.OtherNames,
                other_configurations_verified=plan.ConfigurationScope!=null,
                component_setup_verified=true,reopened_verified=true,source_files_unchanged=true,dependent_files_unchanged=true,motion_verified=false};
        } catch(Exception failure) {
            if(failure is COMException||failure is NativeCommandStateException||LastContextRestoration=="unknown") {
                LastOperationRestoration="unknown";throw;
            }
            try {
                RestoreUserCheckpoint(model.Id,cp);
                using(var restored=new Scope(this,model.Path,null))VerifySetupScope(model,restored.Doc,plan,none,"after_rollback");
                VerifyUserSources(model);
            } catch(Exception rollback) {
                LastOperationRestoration="unknown";
                throw new CadFault("CONNECTION_NATIVE_UNKNOWN","组件设置失败后无法核验恢复。",new{checkpoint_id=cp,completed,
                    original_failure=FailureEvidence(failure),rollback_failure=FailureEvidence(rollback)});
            }
            LastOperationRestoration="restored";
            throw new CadFault("COMPONENT_SETUP_ROLLED_BACK","组件设置未通过，已恢复原固定状态和子装配求解方式。",new{checkpoint_id=cp,
                applied_before_rollback=completed,original_failure=FailureEvidence(failure),rollback_verified=true});
        }
    }
}
