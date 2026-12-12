using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using SolidWorks.Interop.sldworks;
using SolidWorks.Interop.swconst;
using SolidWorks.Interop.swmotionstudy;

public partial class Cad {
    sealed class ReplayDrive {
        public string name, moving, reference, entity;
        public bool reverse;
        public double[] axis, point, radians;
        public double radius, area;
    }
    sealed class ReplayRecipe {
        public Dictionary<string,string> source_files;
        public Dictionary<string,double[]> initial;
        public string ground;
        public string[] flexible, outputs;
        public ReplayDrive[] drives;
    }
    sealed class ReplayPlan {
        public bool PairedCycle;
        public string ModelId;
        public int Revision;
        public ReplayRecipe Recipe;
        public Dictionary<string,string> Files;
    }
    readonly Dictionary<string,ReplayPlan> multiDrivePlans=new Dictionary<string,ReplayPlan>();
    const double ReplayDuration=2;
    const int ReplayFps=15;

    static void RequireReplay(bool accepted,string reason) {
        if(!accepted)throw new CadFault("MULTI_DRIVE_REPLAY_UNVERIFIED","多马达复算的输入或原生采样未通过核验。",new{reason});
    }
    static double ReplayDistance(double[] a,double[] b) {return Math.Sqrt(a.Zip(b,(x,y)=>(x-y)*(x-y)).Sum());}
    static string ReplayHash(string value) {return value.Replace("-","").ToLowerInvariant();}
    static Dictionary<string,IFeature> ReplayFeatureInventory(IMotionStudy study) {
        return ((study.GetMotionFeatures() as object[])??new object[0]).OfType<IFeature>().ToDictionary(f=>f.Name,StringComparer.Ordinal);
    }
    Dictionary<string,IComponent2> ReplayComponents(UserModel model,IModelDoc2 doc,ReplayRecipe recipe,bool paired) {
        VerifyUserSources(model);Fingerprint(doc,model.Path);
        var sources=model.SourceHashes.ToDictionary(p=>Path.GetFileName(p.Key),p=>ReplayHash(p.Value),StringComparer.OrdinalIgnoreCase);
        RequireReplay(recipe.source_files.Count==sources.Count&&recipe.source_files.All(p=>sources.ContainsKey(p.Key)&&sources[p.Key]==p.Value),"source_dependencies_changed");
        var cs=UserComponents(doc).ToDictionary(c=>c.Name2,StringComparer.Ordinal);
        var owned=new HashSet<string>(model.Files,StringComparer.OrdinalIgnoreCase);
        RequireReplay(cs.Count<=128&&cs.All(p=>owned.Contains(p.Value.GetPathName())&&!p.Value.IsSpeedPak&&!p.Value.IsSuppressed()&&!p.Value.IsVirtual&&p.Value.GetModelDoc2()!=null),"unsupported_component_inventory");
        RequireReplay(cs.ContainsKey(recipe.ground)&&cs[recipe.ground].IsFixed()&&cs[recipe.ground].GetModelDoc2() is IPartDoc,"ground_mismatch");
        RequireReplay(new HashSet<string>(cs.Where(p=>p.Value.GetModelDoc2() is IAssemblyDoc&&p.Value.Solving==1).Select(p=>p.Key),StringComparer.Ordinal).SetEquals(recipe.flexible),"flexible_instances_changed");
        RequireReplay(recipe.outputs.All(cs.ContainsKey),"output_instance_missing");
        var poses=Transforms(doc);
        RequireReplay(poses.Count==recipe.initial.Count&&recipe.initial.All(p=>poses.ContainsKey(p.Key)&&PoseValidation.Matches(p.Value,poses[p.Key])),"initial_pose_changed");
        var states=StudyStates(doc);
        if(paired) {
            RequireReplay(doc.GetConfigurationCount()==1&&cs.Values.All(c=>c.GetModelDoc2() is IPartDoc)&&
                states.All(s=>!s.active&&s.type==1&&s.time_s>=0&&s.time_s<=s.duration_s+1e-8),"paired_cycle_requires_flat_model_tab");
        } else RequireReplay(states.All(s=>Math.Abs(s.time_s)<1e-8),"historical_study_not_at_zero");
        RequireMatesHealthy(doc);
        return cs;
    }
    IFace2 ReplayDriveFace(IModelDoc2 doc,Dictionary<string,IComponent2> components,ReplayDrive drive) {
        IComponent2 moving,reference;
        RequireReplay(components.TryGetValue(drive.moving,out moving)&&components.TryGetValue(drive.reference,out reference),"motor_occurrence_missing");
        var pose=(double[])moving.GetTotalTransform(false).ArrayData;
        var faces=Faces(moving).Where(f=>{
            var surface=f.GetSurface() as ISurface;
            if(surface==null||!surface.IsCylinder())return false;
            var native=(double[])surface.CylinderParams;
            return Math.Abs(native[6]-drive.radius)<1e-8&&Math.Abs(f.GetArea()-drive.area)<1e-9&&
                ReplayDistance(ApplyPose(pose,native.Skip(3).Take(3).ToArray(),false),drive.axis)<1e-6&&
                ReplayDistance(ApplyPose(pose,native.Take(3).ToArray(),true),drive.point)<1e-6;
        }).ToArray();
        if(faces.Length>1)faces=faces.Where(f=>StableId("entity_",Convert.ToBase64String((byte[])doc.Extension.GetPersistReference3(f)))==drive.entity).ToArray();
        RequireReplay(faces.Length==1&&((IEntity)faces[0]).GetComponent() is IComponent2&&((IComponent2)((IEntity)faces[0]).GetComponent()).Name2==drive.moving,"motor_face_not_unique_for_"+drive.name);
        return faces[0];
    }

    public object PreviewMultiDriveReplay(string id,string definition,bool paired=false) {
        var recipe=Json.Deserialize<ReplayRecipe>(definition);
        RequireReplay(recipe!=null&&recipe.drives!=null&&recipe.drives.Length>=2&&recipe.drives.Length<=18,"drive_count_outside_scope");
        var model=GetUserModel(id);LoadUserMotion();
        using(var scope=new Scope(this,model.Path,null)) {
            var cs=ReplayComponents(model,scope.Doc,recipe,paired);
            if(paired)RequireReplay(recipe.drives.Length==2&&recipe.outputs.Length>=2&&recipe.flexible.Length==0&&
                recipe.drives.All(d=>d.radians.Length==61&&!cs[d.moving].IsFixed()&&d.radians[0]==0&&Math.Abs(d.radians[60])<1e-9&&
                d.radians.All(x=>Math.Abs(x)<=Math.PI/4)),"invalid_paired_rotary_cycle");
            foreach(var drive in recipe.drives)ReplayDriveFace(scope.Doc,cs,drive);
            string key=Guid.NewGuid().ToString("N");
            multiDrivePlans.Add(key,new ReplayPlan{ModelId=id,Revision=model.Revision,Recipe=recipe,PairedCycle=paired,Files=model.Files.ToDictionary(p=>p,FileHash,StringComparer.OrdinalIgnoreCase)});
            return new{plan_id=key,model_id=id,drive_count=recipe.drives.Length,outputs=recipe.outputs,duration_s=ReplayDuration,output_fps=ReplayFps,write_dispatched=false};
        }
    }

    public object RunMultiDriveReplay(string planId,bool confirmed,string jobId,bool paired=false) {
        if(!confirmed)throw new CadFault("CONFIRMATION_REQUIRED","须确认在隔离副本内重建本次驱动。 ");
        ReplayPlan plan;
        if(!multiDrivePlans.TryGetValue(planId,out plan))throw new CadFault("MOTION_PROPOSAL_STALE","多马达复算方案已失效。");
        RequireReplay(plan.PairedCycle==paired,"cycle_scope_changed");
        var model=GetUserModel(plan.ModelId);var recipe=plan.Recipe;
        RequireReplay(model.Revision==plan.Revision&&plan.Files.All(p=>FileHash(p.Key)==p.Value),"preview_input_changed");
        multiDrivePlans.Remove(planId);
        using(var scope=new Scope(this,model.Path,null))try {
            var doc=scope.Doc;var components=ReplayComponents(model,doc,recipe,paired);
            var historical=paired?StudyStates(doc):null;
            var baseline=paired?NativePairTotals(doc,.001,new string[0]):null;
            var faces=recipe.drives.Select(d=>ReplayDriveFace(doc,components,d)).ToArray();
            var initial=Transforms(doc);var mateStates=EGAllMates(doc).ToDictionary(f=>f.GetID(),f=>EGSuppressed(f));
            var mates=ImportMateParameters(doc);
            var manager=(IMotionStudyManager)doc.Extension.GetMotionStudyManager();
            var name=(paired?"CM_Paired_":"CM_Replay_")+planId.Substring(0,10);
            var study=(IMotionStudy)manager.CreateMotionStudy();study.Name=name;
            RequireReplay(study.Activate(),"cannot_activate_new_study");study.StudyType=4;
            RequireReplay(study.StudyType==4,"motion_analysis_unavailable");
            var folder=Directory.CreateDirectory(Path.Combine(model.Directory,"drive-replay-"+planId.Substring(0,10))).FullName;
            for(int i=0;i<recipe.drives.Length;i++) {
                Progress(jobId,"rebuilding_drives",i,recipe.drives.Length,null);
                var drive=recipe.drives[i];var motor=(ISimulationMotorFeatureData)study.CreateDefinition(78);
                motor.DirectionReference=faces[i];motor.Location=faces[i];motor.RelativeComponent=(Component2)components[drive.reference];motor.ReverseDirection=drive.reverse;
                motor.InterpolatedMotor((int)swSimulationMotorDriveType_e.swSimulationMotorDrive_Displacement,(int)swInterpolationType_e.swCubicInterpolation);
                string spline=Path.Combine(folder,i.ToString(CultureInfo.InvariantCulture)+".csv");
                File.WriteAllLines(spline,drive.radians.Select((rad,k)=>(k/30.0).ToString("R",CultureInfo.InvariantCulture)+","+rad.ToString("R",CultureInfo.InvariantCulture)));
                RequireReplay(motor.LoadSplineData(spline),"spline_load_failed");
                var before=new HashSet<int>(ReplayFeatureInventory(study).Values.Select(f=>f.GetID()));
                RequireReplay(study.CreateFeature(motor) is IFeature,"native_motor_creation_failed");
                IFeature[] added=null;
                for(int attempt=0;attempt<12;attempt++) {
                    System.Windows.Forms.Application.DoEvents();
                    added=ReplayFeatureInventory(study).Values.Where(f=>!before.Contains(f.GetID())).ToArray();
                    if(added.Length>0)break;
                    System.Threading.Thread.Sleep(100);
                }
                RequireReplay(added.Length==1,"native_motor_identity_unresolved");
                added[0].Name=drive.name;
            }
            var inventory=ReplayFeatureInventory(study);
            RequireReplay(inventory.Count==recipe.drives.Length,"motor_count_changed");
            for(int i=0;i<recipe.drives.Length;i++) {
                var drive=recipe.drives[i];IFeature feature;
                RequireReplay(inventory.TryGetValue(drive.name,out feature),"motor_identity_changed");
                var data=feature.GetDefinition() as ISimulationMotorFeatureData;
                var owner=data==null?null:data.RelativeComponent as IComponent2;
                string token=Convert.ToBase64String((byte[])doc.Extension.GetPersistReference3(faces[i]));
                RequireReplay(data!=null&&owner!=null&&owner.Name2==drive.reference&&data.ReverseDirection==drive.reverse&&
                    SameMotorReference(doc,data.DirectionReference,token)&&SameMotorReference(doc,data.Location,token)&&
                    drive.radians.Select((rad,k)=>Math.Abs(data.GetInterpolatedValue(k/30.0)-rad)).All(d=>d<1e-8),"native_input_readback_changed_"+drive.name);
            }
            study.SetDuration(ReplayDuration);((IMotionStudyProperties)study.GetProperties(4)).SetFrameRate(ReplayFps);
            VerifyNewStudyMateState(doc,mateStates,initial,"multi_drive_replay_before_solve");
            Progress(jobId,"solving",0,31,null);
            RequireReplay(study.Calculate(),"native_calculate_failed");
            var result=study.GetResults(4) as IMotionStudyResults;
            RequireReplay(result!=null&&!result.IsOutOfDate(),"results_not_current");
            var times=NativeUserTimes(study,components[recipe.outputs[0]]);
            RequireReplay(times.Length==31&&times.Select((t,i)=>Math.Abs(t-i/(double)ReplayFps)).Max()<1e-6,"native_frame_grid_changed");
            var names=recipe.outputs.Concat(recipe.drives.SelectMany(d=>new[]{d.moving,d.reference})).Concat(new[]{recipe.ground}).Distinct().ToArray();
            var frames=new List<object>();
            for(int i=0;i<times.Length;i++) {
                Progress(jobId,"sampling_rebuilt_drives",i,31,null);
                SelectPlaybackTime(study,times[i],ReplayDuration,i,"multi_drive_replay");
                if(paired)frames.Add(new{time_s=times[i],poses=Transforms(doc),pairs_mm3=NativePairTotals(doc,.001,new string[0])});
                else frames.Add(new{time_s=times[i],poses=names.ToDictionary(k=>k,k=>(double[])components[k].GetTotalTransform(false).ArrayData)});
            }
            study.Stop();SelectPlaybackTime(study,0,ReplayDuration,0,"multi_drive_replay_reset");
            VerifyNewStudyMateState(doc,mateStates,initial,"multi_drive_replay_after_solve");
            RequireReplay(ImportMateParameters(doc)==mates&&plan.Files.All(p=>FileHash(p.Key)==p.Value),"solver_modified_saved_inputs");
            VerifyUserSources(model);
            string path=Path.Combine(folder,"frames.json");
            if(paired) {
                AtomicJson(path,new{model_id=model.Id,plan_id=planId,study=name,frames,baseline_mm3=baseline});
                Save(doc,model.Path);
                VerifyUserSources(model);
                VerifyNewStudyMateState(doc,mateStates,initial,"paired_cycle_saved");
                var after=StudyStates(doc);
                RequireReplay(after.Length==historical.Length+1&&historical.All(h=>after.Any(s=>s.name==h.name&&!s.active&&
                    s.type==h.type&&s.fps==h.fps&&Math.Abs(h.time_s-s.time_s)<1e-8&&Math.Abs(h.duration_s-s.duration_s)<1e-8))&&
                    after.Any(s=>s.name==name&&s.type==4&&s.fps==ReplayFps&&Math.Abs(s.time_s)<1e-8&&Math.Abs(s.duration_s-ReplayDuration)<1e-8)&&
                    ImportMateParameters(doc)==mates&&!result.IsOutOfDate()&&
                    plan.Files.Where(p=>!p.Key.Equals(model.Path,StringComparison.OrdinalIgnoreCase)).All(p=>FileHash(p.Key)==p.Value),"paired_saved_state_changed");
                model.Revision++;SaveUserModel(model);
                return new{model_id=model.Id,plan_id=planId,native_frame_count=times.Length,drive_count=2,study=name,
                    artifact_path=path,artifact_sha256=ReplayHash(FileHash(path)),source_files_unchanged=true,native_inputs_verified=true,
                    study_saved=true,saved_assembly_sha256=ReplayHash(FileHash(model.Path))};
            }
            AtomicJson(path,new{model_id=model.Id,plan_id=planId,study=name,frames});
            return new{model_id=model.Id,plan_id=planId,native_frame_count=times.Length,drive_count=recipe.drives.Length,
                artifact_path=path,artifact_sha256=ReplayHash(FileHash(path)),source_files_unchanged=true,native_inputs_verified=true,study_saved=false};
        }catch(Exception error){scope.DeferRestoration(error);throw;}
    }
}
