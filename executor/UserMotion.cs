using System;
using System.IO;
using System.Linq;
using System.Collections.Generic;
using System.Globalization;
using System.Security.Cryptography;
using System.Runtime.InteropServices;
using System.Text.RegularExpressions;
using System.Windows.Forms;
using SolidWorks.Interop.sldworks;
using SolidWorks.Interop.swmotionstudy;

public partial class Cad {
    readonly DeferredNativeCommandState deferredNativeCommand=new DeferredNativeCommandState();
    void ValidateDeferredCommandDocuments(UserModel model) {
        int before=Sw.GetDocumentCount();var raw=Sw.GetDocuments() as object[];
        if((raw==null&&before!=0)||(raw!=null&&raw.Length!=before))throw new NativeCommandStateException(new InvalidOperationException("DEFERRED_COMMAND_DOCUMENT_INVENTORY_INCOMPLETE"));
        foreach(var item in raw??new object[0]) {
            var doc=item as IModelDoc2;
            if(doc==null||!model.Files.Contains(doc.GetPathName(),StringComparer.OrdinalIgnoreCase))throw new CadFault("SESSION_CONFLICT","临时批处理标志恢复前发现登记副本外的文档；未设置标志或关闭文档。");
        }
        if(Sw.GetDocumentCount()!=before)throw new NativeCommandStateException(new InvalidOperationException("DEFERRED_COMMAND_DOCUMENT_SCOPE_CHANGED"));
    }
    public class UserModel {
        public string Id,Path,Directory,Configuration;
        public bool ConstraintInventory;
        public int Revision;
        public Dictionary<string,string> SourceHashes=new Dictionary<string,string>();
        public string[] Files;
        public Dictionary<string,string> Components=new Dictionary<string,string>();
        public Dictionary<string,string> Entities=new Dictionary<string,string>();
        public Dictionary<string,int> EntityRegistrationRevisions=new Dictionary<string,int>();
        public Dictionary<string,int?> RemovedEntityRegistrations=new Dictionary<string,int?>();
        public string LastRestoredCheckpoint;
        public string Purpose,ParentModelId,ImportState;
        public bool? ImportBasicMotionReady;
        public Dictionary<string,Dictionary<string,string>> EntityQueries=new Dictionary<string,Dictionary<string,string>>();
        public Dictionary<string,UserDrive> Drives=new Dictionary<string,UserDrive>();
    }
    public class UserDrive {
        public string Study,ComponentId,EntityId,Kind,ReferenceComponentId,NativeMotorReference,NativeMotorName;
        public double Speed;
        public bool Reverse;
        public double[] Axis,AxisLocal,PointLocal;
        [System.Web.Script.Serialization.ScriptIgnore]
        public RelativeMotion.LinearGuide Guide;
        public int MeasurementVersion,NativeMotorId;
    }
    readonly Dictionary<string,UserModel> userModels=new Dictionary<string,UserModel>();
    readonly Dictionary<string,string> userRoots=new Dictionary<string,string>(StringComparer.OrdinalIgnoreCase);
    string UserFolder {get{return Path.Combine(Experiments,"user_assemblies");}}
    static bool UserId(string id){return Regex.IsMatch(id??"","^user_[a-f0-9]{32}$");}
    static string StableId(string prefix,string reference){using(var h=SHA256.Create())return prefix+BitConverter.ToString(h.ComputeHash(System.Text.Encoding.UTF8.GetBytes(reference))).Replace("-","").ToLowerInvariant().Substring(0,24);}
    void SaveUserModel(UserModel m){AtomicJson(Path.Combine(m.Directory,"model.json"),m);userModels[m.Id]=m;userRoots[m.Path]=Path.Combine(m.Directory,"files");}
    UserModel GetUserModel(string id,bool allowIncomplete=false){if(!UserId(id))throw new Exception("INVALID_MODEL_ID");UserModel m;if(userModels.TryGetValue(id,out m)){RequireCompleteImport(m,allowIncomplete);return m;}string dir=Path.Combine(UserFolder,id.Substring(5)),file=Path.Combine(dir,"model.json");OwnedPath(file,"user_assemblies");if(!File.Exists(file))throw new Exception("MODEL_NOT_REGISTERED");m=Json.Deserialize<UserModel>(File.ReadAllText(file));if(m.Id!=id||m.Directory!=dir||!m.Files.Contains(m.Path))throw new Exception("MODEL_MANIFEST_INVALID");foreach(string p in m.Files){OwnedPath(p,"user_assemblies");if(!p.StartsWith(Path.Combine(dir,"files")+Path.DirectorySeparatorChar,StringComparison.OrdinalIgnoreCase))throw new Exception("MODEL_MANIFEST_INVALID");}SaveUserModel(m);RequireCompleteImport(m,allowIncomplete);return m;}
    static void RequireCompleteImport(UserModel m,bool allowIncomplete){if(!allowIncomplete&&m.ImportState=="incomplete")throw new CadFault("MODEL_IMPORT_INCOMPLETE","该隔离副本未完成导入核验，不能进入CAD运动流程。",new{model_id=m.Id,import_state=m.ImportState});}
    public object UserEnvironment(){return new{version="0.7.2",solidworks_revision=Sw.RevisionNumber(),solidworks_process_id=Sw.GetProcessID(),user_control=Sw.UserControl,motion_profile="rigid_assemblies_with_existing_or_explicit_mates",mate_assistant="top_level_faces_and_circular_edge_concentric",managed_basic_joint_assistant="bounded_basic_joints_and_unique_rigid_subassembly_document_scope",mate_types_scope="low_level_preview_mate_not_managed_joint_planning",managed_gear_assistant="evidence_based_two_parallel_axis_external_pair",mate_types=new[]{"concentric","coincident","distance","parallel","perpendicular"},motion_validation_scope="sampled_user_declared_axis_motion",calibrated_motor_revision="34.0.0",current_motor_adapter_available=Sw.RevisionNumber()=="34.0.0",budget_matrix=MotionBudgets.Describe(),native_output_grid=NativeOutputGridPolicy.Describe(1,30),maximum_duration_s=30,maximum_frames=1801,maximum_pose_samples=100000,maximum_components=500,default_solver="Motion Analysis",source_files_written=false,curve_source="solver_component_origin_poses_and_numeric_derivatives",virtual_import_scope="explicit_saved_single_configuration_top_level_virtual_parts_externalized_in_copy",unsupported=new[]{"arbitrary_automatic_mate_inference","virtual_subassemblies","unvalidated_virtual_external_dependencies","virtual_multi_configuration_assemblies","SpeedPak","unresolved_components","unvalidated_flexible_subassemblies","force_or_contact_accuracy_certification"}};}
    public object UserListModels(){if(Directory.Exists(UserFolder))foreach(string d in System.IO.Directory.GetDirectories(UserFolder)){string id="user_"+Path.GetFileName(d);if(UserId(id)&&File.Exists(Path.Combine(d,"model.json")))GetUserModel(id,true);}return userModels.Values.Where(m=>m.Purpose!="compatibility_probe").Select(m=>new{model_id=m.Id,path=m.Path,configuration=m.Configuration,revision=m.Revision,import_status=m.ImportState??"legacy_registered",usable_for_motion=m.ImportState!="incomplete"&&m.ImportBasicMotionReady!=false,basic_motion_preflight_ready=m.ImportBasicMotionReady}).ToArray();}
    void LoadUserMotion(){string executable=Sw.GetExecutablePath();string directory=Directory.Exists(executable)?executable:Path.GetDirectoryName(executable);string addon=Path.Combine(directory,"cmotionsw.dll");if(!File.Exists(addon))throw new Exception("MOTION_ADDIN_NOT_INSTALLED");int status=Sw.LoadAddIn(addon);Log("USER_LOAD_MOTION "+status+" path="+addon);if(status!=0&&status!=2)throw new Exception("MOTION_ADDIN_LOAD_FAILED "+status);}
    string[] DiskDependencies(string path,bool recurse){var raw=Sw.GetDocumentDependencies2(path,recurse,true,false) as Array;if(raw==null)return new string[0];var v=raw.Cast<object>().Select(Convert.ToString).ToArray();if(v.Length%2!=0)throw new Exception("DEPENDENCY_LIST_INVALID");return Enumerable.Range(0,v.Length/2).Select(i=>Path.GetFullPath(v[2*i+1])).Distinct(StringComparer.OrdinalIgnoreCase).ToArray();}
    public object ImportUserAssembly(string source,string configuration,string purpose=null,string parentModelId=null,string copyId=null,bool materializeVirtual=false,bool preserveNames=false,bool constraintInventory=false){if(materializeVirtual)return ImportWithVirtualParts(source,configuration,purpose,parentModelId,copyId);using(var saveObservationScope=BeginSaveObservationOperation("import_assembly")){
        var totalTimer=System.Diagnostics.Stopwatch.StartNew();var stepTimer=System.Diagnostics.Stopwatch.StartNew();
        double loadMotionMs=0,scanDepsMs=0,copyFilesMs=0,redirectRefsMs=0,verifyIsoMs=0,copyMetaMs=0,openInspectMs=0,rebuildPrepMs=0,initialSaveMs=0,checkpointMs=0,preflightMs=0;
        Progress(activeJobId,"load_motion_addin",0,0,null);
        LoadUserMotion();loadMotionMs=stepTimer.Elapsed.TotalMilliseconds;stepTimer.Restart();
        source=Path.GetFullPath(source);if(!source.EndsWith(".SLDASM",StringComparison.OrdinalIgnoreCase)||!File.Exists(source))throw new Exception("ASSEMBLY_FILE_REQUIRED");
        Progress(activeJobId,"scan_dependencies",0,0,null);
        var inputs=new[]{source}.Concat(DiskDependencies(source,true)).Distinct(StringComparer.OrdinalIgnoreCase).ToArray();var documents=(Sw.GetDocuments() as object[]??new object[0]).Cast<IModelDoc2>().ToArray();
        var directDeps=new Dictionary<string,string[]>(StringComparer.OrdinalIgnoreCase);
        Func<string,string[]> cachedDirectDeps=doc=>{string[] deps;if(!directDeps.TryGetValue(doc,out deps)){deps=DiskDependencies(doc,false);directDeps[doc]=deps;}return deps;};
        foreach(string p in inputs){ImportReferences.RequireImportReference(p,inputs,cachedDirectDeps);var open=documents.FirstOrDefault(d=>d.GetPathName().Equals(p,StringComparison.OrdinalIgnoreCase));if(open!=null&&open.GetSaveFlag())throw new Exception("SOURCE_REFERENCE_HAS_UNSAVED_CHANGES "+p);}
        scanDepsMs=stepTimer.Elapsed.TotalMilliseconds;stepTimer.Restart();
        string uid=copyId??Guid.NewGuid().ToString("N");if(!Regex.IsMatch(uid,"^[a-f0-9]{32}$"))throw new Exception("INVALID_IMPORT_COPY_ID");string dir=Path.Combine(UserFolder,uid),files=Path.Combine(dir,"files");Directory.CreateDirectory(files);var m=new UserModel{ConstraintInventory=constraintInventory,Id="user_"+uid,Purpose=purpose,ParentModelId=parentModelId,ImportState="incomplete",Directory=dir,Configuration=null,Files=inputs.Select((p,i)=>Path.Combine(files,preserveNames?Path.GetFileName(p):i.ToString("D4")+"_"+uid.Substring(0,8)+"_"+Path.GetFileName(p))).ToArray()};m.Path=m.Files[0];if(m.Files.Distinct(StringComparer.OrdinalIgnoreCase).Count()!=m.Files.Length)throw new CadFault("MODEL_PREFLIGHT_FAILED","保名副本存在重名依赖，未覆盖或猜测引用。");foreach(string p in inputs)m.SourceHashes[p]=FileHash(p);
        Progress(activeJobId,"copy_files",0,inputs.Length,null);for(int i=0;i<inputs.Length;i++){File.Copy(inputs[i],m.Files[i],false);File.SetAttributes(m.Files[i],FileAttributes.Normal);Progress(activeJobId,"copy_files",i+1,inputs.Length,null);}
        copyFilesMs=stepTimer.Elapsed.TotalMilliseconds;stepTimer.Restart();
        // Never open the source. Resolve and rebind disk copies before SOLIDWORKS opens any imported assembly.
        var inputIndex=new Dictionary<string,int>(StringComparer.OrdinalIgnoreCase);for(int i=0;i<inputs.Length;i++)inputIndex[inputs[i]]=i;
        for(int i=0;i<inputs.Length;i++){Progress(activeJobId,"redirect_references",i,inputs.Length,null);foreach(string reference in cachedDirectDeps(inputs[i])){int j;if(!inputIndex.TryGetValue(reference,out j))throw new CadFault("COPY_REFERENCE_REDIRECT_FAILED","直接外部依赖未纳入遍历清单；未将其当作组件缺失或虚拟件，未跳过隔离检查。",new{reason="direct_dependency_outside_traversed_input_set",referencing_document=inputs[i],referenced_document=reference,source_documents_opened=false,native_replace_dispatched=false,reference_kind="native_external_dependency_not_classified_as_component"});if(!Sw.ReplaceReferencedDocument(m.Files[i],reference,m.Files[j]))throw new CadFault("COPY_REFERENCE_REDIRECT_FAILED","副本引用替换未获原生确认，未继续打开副本。",new{reason="native_replace_returned_false",referencing_document=inputs[i],referenced_document=reference,source_documents_opened=false,native_replace_dispatched=true});}}
        redirectRefsMs=stepTimer.Elapsed.TotalMilliseconds;stepTimer.Restart();
        Progress(activeJobId,"verify_isolation",0,m.Files.Length,null);
        var copiedSet=new HashSet<string>(m.Files,StringComparer.OrdinalIgnoreCase);
        // Full transitive closure on root + direct closure on every copied file proves every reachable dependency is inside copiedSet.
        foreach(string reference in DiskDependencies(m.Path,true))if(!copiedSet.Contains(reference))throw new Exception("COPY_REFERENCE_NOT_ISOLATED "+reference);
        for(int i=0;i<m.Files.Length;i++) {
            foreach(string reference in DiskDependencies(m.Files[i],false))
                if(!copiedSet.Contains(reference))throw new Exception("COPY_REFERENCE_NOT_ISOLATED "+reference);
            Progress(activeJobId,"verify_isolation",i+1,m.Files.Length,null);
        }
        VerifyUserSources(m);SaveUserModel(m);
        AtomicJson(Path.Combine(dir,"import-evidence.json"),new{source_path=source,source_hashes=m.SourceHashes,copy_paths=m.Files,copy_method="disk_copy_then_ReplaceReferencedDocument_before_open",source_documents_opened_by_importer=false});
        verifyIsoMs=stepTimer.Elapsed.TotalMilliseconds;stepTimer.Restart();
        if(preserveNames)PrepareGearCopyMetadata(m);
        copyMetaMs=stepTimer.Elapsed.TotalMilliseconds;stepTimer.Restart();
        object rebuildPreparation=null;Progress(activeJobId,"open_registered_copy",0,0,null);
        using(var scope=new Scope(this,m.Path,null)){
            if(!string.IsNullOrEmpty(configuration)&&scope.Doc.ConfigurationManager.ActiveConfiguration.Name!=configuration&&!scope.Doc.ShowConfiguration2(configuration))throw new Exception("CONFIGURATION_NOT_FOUND");
            m.Configuration=scope.Doc.ConfigurationManager.ActiveConfiguration.Name;
            Progress(activeJobId,"resolve_import_components",0,0,null);
            ((IAssemblyDoc)scope.Doc).ResolveAllLightWeightComponents(true);
            Progress(activeJobId,"inspect_import_components",0,0,null);
            using(var batch=new NativeCommandBatch(()=>Sw.CommandInProgress,v=>Sw.CommandInProgress=v)){Fingerprint(scope.Doc,scope.DocumentPath);InspectUserCore(m,scope.Doc,m.ConstraintInventory);}
            openInspectMs=stepTimer.Elapsed.TotalMilliseconds;stepTimer.Restart();
            if(preserveNames){bool rebuiltParts;rebuildPreparation=PrepareImportedRebuild(m,scope.Doc,out rebuiltParts);if(rebuiltParts)SaveOwnedDocuments(m);}
            rebuildPrepMs=stepTimer.Elapsed.TotalMilliseconds;stepTimer.Restart();
            Save(scope.Doc,m.Path);
            initialSaveMs=stepTimer.Elapsed.TotalMilliseconds;stepTimer.Restart();
        }
        object checkpoint,preflight;
        FinalizeUserImport(m,out checkpoint,out preflight,out checkpointMs,out preflightMs);
        var importTiming=new{load_motion_ms=loadMotionMs,scan_dependencies_ms=scanDepsMs,copy_files_ms=copyFilesMs,redirect_references_ms=redirectRefsMs,verify_isolation_ms=verifyIsoMs,prepare_copy_metadata_ms=copyMetaMs,open_and_inspect_ms=openInspectMs,rebuild_preparation_ms=rebuildPrepMs,initial_save_ms=initialSaveMs,create_checkpoint_ms=checkpointMs,preflight_motion_ms=preflightMs,total_ms=totalTimer.Elapsed.TotalMilliseconds};
        Log("IMPORT_TIMING "+Json.Serialize(importTiming));
        return new{model_id=m.Id,path=m.Path,configuration=m.Configuration,file_count=m.Files.Length,source_files_unchanged=true,rebuild_preparation=rebuildPreparation,checkpoint=checkpoint,preflight=preflight,import_timing=importTiming};
    }}
    void FinalizeUserImport(UserModel model,out object checkpoint,out object preflight) {
        double checkpointMs,preflightMs;
        FinalizeUserImport(model,out checkpoint,out preflight,out checkpointMs,out preflightMs);
    }
    void FinalizeUserImport(UserModel model,out object checkpoint,out object preflight,out double checkpointMs,out double preflightMs) {
        var stepTimer=System.Diagnostics.Stopwatch.StartNew();
        Progress(activeJobId,"create_checkpoint",0,0,null);
        checkpoint=CreateUserCheckpoint(model.Id,true);
        checkpointMs=stepTimer.Elapsed.TotalMilliseconds;stepTimer.Restart();
        Progress(activeJobId,"preflight_motion",0,0,null);
        preflight=PreflightUserMotion(model.Id,null,true);
        preflightMs=stepTimer.Elapsed.TotalMilliseconds;
        var readiness=Json.Deserialize<Dictionary<string,object>>(Json.Serialize(preflight));
        VerifyUserSources(model);
        model.ImportBasicMotionReady=(bool)readiness["basic_input_ready"];
        model.ImportState="complete";
        SaveUserModel(model);
        Progress(activeJobId,"import_complete",model.Files.Length,model.Files.Length,null);
    }
    void VerifyUserSources(UserModel m){foreach(var p in m.SourceHashes)if(!File.Exists(p.Key)||FileHash(p.Key)!=p.Value)throw new Exception("SOURCE_FILE_CHANGED "+p.Key);}
    static IComponent2[] UserComponents(IModelDoc2 d){return ComponentInventory(d).OrderBy(c=>c.Name2,StringComparer.Ordinal).ToArray();}
    object[] InspectUserCore(UserModel m,IModelDoc2 doc,bool inventoryOnly=false){
        var hierarchy=ConnectionHierarchyForModel(m,doc,inventoryOnly);
        var result=new List<object>();foreach(var c in UserComponents(doc)){bool suppressed=c.IsSuppressed();string path=c.GetPathName();if(c.IsVirtual)throw new CadFault("VIRTUAL_COMPONENT_UNSUPPORTED","原生确认存在虚拟组件；默认路径不支持内嵌零件，请使用显式受限副本外部化。",new{model_id=m.Id,instance=c.Name2,native_is_virtual=true,required_option="materialize_virtual_components"});if(!suppressed&&(!File.Exists(path)||!path.StartsWith(Path.Combine(m.Directory,"files")+Path.DirectorySeparatorChar,StringComparison.OrdinalIgnoreCase)))throw new Exception("COPY_REFERENCE_NOT_ISOLATED "+c.Name2);
            string reference=Convert.ToBase64String((byte[])doc.Extension.GetPersistReference3(c)),id=StableId("component_",reference);m.Components[id]=reference;bool sub=path.EndsWith(".SLDASM",StringComparison.OrdinalIgnoreCase);var transform=c.Transform2==null?null:(double[])c.GetTotalTransform(false).ArrayData;
            result.Add(WithConnectionHierarchy(new{component_id=id,instance=c.Name2,path=path,configuration=c.ReferencedConfiguration,suppressed=suppressed,loaded=c.GetModelDoc2()!=null,fixed_component=c.IsFixed(),fixed_state_source="IComponent2.IsFixed",assembly_configuration=doc.ConfigurationManager.ActiveConfiguration.Name,subassembly=sub,solving=c.Solving,speedpak=c.IsSpeedPak,transform=transform},hierarchy,id));}
        return result.ToArray();
    }
    IComponent2 ResolveUserComponent(UserModel m,IModelDoc2 doc,string id){return ResolveUserComponent(m,doc.Extension,id);}
    IComponent2 ResolveUserComponent(UserModel m,IModelDocExtension extension,string id){string reference;if(!m.Components.TryGetValue(id,out reference))throw new CadFault("COMPONENT_ID_NOT_FOUND","组件标识不存在或不属于当前登记模型；请重新查询当前模型组件。",new{model_id=m.Id,requested_component_id=id,required_tool="inspect_model",required_arguments=new{model_id=m.Id,detail_level="components"},automatic_prefix_or_name_matching=false});int e;var c=extension.GetObjectByPersistReference3(Convert.FromBase64String(reference),out e) as IComponent2;if(c==null||e!=0)throw new Exception("COMPONENT_REFERENCE_STALE");return c;}
    public object InspectUserModel(string id,string detailLevel="full") {
        if(detailLevel=="components")return InspectUserComponents(id);
        if(detailLevel=="materials")return InspectPartMaterials(id);
        if(detailLevel=="mass_properties")return InspectAssemblyMassProperties(id);
        if(detailLevel!="full")throw new Exception("INVALID_INSPECTION_DETAIL_LEVEL");
        var total=System.Diagnostics.Stopwatch.StartNew();var m=GetUserModel(id);
        using(var scope=new Scope(this,m.Path,null)) {
            double scopeMs=total.Elapsed.TotalMilliseconds;var timer=System.Diagnostics.Stopwatch.StartNew();
            var batch=new NativeCommandBatch(()=>Sw.CommandInProgress,v=>Sw.CommandInProgress=v);
            object[] components=null,mates=null,inPlace=null;object structure=null;string configuration=null;bool unchanged=false;
            double fingerprintMs=0,componentsMs=0,matesMs=0,structureMs=0,metadataMs=0;
            try {
                timer.Restart();Fingerprint(scope.Doc,scope.DocumentPath);fingerprintMs=timer.Elapsed.TotalMilliseconds;
                Log("INSPECTION_STAGE components");timer.Restart();components=InspectUserCore(m,scope.Doc,m.ConstraintInventory);componentsMs=timer.Elapsed.TotalMilliseconds;
                Log("INSPECTION_STAGE mates");timer.Restart();var extra=new List<IFeature>();mates=UserMates(scope.Doc,m,extra);inPlace=InPlaceEvidence(scope.Doc,extra);matesMs=timer.Elapsed.TotalMilliseconds;
                Log("INSPECTION_STAGE structure");timer.Restart();structure=AssemblyStructureObservation(scope.Doc);structureMs=timer.Elapsed.TotalMilliseconds;
                timer.Restart();SaveUserModel(m);configuration=scope.Doc.ConfigurationManager.ActiveConfiguration.Name;unchanged=UserSourcesUnchanged(m);metadataMs=timer.Elapsed.TotalMilliseconds;
            }finally{batch.Dispose();}
            Log("INSPECTION_DONE mates="+mates.Length+" elapsed_ms="+total.Elapsed.TotalMilliseconds.ToString("F3",CultureInfo.InvariantCulture));
            return new{model_id=id,mate_health=MateHealthSummary(mates,"current_native_observation_no_implicit_rebuild"),configuration=configuration,
                components=components,mates=mates,in_place_mates=inPlace,observed_mate_feature_count=mates.Length+inPlace.Length,structural_relations=structure,
                inspection_timing=new{scope_enter_ms=scopeMs,fingerprint_ms=fingerprintMs,components_ms=componentsMs,mates_ms=matesMs,
                    structure_ms=structureMs,metadata_ms=metadataMs,elapsed_before_scope_exit_ms=total.Elapsed.TotalMilliseconds,
                    native_batch=batch.Export(),implicit_rebuild=false,scope="native_full_inspection_before_scope_disposal_and_transport_serialization"},
                reference_guidance=new{source="supported_returned_faces_registered_after_owner_and_native_reference_validation",model_id=id,required_mate_query=new{tool="list_mate_references",model_id=id,component_id="select_component_id_from_entities",kind="select_kind_from_geometry",limit=20},required_drive_query=new{tool="list_drive_candidates",model_id=id,group_faces=false,limit=20},registration_scope="supported_returned_top_level_face_references_only",ordinary_revision_change_clears_registration=false,checkpoint_restore_may_remove_later_registrations=true,automatic_rebinding=false},units=new{reference_points="m",areas="m2",mate_distance_input="mm",linear_drive_input="mm/s",rotary_drive_input="rpm",curve_values="declared_per_quantity"},degrees_of_freedom=new{status="unknown",reason="not inferred from mate count; native solver diagnostics and drive validation required"},source_files_unchanged=unchanged};
        }
    }
    bool UserSourcesUnchanged(UserModel m){return m.SourceHashes.All(p=>File.Exists(p.Key)&&FileHash(p.Key)==p.Value);}
    static string StudyTypeName(int type){return type==1?"animation":type==2?"basic_motion":type==4?"motion_analysis":"unsupported_native_type";}
    static string HistoryErrorCode(Exception e){var fault=e as CadFault;return fault!=null?fault.Code:e is COMException?"COM_CALL_FAILED":e is IOException?"FILE_ACCESS_FAILED":e is InvalidCastException?"API_TYPE_MISMATCH":StudyHistory.ErrorCode(e.Message)??"CAD_OPERATION_FAILED";}
    public object UserStudies(string id,bool inspectNativeDrives=false) {
        var m=GetUserModel(id);var observation=new StudyHistory.Observation();
        ObserveHistory(m,observation,"before_load_motion");LoadUserMotion();ObserveHistory(m,observation,"after_load_motion");
        using(var scope=new Scope(this,m.Path,null)) {
            ObserveHistory(m,observation,"after_scope_open");Fingerprint(scope.Doc,scope.DocumentPath);ObserveHistory(m,observation,"after_fingerprint");
            var manager=(IMotionStudyManager)scope.Doc.Extension.GetMotionStudyManager();var rows=new List<Dictionary<string,object>>();
            foreach(string name in Names(manager)) {
                var study=(IMotionStudy)manager.GetMotionStudy(name);bool active=study.IsActive;string raw;
                var features=MotionFeatures(study,out raw);var settings=HistorySettings(study);UserDrive drive;m.Drives.TryGetValue(name,out drive);
                rows.Add(new Dictionary<string,object>{{"name",name},{"type",study.StudyType},{"study_type_name",StudyTypeName(study.StudyType)},{"time_s",study.GetTime()},{"duration_s",settings["duration_s"]},{"output_fps",settings["fps"]},{"active",study.IsActive},{"motion_features",features},{"feature_enumeration_status",MotionFeatureEvidence.Status(raw,active)},{"native_feature_enumeration_status",raw},{"enumeration_study_active",active},{"feature_presence",MotionFeatureEvidence.Presence(raw,features.Length)},{"empty_feature_list_means_no_drive",false},{"enumeration_activation_requirement","not_proven"},{"feature_information_source","native_api"},{"drive_inventory_complete",false},{"drive_status",drive==null?"native_drive_inventory_not_proven":"registered_constant_speed_drive"},{"drive_information_source",drive==null?"unproven_native_inventory":"project_registration"},{"registered_drive",drive},{"registered_drive_native_reference_observation",inspectNativeDrives?RegisteredDriveReferenceEvidence(scope.Doc,drive):null},{"enumeration_guidance","activation_is_not_proven_to_fix_null_inventory; explicit_inspect_native_drives_adds_separate_unassigned_observations"},{"registered_drive_native_verification","not_verified_by_feature_enumeration"},{"drive_compatibility_status","not_checked"}});
            }
            var nativeObservations=inspectNativeDrives?UnassignedMotorFeatureObservations(scope.Doc):null;ObserveHistory(m,observation,"after_optional_native_inventory");
            ObserveHistory(m,observation,"after_feature_enumeration");var hashes=HistoryCurrentHashes(m);
            foreach(var row in rows) {
                var settings=new Dictionary<string,object>{{"type",row["type"]},{"fps",row["output_fps"]},{"duration_s",row["duration_s"]}};
                var history=StudyHistory.Latest(Root,id,(string)row["name"],m.Revision,m.Configuration,hashes,observation,settings);
                foreach(string key in new[]{"last_run","run_history_status","history_warning"})row[key]=history[key];
            }
            return new{model_id=id,studies=rows.ToArray(),unassigned_native_motor_observations=nativeObservations,input_observation=observation.Export()};
        }
    }
    object[] MotionFeatures(IMotionStudy study,out string status){try{var raw=study.GetMotionFeatures();var features=raw as Array;if(features==null){status=raw==null?"native_null":"unsupported_variant";return new object[0];}status="enumerated";return features.Cast<object>().Select(v=>{var f=v as IFeature;if(f==null)throw new InvalidCastException("MOTION_FEATURE_VARIANT");var motor=f.GetDefinition() as ISimulationMotorFeatureData;return (object)new{name=f.Name,type=f.GetTypeName2(),motor_type=motor==null?(int?)null:motor.MotorType,motion_type=motor==null?(int?)null:motor.MotionType,magnitude_raw=motor==null?(double?)null:motor.Magnitude};}).ToArray();}catch(COMException){status="com_enumeration_failed";return new object[0];}catch(InvalidCastException){status="unsupported_variant";return new object[0];}}
    public object PreflightUserMotion(string id,string studyName){return PreflightUserMotion(id,studyName,false);}
    object PreflightUserMotion(string id,string studyName,bool duringImport){var m=GetUserModel(id,duringImport);var observation=new StudyHistory.Observation();ObserveHistory(m,observation,"before_load_motion");LoadUserMotion();ObserveHistory(m,observation,"after_load_motion");using(var s=new Scope(this,m.Path,null)){ObserveHistory(m,observation,"after_scope_open");return UserPreflight(m,s.Doc,studyName,true,observation);}}
    object UserPreflight(UserModel m,IModelDoc2 doc,string studyName,bool resolve,StudyHistory.Observation observation=null){
        observation=observation??new StudyHistory.Observation();ObserveHistory(m,observation,"before_preflight");
        using(var fpBatch=new NativeCommandBatch(()=>Sw.CommandInProgress,v=>Sw.CommandInProgress=v)){Fingerprint(doc,m.Path);}
        ObserveHistory(m,observation,"after_fingerprint");if(resolve)((IAssemblyDoc)doc).ResolveAllLightWeightComponents(true);ObserveHistory(m,observation,"after_resolve");
        IComponent2[] c,active;var blockers=new List<string>();var warnings=new List<string>();bool rebuild;object[] featureDiagnostics,nativeHealth;Dictionary<string,object> history=null;string[] omittedSuppressed;string activeConfig;
        using(var batch=new NativeCommandBatch(()=>Sw.CommandInProgress,v=>Sw.CommandInProgress=v)) {
            c=UserComponents(doc);
            if(c.Length>500)blockers.Add("COMPONENT_BUDGET_EXCEEDED");if(c.Length==0)blockers.Add("EMPTY_ASSEMBLY");active=c.Where(v=>!v.IsSuppressed()).ToArray();if(active.All(v=>v.IsFixed())&&!HasFlexibleLayers(doc))blockers.Add("ALL_COMPONENTS_FIXED");
            foreach(var v in active){if(v.IsSpeedPak)blockers.Add("SPEEDPAK "+v.Name2);if(v.GetModelDoc2()==null)blockers.Add("UNRESOLVED_COMPONENT "+v.Name2);if(v.GetPathName().EndsWith(".SLDASM",StringComparison.OrdinalIgnoreCase)&&v.Solving==1)blockers.Add("FLEXIBLE_SUBASSEMBLY_NOT_VALIDATED "+v.Name2);}
            rebuild=doc.EditRebuild3();ObserveHistory(m,observation,"after_rebuild");if(!rebuild)blockers.Add("REBUILD_FAILED");featureDiagnostics=NativeFeatureDiagnostics(doc);if(featureDiagnostics.Length>0)blockers.Add("FEATURE_ERROR_COUNT: "+featureDiagnostics.Length);foreach(var item in featureDiagnostics){var d=Json.Deserialize<Dictionary<string,object>>(Json.Serialize(item));if((bool)d["warning"])warnings.Add("FEATURE_WARNING "+d["name"]);}

            nativeHealth=NativeMateHealth(doc);foreach(var row in nativeHealth){var d=Json.Deserialize<Dictionary<string,object>>(Json.Serialize(row));if(Convert.ToInt32(d["error"])!=0)blockers.Add("MATE_ERROR "+d["name"]);}
            var mgr=(IMotionStudyManager)doc.Extension.GetMotionStudyManager();if(!string.IsNullOrEmpty(studyName)){var study=(IMotionStudy)mgr.GetMotionStudy(studyName);if(study==null)blockers.Add("STUDY_NOT_FOUND");else if(study.StudyType!=4)blockers.Add("MOTION_ANALYSIS_REQUIRED_EXPLICIT_CONVERSION");}
            warnings.Add("DOF_NOT_PROVEN_FROM_MATE_COUNT");warnings.Add("DRIVE_COMPATIBILITY_NOT_CHECKED");
            if(!string.IsNullOrEmpty(studyName)){var hashes=HistoryCurrentHashes(m);var selected=(IMotionStudy)mgr.GetMotionStudy(studyName);history=StudyHistory.Latest(Root,m.Id,studyName,m.Revision,m.Configuration,hashes,observation,selected==null?null:HistorySettings(selected));if(history["history_warning"]!=null)warnings.Add((string)history["history_warning"]);}
            if(c.Any(v=>v.IsSuppressed()))warnings.Add("SUPPRESSED_INSTANCES_EXCLUDED_FROM_ACTIVE_MOTION_SCOPE");InspectUserCore(m,doc,m.ConstraintInventory);
            if(m.ConstraintInventory)foreach(var sub in active) {
                if(!sub.GetPathName().EndsWith(".SLDASM",StringComparison.OrdinalIgnoreCase))continue;
                var owner=sub.GetModelDoc2() as IModelDoc2;
                if(owner!=null&&owner.ConfigurationManager.ActiveConfiguration.Name!=sub.ReferencedConfiguration)
                    blockers.Add("REFERENCED_CONFIGURATION_READ_ONLY "+sub.Name2);
            }
            omittedSuppressed=c.Where(v=>v.IsSuppressed()).Select(v=>v.Name2).ToArray();
            if(m.ConstraintInventory)foreach(var supName in omittedSuppressed)
                blockers.Add("SUPPRESSED_COMPONENT_READ_ONLY "+supName);
            activeConfig=doc.ConfigurationManager.ActiveConfiguration.Name;
        }
        SaveUserModel(m);
        return new{model_id=m.Id,basic_ready=blockers.Count==0,basic_input_ready=blockers.Count==0,ready=blockers.Count==0,ready_is_legacy_basic_input_alias=true,readiness_status=blockers.Count==0?"basic_inputs_ready_solver_not_tested":"basic_inputs_blocked",solver_compatibility_status="not_checked",mate_preparation_guidance=new{initial_time_checked=false,reason="basic_motion_preflight_does_not_run_mate_initial_time_gate",required_tool="list_motion_studies",nonzero_study_next_tool="reset_study_time",automatic_reset=false,new_preview_after_reset_required=true},mate_health=new{observation_scope="native_feature_errors_after_explicit_preflight_rebuild",mate_count=nativeHealth.Length,error_count=nativeHealth.Count(v=>Convert.ToInt32(Json.Deserialize<Dictionary<string,object>>(Json.Serialize(v))["error"])!=0),geometry_inspected=false,unavailable_reference_summary=(object)null,unavailable_reference_summary_status="not_inspected_not_zero",reference_diagnostics_query=new{tool="inspect_model",model_id=m.Id,detail_level="full"},claim="feature_health_not_geometry_or_DOF"},feature_diagnostics=featureDiagnostics,feature_error_summary=FeatureErrorGroups(featureDiagnostics),feature_error_origin="not_proven_source_or_import_requires_separate_baseline",ready_scope="basic_model_preflight_only_not_solver_compatibility",solver_compatibility_verified=false,input_observation=observation.Export(),drive_compatibility_status="not_checked",compatibility_probe=new{attempted=false,reason="not_requested_set_compatibility_probe_true"},last_run=history==null?null:history["last_run"],run_history_status=history==null?"study_not_selected":history["run_history_status"],blockers=blockers.Distinct().ToArray(),warnings=warnings.Distinct().ToArray(),components=c.Length,active_components=active.Length,omitted_suppressed_instances=omittedSuppressed,degrees_of_freedom_status="unknown",native_rebuild_succeeded=rebuild,configuration=activeConfig};
    }
    object RequireUserReady(UserModel m,IModelDoc2 doc,string study,UserDrive drive=null,double duration=0){if(drive!=null)drive.Guide=null;var p=Json.Deserialize<Dictionary<string,object>>(Json.Serialize(UserPreflight(m,doc,study,true)));if((bool)p["ready"])return null;
        var trial=FlexiblePinTrial(m,doc,drive,duration,Json.Deserialize<string[]>(Json.Serialize(p["blockers"])));
        if(trial!=null)return trial;
        throw new CadFault("MODEL_PREFLIGHT_FAILED","模型预检未通过。",new{model_id=m.Id,study=study,blockers=p["blockers"],warnings=p["warnings"],feature_diagnostics=p["feature_diagnostics"],feature_error_summary=p["feature_error_summary"],native_rebuild_succeeded=p["native_rebuild_succeeded"],feature_error_origin=p["feature_error_origin"]});}
    public object UserDriveCandidates(string id){return UserDriveCandidates(id,"","",20,null);}
    public object CreateUserStudy(string id,string studyName,string componentId,string entityId,string kind,double speed,bool reverse,string referenceComponentId="",double duration=1,int fps=30){using(var saveObservationScope=BeginSaveObservationOperation("create_motion_study")){
        var m=GetUserModel(id);if(Sw.RevisionNumber()!="34.0.0")throw new Exception("MOTOR_ADAPTER_UNCALIBRATED_VERSION");if(string.IsNullOrWhiteSpace(studyName)||studyName.Length>80||(kind!="rotary"&&kind!="linear")||double.IsNaN(speed)||double.IsInfinity(speed)||speed<=0||speed>(kind=="rotary"?6000:500))throw new CadFault("INVALID_DRIVE_OPTIONS","速度、类型或算例名不在支持范围。",new{study=studyName,motor_type=kind,speed=speed});
        if(double.IsNaN(duration)||double.IsInfinity(duration)||duration<=0||duration>30||fps<5||fps>120||Math.Abs(duration*fps-Math.Round(duration*fps))>1e-8||Math.Round(duration*fps)+1>1801)throw new CadFault("INVALID_SOLVER_SETTINGS","创建时长/fps超过预算或未对齐输出帧。",new{duration_s=duration,output_fps=fps});
        RequireNativeOutputGrid(duration,fps);
        var checkpoint=Json.Deserialize<Dictionary<string,object>>(Json.Serialize(CreateUserCheckpoint(id,false,(kind=="rotary"||kind=="linear")&&!String.IsNullOrEmpty(referenceComponentId))));string cp=(string)checkpoint["checkpoint_id"];LoadUserMotion();LastOperationRestoration="pending";
        try{using(var s=new Scope(this,m.Path,null)){var pinTrial=RequireUserReady(m,s.Doc,null,new UserDrive{ComponentId=componentId,ReferenceComponentId=referenceComponentId,Kind=kind,Speed=speed,EntityId=entityId},duration);var mgr=(IMotionStudyManager)s.Doc.Extension.GetMotionStudyManager();if(Names(mgr).Contains(studyName))throw new CadFault("STUDY_ALREADY_EXISTS","该算例已存在：请换名称新建，或在已有驱动有效时复用运行；当前不向已有算例追加马达。",new{study=studyName,available_studies=Names(mgr),next_tools=new[]{"list_motion_studies","run_motion_study"},append_motor_supported=false});foreach(string n in Names(mgr)){var old=(IMotionStudy)mgr.GetMotionStudy(n);if(old.IsActive&&Math.Abs(old.GetTime())>1e-8)throw new Exception("CREATE_STUDY_REQUIRES_INITIAL_TIME");}
            var c=ResolveUserComponent(m,s.Doc,componentId);if(c.IsFixed()&&pinTrial==null)throw new Exception("DRIVE_COMPONENT_FIXED");string reference;if(!m.Entities.TryGetValue(entityId,out reference))throw MissingEntity(m,entityId,false);int error;var face=s.Doc.Extension.GetObjectByPersistReference3(Convert.FromBase64String(reference),out error) as IFace2;if(face==null||error!=0)throw new CadFault("DRIVE_ENTITY_STALE","原生参考解析失败；请重新查询驱动几何，不能自动改绑。",new{model_id=id,entity_id=entityId,current_revision=m.Revision,native_reference_error=error,required_tool="list_drive_candidates"});var owner=((IEntity)face).GetComponent() as IComponent2;if(owner==null||owner.Name2!=c.Name2)throw new Exception("DRIVE_ENTITY_COMPONENT_MISMATCH");var surf=(ISurface)face.GetSurface();if(kind=="rotary"&&!surf.IsCylinder()||kind=="linear"&&!surf.IsPlane())throw new Exception("DRIVE_ENTITY_TYPE_MISMATCH");
            var parameters=(double[])(kind=="rotary"?surf.CylinderParams:surf.PlaneParams);var axisLocal=RelativeMotion.Unit(kind=="rotary"?parameters.Skip(3).Take(3).ToArray():parameters.Take(3).ToArray());var pointLocal=kind=="rotary"?parameters.Take(3).ToArray():parameters.Skip(3).Take(3).ToArray();
            double[] axis=RelativeMotion.Unit(ApplyPose((double[])c.GetTotalTransform(false).ArrayData,axisLocal,false));IComponent2 relative=null;
            if(!string.IsNullOrEmpty(referenceComponentId)){relative=ResolveUserComponent(m,s.Doc,referenceComponentId);if(relative.Name2==c.Name2||relative.IsSuppressed()||relative.GetModelDoc2()==null||!relative.GetPathName().EndsWith(".SLDPRT",StringComparison.OrdinalIgnoreCase))throw new CadFault("INVALID_DRIVE_REFERENCE_COMPONENT","相对组件须为另一已解析零件。",new{reference_component_id=referenceComponentId});}
            var initialMateMask=EGAllMates(s.Doc).ToDictionary(f=>f.GetID(),f=>EGSuppressed(f));var initialPoses=Transforms(s.Doc);
            var study=(IMotionStudy)mgr.CreateMotionStudy();study.Name=studyName;if(!study.Activate())throw new Exception("STUDY_ACTIVATION_FAILED");
            study.StudyType=4;if(study.StudyType!=4)throw new Exception("MOTION_LICENSE_UNAVAILABLE");var constraintState=VerifyNewStudyMateState(s.Doc,initialMateMask,initialPoses);var motor=(ISimulationMotorFeatureData)study.CreateDefinition(kind=="rotary"?78:77);motor.DirectionReference=face;motor.Location=face;motor.ReverseDirection=reverse;if(relative!=null)motor.RelativeComponent=(Component2)relative;motor.ConstantSpeedMotor(kind=="rotary"?speed*2*Math.PI/60:speed/1000);var motorFeature=study.CreateFeature(motor) as IFeature;if(motorFeature==null)throw new Exception("MOTOR_CREATE_FAILED");var readback=motorFeature.GetDefinition() as ISimulationMotorFeatureData;var nativeRelative=readback==null?null:readback.RelativeComponent as IComponent2;
            if(readback==null||readback.ReverseDirection!=reverse||(relative==null?nativeRelative!=null:nativeRelative==null||nativeRelative.Name2!=relative.Name2))throw new CadFault("MOTOR_PARAMETERS_UNVERIFIED","原生驱动方向或相对组件与请求不符。",new{reference_component_id=referenceComponentId,reverse_direction=reverse});
            var motorReferenceVerification=VerifyCreatedMotor(s.Doc,readback,reference,speed,kind);
            var createdProps=(IMotionStudyProperties)study.GetProperties(4);if(Math.Abs(study.GetDuration()-duration)>1e-8&&!study.SetDuration(duration)||createdProps.GetFrameRate()!=fps&&!createdProps.SetFrameRate(fps)||Math.Abs(study.GetDuration()-duration)>1e-8||createdProps.GetFrameRate()!=fps)throw new Exception("SOLVER_SETTINGS_UNVERIFIED");
            WriteStage("drive_save");m.Drives[studyName]=new UserDrive{Study=studyName,ComponentId=componentId,EntityId=entityId,Kind=kind,Speed=speed,Reverse=reverse,Axis=axis,AxisLocal=axisLocal,PointLocal=pointLocal,ReferenceComponentId=referenceComponentId,NativeMotorReference=Convert.ToBase64String((byte[])s.Doc.Extension.GetPersistReference3(motorFeature)),NativeMotorName=motorFeature.Name,NativeMotorId=motorFeature.GetID(),MeasurementVersion=2};Save(s.Doc,m.Path);ObserveOwnedSave(m,"after_drive_save");if(EGAllMates(s.Doc).Length!=initialMateMask.Count||EGAllMates(s.Doc).Any(f=>!initialMateMask.ContainsKey(f.GetID())||EGSuppressed(f)!=initialMateMask[f.GetID()]))throw new CadFault("STUDY_CONSTRAINT_STATE_UNVERIFIED","保存新算例后配合状态变化。");m.Revision++;SaveUserModel(m);var motorIdentity=RegisteredDriveReferenceEvidence(s.Doc,m.Drives[studyName]);var identityFields=Json.Deserialize<Dictionary<string,object>>(Json.Serialize(motorIdentity));bool persistentVerified=identityFields.ContainsKey("persistent_reference_resolved")&&Convert.ToBoolean(identityFields["persistent_reference_resolved"]);LastOperationRestoration="restored";return new{flexible_trial=pinTrial,study_constraint_initial_state=constraintState,registered_drive_native_reference_observation=motorIdentity,drive_identity_scope="current_native_reference_and_parameters_not_independent_study_membership_or_cross_session_certification",native_reference_and_magnitude_verified_scope="direction_and_location_faces_and_constant_speed_parameters_at_creation_not_motor_feature_persistent_identity",model_id=id,study=studyName,duration_s=study.GetDuration(),output_fps=createdProps.GetFrameRate(),creation_settings_scope="pre_solve_native_readback_not_post_calculate_output_grid_verification",study_type_name=StudyTypeName(study.StudyType),active=study.IsActive,motor_type=kind,speed=speed,speed_unit=kind=="rotary"?"rpm":"mm/s",reverse_direction=reverse,reference_component_id=referenceComponentId,relative_component_native_verified=true,native_motor_parameters=NativeMotorParameters(s.Doc,readback),motor_reference_verification=motorReferenceVerification,native_reference_and_magnitude_verified=true,save_observation=SaveObservation(m),axis_global=axis,checkpoint_id=cp,checkpoint_scope="before_study_creation",checkpoint_contains_created_study=false,next_probe_step=new{tool="create_model_checkpoint",then_tool="preflight_motion",required_parameter="checkpoint_id"},results_invalidated=true,invalidates_previous_baselines=true,baseline_invalidation_scope="all_existing_runs_for_this_registered_model_revision_and_file_hashes_rechecked_no_automatic_rebinding",requires_solver_drive_validation=true,drive_compatibility_status="not_checked",compatibility_probe=new{attempted=false,reason="not_requested_set_compatibility_probe_true"},warnings=persistentVerified?new[]{"DRIVE_COMPATIBILITY_NOT_CHECKED"}:new[]{"DRIVE_COMPATIBILITY_NOT_CHECKED","MOTOR_PERSISTENT_IDENTITY_UNAVAILABLE_EXACT_NATIVE_NAME_ID_FALLBACK_OBSERVED"},restoration_status="restored"};}
        }catch(COMException error){LastOperationRestoration="unknown";throw new CadFault("STUDY_CREATION_NATIVE_UNKNOWN","新算例原生调用异常，保留副本和检查点，不重复写入或自动恢复。",new{checkpoint_id=cp,native_hresult=error.HResult,automatic_retry=false});}
        catch(NativeCommandStateException){LastOperationRestoration="unknown";throw;}
        catch{try{RestoreUserCheckpoint(id,cp);}catch{LastOperationRestoration="unknown";throw new Exception("STUDY_CREATION_ROLLBACK_FAILED");}throw;}
    }}
    static double[] RotationIncrement(double[] before,double[] after){var q=new double[9];for(int i=0;i<3;i++)for(int j=0;j<3;j++)q[3*i+j]=Enumerable.Range(0,3).Sum(k=>before[3*k+i]*after[3*k+j]);double angle=Math.Acos(Math.Max(-1,Math.Min(1,(q[0]+q[4]+q[8]-1)/2)));if(angle>Math.PI-.001)throw new Exception("ROTATION_SAMPLE_AMBIGUOUS");double factor=angle<1e-7?.5:angle/(2*Math.Sin(angle));return new[]{(q[5]-q[7])*factor,(q[6]-q[2])*factor,(q[1]-q[3])*factor};}
    double[] NativeUserTimes(IMotionStudy study,IModelDoc2 doc){IComponent2 carrier;object timing;return NativeUserTimes(study,doc,out carrier,out timing);}
    double[] NativeUserTimes(IMotionStudy study,IModelDoc2 doc,out IComponent2 carrier,out object profile){
        var timing=new OperationTiming("native_time_axis_carrier_and_plot_API_not_managed_grid_comparison");timing.Start("component_inventory_and_first_face");carrier=null;
        string carrierName=null,selection="first_active_nonfixed_part_first_face";
        try {
            var model=userModels.Values.FirstOrDefault(m=>string.Equals(m.Path,doc.GetPathName(),StringComparison.OrdinalIgnoreCase));UserDrive drive;
            IEnumerable<IComponent2> candidates;
            if(model!=null&&model.Drives.TryGetValue(study.Name,out drive)) {
                selection="registered_driven_component_first_face";
                var driven=ResolveUserComponent(model,doc,drive.ComponentId);
                if(driven==null||driven.IsSuppressed()||(driven.IsFixed()&&!IsFlexibleChildFloating(driven))||!driven.GetPathName().EndsWith(".SLDPRT",StringComparison.OrdinalIgnoreCase))throw new CadFault("NATIVE_TIME_AXIS_REFERENCE_UNAVAILABLE","登记驱动件不能用于读取当前结果时间轴，未改用其他零件。",new{model_id=model.Id,study=study.Name,component_id=drive.ComponentId,automatic_fallback=false});
                candidates=new[]{driven};
            } else candidates=UserComponents(doc).Where(v=>!v.IsSuppressed()&&!v.IsFixed()&&v.GetPathName().EndsWith(".SLDPRT",StringComparison.OrdinalIgnoreCase));
            foreach(var c in candidates){var faces=Faces(c).Take(1).ToArray();if(faces.Length==0)continue;carrier=c;carrierName=c.Name2;var times=NativeUserTimes(study,faces[0],timing);timing.Finish();var completed=Json.Deserialize<Dictionary<string,object>>(Json.Serialize(timing.Export()));completed["carrier_component"]=carrierName;completed["carrier_selection"]=selection;completed["read_completed"]=true;profile=completed;return times;}
            throw new CadFault("NATIVE_TIME_AXIS_REFERENCE_UNAVAILABLE","没有可用于读取时间轴的活动组件面。",new{stage="select_result_reference"});
        } catch(Exception) {
            var failed=Json.Deserialize<Dictionary<string,object>>(Json.Serialize(timing.Export()));failed["carrier_component"]=carrierName;failed["carrier_selection"]=selection;failed["read_completed"]=false;profile=failed;
            throw;
        }
    }
    double[] NativeUserTimes(IMotionStudy study,IComponent2 c){var timing=new OperationTiming();return NativeUserTimes(study,Faces(c).First(),timing);}
    double[] NativeUserTimes(IMotionStudy study,IFace2 face,OperationTiming timing){
        timing.Start("get_results_and_create_plot_axes");var results=(ICosmosMotionStudyResults)study.GetResults(4);var plot=(IMotionPlotFeatureData)results.CreatePlotFeatureData();var x=(IMotionPlotAxisFeatureData)results.CreatePlotXAxisFeatureData();var y=(IMotionPlotAxisFeatureData)results.CreatePlotYAxisFeatureData();
        timing.Start("configure_native_plot_axes");x.Type=0;y.Type=7;y.Component=0;y.Entities=new[]{new DispatchWrapper(face)};
        timing.Start("native_plot_get_values");var output=results.GetValues(plot,x,new[]{new DispatchWrapper(y)}) as IMotionPlotFeatureOutput;if(output==null)throw new Exception("NATIVE_TIME_AXIS_UNAVAILABLE");timing.Start("native_plot_get_x_axis");return (double[])output.GetXAxis();
    }

    Dictionary<string,object> CaptureZoomedClashShot(IModelDoc2 doc,string imgPath,string[] clashInstances,int frame,double timeS,string role,double poseDelta,bool incompleteStopFrame) {
        var result=new Dictionary<string,object>{
            {"frame",frame},{"time_s",Math.Round(timeS,6)},{"role",role},
            {"incomplete_stop_frame",incompleteStopFrame},
            {"highlighted_components",clashInstances??new string[0]},
            {"file",Path.GetFileName(imgPath)},{"bmp_path",imgPath},{"width",1200},{"height",900},
            {"status","failed"},{"bmp_sha256",null},{"pose_delta",poseDelta}
        };
        if(clashInstances==null||clashInstances.Length==0){result["error"]="no_clash_components";return result;}
        var want=new HashSet<string>(clashInstances,StringComparer.Ordinal);
        var targets=UserComponents(doc).Where(c=>!c.IsSuppressed()&&want.Contains(c.Name2)).Take(6).ToArray();
        if(targets.Length==0){result["error"]="clash_components_not_resolved";return result;}
        IModelView view=doc.ActiveView as IModelView;
        object prevOrientation=null,prevTranslation=null;
        double prevScale=0;
        bool hasView=view!=null;
        try {
            if(hasView){prevOrientation=view.Orientation3;prevTranslation=view.Translation3;prevScale=view.Scale2;}
            doc.ClearSelection2(true);
            int selectedCount=0;
            foreach(var comp in targets){if(comp.Select4(true,null,false))selectedCount++;}
            result["selected_component_count"]=selectedCount;
            if(selectedCount>0)doc.ViewZoomToSelection();
            doc.GraphicsRedraw2();
            bool ok=doc.SaveBMP(imgPath,1200,900)&&File.Exists(imgPath);
            result["status"]=ok?"captured":"failed";
            result["bmp_sha256"]=ok?FileHash(imgPath).Replace("-","").ToLowerInvariant():null;
        } catch(Exception shotErr) {
            result["error"]=shotErr.Message;
        } finally {
            try {
                doc.ClearSelection2(true);
                if(hasView){view.Orientation3=(MathTransform)prevOrientation;view.Translation3=(MathVector)prevTranslation;view.Scale2=prevScale;}
                doc.GraphicsRedraw2();
            } catch{}
        }
        return result;
    }

    public object RunUserStudy(string id,string studyName,double duration,int fps,string runId,bool forceRestorationFailure=false,bool allowNativeGridSubset=false,bool checkInterference=false,double interferenceThresholdMm3=0.01,bool captureKeyframes=false,bool scanEveryFrame=false){
        var timing=new SolvePerformance();Dictionary<string,object> result=null;
        try{Progress(activeJobId,"initializing_solve",0,0,runId);result=(Dictionary<string,object>)RunUserStudyCore(id,studyName,duration,fps,runId,forceRestorationFailure,timing,allowNativeGridSubset,checkInterference,interferenceThresholdMm3,captureKeyframes,scanEveryFrame);return result;}
        finally{try{var measurement=timing.Finish(result!=null);if(Regex.IsMatch(runId??"","^[a-f0-9]{32}$")){string folder=Path.Combine(Root,"runs",runId);Directory.CreateDirectory(folder);string file=Path.Combine(folder,"solve-performance.json"),manifest=Path.Combine(folder,"solve.json");AtomicJson(file,measurement);var saved=result??(File.Exists(manifest)?Json.Deserialize<Dictionary<string,object>>(File.ReadAllText(manifest)):null);if(saved!=null){saved["solve_performance"]=measurement;saved["solve_performance_artifact"]=new{path=file,sha256=FileHash(file)};AtomicJson(manifest,saved);}}}catch(Exception observerError){if(result!=null)result["solve_performance_recording_error"]=observerError.Message;Log("SOLVE_TIMING_RECORDING_FAILED "+observerError.Message);}}
    }
    object RunUserStudyCore(string id,string studyName,double duration,int fps,string runId,bool forceRestorationFailure,SolvePerformance timing,bool allowNativeGridSubset=false,bool checkInterference=false,double interferenceThresholdMm3=0.01,bool captureKeyframes=false,bool scanEveryFrame=false){
        if(Sw.RevisionNumber()!="34.0.0")throw new Exception("MOTION_ADAPTER_UNCALIBRATED_VERSION");var m=GetUserModel(id);if(!Regex.IsMatch(runId??"","^[a-f0-9]{32}$"))throw new Exception("INVALID_RUN_ID");if(double.IsNaN(duration)||double.IsInfinity(duration)||duration<=0||duration>30||fps<5||fps>120||Math.Abs(duration*fps-Math.Round(duration*fps))>1e-8||(int)Math.Round(duration*fps)+1>1801)throw new Exception("MOTION_BUDGET_REJECTED");RequireNativeOutputGrid(duration,fps);var observation=new StudyHistory.Observation();timing.Phase("input_history_before_load");ObserveHistory(m,observation,"before_load_motion");timing.Phase("load_motion_addin");LoadUserMotion();timing.Phase("input_history_after_load");ObserveHistory(m,observation,"after_load_motion");timing.Phase("manifest_initialization");
        string artifactDir=Path.Combine(Root,"runs",runId);Directory.CreateDirectory(artifactDir);string manifest=Path.Combine(artifactDir,"solve.json");
        var summary=new Dictionary<string,object>{{"run_id",runId},{"model_id",id},{"study",studyName},{"solver","Motion Analysis"},{"solver_status","pending"},{"sampling_status","pending"},{"restoration_status","pending"},{"result_validity","inconclusive"},{"duration_s",duration},{"output_fps",fps},{"model_revision",m.Revision},{"solidworks_process_id",Sw.GetProcessID()},{"solidworks_revision",Sw.RevisionNumber()},{"degrees_of_freedom_status","unknown"},{"poses_csv",Path.Combine(artifactDir,"component-poses.csv")}};
        summary["native_grid_policy"]=allowNativeGridSubset?"exact_grid_or_exact_native_subset":"exact_grid_only";summary["output_fps_scope"]=allowNativeGridSubset?"captured_pose_sampling_native_solver_fps_reported_separately":"requested_native_grid";summary["interpolation_used"]=false;
        summary["solver_messages_status"]="unavailable_api_not_proven";summary["solver_message_claim"]="no_native_warning_list_available; time-axis diagnostics do not identify the root cause";summary["input_observation"]=observation.Export();summary["configuration"]=m.Configuration;summary["started_at"]=DateTime.UtcNow.ToString("o",CultureInfo.InvariantCulture);summary["finished_at"]=null;summary["error_code"]=null;AtomicJson(manifest,summary);try{timing.Phase("history_index_registration");StudyHistory.Register(Root,id,studyName,runId);}catch(Exception e){summary["solver_status"]="not_started";summary["sampling_status"]="not_completed";summary["restoration_status"]="not_required";summary["failure"]=e.Message;summary["error_code"]=HistoryErrorCode(e);summary["finished_at"]=DateTime.UtcNow.ToString("o",CultureInfo.InvariantCulture);AtomicJson(manifest,summary);throw;}Scope scope=null;Run run=null;object driveAudit=null;Exception primary=null,restorationFailure=null;var importedPoses=default(Dictionary<string,double[]>);
        try{timing.Phase("scope_snapshot_open_activate");scope=new Scope(this,m.Path,studyName,timing);scope.HistoryObservation=observation;importedPoses=scope.InitialPoses;timing.Phase("activated_pose_comparison");summary["input_pose_to_activated_pose_difference"]=PoseDifference(importedPoses,Transforms(scope.Doc));}catch(Exception e){summary["failure"]=e.Message;summary["error_code"]=HistoryErrorCode(e);summary["solver_status"]="not_started";summary["sampling_status"]="not_completed";summary["failure_diagnostics"]=e is CadFault?((CadFault)e).Diagnostics:null;summary["finished_at"]=DateTime.UtcNow.ToString("o",CultureInfo.InvariantCulture);summary["restoration_status"]=LastOperationRestoration;AtomicJson(manifest,summary);throw;}
        try{timing.Phase("input_snapshot_identity");ObserveHistory(m,observation,"after_scope_open");var initial=scope.InitialStudyStates.Single(v=>v.name==studyName);summary["replay_input_snapshot"]=new{path=scope.InputSnapshotPath,sha256=FileHash(scope.InputSnapshotPath),scope="frozen_pre_solve_input_not_current_model"};summary["history_input_study_settings"]=new{type=initial.type,fps=initial.fps,duration_s=initial.duration_s};summary["history_input_file_hashes"]=m.Files.ToDictionary(p=>p,p=>FileHash(p));AtomicJson(manifest,summary);timing.Phase("initial_stop_and_zero");scope.Study.Stop();if(scope.Study.IsPlaying)throw new Exception("STUDY_PLAYING_STOP_REQUIRED");scope.Study.SetTime(0);Application.DoEvents();Progress(activeJobId,"motion_preflight",0,0,runId);summary["last_solve_stage"]="motion_preflight";timing.Phase("model_preflight");UserDrive drive;m.Drives.TryGetValue(studyName,out drive);summary["flexible_trial"]=RequireUserReady(m,scope.Doc,studyName,drive,duration);
            if(scanEveryFrame&&checkInterference&&summary["flexible_trial"]==null)BindTrialCylinder(m,scope.Doc,drive);
            timing.Phase("refresh_study_after_preflight");scope.RefreshStudy();timing.Phase("pose_inventory_and_budget");int n=(int)Math.Round(duration*fps)+1;var current=Transforms(scope.Doc);if(current.Count*n>100000)throw new Exception("POSE_SAMPLE_BUDGET_EXCEEDED");if(drive!=null&&drive.Kind=="rotary"&&drive.Speed/fps>7.5)throw new Exception("OUTPUT_FPS_TOO_LOW_FOR_REQUESTED_ROTATION");
            timing.Phase("native_motor_observations");summary["requested_drive"]=drive;summary["registered_native_motor_before_calculate"]=RegisteredDriveReferenceEvidence(scope.Doc,drive);var motorObservation=Json.Deserialize<Dictionary<string,object>>(Json.Serialize(summary["registered_native_motor_before_calculate"]));summary["warnings"]=motorObservation.ContainsKey("identity_fallback_used")&&Convert.ToBoolean(motorObservation["identity_fallback_used"])?new[]{"MOTOR_PERSISTENT_IDENTITY_UNAVAILABLE_EXACT_NATIVE_NAME_ID_FALLBACK_OBSERVED"}:new string[0];summary["unassigned_motor_observations_before_calculate"]=UnassignedMotorFeatureObservations(scope.Doc);AtomicJson(manifest,summary);
            timing.Phase("configure_and_rebuild");ConfigureSolveSettings(scope.Study,id,studyName,duration,fps);if(!scope.Doc.EditRebuild3())throw new Exception("REBUILD_FAILED");scope.RefreshStudy();summary["solver_settings_after_rebuild"]=HistorySettings(scope.Study);ConfigureSolveSettings(scope.Study,id,studyName,duration,fps);summary["solver_settings_before_calculate"]=HistorySettings(scope.Study);Progress(activeJobId,"native_calculate",0,n,runId);summary["last_solve_stage"]="native_calculate";summary["solver_status"]="running";AtomicJson(manifest,summary);timing.Phase("native_calculate");if(!scope.Study.Calculate())throw new CadFault("SOLVER_FAILED","Motion Calculate返回失败，未判定结果有效。",new{model_id=id,study=studyName,stage="native_calculate",native_calculate_return=false,settings=HistorySettings(scope.Study),root_cause="not_proven"});timing.Phase("post_calculate_settings_and_results");scope.RefreshStudy();summary["solver_settings_after_calculate"]=HistorySettings(scope.Study);RequireCurrentFreshSolveResults(scope.Study,id,studyName,"after_calculate");summary["calculate_returned_success"]=true;summary["solver_status"]="completed";AtomicJson(manifest,summary);timing.Phase("verify_native_time_axis");Progress(activeJobId,"verify_native_time_axis",0,n,runId);summary["last_solve_stage"]="verify_native_time_axis";AtomicJson(manifest,summary);
            double[] times;
            try {
                times=VerifiedUserTimes(scope.Study,scope.Doc,duration,fps,artifactDir,null,allowNativeGridSubset);
            } catch(CadFault incFault) {
                if(incFault.Code=="MOTION_RESULTS_INCOMPLETE"&&incFault.Data.Contains("incomplete_native_times")) {
                    try {
                        double[] partialTimes=incFault.Data["incomplete_native_times"] as double[];
                        bool validPrefix=partialTimes!=null&&partialTimes.Length>=2&&Math.Abs(partialTimes[0])<=1e-7;
                        if(validPrefix){for(int pi=1;pi<partialTimes.Length;pi++){if(!(partialTimes[pi]>partialTimes[pi-1])){validPrefix=false;break;}}}
                        if(validPrefix) {
                            timing.Phase("incomplete_stop_frame_observation");
                            int lastIdx=partialTimes.Length-1;
                            var stopSelProfile=new Dictionary<string,object>();
                            string stopShotDir=Path.Combine(artifactDir,"keyframe-screenshots");
                            var stopShots=new List<Dictionary<string,object>>();
                            Dictionary<string,double[]> pose0=null,poseLast=null;
                            Dictionary<string,double> baseInterfStop=null;
                            object[] stopMateHealth=null;
                            Dictionary<string,object> stopInterfReport=null;
                            string[] stopClashNames=new string[0];
                            Dictionary<string,object> stopObs=null;
                            Dictionary<string,object> stopShotSummary=null;
                            try {
                                SolverTimeCapture.Select(0,partialTimes[0],Argument(partialTimes[0],duration),()=>scope.Study.SetTime(Argument(partialTimes[0],duration)),()=>scope.Study.GetTime(),()=>scope.Study.IsPlaying,()=>scope.Study.Stop(),()=>{Application.DoEvents();scope.RefreshStudy();},()=>scope.RefreshStudy(),stopSelProfile);
                                // Capture initial screenshot FIRST so visual evidence survives any secondary diagnostic failure.
                                if(captureKeyframes) {
                                    Directory.CreateDirectory(stopShotDir);
                                    string f0Name="frame-0000-initial.bmp";
                                    string f0Path=Path.Combine(stopShotDir,f0Name);
                                    try {
                                        scope.Doc.GraphicsRedraw2();
                                        bool ok0=scope.Doc.SaveBMP(f0Path,1200,900)&&File.Exists(f0Path);
                                        stopShots.Add(new Dictionary<string,object>{
                                            {"frame",0},{"time_s",FiniteRound(partialTimes[0],6)},{"role","initial"},
                                            {"incomplete_stop_frame",false},
                                            {"file",f0Name},{"bmp_path",f0Path},{"width",1200},{"height",900},
                                            {"status",ok0?"captured":"failed"},
                                            {"bmp_sha256",ok0?FileHash(f0Path).Replace("-","").ToLowerInvariant():null},
                                            {"pose_delta",0.0}
                                        });
                                    } catch(Exception shotErr0) {
                                        stopShots.Add(new Dictionary<string,object>{
                                            {"frame",0},{"time_s",FiniteRound(partialTimes[0],6)},{"role","initial"},
                                            {"incomplete_stop_frame",false},
                                            {"file",f0Name},{"bmp_path",f0Path},{"width",1200},{"height",900},
                                            {"status","failed"},{"bmp_sha256",null},{"error",shotErr0.Message},{"pose_delta",0.0}
                                        });
                                    }
                                }
                                try{pose0=Transforms(scope.Doc);}catch(Exception p0Err){if(p0Err is NativeCommandStateException)throw;Log("STOP_FRAME_POSE0_FAILED "+p0Err.Message);}
                                if(checkInterference) {
                                    try{baseInterfStop=NativePairTotals(scope.Doc,interferenceThresholdMm3,new string[0]);}
                                    catch(Exception biErr){if(biErr is NativeCommandStateException)throw;Log("STOP_FRAME_BASE_INTERF_FAILED "+biErr.Message);}
                                }
                                stopSelProfile=new Dictionary<string,object>();
                                SolverTimeCapture.Select(lastIdx,partialTimes[lastIdx],Argument(partialTimes[lastIdx],duration),()=>scope.Study.SetTime(Argument(partialTimes[lastIdx],duration)),()=>scope.Study.GetTime(),()=>scope.Study.IsPlaying,()=>scope.Study.Stop(),()=>{Application.DoEvents();scope.RefreshStudy();},()=>scope.RefreshStudy(),stopSelProfile);
                                // Capture stop-frame screenshot FIRST before mate/interference queries.
                                if(captureKeyframes) {
                                    Directory.CreateDirectory(stopShotDir);
                                    string flName=string.Format(CultureInfo.InvariantCulture,"frame-{0:D4}-incomplete_stop.bmp",lastIdx);
                                    string flPath=Path.Combine(stopShotDir,flName);
                                    try {
                                        scope.Doc.GraphicsRedraw2();
                                        bool okL=scope.Doc.SaveBMP(flPath,1200,900)&&File.Exists(flPath);
                                        stopShots.Add(new Dictionary<string,object>{
                                            {"frame",lastIdx},{"time_s",FiniteRound(partialTimes[lastIdx],6)},{"role","incomplete_stop"},
                                            {"incomplete_stop_frame",true},
                                            {"file",flName},{"bmp_path",flPath},{"width",1200},{"height",900},
                                            {"status",okL?"captured":"failed"},
                                            {"bmp_sha256",okL?FileHash(flPath).Replace("-","").ToLowerInvariant():null},
                                            {"pose_delta",0.0}
                                        });
                                    } catch(Exception shotErrL) {
                                        stopShots.Add(new Dictionary<string,object>{
                                            {"frame",lastIdx},{"time_s",FiniteRound(partialTimes[lastIdx],6)},{"role","incomplete_stop"},
                                            {"incomplete_stop_frame",true},
                                            {"file",flName},{"bmp_path",flPath},{"width",1200},{"height",900},
                                            {"status","failed"},{"bmp_sha256",null},{"error",shotErrL.Message},{"pose_delta",0.0}
                                        });
                                    }
                                }
                                try{poseLast=Transforms(scope.Doc);}catch(Exception pLErr){if(pLErr is NativeCommandStateException)throw;Log("STOP_FRAME_POSELAST_FAILED "+pLErr.Message);}
                                try{stopMateHealth=NativeMateHealth(scope.Doc);}catch(Exception mhErr){if(mhErr is NativeCommandStateException)throw;Log("STOP_FRAME_MATE_HEALTH_FAILED "+mhErr.Message);}
                                if(checkInterference) {
                                    try {
                                        var stopPairs=NativePairTotals(scope.Doc,interferenceThresholdMm3,new string[0]);
                                        object[] stopNewPairs,stopIncPairs;
                                        DiffInterferencePairs(baseInterfStop??new Dictionary<string,double>(),stopPairs,interferenceThresholdMm3,out stopNewPairs,out stopIncPairs);
                                        stopInterfReport=new Dictionary<string,object>{
                                            {"baseline_pair_count",(baseInterfStop??new Dictionary<string,double>()).Count},
                                            {"stop_frame_pair_count",stopPairs.Count},
                                            {"new_count",stopNewPairs.Length},
                                            {"increased_count",stopIncPairs.Length},
                                            {"new_interferences",stopNewPairs.Take(20).ToArray()},
                                            {"increased_interferences",stopIncPairs.Take(20).ToArray()},
                                            {"volume_threshold_mm3",interferenceThresholdMm3},
                                            {"clash_detected_at_stop",stopNewPairs.Length>0||stopIncPairs.Length>0}
                                        };
                                        if(stopNewPairs.Length>0||stopIncPairs.Length>0)
                                            stopClashNames=ExtractClashComponentNames(baseInterfStop??new Dictionary<string,double>(),stopPairs,interferenceThresholdMm3,6);
                                    } catch(Exception siErr){if(siErr is NativeCommandStateException)throw;Log("STOP_FRAME_INTERF_FAILED "+siErr.Message);}
                                }
                                if(captureKeyframes&&stopClashNames.Length>0) {
                                    try {
                                        string fzName=string.Format(CultureInfo.InvariantCulture,"frame-{0:D4}-incomplete_stop_zoom.bmp",lastIdx);
                                        string fzPath=Path.Combine(stopShotDir,fzName);
                                        stopShots.Add(CaptureZoomedClashShot(scope.Doc,fzPath,stopClashNames,lastIdx,partialTimes[lastIdx],"incomplete_stop_zoom",0.0,true));
                                    } catch(Exception zErr){if(zErr is NativeCommandStateException)throw;Log("STOP_FRAME_ZOOM_FAILED "+zErr.Message);}
                                }
                            } catch(Exception obsStepErr) {
                                if(obsStepErr is NativeCommandStateException)scope.DeferRestoration(obsStepErr);
                                Log("STOP_FRAME_CAPTURE_STEP_FAILED "+obsStepErr.Message);
                            }
                            if(captureKeyframes&&stopShots.Count>0) {
                                try {
                                    bool allStopOk=stopShots.All(x=>(string)x["status"]=="captured");
                                    bool anyStopOk=stopShots.Any(x=>(string)x["status"]=="captured");
                                    stopShotSummary=new Dictionary<string,object>{
                                        {"status",allStopOk?"captured":anyStopOk?"partial":"failed"},
                                        {"zero_extra_solve",true},
                                        {"incomplete_solve_capture",true},
                                        {"result_validity","inconclusive"},
                                        {"restoration_status","pending"},
                                        {"count",stopShots.Count},
                                        {"captured_count",stopShots.Count(x=>(string)x["status"]=="captured")},
                                        {"directory",stopShotDir},
                                        {"images",stopShots.ToArray()}
                                    };
                                    string stopShotManifest=Path.Combine(artifactDir,"keyframe-screenshots.json");
                                    AtomicJson(stopShotManifest,stopShotSummary);
                                    stopShotSummary["manifest_path"]=stopShotManifest;
                                    stopShotSummary["manifest_sha256"]=FileHash(stopShotManifest).Replace("-","").ToLowerInvariant();
                                    summary["keyframe_screenshots"]=stopShotSummary;
                                } catch(Exception mfErr){Log("STOP_FRAME_MANIFEST_FAILED "+mfErr.Message);}
                            }
                            try {
                                string stopDrivenInst=null,stopRefInst=null,stopKind=null,stopUnit=null;
                                double? stopSignedTravel=null;
                                if(drive!=null) {
                                    stopKind=drive.Kind;stopUnit=drive.Kind=="rotary"?"deg":"mm";
                                    try{var dc=ResolveUserComponent(m,scope.Doc,drive.ComponentId);if(dc!=null)stopDrivenInst=dc.Name2;}catch{}
                                    if(!string.IsNullOrEmpty(drive.ReferenceComponentId)) {
                                        try{var rc=ResolveUserComponent(m,scope.Doc,drive.ReferenceComponentId);if(rc!=null)stopRefInst=rc.Name2;}catch{}
                                    }
                                    if(!string.IsNullOrEmpty(stopDrivenInst)&&pose0!=null&&poseLast!=null&&pose0.ContainsKey(stopDrivenInst)&&poseLast.ContainsKey(stopDrivenInst)) {
                                        try {
                                            var localAx=drive.AxisLocal??RelativeMotion.InverseVector(pose0[stopDrivenInst],drive.Axis);
                                            var localPt=(drive.Guide==null?null:drive.Guide.Point)??drive.PointLocal??new double[3];
                                            double[][] movSeq=new[]{pose0[stopDrivenInst],poseLast[stopDrivenInst]};
                                            double[][] refSeq=(!string.IsNullOrEmpty(stopRefInst)&&pose0.ContainsKey(stopRefInst)&&poseLast.ContainsKey(stopRefInst))?new[]{pose0[stopRefInst],poseLast[stopRefInst]}:null;
                                            var relSamples=RelativeMotion.Samples(movSeq,refSeq,drive.Kind=="rotary"?new double[3]:localPt);
                                            var refAxis=RelativeMotion.Unit(RelativeMotion.InverseVector(refSeq==null?RelativeMotion.Identity():refSeq[0],RelativeMotion.Vector(movSeq[0],localAx)));
                                            var evalStop=MotionIntent.Evaluate(relSamples,refAxis,drive.Kind,1e-12);
                                            stopSignedTravel=Convert.ToDouble(evalStop["signed_net_travel"]);
                                        } catch{}
                                    }
                                }
                                Dictionary<string,bool> stopRoles=null;
                                try{stopRoles=UserComponents(scope.Doc).Where(c=>!c.IsSuppressed()).ToDictionary(c=>c.Name2,c=>c.IsFixed()&&!IsFlexibleChildFloating(c));}catch{}
                                stopObs=BuildStopFrameObservation(pose0,poseLast,stopRoles,stopDrivenInst,stopRefInst,stopKind,stopSignedTravel,stopUnit,lastIdx,partialTimes[lastIdx],n,stopMateHealth,stopInterfReport);
                                string stopObsPath=Path.Combine(artifactDir,"stop-frame-observation.json");
                                AtomicJson(stopObsPath,stopObs);
                                stopObs["artifact_path"]=stopObsPath;
                                stopObs["artifact_sha256"]=FileHash(stopObsPath).Replace("-","").ToLowerInvariant();
                                summary["stop_frame_observation"]=stopObs;
                            } catch(Exception obsBuildErr){Log("STOP_FRAME_OBS_BUILD_FAILED "+obsBuildErr.Message);}
                            var incDiag=new Dictionary<string,object>();
                            string incRaw=Json.Serialize(incFault.Diagnostics);
                            if(incRaw.StartsWith("{"))incDiag=Json.Deserialize<Dictionary<string,object>>(incRaw);
                            else incDiag["native_diagnostics"]=incFault.Diagnostics;
                            if(stopObs!=null)incDiag["stop_frame_observation"]=stopObs;
                            if(stopShotSummary!=null)incDiag["keyframe_screenshots"]=stopShotSummary;
                            throw new CadFault(incFault.Code,incFault.Message,incDiag);
                        }
                    } catch(CadFault rethrowFault) {
                        if(rethrowFault.Code=="MOTION_RESULTS_INCOMPLETE")throw;
                        Log("STOP_FRAME_OBSERVATION_FAILED "+rethrowFault.Message);
                    } catch(Exception obsErr) {
                        if(obsErr is NativeCommandStateException)scope.DeferRestoration(obsErr);
                        Log("STOP_FRAME_OBSERVATION_FAILED "+obsErr.Message);
                    }
                }
                throw;
            }
            timing.Phase("allocate_frame_containers");var poses=current.Keys.ToDictionary(k=>k,k=>new double[n][]);
            summary["solver_status"]="completed";summary["native_time_axis_verified"]=true;AtomicJson(manifest,summary);
            // Native time selection, activation and message pumping are not
            // pure reads. Do not hold our command flag across frame changes.
            // Each complete pose read has its own bounded native batch.
            timing.Phase("postsolve_read_batch_enter");
            timing.Phase("sampling_loop");var timeSelections=new List<object>();var frameTimings=new List<object>();var selectionProfiles=new List<Dictionary<string,object>>();var poseProfiles=new List<Dictionary<string,object>>();var exclusiveSampling=new Dictionary<string,double>();
            Action<string,double> addSampling=(key,value)=>exclusiveSampling[key]=exclusiveSampling.ContainsKey(key)?exclusiveSampling[key]+value:value;
            summary["last_solve_stage"]="capture_solver_poses";AtomicJson(manifest,summary);Progress(activeJobId,"capture_solver_poses",0,n,runId);var samplingTimer=System.Diagnostics.Stopwatch.StartNew();double batchEnterTotal=0,batchRestoreTotal=0;int capturedBatchCount=0;object frameBatchProfile=null;
            int samplingFrame=-1;string samplingStep="enter_sampling";Dictionary<string,object> activeSelectionProfile=null,activePoseProfile=null;
            try{summary["sampling_api_batch"]=new{property="ISldWorks.CommandInProgress",previous=false,scope="each_complete_pose_read_only",selection_and_message_pump_outside_batch=true,component_reads_skipped=false};
                for(int i=0;i<n;i++){
                    samplingFrame=i;samplingStep="select_native_frame";var stepClock=System.Diagnostics.Stopwatch.StartNew();var selectionProfile=new Dictionary<string,object>();activeSelectionProfile=selectionProfile;activePoseProfile=null;
                    object selection=null;double selectionMs=0,poseMs=0;var poseProfile=new Dictionary<string,object>();frameBatchProfile=null;
                    var p=NativeFrameCapture.Capture(
                        ()=>{stepClock.Restart();selection=SolverTimeCapture.Select(i,times[i],Argument(times[i],duration),()=>scope.Study.SetTime(Argument(times[i],duration)),()=>scope.Study.GetTime(),()=>scope.Study.IsPlaying,()=>scope.Study.Stop(),()=>{Application.DoEvents();scope.RefreshStudy();},()=>scope.RefreshStudy(),selectionProfile);selectionMs=stepClock.Elapsed.TotalMilliseconds;addSampling("selection_wrapper_ms",selectionMs);samplingStep="enter_pose_read_batch";},
                        ()=>{samplingStep="read_all_component_poses";activePoseProfile=poseProfile;stepClock.Restart();var values=ReadTransforms(scope.Doc,poseProfile);poseMs=stepClock.Elapsed.TotalMilliseconds;addSampling("pose_reader_wrapper_ms",poseMs);return values;},
                        ()=>Sw.CommandInProgress,value=>Sw.CommandInProgress=value,scope.DeferRestoration,
                        batch=>{capturedBatchCount++;batchEnterTotal+=batch.EnterElapsedMs;batchRestoreTotal+=batch.RestoreElapsedMs;addSampling("batch_enter_ms",batch.EnterElapsedMs);addSampling("batch_restore_ms",batch.RestoreElapsedMs);frameBatchProfile=batch.Export();},
                        elapsed=>addSampling("pre_select_flag_guard_ms",elapsed));
                    stepClock.Restart();if(!p.Keys.OrderBy(x=>x).SequenceEqual(poses.Keys.OrderBy(x=>x)))throw new Exception("COMPONENT_SCOPE_CHANGED");foreach(var v in p){if(v.Value.Any(x=>double.IsNaN(x)||double.IsInfinity(x)))throw new Exception("NONFINITE_SOLVER_POSE");poses[v.Key][i]=v.Value;}double storeMs=stepClock.Elapsed.TotalMilliseconds;addSampling("scope_validation_and_pose_store_ms",storeMs);
                    stepClock.Restart();Progress(activeJobId,"capture_solver_poses",i+1,n,runId);if(i%10==0||i==n-1)Log("CAPTURE_FRAME "+runId+" "+(i+1)+"/"+n);double progressMs=stepClock.Elapsed.TotalMilliseconds;addSampling("progress_and_logging_ms",progressMs);
                    stepClock.Restart();selectionProfiles.Add(selectionProfile);poseProfiles.Add(poseProfile);timeSelections.Add(selection);frameTimings.Add(new{frame=i,selection_ms=selectionMs,pose_read_wrapper_ms=poseMs,scope_validation_and_pose_store_ms=storeMs,progress_and_logging_ms=progressMs,selection_steps=selectionProfile,pose_read=poseProfile,pose_read_batch=frameBatchProfile});addSampling("audit_collection_ms",stepClock.Elapsed.TotalMilliseconds);
                }
            }catch(Exception failure){
                scope.DeferRestoration(failure);
                string failurePath=Path.Combine(artifactDir,"sampling-failure.json");var details=new{run_id=runId,frame=samplingFrame,stage=samplingStep,selection_profile=activeSelectionProfile,pose_profile=activePoseProfile,completed_frames=timeSelections.Count,expected_frames=n,automatic_recalculate=false,failed_native_write_replayed=false,exception=FailureEvidence(failure)};
                try{AtomicJson(failurePath,details);failure.Data["sampling_failure_file"]=failurePath;}catch(Exception audit){failure.Data["sampling_failure_audit_error"]=audit.GetType().FullName;}throw;
            }
            Progress(activeJobId,"postprocess_motion",0,0,runId);double samplingMs=samplingTimer.Elapsed.TotalMilliseconds;double samplingParentMs=timing.Phase("sampling_audit_artifacts");summary["sampling_api_batch_restored"]=true;summary["sampling_api_batch_profile"]=new{scope="per_frame_complete_pose_read",batch_count=capturedBatchCount,enter_elapsed_ms=batchEnterTotal,restore_elapsed_ms=batchRestoreTotal,selection_outside_batch=true,restored_before_next_selection=true,component_reads_skipped=false};var performance=SamplingPerformance.Summary(selectionProfiles,poseProfiles,samplingMs,n,exclusiveSampling);summary["sampling_performance"]=performance;summary["sampling_phase_envelope"]=new{phase_elapsed_ms=samplingParentMs,sampling_elapsed_ms=samplingMs,gap_ms=samplingParentMs-samplingMs,scope="parent_includes_container_setup_child_excludes_audit_artifact_writes"};string selectionPath=Path.Combine(artifactDir,"solver-time-selection.json");AtomicJson(selectionPath,new{run_id=runId,frames=timeSelections.ToArray(),frame_timings=frameTimings.ToArray(),sampling_elapsed_ms=samplingMs,performance=performance,scope="selection_all_component_reads_scope_checks_and_progress_no_per_frame_hash_or_native_file_save"});summary["time_selection_audit"]=new{path=selectionPath,sha256=FileHash(selectionPath),frames=timeSelections.Count,maximum_attempts=2,maximum_attempts_per_frame=2,maximum_attempts_scope="configured_upper_bound_not_observed_attempt_count",observed_total_attempts=selectionProfiles.Sum(p=>Convert.ToInt32(p["attempts"])),frames_with_retry=selectionProfiles.Count(p=>Convert.ToInt32(p["attempts"])>1),automatic_recalculate=false,sampling_elapsed_ms=samplingMs,mean_frame_ms=samplingMs/n,profiling="per_frame_selection_and_instrumented_native_pose_reader_in_audit_artifact"};string dir=Path.Combine(Root,"runs",runId);Directory.CreateDirectory(dir);timing.Phase("resolve_component_names");var names=new Dictionary<string,string>();var nameTimings=new List<object>();var nameTimer=System.Diagnostics.Stopwatch.StartNew();
            var nameBatch=new NativeCommandBatch(()=>Sw.CommandInProgress,value=>Sw.CommandInProgress=value);double extensionMs=0;double loopMs=0;
            try{
                var extensionClock=System.Diagnostics.Stopwatch.StartNew();var extension=scope.Doc.Extension;extensionMs=extensionClock.Elapsed.TotalMilliseconds;
                var loopClock=System.Diagnostics.Stopwatch.StartNew();
                foreach(var kv in m.Components){var perName=System.Diagnostics.Stopwatch.StartNew();double resolveMs=0,nameMs=0;string state="resolved";
                    try{var c=ResolveUserComponent(m,extension,kv.Key);resolveMs=perName.Elapsed.TotalMilliseconds;var nativeNameClock=System.Diagnostics.Stopwatch.StartNew();string instance=c.Name2;nameMs=nativeNameClock.Elapsed.TotalMilliseconds;if(poses.ContainsKey(instance))names[kv.Key]=instance;else state="not_in_sampled_pose_scope";}
                    catch(Exception e){if(!e.Message.StartsWith("COMPONENT_REFERENCE_STALE"))throw;state="persistent_reference_stale";}
                    nameTimings.Add(new{component_id=kv.Key,elapsed_ms=perName.Elapsed.TotalMilliseconds,persistent_reference_resolution_ms=resolveMs,native_name_read_ms=nameMs,status=state});}
                loopMs=loopClock.Elapsed.TotalMilliseconds;
            }catch(Exception failure){if(scope.DeferRestoration(failure))nameBatch.Abandon();throw;}finally{nameBatch.Dispose();}
            var exportClock=System.Diagnostics.Stopwatch.StartNew();object nameBatchProfile=nameBatch.Export();
            var nameProfile=new Dictionary<string,object>{{"schema_version",3},{"scope","current_document_resolution_export_and_assembly_excludes_final_timing_stamps"},{"batch_enter_ms",nameBatch.EnterElapsedMs},{"extension_acquisition_ms",extensionMs},{"component_loop_ms",loopMs},{"batch_restore_ms",nameBatch.RestoreElapsedMs},{"api_batch",nameBatchProfile},{"components",nameTimings.ToArray()},{"registered_count",m.Components.Count},{"resolved_sampled_count",names.Count},{"extension_reused_within_call",true},{"cross_request_cache",false},{"persistent_references_checked",true},{"timing_relation","children_sum_to_total_phase_gap_is_setup_and_final_timing_stamps_not_export"}};
            summary["component_name_resolution"]=nameProfile;double exportMs=exportClock.Elapsed.TotalMilliseconds;double nameTotal=nameTimer.Elapsed.TotalMilliseconds;nameProfile["export_and_assemble_ms"]=exportMs;nameProfile["total_elapsed_ms"]=nameTotal;nameProfile["other_elapsed_ms"]=Math.Max(0,nameTotal-nameBatch.EnterElapsedMs-extensionMs-loopMs-nameBatch.RestoreElapsedMs-exportMs);
            double namePhaseMs=timing.Phase("capture_fingerprint_and_hashes");nameProfile["phase_elapsed_ms"]=namePhaseMs;nameProfile["phase_gap_ms"]=namePhaseMs-nameTotal;
            run=new Run{Id=runId,Assembly=id,Generic=true,AllowNativeGridSubset=allowNativeGridSubset,ModelRoot=m.Directory,EditVersion=m.Revision,Path=m.Path,Study=studyName,Fingerprint=Fingerprint(scope.Doc,scope.DocumentPath),Duration=duration,Fps=fps,Directory=dir,Times=times,Poses=poses,ComponentNames=names,FileHashes=m.Files.ToDictionary(p=>p,p=>FileHash(p))};
            timing.Phase("write_pose_csv");using(var csv=new StreamWriter(Path.Combine(dir,"component-poses.csv"))){csv.WriteLine("frame,time_s,component_id,instance,x_m,y_m,z_m,r00,r01,r02,r10,r11,r12,r20,r21,r22");for(int i=0;i<n;i++)foreach(var c in names){var p=poses[c.Value][i];csv.WriteLine(i+","+times[i].ToString("R",CultureInfo.InvariantCulture)+",\""+c.Key+"\",\""+c.Value.Replace("\"","\"\"")+"\","+string.Join(",",p.Skip(9).Take(3).Concat(p.Take(9)).Select(v=>v.ToString("R",CultureInfo.InvariantCulture))));}}
            timing.Phase("motion_metrics");var frame0=poses.ToDictionary(p=>p.Key,p=>p.Value[0]);summary["input_pose_to_frame0_difference"]=PoseDifference(importedPoses,frame0);summary["pose_baseline"]="solver_frame0; input pose reported separately";
            double translation=poses.Max(p=>p.Value.Max(v=>Math.Sqrt(Enumerable.Range(9,3).Sum(k=>Math.Pow(v[k]-p.Value[0][k],2))))),rotation=poses.Max(p=>p.Value.Max(v=>Enumerable.Range(0,9).Max(k=>Math.Abs(v[k]-p.Value[0][k]))));
            summary["motion_detected"]=translation>1e-9||rotation>1e-9;summary["maximum_translation_from_frame0_m"]=translation;summary["maximum_component_origin_translation_from_frame0_m"]=translation;summary["translation_metric_definition"]="component_origin_displacement_includes_axis_offset_not_slider_stroke";summary["maximum_rotation_coefficient_delta_from_frame0"]=rotation;summary["sampling_status"]="completed";summary["frames"]=times.Length;summary["components"]=poses.Count;summary["component_instances"]=names;summary["drive_validation"]=driveAudit;summary["input_file_hashes"]=run.FileHashes;
            timing.Phase("component_overview_and_manifest");var overviewTiming=new OperationTiming("component_overview_full_read_compute_artifact_and_manifest_excludes_profile_stamps");overviewTiming.Start("native_component_inventory_flags_and_names");Dictionary<string,bool> roles;var overviewBatch=new NativeCommandBatch(()=>Sw.CommandInProgress,value=>Sw.CommandInProgress=value);
            try{roles=UserComponents(scope.Doc).Where(c=>!c.IsSuppressed()).ToDictionary(c=>c.Name2,c=>c.IsFixed()&&!IsFlexibleChildFloating(c));}catch(Exception failure){if(scope.DeferRestoration(failure))overviewBatch.Abandon();throw;}finally{overviewBatch.Dispose();}
            overviewTiming.Start("managed_motion_overview");string targetInstance=drive!=null&&names.ContainsKey(drive.ComponentId)?names[drive.ComponentId]:null;var overview=ComponentMotionOverview.Analyze(poses,roles,targetInstance);
            overviewTiming.Start("write_full_overview_artifact");string overviewFile=Path.Combine(dir,"component-motion-overview.json");AtomicJson(overviewFile,overview);
            overviewTiming.Start("bound_overview_projection");var allOverviewRows=(Dictionary<string,object>[])overview["components"];overview["components"]=ReplayDiagnostics.Bounded(allOverviewRows,20);overview["returned_component_count"]=((Dictionary<string,object>[])overview["components"]).Length;overview["components_truncated"]=allOverviewRows.Length>(int)overview["returned_component_count"];
            overviewTiming.Start("artifact_hashes_and_history_fields");overview["full_artifact"]=new{file=Path.GetFileName(overviewFile),sha256=FileHash(overviewFile).Replace("-","").ToLowerInvariant()};summary["component_motion_overview"]=overview;summary["history_usage"]=HistoricalUsage.ForRun(runId);summary["poses_sha256"]=FileHash((string)summary["poses_csv"]);
            overviewTiming.Start("write_manifest_and_register_run");AtomicJson(manifest,summary);runs[runId]=run;overviewTiming.Finish();var overviewProfile=new Dictionary<string,object>{{"host_timings",overviewTiming.Export()},{"api_batch_status","local_read_only_inventory_restored_before_managed_analysis"},{"api_batch",overviewBatch.Export()},{"persistent_id_resolution_performed",false},{"sampled_poses_reread",false},{"scope","same_original_component_overview_work_full_component_checks_preserved"}};summary["component_overview_performance"]=overviewProfile;
            double overviewParentMs=timing.Phase("validate_fresh_results_and_drive");overviewProfile["phase_elapsed_ms"]=overviewParentMs;RequireCurrentFreshSolveResults(scope.Study,id,studyName,"after_sampling");
            if(drive!=null){var audit=AuditUserDrive(m,scope.Doc,drive,poses,duration);driveAudit=audit;summary["drive_validation"]=audit;summary["drive_validation_status"]=audit["status"];AtomicJson(manifest,summary);if((string)audit["status"]=="inconclusive")throw new CadFault("DRIVE_MEASUREMENT_OUT_OF_SCOPE","采样数据已保存，但移动轴或相对转动超出校验范围；请明确参考组件和运动目标。",audit);if((string)audit["status"]=="fail")throw new CadFault("DRIVE_VALIDATION_FAILED","请求速度与相对运动测量不符；保留未验证数据供离线审查。",audit);}
            summary["drive_validation"]=driveAudit;summary["drive_validation_status"]=driveAudit==null?"not_checked":"pass";summary["physics_validation_status"]=driveAudit==null?"not_independently_validated":"constant_speed_magnitude_verified";summary["result_validity_scope"]="native_data_integrity_and_complete_state_restoration";
            if((checkInterference||captureKeyframes)&&n>=2) {
                timing.Phase("trajectory_interference_keyframes");
                Progress(activeJobId,"trajectory_interference_keyframes",0,3,runId);
                string shotDir=Path.Combine(dir,"keyframe-screenshots");
                var shots=new List<Dictionary<string,object>>();
                int selectedFrame=-1;double selectedDelta=0;
                Action<int> selectVerifiedFrame=fi=>{
                    var selProfile=new Dictionary<string,object>();
                    SolverTimeCapture.Select(fi,times[fi],Argument(times[fi],duration),()=>scope.Study.SetTime(Argument(times[fi],duration)),()=>scope.Study.GetTime(),()=>scope.Study.IsPlaying,()=>scope.Study.Stop(),()=>{Application.DoEvents();scope.RefreshStudy();},()=>scope.RefreshStudy(),selProfile);
                    var livePoses=Transforms(scope.Doc);
                    double kfDelta=livePoses.Max(k=>poses.ContainsKey(k.Key)?k.Value.Zip(poses[k.Key][fi],(a,b)=>Math.Abs(a-b)).Max():1.0);
                    if(kfDelta>1e-5)throw new CadFault("INTERFERENCE_FRAME_POSE_MISMATCH","关键帧干涉采样位姿与求解轨迹不一致。",new{frame=fi,max_delta=kfDelta});
                    selectedFrame=fi;selectedDelta=kfDelta;
                };
                Action<int,string> captureShot=(fi,role)=>{
                    if(!captureKeyframes)return;
                    if(selectedFrame!=fi)selectVerifiedFrame(fi);
                    Directory.CreateDirectory(shotDir);
                    string fileName=string.Format(CultureInfo.InvariantCulture,"frame-{0:D4}-{1}.bmp",fi,role);
                    string imgPath=Path.Combine(shotDir,fileName);
                    try {
                        scope.Doc.GraphicsRedraw2();
                        bool ok=scope.Doc.SaveBMP(imgPath,1200,900)&&File.Exists(imgPath);
                        shots.Add(new Dictionary<string,object>{
                            {"frame",fi},{"time_s",Math.Round(times[fi],6)},{"role",role},
                            {"file",fileName},{"bmp_path",imgPath},{"width",1200},{"height",900},
                            {"status",ok?"captured":"failed"},
                            {"bmp_sha256",ok?FileHash(imgPath).Replace("-","").ToLowerInvariant():null},
                            {"pose_delta",selectedDelta}
                        });
                    } catch(Exception shotErr) {
                        shots.Add(new Dictionary<string,object>{
                            {"frame",fi},{"time_s",Math.Round(times[fi],6)},{"role",role},
                            {"file",fileName},{"bmp_path",imgPath},{"width",1200},{"height",900},
                            {"status","failed"},{"bmp_sha256",null},{"error",shotErr.Message},{"pose_delta",selectedDelta}
                        });
                    }
                };
                if(checkInterference) {
                    var keyIndices=scanEveryFrame?Enumerable.Range(0,n).ToArray():new[]{0,(n-1)/2,n-1}.Distinct().OrderBy(x=>x).ToArray();
                    Dictionary<string,double> baseInterf=null;
                    var frameMap=new SortedDictionary<int,Dictionary<string,double>>();
                    int doneKf=0;
                    foreach(int fi in keyIndices) {
                        selectVerifiedFrame(fi);
                        var pairs=NativePairTotals(scope.Doc,interferenceThresholdMm3,new string[0]);
                        if(fi==0)baseInterf=pairs;
                        frameMap[fi]=pairs;
                        if(fi==0)captureShot(0,"initial");
                        else if(fi==n-1)captureShot(n-1,"final");
                        doneKf++;Progress(activeJobId,"trajectory_interference_keyframes",doneKf,keyIndices.Length,runId);
                    }
                    baseInterf=baseInterf??new Dictionary<string,double>();
                    int lastClean=0,firstClash=-1,bisectionSteps=0;
                    foreach(int fi in keyIndices) {
                        if(fi==0)continue;
                        if(HasNewOrIncreasedInterference(baseInterf,frameMap[fi],interferenceThresholdMm3)){firstClash=fi;break;}
                        lastClean=fi;
                    }
                    if(firstClash>0) {
                        timing.Phase("trajectory_interference_first_clash_bisection");
                        while(bisectionSteps<8) {
                            int probe=NextFirstClashBisectionFrame(lastClean,firstClash);
                            if(probe<0)break;
                            bisectionSteps++;
                            if(!frameMap.ContainsKey(probe)) {
                                selectVerifiedFrame(probe);
                                frameMap[probe]=NativePairTotals(scope.Doc,interferenceThresholdMm3,new string[0]);
                            }
                            if(HasNewOrIncreasedInterference(baseInterf,frameMap[probe],interferenceThresholdMm3))firstClash=probe;
                            else lastClean=probe;
                        }
                        if(firstClash!=n-1)captureShot(firstClash,"first_clash");
                        if(captureKeyframes&&frameMap.ContainsKey(firstClash)&&HasNewOrIncreasedInterference(baseInterf,frameMap[firstClash],interferenceThresholdMm3)) {
                            var fcNames=ExtractClashComponentNames(baseInterf,frameMap[firstClash],interferenceThresholdMm3,6);
                            if(fcNames.Length>0) {
                                if(selectedFrame!=firstClash)selectVerifiedFrame(firstClash);
                                Directory.CreateDirectory(shotDir);
                                string zoomName=string.Format(CultureInfo.InvariantCulture,"frame-{0:D4}-first_clash_zoom.bmp",firstClash);
                                string zoomPath=Path.Combine(shotDir,zoomName);
                                shots.Add(CaptureZoomedClashShot(scope.Doc,zoomPath,fcNames,firstClash,times[firstClash],"first_clash_zoom",selectedDelta,false));
                            }
                        }
                    }
                    var interfReport=EvaluateTrajectoryInterference(baseInterf,frameMap,interferenceThresholdMm3);
                    object[] fcNew=new object[0],fcInc=new object[0];
                    if(firstClash>0&&frameMap.ContainsKey(firstClash))
                        DiffInterferencePairs(baseInterf,frameMap[firstClash],interferenceThresholdMm3,out fcNew,out fcInc);
                    double? speedPerSec=drive==null?(double?)null:(drive.Kind=="rotary"?drive.Speed*6.0:drive.Speed);
                    string travelUnit=drive==null?null:(drive.Kind=="rotary"?"deg":"mm");
                    interfReport["first_clash"]=SummarizeFirstClash(n,lastClean,firstClash,firstClash>0,times,speedPerSec,travelUnit,bisectionSteps,fcNew,fcInc);
                    interfReport["bisection_frame_count"]=bisectionSteps;
                    interfReport["all_requested_frames_checked"]=scanEveryFrame&&frameMap.Count==n;
                    if(scanEveryFrame){
                        var fc=(Dictionary<string,object>)interfReport["first_clash"];
                        fc["bisection_performed"]=false;
                        fc["bisection_converged"]=false;
                        fc["claim"]="ordered_discrete_samples_only_no_monotonicity_assumed";
                    }
                    string interfPath=Path.Combine(dir,"trajectory-interference.json");
                    AtomicJson(interfPath,interfReport);
                    interfReport["artifact_path"]=interfPath;
                    interfReport["artifact_sha256"]=FileHash(interfPath).Replace("-","").ToLowerInvariant();
                    summary["trajectory_interference"]=interfReport;
                } else if(captureKeyframes) {
                    selectVerifiedFrame(0);captureShot(0,"initial");
                    selectVerifiedFrame(n-1);captureShot(n-1,"final");
                }
                if(captureKeyframes&&shots.Count>0) {
                    bool allOk=shots.All(x=>(string)x["status"]=="captured");
                    bool anyOk=shots.Any(x=>(string)x["status"]=="captured");
                    var shotSummary=new Dictionary<string,object>{
                        {"status",allOk?"captured":anyOk?"partial":"failed"},
                        {"zero_extra_solve",true},
                        {"count",shots.Count},
                        {"captured_count",shots.Count(x=>(string)x["status"]=="captured")},
                        {"directory",shotDir},
                        {"images",shots.ToArray()}
                    };
                    string shotManifest=Path.Combine(dir,"keyframe-screenshots.json");
                    AtomicJson(shotManifest,shotSummary);
                    shotSummary["manifest_path"]=shotManifest;
                    shotSummary["manifest_sha256"]=FileHash(shotManifest).Replace("-","").ToLowerInvariant();
                    summary["keyframe_screenshots"]=shotSummary;
                }
            }
            AtomicJson(manifest,summary);
            timing.Phase("postsolve_read_batch_restore");summary["postsolve_read_batch"]=new{long_lived_batch_enabled=false,scope="separate_per_frame_pose_name_and_overview_reads",component_reads_skipped=false,cross_request_cache=false,calculate_in_batch=false,time_selection_in_batch=false};
        }catch(Exception e){primary=e;if(scope.DeferRestoration(e)){restorationFailure=e;summary["automatic_snapshot_restore_deferred"]=true;summary["deferred_owned_command_state"]=deferredNativeCommand.Describe();summary["deferred_restore_reason"]=FailureEvidence(e);summary["input_snapshot_preserved"]=scope.InputSnapshotPath;}if(e is NativeCommandStateException)restorationFailure=e;summary["failure"]=e.Message;summary["error_code"]=HistoryErrorCode(e);if(e.Data.Contains("time_axis_read_failure"))summary["failure_diagnostics"]=e.Data["time_axis_read_failure"];if(e.Data.Contains("sampling_failure_file"))summary["failure_diagnostics"]=new{sampling_failure_file=e.Data["sampling_failure_file"],failed_native_write_replayed=false};var fault=e as CadFault;if(fault!=null){var details=new Dictionary<string,object>();string raw=Json.Serialize(fault.Diagnostics);if(raw.StartsWith("{"))details=Json.Deserialize<Dictionary<string,object>>(raw);else details["native_diagnostics"]=fault.Diagnostics;details["requested_drive"]=summary.ContainsKey("requested_drive")?summary["requested_drive"]:null;details["native_motor_snapshot"]=summary.ContainsKey("registered_native_motor_before_calculate")?summary["registered_native_motor_before_calculate"]:null;details["comparison_guidance"]="Compare exact driven instance, axis line, relative body, signed speed and constraints; same axis direction alone does not prove equivalent input.";primary=new CadFault(fault.Code,fault.Message,details);summary["failure_diagnostics"]=details;if(fault.Code=="MOTION_RESULTS_INCOMPLETE")summary["solver_status"]="incomplete";}summary["solver_status"]=SolverEvidence.FailedState((string)summary["solver_status"],HistoryErrorCode(e));if((string)summary["sampling_status"]=="pending")summary["sampling_status"]="not_completed";}finally{try{timing.Phase("scope_restore");Progress(activeJobId,"restore_solve_scope",0,0,runId);scope.Dispose();}catch(Exception e){restorationFailure=e;summary["restoration_failure"]=e.Message;var fault=e as CadFault;summary["restoration_diagnostics"]=fault==null?(object)e.ToString():fault.Diagnostics;}}
        timing.Phase("final_state_and_manifest");Progress(activeJobId,"finalize_solve_evidence",0,0,runId);if(restorationFailure is NativeCommandStateException){scope.Restored=false;LastOperationRestoration="unknown";}if(forceRestorationFailure){scope.Restored=false;LastOperationRestoration="unknown";restorationFailure=new Exception("CONTROLLED_RESTORATION_VALIDATION_FAULT");summary["controlled_test_fault"]=true;}
        if(!scope.RestorationDeferred)ObserveHistory(m,observation,"after_restore_context");summary["finished_at"]=DateTime.UtcNow.ToString("o",CultureInfo.InvariantCulture);if(restorationFailure!=null){summary["primary_error_code"]=primary==null?null:HistoryErrorCode(primary);summary["error_code"]="RESTORATION_FAILED";}summary["restoration_status"]=scope.Restored?"restored":"unknown";summary["maximum_restore_transform_delta"]=scope.RestoreDelta;summary["result_validity"]=primary==null&&restorationFailure==null?"verified":"inconclusive";summary["source_files_unchanged"]=UserSourcesUnchanged(m);summary["validation_scope"]=driveAudit==null?"native_calculate_fresh_results_time_axis_and_complete_state_restoration; no independent physics oracle":"native_results_and_independent_requested_drive_magnitude";
        if(summary.ContainsKey("keyframe_screenshots")) {
            string kfManifestPath=Path.Combine(Path.Combine(Root,"runs",runId),"keyframe-screenshots.json");
            if(File.Exists(kfManifestPath)) {
                try {
                    var kfDoc=Json.Deserialize<Dictionary<string,object>>(File.ReadAllText(kfManifestPath));
                    kfDoc["restoration_status"]=summary["restoration_status"];
                    kfDoc["result_validity"]=summary["result_validity"];
                    AtomicJson(kfManifestPath,kfDoc);
                    kfDoc["manifest_path"]=kfManifestPath;
                    kfDoc["manifest_sha256"]=FileHash(kfManifestPath).Replace("-","").ToLowerInvariant();
                    summary["keyframe_screenshots"]=kfDoc;
                    if(primary is CadFault) {
                        var pf=(CadFault)primary;
                        var pfDiag=Json.Deserialize<Dictionary<string,object>>(Json.Serialize(pf.Diagnostics));
                        if(pfDiag!=null&&pfDiag.ContainsKey("keyframe_screenshots")) {
                            pfDiag["keyframe_screenshots"]=kfDoc;
                            primary=new CadFault(pf.Code,pf.Message,pfDiag);
                            summary["failure_diagnostics"]=pfDiag;
                        }
                    }
                } catch(Exception kfErr) {Log("KEYFRAME_MANIFEST_FINALIZE_FAILED "+kfErr.Message);}
            }
        }
        AtomicJson(manifest,summary);
        if(restorationFailure!=null)throw new CadFault("RESTORATION_FAILED",scope.RestorationDeferred?"原生观察或上下文未确认，已停止自动恢复并保留工件；先核对原请求状态。":"运动数据已保留，但状态恢复失败；请使用离线结果接口并恢复检查点。",new{run_id=runId,solve_json=manifest,primary_error=primary==null?null:primary.Message,primary_error_code=primary==null?null:HistoryErrorCode(primary),native_failure=primary==null?null:FailureEvidence(primary),snapshot_restore_attempted=scope.SnapshotRestoreAttempted,context_restore_attempted=scope.ContextRestoreAttempted,automatic_restore_deferred=scope.RestorationDeferred,deferred_owned_command_state=deferredNativeCommand.Describe(),native_state="unknown",failed_native_write_replayed=false,restoration_error=restorationFailure.Message});if(primary!=null)throw primary;return summary;
    }
    void ValidateUserStoredRun(Run r){
        var m=GetUserModel(r.Assembly);var reasons=new List<string>();
        var result=Json.Deserialize<Dictionary<string,object>>(File.ReadAllText(Path.Combine(r.Directory,"solve.json")));
        var changed=r.FileHashes==null?new string[0]:r.FileHashes.Where(p=>!File.Exists(p.Key)||FileHash(p.Key)!=p.Value).Select(p=>p.Key).ToArray();
        if(!r.Generic)reasons.Add("NOT_USER_ASSEMBLY_RUN");if(m.Revision!=r.EditVersion)reasons.Add("MODEL_REVISION_CHANGED");if(r.FileHashes==null||changed.Length>0)reasons.Add("INPUT_FILES_CHANGED");
        object configuration;bool hasConfiguration=result.TryGetValue("configuration",out configuration);
        bool configurationMatch=hasConfiguration&&(string)configuration==m.Configuration;if(hasConfiguration&&!configurationMatch)reasons.Add("REGISTERED_CONFIGURATION_CHANGED");
        if(reasons.Count>0)throw new CadFault("MODEL_REVISION_CHANGED","历史结果输入已改变，请重新求解；显式历史摘要与曲线仍可离线读取。",new{run_id=r.Id,recorded_revision=r.EditVersion,current_revision=m.Revision,revision_match=m.Revision==r.EditVersion,file_hashes_match=r.FileHashes!=null&&changed.Length==0,changed_input_paths=changed.Take(8).ToArray(),changed_input_count=changed.Length,diagnostic_path_limit=8,recorded_configuration=configuration,registered_configuration=m.Configuration,registered_configuration_match=hasConfiguration?(bool?)configurationMatch:null,live_configuration_status="not_checked_without_COM",recorded_study=r.Study,live_study_status="not_checked_without_COM",input_identity_status="changed",source_files_unchanged_scope="original_import_sources_not_working_copy_inputs",byte_change_cause="not_proven_checkpoint_save_may_rewrite_owned_copy",mechanical_equivalence_status="not_proven_by_component_counts_or_transforms",reasons=reasons,offline_tools=new[]{"get_run_artifacts","read_run_poses","get_motion_summary","export_motion_curve"},history_option=new{allow_unverified_history=true},replay_history_option=new{saved_image_only=true,scope="previously_recorded_verified_images_only_no_new_CAD_capture"},snapshot_replay_option=new{tool="replay_motion_frame",run_id=r.Id,use_input_snapshot=true,wait_for_completion=false,bound_snapshot_available=result.ContainsKey("replay_input_snapshot"),scope="independent_frozen_input_not_current_model",legacy_snapshot_guessing=false},historical_image_missing_next_step="use_explicit_input_snapshot_replay_if_bound_snapshot_available_otherwise_create_a_new_run",current_replay_allowed=false});
        if((string)result["result_validity"]!="verified")throw new CadFault("RESULTS_UNVERIFIED","结果未通过完整验证；可使用离线接口审查，不能据此判为运动通过。",new{run_id=r.Id,offline_tools=new[]{"get_run_artifacts","read_run_poses"},result_validity=result["result_validity"]});
        if(FileHash(Path.Combine(r.Directory,"component-poses.csv"))!=(string)result["poses_sha256"])throw new Exception("RESULT_ARTIFACT_CHANGED");
    }
    public object UserRunSummary(string id){var r=GetRun(id);ValidateUserStoredRun(r);return Json.DeserializeObject(File.ReadAllText(Path.Combine(r.Directory,"solve.json")));}
    public object ExportUserCurve(string id,string componentId,string quantity,string axis){var r=GetRun(id);if(!r.Generic||!r.ComponentNames.ContainsKey(componentId))throw new Exception("RUN_COMPONENT_NOT_FOUND");if(!new[]{"position","displacement","linear_velocity","angular_velocity"}.Contains(quantity)||!new[]{"x","y","z","magnitude"}.Contains(axis))throw new Exception("CURVE_OPTIONS_UNSUPPORTED");ValidateUserStoredRun(r);{var p=r.Poses[r.ComponentNames[componentId]];var vectors=new double[p.Length][];string unit=quantity=="linear_velocity"?"m/s":quantity=="angular_velocity"?"rad/s":"m";
            for(int i=0;i<p.Length;i++){if(quantity=="position")vectors[i]=p[i].Skip(9).Take(3).ToArray();else if(quantity=="displacement")vectors[i]=p[i].Skip(9).Take(3).Zip(p[0].Skip(9).Take(3),(a,b)=>a-b).ToArray();else{int a=i==0?0:i-1,b=i==p.Length-1?i:i+1;double dt=r.Times[b]-r.Times[a];vectors[i]=quantity=="angular_velocity"?RotationIncrement(p[a],p[b]).Select(x=>x/dt).ToArray():p[b].Skip(9).Take(3).Zip(p[a].Skip(9).Take(3),(x,y)=>(x-y)/dt).ToArray();}}
            int k=axis=="x"?0:axis=="y"?1:2;var values=vectors.Select(v=>axis=="magnitude"?Math.Sqrt(v.Sum(x=>x*x)):v[k]).ToArray();string path=Path.Combine(r.Directory,componentId+"_"+quantity+"_"+axis+".csv");using(var csv=new StreamWriter(path)){csv.WriteLine("time_s,value_"+unit.Replace("/","_per_"));for(int i=0;i<values.Length;i++)csv.WriteLine(r.Times[i].ToString("R",CultureInfo.InvariantCulture)+","+values[i].ToString("R",CultureInfo.InvariantCulture));}return new{run_id=id,component_id=componentId,instance=r.ComponentNames[componentId],quantity=quantity,axis=axis,unit=unit,coordinate_frame="assembly_global",reference_point="component_coordinate_origin_not_center_of_mass",source=quantity.Contains("velocity")?"numeric_derivative_of_solver_poses":"solver_component_origin_pose",derivative_scheme="central_difference_interior_one_sided_endpoints",sample_count=values.Length,min=values.Min(),max=values.Max(),csv_path=path,warning="sampled pose derivatives; not a native instantaneous velocity plot; rotation aliasing possible for unvalidated existing drives"};}}
    public object ReplayUserFrame(string id,int frame,int diagnosticLimit=20){if(diagnosticLimit<1||diagnosticLimit>100)throw new Exception("REPLAY_DIAGNOSTIC_LIMIT_INVALID");var r=GetRun(id);if(!r.Generic||frame<0||frame>=r.Times.Length)throw new Exception("FRAME_OUTSIDE_RUN");ValidateUserStoredRun(r);LoadUserMotion();var s=new Scope(this,r.Path,r.Study);string image=null,attempt=Guid.NewGuid().ToString("N"),replayOutcome="not_completed";double delta=0;try{s.Study.Stop();if(s.Study.IsPlaying)throw new Exception("STUDY_PLAYING_STOP_REQUIRED");s.Study.SetTime(0);Application.DoEvents();RequireUserReady(GetUserModel(r.Assembly),s.Doc,r.Study);s.Study.SetDuration(r.Duration);((IMotionStudyProperties)s.Study.GetProperties(4)).SetFrameRate(r.Fps);if(!s.Doc.EditRebuild3())throw new Exception("REBUILD_FAILED");if(!s.Study.Calculate())throw new Exception("SOLVER_FAILED");s.Study.Stop();Application.DoEvents();s.Study.Stop();if(s.Study.IsPlaying)throw new Exception("STUDY_PLAYING_STOP_REQUIRED");var native=(IMotionStudyResults)s.Study.GetResults(4);RequireFreshSolveResults(s.Study,native,r.Assembly,r.Study,"after_replay_calculate");var times=VerifiedUserTimes(s.Study,s.Doc,r.Duration,r.Fps,r.Directory,r.Times,r.AllowNativeGridSubset);bool nativeSelected=s.Study.SetTime(Argument(r.Times[frame],r.Duration));Application.DoEvents();s.Study.Stop();double actualClock=s.Study.GetTime();if(Math.Abs(actualClock-r.Times[frame])>1e-7||s.Study.IsPlaying)throw new CadFault("SOLVER_TIME_SELECTION_FAILED","回放时钟或停止状态未通过核对，已恢复；原生返回值不能独立证明姿态。",new{run_id=id,frame=frame,requested_time_s=r.Times[frame],actual_time_s=actualClock,native_set_time_return=nativeSelected,playing=s.Study.IsPlaying,clock_tolerance_s=1e-7});delta=Transforms(s.Doc).Max(p=>p.Value.Zip(r.Poses[p.Key][frame],(a,b)=>Math.Abs(a-b)).Max());var actual=Transforms(s.Doc);var expected=r.Poses.ToDictionary(p=>p.Key,p=>p.Value[frame]);var difference=PoseDifference(expected,actual);var allComponents=ReplayDiagnostics.Rows(expected,actual);var components=ReplayDiagnostics.Bounded(allComponents,diagnosticLimit);string fullDiagnostic=ReplayStoragePath(r,"replay-components-"+attempt+".json");AtomicJson(fullDiagnostic,new{schema_version=1,run_id=id,attempt_id=attempt,frame=frame,components=allComponents});double translationError=actual.Max(p=>PoseValidation.TranslationDistance(expected[p.Key],p.Value)),rotationError=actual.Max(p=>PoseValidation.RotationDistance(expected[p.Key],p.Value));bool matched=actual.All(p=>PoseValidation.Matches(expected[p.Key],p.Value));replayOutcome=matched?"pass":"inconclusive";var replayDiagnostic=new{run_id=id,attempt_id=attempt,frame=frame,time_s=r.Times[frame],native_set_time_return=nativeSelected,actual_time_s=actualClock,clock_tolerance_s=1e-7,maximum_transform_delta=delta,maximum_translation_difference_m=translationError,maximum_rotation_difference_rad=rotationError,translation_tolerance_m=PoseValidation.TranslationToleranceM,rotation_tolerance_rad=PoseValidation.RotationToleranceRad,within_pose_tolerance=matched,pose_difference=difference,checked_component_count=actual.Count,returned_diagnostic_count=components.Length,components_truncated=actual.Count>components.Length,diagnostic_limit=diagnosticLimit,sorting="maximum_pose_tolerance_ratio_then_instance",diagnostic_rows_budget_bytes=12000,component_diagnostics_artifact=new{file=Path.GetFileName(fullDiagnostic),sha256=FileHash(fullDiagnostic).Replace("-","").ToLowerInvariant(),component_count=allComponents.Length},worst_components=components,components=components};AtomicJson(Path.Combine(r.Directory,"replay-check.json"),replayDiagnostic);if(!matched)throw new CadFault("POSE_MISMATCH","重新求解的回放姿态与已保存采样不一致；差异诊断已保存，未导出通过截图。",replayDiagnostic);image=ReplayStoragePath(r,"motion-frame-"+frame+"-"+attempt+".bmp");s.Doc.GraphicsRedraw2();if(!s.Doc.SaveBMP(image,1200,900))throw new Exception("FRAME_IMAGE_EXPORT_FAILED");}finally{s.Dispose();if(s.Restored)RecordReplayRestoration(r,attempt,frame,replayOutcome);}var imageEvidence=RecordVerifiedReplayImage(r,attempt,frame,image,Json.Deserialize<Dictionary<string,object>>(File.ReadAllText(Path.Combine(r.Directory,"replay-check.json"))));return new{run_id=id,frame=frame,time_s=r.Times[frame],image_path=image,saved_image_artifact=imageEvidence,maximum_pose_difference=delta,pose_validation=Json.Deserialize<Dictionary<string,object>>(File.ReadAllText(Path.Combine(r.Directory,"replay-check.json"))),recalculated_for_replay=true,restoration_status="restored"};}
    public object CreateUserCheckpoint(string id){return CreateUserCheckpoint(id,false);}
    object CreateUserCheckpoint(string id,bool duringImport,bool motorCheckpoint=false){using(var saveObservationScope=BeginSaveObservationOperation("create_model_checkpoint")){WriteStage("checkpoint_snapshot");LoadUserMotion();var m=GetUserModel(id,duringImport);using(var s=new Scope(this,m.Path,null)){string checkpointMateParameters;Dictionary<string,double[]> checkpointPoses;bool rootOnlySave;using(var preBatch=new NativeCommandBatch(()=>Sw.CommandInProgress,v=>Sw.CommandInProgress=v)){Fingerprint(s.Doc,s.DocumentPath);checkpointMateParameters=ImportMateParameters(s.Doc);checkpointPoses=Transforms(s.Doc);rootOnlySave=motorCheckpoint&&HasFlexibleLayers(s.Doc);}ObserveOwnedSave(m,"before_checkpoint_save");SaveOwnedDocuments(m,rootOnlySave);ObserveOwnedSave(m,"after_checkpoint_save");Dictionary<string,double[]> savedCheckpointPoses;StudyState[] states;Dictionary<string,string> mateFeatureNames;string activeConfig;using(var postBatch=new NativeCommandBatch(()=>Sw.CommandInProgress,v=>Sw.CommandInProgress=v)){savedCheckpointPoses=Transforms(s.Doc);if(ImportMateParameters(s.Doc)!=checkpointMateParameters||checkpointPoses.Count!=savedCheckpointPoses.Count||!checkpointPoses.All(v=>savedCheckpointPoses.ContainsKey(v.Key)&&PoseValidation.Matches(v.Value,savedCheckpointPoses[v.Key])))throw new CadFault("CHECKPOINT_RESTORE_UNVERIFIED","建立检查点时保存改变了当前配合或姿态，未建立可恢复声明。",new{stage="checkpoint_save_state_verification",mate_parameters_verified=false});states=StudyStates(s.Doc);mateFeatureNames=EGAllMates(s.Doc).ToDictionary(f=>f.GetID().ToString(System.Globalization.CultureInfo.InvariantCulture),f=>f.Name);activeConfig=s.Doc.ConfigurationManager.ActiveConfiguration.Name;}string cp=Guid.NewGuid().ToString("N"),dir=Path.Combine(m.Directory,"checkpoints",cp);Directory.CreateDirectory(dir);var files=new Dictionary<string,string>();foreach(string path in m.Files){string copy=Path.Combine(dir,Path.GetFileName(path));File.Copy(path,copy,false);files[path]=FileHash(copy);}var descriptor=new{checkpoint_id=cp,model_id=id,created_at_utc=DateTime.UtcNow.ToString("o"),snapshot_source="registered_copy_before_operation",mate_parameters=checkpointMateParameters,mate_feature_names=mateFeatureNames,files=files,configuration=activeConfig,poses=savedCheckpointPoses,studies=states,model=m};AtomicJson(Path.Combine(dir,"checkpoint.json"),descriptor);return new{model_id=id,checkpoint_id=cp,file_count=files.Count,checkpoint_path=Path.Combine(dir,"checkpoint.json"),plan_guidance=new{save_may_invalidate_existing_plans=true,required_next_tool="preview_mate",automatic_revalidation=false},studies=states,mate_parameters_captured=true,save_observation=SaveObservation(m)};}}}
    void CloseUserDocuments(string[] paths){var pathSet=new HashSet<string>(paths,StringComparer.OrdinalIgnoreCase);var documents=(Sw.GetDocuments() as object[]??new object[0]).Cast<IModelDoc2>().Select(doc=>new{path=doc.GetPathName(),title=doc.GetTitle(),type=doc.GetType()}).Where(doc=>pathSet.Contains(doc.path)).OrderByDescending(doc=>doc.type).ToArray();foreach(var item in documents)if(Sw.GetOpenDocumentByName(item.path)!=null)Sw.CloseDoc(item.title);}
    public object RestoreUserCheckpoint(string id,string cp){var m=GetUserModel(id);if(!Regex.IsMatch(cp??"","^[a-f0-9]{32}$"))throw new Exception("INVALID_CHECKPOINT_ID");string dir=Path.Combine(m.Directory,"checkpoints",cp),path=Path.Combine(dir,"checkpoint.json");if(!File.Exists(path))throw new Exception("CHECKPOINT_NOT_FOUND");var d=Json.Deserialize<Dictionary<string,object>>(File.ReadAllText(path));if((string)d["model_id"]!=id)throw new Exception("CHECKPOINT_MODEL_MISMATCH");var files=(Dictionary<string,object>)d["files"];if(files.Count!=m.Files.Length||m.Files.Any(p=>!files.ContainsKey(p)))throw new Exception("CHECKPOINT_FILE_SET_CHANGED");foreach(var f in files){OwnedPath(f.Key,"user_assemblies");string snapshot=OwnedPath(Path.Combine(dir,Path.GetFileName(f.Key)),"user_assemblies");if(FileHash(snapshot)!=(string)f.Value)throw new Exception("CHECKPOINT_INTEGRITY_FAILED");}LastOperationRestoration="pending";bool commandRecovery=deferredNativeCommand.PrepareRestore(id,()=>ValidateDeferredCommandDocuments(m),()=>Sw.CommandInProgress,v=>Sw.CommandInProgress=v);var restoreChanges=RestoreDifference(m,d);WriteStage("restore_close_documents");
        CloseUserDocuments(m.Files);if((Sw.GetDocuments() as object[]??new object[0]).Cast<IModelDoc2>().Any(doc=>m.Files.Contains(doc.GetPathName(),StringComparer.OrdinalIgnoreCase)))throw new Exception("CHECKPOINT_DOCUMENT_STILL_OPEN");foreach(var f in files)File.Copy(Path.Combine(dir,Path.GetFileName(f.Key)),f.Key,true);
        var restored=Json.Deserialize<UserModel>(Json.Serialize(d["model"]));restored.ImportState=m.ImportState;restored.ImportBasicMotionReady=m.ImportBasicMotionReady;restored.Revision=Math.Max(m.Revision,restored.Revision)+1;restored.LastRestoredCheckpoint=cp;foreach(var query in m.EntityQueries)if(!restored.EntityQueries.ContainsKey(query.Key))restored.EntityQueries[query.Key]=query.Value;foreach(var pair in m.RemovedEntityRegistrations)if(!restored.Entities.ContainsKey(pair.Key))restored.RemovedEntityRegistrations[pair.Key]=pair.Value;foreach(string entity in m.Entities.Keys.Except(restored.Entities.Keys)){int revision;restored.RemovedEntityRegistrations[entity]=m.EntityRegistrationRevisions.TryGetValue(entity,out revision)?(int?)revision:null;}SaveUserModel(restored);LoadUserMotion();using(var s=new Scope(this,restored.Path,null)){if(s.Doc.ConfigurationManager.ActiveConfiguration.Name!=(string)d["configuration"]&&!s.Doc.ShowConfiguration2((string)d["configuration"]))throw new Exception("CHECKPOINT_CONFIGURATION_MISMATCH");var states=Json.Deserialize<StudyState[]>(Json.Serialize(d["studies"]));var expected=Json.Deserialize<Dictionary<string,double[]>>(Json.Serialize(d["poses"]));ApplyStudyStates(s.Doc,states,expected);
            Dictionary<string,object> difference;double delta;StudyState[] restoredStudies;
            using(var verifyBatch=new NativeCommandBatch(()=>Sw.CommandInProgress,v=>Sw.CommandInProgress=v)) {
                if(d.ContainsKey("mate_parameters"))RequireCheckpointMateState(s.Doc,(string)d["mate_parameters"],d.ContainsKey("mate_feature_names")?Json.Deserialize<Dictionary<string,string>>(Json.Serialize(d["mate_feature_names"])):null);if(s.Doc.ConfigurationManager.ActiveConfiguration.Name!=(string)d["configuration"])throw new Exception("CHECKPOINT_CONFIGURATION_MISMATCH");var actual=Transforms(s.Doc);difference=Json.Deserialize<Dictionary<string,object>>(Json.Serialize(PoseDifference(expected,actual)));delta=Convert.ToDouble(difference["maximum_transform_delta"]);if(delta>1e-7||files.Any(f=>FileHash(f.Key)!=(string)f.Value))throw new CadFault("CHECKPOINT_RESTORE_UNVERIFIED","检查点姿态或文件核验失败。",difference);Fingerprint(s.Doc,s.DocumentPath);restoredStudies=StudyStates(s.Doc);
            }
            bool sourcesUnchanged=UserSourcesUnchanged(restored);deferredNativeCommand.CompleteRestore(id,()=>Sw.CommandInProgress);LastOperationRestoration="restored";return new{model_id=id,checkpoint_id=cp,restoration_status="restored",mate_parameters_verified=d.ContainsKey("mate_parameters"),legacy_checkpoint_without_mate_snapshot=!d.ContainsKey("mate_parameters"),maximum_transform_delta=delta,pose_difference=difference,studies=restoredStudies,deferred_owned_command_state_recovered=commandRecovery,results_invalidated=true,invalidates_previous_baselines=true,baseline_invalidation_scope="all_existing_runs_for_this_registered_model_revision_and_file_hashes_rechecked_no_automatic_rebinding",model_revision=restored.Revision,revision_before=m.Revision,revision_change_reason="checkpoint_restore",revision_bumped_by_restore=true,source_files_unchanged=sourcesUnchanged,simulation_input="checkpoint_imported_copy",restore_changes=restoreChanges};}
    }
}


