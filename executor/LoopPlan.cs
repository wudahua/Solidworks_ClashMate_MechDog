using System;
using System.Collections.Generic;
using System.Linq;

internal sealed class LoopPlan {
    public string Model,Signature,Health,PatternSignature;
    public AssemblyRepairEvidence Initial;
    public Dictionary<string,string> Files;
    public List<Dictionary<string,object>> Changes;
    public Dictionary<int,string[]> References;
    public bool Replace {get;private set;}

    // Preserve the orientation of the two actual edges after the rebuild.
    public static int CircleAlignment(double[] a,double[] b) {
        foreach(var v in new[]{a,b})
            if(v==null||v.Length!=3||v.Any(x=>double.IsNaN(x)||double.IsInfinity(x))||
               Math.Abs(Math.Sqrt(v.Sum(x=>x*x))-1)>1e-6)return -1;
        var dot=a.Zip(b,(x,y)=>x*y).Sum();
        var x0=a[1]*b[2]-a[2]*b[1];
        var x1=a[2]*b[0]-a[0]*b[2];
        var x2=a[0]*b[1]-a[1]*b[0];
        if(Math.Atan2(Math.Sqrt(x0*x0+x1*x1+x2*x2),Math.Abs(dot))>1e-5)return -1;
        return dot>0?0:1;
    }

    public LoopPlan Replacement(int id,string signature) {
        if(Replace||String.IsNullOrEmpty(signature)||!References.ContainsKey(id))
            throw new InvalidOperationException("invalid_loop_transition");
        var change=Changes.Single(c=>(int)c["native_feature_id"]==id);
        return new LoopPlan{
            Model=Model,Initial=Initial,Health=Health,PatternSignature=PatternSignature,
            Files=new Dictionary<string,string>(Files),References=References,Signature=signature,Replace=true,
            Changes=new List<Dictionary<string,object>>{new Dictionary<string,object>(change)}};
    }
}
