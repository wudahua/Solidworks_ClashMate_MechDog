using System;
using System.Collections.Generic;
using System.Linq;
using System.Runtime.InteropServices;
using SolidWorks.Interop.sldworks;

public partial class Cad {
    readonly Dictionary<string,LoopPlan> loopPlans=new Dictionary<string,LoopPlan>();

    static string[] HingeEdges(IModelDoc2 doc,IFeature f,int type) {
        var mate=f.GetSpecificFeature2() as IMate2;
        RequireAssemblyRepair(mate!=null&&mate.Type==type&&mate.GetMateEntityCount()==2,"loop_mate_identity");
        return Enumerable.Range(0,2).Select(i=>{
            var end=mate.MateEntity(i);
            var edge=end.Reference as IEdge;
            var owner=end.ReferenceComponent as IComponent2;
            RequireAssemblyRepair(edge!=null&&owner!=null&&!owner.IsFixed()&&((ICurve)edge.GetCurve()).IsCircle(),"loop_requires_floating_circles");
            var data=doc.Extension.GetPersistReference3(edge) as byte[];
            RequireAssemblyRepair(data!=null&&data.Length>0,"loop_edge_not_bound");
            return Convert.ToBase64String(data);
        }).OrderBy(s=>s,StringComparer.Ordinal).ToArray();
    }

    sealed class LoopHealth {
        public int[] affected {get;set;}
        public string[] invalid {get;set;}
        public string signature {get;set;}
    }
    LoopHealth ReadLoopHealth(IModelDoc2 doc) {
        var mates=EGAllMates(doc).OrderBy(f=>f.GetID()).Select(f=>{
            bool warning;int code=f.GetErrorCode2(out warning);
            return new{id=f.GetID(),code,warning,suppressed=EGSuppressed(f)};
        }).ToArray();
        var parts=UserComponents(doc).Select(c=>new{name=c.Name2,state=c.GetConstrainedStatus()}).OrderBy(c=>c.name,StringComparer.Ordinal).ToArray();
        return new LoopHealth {affected=mates.Where(m=>m.code!=0||m.warning).Select(m=>m.id).ToArray(),
            invalid=parts.Where(p=>p.state==6).Select(p=>p.name).ToArray(),signature=StableId("loop_",Json.Serialize(new{mates,parts}))};
    }

    sealed class LoopPattern {
        public int native_feature_id {get;set;}
        public string name {get;set;}
        public string type {get;set;}
        public bool suppressed {get;set;}
        public string[] seed_component_ids {get;set;}
        public RepairFeature[] child_features {get;set;}
    }
    string LoopPatternSignature(IModelDoc2 doc,AssemblyRepairEvidence state,IEnumerable<int> targets) {
        RequireAssemblyRepair(state.Mirrors.Count==0,"loop_mirror_unsupported");
        if(state.PatternOccurrences.Length==0)return "";
        var tree=Json.Deserialize<RepairStructure>(Json.Serialize(AssemblyStructureObservation(doc)));
        var patterns=Json.Deserialize<LoopPattern[]>(Json.Serialize(tree.patterns));
        var members=tree.components.Where(o=>o.is_pattern_instance).ToDictionary(o=>o.native_feature_id);
        var regular=new HashSet<string>(tree.components.Where(o=>!o.is_pattern_instance).Select(o=>o.component_id));
        var children=patterns.SelectMany(p=>p.child_features).ToArray();
        RequireAssemblyRepair(!tree.feature_inventory_truncated&&tree.issues.Length==0&&tree.mirrors.Length==0&&
            patterns.Length>0&&patterns.All(p=>p.type=="LocalLPattern"&&!p.suppressed&&p.child_features.Length>0&&
                p.child_features.Length<256&&p.seed_component_ids.Length>0&&p.seed_component_ids.All(regular.Contains))&&
            new HashSet<string>(members.Values.Select(o=>o.instance)).SetEquals(state.PatternOccurrences)&&
            children.Length==members.Count&&children.Select(o=>o.native_feature_id).Distinct().Count()==members.Count&&
            children.All(c=>c.type=="ReferencePattern"&&members.ContainsKey(c.native_feature_id)&&members[c.native_feature_id].instance==c.name),
            "loop_unresolved_pattern");
        var seeds=new HashSet<string>(patterns.SelectMany(p=>p.seed_component_ids));
        foreach(var f in EGAllMates(doc).Where(v=>targets.Contains(v.GetID()))) {
            var mate=(IMate2)f.GetSpecificFeature2();
            foreach(int i in new[]{0,1}) {
                var c=(IComponent2)mate.MateEntity(i).ReferenceComponent;
                RequireAssemblyRepair(!c.IsPatternInstance()&&!seeds.Contains(GTComponentId(doc,c)),"loop_pattern_endpoint");
            }
        }
        return StableId("pattern_",Json.Serialize(patterns.OrderBy(o=>o.native_feature_id).Select(p=>new{
            p.native_feature_id,p.name,seeds=p.seed_component_ids.OrderBy(z=>z),children=p.child_features.OrderBy(z=>z.native_feature_id)}).ToArray()));
    }
    object PreviewLoopProbe(UserModel m,Dictionary<string,object> data) {
        RequireAssemblyRepair(data.Count==3&&data["loop_probe"] is bool&&(bool)data["loop_probe"],"invalid_loop_request");
        using(var scope=new Scope(this,m.Path,null)) {
            var doc=scope.Doc;
            ValidateDeferredCommandDocuments(m);VerifyUserSources(m);
            var sig=MateSignature(m,doc);
            RequireAssemblyRepair(sig==data["reference_state_signature"] as string&&!StudyStates(doc).Any(s=>s.active),"loop_observation_changed");
            var before=AssemblyRepairState(m,doc,true);
            var changes=ReadConnectionMateChanges(doc,data);
            RequireAssemblyRepair(changes.Count>0&&changes.Count<=4,"loop_probe_budget");
            var all=EGAllMates(doc).ToDictionary(f=>f.GetID());
            var refs=new Dictionary<int,string[]>();
            foreach(var c in changes) {
                int id=(int)c["native_feature_id"];var f=all[id];bool warning;f.GetErrorCode2(out warning);
                RequireAssemblyRepair(warning&&(int)c["type"]==0&&!(bool)c["before"]&&(bool)c["after"],"loop_not_active_warning");
                refs.Add(id,HingeEdges(doc,f,0));
            }
            ConnectionExpectedMateParameters(before.MateParameters,changes);
            var token=Guid.NewGuid().ToString("N");
            loopPlans[token]=new LoopPlan{Model=m.Id,Initial=before,Signature=sig,Health=ReadLoopHealth(doc).signature,
                Changes=changes,References=refs,Files=m.Files.ToDictionary(k=>k,FileHash),PatternSignature=LoopPatternSignature(doc,before,refs.Keys)};
            return new{plan_id=token,model_id=m.Id,mate_changes=changes,write_dispatched=false,requires_explicit_confirmation=true};
        }
    }

    void VerifyLoopBaseline(UserModel m,IModelDoc2 doc,LoopPlan p,string stage) {
        ValidateDeferredCommandDocuments(m);
        p.Initial.Verify(AssemblyRepairState(m,doc,true),p.Initial.Mates,p.Initial.MateParameters,new int[0],false,stage);
        RequireAssemblyRepair(ReadLoopHealth(doc).signature==p.Health,"loop_original_health_changed");
        RequireAssemblyRepair(LoopPatternSignature(doc,p.Initial,p.References.Keys)==p.PatternSignature,"loop_pattern_changed");
        var fs=EGAllMates(doc).ToDictionary(f=>f.GetID());
        RequireAssemblyRepair(p.References.All(a=>HingeEdges(doc,fs[a.Key],0).SequenceEqual(a.Value)),"loop_original_edges_changed");
    }

    object RunLoopOperation(string token,bool confirmed) {
        if(!confirmed)throw new CadFault("CONFIRMATION_REQUIRED","逐项试验与保留改造分别确认。");
        var plan=loopPlans[token];loopPlans.Remove(token);
        var model=GetUserModel(plan.Model);
        using(var scope=new Scope(this,model.Path,null)) {
            VerifyUserSources(model);
            RequireAssemblyRepair(MateSignature(model,scope.Doc)==plan.Signature&&plan.Files.All(k=>FileHash(k.Key)==k.Value),"loop_plan_stale");
            VerifyLoopBaseline(model,scope.Doc,plan,"before_checkpoint");
        }
        var checkpoint=Json.Deserialize<Dictionary<string,object>>(Json.Serialize(CreateUserCheckpoint(model.Id)));
        string checkpointId=(string)checkpoint["checkpoint_id"];
        LastOperationRestoration="pending";
        try {
            object note;
            using(var scope=new Scope(this,model.Path,null)) {
                try {
                    var doc=scope.Doc;
                    VerifyLoopBaseline(model,doc,plan,"before_loop_operation");
                    RequireAssemblyRepair(!StudyStates(doc).Any(s=>s.active),"loop_requires_model_tab");
                    plan.Files=model.Files.ToDictionary(k=>k,FileHash);
                    note=plan.Replace?ReplaceLoopJoint(model,doc,plan):ProbeLoopJoints(model,doc,plan);
                } catch(Exception ex){scope.DeferRestoration(ex);throw;}
            }
            if(plan.Replace) {
                ValidateDeferredCommandDocuments(model);CloseUserDocuments(model.Files);
                using(var reopened=new Scope(this,model.Path,null)) {
                    RequireAssemblyRepair(reopened.Doc.ForceRebuild3(false),"loop_reopen_rebuild");
                    note=CheckLoopReplacement(model,reopened.Doc,plan,true);
                }
                model.Revision++;SaveUserModel(model);
            }
            VerifyUserSources(model);
            RequireAssemblyRepair(plan.Files.All(k=>(plan.Replace&&k.Key==model.Path)||FileHash(k.Key)==k.Value),"loop_files_changed");
            LastOperationRestoration="restored";
            return new{model_id=model.Id,checkpoint_id=checkpointId,loop_result=note,source_files_unchanged=true,motion_verified=false};
        } catch(Exception failure) {
            if(failure is COMException||failure is NativeCommandStateException||LastContextRestoration=="unknown"){
                LastOperationRestoration="unknown";throw;
            }
            try{RestoreUserCheckpoint(model.Id,checkpointId);}
            catch(Exception rollback){
                LastOperationRestoration="unknown";
                throw new CadFault("CONNECTION_NATIVE_UNKNOWN","闭环核对失败，恢复状态未知。",new{checkpointId,original_failure=FailureEvidence(failure),rollback_failure=FailureEvidence(rollback)});
            }
            LastOperationRestoration="restored";
            throw new CadFault("ASSEMBLY_REPAIR_ROLLED_BACK","闭环试验未通过，已恢复检查点。",new{checkpointId,original_failure=FailureEvidence(failure),rollback_verified=true});
        }
    }

    object ProbeLoopJoints(UserModel model,IModelDoc2 doc,LoopPlan p) {
        var trials=new List<object>();var clean=new List<int>();
        foreach(var c in p.Changes) {
            var id=(int)c["native_feature_id"];
            Progress(activeJobId,"loop_probe_restore",trials.Count,p.Changes.Count,null);
            var f=EGAllMates(doc).Single(t=>t.GetID()==id);
            RequireAssemblyRepair(!EGSuppressed(f)&&f.SetSuppression2(0,1,null)&&EGSuppressed(f),"loop_suppression_failed");
            bool rebuilt=doc.ForceRebuild3(false);
            var health=ReadLoopHealth(doc);
            var expected=ConnectionExpectedMateParameters(p.Initial.MateParameters,new List<Dictionary<string,object>>{c});
            p.Initial.Verify(AssemblyRepairState(model,doc,true),p.Initial.Mates,expected,new int[0],false,"one_mate_suppressed");
            ValidateDeferredCommandDocuments(model);
            f=EGAllMates(doc).Single(t=>t.GetID()==id);
            RequireAssemblyRepair(EGSuppressed(f)&&f.SetSuppression2(1,1,null)&&!EGSuppressed(f),"loop_restore_refused");
            doc.ForceRebuild3(false);
            VerifyLoopBaseline(model,doc,p,"after_single_restore");
            if(rebuilt&&health.affected.Length==0&&health.invalid.Length==0)clean.Add(id);
            trials.Add(new{native_feature_id=id,rebuilt,remaining_issues=health.affected.Length,
                affected_feature_ids=health.affected.Take(20).ToArray(),affected_ids_truncated=health.affected.Length>20,
                invalid_components=health.invalid.Length,restored=true});
        }
        string next=null;
        if(clean.Count==1){
            next=Guid.NewGuid().ToString("N");
            // The probe must finish as a probe. A separate one-shot plan
            // may be consumed only by the next confirmed command.
            loopPlans.Add(next,p.Replacement(clean.Single(),MateSignature(model,doc)));
        }
        return new{trials,restored=true,added_mates=0,replacement_plan_id=next,
            replacement_feature_id=clean.Count==1?(int?)clean[0]:null};
    }

    object ReplaceLoopJoint(UserModel model,IModelDoc2 doc,LoopPlan p) {
        var id=(int)p.Changes.Single()["native_feature_id"];
        var f=EGAllMates(doc).Single(t=>t.GetID()==id);
        RequireAssemblyRepair(!EGSuppressed(f)&&f.SetSuppression2(0,1,null)&&EGSuppressed(f)&&doc.ForceRebuild3(false),"loop_disable_refused");
        RequireMatesHealthy(doc);
        ValidateDeferredCommandDocuments(model);
        doc.ClearSelection2(true);
        try {
            var sm=(ISelectionMgr)doc.SelectionManager;
            var select=sm.CreateSelectData();select.Mark=1;
            var axes=new List<double[]>();
            foreach(string reference in p.References[id]){
                int error;
                var obj=doc.Extension.GetObjectByPersistReference3(Convert.FromBase64String(reference),out error);
                RequireAssemblyRepair(error==0&&obj is IEdge&&((IEntity)obj).Select4(true,select),"loop_edge_reselection");
                axes.Add((double[])CircularMateGeometry(doc,(IEdge)obj)["axis_global"]);
            }
            RequireAssemblyRepair(axes.Count==2&&sm.GetSelectedObjectCount2(1)==2&&sm.GetSelectedObjectCount2(-1)==2,"loop_selection_count");
            var alignment=LoopPlan.CircleAlignment(axes[0],axes[1]);
            RequireAssemblyRepair(alignment>=0,"loop_edge_orientation");
            int status;
            var result=((IAssemblyDoc)doc).AddMate5(1,alignment,false,0,0,0,1,1,0,0,0,false,false,0,out status);
            RequireAssemblyRepair(result!=null&&status==1,"loop_add_failed");
        } finally {doc.ClearSelection2(true);}
        RequireAssemblyRepair(doc.ForceRebuild3(false),"loop_rebuild");
        CheckLoopReplacement(model,doc,p,false);
        Save(doc,model.Path);
        return CheckLoopReplacement(model,doc,p,false);
    }

    object CheckLoopReplacement(UserModel model,IModelDoc2 doc,LoopPlan p,bool reopened) {
        ValidateDeferredCommandDocuments(model);
        var id=(int)p.Changes.Single()["native_feature_id"];
        var after=AssemblyRepairState(model,doc,true);
        var fs=EGAllMates(doc).ToDictionary(f=>f.GetID());
        var additions=fs.Keys.Except(p.Initial.Mates.Keys).ToArray();
        RequireAssemblyRepair(additions.Length==1&&fs.ContainsKey(id),"loop_replacement_inventory");
        var added=additions[0];
        var lockData=fs[added].GetDefinition() as IConcentricMateFeatureData;
        RequireAssemblyRepair(EGSuppressed(fs[id])&&!EGSuppressed(fs[added])&&lockData!=null&&!lockData.LockRotation&&
            HingeEdges(doc,fs[added],1).SequenceEqual(p.References[id])&&HingeEdges(doc,fs[id],0).SequenceEqual(p.References[id]),"loop_edge_or_lock_mismatch");
        var expected=ConnectionExpectedMateParameters(p.Initial.MateParameters,p.Changes);
        after.Mates.Remove(added);
        after.MateParameters=Json.Serialize(Json.Deserialize<List<Dictionary<string,object>>>(after.MateParameters)
            .Where(m=>Convert.ToInt32(m["id"])!=added).ToArray());
        p.Initial.Verify(after,p.Initial.Mates,expected,new int[0],false,reopened?"loop_reopen":"loop_verify");
        RequireAssemblyRepair(LoopPatternSignature(doc,after,p.References.Keys)==p.PatternSignature,"loop_pattern_changed");
        var health=ReadLoopHealth(doc);
        RequireAssemblyRepair(health.affected.Length==0&&health.invalid.Length==0,"loop_health_failed");
        return new{inactive_id=id,active_id=added,added_mates=1,same_edges=true,rotation_unlocked=true,
            path_case_changes=p.Initial.ObservedPaths.Keys.Where(k=>p.Initial.ObservedPaths[k]!=after.ObservedPaths[k]).ToArray(),
            reopened_verified=reopened,original_inventory_verified=true,poses_verified=true};
    }
}
