using System;
using System.Collections.Generic;
using System.Linq;
using System.Runtime.InteropServices;

// Compile with the production partial Cad class. Never construct Cad or connect to COM.
public partial class Cad {
    static void Denied(string code, Action work) {
        try {work();}catch(CadFault e){if(e.Code==code)return;throw;}
        throw new Exception("Expected refusal "+code);
    }
    static double[] TestPose() {return new double[]{1,0,0,0,1,0,0,0,1,0,0,0,1,0,0,0};}
    static SetupState FixtureState(bool applied) {
        return new SetupState { Configuration="active", Mates="original", Studies="zero",
            Components=new Dictionary<string,SetupOccurrence>{
                {"p",new SetupOccurrence{Name="p",Identity="part",TopLevel=true,Fixed=applied,Solving=-1}},
                {"a",new SetupOccurrence{Name="a",Identity="assembly",TopLevel=true,Assembly=true,Solving=applied?1:0}}},
            Poses=new Dictionary<string,double[]>{{"p",TestPose()},{"a",TestPose()}} };
    }
    static void ComponentSetupChecks() {
        const string refusal="COMPONENT_SETUP_UNVERIFIED";
        var files=new HashSet<string>{"copy/p"};
        RequireOwnedSetupPath(files,"copy/p");
        Denied(refusal,()=>RequireOwnedSetupPath(files,"source/p"));
        var before=FixtureState(false);
        var changes=new[]{SetupTarget(before,"p","ground"),SetupTarget(before,"a","make_flexible")};
        Denied(refusal,()=>SetupTarget(before,"a","other"));
        Denied(refusal,()=>SetupTarget(before,"p","make_flexible"));
        Denied(refusal,()=>SetupTarget(FixtureState(true),"p","ground"));
        VerifySetup(before,FixtureState(true),changes,"after_reopen");
        foreach(var mutate in new Action<SetupState>[]{
            s=>s.Components["p"].Fixed=false, s=>s.Components["a"].Solving=0,
            s=>s.Components["a"].Identity="different", s=>s.Mates="edited",
            s=>s.Studies="advanced",s=>s.Poses["p"][9]=0.001}) {
            var after=FixtureState(true);mutate(after);
            Denied(refusal,()=>VerifySetup(before,after,changes,"after_reopen"));
        }
        Func<ConfigurationWriteScope> scope=()=>new ConfigurationWriteScope{Active="active",
            OtherStates=new Dictionary<string,SetupState>{{"other",FixtureState(false)}}};
        var observed=scope();
        VerifyOtherConfigurations(scope(),observed,"after_save");
        observed.OtherStates["other"].Components["p"].Fixed=true;
        Denied(refusal,()=>VerifyOtherConfigurations(scope(),observed,"after_save"));
        observed.OtherStates.Clear();
        Denied(refusal,()=>VerifyOtherConfigurations(scope(),observed,"after_save"));
    }
    static void MultiDriveReplayChecks() {
        const string refusal="MULTI_DRIVE_REPLAY_UNVERIFIED";
        var a=new ReplayDrive{name="left",moving="L",reference="base",radians=Enumerable.Range(0,61).Select(i=>i*.01).ToArray()};
        var b=new ReplayDrive{name="right",moving="R",reference="base",radians=a.radians,reverse=true};
        ValidateReplayIdentity(new[]{a,b});
        b.moving="L";Denied(refusal,()=>ValidateReplayIdentity(new[]{a,b}));
        b.moving="R";b.name="left";Denied(refusal,()=>ValidateReplayIdentity(new[]{a,b}));
        b.name="right";b.reference="R";Denied(refusal,()=>ValidateReplayIdentity(new[]{a,b}));
        b.reference="base";b.radians=new double[60];Denied(refusal,()=>ValidateReplayIdentity(new[]{a,b}));
        int samples=0;
        CheckMotorReadback(a,"base",false,()=>true,t=>{samples++;return .3*t;});
        if(samples!=61)throw new Exception("spline coverage");
        Denied(refusal,()=>CheckMotorReadback(a,"R",false,()=>true,t=>.3*t));
        Denied(refusal,()=>CheckMotorReadback(a,"base",true,()=>true,t=>.3*t));
        Denied(refusal,()=>CheckMotorReadback(a,"base",false,()=>false,t=>.3*t));
        Denied(refusal,()=>CheckMotorReadback(a,"base",false,()=>true,t=>t==1?double.NaN:.3*t));
    }
    static void LoopProbeChecks() {
        var clean=new LoopHealth{affected=new int[0],invalid=new string[0]};
        if(!CleanLoopTrial(true,clean)||CleanLoopTrial(false,clean))throw new Exception("rebuild");
        clean.affected=new[]{1};
        if(CleanLoopTrial(true,clean))throw new Exception("affected");
        clean.affected=new int[0];clean.invalid=new[]{"p"};
        if(CleanLoopTrial(true,clean))throw new Exception("invalid");
        var gate=new NativeRestorationGate();
        if(!gate.Defer(new Exception("wrapped",new COMException()))||gate.Restore(()=>{throw new Exception("retry");}))
            throw new Exception("unsafe recovery");
        OwnedAssemblyOpen.RequireSameInstances(new[]{"a","b"},new[]{"b","a"});
        Denied("CHECKPOINT_COMPONENT_SET_MISMATCH",()=>OwnedAssemblyOpen.RequireSameInstances(new[]{"a","b"},new[]{"a","c"}));
        string rootAssembly="root.SLDASM";
        if(!OwnedAssemblyOpen.SmallFlatImport(rootAssembly,new[]{rootAssembly,"a.sldprt","b.SLDPRT"}))
            throw new Exception("resolved_open_missing");
        foreach(var files in new[]{new[]{rootAssembly,"a.sldprt","sub.sldasm"},new[]{rootAssembly,"a.sldprt","A.SLDPRT"},
                                  new[]{rootAssembly,"a.sldprt"},new[]{rootAssembly,"a.sldprt","sub/b.sldprt"}})
            if(OwnedAssemblyOpen.SmallFlatImport(rootAssembly,files))throw new Exception("resolved_open_scope");
        foreach(bool resolved in new[]{true,false})foreach(bool fail in new[]{true,false}){
            var steps=new List<string>();int opens=0,enters=0;bool observed=false;
            try {
                OwnedAssemblyOpen.OpenOnce<int>(resolved,action=>{enters++;return action();},steps.Add,mode=>{
                    opens++;if(mode!=resolved)throw new Exception("load_mode");
                    if(fail)throw new COMException("failed");return 1;});
            } catch(COMException){observed=true;}
            if(opens!=1||enters!=(resolved?1:0)||observed!=fail||steps.Count!=(fail?1:2)
                ||steps[0]!=(resolved?"open_resolved_assembly":"open_native_assembly")
                ||(!fail&&steps[1]!="assembly_open_returned"))throw new Exception("open_retry_or_stage");
        }
        bool vis=true;
        OwnedAssemblyOpen.HiddenParts(()=>vis,v=>vis=v,()=>{if(vis)throw new Exception("expected_hidden");return true;});
        if(!vis)throw new Exception("visibility_not_restored");
        Denied("MODEL_PREFLIGHT_FAILED",()=>OwnedAssemblyOpen.HiddenParts<bool>(()=>true,v=>{},()=>{throw new Exception("should_not_open");}));
        Denied("MODEL_PREFLIGHT_FAILED",()=>{bool s=true;OwnedAssemblyOpen.HiddenParts(()=>s,v=>{if(!v)s=false;},()=>true);});
        string tmpDir=System.IO.Path.Combine(System.IO.Path.GetTempPath(),"sw-owned-open-"+Guid.NewGuid().ToString("N"));
        System.IO.Directory.CreateDirectory(tmpDir);
        try {
            if(OwnedAssemblyOpen.UsesLocalReferences(null)||OwnedAssemblyOpen.UsesLocalReferences(tmpDir))throw new Exception("unexpected_local_refs");
            System.IO.File.WriteAllText(System.IO.Path.Combine(tmpDir,"gear-copy-preparation.json"),"{}");
            if(!OwnedAssemblyOpen.UsesLocalReferences(tmpDir))throw new Exception("missing_local_refs");
            bool searchOpt=true;
            OwnedAssemblyOpen.LocalReferences(()=>searchOpt,v=>searchOpt=v,()=>{if(searchOpt)throw new Exception("expected_local_search");return true;});
            if(!searchOpt)throw new Exception("search_opt_not_restored");
        } finally {System.IO.Directory.Delete(tmpDir,true);}
        if(FlexiblePinTrialMode(true,4,2,2,0,1,false,true,7)!="paired_flexible_opposite_link_trial")throw new Exception("paired_mode");
        if(FlexiblePinTrialMode(true,4,2,2,0,1,false,true,7.1)!=null)throw new Exception("paired_over_budget");
        if(FlexiblePinTrialMode(false,2,2,1,1,1,true,false,5)!="single_flexible_limited_pivot_trial")throw new Exception("single_direct_fixed_ref");
        if(FlexiblePinTrialMode(false,3,2,1,1,1,true,false,5)!="scoped_flexible_branch_rotary_trial")throw new Exception("multi_branch_direct");
        if(FlexiblePinTrialMode(false,7,2,1,0,1,false,true,5)!="scoped_flexible_branch_rotary_trial")throw new Exception("multi_branch_four_bar");
        if(FlexiblePinTrialMode(false,7,2,1,0,1,true,true,5)!=null)throw new Exception("four_bar_fixed_ref_refused");
        if(FlexiblePinTrialMode(false,3,2,1,1,1,true,false,6.1)!=null)throw new Exception("scoped_over_budget");
        if(FlexiblePinTrialMode(false,3,2,1,0,1,false,false,5)!=null)throw new Exception("unbounded_pin_refused");
        if(FlexiblePinTrialMode(false,3,2,1,1,0,true,false,5)!=null)throw new Exception("missing_pin_refused");
        if(FlexiblePinTrialMode(false,6,2,1,0,1,true,false,3,true)!="scoped_flexible_branch_rotary_trial")throw new Exception("continuous_or_root_rotary");
        if(FlexiblePinTrialMode(false,6,2,1,0,1,true,false,6.1,true)!=null)throw new Exception("continuous_rotary_over_budget");
        if(FlexiblePinTrialMode(false,6,2,1,0,1,false,false,3,true)!=null)throw new Exception("continuous_rotary_requires_fixed_ref");
        if(FlexibleLinearTrialMode(7,2,1,1,1,true,3.0)!="scoped_flexible_branch_linear_trial")throw new Exception("linear_trial_mode");
        if(FlexibleLinearTrialMode(7,2,1,1,1,true,5.1)!=null)throw new Exception("linear_over_budget");
        if(FlexibleLinearTrialMode(7,2,1,0,1,true,3.0)!=null)throw new Exception("linear_missing_limit");
        if(FlexibleLinearTrialMode(7,2,1,1,0,true,3.0)!=null)throw new Exception("linear_missing_guide");
        if(PlaybackParts.SelectRoot(new[]{"a.sldasm","b.sldasm"},"b.sldasm")!="b.sldasm")throw new Exception("root");
    }
    static void HistoricalWriteGuardChecks() {
        // 1. ConnectionMateChanges: ValidateMateChangeEntry & VerifyLockRotationFeatureDelta
        var seen=new HashSet<int>();
        var supEntry=new Dictionary<string,object>{{"native_feature_id",10},{"name","Concentric1"},{"type",1},{"before",false},{"after",true},{"action","set_suppressed"}};
        if(ValidateMateChangeEntry(supEntry,seen,false))throw new Exception("expected_suppressed");
        Denied("CONNECTION_REFERENCE_INVALID",()=>ValidateMateChangeEntry(supEntry,seen,false));
        var lockEntry=new Dictionary<string,object>{{"native_feature_id",11},{"name","Concentric2"},{"type",1},{"before",true},{"after",false},{"action","set_lock_rotation"}};
        if(!ValidateMateChangeEntry(lockEntry,new HashSet<int>(),true))throw new Exception("expected_lock");
        Denied("CONNECTION_REFERENCE_INVALID",()=>ValidateMateChangeEntry(lockEntry,new HashSet<int>(),false));
        var badTypeLock=new Dictionary<string,object>{{"native_feature_id",12},{"name","Coincident1"},{"type",0},{"before",true},{"after",false},{"action","set_lock_rotation"}};
        Denied("CONNECTION_REFERENCE_INVALID",()=>ValidateMateChangeEntry(badTypeLock,new HashSet<int>(),true));
        if(VerifyLockRotationFeatureDelta(11,new[]{10,11},new[]{10,11})!=11)throw new Exception("unchanged_id");
        if(VerifyLockRotationFeatureDelta(11,new[]{10,11},new[]{10,42})!=42)throw new Exception("replaced_id");
        Denied("CONNECTION_CREATE_FAILED",()=>VerifyLockRotationFeatureDelta(11,new[]{10,11},new[]{10,42,43}));
        Denied("CONNECTION_CREATE_FAILED",()=>VerifyLockRotationFeatureDelta(11,new[]{10,11},new[]{11,42}));

        // 2. AssemblyCompletion: VerifyNewStudyMateMask
        var expectedMates=new Dictionary<int,bool>{{1,false},{2,true}};
        VerifyNewStudyMateMask(expectedMates,new Dictionary<int,bool>{{1,false},{2,true}},"study_created");
        Denied("STUDY_CONSTRAINT_STATE_UNVERIFIED",()=>VerifyNewStudyMateMask(expectedMates,new Dictionary<int,bool>{{1,false}},"study_created"));
        Denied("STUDY_CONSTRAINT_STATE_UNVERIFIED",()=>VerifyNewStudyMateMask(expectedMates,new Dictionary<int,bool>{{1,true},{2,true}},"study_created"));

        // 3. StudyReset: VerifyStudyResetState
        VerifyStudyResetState(0,true,true,false,4,30,1.0,4,30,1.0,"verify","ok");
        VerifyStudyResetState(0,false,false,false,4,30,1.0,4,30,1.0,"reopen","ok");
        Denied("STUDY_RESET_UNVERIFIED",()=>VerifyStudyResetState(0.1,true,true,false,4,30,1.0,4,30,1.0,"verify","nonzero"));
        Denied("STUDY_RESET_UNVERIFIED",()=>VerifyStudyResetState(0,false,true,false,4,30,1.0,4,30,1.0,"verify","inactive"));
        Denied("STUDY_RESET_UNVERIFIED",()=>VerifyStudyResetState(0,true,true,true,4,30,1.0,4,30,1.0,"verify","playing"));
        Denied("STUDY_RESET_UNVERIFIED",()=>VerifyStudyResetState(0,true,true,false,4,60,1.0,4,30,1.0,"verify","fps_changed"));

        // 4. BasicMates: ValidateBasicMatePairRules
        ValidateBasicMatePairRules("concentric",true,"a","b",false,true,true);
        ValidateBasicMatePairRules("coincident",false,"a","b",false,false,true);
        Denied("UNSUPPORTED_BASIC_MATE",()=>ValidateBasicMatePairRules("gear",false,"a","b",false,false,true));
        Denied("INVALID_MATE_OPTIONS",()=>ValidateBasicMatePairRules("coincident",true,"a","b",false,false,true));
        Denied("MATE_SAME_COMPONENT",()=>ValidateBasicMatePairRules("concentric",false,"a","a",false,false,true));
        Denied("MATE_BOTH_COMPONENTS_FIXED",()=>ValidateBasicMatePairRules("concentric",false,"a","b",true,true,true));
        Denied("MATE_REFERENCE_TYPE_MISMATCH",()=>ValidateBasicMatePairRules("concentric",false,"a","b",false,false,false));

        // 5. ExternalGearPair: ValidateExternalGearInputs
        var roles=new Dictionary<string,string>{{"input_shaft","is"},{"output_shaft","os"},{"input_gear","ig"},{"output_gear","og"},{"body","bd"}};
        var groups=new Dictionary<string,string[]>{{"input",new[]{"is","ig"}},{"output",new[]{"os","og"}}};
        ValidateExternalGearInputs(20,40,roles,groups,new[]{"bd","cov"});
        Denied("EXTERNAL_GEAR_RATIO_INVALID",()=>ValidateExternalGearInputs(0,40,roles,groups,new[]{"bd"}));
        Denied("EXTERNAL_GEAR_RATIO_INVALID",()=>ValidateExternalGearInputs(double.NaN,40,roles,groups,new[]{"bd"}));
        Denied("EXTERNAL_GEAR_REFERENCE_INVALID",()=>ValidateExternalGearInputs(20,40,roles,new Dictionary<string,string[]>{{"input",new[]{"is","ig"}},{"output",new[]{"os","ig"}}},new[]{"bd"}));
        Denied("EXTERNAL_GEAR_REFERENCE_INVALID",()=>ValidateExternalGearInputs(20,40,roles,groups,new[]{"bd","ig"}));

        // 6. AssemblyConnections: ValidateConnectionApplyAuthorization & ConnectionRigidTransform
        ValidateConnectionApplyAuthorization(true,false,false,false,false,1);
        ValidateConnectionApplyAuthorization(true,true,true,false,true,1);
        Denied("CONFIRMATION_REQUIRED",()=>ValidateConnectionApplyAuthorization(false,false,false,false,false,1));
        Denied("CONFIRMATION_REQUIRED",()=>ValidateConnectionApplyAuthorization(true,true,false,false,false,1));
        Denied("CONNECTION_REFERENCE_INVALID",()=>ValidateConnectionApplyAuthorization(true,false,true,false,false,1));
        Denied("TASK_ALREADY_EXECUTED",()=>ValidateConnectionApplyAuthorization(true,false,false,true,false,1));
        Denied("CONNECTION_SCOPE_UNSUPPORTED",()=>ValidateConnectionApplyAuthorization(true,false,false,false,true,0));
        if(!ConnectionRigidTransform(TestPose()))throw new Exception("valid_rigid");
        var reflected=TestPose();reflected[0]=-1;
        if(ConnectionRigidTransform(reflected))throw new Exception("reflected_not_rigid");
        var scaled=TestPose();scaled[0]=2;
        if(ConnectionRigidTransform(scaled))throw new Exception("scaled_not_rigid");

        // 7. MotionState: RequireFrameAlignedClock
        RequireFrameAlignedClock("s1",true,0.5,30);
        RequireFrameAlignedClock("s1",false,0.123456,30);
        Denied("ACTIVE_TIME_NOT_FRAME_ALIGNED",()=>RequireFrameAlignedClock("s1",true,0.123456,30));

        // 8. ConnectionLayers: HasIndependentPlanarGuides & HasPlanarAntiRotationGuide & FlexibleLinearTrialMode(unbounded)
        if(!HasIndependentPlanarGuides(new[]{new[]{0.0,1.0,0.0},new[]{0.0,0.0,1.0}},new[]{1.0,0.0,0.0}))throw new Exception("orthogonal_planar_guides_expected");
        if(HasIndependentPlanarGuides(new[]{new[]{0.0,1.0,0.0},new[]{0.0,-1.0,0.0}},new[]{1.0,0.0,0.0}))throw new Exception("parallel_planar_guides_rejected");
        if(HasIndependentPlanarGuides(new[]{new[]{1.0,0.0,0.0},new[]{0.0,0.0,1.0}},new[]{1.0,0.0,0.0}))throw new Exception("axial_normal_not_guide");
        if(HasIndependentPlanarGuides(new double[0][],new[]{1.0,0.0,0.0}))throw new Exception("empty_guides_rejected");
        if(!HasPlanarAntiRotationGuide(new[]{new[]{0.0,1.0,0.0}},new[]{1.0,0.0,0.0}))throw new Exception("anti_rotation_guide_expected");
        if(HasPlanarAntiRotationGuide(new[]{new[]{1.0,0.0,0.0}},new[]{1.0,0.0,0.0}))throw new Exception("axial_plane_not_anti_rotation");
        if(!HasAxialPlanarLock(new[]{new[]{1.0,0.0,0.0}},new[]{1.0,0.0,0.0}))throw new Exception("axial_planar_lock_expected");
        if(HasAxialPlanarLock(new[]{new[]{0.0,1.0,0.0}},new[]{1.0,0.0,0.0}))throw new Exception("perpendicular_plane_not_axial_lock");
        if(HasAxialPlanarLock(new double[0][],new[]{1.0,0.0,0.0}))throw new Exception("empty_planes_not_axial_lock");
        if(FlexibleLinearTrialMode(2,2,1,0,1,false,2.5,true)!="scoped_flexible_branch_linear_trial")throw new Exception("unbounded_coaxial_slider_expected");
        if(FlexibleLinearTrialMode(2,2,1,0,1,false,3.5,true)!=null)throw new Exception("unbounded_coaxial_slider_over_3mm_rejected");
        if(FlexibleLinearTrialMode(2,2,1,0,1,false,2.0,false)!=null)throw new Exception("unbounded_without_flag_rejected");
        if(FlexibleLinearTrialMode(2,2,1,0,1,true,2.5,false,true)!="scoped_flexible_branch_linear_trial")throw new Exception("unbounded_prismatic_slider_expected");
        if(FlexibleLinearTrialMode(2,2,1,0,1,true,3.5,false,true)!=null)throw new Exception("unbounded_prismatic_slider_over_3mm_rejected");
        if(!FlexibleTrialNodeBudgetAllowed(162)||!FlexibleTrialNodeBudgetAllowed(256))throw new Exception("flexible_trial_256_budget_expected");
        if(FlexibleTrialNodeBudgetAllowed(0)||FlexibleTrialNodeBudgetAllowed(257))throw new Exception("flexible_trial_budget_bounds_rejected");
        var prismAx=InferUnboundedPrismaticAxis(new[]{new[]{0.0,1.0,0.0},new[]{0.0,0.0,1.0}});
        if(prismAx==null||Math.Abs(prismAx[0]-1.0)>1e-6||Math.Abs(prismAx[1])>1e-6||Math.Abs(prismAx[2])>1e-6)throw new Exception("prismatic_axis_expected");
        var prismAx3=InferUnboundedPrismaticAxis(new[]{new[]{0.0,1.0,0.0},new[]{0.0,0.0,1.0},new[]{0.0,-1.0,0.0}});
        if(prismAx3==null||Math.Abs(prismAx3[0]-1.0)>1e-6)throw new Exception("prismatic_redundant_normal_expected");
        if(InferUnboundedPrismaticAxis(new[]{new[]{0.0,1.0,0.0},new[]{0.0,-1.0,0.0}})!=null)throw new Exception("parallel_normals_rejected");
        if(InferUnboundedPrismaticAxis(new[]{new[]{1.0,0.0,0.0},new[]{0.0,1.0,0.0},new[]{0.0,0.0,1.0}})!=null)throw new Exception("3d_locked_normals_rejected");
        if(InferUnboundedPrismaticAxis(new[]{new[]{0.0,1.0,0.0}})!=null)throw new Exception("single_normal_rejected");
        var offList=Enumerable.Range(1,18).Select(i=>Tuple.Create("sub/p-"+i,"sub","C:\\copy\\p-"+i+".SLDPRT",i%2==0,false,i==1,i%3==0)).ToList();
        var offSum=SummarizeUnsupportedHierarchyNodes(offList);
        if((int)offSum["total_offending_count"]!=18||(int)offSum["suppressed_count"]!=9||(int)offSum["virtual_count"]!=1||(int)offSum["unresolved_model_count"]!=6||!(bool)offSum["truncated"]||(bool)offSum["skipped_silently"]||((object[])offSum["examples"]).Length!=16||!((string)offSum["message"]).Contains("sub/p-1(virtual)"))throw new Exception("unsupported_hierarchy_summary_expected");
        if(FlexiblePinTrialMode(false,2,2,1,0,1,false,false,3.0,false,true)!="scoped_flexible_branch_rotary_trial")throw new Exception("datum_grounded_rotary_swivel_expected");
        if(FlexiblePinTrialMode(false,2,2,1,0,1,false,false,7.0,false,true)!=null)throw new Exception("datum_grounded_rotary_over_6deg_rejected");
        if(FlexiblePinTrialMode(false,2,2,1,0,1,false,false,3.0,false,false)!=null)throw new Exception("ungrounded_rotary_without_flag_rejected");

        // 9. TrajectoryInterference: EvaluateTrajectoryInterference
        var basePairs=new Dictionary<string,double>{{"bolt|plate",1.5}};
        var cleanFrames=new[]{
            new KeyValuePair<int,Dictionary<string,double>>(0,new Dictionary<string,double>{{"bolt|plate",1.5}}),
            new KeyValuePair<int,Dictionary<string,double>>(30,new Dictionary<string,double>{{"bolt|plate",1.505}})
        };
        var cleanReport=EvaluateTrajectoryInterference(basePairs,cleanFrames,0.01);
        if((string)cleanReport["status"]!="pass_no_new_or_increased_clash"||(bool)cleanReport["clash_detected"]||(int)cleanReport["new_or_increased_count"]!=0)throw new Exception("clean_interference_expected");
        var clashFrames=new[]{
            new KeyValuePair<int,Dictionary<string,double>>(0,new Dictionary<string,double>{{"bolt|plate",1.5}}),
            new KeyValuePair<int,Dictionary<string,double>>(15,new Dictionary<string,double>{{"bolt|plate",2.0},{"arm|frame",0.25}})
        };
        var clashReport=EvaluateTrajectoryInterference(basePairs,clashFrames,0.01);
        if((string)clashReport["status"]!="clash_detected"||!(bool)clashReport["clash_detected"]||(int)clashReport["new_or_increased_count"]!=2)throw new Exception("clash_detection_expected");
        Denied("INVALID_INTERFERENCE_INPUT",()=>EvaluateTrajectoryInterference(basePairs,cleanFrames,-0.1));

        // 10. First-clash bisection & safe travel summary
        if(HasNewOrIncreasedInterference(basePairs,new Dictionary<string,double>{{"bolt|plate",1.505}},0.01))throw new Exception("sub_threshold_not_clash");
        if(!HasNewOrIncreasedInterference(basePairs,new Dictionary<string,double>{{"bolt|plate",1.55}},0.01))throw new Exception("increased_clash_expected");
        if(NextFirstClashBisectionFrame(0,15)!=7)throw new Exception("bisection_mid_expected");
        if(NextFirstClashBisectionFrame(4,5)!=-1)throw new Exception("bisection_converged_expected");
        if(NextFirstClashBisectionFrame(5,5)!=-1)throw new Exception("bisection_invalid_bracket");
        var times31=Enumerable.Range(0,31).Select(i=>i/30.0).ToArray();
        var fcClean=SummarizeFirstClash(31,30,-1,false,times31,3.0,"mm",0,null,null);
        if((bool)fcClean["clash_detected"]||Math.Abs(Convert.ToDouble(fcClean["safe_travel_before_first_clash"])-3.0)>1e-6)throw new Exception("clean_safe_travel_expected");
        var fcHit=SummarizeFirstClash(31,4,5,true,times31,3.0,"mm",4,new object[]{new{pair="a|b",volume_mm3=0.5}},new object[0]);
        if(!(bool)fcHit["clash_detected"]||(int)fcHit["first_clash_frame"]!=5||(int)fcHit["last_clean_frame"]!=4||!(bool)fcHit["bisection_converged"]||Math.Abs(Convert.ToDouble(fcHit["safe_travel_before_first_clash"])-0.4)>1e-6||Math.Abs(Convert.ToDouble(fcHit["first_clash_travel"])-0.5)>1e-6)throw new Exception("first_clash_summary_expected");
        Denied("INVALID_INTERFERENCE_INPUT",()=>SummarizeFirstClash(31,5,5,true,times31,3.0,"mm",1,null,null));

        // 11. Stop-frame observation & clash component extraction (v0.6.2 Findings B/C/D-3)
        var clashCur=new Dictionary<string,double>{{"bolt|plate",1.55},{"arm|frame",0.3},{"tiny|base",0.002}};
        var clashNames=ExtractClashComponentNames(basePairs,clashCur,0.01,6);
        if(clashNames.Length!=4||!clashNames.Contains("bolt")||!clashNames.Contains("plate")||!clashNames.Contains("arm")||!clashNames.Contains("frame")||clashNames.Contains("tiny"))
            throw new Exception("extract_clash_names_expected");
        var p0=new Dictionary<string,double[]>{
            {"driver-1",new[]{1.0,0,0,0,1,0,0,0,1,0,0,0,1,0,0,0}},
            {"base-1",new[]{1.0,0,0,0,1,0,0,0,1,0,0,0,1,0,0,0}},
            {"follower-1",new[]{1.0,0,0,0,1,0,0,0,1,0,0,0,1,0,0,0}}
        };
        var pL=new Dictionary<string,double[]>{
            {"driver-1",new[]{1.0,0,0,0,1,0,0,0,1,0,0,-0.000533,1,0,0,0}},
            {"base-1",new[]{1.0,0,0,0,1,0,0,0,1,0,0,0,1,0,0,0}},
            {"follower-1",new[]{1.0,0,0,0,1,0,0,0,1,0,0,-0.0002,1,0,0,0}}
        };
        var stopRoles=new Dictionary<string,bool>{{"driver-1",false},{"base-1",true},{"follower-1",false}};
        var stopMates=new object[]{
            new{name="OKMate",native_feature_id=1,error=0,warning=false},
            new{name="WarnMate",native_feature_id=2,error=0,warning=true},
            new{name="ErrMate",native_feature_id=3,error=1,warning=false}
        };
        var stopInterf=new Dictionary<string,object>{{"clash_detected_at_stop",true},{"new_count",1}};
        var obs=BuildStopFrameObservation(p0,pL,stopRoles,"driver-1","base-1","linear",-0.533,"mm",16,0.533333,31,stopMates,stopInterf);
        var dc=(Dictionary<string,object>)obs["driven_component"];
        if((int)obs["last_solved_frame"]!=16||(int)obs["expected_frames"]!=31||Math.Abs(Convert.ToDouble(dc["translation_mm"])-0.533)>1e-5||Math.Abs(Convert.ToDouble(dc["signed_travel"])-(-0.533))>1e-5)
            throw new Exception("stop_obs_driven_expected");
        var top=(Dictionary<string,object>[])obs["top_moving_components"];
        if(top.Length!=2||(string)top[0]["instance"]!="driver-1"||(string)top[1]["instance"]!="follower-1")
            throw new Exception("stop_obs_top_moving_expected");
        var mh=(Dictionary<string,object>)obs["stop_frame_mate_health"];
        if((int)mh["checked_mate_count"]!=3||(int)mh["error_count"]!=1||(int)mh["warning_count"]!=1||((object[])mh["issues"]).Length!=2)
            throw new Exception("stop_obs_mate_health_expected");
        if((bool)obs["native_solver_stop_reason_api_available"]||!(bool)obs["cross_run_stop_point_variance_possible"])
            throw new Exception("stop_obs_honesty_flags_expected");

        // 12. v0.6.3 regression: Exception.Data must never hold non-serializable anonymous types
        var incFault=new CadFault("MOTION_RESULTS_INCOMPLETE","incomplete",new{time_axis=new{expected_count=31,actual_count=13}});
        var srcTimes=new[]{0.0,0.1,0.2};
        AttachIncompleteNativeTimes(incFault,srcTimes);
        srcTimes[1]=9.9;
        var attached=incFault.Data["incomplete_native_times"] as double[];
        if(attached==null||attached.Length!=3||Math.Abs(attached[1]-0.1)>1e-9)
            throw new Exception("attach_incomplete_times_clone_expected");
        var nanObs=BuildStopFrameObservation(p0,pL,stopRoles,"driver-1","base-1","linear",double.NaN,"mm",16,double.PositiveInfinity,31,stopMates,stopInterf);
        var nanDc=(Dictionary<string,object>)nanObs["driven_component"];
        if(nanObs["last_solved_time_s"]!=null||nanDc["signed_travel"]!=null)
            throw new Exception("stop_obs_nan_sanitized_expected");
    }
    public static int Main() {
        Console.OutputEncoding=new System.Text.UTF8Encoding(false);
        ComponentSetupChecks();LoopProbeChecks();MultiDriveReplayChecks();HistoricalWriteGuardChecks();
        Console.WriteLine("assembly-write-evidence-ok");return 0;
    }
}
