using System;
using System.IO;
using System.Linq;
using System.Drawing;
using System.Drawing.Imaging;
using System.Collections.Generic;
using System.Globalization;
using SolidWorks.Interop.sldworks;
using SolidWorks.Interop.swconst;
using SolidWorks.Interop.swmotionstudy;

public partial class Cad {
    sealed class RadialSpec { public string pinion,cam,support; public string[] rods; public double angle; }
    static void RadialCheck(bool ok,string message) { if(!ok)throw new InvalidDataException(message); }
    static double[] RadialCamera(IModelDoc2 doc) {
        return ((double[])((IModelView)doc.ActiveView).Orientation3.ArrayData).Take(9).ToArray();
    }
    static double[] SetRadialIsometric(IModelDoc2 doc) {
        doc.ShowNamedView2("",(int)swStandardViews_e.swIsometricView);
        doc.ViewZoomtofit2();doc.GraphicsRedraw2();
        for(int i=0;i<65;i++) {
            System.Windows.Forms.Application.DoEvents();
            var a=RadialCamera(doc);double q=1/Math.Sqrt(3);
            if(new[]{new[]{2,5,8},new[]{6,7,8}}.Any(ix=>ix.All(k=>Math.Abs(Math.Abs(a[k])-q)<.0001)))return a;
            System.Threading.Thread.Sleep(25);
        }
        throw new InvalidDataException("Isometric direction unconfirmed "+Json.Serialize(RadialCamera(doc)));
    }
    static double[] RadialParams(IFace2 f,bool cylinder) {
        var s=(ISurface)f.GetSurface(); return (double[])(cylinder?s.CylinderParams:s.PlaneParams);
    }
    static IFace2 MatchingRodFace(IComponent2 rod,IFace2 template,bool cylinder) {
        var p=RadialParams(template,cylinder);
        var candidates=Faces(rod).Where(f=>cylinder?((ISurface)f.GetSurface()).IsCylinder():((ISurface)f.GetSurface()).IsPlane())
            .Where(f=>RadialParams(f,cylinder).Zip(p,(a,b)=>Math.Abs(a-b)).Max()<1e-8).ToArray();
        RadialCheck(candidates.Length>0,"Missing corresponding rod face: "+rod.Name2);
        return candidates.OrderBy(f=>Math.Abs(f.GetArea()-template.GetArea())).First();
    }
    static void RadialMate(IModelDoc2 doc,IFace2 a,IFace2 b,int type,double distance,string name) {
        doc.ClearSelection2(true);var sel=((ISelectionMgr)doc.SelectionManager).CreateSelectData();sel.Mark=1;
        RadialCheck(((IEntity)a).Select4(false,sel)&&((IEntity)b).Select4(true,sel),"Mate selection: "+name);
        int error;var m=((IAssemblyDoc)doc).AddMate5(type,2,false,distance,distance,distance,1,1,0,0,0,false,false,0,out error);
        doc.ClearSelection2(true);RadialCheck(m!=null&&error==(int)swAddMateError_e.swAddMateError_NoError,"Mate failed "+name+" code "+error);
    }
    string MakeRadialAxis(IModelDoc2 assembly,IComponent2 occurrence,IFace2 face,string name) {
        var part=(IModelDoc2)occurrence.GetModelDoc2();int error=0,warn=0;
        var data=RadialParams(face,true);
        var pd=(IPartDoc)part;
        if(pd.FeatureByName(name)!=null)return name;
        Sw.OpenDoc6(part.GetPathName(),1,1,occurrence.ReferencedConfiguration,ref error,ref warn);
        var active=Sw.ActivateDoc3(part.GetTitle(),false,0,ref error) as IModelDoc2;
        RadialCheck(active!=null&&active.GetPathName()==part.GetPathName(),"Cannot activate private part for datum");
        var faces=((object[])pd.GetBodies2(0,false)).Cast<IBody2>().SelectMany(b=>((object[])b.GetFaces()).Cast<IFace2>());
        var local=faces.FirstOrDefault(f=>((ISurface)f.GetSurface()).IsCylinder()&&RadialParams(f,true).Zip(data,(a,b)=>Math.Abs(a-b)).Max()<1e-8);
        part.ClearSelection2(true);
        RadialCheck(local!=null&&((IEntity)local).Select4(false,null)&&part.InsertAxis2(true),"Cannot create datum for "+name);
        var axis=part.FeatureByPositionReverse(0) as IFeature;
        RadialCheck(axis!=null&&axis.GetTypeName2()=="RefAxis","Unexpected datum feature");
        axis.Name=name;
        RadialCheck(axis.Name==name,"Axis name changed");
        Save(part,part.GetPathName());part.ClearSelection2(true);
        active=Sw.ActivateDoc3(assembly.GetTitle(),false,0,ref error) as IModelDoc2;
        RadialCheck(active!=null&&active.GetPathName()==assembly.GetPathName(),"Cannot reactivate assembly");
        return name;
    }
    void RadialAxisMate(IModelDoc2 doc,IComponent2 rod,IComponent2 cam,IFace2 pin,IFace2 wall,double distance,string wallName) {
        string a=MakeRadialAxis(doc,rod,pin,"CM_FollowerCenter");
        string b=MakeRadialAxis(doc,cam,wall,wallName);
        doc.ClearSelection2(true);
        var af=rod.FeatureByName(a);var bf=cam.FeatureByName(b);
        RadialCheck(af!=null&&bf!=null&&af.Select2(false,1)&&bf.Select2(true,1),"Cannot select two component axes");
        int error;var added=((IAssemblyDoc)doc).AddMate5(5,2,false,distance,distance,distance,1,1,0,0,0,false,false,0,out error);
        doc.ClearSelection2(true);
        RadialCheck(added!=null&&error==(int)swAddMateError_e.swAddMateError_NoError,"Axis distance failed "+error);
    }
    Dictionary<string,string[]> RebuildRadialGuides(IModelDoc2 doc,RadialSpec spec,double[] axis) {
        var parts=UserComponents(doc).ToDictionary(c=>c.Name2);var cam=parts[spec.cam];var support=parts[spec.support];
        var initial=Transforms(doc);
        var slot=BasicMateFeatures(doc).Single(f=>!EGSuppressed(f)&&((IMate2)f.GetSpecificFeature2()).Type==21);
        var slotMate=(IMate2)slot.GetSpecificFeature2();
        var entities=Enumerable.Range(0,2).Select(i=>slotMate.MateEntity(i)).ToArray();
        var follower=entities.Single(e=>spec.rods.Contains(((IComponent2)e.ReferenceComponent).Name2));
        string seed=((IComponent2)follower.ReferenceComponent).Name2;
        var pin=(IFace2)follower.Reference;
        var wall=(IFace2)entities.Single(e=>((IComponent2)e.ReferenceComponent).Name2==spec.cam).Reference;
        var templates=EGPairMates(doc,parts[seed],support).Where(f=>((IMate2)f.GetSpecificFeature2()).Type==0)
            .Select(f=>{var m=(IMate2)f.GetSpecificFeature2();return (IFace2)Enumerable.Range(0,2).Select(i=>m.MateEntity(i))
                .Single(e=>((IComponent2)e.ReferenceComponent).Name2==seed).Reference;}).ToArray();
        RadialCheck(templates.Length==2,"Expected two planar guide mates");
        Func<IComponent2,IFace2,double[]> point=(c,f)=>ApplyPose((double[])c.GetTotalTransform(false).ArrayData,RadialParams(f,true).Take(3).ToArray(),true);
        double radius=GTGap(point(parts[seed],pin),point(cam,wall),axis);
        double wallRadius=RadialParams(wall,true)[6];
        var walls=Faces(cam).Where(f=>((ISurface)f.GetSurface()).IsCylinder()&&Math.Abs(RadialParams(f,true)[6]-wallRadius)<1e-8).ToArray();
        var plans=spec.rods.Select(n=>{
            var rod=parts[n];var pf=MatchingRodFace(rod,pin,true);var pc=point(rod,pf);
            var matching=walls.Where(f=>Math.Abs(GTGap(pc,point(cam,f),axis)-radius)<1e-6).ToArray();
            RadialCheck(matching.Length==1,"Arc correspondence ambiguous "+n+" count="+matching.Length);
            var pairs=templates.Select(t=>{
                var rf=MatchingRodFace(rod,t,false);var rp=RadialParams(rf,false);var pose=initial[n];
                var normal=ApplyPose(pose,rp.Take(3).ToArray(),false);var origin=ApplyPose(pose,rp.Skip(3).ToArray(),true);
                var sf=Faces(support).Where(f=>((ISurface)f.GetSurface()).IsPlane()).FirstOrDefault(f=>{
                    var sp=RadialParams(f,false);var basePose=initial[spec.support];
                    return Math.Abs(GTDot(normal,ApplyPose(basePose,sp.Take(3).ToArray(),false)))>1-1e-8&&
                        Math.Abs(GTDot(normal,GTSub(origin,ApplyPose(basePose,sp.Skip(3).ToArray(),true))))<1e-6;});
                RadialCheck(sf!=null,"Matching fixed guide plane missing "+n);
                return new[]{GTReference(doc,rf),GTReference(doc,sf)};
            }).ToArray();
            return new{n,guides=pairs,pin=GTReference(doc,pf),wall=GTReference(doc,matching[0])};
        }).ToArray();
        RadialCheck(slot.SetSuppression2(0,1,null)&&EGSuppressed(slot),"Slot suppression failed");
        var patterns=new List<IFeature>();
        for(var f=doc.FirstFeature() as IFeature;f!=null;f=f.GetNextFeature() as IFeature)
            if(f.GetTypeName2()=="LocalCirPattern"&&!EGSuppressed(f))patterns.Add(f);
        RadialCheck(patterns.Count==1,"Expected one circular component pattern");
        doc.ClearSelection2(true);
        RadialCheck(patterns[0].Select2(false,0)&&((IAssemblyDoc)doc).DissolveComponentPattern(),"Pattern dissolve failed");
        doc.ClearSelection2(true);parts=UserComponents(doc).ToDictionary(c=>c.Name2);
        foreach(var p in plans) {
            var rod=parts[p.n];
            if(rod.IsFixed()){doc.ClearSelection2(true);RadialCheck(rod.Select4(false,null,false),"Failed to select "+p.n);
                ((IAssemblyDoc)doc).UnfixComponent();doc.ClearSelection2(true);}
            if(p.n!=seed)foreach(var pair in p.guides)RadialMate(doc,FaceReference(doc,pair[0]),FaceReference(doc,pair[1]),0,0,p.n+" guide");
            RadialAxisMate(doc,rod,cam,FaceReference(doc,p.pin),FaceReference(doc,p.wall),radius,"CM_SlotCenter"+Array.IndexOf(spec.rods,p.n));
        }
        doc.EditRebuild3();
        var after=Transforms(doc);
        RadialCheck(initial.All(k=>after.ContainsKey(k.Key)&&PoseValidation.Matches(k.Value,after[k.Key])),"Reconstruction changed the saved starting pose");
        AtomicJson(Path.Combine(Root,"改造.json"),new{seed,radius_m=radius,guide_count=(plans.Length-1)*2,arc_count=plans.Length});
        return plans.ToDictionary(p=>p.n,p=>new[]{p.pin,p.wall});
    }
    IFace2 RadialBearing(IModelDoc2 doc,IComponent2 wheel,IComponent2 support) {
        var mates=EGPairMates(doc,wheel,support).Select(f=>(IMate2)f.GetSpecificFeature2()).Where(m=>m.Type==1).ToArray();
        RadialCheck(mates.Length==1,"Required one concentric bearing: "+wheel.Name2);
        var mate=mates[0];
        var entity=Enumerable.Range(0,mate.GetMateEntityCount()).Select(i=>mate.MateEntity(i))
            .First(e=>((IComponent2)e.ReferenceComponent).Name2==wheel.Name2);
        var face=entity.Reference as IFace2;
        if(face!=null && ((ISurface)face.GetSurface()).IsCylinder())return face;
        var circle=entity.Reference as IEdge;
        var curve=circle==null?null:circle.GetCurve() as ICurve;
        RadialCheck(curve!=null&&curve.IsCircle(),"Bearing does not reference a cylinder or circular edge: "+wheel.Name2);
        var p=(double[])curve.CircleParams;
        var pose=(double[])wheel.GetTotalTransform(false).ArrayData;
        var anchor=ApplyPose(pose,p.Take(3).ToArray(),true);
        var axis=ApplyPose(pose,p.Skip(3).Take(3).ToArray(),false);
        face=GTCylinder(doc,wheel,anchor,axis);
        RadialCheck(GTGap((double[])MateGeometry(doc,face,wheel)["reference_point_global_m"],anchor,axis)<1e-6,"Bearing face offset");
        return face;
    }
    public object SolveRadialSlotCycle() {
        var spec=Json.Deserialize<RadialSpec>(File.ReadAllText(Path.Combine(Root,"radial.json")));
        var dir=Path.Combine(Root,"assembly");
        var files=Directory.GetFiles(dir);
        var path=files.Single(p=>Path.GetExtension(p).Equals(".sldasm",StringComparison.OrdinalIgnoreCase));
        RadialCheck(Sw.GetDocumentCount()==0,"Expected dedicated empty instance");
        Sw.SetCurrentWorkingDirectory(dir);LoadUserMotion();Sw.Visible=true;
        int errors=0,warnings=0;
        Func<IModelDoc2> open=()=>{
            var d=(IModelDoc2)Sw.OpenDoc6(path,2,1,"",ref errors,ref warnings);
            RadialCheck(d!=null&&errors==0,"Open error "+errors);
            var refs=UserComponents(d);
            RadialCheck(refs.All(c=>!c.IsSuppressed()&&c.GetModelDoc2()!=null)&&
                new HashSet<string>(files.Where(p=>p!=path),StringComparer.OrdinalIgnoreCase).SetEquals(refs.Select(c=>c.GetPathName())),
                "Private file references do not match input");
            return d;
        };
        var doc=open();var parts=UserComponents(doc).ToDictionary(c=>c.Name2);
        var support=parts[spec.support];var pinion=parts[spec.pinion];var cam=parts[spec.cam];
        RadialCheck(support.IsFixed()&&!pinion.IsFixed()&&!cam.IsFixed(),"Invalid ground or gear role");
        RadialCheck(EGPairMates(doc,pinion,cam).Any(f=>((IMate2)f.GetSpecificFeature2()).Type==10)&&
            spec.rods.Any(n=>EGPairMates(doc,parts[n],cam).Any(f=>((IMate2)f.GetSpecificFeature2()).Type==21)),
            "Missing gear or slot mate");
        var driveFace=RadialBearing(doc,pinion,support);
        var camFace=RadialBearing(doc,cam,support);
        var geometry=MateGeometry(doc,camFace,cam);
        var center=(double[])geometry["reference_point_global_m"];var axis=(double[])geometry["axis_global"];
        var starts=spec.rods.ToDictionary(n=>n,n=>GTCenter(parts[n]));
        var inventory=parts.Values.Select(c=>new{instance=c.Name2,center=GTCenter(c),pose=(double[])c.GetTotalTransform(false).ArrayData,
            faces=Faces(c).Where(f=>{var s=(ISurface)f.GetSurface();return s.IsCylinder()||s.IsPlane();})
                .Select(f=>{var g=MateGeometry(doc,f,c);return new{kind=g["kind"],point=g["reference_point_global_m"],axis=g["axis_global"],area=f.GetArea(),
                    radius=((ISurface)f.GetSurface()).IsCylinder()?((double[])((ISurface)f.GetSurface()).CylinderParams)[6]:0};}).ToArray()}).ToArray();
        var mateEvidence=BasicMateFeatures(doc).Select(f=>{var m=(IMate2)f.GetSpecificFeature2();return new{name=f.Name,type=m.Type,entities=
            Enumerable.Range(0,m.GetMateEntityCount()).Select(i=>MateReferenceEvidence(doc,m.MateEntity(i))).ToArray()};}).ToArray();
        AtomicJson(Path.Combine(Root,"连接几何.json"),new{inventory,mates=mateEvidence});
        var guideReferences=RebuildRadialGuides(doc,spec,axis);
        parts=UserComponents(doc).ToDictionary(c=>c.Name2);
        support=parts[spec.support];pinion=parts[spec.pinion];cam=parts[spec.cam];
        driveFace=RadialBearing(doc,pinion,support);
        var colors=new Dictionary<string,object>();
        foreach(var group in parts.Values.GroupBy(c=>c.GetPathName())) {
            var c=group.First();var part=(IModelDoc2)c.GetModelDoc2();
            var before=part.MaterialPropertyValues as double[];
            var color=c.Name2==spec.support?new[]{.28,.43,.55}:c.Name2==spec.cam?new[]{.82,.52,.18}:
                c.Name2==spec.pinion?new[]{.72,.20,.16}:new[]{.18,.60,.54};
            bool assigned=before==null||before.Length!=9||before.Take(3).Any(v=>v<0||v>1);
            if(assigned) {
                part.MaterialPropertyValues=color.Concat(new[]{.3,.8,.4,.3,0,0}).ToArray();
                Save(part,part.GetPathName());
            }
            colors[Path.GetFileName(group.Key)]=new{before,after=part.MaterialPropertyValues,assigned};
        }
        var iso=SetRadialIsometric(doc);
        doc.SetSaveFlag();Save(doc,path);
        var mgr=(IMotionStudyManager)doc.Extension.GetMotionStudyManager();
        string name="五杆同步伸缩";
        RadialCheck(!Names(mgr).Contains(name),"Study already exists");
        var study=(IMotionStudy)mgr.CreateMotionStudy();study.Name=name;
        RadialCheck(study.Activate(),"Study activation failed");study.StudyType=4;
        RadialCheck(study.StudyType==4,"Motion Analysis unavailable");
        var motor=(ISimulationMotorFeatureData)study.CreateDefinition(78);
        motor.DirectionReference=driveFace;motor.Location=driveFace;motor.RelativeComponent=(Component2)support;
        motor.InterpolatedMotor((int)swSimulationMotorDriveType_e.swSimulationMotorDrive_Displacement,(int)swInterpolationType_e.swCubicInterpolation);
        string spline=Path.Combine(Root,"rotary-displacement.csv");
        File.WriteAllLines(spline,Enumerable.Range(0,81).Select(i=>(i/20.0).ToString("R",CultureInfo.InvariantCulture)+","+
            (spec.angle*Math.PI/360*(1-Math.Cos(Math.PI*i/40))).ToString("R",CultureInfo.InvariantCulture)));
        RadialCheck(motor.LoadSplineData(spline)&&study.CreateFeature(motor)!=null,"Rotary motor creation failed");
        var props=(IMotionStudyProperties)study.GetProperties(4);
        if(study.GetDuration()!=4)study.SetDuration(4);
        if(props.GetFrameRate()!=20)props.SetFrameRate(20);
        RadialCheck(props.GetFrameRate()==20&&Math.Abs(study.GetDuration()-4)<1e-8,"Time grid rejected");
        SetRadialIsometric(doc);
        var initial=Transforms(doc);
        RadialCheck(study.Calculate(),"Motion Calculate returned false");
        var result=(IMotionStudyResults)study.GetResults(4);
        RadialCheck(result!=null&&!result.IsOutOfDate(),"Motion cache unavailable");
        var pinLocals=guideReferences.ToDictionary(k=>k.Key,k=>RadialParams(FaceReference(doc,k.Value[0]),true).Take(3).ToArray());
        var wallFaces=guideReferences.ToDictionary(k=>k.Key,k=>FaceReference(doc,k.Value[1]));
        var framesDir=Directory.CreateDirectory(Path.Combine(Root,"frames")).FullName;
        var camRadii=new Dictionary<string,double>();
        int animationFrames=0;
        var rows=new List<object>();var excursions=new List<double[]>();double actualPinion=0,actualCam=0,maxWallError=0;
        for(int i=0;i<=80;i++){
            SelectPlaybackTime(study,i/20.0,4,i,"radial");
            var poses=Transforms(doc);var delta=new double[spec.rods.Length];int j=0;
            foreach(string n in spec.rods) {
                var a=initial[n];var b=poses[n];
                var move=GTSub(b.Skip(9).Take(3).ToArray(),a.Skip(9).Take(3).ToArray());
                RadialCheck(RotationIncrement(a,b).Sum(x=>x*x)<1e-6,"Rod tipped: "+n);
                double r=GTGap(starts[n],center,axis);
                var v=GTSub(starts[n],center);var direction=v.Zip(axis,(x,y)=>(x-y*GTDot(v,axis))/r).ToArray();
                delta[j++]=1000*GTDot(move,direction);
                var cm=poses[spec.cam];var relative=GTSub(ApplyPose(b,pinLocals[n],true),cm.Skip(9).Take(3).ToArray());
                var local=Enumerable.Range(0,3).Select(k=>GTDot(relative,cm.Skip(k*3).Take(3).ToArray())/cm[12]).ToArray();
                var wall=wallFaces[n];
                var onFace=wall.GetClosestPointOn(local[0],local[1],local[2]) as double[];
                RadialCheck(onFace!=null&&onFace.Length>=3,"Slot surface measurement failed");
                var gap=GTSub(local,onFace.Take(3).ToArray());double separation=Math.Sqrt(GTDot(gap,gap));
                var cylinder=RadialParams(wall,true);
                double projected=GTGap(local,cylinder.Take(3).ToArray(),cylinder.Skip(3).Take(3).ToArray());
                if(i==0)camRadii[n]=projected;
                RadialCheck(Math.Abs(projected-camRadii[n])<.00005,"Pin-to-slot-center distance changed: "+n);
                maxWallError=Math.Max(maxWallError,1000*Math.Abs(separation-Math.Abs(cylinder[6]-projected)));
            }
            double pa=Math.Sqrt(RotationIncrement(initial[spec.pinion],poses[spec.pinion]).Sum(x=>x*x))*180/Math.PI;
            double ca=Math.Sqrt(RotationIncrement(initial[spec.cam],poses[spec.cam]).Sum(x=>x*x))*180/Math.PI;
            actualPinion=Math.Max(actualPinion,pa);actualCam=Math.Max(actualCam,ca);
            rows.Add(new{time_s=i/20.0,pinion_angle_deg=pa,cam_angle_deg=ca,radial_mm=delta,poses});
            if(i%2==0){
                string bmp=Path.Combine(framesDir,"frame.bmp");
                RadialCheck(doc.SaveBMP(bmp,800,600),"Frame export failed");
                using(var image=new Bitmap(bmp))image.Save(Path.Combine(framesDir,(i/2).ToString("D4")+".gif"),ImageFormat.Gif);
                File.Delete(bmp);
                animationFrames++;
            }
            excursions.Add(delta);
        }
        AtomicJson(Path.Combine(Root,"轨迹.json"),new{rods=spec.rods,rows,colors});
        var mid=excursions[40];var end=excursions[80];
        RadialCheck(maxWallError<.05,"Follower outside finite slot wall by mm="+maxWallError);
        RadialCheck(RadialMotionEvidence.Matches(excursions,spec.rods.Length,spec.angle,actualPinion,actualCam),
            "Output check failed: mid="+Json.Serialize(mid)+" end="+Json.Serialize(end)+" pinion="+actualPinion+" cam="+actualCam);
        study.Stop();study.SetTime(0);iso=SetRadialIsometric(doc);
        doc.SetSaveFlag();Save(doc,path);
        CloseUserDocuments(files);
        doc=open();mgr=(IMotionStudyManager)doc.Extension.GetMotionStudyManager();study=(IMotionStudy)mgr.GetMotionStudy(name);
        RadialCheck(study!=null&&study.Activate()&&study.StudyType==4,"Reopened Motion study unavailable");
        System.Windows.Forms.Application.DoEvents();
        var view=RadialCamera(doc);
        AtomicJson(Path.Combine(Root,"正等轴测视图.json"),new{expected=iso,reopened=view});
        RadialCheck(view.Zip(iso,(a,b)=>Math.Abs(a-b)).Max()<.0001,"Saved isometric orientation changed on reopen "+Json.Serialize(view));
        bool cached=study.SetTime(Argument(2,4));System.Windows.Forms.Application.DoEvents();
        cached=Math.Abs(study.GetTime()-2)<1e-7;
        if(!cached) {
            study.Stop();RadialCheck(study.Calculate(),"Reopened saved study failed to recalculate");
        }
        SelectPlaybackTime(study,2,4,40,"reopen_mid");
        var reopened=Transforms(doc);
        foreach(var n in spec.rods) {
            var travel=GTSub(reopened[n].Skip(9).Take(3).ToArray(),initial[n].Skip(9).Take(3).ToArray());
            RadialCheck(Math.Abs(Math.Sqrt(GTDot(travel,travel))*1000-Math.Abs(mid[Array.IndexOf(spec.rods,n)]))<.15,"Reopen output differs: "+n);
        }
        SelectPlaybackTime(study,0,4,0,"reopen_zero");
        var zero=Transforms(doc);
        RadialCheck(initial.All(p=>PoseValidation.Matches(p.Value,zero[p.Key])),"Reopened origin differs");
        var materials=UserComponents(doc).GroupBy(c=>c.GetPathName()).ToDictionary(g=>Path.GetFileName(g.Key),g=>{
            var c=g.First();string database;return ((IPartDoc)c.GetModelDoc2()).GetMaterialPropertyName2(c.ReferencedConfiguration,out database);
        });
        return new{study=name,duration_s=4,frames=rows.Count,animation_frames=animationFrames,cam_deg=actualCam,pinion_deg=actualPinion,rods=spec.rods,radial_mid_mm=mid,radial_return_mm=end,colors,
            materials,isometric_orientation_reopened=true,max_finite_slot_error_mm=maxWallError,trajectory=Path.Combine(Root,"轨迹.json"),
            saved_study_reopened=true,saved_cache_reopened=cached,recalculated_on_reopen=!cached};
    }
}
