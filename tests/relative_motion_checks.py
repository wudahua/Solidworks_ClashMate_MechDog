"""Numerical regressions for moving reference frames; production C# evaluator."""
import json,os,subprocess,uuid
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
def main():
    folder=ROOT/'runs/relative-motion-tests'/uuid.uuid4().hex[:8];folder.mkdir(parents=True)
    source=folder/'Probe.cs'
    source.write_text('''using System;using System.Linq;
class Probe {
 static int n;
 static double[] P(double x,double y,double z,double a){double c=Math.Cos(a),s=Math.Sin(a);return new[]{c,s,0,-s,c,0,0,0,1,x,y,z,1,0,0,0};}
 static double[] X(double a){double c=Math.Cos(a),s=Math.Sin(a);return new[]{1.0,0,0,0,c,s,0,-s,c,0,0,0,1,0,0,0};}
 static double[] Compose(double[] parent,double[] local){var p=RelativeMotion.Identity();for(int r=0;r<3;r++){var v=RelativeMotion.Vector(parent,local.Skip(3*r).Take(3).ToArray());for(int j=0;j<3;j++)p[3*r+j]=v[j];}var q=RelativeMotion.Vector(parent,local.Skip(9).Take(3).ToArray());for(int j=0;j<3;j++)p[9+j]=q[j]+parent[9+j];return p;}
 static void C(bool ok){if(!ok)throw new Exception("case "+n);n++;}
 static void Reject(Action a){bool ok=false;try{a();}catch(ArgumentException){ok=true;}C(ok);}
 static void Main(){
  var t=Enumerable.Range(0,31).Select(i=>i/30.0).ToArray();
  var reference=t.Select(v=>P(.04*v,-.03*v,.02*v,.6*v)).ToArray();
  var moving=t.Select((v,i)=>Compose(reference[i],P(.1+.02*v,0,0,0))).ToArray();
  var point=new[]{.05,.03,0};var axis=new[]{1.0,0,0};
  var audit=RelativeMotion.DriveAudit(moving,reference,axis,point,"linear",20,1);
  C((string)audit["status"]=="pass");C(Math.Abs(Convert.ToDouble(audit["observed_signed"])-20)<1e-9);
  C((string)RelativeMotion.DriveAudit(moving,null,axis,point,"linear",20,1)["status"]=="inconclusive");
  C((string)RelativeMotion.DriveAudit(moving,reference,axis,point,"linear",21,1)["status"]=="fail");
  var samples=RelativeMotion.Samples(moving,reference,point);
  C((string)MotionIntent.Evaluate(samples,axis,"linear",15)["assertion"]=="pass");
  C((string)MotionIntent.Evaluate(samples,axis,"linear",25)["assertion"]=="fail");
  C((string)MotionIntent.Evaluate(RelativeMotion.Samples(moving,null,point),RelativeMotion.Vector(moving[0],axis),"linear",15)["assertion"]=="fail");
  var negative=t.Select((v,i)=>Compose(reference[i],P(.1-.02*v,0,0,0))).ToArray();
  var reverse=RelativeMotion.DriveAudit(negative,reference,axis,point,"linear",20,1);C((string)reverse["status"]=="pass"&&Convert.ToDouble(reverse["observed_signed"])<0);C(!(bool)reverse["direction_verified"]);
  var swing=t.Select(v=>P(-.010*v,.038151*v,0,v*4.13*Math.PI/180)).ToArray();
  var swingAudit=RelativeMotion.DriveAudit(swing,null,axis,new double[3],"linear",5,2);
  C((string)swingAudit["status"]=="inconclusive");
  C(Math.Abs((double)swingAudit["off_axis_travel"]-38.151)<1e-8&&(double)swingAudit["off_axis_tolerance"]==.01);
  C(Math.Abs((double)swingAudit["slide_rotation_deg"]-4.13)<1e-8&&(double)swingAudit["slide_rotation_tolerance_deg"]==.1);
  C((double)swingAudit["off_axis_over_tolerance_ratio"]>3800&&(double)swingAudit["slide_rotation_over_tolerance_ratio"]>41);
  var ref3=t.Select(v=>X(.5*v)).ToArray();var rotary=t.Select((v,i)=>Compose(ref3[i],P(.1,0,0,.4*v))).ToArray();
  var ra=RelativeMotion.DriveAudit(rotary,ref3,new[]{0.0,0,1},new double[3],"rotary",.4*30/Math.PI,1);C((string)ra["status"]=="pass");C(Math.Abs(Convert.ToDouble(ra["observed_signed"])-.4*30/Math.PI)<1e-8);
  C((string)RelativeMotion.DriveAudit(rotary,null,new[]{0.0,0,1},new double[3],"rotary",.4*30/Math.PI,1)["status"]=="inconclusive");
  Reject(()=>RelativeMotion.Samples(moving,reference.Take(2).ToArray(),point));
  var scaled=P(0,0,0,0);scaled[12]=2;Reject(()=>RelativeMotion.InReference(scaled,RelativeMotion.Identity(),point));
  Reject(()=>RelativeMotion.Unit(new[]{double.NaN,0,1}));
  var nonuniform=new[]{P(0,0,0,0),P(.002,0,0,0),P(.02,0,0,0)};
  C((string)RelativeMotion.DriveAudit(nonuniform,null,axis,new double[3],"linear",20,1)["status"]=="fail");
  var bad=P(0,0,0,0);bad[0]=.9;Reject(()=>RelativeMotion.InReference(bad,RelativeMotion.Identity(),point));
  var z=new[]{0.0,0,1};
  var spin=t.Select((v,i)=>Compose(ref3[i],P(0,0,.002*v,2*v))).ToArray();
  var center=new double[3];
  var unlocked=RelativeMotion.DriveAudit(spin,ref3,z,center,"linear",2,1,true);
  C((string)unlocked["status"]=="pass");
  C(Math.Abs((double)unlocked["spin_signed_deg"]-360/Math.PI)<1e-8);
  C((string)RelativeMotion.DriveAudit(spin,ref3,z,center,"linear",2,1)["status"]=="inconclusive");
  C((string)RelativeMotion.DriveAudit(spin,ref3,z,point,"linear",2,1,true)["status"]=="fail");
  var line=RelativeMotion.Samples(spin,ref3,center);
  C((string)RelativeMotion.LinearIntent(line,z,2,true)["assertion"]=="pass");
  C((string)RelativeMotion.LinearIntent(line,z,2,false)["assertion"]=="fail");
  var tilt=t.Select(v=>Compose(P(0,0,.002*v,0),X(.01*v))).ToArray();
  C((string)RelativeMotion.LinearIntent(tilt,z,2,true)["assertion"]=="fail");
  Reject(()=>RelativeMotion.LinearIntent(new[]{line[0],line[30]},z,2,true));
  // The moving part does not rotate globally. Its reference rotates instead.
  var slider=t.Select(v=>P(0,0,-.001*v,0)).ToArray();
  var shaft=t.Select(v=>P(0,0,0,-.94*v)).ToArray();
  var coax=RelativeMotion.DriveAudit(slider,shaft,z,center,"linear",1,1,true);
  C((string)coax["status"]=="pass"&&Math.Abs((double)coax["observed_signed"]+1)<1e-9);
  C(Math.Abs((double)coax["spin_signed_deg"]-.94*180/Math.PI)<1e-8);
  C(MotionIntent.PeakOrientationDeltaDeg(slider)==0);
  C(Math.Abs(MotionIntent.PeakOrientationDeltaDeg(shaft)-.94*180/Math.PI)<1e-8);
  C((double)RelativeMotion.DriveAudit(slider,shaft,z,new[]{.01085,0,0},"linear",1,1)["off_axis_travel"]>9);
  var guarded=new RelativeMotion.LinearGuide(center,21,true,false,28);
  C(!guarded.AllowsSpin&&guarded.SpinBasis=="parallel_to_assembly_datum");
  var constrained=RelativeMotion.DriveAudit(slider,shaft,z,guarded.Point,"linear",1,1,guarded.AllowsSpin);
  guarded.Describe(constrained);
  C((string)constrained["status"]=="inconclusive"&&(double)constrained["off_axis_travel"]<1e-8);
  C((int)constrained["guide_feature_id"]==21&&(int)constrained["anti_rotation_feature_id"]==28);
  C(!new RelativeMotion.LinearGuide(center,21,false,false,null).AllowsSpin);
  C(!new RelativeMotion.LinearGuide(center,21,true,true,null).AllowsSpin);
  C(new RelativeMotion.LinearGuide(center,21,true,false,null).AllowsSpin);
  Console.WriteLine(n);
 }
}''',encoding='utf-8')
    exe=folder/'Probe.exe'
    subprocess.run([str(Path(os.environ['WINDIR'])/'Microsoft.NET/Framework64/v4.0.30319/csc.exe'),'/nologo','/out:'+str(exe),str(ROOT/'executor/RelativeMotion.cs'),str(ROOT/'executor/MotionIntent.cs'),str(source)],check=True)
    count=int(subprocess.check_output([str(exe)],text=True).strip())
    report={'all_passed':True,'checks':count,'production_evaluator':True,'cad_connection_used':False}
    (ROOT/'runs/relative-motion-checks.json').write_text(json.dumps(report,indent=2),encoding='utf-8');print(json.dumps(report))
if __name__=='__main__':main()
