using System;
using System.IO;
using System.Linq;
using System.Collections.Generic;
using SolidWorks.Interop.sldworks;
using SolidWorks.Interop.swconst;

public partial class Cad {
    class MatePlan {
        public string Id,ModelId,EntityA,EntityB,Type,Alignment,Signature,BaselineRunId,CheckpointId;
        public int Revision,AppliedRevision;
        public double DistanceMm,MaximumTranslationMm=1,MaximumRotationDeg=1;
        public bool LockRotation,Consumed;
        public object ExistingPreflight;
    }
    readonly Dictionary<string,MatePlan> matePlans=new Dictionary<string,MatePlan>();
    static int BasicMateType(string type){switch(type){case "coincident":return (int)swMateType_e.swMateCOINCIDENT;case "concentric":return (int)swMateType_e.swMateCONCENTRIC;case "distance":return (int)swMateType_e.swMateDISTANCE;case "parallel":return (int)swMateType_e.swMatePARALLEL;case "perpendicular":return (int)swMateType_e.swMatePERPENDICULAR;default:throw new CadFault("UNSUPPORTED_BASIC_MATE","仅支持同心、重合、距离、平行、垂直配合。");}}
    object MateReference(UserModel m,IModelDoc2 doc,string id) {
        string value;if(!m.Entities.TryGetValue(id??"",out value))throw MissingEntity(m,id,true);
        int error;var face=doc.Extension.GetObjectByPersistReference3(Convert.FromBase64String(value),out error);
        if(!(face is IFace2)&&!(face is IEdge)||error!=0)throw new CadFault("MATE_REFERENCE_STALE","原生参考解析失败；请重新查询，不自动改绑同名面。",new{model_id=m.Id,entity_id=id,current_revision=m.Revision,native_reference_error=error,required_tool="list_mate_references"});
        var owner=((IEntity)face).GetComponent() as IComponent2;
        var top=((object[])((IAssemblyDoc)doc).GetComponents(true)).Cast<IComponent2>();
        if(owner==null||!top.Any(c=>c.Name2==owner.Name2)||owner.IsSuppressed()||owner.IsSpeedPak||owner.GetModelDoc2()==null||!owner.GetPathName().EndsWith(".SLDPRT",StringComparison.OrdinalIgnoreCase))throw new CadFault("MATE_COMPONENT_UNSUPPORTED","首版仅支持已解析的顶层刚体零件。");
        if(!m.Files.Contains(owner.GetPathName(),StringComparer.OrdinalIgnoreCase))throw new CadFault("MATE_REFERENCE_NOT_ISOLATED","参考零件不在登记的副本文件集合中。");
        return face;
    }
    IFace2 MateFace(UserModel m,IModelDoc2 doc,string id){var reference=MateReference(m,doc,id);var face=reference as IFace2;if(face==null)throw new CadFault("MOTION_REFERENCE_TYPE_MISMATCH","马达参考仍须使用面；圆边仅用于同轴配合。");return face;}
    Dictionary<string,object> MateGeometry(IModelDoc2 doc,IFace2 face,IComponent2 knownComponent=null,double[] knownPose=null,string knownComponentId=null,bool? knownFixed=null,string knownInstance=null) {
        var surface=(ISurface)face.GetSurface();bool cylinder=surface.IsCylinder();if(!cylinder&&!surface.IsPlane())throw new CadFault("MATE_GEOMETRY_UNSUPPORTED","仅支持圆柱面及平面。");
        var c=knownComponent??((IEntity)face).GetComponent() as IComponent2;if(c==null)throw new CadFault("MATE_GEOMETRY_OWNER_UNAVAILABLE","无法确认配合面的组件坐标系。");var data=(double[])(cylinder?surface.CylinderParams:surface.PlaneParams);var pose=knownPose??(double[])c.GetTotalTransform(false).ArrayData;
        var axis=ApplyPose(pose,cylinder?data.Skip(3).Take(3).ToArray():data.Take(3).ToArray(),false);double norm=Math.Sqrt(axis.Sum(v=>v*v));if(norm<1e-12)throw new Exception("INVALID_MATE_GEOMETRY");
        string reference=Convert.ToBase64String((byte[])doc.Extension.GetPersistReference3(face));
        var result=new Dictionary<string,object>{{"entity_id",StableId("entity_",reference)},{"component_id",knownComponentId??StableId("component_",Convert.ToBase64String((byte[])doc.Extension.GetPersistReference3(c)))},{"instance",knownInstance??c.Name2},{"kind",cylinder?"cylindrical_axis":"planar_normal"},{"axis_global",axis.Select(v=>v/norm).ToArray()},{"reference_point_global_m",ApplyPose(pose,cylinder?data.Take(3).ToArray():data.Skip(3).Take(3).ToArray(),true)},{"area_m2",face.GetArea()},{"cylinder_radius_m",cylinder?(double?)data[6]:null},{"fixed_component",knownFixed??c.IsFixed()},{"requires_user_selection",true}};
        if(!cylinder)AddPlanarFaceSense(result,face,axis.Select(v=>v/norm).ToArray());
        return result;
    }
    // IFace2.FaceInSurfaceSense is TRUE when face and surface normals oppose.
    // Keep analytic axis_global unchanged: mate planes are unoriented geometry.
    static void AddPlanarFaceSense(Dictionary<string,object> row,IFace2 face,double[] surfaceNormal) {
        bool opposite=face.FaceInSurfaceSense();
        row["face_in_surface_sense"]=opposite;
        row["face_normal_global"]=surfaceNormal.Select(v=>opposite?-v:v).ToArray();
        row["face_normal_source"]="IFace2.FaceInSurfaceSense_and_transformed_ISurface.PlaneParams";
    }
    string MateSignature(UserModel m,IModelDoc2 doc){object timing;return MateSignature(m,doc,out timing);}
    string MateSignature(UserModel m,IModelDoc2 doc,out object timings) {object identity;return MateSignature(m,doc,out timings,out identity);}
    string MateSignature(UserModel m,IModelDoc2 doc,out object timings,out object identity) {
        identity=null;timings=null;var clock=new OperationTiming("plan_signature_full_saved_and_live_input_observation");
        clock.Start("batch_setup");using(var batch=new NativeCommandBatch(()=>Sw.CommandInProgress,v=>Sw.CommandInProgress=v)) {
            clock.Start("loaded_input_documents");
            var loaded=(Sw.GetDocuments() as object[]??new object[0]).Cast<IModelDoc2>().Select(d=>new{document=d,path=d.GetPathName()}).Where(d=>m.Files.Contains(d.path,StringComparer.OrdinalIgnoreCase)).OrderBy(d=>d.path,StringComparer.OrdinalIgnoreCase).Select(d=>new{path=d.path,stamp=d.document.GetUpdateStamp(),dirty=d.document.GetSaveFlag()}).ToArray();
            clock.Start("configuration_and_file_hashes");string configuration=doc.ConfigurationManager.ActiveConfiguration.Name;var files=m.Files.ToDictionary(p=>p,p=>FileHash(p));
            clock.Start("all_component_poses");var poses=Transforms(doc);clock.Start("all_study_states");var studies=StudyStates(doc);
            clock.Start("native_mate_inventory");var extra=new List<IFeature>();var features=BasicMateFeatures(doc,extra);
            if(extra.Count!=0)throw new CadFault("CONNECTION_REFERENCE_INVALID",
                "发现无法通过 IMate2 表达的就地配合。保留只读证据，不签发配合写入方案。",
                new{reason="native_in_place_mate_not_in_signature",native_in_place_count=extra.Count,
                    signature_complete=false,write_dispatched=false,automatic_reference_substitution=false});
            clock.Start("mate_identity_and_parameters");var mates=ProbeWorkingState.MateIdentity(doc,features);
            clock.Start("mate_feature_health");var health=ProbeWorkingState.MateHealthIdentity(doc,features);
            clock.Start("component_identity");var components=ProbeWorkingState.ComponentIdentity(doc);
            clock.Start("serialize_and_hash");identity=new{revision=m.Revision,configuration=configuration,files=files,documents=loaded,poses=poses,studies=studies,mates=mates,mate_health=health,component_identity=components};string signature=StableId("state_",Json.Serialize(identity));
            clock.Finish();timings=clock.Export();return signature;
        }
    }
    public object ListMateReferences(string id,string componentId,string kind,int limit,string cursor,bool compact=false,int faceOffset=0,double mateContextBudgetS=10,double geometryScanBudgetS=10,int edgeOffset=0) {
        if(kind=="circular_edge")return ListCircularMateReferences(id,componentId,limit,cursor,compact,edgeOffset,geometryScanBudgetS);
        if(edgeOffset!=0)throw new CadFault("INVALID_EDGE_OFFSET","edge_offset只适用于circular_edge。");
        if(!GeometryScanBudget.ValidSeconds(geometryScanBudgetS))throw new CadFault("INVALID_GEOMETRY_SCAN_BUDGET","geometry_scan_budget_s须为1–60秒有限数值。");
        if(!MateContextBudgetPolicy.Valid(mateContextBudgetS))throw new CadFault("INVALID_MATE_CONTEXT_BUDGET","mate_context_budget_s 须为1–30秒有限数值。");
        if(limit<1||limit>50||!new[]{"","cylindrical_axis","planar_normal"}.Contains(kind??""))throw new CadFault("INVALID_MATE_REFERENCE_OPTIONS","limit须在1–50，kind须为平面或圆柱面类型。");
        if(faceOffset<0||(faceOffset>0&&string.IsNullOrEmpty(componentId)))throw new CadFault("INVALID_FACE_OFFSET","非零face_offset必须限定component_id。修改模型后从0重新查询。");
        var queryTiming=new OperationTiming();queryTiming.Start("model_manifest");var m=GetUserModel(id);queryTiming.Start("open_scope");using(var scope=new Scope(this,m.Path,null)) {
            string pageQuery=GeometryPageQuery("list_mate_references",m,componentId,kind,compact,faceOffset,mateContextBudgetS,false,geometryScanBudgetS);if(!string.IsNullOrEmpty(cursor))return ContinueGeometryPage(m,scope.Doc,pageQuery,cursor,limit,"list_mate_references",queryTiming);
            queryTiming.Start("component_inventory");InspectUserCore(m,scope.Doc);var cs=((object[])((IAssemblyDoc)scope.Doc).GetComponents(true)).Cast<IComponent2>().OrderBy(c=>c.Name2,StringComparer.Ordinal).ToArray();if(cs.Length>500)throw new Exception("COMPONENT_BUDGET_EXCEEDED");
            if(!string.IsNullOrEmpty(componentId)&&!cs.Any(c=>StableId("component_",Convert.ToBase64String((byte[])scope.Doc.Extension.GetPersistReference3(c)))==componentId)){ResolveUserComponent(m,scope.Doc,componentId);throw new CadFault("MATE_COMPONENT_UNSUPPORTED","已找到组件，但配合查询仅支持顶层组件。",new{model_id=id,component_id=componentId,required_tool="inspect_model",required_arguments=new{model_id=id,detail_level="components"}});}
            queryTiming.Start("candidate_geometry");var entities=new List<Dictionary<string,object>>();var references=new Dictionary<string,string>();var omitted=new List<string>();var truncated=new List<string>();var excluded=new List<object>();var skipped=new List<object>();var geometryBudget=NewGeometryBudget(geometryScanBudgetS);var nextQueries=new List<object>();
            foreach(var c in cs) {
                string cid=StableId("component_",Convert.ToBase64String((byte[])scope.Doc.Extension.GetPersistReference3(c)));if(!string.IsNullOrEmpty(componentId)&&cid!=componentId)continue;
                if(!geometryBudget.Continue()){nextQueries.Add(new{component_id=cid,face_offset=0});continue;}
                string reason=c.IsSuppressed()?"suppressed":c.IsSpeedPak?"speedpak":!c.GetPathName().EndsWith(".SLDPRT",StringComparison.OrdinalIgnoreCase)?"subassembly":null;
                if(reason!=null){omitted.Add(c.Name2);excluded.Add(GeometryIssue(c,cid,reason));continue;}
                string geometryStatus;IFace2[] geometry;
                try{geometry=ComponentFaces(c,out geometryStatus);}catch(CadFault e){omitted.Add(c.Name2);skipped.Add(GeometryIssue(c,cid,e.Code,e));continue;}
                if(geometryStatus=="resolved_bodyless"){omitted.Add(c.Name2);excluded.Add(GeometryIssue(c,cid,geometryStatus));continue;}
                if(faceOffset>geometry.Length)throw new CadFault("FACE_OFFSET_OUT_OF_RANGE","face_offset超出该组件原生面列表；请从0重查。");
                var componentPose=(double[])c.GetTotalTransform(false).ArrayData;bool componentFixed=c.IsFixed();string componentInstance=c.Name2;int eligibleCount=0;
                for(int faceIndex=faceOffset;faceIndex<geometry.Length;faceIndex++) {
                    if(!geometryBudget.Continue()){nextQueries.Add(new{component_id=cid,face_offset=faceIndex});break;}
                    var face=geometry[faceIndex];var surface=(ISurface)face.GetSurface();geometryBudget.ReadFaces++;bool valid=kind=="cylindrical_axis"?surface.IsCylinder():kind=="planar_normal"?surface.IsPlane():surface.IsCylinder()||surface.IsPlane();if(!valid)continue;
                    if(eligibleCount++>=128){truncated.Add(c.Name2);nextQueries.Add(new{component_id=cid,face_offset=faceIndex});break;}
                    var row=MateGeometry(scope.Doc,face,c,componentPose,cid,componentFixed,componentInstance);row["native_face_index"]=faceIndex;entities.Add(row);references[(string)row["entity_id"]]=Convert.ToBase64String((byte[])scope.Doc.Extension.GetPersistReference3(face));
                }
            }
            geometryBudget.Finish();queryTiming.Start("mate_context");var mateContextScan=AnnotateCandidateMates(scope.Doc,entities,mateContextBudgetS);queryTiming.Start("pagination_signature");string guard=GeometryQuerySignature(m,scope.Doc);int offset=0;
            if(compact)foreach(var row in entities){row.Remove("requires_user_selection");}
            var page=entities.Skip(offset).Take(limit).ToList();var response=new Dictionary<string,object>{{"model_id",id},{"model_revision",m.Revision},{"total",entities.Count},{"detail_level",compact?"compact":"full"},{"omitted_components",omitted.Take(20).ToArray()},{"omitted_component_count",omitted.Count},{"excluded_components",excluded.Take(20).ToArray()},{"excluded_component_count",excluded.Count},{"skipped_components",skipped.Take(20).ToArray()},{"skipped_component_count",skipped.Count},{"truncated_components",truncated.Take(20).ToArray()},{"truncated_component_count",truncated.Count},{"diagnostic_component_limit",20},{"geometry_complete",skipped.Count==0&&truncated.Count==0&&nextQueries.Count==0},{"per_component_face_budget",128},{"claim","explicit_geometric_references_no_design_intent_inference"}};
            foreach(var row in entities){row["equivalent_face_count"]=1;row["geometrically_equivalent_observed_face_count"]=entities.Count(other=>CandidateGeometry.Key((string)other["component_id"],(string)other["kind"],(double[])other["axis_global"],(double[])other["reference_point_global_m"])==CandidateGeometry.Key((string)row["component_id"],(string)row["kind"],(double[])row["axis_global"],(double[])row["reference_point_global_m"]));row["entity_identity_source"]="sha256_of_native_persistent_reference_truncated_24_same_registered_model";row["geometry_equivalence_is_not_same_face"]=true;}
            foreach(var row in page){row["reference_source"]="list_mate_references";row["registration_status"]="registered_by_this_page";row["registration_lifetime"]="shared_face_namespace_invalidated_by_checkpoint_restore_or_reference_state_change_requery";}
            queryTiming.Finish();response["host_timings"]=queryTiming.Export();response["timing_scope"]="query_body_through_signature_excludes_registration_disposal_transport";response["reference_capability"]=new{supported="top_level_planar_cylindrical_faces",unsupported=new[]{"edge","sketch_segment","vertex"},automatic_substitution=false};response["mate_context_scan"]=mateContextScan;response["geometry_scan"]=geometryBudget.Export(nextQueries.Take(5).ToArray(),nextQueries.Count,!string.IsNullOrEmpty(componentId));response["face_offset"]=faceOffset;response["total_scope"]=nextQueries.Count>0?"observed_subset_not_full_model":"observed_full_scan";response["warning_codes"]=QueryWarningCodes(geometryBudget.Exhausted,mateContextScan);response["query_completion_status"]=(bool)response["geometry_complete"]?"complete_supported_geometry":"partial_pending_or_unresolved";response["absence_of_kind_proven"]=false;response["client_next_action"]=nextQueries.Count>0?"read_pages_then_continue_components_never_infer_missing_geometry":"read_pages_and_review_skipped_unresolved_no_automatic_retry";
            GeometryQueryScope.Apply(response,componentId,cs.Length,string.IsNullOrEmpty(componentId)?cs.Length:1,skipped.Count==0&&truncated.Count==0&&nextQueries.Count==0,nextQueries.Count);
            var context=Json.Deserialize<Dictionary<string,object>>(Json.Serialize(mateContextScan));response["mate_context_scan"]=context;MateContextBudgetPolicy.Apply(response,(bool)context["enumeration_complete"]&&Convert.ToInt32(context["unresolved_reference_count"])==0,(bool)context["scan_budget_exhausted"]&&(!context.ContainsKey("feature_limit_exhausted")||!(bool)context["feature_limit_exhausted"]),"list_mate_references",new Dictionary<string,object>{{"model_id",id},{"component_id",componentId},{"kind",kind},{"limit",limit},{"detail_level",compact?"compact":"full"},{"face_offset",faceOffset},{"geometry_scan_budget_s",geometryScanBudgetS}},mateContextBudgetS);
            if(compact)GeometryPageBudget.CompactMetadata(response);
            return FreezeGeometryPage(m,pageQuery,guard,response,entities,references,limit,"list_mate_references");
        }
    }
    void CheckMatePair(object a,object b,string type,bool lockRotation) {
        var ca=(IComponent2)((IEntity)a).GetComponent();var cb=(IComponent2)((IEntity)b).GetComponent();
        var fa=a as IFace2;var fb=b as IFace2;bool valid=type=="concentric"?IsConcentricReference(a)&&IsConcentricReference(b):fa!=null&&fb!=null&&((ISurface)fa.GetSurface()).IsPlane()&&((ISurface)fb.GetSurface()).IsPlane();
        ValidateBasicMatePairRules(type,lockRotation,ca.Name2,cb.Name2,ca.IsFixed(),cb.IsFixed(),valid);
    }
    void RequireMateInitialTime(IModelDoc2 doc,UserModel model=null){var blockers=StudyStates(doc).Where(s=>Math.Abs(s.time_s)>1e-8).ToArray();if(blockers.Length>0)throw new CadFault("MATE_REQUIRES_INITIAL_TIME","配合操作需要初始姿态；请显式归零列出的算例，再重新生成方案。",new{blocking_studies=blockers,required_tool="reset_study_time",automatic_calculate=false,reset_guidance=blockers.Select(s=>MateResetGuidance(model,s)).ToArray(),nonzero_studies_cannot_be_ignored=true});}
    object MateResetGuidance(UserModel model,StudyState state){var result=Json.Deserialize<Dictionary<string,object>>(Json.Serialize(StudyCacheBudget.ResetGuidance(state.name,state.duration_s,state.fps,state.type,state.active)));if(model!=null){result["model_id"]=model.Id;var branch=result["new_model_reset_option"] as Dictionary<string,object>;if(branch!=null){((Dictionary<string,object>)branch["arguments"])["model_id"]=model.Id;branch["required_first_call"]=new{tool="create_model_checkpoint",arguments=new{model_id=model.Id},checkpoint_required_from_this_response=true};}}return result;}
    void RequireMatesHealthy(IModelDoc2 doc){foreach(var row in NativeMateHealth(doc)){var d=Json.Deserialize<Dictionary<string,object>>(Json.Serialize(row));if(Convert.ToInt32(d["error"])!=0)throw new CadFault("MATE_REBUILD_FAILED","存在配合错误，不能判定创建成功。",d);}}
    static IFeature[] BasicMateFeatures(IModelDoc2 doc){return BasicMateFeatures(doc,null);}
    static IFeature[] BasicMateFeatures(IModelDoc2 doc,List<IFeature> inPlace){
        var rows=new List<IFeature>();
        for(var f=doc.FirstFeature() as IFeature;f!=null;f=f.GetNextFeature() as IFeature){
            if(f.GetTypeName2()!="MateGroup")continue;
            for(var child=f.GetFirstSubFeature() as IFeature;child!=null;child=child.GetNextSubFeature() as IFeature){
                if(child.GetSpecificFeature2() is IMate2)rows.Add(child);
                else if(inPlace!=null&&child.GetTypeName2()=="MateInPlace")inPlace.Add(child);
            }
        }
        return rows.ToArray();
    }
    static object[] InPlaceEvidence(IModelDoc2 doc,List<IFeature> extra){
        if(extra.Count==0)return new object[0];
        var byFeature=new Dictionary<int,List<string>>();
        foreach(var c in UserComponents(doc)){
            if(c.IsSuppressed())continue;
            foreach(var f in (c.GetMates() as object[]??new object[0]).OfType<IFeature>()){
                if(f.GetTypeName2()!="MateInPlace")continue;
                int id=f.GetID();
                if(!byFeature.ContainsKey(id))byFeature[id]=new List<string>();
                byFeature[id].Add(c.Name2);
            }
        }
        return extra.GroupBy(f=>f.GetID()).Select(group=>{
            var f=group.First();
            bool warning;int error=f.GetErrorCode2(out warning);
            var parents=(f.GetParents() as object[]??new object[0]).OfType<IFeature>().ToArray();
            return (object)new{name=f.Name,native_feature_id=group.Key,native_feature_type=f.GetTypeName2(),
                suppressed=EGSuppressed(f),error,warning,
                parent_features=parents.Select(p=>new{name=p.Name,type=p.GetTypeName2(),native_feature_id=p.GetID()}).ToArray(),
                parent_components=parents.Select(p=>p.GetSpecificFeature2()).OfType<IComponent2>().Select(c=>c.Name2).Distinct().ToArray(),
                member_instances=byFeature.ContainsKey(group.Key)?byFeature[group.Key].Distinct().ToArray():new string[0],
                reference_identity_verified=false,usable_for_writes=false};
        }).ToArray();
    }
    static string[] DirectRotationLocks(IModelDoc2 doc,string instance){return BasicMateFeatures(doc).Where(f=>{var data=f.GetDefinition() as IConcentricMateFeatureData;if(data==null||!data.LockRotation)return false;var mate=(IMate2)f.GetSpecificFeature2();var cs=Enumerable.Range(0,mate.GetMateEntityCount()).Select(i=>mate.MateEntity(i).ReferenceComponent as IComponent2).Where(c=>c!=null).ToArray();return cs.Any(c=>c.Name2==instance)&&cs.Any(c=>c.Name2!=instance&&c.IsFixed());}).Select(f=>f.Name).ToArray();}
    object VerifiedBaselineCandidate(Run run){
        try{ValidateUserStoredRun(run);return new{status="eligible_saved_input_verified",run_id=run.Id,model_id=run.Assembly,study=run.Study,duration_s=run.Duration,output_fps=run.Fps,required_action="explicit_preview_mate_with_this_baseline_run_id",automatic_rebinding=false,scope="new_verified_run_for_current_saved_input_not_equivalence_of_old_file_bytes"};}
        catch(CadFault failure){return new{status="not_eligible",run_id=run.Id,error_code=failure.Code,required_action="new_solve_or_review_input_state",automatic_rebinding=false};}
    }
    object FindVerifiedBaselineCandidate(UserModel model,Run old){
        foreach(var run in runs.Values.Where(r=>r.Generic&&r.Assembly==model.Id&&r.Id!=old.Id&&r.Study==old.Study&&r.Duration==old.Duration&&r.Fps==old.Fps).OrderByDescending(r=>File.GetLastWriteTimeUtc(Path.Combine(r.Directory,"solve.json"))).Take(8)){
            var candidate=Json.Deserialize<Dictionary<string,object>>(Json.Serialize(VerifiedBaselineCandidate(run)));if((string)candidate["status"]=="eligible_saved_input_verified")return candidate;
        }
        return new{status="unavailable",required_action="run_motion_study_then_explicit_preview_with_new_run_id",automatic_rebinding=false};
    }
    public object PreviewBasicMate(string id,string a,string b,string type,string alignment,double distance,bool lockRotation,string baselineId,double maximumTranslationMm=1,double maximumRotationDeg=1) {
        MatePosePolicy.Validate(maximumTranslationMm,maximumRotationDeg);
        BasicMateType(type);if(!new[]{"aligned","anti_aligned"}.Contains(alignment)||double.IsNaN(distance)||double.IsInfinity(distance)||distance<0||distance>10000||(type!="distance"&&distance!=0))throw new CadFault("INVALID_MATE_OPTIONS","方向须明确指定；距离为0–10000mm且仅用于距离配合。");
        if(matePlans.Count>=128)throw new CadFault("MATE_PLAN_BUDGET_EXCEEDED","本会话方案数超过128，请完成已有方案或重新连接。");
        var m=GetUserModel(id);using(var s=new Scope(this,m.Path,null)) {
            InspectUserCore(m,s.Doc);RequireMateInitialTime(s.Doc,m);RequireMatesHealthy(s.Doc);var fa=MateReference(m,s.Doc,a);var fb=MateReference(m,s.Doc,b);CheckMatePair(fa,fb,type,lockRotation);var existing=ExistingMatePreflight(s.Doc,fa,fb,type,alignment,distance,lockRotation);
            if(!string.IsNullOrEmpty(baselineId)){Run r;if(!runs.TryGetValue(baselineId,out r)||!r.Generic||r.Assembly!=id)throw new CadFault("MATE_BASELINE_INVALID","基线须为本会话、本模型的已验证运行。");try{ValidateUserStoredRun(r);}catch(CadFault failure){if(failure.Code!="MODEL_REVISION_CHANGED")throw;var diagnostics=Json.Deserialize<Dictionary<string,object>>(Json.Serialize(failure.Diagnostics));diagnostics["baseline_candidate"]=FindVerifiedBaselineCandidate(m,r);diagnostics["required_action"]="explicit_new_preview_with_current_verified_run_or_new_solve";diagnostics["original_baseline_rebound"]=false;throw new CadFault(failure.Code,"旧基线输入与当前副本不一致；请核对返回的新验证运行候选，再显式生成新配合方案。未改写旧基线或推断机械等价。",diagnostics);}}
            var p=new MatePlan{MaximumTranslationMm=maximumTranslationMm,MaximumRotationDeg=maximumRotationDeg,ExistingPreflight=existing,Id=Guid.NewGuid().ToString("N"),ModelId=id,EntityA=a,EntityB=b,Type=type,Alignment=alignment,DistanceMm=distance,LockRotation=lockRotation,Revision=m.Revision,Signature=MateSignature(m,s.Doc),BaselineRunId=baselineId};matePlans.Add(p.Id,p);
            return new{plan_id=p.Id,model_id=id,model_revision=m.Revision,reference_a=MateReferenceGeometry(s.Doc,fa),reference_b=MateReferenceGeometry(s.Doc,fb),mate_type=type,alignment=alignment,distance_mm=distance,lock_rotation=lockRotation,baseline_run_id=baselineId,pose_change_policy=new{maximum_translation_mm=maximumTranslationMm,maximum_rotation_deg=maximumRotationDeg,exceeded_action="rollback",budget_bound_to_plan=true,change_budget_requires_new_preview=true,predicted_pose_change_status="not_computed_descriptive_preview",intended_assembly_repositioning_requires_explicit_budget=true,claim="native_mate_success_does_not_prove_intended_assembly_pose"},existing_mate_preflight=existing,preview_kind="descriptive_only_no_geometry_change",motion_preservation_status="not_checked",requires_explicit_confirmation=true,warnings=lockRotation?new[]{"RELATIVE_ROTATION_WILL_BE_LOCKED","MOTION_NOT_YET_VERIFIED"}:new[]{"MOTION_NOT_YET_VERIFIED"},expires="on_state_change_or_executor_restart",expiry_causes=new[]{"file_bytes_or_loaded_document_update_stamp_changed","pose_or_study_settings_changed","checkpoint_save_may_change_bytes","restore_or_reset","executor_restart"},checkpoint_before_preview_recommended=true};
        }
    }
    object RequireMatePoseBudget(MatePlan plan,Dictionary<string,double[]> before,Dictionary<string,double[]> after,string stage) {
        var result=MatePosePolicy.Evaluate(before,after,plan.MaximumTranslationMm,plan.MaximumRotationDeg);result["stage"]=stage;
        if(!(bool)result["accepted"])throw new CadFault("MATE_POSE_CHANGE_EXCEEDS_CONFIRMED_BUDGET","配合导致组件位姿超出确认方案预算；拒绝提交并恢复检查点。若移动是设计意图，核对方向和参考后以明确预算重新预览，不重放旧方案。",result);
        return result;
    }
    MatePlan GetMatePlan(string id){MatePlan p;if(!matePlans.TryGetValue(id??"",out p))throw new CadFault("MATE_PLAN_NOT_FOUND","方案不存在或执行器已重启，请重新预览。");return p;}
    public object ApplyBasicMate(string planId,bool confirmed,bool testFault=false) {using(var saveObservationScope=BeginSaveObservationOperation("apply_mate")){var admissionTimer=System.Diagnostics.Stopwatch.StartNew();var admission=new OperationTiming("apply_mate_admission_sequential_phases_before_plan_consumption");admission.Start("confirmation_and_fault_policy");
        if(!confirmed)throw new CadFault("MATE_CONFIRMATION_REQUIRED","请在用户明确确认参考、配合类型及参数后执行。");if(testFault&&System.Environment.GetEnvironmentVariable("SW_MCP_FAULT_TESTS")!="1")throw new Exception("FAULT_TESTS_DISABLED");
        admission.Start("plan_lookup");var p=GetMatePlan(planId);if(p.Consumed)throw new CadFault("MATE_PLAN_CONSUMED","方案已经进入写入流程，不自动重复创建；请查询原任务/请求的最终结果。",new{plan_id=p.Id,model_id=p.ModelId,checkpoint_id=p.CheckpointId,applied_revision=p.AppliedRevision,applied_in_this_session=p.AppliedRevision>0,required_tools=new[]{"get_job","get_recovery_state"},retry_write_allowed=false});admission.Start("model_manifest");var m=GetUserModel(p.ModelId);
        object signatureTiming=null;admission.Start("open_scope");using(var s=new Scope(this,m.Path,null)){admission.Start("inspect_model");InspectUserCore(m,s.Doc);admission.Start("plan_signature");string observedSignature=m.Revision==p.Revision?MateSignature(m,s.Doc,out signatureTiming):null;if(m.Revision!=p.Revision||observedSignature!=p.Signature)throw new CadFault("MATE_PLAN_STALE","模型、姿态、文件或更新标记已改变，请重新预览。",new{model_id=m.Id,plan_id=p.Id,required_tool="preview_mate",checkpoint_save_may_invalidate_plan=true,recommended_order=new[]{"reset_study_time_if_needed","create_model_checkpoint_if_needed","list_mate_references","preview_mate","apply_mate"},automatic_revalidation=false});admission.Start("require_initial_time");RequireMateInitialTime(s.Doc,m);admission.Start("resolve_and_validate_references");CheckMatePair(MateReference(m,s.Doc,p.EntityA),MateReference(m,s.Doc,p.EntityB),p.Type,p.LockRotation);admission.Start("scope_disposal");}admission.Finish();
        p.Consumed=true;admissionTimer.Stop();var execution=new MateExecutionEvidence{AdmissionElapsedMs=admissionTimer.ElapsedMilliseconds,AdmissionTiming=admission.Export(),PlanSignatureTiming=signatureTiming};object[] healthBefore=null,healthAfter=null;object checkpointProbe=null;bool checkpointComplete=false,mutationStarted=false;
        try {
            execution.Stage="checkpoint_snapshot";LastOperationRestoration="pending";var cp=Json.Deserialize<Dictionary<string,object>>(Json.Serialize(CreateUserCheckpoint(m.Id)));p.CheckpointId=(string)cp["checkpoint_id"];checkpointComplete=true;
            execution.Stage="checkpoint_probe";checkpointProbe=CheckpointProbeWithTiming(m,p.Id,p.CheckpointId);execution.Stage="post_probe_scope_and_reference_validation";
            using(var s=new Scope(this,m.Path,null)) {
                RequireMateInitialTime(s.Doc,m);var a=MateReference(m,s.Doc,p.EntityA);var b=MateReference(m,s.Doc,p.EntityB);CheckMatePair(a,b,p.Type,p.LockRotation);p.ExistingPreflight=ExistingMatePreflight(s.Doc,a,b,p.Type,p.Alignment,p.DistanceMm,p.LockRotation);healthBefore=NativeMateHealth(s.Doc);var beforeHealthRebuild=Transforms(s.Doc);execution.Stage="pre_mate_health_rebuild";
                mutationStarted=true;LastOperationRestoration="pending";bool initialRebuild=s.Doc.EditRebuild3();var rebuiltHealth=NativeMateHealth(s.Doc);
                if(!initialRebuild||rebuiltHealth.Any(v=>Convert.ToInt32(Json.Deserialize<Dictionary<string,object>>(Json.Serialize(v))["error"])!=0))throw new CadFault("MATE_PREEXISTING_ERROR","添加前的重建健康检查未通过；尚未调用AddMate，将恢复检查点。",new{rebuild_return=initialRebuild,health=MateHealthEvidence.Difference(healthBefore,rebuiltHealth,BasicMateFeatures(s.Doc).Select(f=>f.GetID()).ToArray())});
                var afterHealthRebuild=Transforms(s.Doc);if(beforeHealthRebuild.Count!=afterHealthRebuild.Count||beforeHealthRebuild.Any(v=>!afterHealthRebuild.ContainsKey(v.Key)||!PoseValidation.Matches(v.Value,afterHealthRebuild[v.Key])))throw new CadFault("MATE_HEALTH_REBUILD_CHANGED_POSE","添加前的健康重建改变了姿态；尚未添加配合，恢复后请重新预览。",PoseChange(beforeHealthRebuild,afterHealthRebuild));healthBefore=rebuiltHealth;
                execution.Stage="mate_selection";WriteStage("mate_create",m.Id,p.Id,p.CheckpointId);var beforeFeatures=BasicMateFeatures(s.Doc).Select(f=>f.GetID()).ToArray();int before=beforeFeatures.Length;var poses=Transforms(s.Doc);s.EnsureActive();s.Doc.ClearSelection2(true);
                try{var select=((ISelectionMgr)s.Doc.SelectionManager).CreateSelectData();select.Mark=1;if(!((IEntity)a).Select4(false,select)||!((IEntity)b).Select4(true,select))throw new CadFault("MATE_SELECTION_FAILED","SolidWorks拒绝选择配合参考。");
                    execution.Stage="native_add_mate";int error;var mate=((IAssemblyDoc)s.Doc).AddMate5(BasicMateType(p.Type),p.Alignment=="aligned"?0:1,false,p.DistanceMm/1000,p.DistanceMm/1000,p.DistanceMm/1000,1,1,0,0,0,false,p.LockRotation,0,out error);
                    execution.NativeError=error;execution.NativeObjectReturned=mate!=null;
                    if(mate==null||error!=(int)swAddMateError_e.swAddMateError_NoError)throw new CadFault(error==5?"MATE_OVERDEFINED":"MATE_CREATE_FAILED",MateExecutionEvidence.ErrorMessage(error)+(mate==null&&error==1?"但没有返回可核验对象。":"")+" 将恢复检查点。",execution.Export());
                }finally{s.Doc.ClearSelection2(true);}
                if(testFault)throw new CadFault("CONTROLLED_MATE_FAULT","测试：创建后触发恢复。");
                execution.Stage="mate_rebuild";WriteStage("mate_rebuild",m.Id,p.Id,p.CheckpointId);execution.RebuildAccepted=s.Doc.EditRebuild3();if(execution.RebuildAccepted!=true)throw new CadFault("MATE_REBUILD_FAILED","添加配合后的重建失败。");healthAfter=NativeMateHealth(s.Doc);RequireMateHealthAfterRebuild(healthBefore,healthAfter,beforeFeatures);int after=healthAfter.Length;if(after!=before+1)throw new CadFault("MATE_COUNT_UNVERIFIED","未确认恰好新增一项配合。");
                execution.Stage="native_parameter_verification";var added=BasicMateFeatures(s.Doc).Where(f=>!beforeFeatures.Contains(f.GetID())).ToArray();execution.NativeFeatureObserved=added.Length==1;if(added.Length!=1)throw new CadFault("MATE_PARAMETERS_UNVERIFIED","未确认新配合的原生特征。");var actual=(IMate2)added[0].GetSpecificFeature2();var concentric=p.Type=="concentric"?added[0].GetDefinition() as IConcentricMateFeatureData:null;
                double? actualDistance=null;if(p.Type=="distance"){var display=actual.DisplayDimension2[0] as IDisplayDimension;if(display==null)throw new CadFault("MATE_PARAMETERS_UNVERIFIED","距离配合尺寸不可读取。");actualDistance=((IDimension)display.GetDimension2(0)).SystemValue*1000;}
                if(actual.Type!=BasicMateType(p.Type)||(p.Type!="perpendicular"&&actual.Alignment!=(p.Alignment=="aligned"?0:1))||(p.Type=="concentric"&&(concentric==null||concentric.LockRotation!=p.LockRotation))||(actualDistance.HasValue&&Math.Abs(Math.Abs(actualDistance.Value)-p.DistanceMm)>1e-5))throw new CadFault("MATE_PARAMETERS_UNVERIFIED","原生配合参数与确认方案不一致。",new{native_type=actual.Type,native_alignment=actual.Alignment,native_lock_rotation=concentric==null?(bool?)null:concentric.LockRotation,native_distance_mm=actualDistance});
                var selectedReferences=new[]{a,b}.Select(v=>Convert.ToBase64String((byte[])s.Doc.Extension.GetPersistReference3(v))).OrderBy(v=>v).ToArray();var actualReferences=Enumerable.Range(0,actual.GetMateEntityCount()).Select(i=>Convert.ToBase64String((byte[])s.Doc.Extension.GetPersistReference3(actual.MateEntity(i).Reference))).OrderBy(v=>v).ToArray();if(!selectedReferences.SequenceEqual(actualReferences))throw new CadFault("MATE_REFERENCE_VERIFICATION_FAILED","新配合原生参考与确认方案不一致，恢复检查点。");
                execution.ParametersVerified=true;RequireMatePoseBudget(p,poses,Transforms(s.Doc),"after_native_rebuild");var nativeParameters=new{feature=added[0].Name,type=actual.Type,alignment=actual.Alignment,lock_rotation=concentric==null?(bool?)null:concentric.LockRotation,distance_mm=actualDistance,verified=true};
                execution.Stage="mate_save";WriteStage("mate_save",m.Id,p.Id,p.CheckpointId);SaveOwnedDocuments(m);Save(s.Doc,m.Path);ObserveOwnedSave(m,"after_mate_save");var poseAudit=RequireMatePoseBudget(p,poses,Transforms(s.Doc),"after_save_before_commit");m.Revision++;SaveUserModel(m);VerifyUserSources(m);p.AppliedRevision=m.Revision;execution.SaveCompleted=true;execution.WriteCommitted=true;execution.Stage="completed";LastOperationRestoration="restored";
                return new{plan_id=p.Id,model_id=m.Id,model_revision=m.Revision,checkpoint_id=p.CheckpointId,mate_type=p.Type,alignment=p.Alignment,distance_mm=p.DistanceMm,lock_rotation=p.LockRotation,native_parameters=nativeParameters,mate_count_before=before,mate_count_after=after,pose_change_audit=poseAudit,position_change=PoseDifference(poses,Transforms(s.Doc)),baseline_run_id=p.BaselineRunId,motion_preservation_status="not_checked",results_invalidated=true,source_files_unchanged=true,restoration_status="restored",claim="mate_created_and_rebuilt_only",checkpoint_probe=checkpointProbe,execution=execution.Export(),existing_mate_preflight=p.ExistingPreflight,mate_health_before=healthBefore==null?null:MateHealthSummary(healthBefore,"before_add_mate"),mate_health_after=healthAfter==null?null:MateHealthSummary(healthAfter,"after_add_mate_rebuild"),save_observation=SaveObservation(m)};
            }
        }catch(Exception failure){
            execution.FailureStage=execution.Stage;if(checkpointProbe==null&&failure is CadFault&&execution.Stage=="checkpoint_probe")checkpointProbe=((CadFault)failure).Diagnostics;
            if(!mutationStarted){bool safe=checkpointComplete&&LastOperationRestoration=="restored"&&LastContextRestoration!="unknown";LastOperationRestoration=safe?"restored":"unknown";throw new CadFault(safe?HistoryErrorCode(failure):"MATE_PREPARATION_RECOVERY_REQUIRED",safe?"配合准备或检查点探测未通过；未调用AddMate，原副本已核验，请先按诊断处理原因，再重新预览。":"配合准备失败且原副本或检查点未完整核验；未调用AddMate，保留现场并按检查点恢复。",new{model_id=m.Id,plan_id=p.Id,checkpoint_id=p.CheckpointId,checkpoint_created=checkpointComplete,checkpoint_repair_guidance=HistoryErrorCode(failure)=="MATE_CHECKPOINT_UNRESTORABLE"?(object)new{next_action="restore_known_good_checkpoint_or_designer_prepare_reopenable_initial_pose",required_tools=new[]{"inspect_model","restore_model_checkpoint","list_motion_studies"},blocked_checkpoint_id=p.CheckpointId,earlier_checkpoint_verified_for_current_write=false,new_preview_alone_repairs_checkpoint=false,same_checkpoint_retry_recommended=false,time_zero_is_not_pose_restore_proof=true,automatic_pose_forcing=false}:null,stage=execution.Stage,original_error=HistoryErrorCode(failure),original_failure=FailureEvidence(failure),checkpoint_probe=checkpointProbe,mate_created=false,write_committed=false,rollback_verified=safe,restoration_status=LastOperationRestoration,plan_consumed=true,retry_requires_new_preview=safe,automatic_retry=false,required_tool=safe?(HistoryErrorCode(failure)=="MATE_CHECKPOINT_UNRESTORABLE"?"inspect_model":"preview_mate"):"restore_model_checkpoint",execution=execution.Export()});}
            try{execution.Stage="rollback";WriteStage("mate_rollback",m.Id,p.Id,p.CheckpointId);RestoreUserCheckpoint(m.Id,p.CheckpointId);LastOperationRestoration="restored";}catch(Exception rollback){LastOperationRestoration="unknown";throw new CadFault("MATE_ROLLBACK_FAILED","配合操作失败且恢复未确认，必须恢复检查点。",new{checkpoint_id=p.CheckpointId,model_id=m.Id,plan_id=p.Id,original_error=failure.Message,rollback_error=rollback.Message,checkpoint_probe=checkpointProbe,execution=execution.Export(),existing_mate_preflight=p.ExistingPreflight,mate_health_before=healthBefore==null?null:MateHealthSummary(healthBefore,"before_add_mate"),mate_health_after=healthAfter==null?null:MateHealthSummary(healthAfter,"after_add_mate_rebuild"),save_observation=SaveObservation(m),rollback_verified=false,original_failure=FailureEvidence(failure),rollback_failure=FailureEvidence(rollback),retry_write_allowed=false,required_tool="restore_model_checkpoint"});}throw new CadFault("MATE_APPLY_ROLLED_BACK",HistoryErrorCode(failure)=="MATE_POSE_CHANGE_EXCEEDS_CONFIRMED_BUDGET"?"配合移动超过已确认预算，已恢复检查点；这不等于原生配合失败。若移动符合设计意图，请选择明确预算并重新预览确认。":"配合操作失败，已恢复检查点。",new{checkpoint_id=p.CheckpointId,retry_guidance=MatePosePolicy.RepreviewGuidance(HistoryErrorCode(failure),failure is CadFault?((CadFault)failure).Diagnostics:null),original_error=HistoryErrorCode(failure),checkpoint_probe=checkpointProbe,native_diagnostics=failure is CadFault?((CadFault)failure).Diagnostics:failure is MotionSampleException?((MotionSampleException)failure).Diagnostics:null,execution=execution.Export(),existing_mate_preflight=p.ExistingPreflight,mate_health_before=healthBefore==null?null:MateHealthSummary(healthBefore,"before_add_mate"),mate_health_after=healthAfter==null?null:MateHealthSummary(healthAfter,"after_add_mate_rebuild"),save_observation=SaveObservation(m),write_committed=false,rollback_verified=true,original_failure=FailureEvidence(failure)});}
    }}
    // A persisted motor face can belong to a nested occurrence. Mate creation
    // still uses MateReference, which intentionally requires a top-level owner.
    IFace2 RegisteredMotorFace(UserModel m,IModelDoc2 doc,IComponent2 moving,string entityId) {
        string reference;
        if(!m.Entities.TryGetValue(entityId,out reference))throw MissingEntity(m,entityId,false);
        int error;
        var face=doc.Extension.GetObjectByPersistReference3(Convert.FromBase64String(reference),out error) as IFace2;
        if(face==null||error!=0)throw new CadFault("DRIVE_ENTITY_STALE","无法重新解析已登记的马达面。");
        var owner=((IEntity)face).GetComponent() as IComponent2;
        if(owner==null||owner.Name2!=moving.Name2||owner.IsSuppressed()||owner.IsSpeedPak||owner.IsVirtual||
           !(owner.GetModelDoc2() is IPartDoc)||!m.Files.Contains(owner.GetPathName(),StringComparer.OrdinalIgnoreCase))
            throw new CadFault("MOTION_REFERENCE_COMPONENT_MISMATCH","驱动面须精确属于已登记副本中的指定实例。");
        return face;
    }
    public object VerifyRequestedMotion(string id,string study,string componentId,string entityId,string kind,double minimum,double duration,int fps,string runId,string planId,string referenceComponentId="",bool testRestorationFault=false,bool checkInterference=false,double interferenceThresholdMm3=0.01,bool captureKeyframes=false,bool scanEveryFrame=false) {
        if(scanEveryFrame&&(!checkInterference||kind!="linear"||duration*fps>30.00000001))throw new CadFault("MOTION_BUDGET_REJECTED","逐帧干涉仅用于最多31帧的直线试算。");
        if(testRestorationFault&&System.Environment.GetEnvironmentVariable("SW_MCP_FAULT_TESTS")!="1")throw new CadFault("FAULT_TESTS_DISABLED","故障注入仅允许显式测试环境。");
        if(!System.Text.RegularExpressions.Regex.IsMatch(runId??"","^[a-f0-9]{32}$"))throw new CadFault("INVALID_RUN_ID","运行标识格式无效。");
        if(double.IsNaN(duration)||double.IsInfinity(duration)||duration<=0||duration>5||fps<5||fps>120||Math.Abs(duration*fps-Math.Round(duration*fps))>1e-8||Math.Round(duration*fps)+1>601)throw new CadFault("MOTION_BUDGET_REJECTED","显式验证最多5秒、601帧。");RequireNativeOutputGrid(duration,fps);
        if(!new[]{"rotary","linear"}.Contains(kind)||double.IsNaN(minimum)||double.IsInfinity(minimum)||minimum<=0)throw new CadFault("INVALID_MOTION_INTENT","指定旋转/直线运动及有限正数的最低运动量。");
        var m=GetUserModel(id);MatePlan plan=null;Run baseline=null;
        if(!string.IsNullOrEmpty(planId)){plan=GetMatePlan(planId);if(plan.ModelId!=id||!plan.Consumed||plan.AppliedRevision==0)throw new CadFault("MATE_VALIDATION_PLAN_NOT_APPLIED","方案未在本模型成功提交。",new{plan_id=planId,plan_model_id=plan.ModelId,model_id=id,applied_revision=plan.AppliedRevision});if(plan.AppliedRevision!=m.Revision)throw new CadFault("MATE_VALIDATION_PLAN_MODEL_EVOLVED","配合已提交，但模型随后发生变化；请针对当前状态建立新基线。",new{plan_id=planId,applied_revision=plan.AppliedRevision,current_revision=m.Revision,required_action="new_baseline_and_preview",last_restore_checkpoint=m.LastRestoredCheckpoint});if(!string.IsNullOrEmpty(plan.BaselineRunId)){baseline=runs[plan.BaselineRunId];if(baseline.Study!=study||!baseline.ComponentNames.ContainsKey(componentId)||baseline.Duration!=duration||baseline.Fps!=fps)throw new CadFault("MATE_BASELINE_SCOPE_MISMATCH","前后比较须使用相同算例、组件、时长和帧率。");}}
        double[] axis,point;string[] directLocks;string relativeInstance=null;using(var s=new Scope(this,m.Path,null)){var c=ResolveUserComponent(m,s.Doc,componentId);if(c.IsFixed()&&!IsFlexibleChildFloating(c))throw new CadFault("MOTION_COMPONENT_FIXED","指定运动零件已固定。");
            UserDrive registered;
            // Only an exact registered motor may use the drive face resolver.
            // A mate plan always uses the original top-level-only validation.
            var driveParent=c.GetParent() as IComponent2;
            bool nestedLinear=kind=="linear"&&driveParent!=null&&!driveParent.IsRoot()&&
                ((driveParent.Solving==0&&ConnectionTopLevel(driveParent))||driveParent.Solving==1)&&
                m.Files.Contains(driveParent.GetPathName(),StringComparer.OrdinalIgnoreCase)&&
                !String.IsNullOrEmpty(referenceComponentId);
            bool scoped=plan==null&&(kind=="rotary"||nestedLinear)&&driveParent!=null&&m.Drives.TryGetValue(study,out registered)&&
                registered.Kind==kind&&registered.ComponentId==componentId&&registered.EntityId==entityId&&
                registered.ReferenceComponentId==referenceComponentId;
            var face=scoped?RegisteredMotorFace(m,s.Doc,c,entityId):MateFace(m,s.Doc,entityId);if(((IComponent2)((IEntity)face).GetComponent()).Name2!=c.Name2)throw new CadFault("MOTION_REFERENCE_COMPONENT_MISMATCH","运动参考须属于指定零件。");var geometry=MateGeometry(s.Doc,face);if((string)geometry["kind"]!=(kind=="rotary"?"cylindrical_axis":"planar_normal"))throw new CadFault("MOTION_REFERENCE_TYPE_MISMATCH","旋转选圆柱面，直线选法向与目标方向一致的平面。");var surface=(ISurface)face.GetSurface();var parameters=(double[])(kind=="rotary"?surface.CylinderParams:surface.PlaneParams);axis=RelativeMotion.Unit(kind=="rotary"?parameters.Skip(3).Take(3).ToArray():parameters.Take(3).ToArray());point=kind=="rotary"?parameters.Take(3).ToArray():parameters.Skip(3).Take(3).ToArray();directLocks=DirectRotationLocks(s.Doc,c.Name2);
            if(!string.IsNullOrEmpty(referenceComponentId)){var relative=ResolveUserComponent(m,s.Doc,referenceComponentId);if(relative.Name2==c.Name2||relative.IsSuppressed())throw new CadFault("INVALID_MOTION_REFERENCE_COMPONENT","选择另一活动零件作为运动参考。",new{reference_component_id=referenceComponentId});relativeInstance=relative.Name2;}}
        string verificationCheckpoint=plan==null?(string)Json.Deserialize<Dictionary<string,object>>(Json.Serialize(CreateUserCheckpoint(id,false,(kind=="rotary"||kind=="linear")&&!String.IsNullOrEmpty(referenceComponentId))))["checkpoint_id"]:plan.CheckpointId;
        var criteria=MeasurementCriteria(kind,minimum,referenceComponentId);criteria["axis_moving_local"]=axis;criteria["reference_point_moving_local_m"]=point;
        string reportPath=Path.Combine(Root,"runs",runId,"motion-validation.json");Dictionary<string,object> result;Exception unresolvedRestoration=null;
        try {
            var solveSummary=RunUserStudy(id,study,duration,fps,runId,testRestorationFault,false,checkInterference,interferenceThresholdMm3,captureKeyframes,scanEveryFrame) as Dictionary<string,object>;var r=runs[runId];if(!r.ComponentNames.ContainsKey(componentId))throw new Exception("RUN_COMPONENT_NOT_FOUND");
            var moving=r.Poses[r.ComponentNames[componentId]];var relative=relativeInstance==null?null:r.Poses[relativeInstance];var referenceAxis=RelativeMotion.Unit(RelativeMotion.InverseVector(relative==null?RelativeMotion.Identity():relative[0],RelativeMotion.Vector(moving[0],axis)));
            UserDrive measured=null;
            bool onGuide=kind=="linear"&&plan==null&&relative!=null&&m.Drives.TryGetValue(study,out measured)
                &&measured.Kind==kind&&measured.ComponentId==componentId&&measured.ReferenceComponentId==referenceComponentId
                &&measured.EntityId==entityId&&measured.Guide!=null;
            bool cylindrical=onGuide&&measured.Guide.AllowsSpin;
            if(onGuide){
                point=measured.Guide.Point;
                criteria["reference_point_moving_local_m"]=point;
                criteria["guide_evidence"]="unique_concentric_pair";
            }
            if(cylindrical){
                criteria["slide_rotation_tolerance_deg"]=null;
                criteria["axis_tilt_tolerance_deg"]=.1;
                criteria["guide_evidence"]="unique_unlocked_concentric_pair";
            }
            result=kind=="linear"?RelativeMotion.LinearIntent(RelativeMotion.Samples(moving,relative,point),referenceAxis,minimum,cylindrical)
                :MotionIntent.Evaluate(RelativeMotion.Samples(moving,relative,new double[3]),referenceAxis,kind,minimum);criteria["criteria_status"]="evaluated";result["before_after_comparison"]="not_requested";
            if(kind=="linear"){
                if(onGuide)measured.Guide.Describe(result);
                result["moving_global_orientation_peak_deg"]=MotionIntent.PeakOrientationDeltaDeg(moving);
                result["reference_global_orientation_peak_deg"]=relative==null?0.0:MotionIntent.PeakOrientationDeltaDeg(relative);
            }
            if(solveSummary!=null&&solveSummary.ContainsKey("trajectory_interference"))result["trajectory_interference"]=solveSummary["trajectory_interference"];
            if(solveSummary!=null&&solveSummary.ContainsKey("keyframe_screenshots"))result["keyframe_screenshots"]=solveSummary["keyframe_screenshots"];
            if(baseline!=null){var bm=baseline.Poses[baseline.ComponentNames[componentId]];var br=relativeInstance==null?null:baseline.Poses[relativeInstance];var ba=RelativeMotion.Unit(RelativeMotion.InverseVector(br==null?RelativeMotion.Identity():br[0],RelativeMotion.Vector(bm[0],axis)));var before=MotionIntent.Evaluate(RelativeMotion.Samples(bm,br,kind=="rotary"?new double[3]:point),ba,kind,minimum);double bt=Convert.ToDouble(before["travel"]),at=Convert.ToDouble(result["travel"]);bool comparable=(string)before["assertion"]=="pass";double tolerance=Math.Max(kind=="rotary"?.1:.01,bt*.05);bool retained=comparable&&Math.Abs(bt-at)<=tolerance;result["baseline"]=new{run_id=baseline.Id,travel=bt,assertion=before["assertion"],travel_difference=Math.Abs(bt-at),tolerance=tolerance};result["before_after_comparison"]=comparable?(retained?"travel_retained":"travel_changed"):"baseline_requirement_not_met";if(!retained)result["assertion"]=comparable?"fail":"inconclusive";}
            result["restoration_status"]="restored";result["native_time_axis_verified"]=true;
            if(kind=="rotary"&&directLocks.Length>0){result["assertion"]="inconclusive";result["error_code"]="DECLARED_ROTATION_LOCK_CONFLICT";result["direct_fixed_component_rotation_locks"]=directLocks;result["claim"]="requested_rotation_conflicts_with_native_lock_no_preservation_conclusion";}
        }catch(Exception failure){if(LastOperationRestoration=="unknown")unresolvedRestoration=failure;criteria["not_evaluated_reason"]=HistoryErrorCode(failure);var failDiag=failure is CadFault?((CadFault)failure).Diagnostics:failure is MotionSampleException?((MotionSampleException)failure).Diagnostics:null;result=new Dictionary<string,object>{{"assertion","inconclusive"},{"error_code",HistoryErrorCode(failure)},{"failure",failure.Message},{"failure_diagnostics",failDiag},{"restoration_status",LastOperationRestoration},{"claim","no_motion_preservation_conclusion"}};if(failDiag!=null){var failMap=Json.Deserialize<Dictionary<string,object>>(Json.Serialize(failDiag));if(failMap!=null){if(failMap.ContainsKey("stop_frame_observation"))result["stop_frame_observation"]=failMap["stop_frame_observation"];if(failMap.ContainsKey("keyframe_screenshots"))result["keyframe_screenshots"]=failMap["keyframe_screenshots"];}}}
        result["requested_criteria"]=criteria;result["minimum_travel"]=minimum;result["expected_motion"]=kind;result["reference_component_id"]=referenceComponentId;result["measurement_reference_frame"]=string.IsNullOrEmpty(referenceComponentId)?"assembly_global":"reference_component_local";result["run_id"]=runId;result["model_id"]=id;result["study"]=study;result["component_id"]=componentId;result["plan_id"]=planId;result["checkpoint_id"]=verificationCheckpoint;result["checkpoint_scope"]=plan==null?"before_standalone_verification":"before_mate_application";result["duration_s"]=duration;result["output_fps"]=fps;result["source_files_unchanged"]=UserSourcesUnchanged(m);result["report_path"]=reportPath;
        result["baseline_candidate"]=(string)result["assertion"]=="pass"&&runs.ContainsKey(runId)?VerifiedBaselineCandidate(runs[runId]):(object)new{status="not_eligible",reason="motion_requirement_or_restoration_not_passed",automatic_rebinding=false};
        if(!(bool)result["source_files_unchanged"])result["assertion"]="inconclusive";result["history_usage"]=HistoricalUsage.ForRun(runId);result["verification_status"]=result["assertion"];result["execution_status"]=unresolvedRestoration==null?"completed":"failed";Directory.CreateDirectory(Path.GetDirectoryName(reportPath));AtomicJson(reportPath,result);
        // Keep the distinct motion requirement conclusion available after an MCP restart.
        string solvePath=Path.Combine(Root,"runs",runId,"solve.json");if(File.Exists(solvePath)){var saved=Json.Deserialize<Dictionary<string,object>>(File.ReadAllText(solvePath));saved["motion_validation"]=result;AtomicJson(solvePath,saved);}
        if(unresolvedRestoration!=null)throw new CadFault("MOTION_VERIFICATION_RESTORATION_FAILED","验证结果与判据已保存，但恢复未确认；必须恢复返回的检查点。",new{run_id=runId,checkpoint_id=verificationCheckpoint,report_path=reportPath,verification_status="inconclusive",original_error=HistoryErrorCode(unresolvedRestoration),requested_criteria=criteria});return result;
    }
}

