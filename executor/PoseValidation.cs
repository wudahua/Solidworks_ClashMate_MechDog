using System;
using System.Collections.Generic;
using System.Linq;

public static class PoseValidation {
    public const double TranslationToleranceM=1e-7;
    public const double RotationToleranceRad=1e-6;
    public const double ConnectionTrialTranslationLimitM=.005;
    public const double ConnectionTrialRotationLimitRad=Math.PI/180;
    public static double TranslationDistance(double[] a,double[] b) {
        return Math.Sqrt(Enumerable.Range(9,3).Sum(i=>Math.Pow(a[i]-b[i],2)));
    }
    public static double RotationDistance(double[] a,double[] b) {
        // For rigid rotations ||R1-R2||F = 2*sqrt(2)*sin(angle/2).
        // This avoids acos(trace) losing precision for near-identical rotations.
        return 2*Math.Asin(Math.Min(1,Math.Sqrt(Enumerable.Range(0,9).Sum(i=>Math.Pow(a[i]-b[i],2))/8)));
    }
    public static bool Matches(double[] a,double[] b) {
        if(a==null||b==null||a.Length<12||b.Length<12||a.Concat(b).Any(v=>double.IsNaN(v)||double.IsInfinity(v)))return false;
        return TranslationDistance(a,b)<=TranslationToleranceM&&RotationDistance(a,b)<=RotationToleranceRad;
    }

    public static object ConnectionTrialBudgetFailure(Dictionary<string,double[]> before,Dictionary<string,double[]> after,string componentId,double[] target) {
        var missing=before.Keys.Except(after.Keys).OrderBy(k=>k,StringComparer.Ordinal).ToArray();
        var added=after.Keys.Except(before.Keys).OrderBy(k=>k,StringComparer.Ordinal).ToArray();
        var exceeded=before.Where(p=>after.ContainsKey(p.Key)).Select(p=>new{
            component_id=p.Key,translation_m=TranslationDistance(p.Value,after[p.Key]),rotation_rad=RotationDistance(p.Value,after[p.Key])
        }).Where(p=>p.translation_m>ConnectionTrialTranslationLimitM||p.rotation_rad>ConnectionTrialRotationLimitRad)
          .OrderByDescending(p=>Math.Max(p.translation_m/ConnectionTrialTranslationLimitM,p.rotation_rad/ConnectionTrialRotationLimitRad))
          .ThenBy(p=>p.component_id,StringComparer.Ordinal).ToArray();
        if(missing.Length==0&&added.Length==0&&exceeded.Length==0)return null;
        var initial=before[componentId];
        double[] observed;
        after.TryGetValue(componentId,out observed);
        return new{
            reason="connection_trial_observed_pose_budget_failed",stage="after_native_trial_rebuild",component_id=componentId,
            requested=new{translation_delta_mm=target.Skip(9).Take(3).Zip(initial.Skip(9).Take(3),(b,a)=>(b-a)*1000).ToArray(),
                translation_mm=TranslationDistance(initial,target)*1000,rotation_deg=RotationDistance(initial,target)*180/Math.PI},
            observed_target_component=observed==null?null:new{translation_mm=TranslationDistance(initial,observed)*1000,rotation_deg=RotationDistance(initial,observed)*180/Math.PI},
            maximum_allowed_translation_mm=ConnectionTrialTranslationLimitM*1000,maximum_allowed_rotation_deg=1,
            before_component_count=before.Count,after_component_count=after.Count,
            missing_component_count=missing.Length,added_component_count=added.Length,
            missing_component_ids=missing.Take(8).ToArray(),added_component_ids=added.Take(8).ToArray(),
            exceeded_component_count=exceeded.Length,
            exceeded_components=exceeded.Take(8).Select(p=>new{p.component_id,translation_mm=p.translation_m*1000,rotation_deg=p.rotation_rad*180/Math.PI,
                translation_exceeded=p.translation_m>ConnectionTrialTranslationLimitM,rotation_exceeded=p.rotation_rad>ConnectionTrialRotationLimitRad}).ToArray()
        };
    }
}
