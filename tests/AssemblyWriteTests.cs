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
        if(PlaybackParts.SelectRoot(new[]{"a.sldasm","b.sldasm"},"b.sldasm")!="b.sldasm")throw new Exception("root");
    }
    public static int Main() {
        Console.OutputEncoding=new System.Text.UTF8Encoding(false);
        ComponentSetupChecks();LoopProbeChecks();MultiDriveReplayChecks();
        Console.WriteLine("assembly-write-evidence-ok");return 0;
    }
}
