using System;
using System.IO;
using System.Linq;
using System.Collections.Generic;
using System.Drawing;
using System.Drawing.Imaging;
using System.Globalization;
using SolidWorks.Interop.sldworks;
using SolidWorks.Interop.swconst;
using SolidWorks.Interop.swmotionstudy;

public partial class Cad {
    sealed class LiftGraph {public string[] hinge_mates,rail_mates,planar_components;public Dictionary<string,string> rigid_followers;public double[] hinge_axis;}
    sealed class LiftSpec { public string platform,baseName,actuator_mate,actuator_moving,actuator_relative; public double[] up;public double upper_mm,lower_mm;public string[] ground_instances,release_mates;public LiftGraph reconstruction; }
    static double[][] LiftCylinderEnds(IFace2 f){
        var s=RadialParams(f,true);var axis=s.Skip(3).Take(3).ToArray();
        var ends=((object[])f.GetEdges()).Cast<IEdge>().Select(e=>(ICurve)e.GetCurve()).Where(c=>c!=null&&c.IsCircle())
            .Select(c=>((double[])c.CircleParams).Take(3).ToArray()).OrderBy(p=>GTDot(p,axis)).ToArray();
        RadialCheck(ends.Length>=2&&Math.Abs(GTDot(GTSub(ends.Last(),ends.First()),axis))>1e-6,"Finite actuator surface ends unavailable");
        return new[]{ends.First(),ends.Last()};
    }
    IModelDoc2 RebuildLift(IModelDoc2 original,LiftSpec spec,string target){
        var graph=spec.reconstruction;var source=UserComponents(original).ToDictionary(c=>c.Name2);
        var features=BasicMateFeatures(original).ToDictionary(f=>f.Name);
        var unknownComponents=graph.planar_components.Concat(graph.rigid_followers.Keys).Concat(graph.rigid_followers.Values)
            .Concat(string.IsNullOrEmpty(spec.actuator_moving)?new string[0]:new[]{spec.actuator_moving})
            .Where(n=>!source.ContainsKey(n)).Distinct().ToArray();
        RadialCheck(unknownComponents.Length==0,"Unknown reconstruction component: "+string.Join(", ",unknownComponents));
        RadialCheck(!graph.rigid_followers.ContainsKey(spec.baseName)&&!graph.rigid_followers.ContainsKey(spec.platform),"Base and platform must be independent");
        var poses=Transforms(original);
        var bindings=graph.hinge_mates.Concat(graph.rail_mates).ToDictionary(n=>n,n=>{
            IFeature feature;RadialCheck(features.TryGetValue(n,out feature),"Unknown source joint: "+n);
            var mate=(IMate2)feature.GetSpecificFeature2();
            RadialCheck(!EGSuppressed(feature)&&mate.GetMateEntityCount()==2,"Invalid source joint "+n);
            return Enumerable.Range(0,2).Select(i=>{
                var e=mate.MateEntity(i);var owner=e.ReferenceComponent;var f=e.Reference as IFace2;var edge=e.Reference as IEdge;
                var p=e.EntityParams as double[];bool circular=edge!=null&&((ICurve)edge.GetCurve()).IsCircle();
                RadialCheck(owner!=null&&source.ContainsKey(owner.Name2)&&(f!=null||circular)&&p!=null&&p.Length>=(circular?7:6),"Unresolved source joint "+n);
                bool cylinder=f!=null&&((ISurface)f.GetSurface()).IsCylinder();
                RadialCheck(circular||cylinder||((ISurface)f.GetSurface()).IsPlane(),"Unsupported joint surface "+n);
                return new{key=owner.Name2,circular,cylinder,geometry=p,local=f==null?null:RadialParams(f,cylinder),area=f==null?0:f.GetArea()};
            }).ToArray();
        });
        if(!string.IsNullOrEmpty(spec.actuator_mate)){
            var joint=bindings[spec.actuator_mate];
            RadialCheck(joint.All(e=>e.cylinder)&&joint.Count(e=>e.key==spec.actuator_moving)==1,
                "Actuator must bind two cylindrical faces with a unique moving component");
        }
        var doc=ExampleDocument("assembly");var ad=(IAssemblyDoc)doc;var parts=new Dictionary<string,IComponent2>();
        foreach(var old in source.Values.OrderBy(c=>c.Name2==spec.baseName?0:1)){
            string key=old.Name2;var t=poses[key];var c=(IComponent2)ad.AddComponent5(old.GetPathName(),0,"",false,"",t[9],t[10],t[11]);
            RadialCheck(c!=null,"Cannot insert "+key);c.ReferencedConfiguration=old.ReferencedConfiguration;
            if(c.IsFixed()){doc.ClearSelection2(true);c.Select4(false,null,false);ad.UnfixComponent();}
            c.Transform2=(MathTransform)((IMathUtility)Sw.GetMathUtility()).CreateTransform(t);
            RadialCheck(PoseValidation.Matches(t,(double[])c.GetTotalTransform(false).ArrayData),"Insert pose "+key);
            if(key==spec.baseName){doc.ClearSelection2(true);c.Select4(false,null,false);ad.FixComponent();doc.ClearSelection2(true);}
            parts.Add(key,c);
        }
        Save(doc,target);AtomicJson(Path.Combine(Root,"重建组件映射.json"),parts.ToDictionary(k=>k.Key,k=>k.Value.Name2));
        foreach(var pair in graph.rigid_followers){LockPair(doc,parts[pair.Value],parts[pair.Key]);}
        var baseFace=GTPlane(doc,parts[spec.baseName],graph.hinge_axis);
        Func<IComponent2,IFace2,double[]> point=(c,f)=>ApplyPose((double[])c.GetTotalTransform(false).ArrayData,RadialParams(f,false).Skip(3).ToArray(),true);
        var basePoint=point(parts[spec.baseName],baseFace);
        Action<string> snapshot=stage=>{
            var observed=Transforms(doc);var shifts=parts.Select(x=>new{instance=x.Key,translation_mm=1000*Math.Sqrt(Enumerable.Range(9,3).Sum(i=>Math.Pow(observed[x.Value.Name2][i]-poses[x.Key][i],2))),
                angle_rad=Math.Sqrt(RotationIncrement(poses[x.Key],observed[x.Value.Name2]).Sum(v=>v*v))}).OrderByDescending(x=>x.translation_mm).Take(5).ToArray();
            Log("LIFT_POSE "+stage+" "+Json.Serialize(shifts));
        };
        foreach(string key in graph.planar_components){
            var c=parts[key];var f=GTPlane(doc,c,graph.hinge_axis);
            double gap=Math.Abs(GTDot(GTSub(point(c,f),basePoint),graph.hinge_axis));
            SelectMateFaces(doc,baseFace,f);
            int error;var added=ad.AddMate5(gap<1e-8?0:5,2,false,gap,gap,gap,1,1,0,0,0,false,false,0,out error);
            doc.ClearSelection2(true);RadialCheck(added!=null&&error==1,"Planar location failed "+key+" code "+error);
            var expected=poses[key];
            Func<double> miss=()=>Math.Abs(GTDot(GTSub(((double[])c.GetTotalTransform(false).ArrayData).Skip(9).Take(3).ToArray(),
                expected.Skip(9).Take(3).ToArray()),graph.hinge_axis));
            if(miss()>.00005&&gap>1e-8){
                added.Flipped=!added.Flipped;doc.EditRebuild3();
            }
            RadialCheck(miss()<.00005,"Planar offset changed "+key+" by mm="+1000*miss());
        }
        snapshot("planar");
        string actuatorRelative=null;
        foreach(string name in graph.hinge_mates.Concat(graph.rail_mates)){
            Log("LIFT_REBUILD "+name);
            var copied=bindings[name].Select(e=>{
                var c=parts[e.key];
                if(e.circular)return GTCylinder(doc,c,e.geometry.Take(3).ToArray(),e.geometry.Skip(3).Take(3).ToArray(),e.geometry[6]);
                var matches=Faces(c).Where(f=>e.cylinder?((ISurface)f.GetSurface()).IsCylinder():((ISurface)f.GetSurface()).IsPlane())
                    .Where(f=>RadialParams(f,e.cylinder).Zip(e.local,(a,b)=>Math.Abs(a-b)).Max()<1e-8).OrderBy(f=>Math.Abs(f.GetArea()-e.area)).ToArray();
                RadialCheck(matches.Length>0,"Missing matching face "+name+" "+e.key);return matches[0];
            }).ToArray();
            try{RadialMate(doc,copied[0],copied[1],graph.rail_mates.Contains(name)?4:1,0,name);}
            catch(InvalidDataException){snapshot(name);throw;}
            if(graph.rail_mates.Contains(name)||name==spec.actuator_mate)snapshot(name);
            if(name==spec.actuator_mate)actuatorRelative=bindings[name].Select(e=>e.key).Single(n=>n!=spec.actuator_moving);
        }
        doc.EditRebuild3();var actual=Transforms(doc);var worst=parts.Select(x=>new{instance=x.Key,delta_mm=1000*Math.Sqrt(Enumerable.Range(9,3).Sum(i=>Math.Pow(actual[x.Value.Name2][i]-poses[x.Key][i],2)))}).OrderByDescending(x=>x.delta_mm).First();
        AtomicJson(Path.Combine(Root,"重建初态核对.json"),worst);
        RadialCheck(parts.All(x=>PoseValidation.Matches(poses[x.Key],actual[x.Value.Name2])),
            "Rebuild changed initial poses; maximum displacement mm="+worst.delta_mm+" "+worst.instance);
        spec.platform=parts[spec.platform].Name2;spec.baseName=parts[spec.baseName].Name2;
        if(actuatorRelative!=null){spec.actuator_moving=parts[spec.actuator_moving].Name2;string relative=parts[actuatorRelative].Name2;
            spec.actuator_mate=BasicMateFeatures(doc).Single(f=>{var m=(IMate2)f.GetSpecificFeature2();if(m.Type!=1||m.GetMateEntityCount()!=2)return false;
                var names=Enumerable.Range(0,2).Select(i=>m.MateEntity(i).ReferenceComponent.Name2).ToArray();return names.Contains(spec.actuator_moving)&&names.Contains(relative);}).Name;}
        Save(doc,target);Sw.CloseDoc(original.GetTitle());return doc;
    }
    public object ScissorCycle() {
        var data=Json.Deserialize<Dictionary<string,object>>(File.ReadAllText(Path.Combine(Root,"scissor.json")));
        data["baseName"]=data["base"];var spec=Json.Deserialize<LiftSpec>(Json.Serialize(data));
        var dir=Path.Combine(Root,"assembly");var files=Directory.GetFiles(dir);
        string path=files.Single(f=>Path.GetExtension(f).Equals(".sldasm",StringComparison.OrdinalIgnoreCase));
        RadialCheck(Sw.GetDocumentCount()==0,"Dedicated instance required");
        Sw.SetCurrentWorkingDirectory(dir);Sw.Visible=true;LoadUserMotion();
        Func<IModelDoc2> open=()=>{
            int error=0,warn=0;var doc=(IModelDoc2)Sw.OpenDoc6(path,2,1,"",ref error,ref warn);
            RadialCheck(doc!=null&&error==0,"Open failed "+error);
            RadialCheck(UserComponents(doc).All(c=>!c.IsSuppressed()&&c.GetModelDoc2() is IPartDoc
                &&files.Contains(c.GetPathName(),StringComparer.OrdinalIgnoreCase)),"Expected a flat assembly with fully resolved local parts");
            return doc;
        };
        var d=open();var cs=UserComponents(d).ToDictionary(c=>c.Name2);
        Log("LIFT_OPEN components="+cs.Count);
        var inventory=cs.Values.Select(c=>{var part=(IModelDoc2)c.GetModelDoc2();string db;
            return new{name=c.Name2,file=Path.GetFileName(part.GetPathName()),ground=c.IsFixed(),box=c.GetBox(false,false),
                material=((IPartDoc)part).GetMaterialPropertyName2(c.ReferencedConfiguration,out db),color=part.MaterialPropertyValues,pose=(double[])c.GetTotalTransform(false).ArrayData};}).ToArray();
        var mates=BasicMateFeatures(d).Select(f=>{var m=(IMate2)f.GetSpecificFeature2();bool warning;
            return new{name=f.Name,type=m.Type,suppressed=EGSuppressed(f),error=f.GetErrorCode2(out warning),entities=Enumerable.Range(0,m.GetMateEntityCount()).Select(i=>{var entity=m.MateEntity(i);return new{instance=entity.ReferenceComponent==null?null:entity.ReferenceComponent.Name2,geometry=entity.EntityParams};}).ToArray()};}).ToArray();
        var survey=Path.Combine(Root,"装配体检.json");
        AtomicJson(survey,new{inventory,mates,studies=Names((IMotionStudyManager)d.Extension.GetMotionStudyManager())});
        if(string.IsNullOrEmpty(spec.platform))return new{survey_path=survey};
        RadialCheck(cs.ContainsKey(spec.platform)&&cs.ContainsKey(spec.baseName)&&spec.baseName!=spec.platform,"Invalid platform or base");
        RadialCheck(spec.ground_instances.All(cs.ContainsKey)&&!spec.ground_instances.Contains(spec.platform),
            "Grounding list contains the platform or an unknown component");
        RadialCheck(spec.release_mates.All(name=>mates.Any(x=>x.name==name&&!x.suppressed)),"Unknown or already suppressed mate in release list");
        RadialCheck(spec.up.Length==3&&Math.Abs(GTDot(spec.up,spec.up)-1)<1e-6&&spec.upper_mm+spec.lower_mm>0,"Specify a unit lift direction and positive range");
        if(spec.reconstruction!=null){
            path=Path.Combine(dir,"升降平台_运动重建.SLDASM");d=RebuildLift(d,spec,path);
            files=Directory.GetFiles(dir).Where(f=>!Path.GetFileName(f).StartsWith("~$")).ToArray();cs=UserComponents(d).ToDictionary(c=>c.Name2);
        }
        var initial=Transforms(d);
        var byName=BasicMateFeatures(d).ToDictionary(f=>f.Name);
        var railTracks=byName.Values.Where(f=>!EGSuppressed(f)).Select(f=>(IMate2)f.GetSpecificFeature2()).Where(m=>m.Type==4&&m.GetMateEntityCount()==2)
            .Select(m=>new[]{m.MateEntity(0),m.MateEntity(1)}).Select(es=>new{
                plane=es.FirstOrDefault(e=>(e.ReferenceComponent.Name2==spec.baseName||e.ReferenceComponent.Name2==spec.platform)&&e.Reference is IFace2&&((ISurface)((IFace2)e.Reference).GetSurface()).IsPlane()),
                wheel=es.FirstOrDefault(e=>e.Reference is IFace2&&((ISurface)((IFace2)e.Reference).GetSurface()).IsCylinder())})
            .Where(x=>x.plane!=null&&x.wheel!=null).Select(x=>new{
                guide=x.plane.ReferenceComponent.Name2,roller=x.wheel.ReferenceComponent.Name2,face=(IFace2)x.plane.Reference,
                plane=RadialParams((IFace2)x.plane.Reference,false),ends=LiftCylinderEnds((IFace2)x.wheel.Reference)}).ToArray();
        if(string.IsNullOrEmpty(spec.actuator_mate)&&!string.IsNullOrEmpty(spec.actuator_relative)){
            var candidates=byName.Where(k=>{var mate=(IMate2)k.Value.GetSpecificFeature2();if(EGSuppressed(k.Value)||mate.Type!=1||mate.GetMateEntityCount()!=2)return false;
                var names=Enumerable.Range(0,2).Select(i=>mate.MateEntity(i).ReferenceComponent.Name2).ToArray();return names.Contains(spec.actuator_relative)&&names.Contains(spec.actuator_moving);}).ToArray();
            RadialCheck(candidates.Length==1,"Actuator pair is missing or ambiguous");spec.actuator_mate=candidates[0].Key;
        }
        foreach(string name in spec.release_mates){
            var f=byName[name];
            RadialCheck(!EGSuppressed(f)&&f.SetSuppression2(0,1,null)&&EGSuppressed(f),"Cannot suppress "+name);
        }
        foreach(string name in spec.ground_instances){
            var c=cs[name];if(c.IsFixed())continue;
            d.ClearSelection2(true);RadialCheck(c.Select4(false,null,false),"Cannot select "+name);
            ((IAssemblyDoc)d).FixComponent();d.ClearSelection2(true);RadialCheck(c.IsFixed(),"Ground unavailable "+name);
        }
        d.EditRebuild3();
        var rebuilt=Transforms(d);
        RadialCheck(initial.All(k=>PoseValidation.Matches(k.Value,rebuilt[k.Key])),"Assembly changed initial pose");
        var deck=cs[spec.platform];var bed=cs[spec.baseName];
        RadialCheck(!deck.IsFixed(),"Platform fixed");
        var materials=new Dictionary<string,object>();
        string catalogName="solidworks materials.sldmat";
        var catalog=MaterialCatalog.Read(MaterialDatabases(),catalogName);
        foreach(var g in cs.Values.GroupBy(c=>c.GetPathName()+"|"+c.ReferencedConfiguration)){
            var c=g.First();var part=(IModelDoc2)c.GetModelDoc2();string db;
            var pd=(IPartDoc)part;string material=pd.GetMaterialPropertyName2(c.ReferencedConfiguration,out db);
            var old=part.MaterialPropertyValues as double[];
            bool colorMissing=old==null||old.Length!=9||old.Take(3).Any(x=>x<0||x>1)||old.Take(3).Max()-old.Take(3).Min()<.0001;
            bool assigned=String.IsNullOrWhiteSpace(material);
            if(assigned){
                material="AISI 1045 钢，冷拔";catalog.RequireExact(catalogName,material);
                pd.SetMaterialPropertyName2(c.ReferencedConfiguration,catalog.FilePath,material);
                RadialCheck(pd.GetMaterialPropertyName2(c.ReferencedConfiguration,out db)==material,"Material readback failed "+c.Name2);
            }
            if(colorMissing){
                var color=c.Name2==spec.platform?new[]{.89,.61,.12}:c.Name2==spec.baseName?new[]{.20,.29,.37}:new[]{.20,.50,.65};
                part.MaterialPropertyValues=color.Concat(new[]{.3,.8,.4,.3,0,0}).ToArray();
            }
            if(assigned||colorMissing)Save(part,part.GetPathName());
            materials[g.Key]=new{material,assigned,color_assigned=colorMissing,color=part.MaterialPropertyValues};
        }
        var ico=SetRadialIsometric(d);d.SetSaveFlag();Save(d,path);
        var mgr=(IMotionStudyManager)d.Extension.GetMotionStudyManager();string nameStudy="剪叉平台升降";
        if(Names(mgr).Contains(nameStudy))nameStudy+="_扩程";
        RadialCheck(!Names(mgr).Contains(nameStudy),"Study name in use");
        var study=(IMotionStudy)mgr.CreateMotionStudy();study.Name=nameStudy;
        RadialCheck(study.Activate(),"Study activation failed");study.StudyType=4;
        RadialCheck(study.StudyType==4,"Motion Analysis unavailable");
        var location=Faces(deck).Where(f=>((ISurface)f.GetSurface()).IsPlane()).OrderByDescending(f=>f.GetArea()).First();
        var support=bed;var driver=deck;bool ram=!String.IsNullOrEmpty(spec.actuator_mate);
        double[][] rodEnds=null,barrelEnds=null;
        if(ram){
            IFeature feature;
            RadialCheck(byName.TryGetValue(spec.actuator_mate,out feature)&&!EGSuppressed(feature),"Actuator mate not found or suppressed");
            var joint=(IMate2)feature.GetSpecificFeature2();
            RadialCheck(joint.Type==1&&joint.GetMateEntityCount()==2,"Actuator requires concentric pair");
            var entities=Enumerable.Range(0,2).Select(j=>joint.MateEntity(j)).ToArray();
            var selected=entities.Where(e=>e.ReferenceComponent!=null&&e.ReferenceComponent.Name2==spec.actuator_moving).ToArray();
            RadialCheck(selected.Length==1&&entities.All(e=>e.ReferenceComponent!=null&&cs.ContainsKey(e.ReferenceComponent.Name2)),"Invalid actuator component binding");
            var fixedEnd=entities.Single(e=>e.ReferenceComponent.Name2!=spec.actuator_moving);
            location=selected[0].Reference as IFace2;driver=cs[spec.actuator_moving];support=cs[fixedEnd.ReferenceComponent.Name2];
            RadialCheck(location!=null&&((ISurface)location.GetSurface()).IsCylinder(),"Actuator cylinder face unavailable");
            rodEnds=LiftCylinderEnds(location);
            var barrel=fixedEnd.Reference as IFace2;
            RadialCheck(barrel!=null&&((ISurface)barrel.GetSurface()).IsCylinder(),"Actuator barrel face unavailable");
            barrelEnds=LiftCylinderEnds(barrel);
        }
        var motor=(ISimulationMotorFeatureData)study.CreateDefinition(77);
        motor.DirectionReference=location;motor.Location=location;motor.RelativeComponent=(Component2)support;
        var normal=(double[])MateGeometry(d,location,driver)["axis_global"];
        motor.ReverseDirection=!ram&&GTDot(normal,spec.up)<0;
        motor.InterpolatedMotor((int)swSimulationMotorDriveType_e.swSimulationMotorDrive_Displacement,(int)swInterpolationType_e.swCubicInterpolation);
        Func<int,double> request=i=>{
            if(spec.upper_mm==0||spec.lower_mm==0)return (spec.upper_mm-spec.lower_mm)*.5*(1-Math.Cos(Math.PI*i/40));
            int a=i<=20?0:i<=60?20:60,b=i<=20?20:i<=60?60:80;
            double start=a==0?0:a==20?spec.upper_mm:-spec.lower_mm,end=b==20?spec.upper_mm:b==60?-spec.lower_mm:0;
            return start+(end-start)*.5*(1-Math.Cos(Math.PI*(i-a)/(b-a)));
        };
        var spline=Path.Combine(Root,"升降位移.csv");File.WriteAllLines(spline,Enumerable.Range(0,81).Select(i=>(i/20.0).ToString("R",CultureInfo.InvariantCulture)+","+(request(i)/1000).ToString("R",CultureInfo.InvariantCulture)));
        RadialCheck(motor.LoadSplineData(spline)&&study.CreateFeature(motor)!=null,"Linear motor unavailable");
        study.SetDuration(4);var props=(IMotionStudyProperties)study.GetProperties(4);props.SetFrameRate(20);
        RadialCheck(props.GetFrameRate()==20&&Math.Abs(study.GetDuration()-4)<1e-7,"Time grid rejected");
        SetRadialIsometric(d);
        var rows=new List<object>();
        string trajectory=Path.Combine(Root,"升降测量.json");var frames=Directory.CreateDirectory(Path.Combine(Root,"frames")).FullName;
        Func<Dictionary<string,double[]>,double[]> relative=p=>Enumerable.Range(9,3).Select(i=>1000*(p[spec.platform][i]-initial[spec.platform][i]-p[spec.baseName][i]+initial[spec.baseName][i])).ToArray();
        Log("LIFT_CALCULATE");RadialCheck(study.Calculate(),"Motion Calculate failed");var res=(IMotionStudyResults)study.GetResults(4);
        RadialCheck(res!=null&&!res.IsOutOfDate(),"Motion results unavailable");
        double minHeight=0,maxHeight=0,maxLateral=0,peakMeasured=0;
        var measuredHeights=new List<double>();
        var driveTravel=new List<double>();
        var tSupport=initial[support.Name2];
        var driveAxisLocal=Enumerable.Range(0,3).Select(k=>GTDot(normal,tSupport.Skip(k*3).Take(3).ToArray())).ToArray();
        Func<Dictionary<string,double[]>,double> extension=p=>1000*GTDot(ApplyPose(p[support.Name2],driveAxisLocal,false),
            GTSub(p[driver.Name2].Skip(9).Take(3).ToArray(),p[support.Name2].Skip(9).Take(3).ToArray()));
        double startExtension=extension(initial);
        int peak=spec.upper_mm>0&&spec.lower_mm>0?20:40;
        int animationFrames=0;
        for(int i=0;i<=80;i++){
            try{SelectPlaybackTime(study,i/20.0,4,i,"lift");}catch(Exception ex){if(!ex.Message.StartsWith("PLAYBACK_"))throw;throw new InvalidDataException(ex.Message);}
            var p=Transforms(d);var delta=relative(p);double h=GTDot(delta,spec.up),lateral=Math.Sqrt(Math.Max(0,GTDot(delta,delta)-h*h));
            double actualDrive=extension(p)-startExtension;driveTravel.Add(actualDrive);measuredHeights.Add(h);
            double? overlap=null;
            if(ram){
                var axis=ApplyPose(p[support.Name2],driveAxisLocal,false);
                var rodSpan=rodEnds.Select(x=>GTDot(ApplyPose(p[driver.Name2],x,true),axis)).ToArray();
                var barrelSpan=barrelEnds.Select(x=>GTDot(ApplyPose(p[support.Name2],x,true),axis)).ToArray();
                overlap=1000*(Math.Min(rodSpan.Max(),barrelSpan.Max())-Math.Max(rodSpan.Min(),barrelSpan.Min()));
            }
            var margins=railTracks.Select(track=>{
                var gt=p[track.guide];var rt=p[track.roller];double best=double.PositiveInfinity;
                foreach(double fraction in new[]{0,.25,.5,.75,1}){
                    var center=ApplyPose(rt,track.ends[0].Zip(track.ends[1],(a,b)=>a+(b-a)*fraction).ToArray(),true);
                    var v=GTSub(center,gt.Skip(9).Take(3).ToArray());
                    var local=Enumerable.Range(0,3).Select(k=>GTDot(v,gt.Skip(3*k).Take(3).ToArray())/gt[12]).ToArray();
                    var n=track.plane.Take(3).ToArray();double distance=GTDot(GTSub(local,track.plane.Skip(3).ToArray()),n);
                    var contact=local.Zip(n,(a,b)=>a-distance*b).ToArray();
                    var closest=track.face.GetClosestPointOn(contact[0],contact[1],contact[2]) as double[];
                    RadialCheck(closest!=null&&closest.Length>=3,"Cannot measure finite guide "+track.guide);
                    var gap=GTSub(contact,closest.Take(3).ToArray());best=Math.Min(best,1000*Math.Sqrt(GTDot(gap,gap)));
                }
                return new{track.guide,track.roller,off_face_mm=best};
            }).ToArray();
            rows.Add(new{time_s=i/20.0,command_mm=request(i),drive_mm=actualDrive,platform_mm=h,lateral_mm=lateral,actuator_axial_overlap_mm=overlap,rail_contact=margins,poses=p});
            if(margins.Any(x=>x.off_face_mm>.1)){AtomicJson(trajectory,new{rows,materials});throw new InvalidDataException("Roller outside finite guide at platform mm="+h+" "+Json.Serialize(margins));}
            if(overlap.HasValue&&overlap.Value<=0){AtomicJson(trajectory,new{rows,materials});throw new InvalidDataException("Actuator cylindrical spans separated at "+h+" mm");}
            minHeight=Math.Min(minHeight,h);maxHeight=Math.Max(maxHeight,h);maxLateral=Math.Max(maxLateral,lateral);if(i==peak)peakMeasured=h;
            if(i%10==0)AtomicJson(trajectory,new{rows,materials});
            if(i==40)RadialCheck(maxHeight-minHeight>1,"Platform failed to move by 1 mm over first half");
            if(i%2==0){
                string bmp=Path.Combine(frames,"frame.bmp");RadialCheck(d.SaveBMP(bmp,800,600),"Frame export failed");
                using(var img=new Bitmap(bmp))img.Save(Path.Combine(frames,(i/2).ToString("D4")+".gif"),ImageFormat.Gif);File.Delete(bmp);
                animationFrames++;
            }
            if(i==80)AtomicJson(Path.Combine(Root,"回位检查.json"),new{components_outside_tolerance=initial.Where(k=>!PoseValidation.Matches(k.Value,p[k.Key])).Select(k=>k.Key).ToArray()});
        }
        double span=maxHeight-minHeight;
        double sign=driveTravel[peak]*request(peak)>=0?1:-1;
        double driveError=Enumerable.Range(0,81).Max(i=>Math.Abs(driveTravel[i]*sign-request(i)));
        double driveTolerance=Math.Max(.2,(spec.upper_mm+spec.lower_mm)*.001);
        RadialCheck(driveError<driveTolerance,"Actuator displacement does not track its command, max error mm="+driveError);
        RadialCheck(Math.Abs(measuredHeights[80]-measuredHeights[0])<Math.Max(.2,span*.001)
            &&Enumerable.Range(1,80).Count(i=>Math.Abs(measuredHeights[i]-measuredHeights[i-1])>span*.0001)>20,"Platform did not complete a continuous return stroke");
        study.Stop();study.SetTime(0);ico=SetRadialIsometric(d);d.SetSaveFlag();Save(d,path);
        CloseUserDocuments(files);d=open();mgr=(IMotionStudyManager)d.Extension.GetMotionStudyManager();
        study=(IMotionStudy)mgr.GetMotionStudy(nameStudy);RadialCheck(study!=null&&study.Activate()&&study.StudyType==4,"Reopen study failed");
        RadialCheck(RadialCamera(d).Zip(ico,(x,y)=>Math.Abs(x-y)).Max()<.0001,"Reopen camera failed");
        study.SetTime(Argument(peak/20.0,4));
        if(Math.Abs(study.GetTime()-peak/20.0)>1e-7){study.Stop();RadialCheck(study.Calculate(),"Reopened solve failed");}
        SelectPlaybackTime(study,peak/20.0,4,peak,"lift_reopen");RadialCheck(Math.Abs(GTDot(relative(Transforms(d)),spec.up)-peakMeasured)<.15,"Reopened travel differs");
        SelectPlaybackTime(study,0,4,0,"lift_zero");
        var audits=new List<object>();
        var framesToCheck=spec.upper_mm>0&&spec.lower_mm>0?new[]{0,10,20,60}:new[]{0,20,40};
        foreach(int frame in framesToCheck){
            SelectPlaybackTime(study,frame/20.0,4,frame,"lift_interference");
            audits.Add(new{frame,platform_mm=GTDot(relative(Transforms(d)),spec.up),pairs_mm3=NativePairTotals(d,.001,new string[0])});
            AtomicJson(Path.Combine(Root,"行程干涉.json"),audits);
        }
        SelectPlaybackTime(study,0,4,0,"lift_exit_zero");
        return new{study=nameStudy,assembly_path=path,drive_positive_mm=spec.upper_mm,drive_negative_mm=spec.lower_mm,platform_min_mm=minHeight,platform_max_mm=maxHeight,max_lateral_mm=maxLateral,trajectory,survey_path=survey,materials,frames=rows.Count,animation_frames=animationFrames,duration_s=4,interference_audits=audits,saved_study_reopened=true,isometric_orientation_reopened=true};
    }
}
