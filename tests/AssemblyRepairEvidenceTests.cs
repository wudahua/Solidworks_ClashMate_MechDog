using System;
using System.Collections.Generic;
using System.Text;
using System.Web.Script.Serialization;

class AssemblyRepairEvidenceTests {
    static AssemblyRepairEvidence Sample() {
        return new AssemblyRepairEvidence {
            Parts=new Dictionary<string,string>{{"jaw","base"}},Mates=new Dictionary<int,string>{{4,"joint"}},
            Mirrors=new Dictionary<int,string>{{6,"mirror"}},PatternOccurrences=new[]{"peer"},
            MateParameters="[{\"id\":4,\"lock_rotation\":false}]",StudyClocks="[{\"name\":\"A\",\"time_s\":0}]",
            Poses=new Dictionary<string,double[]>{{"jaw",new double[]{1,0,0,0,1,0,0,0,1,0,0,0}}}
        };
    }
    static void Main() {
        Console.OutputEncoding=new UTF8Encoding(false);
        if(!AssemblyRepairEvidence.EligibleClock(1,9.1,9.1,8,true,true)||
           !AssemblyRepairEvidence.EligibleClock(4,0,1,30,false,false)||
           AssemblyRepairEvidence.EligibleClock(1,9.1,9.1,8,false,true)||
           AssemblyRepairEvidence.EligibleClock(1,9.1,9.1,8,true,false)||
           AssemblyRepairEvidence.EligibleClock(4,9.1,9.1,8,true,true)||
           AssemblyRepairEvidence.EligibleClock(1,9.2,9.1,8,true,true)||
           AssemblyRepairEvidence.EligibleClock(1,double.NaN,9.1,8,true,true))
            throw new Exception("unexpected historical study admission");
        var before=Sample();var after=Sample();
        var axis=new double[]{0,.6,.8};
        if(LoopPlan.CircleAlignment(axis,axis)!=0||
           LoopPlan.CircleAlignment(axis,new double[]{0,-.6,-.8})!=1||
           LoopPlan.CircleAlignment(new double[]{.000009,.6,.8},axis)!=0)
            throw new Exception("circle orientation inverted");
        foreach(var invalid in new[]{null,new double[0],new double[3],new double[]{0,1.2,1.6},
                new double[]{double.NaN,.6,.8},new double[]{double.PositiveInfinity,0,0},
                new double[]{.000011,.6,.8},new double[]{1,0,0}})
            if(LoopPlan.CircleAlignment(axis,invalid)!=-1||LoopPlan.CircleAlignment(invalid,axis)!=-1)
                throw new Exception("unverified circle orientation accepted");
        const string part=@"C:\copy\gear.sldprt";
        if(AssemblyRepairEvidence.InventoryPath(new[]{part},@"C:\copy\gear.SLDPRT")!=part)
            throw new Exception("part extension case was not resolved");
        foreach(var files in new[]{new[]{@"C:\other\gear.sldprt"},new[]{part,@"C:\copy\gear.SLDPRT"}}) {
            try {AssemblyRepairEvidence.InventoryPath(files,part);}
            catch(CadFault e){if(e.Code=="ASSEMBLY_REPAIR_SCOPE_UNVERIFIED")continue;throw;}
            throw new Exception("outside or ambiguous part accepted");
        }
        var probe=new LoopPlan{Signature="before",Initial=before,Files=new Dictionary<string,string>(),
            References=new Dictionary<int,string[]>{{1,new[]{"a","b"}},{2,new[]{"c","d"}}},
            Changes=new List<Dictionary<string,object>>{
                new Dictionary<string,object>{{"native_feature_id",1}},
                new Dictionary<string,object>{{"native_feature_id",2}}}};
        var replacement=probe.Replacement(2,"after");
        if(probe.Replace||probe.Changes.Count!=2||probe.Signature!="before"||!replacement.Replace||
            replacement.Changes.Count!=1||(int)replacement.Changes[0]["native_feature_id"]!=2||
            replacement.Signature!="after")throw new Exception("probe modified by replacement proposal");
        bool refused=false;
        try {replacement.Replacement(2,"again");}catch(InvalidOperationException){refused=true;}
        if(!refused)throw new Exception("replacement allowed another transition");
        before.Verify(after,before.Mates,before.MateParameters,new int[0],false,"before_apply");
        // Authorized replacement IDs and independent mirrors must compare to the approved result.
        after.Mates.Clear();after.Mates[5]="joint";after.Mirrors.Clear();after.PatternOccurrences=new string[0];
        after.MateParameters="[{\"id\":5,\"lock_rotation\":true}]";
        before.Verify(after,after.Mates,after.MateParameters,new[]{6},true,"after_reopen");
        after.StudyClocks="[{\"name\":\"A\",\"time_s\":1}]";after.Poses["jaw"][9]=.002;after.Parts["jaw"]="other";
        try {before.Verify(after,before.Mates,before.MateParameters,new int[0],false,"after_save");}
        catch(CadFault e) {
            var json=new JavaScriptSerializer();var data=json.Serialize(e.Diagnostics);
            foreach(var check in new[]{"parts","mates","mirrors","study_clocks","mate_parameters","pattern","poses"})
                if(!data.Contains("\""+check+"\":false"))throw new Exception(check);
            if(e.Code!="ASSEMBLY_REPAIR_SCOPE_UNVERIFIED"||!data.Contains("after_save")||
                !data.Contains("time_s")||!data.Contains("0.002"))throw new Exception(data);
            return;
        }
        throw new Exception("Repair state drift passed");
    }
}
