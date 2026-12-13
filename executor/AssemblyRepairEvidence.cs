using System;
using System.Collections.Generic;
using System.Linq;
using System.Web.Script.Serialization;

internal class AssemblyRepairEvidence {
    public Dictionary<string,double[]> Poses;
    public Dictionary<string,string> Parts;
    public Dictionary<string,string> ObservedPaths;
    internal static string InventoryPath(IEnumerable<string> files,string observed) {
        // Use the same unique absolute Windows path as the import and part guards.
        var matches=files.Where(p=>!String.IsNullOrEmpty(p)&&String.Equals(p,observed,StringComparison.OrdinalIgnoreCase)).Take(2).ToArray();
        if(matches.Length!=1)throw new CadFault("ASSEMBLY_REPAIR_SCOPE_UNVERIFIED","组件路径不能唯一匹配隔离文件清单。",new{reason="ambiguous_part_inventory"});
        return matches[0];
    }
    public Dictionary<int,string> Mates;
    public Dictionary<int,string> Mirrors;
    public string[] PatternOccurrences;
    public string MateParameters;
    public string StudyClocks;
    public bool SuppressionOnly;

    // Only an inactive animation in the model tab can retain a non-zero clock.
    // The transaction compares the exact saved clocks through reopen.
    internal static bool EligibleClock(int type,double time,double duration,int fps,bool modelTab,bool suppressionOnly) {
        if(Math.Abs(time)<1e-8)return true;
        return suppressionOnly&&modelTab&&type==1&&fps>0&&time>0&&time<=duration+1e-8&&!double.IsInfinity(duration);
    }

    static T[] Changed<T,V>(Dictionary<T,V> a,Dictionary<T,V> b,Func<V,V,bool> equal) {
        return a.Keys.Union(b.Keys).Where(k=>!a.ContainsKey(k)||!b.ContainsKey(k)||!equal(a[k],b[k])).ToArray();
    }

    static object RowDifferences(string before,string after,string key) {
        var json=new JavaScriptSerializer{MaxJsonLength=Int32.MaxValue,RecursionLimit=256};
        Func<string,Dictionary<string,string>> index=text=>json.Deserialize<Dictionary<string,object>[]>(text)
            .ToDictionary(row=>Convert.ToString(row[key]),row=>json.Serialize(row),StringComparer.Ordinal);
        var a=index(before);var b=index(after);
        var changes=Changed(a,b,(x,y)=>x==y);
        return new {count=changes.Length,rows=changes.Take(40).Select(id=>new {id,
            change=!a.ContainsKey(id)?"added":!b.ContainsKey(id)?"removed":"modified",
            fields=a.ContainsKey(id)&&b.ContainsKey(id)?ConnectionSignatureDiff.Fields(a[id],b[id]):new string[0]}).ToArray()};
    }

    public void Verify(AssemblyRepairEvidence after,Dictionary<int,string> expectedIds,
            string expectedParameters,int[] removed,bool independent,string stage) {
        var parts=Changed(Parts,after.Parts,(a,b)=>a==b);
        var mates=Changed(expectedIds,after.Mates,(a,b)=>a==b);
        var mirrors=Changed(Mirrors.Where(p=>!removed.Contains(p.Key)).ToDictionary(p=>p.Key,p=>p.Value),
                           after.Mirrors,(a,b)=>a==b);
        var poses=Changed(Poses,after.Poses,PoseValidation.Matches);
        var expectedPattern=independent?new string[0]:PatternOccurrences;
        var checks=new Dictionary<string,bool>{{"parts",parts.Length==0},{"mates",mates.Length==0},
            {"mirrors",mirrors.Length==0},{"study_clocks",StudyClocks==after.StudyClocks},
            {"mate_parameters",expectedParameters==after.MateParameters},{"pattern",expectedPattern.SequenceEqual(after.PatternOccurrences)},
            {"poses",poses.Length==0}};
        if(checks.Values.All(v=>v))return;
        throw new CadFault("ASSEMBLY_REPAIR_SCOPE_UNVERIFIED","装配改造前后状态核对失败。",new {
            reason="assembly_repair_changed_unapproved_state",stage,passed=checks,
            part_difference=parts.Take(40).ToArray(),mirror_difference=mirrors.Take(40).ToArray(),
            mate_inventory_difference=mates.Take(40).Select(id=>new{id,expected=expectedIds.ContainsKey(id)?expectedIds[id]:null,
                observed=after.Mates.ContainsKey(id)?after.Mates[id]:null}).ToArray(),
            mate_parameter_difference=checks["mate_parameters"]?null:RowDifferences(expectedParameters,after.MateParameters,"id"),
            study_clock_difference=checks["study_clocks"]?null:RowDifferences(StudyClocks,after.StudyClocks,"name"),
            pattern_difference=new {missing=expectedPattern.Except(after.PatternOccurrences).Take(40).ToArray(),
                added=after.PatternOccurrences.Except(expectedPattern).Take(40).ToArray()},
            pose_difference=poses.Take(10).Select(name=>new{instance=name,
                missing=!after.Poses.ContainsKey(name),added=!Poses.ContainsKey(name),
                translation_m=Poses.ContainsKey(name)&&after.Poses.ContainsKey(name)?(double?)PoseValidation.TranslationDistance(Poses[name],after.Poses[name]):null,
                rotation_rad=Poses.ContainsKey(name)&&after.Poses.ContainsKey(name)?(double?)PoseValidation.RotationDistance(Poses[name],after.Poses[name]):null}).ToArray()
        });
    }
}
