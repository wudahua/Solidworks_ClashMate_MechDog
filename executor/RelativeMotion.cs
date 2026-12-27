using System;
using System.Linq;
using System.Collections.Generic;

// Rigid component poses in SOLIDWORKS ArrayData convention (row basis vectors).
// Every sample is transformed into the supplied reference component's own frame.
public static class RelativeMotion {
    public static double[] Identity(){return new[]{1.0,0,0,0,1,0,0,0,1,0,0,0,1,0,0,0};}
    static void Pose(double[] p){if(p==null||p.Length<12||p.Any(v=>double.IsNaN(v)||double.IsInfinity(v))||(p.Length>12&&Math.Abs(p[12]-1)>1e-8))throw new ArgumentException("RELATIVE_POSE_INVALID_OR_SCALED");for(int r=0;r<3;r++)for(int c=0;c<3;c++)if(Math.Abs(Enumerable.Range(0,3).Sum(k=>p[3*r+k]*p[3*c+k])-(r==c?1:0))>1e-6)throw new ArgumentException("RELATIVE_POSE_NOT_RIGID");}
    public static double[] Vector(double[] p,double[] v){Pose(p);return Enumerable.Range(0,3).Select(j=>Enumerable.Range(0,3).Sum(k=>v[k]*p[3*k+j])).ToArray();}
    public static double[] InverseVector(double[] p,double[] v){Pose(p);return Enumerable.Range(0,3).Select(j=>Enumerable.Range(0,3).Sum(k=>v[k]*p[3*j+k])).ToArray();}
    public static double[] Unit(double[] v){if(v==null||v.Length!=3||v.Any(x=>double.IsNaN(x)||double.IsInfinity(x)))throw new ArgumentException("INVALID_MOTION_AXIS");double n=Math.Sqrt(v.Sum(x=>x*x));if(n<1e-12)throw new ArgumentException("INVALID_MOTION_AXIS");return v.Select(x=>x/n).ToArray();}
    public static double[] InReference(double[] moving,double[] reference,double[] point) {
        Pose(moving);Pose(reference);if(point==null||point.Length!=3||point.Any(v=>double.IsNaN(v)||double.IsInfinity(v)))throw new ArgumentException("INVALID_MOTION_POINT");
        var p=Identity();for(int r=0;r<3;r++)for(int c=0;c<3;c++)p[3*r+c]=Enumerable.Range(0,3).Sum(k=>moving[3*r+k]*reference[3*c+k]);
        var offset=Vector(moving,point).Select((v,j)=>v+moving[9+j]-reference[9+j]).ToArray();var q=InverseVector(reference,offset);for(int j=0;j<3;j++)p[9+j]=q[j];return p;
    }
    public static double[][] Samples(double[][] moving,double[][] reference,double[] point) {
        if(moving==null||moving.Length<2||reference!=null&&reference.Length!=moving.Length)throw new ArgumentException("RELATIVE_SAMPLE_SCOPE_MISMATCH");
        return moving.Select((p,i)=>InReference(p,reference==null?Identity():reference[i],point)).ToArray();
    }
    // An on-axis measurement is useful even when the joint must not spin.
    public sealed class LinearGuide {
        public readonly double[] Point;
        public readonly int Feature;
        public readonly int? RootAntiRotation;
        public readonly string SpinBasis;
        public bool AllowsSpin {get{return SpinBasis=="unlocked_concentric";}}
        public LinearGuide(double[] point,int feature,bool unlocked,bool otherConstraint,int? rootAntiRotation) {
            Point=point;Feature=feature;RootAntiRotation=rootAntiRotation;
            SpinBasis=rootAntiRotation.HasValue?"parallel_to_assembly_datum":
                !unlocked?"rotation_locked_or_unverified":otherConstraint?"additional_constraint_or_incomplete_evidence":"unlocked_concentric";
        }
        public void Describe(Dictionary<string,object> result){
            result["guide_feature_id"]=Feature;
            result["spin_basis"]=SpinBasis;
            result["anti_rotation_feature_id"]=RootAntiRotation;
        }
    }
    // p already describes a point on the guide in the reference frame. A face
    // origin away from that line would orbit even during a pure axial spin.
    public static Dictionary<string,object> LinearIntent(double[][] p,double[] axis,double minimum,bool freeSpin) {
        var result=MotionIntent.Evaluate(p,axis,"linear",minimum);
        axis=Unit(axis);
        double tilt=0,spin=0,peak=0;
        var local=InverseVector(p[0],axis);
        var path=new List<double>();
        for(int i=0;i<p.Length;i++){
            var a=p[i];var dir=Unit(Vector(a,local));
            double dot=dir.Zip(axis,(x,y)=>x*y).Sum();
            tilt=Math.Max(tilt,Math.Atan2(Math.Sqrt(dir.Zip(axis,(x,y)=>(x-dot*y)*(x-dot*y)).Sum()),dot)*180/Math.PI);
            path.Add(Enumerable.Range(0,3).Sum(j=>(a[9+j]-p[0][9+j])*axis[j])*1000);
            if(i==0)continue;
            var b=p[i-1];
            var q=new double[9];
            for(int r=0;r<3;r++)for(int c=0;c<3;c++)q[3*r+c]=Enumerable.Range(0,3).Sum(k=>b[3*k+r]*a[3*k+c]);
            double trace=q[0]+q[4]+q[8],angle=Math.Acos(Math.Max(-1,Math.Min(1,(trace-1)/2)));
            if(freeSpin&&angle>Math.PI/4+1e-8)throw new MotionSampleException(i,angle);
            // Quaternion twist component about the initial reference-local axis.
            double twiceSin=(q[5]-q[7])*axis[0]+(q[6]-q[2])*axis[1]+(q[1]-q[3])*axis[2];
            spin+=2*Math.Atan2(twiceSin,1+trace)*180/Math.PI;
            peak=Math.Max(peak,Math.Abs(spin));
        }
        result["linear_guide_mode"]=freeSpin?"unlocked_cylindrical":"strict_translation";
        result["axial_travel_samples_mm"]=path.ToArray();
        result["axis_tilt_deg"]=tilt;
        result["spin_signed_deg"]=spin;
        result["spin_peak_abs_deg"]=peak;
        result["spin_permitted"]=freeSpin;
        result["radial_offset_mm"]=result["off_axis_travel"];
        if(freeSpin){
            result["slide_rotation_tolerance_deg"]=null;
            result["axis_tilt_tolerance_deg"]=.1;
            result["assertion"]=((double)result["travel"]>=minimum||(bool)result["minimum_travel_rounding_applied"])
                &&tilt<=.1&&(double)result["off_axis_travel"]<=.01?"pass":"fail";
        }
        return result;
    }
    public static Dictionary<string,object> DriveAudit(double[][] moving,double[][] reference,double[] axisLocal,double[] pointLocal,string kind,double speed,double duration,bool freeSpin=false) {
        if(!new[]{"linear","rotary"}.Contains(kind)||duration<=0||double.IsNaN(duration)||double.IsInfinity(duration)||speed<=0||double.IsNaN(speed)||double.IsInfinity(speed))throw new ArgumentException("INVALID_DRIVE_MEASUREMENT");
        var p=Samples(moving,reference,pointLocal);var axis=Unit(InverseVector(reference==null?Identity():reference[0],Vector(moving[0],Unit(axisLocal))));
        double maxAxisChange=moving.Select((v,i)=>Unit(InverseVector(reference==null?Identity():reference[i],Vector(v,axisLocal)))).Max(v=>Math.Atan2(Math.Sqrt(Enumerable.Range(0,3).Sum(j=>Math.Pow(v[j]-axis[j]*v.Zip(axis,(a,b)=>a*b).Sum(),2))),v.Zip(axis,(a,b)=>a*b).Sum())*180/Math.PI);
        freeSpin=freeSpin&&kind=="linear";
        var intent=kind=="linear"?LinearIntent(p,axis,1e-12,freeSpin):MotionIntent.Evaluate(p,axis,kind,1e-12);
        double observed=Convert.ToDouble(intent["signed_net_travel"])/duration*(kind=="rotary"?1.0/6:1);
        double error=Math.Abs(Math.Abs(observed)-speed),tolerance=Math.Max(.001,speed*.005);
        double dt=duration/(p.Length-1);var intervalSpeeds=Enumerable.Range(1,p.Length-1).Select(i=>Convert.ToDouble(MotionIntent.Evaluate(new[]{p[i-1],p[i]},axis,kind,1e-12)["signed_net_travel"])/dt*(kind=="rotary"?1.0/6:1)).ToArray();
        double intervalError=intervalSpeeds.Max(v=>Math.Abs(Math.Abs(v)-speed));
        double slideRotation=(double)intent["slide_rotation_deg"],slideLimit=.1;
        double offAxis=(double)intent["off_axis_travel"],offAxisLimit=(double)intent["off_axis_tolerance"];
        bool applicable=maxAxisChange<=.1&&(kind!="linear"||slideRotation<=slideLimit||freeSpin);
        bool directionConsistent=intervalSpeeds.All(v=>v*observed>0);
        return new Dictionary<string,object>{{"status",!applicable?"inconclusive":error<=tolerance&&intervalError<=tolerance&&(!freeSpin||offAxis<=offAxisLimit&&directionConsistent)?"pass":"fail"},{"kind",kind},{"requested",speed},{"observed_signed",observed},{"unit",kind=="linear"?"mm/s":"rpm"},{"absolute_magnitude_error",error},{"maximum_sampled_interval_magnitude_error",intervalError},{"sampled_interval_speed_min",intervalSpeeds.Min()},{"sampled_interval_speed_max",intervalSpeeds.Max()},{"sampled_intervals_checked",intervalSpeeds.Length},{"magnitude_tolerance",tolerance},{"axis_change_deg",maxAxisChange},{"axis_change_tolerance_deg",.1},
            {"off_axis_travel",offAxis},{"off_axis_unit",intent["off_axis_unit"]},{"off_axis_tolerance",offAxisLimit},{"off_axis_over_tolerance_ratio",offAxis/offAxisLimit},
            {"slide_rotation_deg",slideRotation},{"slide_rotation_tolerance_deg",freeSpin?null:(double?)slideLimit},{"slide_rotation_over_tolerance_ratio",kind=="linear"&&!freeSpin?(double?)(slideRotation/slideLimit):null},
            {"interval_direction_consistent",directionConsistent},{"spin_permitted",freeSpin},{"spin_signed_deg",kind=="linear"?intent["spin_signed_deg"]:null},{"axis_tilt_deg",maxAxisChange},
            {"direction_verified",false},{"direction_scope","native_arrow_reverse_readback_only"},{"method","rigid_pose_relative_reference_component_constant_axis"},{"measurement_version",2},{"reference_frame",reference==null?"assembly_global":"reference_component_local"},{"axis_reference_local",axis},{"reference_point_moving_local_m",pointLocal},{"applicability_reason",applicable?"relative_axis_and_motion_within_scope":"moving_axis_or_relative_rotation_requires_another_measurement"}};
    }
}
