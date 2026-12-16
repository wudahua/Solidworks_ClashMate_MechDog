using System;
using System.Linq;
using System.Collections.Generic;
using System.Web.Script.Serialization;

// Pure admission/readback guard. This class never accesses CAD or authorizes a write.
public sealed class InitialTranslationGuard {
    public readonly Dictionary<string,double[]> Before=new Dictionary<string,double[]>(),After=new Dictionary<string,double[]>();
    public readonly Dictionary<string,bool> Fixed=new Dictionary<string,bool>();
    public double Budget,Maximum,Rotation,Material;public bool RequiresConfirmation,Planar;
    static double[] Rotate(double[] a,double angle,double[] p) {
        double c=Math.Cos(angle),s=Math.Sin(angle),d=Enumerable.Range(0,3).Sum(i=>a[i]*p[i]);
        return Enumerable.Range(0,3).Select(i=>c*p[i]+s*(a[(i+1)%3]*p[(i+2)%3]-a[(i+2)%3]*p[(i+1)%3])+(1-c)*a[i]*d).ToArray();
    }
    static double CheckBox(double[] box,double[] b,double[] axis,double angle,double[] delta) {
        double peak=0;
        for(int mask=0;mask<8;mask++) {
            var p=Enumerable.Range(0,3).Select(i=>box[i+(((mask>>i)&1)*3)]-b[9+i]).ToArray();
            var q=Rotate(axis,angle,p);
            peak=Math.Max(peak,Math.Sqrt(Enumerable.Range(0,3).Sum(i=>Math.Pow(q[i]-p[i]+delta[i],2))));
        }
        if(Double.IsNaN(peak)||peak>2e-5)throw new ArgumentException("planar_material_budget_exceeded");
        return peak;
    }
    static double Number(object x) {
        if(x is bool||!(x is double||x is int||x is long||x is decimal))throw new ArgumentException("initial_translation_number_invalid");
        double d=Convert.ToDouble(x);if(double.IsNaN(d)||double.IsInfinity(d))throw new ArgumentException("initial_translation_number_invalid");return d;
    }
    static double[] Array(object value,int count) {
        var a=value as System.Collections.IEnumerable;if(a==null||value is string)throw new ArgumentException("initial_translation_array_invalid");
        var list=new List<double>();foreach(object x in a)list.Add(Number(x));
        if(list.Count!=count)throw new ArgumentException("initial_translation_array_invalid");return list.ToArray();
    }
    static bool Same(double[] a,double[] b,double translationTolerance) {
        return a!=null&&b!=null&&a.Length==16&&b.Length==16&&Enumerable.Range(0,16).All(i=>Math.Abs(a[i]-b[i])<=(i>=9&&i<12?translationTolerance:1e-12));
    }
    public static InitialTranslationGuard Read(string json,Dictionary<string,double[]> current,Dictionary<string,bool> flags,Dictionary<string,string> names,Dictionary<string,double[]> boxes=null) {
        var serializer=new JavaScriptSerializer();serializer.MaxJsonLength=int.MaxValue;
        var data=serializer.Deserialize<Dictionary<string,object>>(json);var result=new InitialTranslationGuard();
        result.Planar=(string)data["mode"]=="bounded_planar";
        var axis=result.Planar?Array(data["rotation_axis"],3):null;
        if(result.Planar&&(Math.Abs(axis.Sum(x=>x*x)-1)>1e-12||Math.Abs(Number(data["rotation_budget_rad"])-Math.PI/18000)>1e-15||Number(data["material_budget_m"])!=2e-5))
            throw new ArgumentException("planar_axis_or_budget_invalid");
        if(!result.Planar&&((string)data["mode"]!="explicit_zero_mate_translation_only"||Number(data["maximum_rotation_rad"])!=0)||
            !(data["native_pose_verified"] is bool)|| (bool)data["native_pose_verified"]||
            !(data["coaxial_tolerance_relaxed"] is bool)||(bool)data["coaxial_tolerance_relaxed"])
            throw new ArgumentException("initial_translation_prediction_invalid");
        result.Budget=Number(data["translation_budget_m"]);
        if(result.Budget<=0||result.Budget>1e-5)throw new ArgumentException("initial_translation_budget_invalid");
        var entries=serializer.Deserialize<List<Dictionary<string,object>>>(serializer.Serialize(data["entries"]));
        if(entries.Count<1||entries.Count>128||current.Count!=entries.Count||flags.Count!=current.Count||names.Count!=current.Count||!flags.Values.Any(v=>v))throw new ArgumentException("initial_translation_inventory_invalid");
        foreach(var entry in entries) {
            string cid=(string)entry["component_id"];double[] before=Array(entry["before"],16),after=Array(entry["after"],16),delta=Array(entry["delta_m"],3);
            if(!current.ContainsKey(cid)||!flags.ContainsKey(cid)||!names.ContainsKey(cid)||names[cid]!=(string)entry["instance"]||result.Before.ContainsKey(cid)||
                !(entry["fixed"] is bool)||(bool)entry["fixed"]!=flags[cid]||!Same(before,current[cid],1e-12))throw new ArgumentException("initial_translation_before_state_mismatch");
            double angle=result.Planar?Number(entry["angle_rad"]):0;
            if(result.Planar) {
                if(Math.Abs(angle)>Math.PI/18000||flags[cid]&&angle!=0)throw new ArgumentException("planar_angle_budget_exceeded");
                for(int row=0;row<3;row++) {
                    var expected=Rotate(axis,angle,before.Skip(row*3).Take(3).ToArray());
                    if(Enumerable.Range(0,3).Any(i=>Math.Abs(expected[i]-after[3*row+i])>1e-12))throw new ArgumentException("planar_rotation_mismatch");
                }
                var box=Array(entry["box_before_m"],6);
                if(boxes==null||!boxes.ContainsKey(cid)||boxes[cid]==null||boxes[cid].Length!=6||
                    Enumerable.Range(0,6).Any(i=>!(Math.Abs(box[i]-boxes[cid][i])<=1e-9)||i<3&&box[i]>box[i+3]))
                    throw new ArgumentException("planar_box_mismatch");
                double bound=CheckBox(box,before,axis,angle,delta);
                if(Math.Abs(bound-Number(entry["material_bound_m"]))>1e-12)throw new ArgumentException("planar_material_bound_mismatch");
                result.Material=Math.Max(result.Material,bound);
                result.Rotation=Math.Max(result.Rotation,Math.Abs(angle));
            }
            for(int i=0;i<16;i++)if(i<9&&angle==0||i>=12)if(after[i]!=before[i])throw new ArgumentException("initial_translation_rotation_or_scale_changed");
            for(int i=0;i<3;i++)if(Math.Abs((after[9+i]-before[9+i])-delta[i])>1e-12||flags[cid]&&(delta[i]!=0||after[9+i]!=before[9+i]))throw new ArgumentException("initial_translation_delta_or_fixed_mismatch");
            double distance=Math.Sqrt(delta.Sum(x=>x*x));if(distance>result.Budget+1e-15)throw new ArgumentException("initial_translation_budget_exceeded");
            result.Maximum=Math.Max(result.Maximum,distance);result.Before.Add(cid,before);result.After.Add(cid,after);result.Fixed.Add(cid,flags[cid]);
        }
        result.RequiresConfirmation=result.Maximum>0||result.Rotation>0;
        if(result.Planar&&(Math.Abs(Number(data["maximum_material_bound_m"])-result.Material)>1e-12||Math.Abs(Number(data["maximum_rotation_rad"])-result.Rotation)>1e-12))
            throw new ArgumentException("planar_summary_mismatch");
        if(!(data["requires_alignment_confirmation"] is bool)||(bool)data["requires_alignment_confirmation"]!=result.RequiresConfirmation||Math.Abs(Number(data["maximum_translation_m"])-result.Maximum)>1e-12)
            throw new ArgumentException("initial_translation_summary_mismatch");
        return result;
    }
    public void RequireAfter(Dictionary<string,double[]> actual,Dictionary<string,bool> flags) {
        if(actual.Count!=After.Count||flags.Count!=Fixed.Count||After.Any(p=>!actual.ContainsKey(p.Key)||!Same(p.Value,actual[p.Key],1e-9))||Fixed.Any(p=>!flags.ContainsKey(p.Key)||p.Value!=flags[p.Key]))
            throw new ArgumentException("initial_translation_native_readback_mismatch");
        foreach(var p in actual) {
            double distance=Math.Sqrt(Enumerable.Range(9,3).Sum(i=>(p.Value[i]-Before[p.Key][i])*(p.Value[i]-Before[p.Key][i])));
            if(distance>Budget+1e-15||Fixed[p.Key]&&distance>1e-12)throw new ArgumentException("initial_translation_native_budget_or_fixed_mismatch");
        }
    }
}
