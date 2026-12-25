using System;
using System.IO;
using System.Linq;
using System.Collections;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using SolidWorks.Interop.sldworks;
using SolidWorks.Interop.swmotionstudy;

// Registered isolated assemblies only. No gear roles or Motion Calculate.
public partial class Cad {
    class ConnectionPlan {
        public ConfigurationWriteScope ConfigurationScope;
        public string Id,ModelId,Signature,OriginalParameters;public int Revision;
        public bool Consumed;public List<Dictionary<string,object>> Actions,Goals,FixedChanges,MateChanges;
        public Dictionary<string,double[]> Poses;public Dictionary<string,bool> Fixed,ExpectedFixed;
        public InitialTranslationGuard InitialTranslation;public Dictionary<string,double[]> AlignedPoses;public Dictionary<string,string> Names;
        public ConnectionBatchScope Batch;
        public ConnectionMotionPlot MotionPlot;
        public int[] OriginalMateIds;public ConnectionInternalWitness HierarchyWitness;public object SignatureIdentity;
    }
    readonly Dictionary<string,ConnectionPlan> connectionPlans=new Dictionary<string,ConnectionPlan>();
    readonly HashSet<string> connectionModelScopes=new HashSet<string>();
    readonly Dictionary<string,List<Dictionary<string,object>>> connectionTrialGoals=new Dictionary<string,List<Dictionary<string,object>>>();
    string ConnectionModelTab() {
        string language=Sw.GetCurrentLanguage();
        string tab=language=="english"?"Model":language=="chinese-simplified"||language=="chinese"?"模型":null;
        if(tab==null)throw new CadFault("CONNECTION_SCOPE_UNSUPPORTED","当前语言的模型标签尚未核验。");
        return tab;
    }
    void RequireConnectionModelScope(UserModel m,IModelDoc2 doc) {
        var manager=(IMotionStudyManager)doc.Extension.GetMotionStudyManager();string tab=ConnectionModelTab();
        if(!connectionModelScopes.Contains(m.Id)||Names(manager).Contains(tab)||StudyStates(doc).Any(v=>v.active))
            throw new CadFault("CONNECTION_SCOPE_UNSUPPORTED","有界试验要求本次已验证的装配模型作用域，不在历史算例中移动。");
    }
    object PrepareConnectionModelScope(UserModel m,IModelDoc2 doc) {
        var before=Transforms(doc);string mates=ImportMateParameters(doc);
        var states=StudyStates(doc);string clocks=Json.Serialize(states.Select(v=>new{v.name,v.time_s}).OrderBy(v=>v.name).ToArray());
        var manager=(IMotionStudyManager)doc.Extension.GetMotionStudyManager();string tab=ConnectionModelTab();
        if(Names(manager).Contains(tab)||!manager.ActivateMotionStudy(tab)||StudyStates(doc).Any(v=>v.active))
            throw new CadFault("CONNECTION_SCOPE_UNSUPPORTED","未核验进入装配模型作用域。");
        var after=Transforms(doc);
        if(before.Count!=after.Count||!before.All(v=>after.ContainsKey(v.Key)&&PoseValidation.Matches(v.Value,after[v.Key]))||mates!=ImportMateParameters(doc)||
            clocks!=Json.Serialize(StudyStates(doc).Select(v=>new{v.name,v.time_s}).OrderBy(v=>v.name).ToArray()))
            throw new CadFault("CONNECTION_CREATE_FAILED","切换模型作用域未保持导入保存姿态、配合或历史算例时钟。");
        connectionModelScopes.Add(m.Id);
        return new{strategy="verified_model_context_saved_pose_only",historical_studies_deleted=false,historical_clocks_unchanged=true,
            saved_poses_and_mate_parameters_unchanged=true,model_context_verified=true,old_study_frame_zero_verified=false};
    }
    // Before an intentional file-snapshot close/reopen, leave the Motion tab.
    // This is context preparation only: no calculation, file restore, or retry.
    public object PrepareOwnedSnapshotRestore(string id) {
        var m=GetUserModel(id);
        using(var scope=new Scope(this,m.Path,null)) {
            var doc=scope.Doc;Fingerprint(doc,m.Path);
            var manager=(IMotionStudyManager)doc.Extension.GetMotionStudyManager();
            foreach(string name in Names(manager))if(((IMotionStudy)manager.GetMotionStudy(name)).IsPlaying)
                throw new CadFault("CONNECTION_EVIDENCE_FAILED","算例仍在播放，未切换标签或关闭文档。");
            LastOperationRestoration="pending";
            try {
                using(var batch=new NativeCommandBatch(()=>Sw.CommandInProgress,v=>Sw.CommandInProgress=v)) {
                    try {
                        var fixedBefore=UserComponents(doc).ToDictionary(c=>c.Name2,c=>c.IsFixed());
                        var prepared=PrepareConnectionModelScope(m,doc);
                        var fixedAfter=UserComponents(doc).ToDictionary(c=>c.Name2,c=>c.IsFixed());
                        if(fixedBefore.Count!=fixedAfter.Count||fixedBefore.Any(v=>!fixedAfter.ContainsKey(v.Key)||fixedAfter[v.Key]!=v.Value))
                            throw new CadFault("CONNECTION_EVIDENCE_FAILED","模型标签切换后固定状态未保持，未关闭文档。");
                        batch.Dispose();LastOperationRestoration="restored";
                        return new{model_id=id,model_context_verified=true,preparation=prepared,fixed_flags_preserved=true,
                            checkpoint_restored=false,documents_closed=false,calculated=false,native_write_replayed=false,
                            native_batch=batch.Export(),source_files_unchanged=UserSourcesUnchanged(m),restoration_status="restored"};
                    } catch(COMException error){batch.Abandon(error);throw;}
                }
            } catch {LastOperationRestoration="unknown";throw;}
        }
    }
    object ConnectionNonlinearObservation(IFeature feature,IMate2 mate) {
        try {
            var guarded=ProbeWorkingState.NonlinearParameters(feature,mate,mate.Type);
            if(guarded!=null) {
                var result=new Dictionary<string,object>(guarded);
                result["native_feature_id"]=feature.GetID();result["status"]="observed";
                result["parameters_in_input_signature"]=true;result["modelled_as_linear_equality"]=false;result["observation_not_native_motion_verification"]=true;
                result["components"]=Enumerable.Range(0,mate.GetMateEntityCount()).Select(i=>{var c=mate.MateEntity(i).ReferenceComponent as IComponent2;return c==null?null:c.Name2;}).ToArray();
                if(mate.Type==6) {
                    var dim=mate.DisplayDimension2[0] as IDisplayDimension;
                    result["current_angle_rad"]=((IDimension)dim.GetDimension2(0)).SystemValue;
                    result["suppressed"]=EGSuppressed(feature);
                }
                if(mate.Type==5)result["distance_m"]=((IDistanceMateFeatureData)feature.GetDefinition()).Distance;
                return result;
            }
            if(mate.Type==17) {
                var data=feature.GetDefinition() as IScrewMateFeatureData;
                if(data==null)return new{native_feature_id=feature.GetID(),kind="screw",status="definition_unavailable"};
                return new{native_feature_id=feature.GetID(),kind="screw",status="observed",native_revolution_type=data.RevolutionType,
                    native_revolution_value=data.RevolutionVal,reverse=data.Reverse,mate_alignment=data.MateAlignment,
                    modelled_as_linear_equality=false,observation_not_native_motion_verification=true};
            }
            if(mate.Type==5&&feature.GetTypeName2().ToLowerInvariant().Contains("limit")) {
                var data=feature.GetDefinition() as IDistanceMateFeatureData;
                if(data==null)return new{native_feature_id=feature.GetID(),kind="limit_distance",status="definition_unavailable"};
                return new{native_feature_id=feature.GetID(),kind="limit_distance",status="observed",distance_m=data.Distance,
                    minimum_distance_m=data.MinimumDistance,maximum_distance_m=data.MaximumDistance,
                    flip_dimension=data.FlipDimension,mate_alignment=data.MateAlignment,
                    modelled_as_linear_equality=false,observation_not_native_motion_verification=true};
            }
            return null;
        }catch(Exception error){return new{native_feature_id=feature.GetID(),status="unavailable",error=error.GetType().Name};}
    }
    public object SurveyAssemblyConnections(string id) {
        var model=GetUserModel(id);
        using(var scope=new Scope(this,model.Path,null))using(var batch=new NativeCommandBatch(()=>Sw.CommandInProgress,v=>Sw.CommandInProgress=v)) {
            var doc=scope.Doc;Fingerprint(doc,model.Path);object signatureTiming,signatureBefore;string signature=MateSignature(model,doc,out signatureTiming,out signatureBefore);var cs=UserComponents(doc);
            if(cs.Length>128)throw new CadFault("CONNECTION_SCOPE_UNSUPPORTED","基础连接调查限128个完整解析组件节点，包含子装配与内部零件。");
            var rows=new List<object>();var skipped=new List<object>();var templates=new Dictionary<string,List<CompletionPlaneTemplate>>();
            var analyticSnapshot=new AssemblyGeometrySnapshot();
            var analyticPoses=new Dictionary<string,double[]>();
            var hierarchy=ConnectionHierarchyForModel(model,doc);
            var faceCache=new Dictionary<string,IFace2[]>();var faceStatus=new Dictionary<string,string>();
            Func<IComponent2,IFace2[]> materialFaces=partComponent=>{string key=GTComponentId(doc,partComponent);IFace2[] cached;if(faceCache.TryGetValue(key,out cached))return cached;string observed;cached=ComponentFaces(partComponent,out observed);faceCache[key]=cached;faceStatus[key]=observed;return cached;};
            int completed=0;foreach(var c in cs) {
                Progress(activeJobId,"connection_geometry_survey",completed++,cs.Length,null);
                var part=c.GetModelDoc2() as IModelDoc2;
                if(c.IsSuppressed()||c.IsSpeedPak||part==null||(part.GetType()!=1&&part.GetType()!=2)||!model.Files.Contains(c.GetPathName(),StringComparer.OrdinalIgnoreCase)) {
                    skipped.Add(new{instance=c.Name2,reason="not_resolved_owned_top_level_part"});continue;
                }
                bool assemblyNode=part.GetType()==2;
                if(assemblyNode&&c.Solving!=0)skipped.Add(new{instance=c.Name2,reason="flexible_subassembly_not_supported_for_writes"});
                string status="verified_rigid_descendant_material_references";var faces=assemblyNode?cs.Where(leaf=>hierarchy[GTComponentId(doc,leaf)].DocumentType==1&&ConnectionReferenceOwnerAllowed(doc,leaf,c)).SelectMany(materialFaces).ToArray():materialFaces(c);
                if(!assemblyNode)status=faceStatus[GTComponentId(doc,c)];var cylinders=faces.Where(f=>((ISurface)f.GetSurface()).IsCylinder()).OrderByDescending(f=>f.GetArea()).ToArray();
                var planes=faces.Where(f=>((ISurface)f.GetSurface()).IsPlane()).OrderByDescending(f=>f.GetArea()).ToArray();
                string analyticId=GTComponentId(doc,c),analyticInstance=c.Name2;
                // The ordinary planner keeps its existing reference limits.
                // This sidecar observes every analytic face within a separate
                // explicit budget, without GetPersistReference3 or entity IDs.
                foreach(var item in cylinders.Select((f,i)=>new{face=f,index=i,cylinder=true}).Concat(planes.Select((f,i)=>new{face=f,index=i,cylinder=false}))) {
                    if(!analyticSnapshot.HasCapacity){analyticSnapshot.Skip(1);continue;}
                    var physical=assemblyNode?((IEntity)item.face).GetComponent() as IComponent2:c;
                    if(!ConnectionReferenceOwnerAllowed(doc,physical,c))throw new CadFault("CONNECTION_REFERENCE_INVALID","几何观察的材料组件归属未认证。");
                    string ownerInstance=assemblyNode?physical.Name2:analyticInstance;double[] pose;
                    if(!analyticPoses.TryGetValue(ownerInstance,out pose)){pose=(double[])physical.GetTotalTransform(false).ArrayData;analyticPoses[ownerInstance]=pose;}
                    var surface=(ISurface)item.face.GetSurface();
                    analyticSnapshot.Add(analyticId,analyticInstance,ownerInstance,item.cylinder,item.index,
                        (double[])(item.cylinder?surface.CylinderParams:surface.PlaneParams),pose,item.face.GetArea());
                }
                Func<IFace2,string,object> shape=(f,kind)=>{var physical=assemblyNode?((IEntity)f).GetComponent() as IComponent2:c;if(!ConnectionReferenceOwnerAllowed(doc,physical,c))throw new CadFault("CONNECTION_REFERENCE_INVALID","子装配材料参考的原生归属未通过。");var row=MateGeometry(doc,f,physical);row["logical_rigid_body_component_id"]=GTComponentId(doc,c);row["reference_owner_component_id"]=GTComponentId(doc,physical);row["reference_owner_instance"]=physical.Name2;row["native_reference"]=GTReference(doc,f);row["reference_kind"]=kind;row["area_m2"]=f.GetArea();return row;};
                rows.Add(WithConnectionHierarchy(new{component_id=GTComponentId(doc,c),instance=c.Name2,fixed_component=c.IsFixed(),constraint_state=ComponentConstraintObservation(c),
                    transform=(double[])c.GetTotalTransform(false).ArrayData,box=c.GetBox(false,false),
                    cylinders=cylinders.Take(24).Select(f=>shape(f,"cylindrical_face")).ToArray(),
                    planes=planes.Take(16).Select(f=>shape(f,"planar_face")).ToArray(),
                    completion_planes=CompletionPlaneReferences(doc,c,templates),
                    solid_face_count=faces.Length,geometry_complete=cylinders.Length<=24&&planes.Length<=16,geometry_status=status},hierarchy,GTComponentId(doc,c)));
            }
            var mates=UserMates(doc,model);var structure=AssemblyStructureObservation(doc);var studies=StudyStates(doc);
            var nonlinear=BasicMateFeatures(doc).Select(f=>{var mate=f.GetSpecificFeature2() as IMate2;return mate==null?null:ConnectionNonlinearObservation(f,mate);}).Where(v=>v!=null).ToArray();
            object signatureAfter;string afterSignature=MateSignature(model,doc,out signatureTiming,out signatureAfter);
            if(signature!=afterSignature) {
                var beforeFields=Json.Deserialize<Dictionary<string,object>>(Json.Serialize(signatureBefore));
                var afterFields=Json.Deserialize<Dictionary<string,object>>(Json.Serialize(signatureAfter));
                var changes=beforeFields.Keys.Where(k=>Json.Serialize(beforeFields[k])!=Json.Serialize(afterFields[k])).ToArray();
                throw new CadFault("CONNECTION_PLAN_STALE","调查期间输入签名发生变化；已保留具体字段，未重试写入。",new{
                    changed_fields=changes,before=signatureBefore,after=signatureAfter,write_dispatched=false,automatic_retry=false});
            }
            SaveUserModel(model);
            string observation=Path.Combine(model.Directory,"observations","assembly-geometry-"+Guid.NewGuid().ToString("N")+".json");
            AtomicJson(observation,new{model_id=id,reference_state_signature=signature,rows=analyticSnapshot.Rows,
                analytic_geometry_complete=skipped.Count==0&&analyticSnapshot.Complete,omitted_faces=analyticSnapshot.Omitted,
                invalid_faces=analyticSnapshot.Invalid,maximum_rows=AssemblyGeometrySnapshot.MaximumRows,
                scope="analytic_cylindrical_and_planar_faces_in_loaded_supported_owned_components_not_all_BRep_or_write_references",
                native_write_references_expanded=false,write_dispatched=false});
            return new{model_id=id,reference_state_signature=signature,components=rows,mates=mates,structural_relations=structure,
                geometry_snapshot=new{path=observation,sha256=FileHash(observation).Replace("-","").ToLowerInvariant(),
                    row_count=analyticSnapshot.Rows.Count,analytic_geometry_complete=skipped.Count==0&&analyticSnapshot.Complete,
                    native_write_references_expanded=false},
                studies=studies,nonlinear_constraints=nonlinear,skipped=skipped,inventory_complete=skipped.Count==0,write_dispatched=false,
                native_motion_study_solved=false,geometry_budget=new{cylinders_per_component=24,planes_per_component=16},
                recommendation_scope="basic_joint_goal_planning_not_global_DOF_or_design_intent",source_files_unchanged=UserSourcesUnchanged(model)};
        }
    }
    object ConnectionReference(IModelDoc2 doc,IComponent2 component,string reference,string kind) {
        if(kind=="datum_plane")return CompletionReference(doc,component,reference);
        int error;var entity=doc.Extension.GetObjectByPersistReference3(Convert.FromBase64String(reference),out error) as IFace2;
        var owner=entity==null?null:((IEntity)entity).GetComponent() as IComponent2;
        if(error!=0||entity==null||!ConnectionReferenceOwnerAllowed(doc,owner,component))throw new CadFault("CONNECTION_REFERENCE_INVALID","参考未解析到确认刚性体的实际材料组件。");
        var surface=entity.GetSurface() as ISurface;
        if(surface==null||kind=="cylindrical_face"&&!surface.IsCylinder()||kind=="planar_face"&&!surface.IsPlane()||kind!="cylindrical_face"&&kind!="planar_face")throw new CadFault("CONNECTION_REFERENCE_INVALID","参考几何类型不符。");
        return entity;
    }
    void ValidateConnectionAction(UserModel m,IModelDoc2 doc,Dictionary<string,object> a) {
        string kind=(string)a["kind"];
        if(!new[]{"concentric","parallel","distance","perpendicular","angle","coincident"}.Contains(kind))throw new CadFault("CONNECTION_REFERENCE_INVALID","新增约束类型未支持。");
        if(kind=="coincident"&&((string)a["reference_kind_a"]!="planar_face"||(string)a["reference_kind_b"]!="planar_face"))
            throw new CadFault("CONNECTION_REFERENCE_INVALID","该重合定位要求两个已核验的材料平面。");
        var ca=ResolveUserComponent(m,doc,(string)a["component_a"]);var cb=ResolveUserComponent(m,doc,(string)a["component_b"]);
        if(ca.Name2==cb.Name2||ca.IsPatternInstance()||cb.IsPatternInstance())throw new CadFault("CONNECTION_SCOPE_UNSUPPORTED","阵列实例不单独添加基础连接约束。");
        ConnectionReference(doc,ca,(string)a["reference_a"],(string)a["reference_kind_a"]);
        ConnectionReference(doc,cb,(string)a["reference_b"],(string)a["reference_kind_b"]);
    }
    public object PreviewAssemblyConnections(string id,string proposalJson) {
        var m=GetUserModel(id);VerifyConnectionLayer(id);var outer=Json.Deserialize<Dictionary<string,object>>(proposalJson);Dictionary<string,object> data;
        var batchScope=ReadConnectionBatch(id,outer,out data);
        using(var scope=new Scope(this,m.Path,null))using(var batch=new NativeCommandBatch(()=>Sw.CommandInProgress,v=>Sw.CommandInProgress=v)) {
            var doc=scope.Doc;Fingerprint(doc,m.Path);RequireMatesHealthy(doc);
            RequireConnectionBatchBaseline(id,doc);
            if((string)data["reference_state_signature"]!=MateSignature(m,doc))throw new CadFault("CONNECTION_PLAN_STALE","只读方案已过期。");
            var actions=Json.Deserialize<List<Dictionary<string,object>>>(Json.Serialize(data["actions"]));
            var goals=Json.Deserialize<List<Dictionary<string,object>>>(Json.Serialize(data["goals"]));
            VerifyCenteredSupports(doc,goals);
            var changes=data.ContainsKey("fixed_state_changes")?Json.Deserialize<List<Dictionary<string,object>>>(Json.Serialize(data["fixed_state_changes"])):new List<Dictionary<string,object>>();
            var bindings=data.ContainsKey("group_bindings")?Json.Deserialize<List<Dictionary<string,object>>>(Json.Serialize(data["group_bindings"])):new List<Dictionary<string,object>>();
            if(actions.Count>64||goals.Count<1||goals.Count>8)throw new CadFault("CONNECTION_SCOPE_UNSUPPORTED","首批每项最多8个连接目标、64项新增约束。");
            if(batchScope!=null&&goals.Count!=Math.Min(8,batchScope.GoalCount-batchScope.Index*8))throw new CadFault("CONNECTION_REFERENCE_INVALID","批次目标范围未闭合。");
            bool initialize=data.ContainsKey("initial_translation")&&data["initial_translation"]!=null&&batchScope!=null&&batchScope.Index==0;
            if(changes.Count>(initialize?128:16)||bindings.Count>128)throw new CadFault("CONNECTION_SCOPE_UNSUPPORTED","固定状态和刚性组范围超出预算。");
            var declaredTargets=new HashSet<string>(goals.Select(g=>(string)g["component_a"]));
            foreach(var binding in bindings) {
                if((string)binding["kind"]!="rigid"||(string)binding["component_a"]==(string)binding["component_b"])throw new CadFault("CONNECTION_REFERENCE_INVALID","刚性组绑定无效。");
                ResolveUserComponent(m,doc,(string)binding["component_a"]);ResolveUserComponent(m,doc,(string)binding["component_b"]);declaredTargets.Add((string)binding["component_a"]);
            }
            if(initialize&&changes.Count>0) {
                // Release ahead of alignment only for explicit targets in the same frozen transaction.
                var initData=Json.Deserialize<Dictionary<string,object>>(Json.Serialize(data["initial_translation"]));
                var future=initData.ContainsKey("future_payloads")?Json.Deserialize<List<string>>(Json.Serialize(initData["future_payloads"])):null;
                var hashes=batchScope.Manifest.Split(':');
                if(future==null||future.Count!=batchScope.Count-1)throw new CadFault("CONNECTION_REFERENCE_INVALID","解除固定缺少完整批次清单。");
                declaredTargets=new HashSet<string>(goals.Select(g=>(string)g["component_a"]));
                for(int i=1;i<hashes.Length;i++) {
                    if(ConnectionRequestFingerprint.Hash(future[i-1])!=hashes[i])throw new CadFault("CONNECTION_REFERENCE_INVALID","后续批次绑定不匹配。");
                    var nextPayload=Json.Deserialize<Dictionary<string,object>>(future[i-1]);
                    var nextGoals=Json.Deserialize<List<Dictionary<string,object>>>(Json.Serialize(nextPayload["goals"]));
                    if(nextGoals.Count!=Math.Min(8,batchScope.GoalCount-i*8)||Json.Deserialize<List<object>>(Json.Serialize(nextPayload["fixed_state_changes"])).Count!=0)
                        throw new CadFault("CONNECTION_REFERENCE_INVALID","后续批次目标或固定状态不匹配。");
                    foreach(var futureGoal in nextGoals)declaredTargets.Add((string)futureGoal["component_a"]);
                }
            }
            var released=new HashSet<string>();
            foreach(var change in changes) {
                string cid=(string)change["component_id"];var component=ResolveUserComponent(m,doc,cid);
                if(change.Keys.Any(k=>!new[]{"component_id","instance","before","after","action","reason"}.Contains(k))||
                    !declaredTargets.Contains(cid)||!released.Add(cid)||!(change["before"] is bool)||!(bool)change["before"]||!(change["after"] is bool)||(bool)change["after"]||
                    (string)change["action"]!="release_fixed"||(string)change["instance"]!=component.Name2||!component.IsFixed()||component.IsPatternInstance()||!ConnectionTopLevel(component))
                    throw new CadFault("CONNECTION_REFERENCE_INVALID","仅允许明确目标或刚性组成员的已固定组件解除固定，未派发修改。");
            }
            var cs=UserComponents(doc);var mateChanges=ReadConnectionMateChanges(doc,data);
            InitialTranslationGuard initialization=null;
            if(data.ContainsKey("initial_translation")&&data["initial_translation"]!=null) {
                if(EGAllMates(doc).Length!=0||mateChanges.Count!=0||changes.Count!=0&&!initialize||cs.Any(c=>!ConnectionTopLevel(c)||c.IsPatternInstance())||batchScope!=null&&batchScope.Index!=0)
                    throw new CadFault("CONNECTION_SCOPE_UNSUPPORTED","初态调整仅支持零配合、平坦组件首批，解除固定必须绑定完整事务。");
                try{initialization=InitialTranslationGuard.Read(Json.Serialize(data["initial_translation"]),
                    cs.ToDictionary(c=>GTComponentId(doc,c),c=>(double[])c.GetTotalTransform(false).ArrayData),
                    cs.ToDictionary(c=>GTComponentId(doc,c),c=>c.IsFixed()&&!released.Contains(GTComponentId(doc,c))),cs.ToDictionary(c=>GTComponentId(doc,c),c=>c.Name2),
                    ((string)Json.Deserialize<Dictionary<string,object>>(Json.Serialize(data["initial_translation"]))["mode"]=="bounded_planar")?
                        cs.ToDictionary(c=>GTComponentId(doc,c),c=>(double[])c.GetBox(false,false)):null);}
                catch(ArgumentException e){throw new CadFault("CONNECTION_REFERENCE_INVALID","初态微调的姿态或预算核对未通过。",new{reason=e.Message,write_dispatched=false});}
            }
            if(released.Count>0&&!cs.Any(c=>c.IsFixed()&&ConnectionTopLevel(c)&&!released.Contains(GTComponentId(doc,c))))throw new CadFault("CONNECTION_SCOPE_UNSUPPORTED","须保留至少一个原有固定参考，未自动选择或固定其他组件。");
            ConnectionMotionPlot plot=null;
            object plotValue;
            if(data.TryGetValue("motion_plot_removal",out plotValue)) {
                plot=Json.Deserialize<ConnectionMotionPlot>(Json.Serialize(plotValue));
                if(plot==null||String.IsNullOrWhiteSpace(plot.study)||String.IsNullOrWhiteSpace(plot.plot_name)||plot.plot_id<=0||
                    batchScope!=null||initialization!=null||actions.Count!=1||goals.Count!=1||changes.Count!=0||mateChanges.Count!=0||
                    bindings.Count!=0||(string)actions[0]["kind"]!="coincident")
                    throw new CadFault("CONNECTION_REFERENCE_INVALID","历史曲线处理仅与一项平面轴向定位绑定。");
                var manager=(IMotionStudyManager)doc.Extension.GetMotionStudyManager();
                FindConnectionMotionPlot(ConnectionMotionPlots(manager.GetMotionStudy(plot.study) as IMotionStudy),plot);
            }
            if(plot==null&&actions.Any(a=>(string)a["kind"]=="coincident"))
                throw new CadFault("CONNECTION_REFERENCE_INVALID","此原生重合操作要求冻结的曲线处理方案。");
            foreach(var action in actions) {
                if((string)action["kind"]!="rigid_lock"){ValidateConnectionAction(m,doc,action);continue;}
                string left=(string)action["component_a"],right=(string)action["component_b"];
                if(batchScope==null||!(batchScope.Index==0?initialization!=null&&initialization.Planar:connectionBatchProgress[id].Planar)
                    ||(string)action["reference_kind_a"]!="component"||(string)action["reference_kind_b"]!="component"
                    ||(string)action["reference_a"]!=left||(string)action["reference_b"]!=right
                    ||!goals.Any(g=>(string)g["kind"]=="rigid"&&(string)g["component_a"]==left&&(string)g["component_b"]==right))
                    throw new CadFault("CONNECTION_REFERENCE_INVALID","锁定配合仅用于本次平面整机明确的刚性目标。");
            }
            foreach(var goal in goals) {
                if(!new[]{"rigid","revolute","prismatic","cylindrical"}.Contains((string)goal["kind"]))throw new CadFault("CONNECTION_SCOPE_UNSUPPORTED","目标连接类型未支持。");
                var a=ResolveUserComponent(m,doc,(string)goal["component_a"]);var b=ResolveUserComponent(m,doc,(string)goal["component_b"]);
                if(!ConnectionTopLevel(a)||!ConnectionTopLevel(b))throw new CadFault("CONNECTION_SCOPE_UNSUPPORTED","外部运动目标须使用顶层刚性体，内部子件只保留并核对层级关系。");
                if(a.Name2==b.Name2||(a.IsFixed()&&!released.Contains((string)goal["component_a"])))throw new CadFault("CONNECTION_SCOPE_UNSUPPORTED","固定目标须列入明确解除固定方案，未自动修改。");
                object trialDriver;
                if(goal.TryGetValue("linear_trial_driver",out trialDriver)&&trialDriver!=null)ValidateConnectionAction(m,doc,Json.Deserialize<Dictionary<string,object>>(Json.Serialize(trialDriver)));
                if(goal.TryGetValue("rotary_trial_driver",out trialDriver)&&trialDriver!=null)ValidateConnectionAction(m,doc,Json.Deserialize<Dictionary<string,object>>(Json.Serialize(trialDriver)));
            }
            ConfigurationWriteScope configurationScope=null;
            if(doc.GetConfigurationCount()>1&&actions.Count>0&&goals.Count==1&&(string)goals[0]["kind"]=="prismatic"&&
                cs.Length==2&&batchScope==null&&initialization==null&&plot==null&&changes.Count==0&&mateChanges.Count==0&&bindings.Count==0) {
                var original=ReadSetup(m,doc,null,true);
                configurationScope=ReadConfigurationWriteScope(m,doc);
                VerifySetup(original,ReadSetup(m,doc,null,true),new SetupChange[0],"after_configuration_observation");
                cs=UserComponents(doc);
            }
            object planSignatureTiming,planSignatureIdentity;string planSignature=MateSignature(m,doc,out planSignatureTiming,out planSignatureIdentity);
            if(configurationScope!=null&&planSignature!=(string)data["reference_state_signature"])
                throw new CadFault("CONNECTION_PLAN_STALE","核对其他配置后当前参考签名发生变化，未写入。");
            var plan=new ConnectionPlan{Id=Guid.NewGuid().ToString("N"),ModelId=id,Revision=m.Revision,
                Signature=planSignature,SignatureIdentity=planSignatureIdentity,OriginalParameters=CompletionOriginalParameters(doc,EGAllMates(doc).Select(f=>f.GetID()).ToArray()),OriginalMateIds=EGAllMates(doc).Select(f=>f.GetID()).ToArray(),Actions=actions,Goals=goals,
                Poses=Transforms(doc),Names=cs.ToDictionary(c=>GTComponentId(doc,c),c=>c.Name2),InitialTranslation=initialization,AlignedPoses=initialization==null?null:cs.ToDictionary(c=>c.Name2,c=>initialization.After[GTComponentId(doc,c)]),Fixed=cs.ToDictionary(c=>c.Name2,c=>c.IsFixed()),FixedChanges=changes,MateChanges=mateChanges,Batch=batchScope,HierarchyWitness=ConnectionInternalAssemblyWitness(m,doc),
                MotionPlot=plot,ConfigurationScope=configurationScope,ExpectedFixed=cs.ToDictionary(c=>c.Name2,c=>c.IsFixed()&&!released.Contains(GTComponentId(doc,c)))};connectionPlans[plan.Id]=plan;
            if(cs.Any(c=>!ConnectionRigidTransform((double[])c.GetTotalTransform(false).ArrayData))) {
                connectionPlans.Remove(plan.Id);throw new CadFault("CONNECTION_SCOPE_UNSUPPORTED","有界验证首批要求单位尺度的刚体变换。");
            }
            var nonzero=StudyStates(doc).Where(v=>Math.Abs(v.time_s)>1e-8).Select(v=>new{name=v.name,time_s=v.time_s}).ToArray();
            return new{plan_id=plan.Id,model_id=id,expected_added_mates=actions.Count,goals=goals,motion_plot_removal=plot,
                configuration_scope=configurationScope==null?null:new{configuration=configurationScope.Active,protected_configurations=configurationScope.OtherNames},
                checkpoint_probe_required=true,original_mates_deleted=false,original_mates_suppressed=mateChanges.Any(v=>(bool)v["after"]),mate_changes=mateChanges,fixed_state_changes=changes,
                initial_translation=initialization==null?null:new{maximum_translation_m=initialization.Maximum,translation_budget_m=initialization.Budget,rotation_rad=initialization.Rotation,maximum_material_bound_m=initialization.Material,requires_separate_confirmation=initialization.RequiresConfirmation,native_pose_verified=false,write_dispatched=false},
                initial_state_preparation=new{strategy="verified_model_context_saved_pose_only",nonzero_historical_clocks_retained_inactive=nonzero,historical_studies_deleted=false,old_frame_zero_claimed=false,requires_confirmation=true},
                verification=new{method="native_assembly_solver_bounded_pose_trials_not_Motion_Analysis",translation_step_m=.0001,rotation_step_rad=Math.PI/3600,
                    maximum_any_component_translation_m=.005,maximum_any_component_rotation_rad=Math.PI/180,
                    full_component_pose_health_and_restore_checks=true,whole_range_or_global_DOF_certified=false},
                linear_allowed_trial_strategy="temporary_native_distance_constraint_then_verified_result_checkpoint_restore_if_reference_available",
                rotary_allowed_trial_strategy="temporary_native_angle_constraint_then_verified_result_checkpoint_restore_if_reference_available",
                native_compatibility_verified=false,write_dispatched=false};
        }
    }
    IFeature CreateConnectionMate(UserModel m,IModelDoc2 doc,Dictionary<string,object> action) {
        ValidateConnectionAction(m,doc,action);var ca=ResolveUserComponent(m,doc,(string)action["component_a"]);var cb=ResolveUserComponent(m,doc,(string)action["component_b"]);
        var ra=ConnectionReference(doc,ca,(string)action["reference_a"],(string)action["reference_kind_a"]);
        var rb=ConnectionReference(doc,cb,(string)action["reference_b"],(string)action["reference_kind_b"]);
        string kind=(string)action["kind"];int type=kind=="coincident"?0:kind=="concentric"?1:kind=="parallel"?3:kind=="perpendicular"?2:kind=="angle"?6:5;
        doc.ClearSelection2(true);
        try {
            if(kind=="coincident") {
                var assembly=(IAssemblyDoc)doc;
                var data=(ICoincidentMateFeatureData)assembly.CreateMateData(type);
                if(data==null)throw new CadFault("CONNECTION_CREATE_FAILED","未创建原生重合配合定义。");
                data.EntitiesToMate=new[]{new DispatchWrapper(ra),new DispatchWrapper(rb)};
                data.MateAlignment=1;
                var coincidentFeature=assembly.CreateMate(data) as IFeature;
                var mate=coincidentFeature==null?null:coincidentFeature.GetSpecificFeature2() as IMate2;
                if(mate==null||mate.Type!=type||mate.Alignment!=1)
                    throw new CadFault("CONNECTION_CREATE_FAILED","新增重合特征或反向对齐状态未核验。");
                return coincidentFeature;
            }
            var select=((ISelectionMgr)doc.SelectionManager).CreateSelectData();select.Mark=1;
            Func<object,bool,bool> choose=(reference,append)=>reference is IFeature?((IFeature)reference).Select2(append,1):((IEntity)reference).Select4(append,select);
            if(!choose(ra,false)||!choose(rb,true))throw new CadFault("CONNECTION_REFERENCE_INVALID","原生选择失败。");
            var sm=(ISelectionMgr)doc.SelectionManager;
            if(sm.GetSelectedObjectCount2(1)!=2||GTComponentId(doc,(IComponent2)sm.GetSelectedObjectsComponent4(1,1))!=ConnectionSelectedReferenceOwner(doc,ra,ca)||
                GTComponentId(doc,(IComponent2)sm.GetSelectedObjectsComponent4(2,1))!=ConnectionSelectedReferenceOwner(doc,rb,cb))throw new CadFault("CONNECTION_REFERENCE_INVALID","选择组件上下文不一致。");
            double distance=type==5?Convert.ToDouble(action["value"]):0,angle=type==6?Convert.ToDouble(action["value"]):0;int error;
            var before=new HashSet<int>(EGAllMates(doc).Select(f=>f.GetID()));
            bool flip=type==5&&action.ContainsKey("flip_dimension")&&Convert.ToBoolean(action["flip_dimension"]);
            var added=((IAssemblyDoc)doc).AddMate5(type,2,flip,distance,distance,distance,1,1,angle,angle,angle,false,false,0,out error);
            if(added==null||error!=1)throw new CadFault("CONNECTION_CREATE_FAILED","原生新增约束未成功。",new{kind=kind,native_error=error,native_error_name=Enum.GetName(typeof(SolidWorks.Interop.swconst.swAddMateError_e),error)});
            var created=EGAllMates(doc).Where(f=>!before.Contains(f.GetID())).ToArray();
            var feature=created.Length==1?created[0]:null;
            if(feature==null||((IMate2)feature.GetSpecificFeature2()).Type!=type)throw new CadFault("CONNECTION_CREATE_FAILED","新增原生特征未核验。");
            return feature;
        }finally{doc.ClearSelection2(true);}
    }
    public object ApplyAssemblyConnections(string planId,bool confirmed,bool testFault=false,bool alignmentConfirmed=false) {
        ConnectionPlan p;if(!connectionPlans.TryGetValue(planId,out p))throw new CadFault("CONNECTION_PLAN_STALE","方案不存在。");
        if(!confirmed)throw new CadFault("CONFIRMATION_REQUIRED","须确认基础连接方案和有界运动试验。");
        bool requiresAlignment=p.InitialTranslation!=null&&p.InitialTranslation.RequiresConfirmation;
        if(requiresAlignment&&!alignmentConfirmed)throw new CadFault("CONFIRMATION_REQUIRED","须单独确认当前方案中的初态微调及其预算，平面模式还须说明转角与零件边界位移。");
        if(!requiresAlignment&&alignmentConfirmed)throw new CadFault("CONNECTION_REFERENCE_INVALID","当前方案没有待授权的初态调整，未忽略额外授权。");
        if(p.Consumed)throw new CadFault("TASK_ALREADY_EXECUTED","方案已消费。");
        if(testFault&&p.Actions.Count==0&&p.FixedChanges.Count==0&&p.MateChanges.Count==0)throw new CadFault("CONNECTION_SCOPE_UNSUPPORTED","回滚夹具必须有待写入动作，不能将无写入当回滚验证。");
        if(testFault&&System.Environment.GetEnvironmentVariable("SW_MCP_FAULT_TESTS")!="1")throw new Exception("FAULT_TEST_DISABLED");
        var m=GetUserModel(p.ModelId);
        var configurationScope=p.ConfigurationScope;
        using(var scope=new Scope(this,m.Path,null)) {
            if(configurationScope!=null)VerifyOtherConfigurations(configurationScope,ReadConfigurationWriteScope(m,scope.Doc),"before_checkpoint");
            object actualTiming,actualIdentity;string actualSignature=MateSignature(m,scope.Doc,out actualTiming,out actualIdentity);
            bool revisionChanged=m.Revision!=p.Revision;
            VerifyCenteredSupports(scope.Doc,p.Goals);
            bool hierarchyChanged=!ConnectionInternalWitnessMatches(p.HierarchyWitness,ConnectionInternalAssemblyWitness(m,scope.Doc));
            if(actualSignature!=p.Signature||revisionChanged||hierarchyChanged)throw new CadFault("CONNECTION_PLAN_STALE","当前模型与方案不一致；具体变化已保留，未消费方案或重试写入。",new{
                changed_fields=ConnectionSignatureDiff.Fields(Json.Serialize(p.SignatureIdentity),Json.Serialize(actualIdentity)),
                before=p.SignatureIdentity,after=actualIdentity,revision_changed=revisionChanged,hierarchy_changed=hierarchyChanged,
                write_dispatched=false,plan_consumed=false,automatic_retry=false});
        }
        p.Consumed=true;string cp=null;bool mutating=false;
        int? actionIndex=null;object actionWitness=null;string actionStage=null;
        try {
            BeginConnectionBatch(p);
            Progress(activeJobId,"connection_create_checkpoint",0,0,null);
            var checkpoint=Json.Deserialize<Dictionary<string,object>>(Json.Serialize(CreateUserCheckpoint(m.Id)));cp=(string)checkpoint["checkpoint_id"];
            Progress(activeJobId,"connection_checkpoint_reopen",0,0,null);
            var probe=ProbeCompletionSavedCheckpoint(m.Id,cp,p.Poses,p.Fixed);m=GetUserModel(m.Id);
            using(var scope=new Scope(this,m.Path,null))using(var batch=new NativeCommandBatch(()=>Sw.CommandInProgress,v=>Sw.CommandInProgress=v)) {
                Progress(activeJobId,"connection_model_context",0,0,null);
                var doc=scope.Doc;mutating=true;LastOperationRestoration="pending";
                object plotRemoval=null;
                if(p.MotionPlot!=null) {
                    actionStage="remove_bound_motion_plot";
                    Progress(activeJobId,"remove_bound_motion_plot",0,0,null);
                    plotRemoval=RemoveConnectionMotionPlot(m,doc,p.MotionPlot.study,p.MotionPlot.plot_id,p.MotionPlot.plot_name);
                }
                var prepared=PrepareConnectionModelScope(m,doc);var originalIds=EGAllMates(doc).Select(f=>f.GetID()).ToArray();
                var scopedNewMates=configurationScope==null?null:new HashSet<int>();
                var preservedPoses=p.AlignedPoses??p.Poses;
                string expectedOriginalParameters=ConnectionExpectedMateParameters(p.OriginalParameters,p.MateChanges);
                if(p.MateChanges.Count>0) {
                    ApplyConnectionMateChanges(doc,p.MateChanges);
                    if(!doc.EditRebuild3())throw new CadFault("CONNECTION_CREATE_FAILED","配合压缩调整后重建未通过。");
                    RequireMatesHealthy(doc);var changedPoses=Transforms(doc);
                    if(CompletionOriginalParameters(doc,originalIds)!=expectedOriginalParameters||p.Poses.Count!=changedPoses.Count||p.Poses.Any(v=>!changedPoses.ContainsKey(v.Key)||!PoseValidation.Matches(v.Value,changedPoses[v.Key])))
                        throw new CadFault("CONNECTION_CREATE_FAILED","压缩调整改变了未授权参数或初态。");
                    if(testFault)throw new CadFault("CONNECTION_CREATE_FAILED","受控验收故障：配合压缩调整后回滚。");
                }
                foreach(var change in p.FixedChanges) {
                    Progress(activeJobId,"connection_release_declared_fixed",0,p.FixedChanges.Count,null);
                    var c=ResolveUserComponent(m,doc,(string)change["component_id"]);doc.ClearSelection2(true);
                    try{if(!c.IsFixed()||!c.Select4(false,null,false))throw new CadFault("CONNECTION_CREATE_FAILED","解除固定前原生状态或选择未通过。");
                        ((IAssemblyDoc)doc).UnfixComponent();if(c.IsFixed())throw new CadFault("CONNECTION_CREATE_FAILED","解除固定原生读回未通过。");}
                    finally{doc.ClearSelection2(true);}
                }
                if(p.FixedChanges.Count>0) {
                    if(!doc.EditRebuild3())throw new CadFault("CONNECTION_CREATE_FAILED","解除固定后重建未通过。");RequireMatesHealthy(doc);
                    var releasedPoses=Transforms(doc);
                    if(UserComponents(doc).Any(c=>c.IsFixed()!=p.ExpectedFixed[c.Name2])||expectedOriginalParameters!=CompletionOriginalParameters(doc,originalIds)||
                        p.Poses.Count!=releasedPoses.Count||p.Poses.Any(v=>!releasedPoses.ContainsKey(v.Key)||!PoseValidation.Matches(v.Value,releasedPoses[v.Key])))throw new CadFault("CONNECTION_CREATE_FAILED","解除固定改变未授权状态、原配合或初态。");
                    foreach(var goal in p.Goals)if((string)goal["kind"]!="rigid") {
                        var c=ResolveUserComponent(m,doc,(string)goal["component_a"]);
                        if(c.GetConstrainedStatus()==(int)SolidWorks.Interop.swconst.swConstrainedStatus_e.swFullyConstrained)
                            throw new CadFault("CONNECTION_GOAL_CONFLICT","解除固定后原生仍全约束，未强行增加配合或删除旧约束。");
                    }
                    if(testFault)throw new CadFault("CONNECTION_CREATE_FAILED","受控验收故障：解除固定后验证完整回退。");
                }
                if(p.InitialTranslation!=null) {
                    if(originalIds.Length!=0)throw new CadFault("CONNECTION_PLAN_STALE","微量初态调整前出现已有配合。");
                    foreach(var c in UserComponents(doc)) {
                        string cid=GTComponentId(doc,c);var expected=p.InitialTranslation.After[cid];
                        if(p.InitialTranslation.Fixed[cid]||Enumerable.Range(0,12).All(i=>expected[i]==p.InitialTranslation.Before[cid][i]))continue;
                        var math=(IMathUtility)Sw.GetMathUtility();c.Transform2=(MathTransform)math.CreateTransform(expected);
                    }
                    if(!doc.EditRebuild3())throw new CadFault("CONNECTION_CREATE_FAILED","微量初态调整后重建未通过。");RequireMatesHealthy(doc);
                    var initialized=UserComponents(doc);
                    try{p.InitialTranslation.RequireAfter(initialized.ToDictionary(c=>GTComponentId(doc,c),c=>(double[])c.GetTotalTransform(false).ArrayData),initialized.ToDictionary(c=>GTComponentId(doc,c),c=>c.IsFixed()));}
                    catch(ArgumentException e){throw new CadFault("CONNECTION_CREATE_FAILED","微量初态调整的全部组件读回不符。",new{reason=e.Message});}
                    if(testFault)throw new CadFault("CONNECTION_CREATE_FAILED","受控验收故障：微量初态调整后回滚。");
                }
                var evidence=new List<object>();int index=0;
                foreach(var action in p.Actions) {
                    actionIndex=index;
                    var a=(string)action["component_a"];var b=(string)action["component_b"];
                    actionWitness=new{kind=action["kind"],component_a=a,component_b=b,instance_a=p.Names[a],instance_b=p.Names[b],
                        reference_kind_a=action["reference_kind_a"],reference_kind_b=action["reference_kind_b"]};
                    actionStage="add_mate";
                    Progress(activeJobId,"basic_connection_completion",index++,p.Actions.Count,null);
                    action["model_id"]=m.Id;IFeature added;
                    try{added=(string)action["kind"]=="rigid_lock"?CreateCompletionMate(doc,action):CreateConnectionMate(m,doc,action);}
                    catch(CadFault error) {
                        // Use only already-bound memory. Never query CAD again to
                        // decorate a failed native request or replace its real code.
                        var details=error.Diagnostics==null?new Dictionary<string,object>():Json.Deserialize<Dictionary<string,object>>(Json.Serialize(error.Diagnostics));
                        details["failed_action_index"]=index-1;details["completed_actions_in_batch"]=evidence.Count;
                        details["component_a"]=(string)action["component_a"];details["component_b"]=(string)action["component_b"];
                        details["instance_a"]=p.Names[(string)action["component_a"]];details["instance_b"]=p.Names[(string)action["component_b"]];
                        details["kind"]=(string)action["kind"];details["extra_native_queries_for_diagnostics"]=0;
                        throw new CadFault(error.Code,error.Message,details);
                    }
                    actionStage="check_mate_feature";
                    CheckMate(added,"basic_connection_supplement");
                    if(configurationScope!=null) {
                        actionStage="suppress_mate_in_other_configurations";
                        SuppressNewMateOutsideConfiguration(added,configurationScope);
                        scopedNewMates.Add(added.GetID());
                    }
                    actionStage="rebuild_after_mate";
                    RequireConnectionRebuild(doc,"rebuild_after_mate","新增约束后重建失败。");
                    actionStage="check_assembly_mate_health";
                    RequireMatesHealthy(doc);
                    actionStage="check_result_pose";
                    evidence.Add(VerifyCompletionPose(doc,preservedPoses,added,action));
                    if(testFault)throw new CadFault("CONNECTION_CREATE_FAILED","受控验收故障：验证完整回退。");
                    actionIndex=null;actionWitness=null;actionStage=null;
                }
                if(configurationScope!=null) {
                    var target=ReadSetup(m,doc,null,true);
                    VerifyOtherConfigurations(configurationScope,ReadConfigurationWriteScope(m,doc,scopedNewMates),"after_add");
                    VerifySetup(target,ReadSetup(m,doc,null,true),new SetupChange[0],"after_configuration_observation");
                }
                if(CompletionOriginalParameters(doc,originalIds)!=expectedOriginalParameters||EGAllMates(doc).Length!=originalIds.Length+p.Actions.Count)
                    throw new CadFault("CONNECTION_CREATE_FAILED","原配合或新增数量发生非预期变化。");
                var actual=Transforms(doc);if(!preservedPoses.All(v=>actual.ContainsKey(v.Key)&&PoseValidation.Matches(v.Value,actual[v.Key])))throw new CadFault("CONNECTION_CREATE_FAILED","基础连接补齐改变初态。");
                if(UserComponents(doc).Any(c=>c.IsFixed()!=p.ExpectedFixed[c.Name2]))throw new CadFault("CONNECTION_CREATE_FAILED","补齐固定状态超出明确方案。");
                if(!ConnectionInternalWitnessMatches(p.HierarchyWitness,ConnectionInternalAssemblyWitness(m,doc)))throw new CadFault("CONNECTION_CREATE_FAILED","补齐改变子装配内部配合、局部姿态、固定或配置，未保留。");
                Progress(activeJobId,"connection_save_verified_result",0,0,null);
                SaveOwnedDocuments(m);VerifyCenteredSupports(doc,p.Goals);if(CompletionOriginalParameters(doc,originalIds)!=expectedOriginalParameters)throw new CadFault("CONNECTION_CREATE_FAILED","保存后既有配合状态偏离已确认方案。");
                if(configurationScope!=null) {
                    var target=ReadSetup(m,doc,null,true);
                    VerifyOtherConfigurations(configurationScope,ReadConfigurationWriteScope(m,doc,scopedNewMates),"after_save");
                    VerifySetup(target,ReadSetup(m,doc,null,true),new SetupChange[0],"after_configuration_observation");
                }
                m.Revision++;SaveUserModel(m);VerifyUserSources(m);LastOperationRestoration="restored";
                CompleteConnectionBatch(p,doc);
                return new{model_id=m.Id,plan_id=planId,checkpoint_id=cp,checkpoint_probe=probe,initial_state_preparation=prepared,
                    batch_transaction=p.Batch==null?null:new{transaction_id=p.Batch.Id,batch_index=p.Batch.Index,batch_count=p.Batch.Count,payload_sha256=p.Batch.Manifest.Split(':')[p.Batch.Index],all_batches_completed=p.Batch.Index+1==p.Batch.Count},
                    added_mates=p.Actions.Count,mate_changes=p.MateChanges,mate_changes_verified=true,fixed_state_changes=p.FixedChanges,fixed_state_changes_verified=true,goals=p.Goals,evidence=evidence,native_health_verified=true,motion_verified=false,motion_plot_removal=plotRemoval,
                    configuration=configurationScope==null?null:configurationScope.Active,protected_configurations=configurationScope==null?new string[0]:configurationScope.OtherNames,
                    other_configurations_verified=configurationScope!=null,
                    initial_translation_verified=p.InitialTranslation!=null,initial_translation_maximum_m=p.InitialTranslation==null?0:p.InitialTranslation.Maximum,
                    source_files_unchanged=true,restoration_status="restored"};
            }
        }catch(Exception error) {
            FailConnectionBatch(p);
            if(error is COMException||error is ComponentInventoryReadFault||error is NativeCommandStateException||LastContextRestoration=="unknown") {LastOperationRestoration="unknown";throw new CadFault("CONNECTION_NATIVE_UNKNOWN","原生状态未知，未重试写入或恢复。",new{checkpoint_id=cp,original_failure=FailureEvidence(error)});}
            if(!mutating)throw;
            try{
                RestoreUserCheckpoint(m.Id,cp);
                if(configurationScope!=null)using(var restored=new Scope(this,m.Path,null))
                    VerifyOtherConfigurations(configurationScope,ReadConfigurationWriteScope(m,restored.Doc),"after_rollback");
                LastOperationRestoration="restored";
            }catch(Exception rollback){LastOperationRestoration="unknown";throw new CadFault("CONNECTION_NATIVE_UNKNOWN","已知失败后恢复未验证。",new{checkpoint_id=cp,original_failure=FailureEvidence(error),rollback_failure=FailureEvidence(rollback)});}
            throw new CadFault("CONNECTION_APPLY_ROLLED_BACK","基础连接未通过，已恢复检查点。",new{checkpoint_id=cp,
                failed_action_index=actionIndex,failed_action=actionWitness,failed_action_stage=actionStage,
                original_failure=FailureEvidence(error),conflicting_existing_mates_status="not_proven",rollback_verified=true});
        }
    }
    Dictionary<string,double[]> ConnectionPoses(IModelDoc2 doc) {
        return UserComponents(doc).Where(c=>!c.IsSuppressed()).ToDictionary(c=>GTComponentId(doc,c),c=>(double[])c.GetTotalTransform(false).ArrayData);
    }
    static bool ConnectionRigidTransform(double[] p) {
        if(p==null||p.Length!=16||p.Any(x=>double.IsNaN(x)||double.IsInfinity(x))||Math.Abs(p[12]-1)>1e-9||p.Skip(13).Any(x=>Math.Abs(x)>1e-9))return false;
        for(int i=0;i<3;i++)for(int j=0;j<3;j++)if(Math.Abs(Enumerable.Range(0,3).Sum(k=>p[3*i+k]*p[3*j+k])-(i==j?1:0))>1e-7)return false;
        double det=p[0]*(p[4]*p[8]-p[5]*p[7])-p[1]*(p[3]*p[8]-p[5]*p[6])+p[2]*(p[3]*p[7]-p[4]*p[6]);
        return Math.Abs(det-1)<1e-7;
    }
    void RequireConnectionRebuild(IModelDoc2 doc,string stage,string message) {
        if(doc.EditRebuild3())return;
        var health=NativeMateHealth(doc);
        var affected=health.Select(row=>Json.Deserialize<Dictionary<string,object>>(Json.Serialize(row)))
            .Where(row=>Convert.ToInt32(row["error"])!=0||Convert.ToBoolean(row["warning"])).ToArray();
        var features=NativeFeatureDiagnostics(doc);
        var active=Sw.ActiveDoc as IModelDoc2;
        throw new CadFault("CONNECTION_CREATE_FAILED",message,new{
            stage,native_rebuild_return=false,
            requested_document_active=active!=null&&String.Equals(active.GetPathName(),doc.GetPathName(),StringComparison.OrdinalIgnoreCase),
            mate_health=new{scope="native_snapshot_at_rebuild_failure",mate_count=health.Length,
                affected_feature_count=affected.Length,affected_features=affected.Take(8).ToArray(),
                truncated=affected.Length>8,root_cause="not_proven"},
            root_feature_issue_count=features.Length,root_feature_issues=features.Take(8).ToArray()});
    }
    bool ConnectionMove(IModelDoc2 doc,IComponent2 moving,double[] target,out object observation) {
        var transform=(MathTransform)((IMathUtility)Sw.GetMathUtility()).CreateTransform(target);
        bool accepted=moving.SetTransformAndSolve3(transform,true);
        observation=new{backend="SetTransformAndSolve3",this_configuration=true,native_move_return=accepted};
        RequireConnectionRebuild(doc,"pose_trial_rebuild","有界位姿请求后装配重建未通过。");
        // Capture all poses in the caller before checking known mate errors.
        return accepted;
    }
    string ReadBlockedPoseWitness(UserModel model,IModelDoc2 doc,out string reason) {
        var documents=(Sw.GetDocuments() as object[]??new object[0]).Cast<IModelDoc2>().ToArray();
        var paths=documents.Select(d=>d.GetPathName()).ToArray();
        if(paths.Length!=model.Files.Length||!new HashSet<string>(paths,StringComparer.OrdinalIgnoreCase).SetEquals(model.Files)){
            reason="document_inventory_unconfirmed";return null;
        }
        var studies=StudyStates(doc);
        // Restrict the shortcut to the flat assembly's model tab and empty
        // animation timelines. A visible zero clock alone proves no cache.
        if(studies.Any(s=>s.active||s.type!=1||Math.Abs(s.time_s)>1e-8||s.duration_s>1e-8)){
            reason="history_or_active_study_present";return null;
        }
        reason="captured";
        return Json.Serialize(new{documents=documents.OrderBy(d=>d.GetPathName(),StringComparer.OrdinalIgnoreCase)
            .Select(d=>new{path=d.GetPathName(),configuration=d.ConfigurationManager.ActiveConfiguration.Name,
                part_dirty=d.GetPathName().Equals(model.Path,StringComparison.OrdinalIgnoreCase)?(bool?)null:d.GetSaveFlag()}).ToArray(),
            hashes=model.Files.Select(FileHash).ToArray(),studies=studies.OrderBy(s=>s.name,StringComparer.Ordinal).ToArray(),
            mate_references=ProbeWorkingState.MateIdentity(doc),
            references=UserComponents(doc).Select(c=>new{instance=c.Name2,configuration=c.ReferencedConfiguration}).ToArray()});
    }

    static bool ExactUnchangedProbePoses(Dictionary<string,double[]> before,Dictionary<string,double[]> observed) {
        return before.Count==observed.Count&&before.All(p=>observed.ContainsKey(p.Key)&&p.Value.SequenceEqual(observed[p.Key]));
    }

    public object ProbeAssemblyConnectionPose(string id,string componentId,string targetJson,string checkpointId,string probeId,int goalIndex=-1,bool allowedTrial=false) {
        RequireCompletedConnectionBatches(id);
        if(!System.Text.RegularExpressions.Regex.IsMatch(probeId,"^[a-f0-9]{32}$"))throw new CadFault("CONNECTION_REFERENCE_INVALID","试验ID无效。");
        var timing=new OperationTiming("connection_probe_native_body_before_artifact_write_and_transport");timing.Start("parse_model_and_target");
        var m=GetUserModel(id);string requestHash=ConnectionRequestFingerprint.Hash(targetJson);var target=Json.Deserialize<double[]>(targetJson);string path=Path.Combine(Root,"runs","connection-probes",probeId+".json");Directory.CreateDirectory(Path.GetDirectoryName(path));
        Dictionary<string,double[]> before=null,after=null,restored=null;bool accepted=false,undoAccepted=false;string parameters=null;Dictionary<string,bool> fixedStates=null;ConnectionInternalWitness internalWitness=null;Dictionary<string,string> fixedParents=null;
        bool touched=false,needsCheckpoint=false,undoAttempted=false,checkpointPerTrial=false,angularDriver=false,blockedPoseWitnessVerified=false;object postRestoreBatch=null;object moveObservation=null,undoObservation=null;Dictionary<string,object> driver=null;int[] originalIds=null;int? temporaryFeature=null;
        string blockedPoseReason="not_a_flat_forbidden_pose_probe";bool? assemblyDirtyBefore=null,assemblyDirtyAfter=null;
        List<Dictionary<string,object>> goals;
        if(connectionTrialGoals.TryGetValue(id,out goals)&&goalIndex>=0&&goalIndex<goals.Count) {
            var goal=goals[goalIndex];object raw;
            if((string)goal["component_a"]!=componentId)throw new CadFault("CONNECTION_REFERENCE_INVALID","试验目标组件与确认方案不符。");
            checkpointPerTrial=new[]{"revolute","cylindrical"}.Contains((string)goal["kind"]);
            if(allowedTrial&&(string)goal["kind"]=="prismatic"&&goal.TryGetValue("linear_trial_driver",out raw)&&raw!=null)driver=Json.Deserialize<Dictionary<string,object>>(Json.Serialize(raw));
            if(allowedTrial&&(string)goal["kind"]=="revolute"&&goal.TryGetValue("rotary_trial_driver",out raw)&&raw!=null){driver=Json.Deserialize<Dictionary<string,object>>(Json.Serialize(raw));angularDriver=true;}
        }
        try {
            timing.Start("scope_and_initial_batch");
            using(var scope=new Scope(this,m.Path,null))using(var batch=new NativeCommandBatch(()=>Sw.CommandInProgress,v=>Sw.CommandInProgress=v)) {
                timing.Start("model_scope_health_fingerprint_and_identity");
                var doc=scope.Doc;RequireConnectionModelScope(m,doc);RequireMatesHealthy(doc);Fingerprint(doc,m.Path);var moving=ResolveUserComponent(m,doc,componentId);
                if(moving.IsFixed()||moving.IsPatternInstance()||!ConnectionRigidTransform(target))throw new CadFault("CONNECTION_SCOPE_UNSUPPORTED","试验组件或目标变换无效。");
                timing.Start("initial_component_poses");before=ConnectionPoses(doc);var initial=before[componentId];
                if(allowedTrial&&goals!=null&&goalIndex>=0&&goalIndex<goals.Count&&(string)goals[goalIndex]["kind"]=="cylindrical") {
                    angularDriver=PoseValidation.RotationDistance(initial,target)>1e-8;object selectedDriver;
                    if(goals[goalIndex].TryGetValue(angularDriver?"rotary_trial_driver":"linear_trial_driver",out selectedDriver)&&selectedDriver!=null)
                        driver=Json.Deserialize<Dictionary<string,object>>(Json.Serialize(selectedDriver));
                }
                if(PoseValidation.TranslationDistance(initial,target)>PoseValidation.ConnectionTrialTranslationLimitM||PoseValidation.RotationDistance(initial,target)>PoseValidation.ConnectionTrialRotationLimitRad)
                    throw new CadFault("CONNECTION_SCOPE_UNSUPPORTED","试验超出5mm/1度封顶，未派发移动。",
                        new{reason="connection_trial_requested_pose_budget_failed",stage="before_native_trial_dispatch",component_id=componentId,probe_id=probeId,
                            requested_translation_mm=PoseValidation.TranslationDistance(initial,target)*1000,requested_rotation_deg=PoseValidation.RotationDistance(initial,target)*180/Math.PI});
                timing.Start("initial_mates_parameters_and_fixed_states");originalIds=EGAllMates(doc).Select(f=>f.GetID()).ToArray();parameters=CompletionOriginalParameters(doc,originalIds);fixedStates=UserComponents(doc).ToDictionary(c=>GTComponentId(doc,c),c=>c.IsFixed());
                var hierarchy=ConnectionHierarchyForModel(m,doc);if(hierarchy!=null){internalWitness=ConnectionInternalAssemblyWitness(m,doc);fixedParents=hierarchy.ToDictionary(v=>v.Key,v=>v.Value.Parent);}
                string blockedPoseWitness=null;
                if(checkpointPerTrial&&!allowedTrial&&driver==null&&internalWitness==null&&UserComponents(doc).All(c=>!c.IsSuppressed()&&!c.IsVirtual&&c.GetModelDoc2() is IPartDoc)) {
                    blockedPoseWitness=ReadBlockedPoseWitness(m,doc,out blockedPoseReason);
                    assemblyDirtyBefore=doc.GetSaveFlag();
                }
                Progress(activeJobId,"connection_native_pose_trial",0,0,null);
                timing.Start("native_trial_move_and_rebuild");
                if(driver!=null) {
                    if(angularDriver) {
                        if(Math.Abs(PoseValidation.RotationDistance(initial,target)-Math.PI/3600)>1e-8)throw new CadFault("CONNECTION_SCOPE_UNSUPPORTED","临时角度试验仅用于已确认的正反0.05度请求。");
                        var na=RelativeMotion.Unit(Json.Deserialize<double[]>(Json.Serialize(driver["normal_a_global"])));
                        var nb=RelativeMotion.Unit(Json.Deserialize<double[]>(Json.Serialize(driver["normal_b_global"])));
                        var desired=RelativeMotion.Vector(target,RelativeMotion.InverseVector(initial,na));
                        double angle=Math.Acos(Math.Max(-1,Math.Min(1,GTDot(desired,nb))));
                        if(angle<=.01||angle>=Math.PI-.01)throw new CadFault("CONNECTION_SCOPE_UNSUPPORTED","临时角度试验接近分支奇异位置，未创建约束。");
                        driver["value"]=angle;
                        moveObservation=new{backend="temporary_native_angle_constraint",target_angle_rad=angle,configuration_scope="owned_active_assembly",contact_or_force_tested=false};
                    }else {
                    var n=Json.Deserialize<double[]>(Json.Serialize(driver["normal_global"]));var delta=target.Skip(9).Take(3).Zip(initial.Skip(9).Take(3),(a,b)=>a-b).ToArray();
                    double step=GTDot(n,delta);
                    if(PoseValidation.RotationDistance(initial,target)>1e-9||Math.Abs(Math.Abs(step)-.0001)>1e-9||Math.Sqrt(delta.Select((v,i)=>Math.Pow(v-step*n[i],2)).Sum())>1e-9)
                        throw new CadFault("CONNECTION_SCOPE_UNSUPPORTED","临时直线驱动仅用于确认轴线的正反0.1mm试验。");
                    double signed=Convert.ToDouble(driver["signed_distance_m"])+step;
                    driver["value"]=Math.Abs(signed);driver["flip_dimension"]=signed>0;
                    }
                    touched=true;LastOperationRestoration="pending";var added=CreateConnectionMate(m,doc,driver);temporaryFeature=added.GetID();CheckMate(added,angularDriver?"temporary_angular_trial":"temporary_linear_trial");
                    if(!doc.EditRebuild3())throw new CadFault("CONNECTION_CREATE_FAILED","临时驱动约束试验求解重建失败。");accepted=true;
                }else {touched=true;LastOperationRestoration="pending";accepted=ConnectionMove(doc,moving,target,out moveObservation);}
                timing.Start("trial_component_poses_and_health");after=ConnectionPoses(doc);RequireMatesHealthy(doc);
                timing.Start("trial_parameters_count_and_fixed_states");
                if(!ConnectionInternalWitnessMatches(internalWitness,ConnectionInternalAssemblyWitness(m,doc)))throw new CadFault("CONNECTION_CREATE_FAILED","试验改变了子装配内部关系。");
                if(parameters!=CompletionOriginalParameters(doc,originalIds)||EGAllMates(doc).Length!=originalIds.Length+(driver==null?0:1)||UserComponents(doc).Any(c=>c.IsFixed()!=fixedStates[GTComponentId(doc,c)]))throw new CadFault("CONNECTION_CREATE_FAILED","试验改变原配合参数、数量或固定状态。");
                var budgetFailure=PoseValidation.ConnectionTrialBudgetFailure(before,after,componentId,target);
                if(budgetFailure!=null)
                    throw new CadFault("CONNECTION_CREATE_FAILED","试验后组件范围变化或有组件位姿超出5mm/1度封顶。",
                        new{pose_budget=budgetFailure,probe_id=probeId,goal_index=goalIndex,allowed_trial=allowedTrial,native_trial_return=accepted,native_move=moveObservation});
                timing.Start("pre_restore_observations_and_scope_exit");bool unchanged=before.Count==after.Count&&before.All(v=>after.ContainsKey(v.Key)&&PoseValidation.Matches(v.Value,after[v.Key]));
                Progress(activeJobId,"connection_verify_trial_restore",0,0,null);
                if(driver==null&&!checkpointPerTrial&&!unchanged){undoAttempted=true;undoAccepted=ConnectionMove(doc,moving,initial,out undoObservation);}
                restored=ConnectionPoses(doc);
                if(blockedPoseWitness!=null) {
                    assemblyDirtyAfter=doc.GetSaveFlag();
                    blockedPoseReason="observed_pose_changed";
                    if(ExactUnchangedProbePoses(before,after)&&ExactUnchangedProbePoses(before,restored)) {
                        string afterWitness=ReadBlockedPoseWitness(m,doc,out blockedPoseReason);
                        // The model-tab solve can mark the isolated assembly dirty even for
                        // an exact projection onto its start. No save is performed here.
                        // The finish path restores a saved checkpoint before delivery.
                        blockedPoseWitnessVerified=blockedPoseWitness==afterWitness&&!(assemblyDirtyBefore==true&&assemblyDirtyAfter==false);
                        if(afterWitness!=null)blockedPoseReason=blockedPoseWitnessVerified?"scope_and_pose_verified_unchanged":"scope_or_save_observation_changed";
                    }
                }
                needsCheckpoint=(checkpointPerTrial&&!blockedPoseWitnessVerified)||driver!=null||before.Count!=restored.Count||!before.All(v=>restored.ContainsKey(v.Key)&&PoseValidation.Matches(v.Value,restored[v.Key]));
                RequireMatesHealthy(doc);
                if(parameters!=CompletionOriginalParameters(doc,originalIds)||UserComponents(doc).Any(c=>c.IsFixed()!=fixedStates[GTComponentId(doc,c)]))throw new CadFault("CONNECTION_CREATE_FAILED","试验反向恢复改变了配合参数或固定状态。");
            }
            if(needsCheckpoint) {
                timing.Start("checkpoint_restore_close_reopen_and_verify");
                RestoreUserCheckpoint(id,checkpointId);m=GetUserModel(id);
                timing.Start("post_restore_readonly_batch");
                using(var scope=new Scope(this,m.Path,null)) {
                    // Entire checkpoint restore finishes before this read-only
                    // batch starts. No retained objects cross the reopen.
                    var batch=new NativeCommandBatch(()=>Sw.CommandInProgress,value=>Sw.CommandInProgress=value);
                    try {
                        restored=ConnectionPoses(scope.Doc);RequireMatesHealthy(scope.Doc);
                        if(parameters!=CompletionOriginalParameters(scope.Doc,originalIds)||EGAllMates(scope.Doc).Length!=originalIds.Length||UserComponents(scope.Doc).Any(c=>c.IsFixed()!=fixedStates[GTComponentId(scope.Doc,c)]))
                            throw new CadFault("CONNECTION_CREATE_FAILED","试验检查点恢复后配合参数、数量或固定状态不符。");
                    }finally {batch.Dispose();postRestoreBatch=batch.Export();}
                }
            }
            timing.Start("final_pose_and_source_validation");
            using(var internalScope=new Scope(this,m.Path,null))if(!ConnectionInternalWitnessMatches(internalWitness,ConnectionInternalAssemblyWitness(m,internalScope.Doc)))throw new CadFault("CONNECTION_CREATE_FAILED","恢复后的子装配内部关系未保持。");
            if(before.Count!=restored.Count||!before.All(v=>restored.ContainsKey(v.Key)&&PoseValidation.Matches(v.Value,restored[v.Key])))throw new CadFault("CONNECTION_CREATE_FAILED","有界试验未恢复全部姿态。");
            VerifyUserSources(m);LastOperationRestoration="restored";
            timing.Finish();var evidence=new{native_timings=timing.Export(),post_restore_native_batch=postRestoreBatch,model_id=id,component_id=componentId,probe_id=probeId,request_target_sha256=requestHash,target=target,before=before,after=after,restored=restored,
                fixed_states=fixedStates,fixed_reference_parents=fixedParents,internal_subassembly_state_unchanged=true,native_trial_return=accepted,native_set_transform_return=driver==null?(bool?)accepted:null,
                native_undo_attempted=undoAttempted,native_undo_return=undoAttempted?(bool?)undoAccepted:null,checkpoint_fallback_used=driver==null&&!checkpointPerTrial&&needsCheckpoint,
                per_trial_checkpoint_required=checkpointPerTrial&&!blockedPoseWitnessVerified,
                blocked_probe_exact_no_change_verified=blockedPoseWitnessVerified,
                blocked_probe_restore_decision=new{reason=blockedPoseReason,assembly_dirty_before=assemblyDirtyBefore,assembly_dirty_after=assemblyDirtyAfter,
                    isolated_assembly_saved_during_probe=false},
                solver_state_restoration=blockedPoseWitnessVerified?"verified_unchanged_flat_pose_probe":checkpointPerTrial?"saved_result_closed_reopened_and_verified":"pose_undo_or_verified_checkpoint",
                checkpoint_restore_used=needsCheckpoint,temporary_trial_feature_id=temporaryFeature,temporary_trial_feature_removed=driver==null?(bool?)null:true,
                temporary_trial_feature_status=driver==null?"not_used":"removed_and_checkpoint_verified",
                native_backend=driver!=null?(angularDriver?"temporary_native_angle_constraint_solve_and_result_checkpoint_restore":"temporary_native_distance_constraint_solve_and_result_checkpoint_restore"):"SetTransformAndSolve3_then_rebuild",
                native_move=moveObservation,native_undo=undoObservation,
                original_mates_parameters_unchanged=true,restoration_status="restored",native_motion_study_solved=false};AtomicJson(path,evidence);
            return new{probe_id=probeId,artifact_path=path,sha256=FileHash(path).Replace("-","").ToLowerInvariant(),restoration_status="restored",native_motion_study_solved=false};
        }catch(Exception error) {
            timing.Finish();
            if(touched){
                LastOperationRestoration="unknown";
                if(!(error is COMException)&&!(error is ComponentInventoryReadFault)&&!(error is NativeCommandStateException)&&LastContextRestoration!="unknown") {
                    try {
                        RestoreUserCheckpoint(id,checkpointId);m=GetUserModel(id);
                        using(var scope=new Scope(this,m.Path,null)) {
                            restored=ConnectionPoses(scope.Doc);RequireMatesHealthy(scope.Doc);
                            if(parameters!=CompletionOriginalParameters(scope.Doc,originalIds)||EGAllMates(scope.Doc).Length!=originalIds.Length||UserComponents(scope.Doc).Any(c=>c.IsFixed()!=fixedStates[GTComponentId(scope.Doc,c)]))throw new Exception("TRIAL_RESTORE_PARAMETERS_CHANGED");
                        }
                        if(before.Count==restored.Count&&before.All(v=>restored.ContainsKey(v.Key)&&PoseValidation.Matches(v.Value,restored[v.Key])))LastOperationRestoration="restored";
                    }catch(Exception){LastOperationRestoration="unknown";}
                }
                AtomicJson(path,new{native_timings=timing.Export(),post_restore_native_batch=postRestoreBatch,probe_id=probeId,model_id=id,component_id=componentId,request_target_sha256=requestHash,target=target,before=before,after=after,restored=restored,
                    native_move=moveObservation,native_undo=undoObservation,failure=FailureEvidence(error),restoration_status=LastOperationRestoration,automatic_retry=false});
            }
            throw;
        }
    }
    // Development fixture only. Native deletion API documented by SOLIDWORKS:
    // https://help.solidworks.com/2021/english/api/sldworksapi/SolidWorks.Interop.sldworks~SolidWorks.Interop.sldworks.ICoincidentMateFeatureData.html
    void VerifyCenteredSupports(IModelDoc2 doc,List<Dictionary<string,object>> goals) {
        var ids=new HashSet<int>();
        foreach(var goal in goals) {
            object raw;
            if(goal.TryGetValue("centered_width_feature_ids",out raw)&&raw!=null)
                foreach(int value in Json.Deserialize<int[]>(Json.Serialize(raw)))ids.Add(value);
        }
        if(ids.Count==0)return;
        foreach(var feature in BasicMateFeatures(doc)) {
            if(!ids.Contains(feature.GetID()))continue;
            var data=feature.GetDefinition() as IWidthMateFeatureData;
            if(data==null||data.ConstraintType!=(int)SolidWorks.Interop.swconst.swMateWidthOptions_e.swMateWidth_Centered||
                EGSuppressed(feature))break;
            ids.Remove(feature.GetID());
        }
        if(ids.Count!=0)throw new CadFault("CONNECTION_PLAN_STALE","作为轴向定位的居中宽度配合已变化或不可读取，停止补齐。");
    }
    public object TestConnectionDeletion(string id,int featureId) {
        if(System.Environment.GetEnvironmentVariable("SW_MCP_FAULT_TESTS")!="1")throw new CadFault("FAULT_TESTS_DISABLED","仅用于自建删除配合夹具。");
        var m=GetUserModel(id);
        using(var scope=new Scope(this,m.Path,null)) {
            var doc=scope.Doc;Fingerprint(doc,m.Path);var saved=PrepareConnectionModelScope(m,doc);
            var features=EGAllMates(doc).ToArray();var feature=features.SingleOrDefault(f=>f.GetID()==featureId);
            if(feature==null||EGSuppressed(feature))throw new CadFault("CONNECTION_REFERENCE_INVALID","夹具配合ID不存在或已压缩。");
            var ids=features.Select(f=>f.GetID()).OrderBy(v=>v).ToArray();var before=Transforms(doc);LastOperationRestoration="pending";
            doc.ClearSelection2(true);
            try {if(!feature.Select2(false,0)||!doc.Extension.DeleteSelection2(0))throw new CadFault("CONNECTION_CREATE_FAILED","受控删除配合未成功。");}
            finally {doc.ClearSelection2(true);}
            var remaining=EGAllMates(doc).Select(f=>f.GetID()).OrderBy(v=>v).ToArray();
            if(!remaining.SequenceEqual(ids.Where(v=>v!=featureId))||!doc.EditRebuild3())throw new CadFault("CONNECTION_CREATE_FAILED","删除影响了目标外配合或重建失败。");
            RequireMatesHealthy(doc);var after=Transforms(doc);
            if(before.Count!=after.Count||!before.All(v=>after.ContainsKey(v.Key)&&PoseValidation.Matches(v.Value,after[v.Key])))throw new CadFault("CONNECTION_CREATE_FAILED","受控删除改变初态，停止后续夹具操作。");
            SaveOwnedDocuments(m);m.Revision++;SaveUserModel(m);LastOperationRestoration="restored";
            return new{model_id=id,deleted_native_feature_id=featureId,original_mate_count=ids.Length,remaining_mate_count=remaining.Length,
                test_only=true,source_files_unchanged=UserSourcesUnchanged(m),preparation=saved};
        }
    }
    public object TestConnectionSuppression(string id,int featureId) {
        if(System.Environment.GetEnvironmentVariable("SW_MCP_FAULT_TESTS")!="1")throw new CadFault("FAULT_TESTS_DISABLED","仅用于本机受控缺配合副本。");
        var m=GetUserModel(id);
        using(var scope=new Scope(this,m.Path,null)) {
            var doc=scope.Doc;Fingerprint(doc,m.Path);var saved=PrepareConnectionModelScope(m,doc);
            var feature=EGAllMates(doc).SingleOrDefault(f=>f.GetID()==featureId);
            if(feature==null||EGSuppressed(feature))throw new CadFault("CONNECTION_REFERENCE_INVALID","夹具配合ID不存在或已压缩。");
            var before=Transforms(doc);LastOperationRestoration="pending";
            if(!feature.SetSuppression2(0,1,null)||!EGSuppressed(feature)||!doc.EditRebuild3())throw new CadFault("CONNECTION_CREATE_FAILED","受控缺配合夹具未成功。");
            RequireMatesHealthy(doc);var after=Transforms(doc);
            if(before.Count!=after.Count||!before.All(v=>after.ContainsKey(v.Key)&&PoseValidation.Matches(v.Value,after[v.Key])))throw new CadFault("CONNECTION_CREATE_FAILED","受控压缩意外改变初态。");
            SaveOwnedDocuments(m);m.Revision++;SaveUserModel(m);LastOperationRestoration="restored";
            return new{model_id=id,suppressed_native_feature_id=featureId,test_only=true,source_files_unchanged=UserSourcesUnchanged(m),preparation=saved};
        }
    }
}
