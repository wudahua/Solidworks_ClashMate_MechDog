using System;
using System.IO;
using System.Linq;
using System.Collections.Generic;
using SolidWorks.Interop.sldworks;

// A single document/configuration is edited per declared transaction. The full
// imported file set remains in every checkpoint, including the outer assembly.
public partial class Cad {
    class ConnectionLayerState {
        public string Root,Selected,Instance,Configuration,ProtectedParameters;
        public bool LimitedPivot;
        public Dictionary<string,double[]> RootPoses;
        public Dictionary<string,string> PartFiles;
    }
    readonly Dictionary<string,ConnectionLayerState> connectionLayers=new Dictionary<string,ConnectionLayerState>();
    bool UniqueLimitedLeaf(IComponent2 selected,IComponent2[] all) {
        if(selected.Solving!=1||all.Length>128)return false;
        var child=selected.GetModelDoc2() as IModelDoc2;
        if(child==null||child.GetType()!=2)return false;
        var items=UserComponents(child);
        if(items.Length<4||items.Length>32||items.Any(c=>!(c.GetModelDoc2() is IPartDoc))||items.Count(c=>c.IsFixed())!=1)return false;
        foreach(var c in all.Where(c=>c.GetPathName().EndsWith(".sldasm",StringComparison.OrdinalIgnoreCase))) {
            bool onPath=c.Name2==selected.Name2||selected.Name2.StartsWith(c.Name2+"/",StringComparison.Ordinal);
            if(c.Solving!=(onPath?1:0)||all.Count(v=>String.Equals(v.GetPathName(),c.GetPathName(),StringComparison.OrdinalIgnoreCase))!=1)return false;
        }
        var angles=BasicMateFeatures(child).Where(f=>!EGSuppressed(f)&&((IMate2)f.GetSpecificFeature2()).Type==6).ToArray();
        return angles.Length==1&&ProbeWorkingState.NonlinearParameters(angles[0],(IMate2)angles[0].GetSpecificFeature2(),6)!=null;
    }
    // Restoring the trial closes every document. When the selected child
    // reopens first, SOLIDWORKS regenerates face IDs in its parent context.
    // Freeze each non-target file byte for byte, including the serialized mate
    // definitions. Compare live feature/owner/configuration/health as well.
    // This is NOT a reference signature for editing the parent document.
    string FrozenOuterMates(IModelDoc2 doc,string selectedInstance) {
        var features=BasicMateFeatures(doc).OrderBy(f=>f.GetID()).ToArray();
        var rows=new List<object>();
        foreach(var feature in features) {
            var mate=(IMate2)feature.GetSpecificFeature2();
            var bindings=new List<object>();
            for(int i=0;i<mate.GetMateEntityCount();i++) {
                var e=mate.MateEntity(i);
                var c=e==null?null:e.ReferenceComponent as IComponent2;
                if(c==null)throw new CadFault("CONNECTION_REFERENCE_INVALID","外层配合没有可核对的引用归属。");
                bool root=c.IsRoot(),available=e.Reference!=null;
                if(!available) {
                    var other=mate.GetMateEntityCount()==2?mate.MateEntity(1-i):null;
                    var opposite=other==null?null:other.ReferenceComponent as IComponent2;
                    if(selectedInstance==null||!root||e.ReferenceType2!=2||(mate.Type!=0&&mate.Type!=1)||EGSuppressed(feature)
                       ||opposite==null||opposite.IsRoot()||other.Reference==null||
                       opposite.Name2.Split('/')[0]==selectedInstance.Split('/')[0])
                        throw new CadFault("CONNECTION_REFERENCE_INVALID","外层配合参考不可读，未通过冻结范围核验。");
                } else {
                    // Every originally readable reference must still be readable.
                    ProbeWorkingState.MateReferenceIdentity(doc,feature,mate,i);
                }
                bindings.Add(new {index=i,owner=c.Name2,owner_id=root?0:c.GetID(),root,available,type=e.ReferenceType2});
            }
            rows.Add(new {feature=feature.GetID(),name=feature.Name,bindings});
        }
        return Json.Serialize(new {file=FileHash(doc.GetPathName()),health=ProbeWorkingState.MateHealthIdentity(doc,features),
            mates=ProbeWorkingState.MateIdentity(doc,features,false),references=rows});
    }
    string ConnectionLayerProtectedParameters(UserModel m,IModelDoc2 root,ConnectionLayerState state) {
        string selected=state.Selected;bool limited=state.LimitedPivot;
        var all=UserComponents(root);var documents=new Dictionary<string,IModelDoc2>(StringComparer.OrdinalIgnoreCase);
        documents[root.GetPathName()]=root;
        foreach(var c in all) {
            var d=c.GetModelDoc2() as IModelDoc2;
            if(c.IsSuppressed()||c.IsVirtual||c.IsSpeedPak||d==null||!m.Files.Contains(c.GetPathName(),StringComparer.OrdinalIgnoreCase))
                throw new CadFault("CONNECTION_SCOPE_UNSUPPORTED","分层检查要求全部节点完整解析并位于当前隔离副本。");
            if(d.GetType()==2) {
                if((!limited&&c.Solving!=0)||d.ConfigurationManager.ActiveConfiguration.Name!=c.ReferencedConfiguration)
                    throw new CadFault("CONNECTION_SCOPE_UNSUPPORTED","子装配须保持原有刚性及匹配配置，未自动切换。");
                documents[d.GetPathName()]=d;
            }
        }
        if(limited&&!UniqueLimitedLeaf(all.Single(c=>String.Equals(c.GetPathName(),selected,StringComparison.OrdinalIgnoreCase)),all))
            throw new CadFault("CONNECTION_SCOPE_UNSUPPORTED","柔性层级不再符合唯一限位支链要求。");
        var rows=new SortedDictionary<string,object>(StringComparer.OrdinalIgnoreCase);
        foreach(var pair in documents)if(!String.Equals(pair.Key,selected,StringComparison.OrdinalIgnoreCase)) {
            var doc=pair.Value;RequireMatesHealthy(doc);
            rows[pair.Key]=new {configuration=doc.ConfigurationManager.ActiveConfiguration.Name,
                parameters=ImportMateParameters(doc),references=limited
                    ?FrozenOuterMates(doc,String.Equals(pair.Key,root.GetPathName(),StringComparison.OrdinalIgnoreCase)?state.Instance:null)
                    :ProbeWorkingState.MateIdentity(doc),
                direct_children=(((IAssemblyDoc)doc).GetComponents(true) as object[]??new object[0]).Cast<IComponent2>()
                    .OrderBy(c=>c.Name2,StringComparer.Ordinal).Select(c=>new{instance=c.Name2,path=c.GetPathName(),
                        configuration=c.ReferencedConfiguration,fixed_component=c.IsFixed(),solving=c.Solving}).ToArray()};
        }
        return Json.Serialize(rows);
    }
    // Two mirrored paths must resolve to the same two document/configuration pairs.
    // Only the root receives a motor. No changes to the shared definitions.
    bool HasPairedDrive(UserModel m,IModelDoc2 doc) {
        return m.Drives.Values.Any(d=>d.Kind=="rotary"&&!String.IsNullOrEmpty(d.ReferenceComponentId))&&HasPairedLayers(doc);
    }
    bool HasPairedLayers(IModelDoc2 doc) {
        var assemblies=UserComponents(doc).Where(c=>c.GetPathName().EndsWith(".sldasm",StringComparison.OrdinalIgnoreCase)).ToArray();
        var flex=assemblies.Where(c=>c.Solving==1).ToArray();
        var leaf=flex.FirstOrDefault(c=>c.Name2.Contains("/"));
        return leaf!=null&&PairedPinPath(leaf,flex,assemblies);
    }
    bool HasFlexibleLayers(IModelDoc2 doc) {
        return UserComponents(doc).Any(c=>c.GetPathName().EndsWith(".sldasm",StringComparison.OrdinalIgnoreCase)&&c.Solving==1);
    }
    static bool IsFlexibleChildFloating(IComponent2 c) {
        var parent=c==null?null:c.GetParent() as IComponent2;
        if(parent==null||parent.Solving!=1)return false;
        var parentDoc=parent.GetModelDoc2() as IModelDoc2;
        if(parentDoc==null||parentDoc.GetType()!=2||parentDoc.ConfigurationManager.ActiveConfiguration.Name!=parent.ReferencedConfiguration)return false;
        string leaf=c.Name2.StartsWith(parent.Name2+"/",StringComparison.Ordinal)?c.Name2.Substring(parent.Name2.Length+1):null;
        if(string.IsNullOrEmpty(leaf)||leaf.Contains("/"))return false;
        var direct=(((IAssemblyDoc)parentDoc).GetComponents(true) as object[]??new object[0]).Cast<IComponent2>()
            .SingleOrDefault(v=>v.Name2==leaf);
        return direct!=null&&!direct.IsFixed();
    }
    static bool IsRigidOrPartChild(IComponent2 c) {
        if(c==null||c.IsSuppressed()||c.IsVirtual||c.IsSpeedPak)return false;
        var d=c.GetModelDoc2() as IModelDoc2;
        if(d==null)return false;
        if(d is IPartDoc)return true;
        return d.GetType()==2&&c.Solving==0&&d.ConfigurationManager.ActiveConfiguration.Name==c.ReferencedConfiguration;
    }
    // Only the explicit, restore-only bidirectional experiment may measure a
    // top-level two-part cylinder as spin-free. No nested or extra active mates.
    void BindTrialCylinder(UserModel model,IModelDoc2 doc,UserDrive drive) {
        if(drive==null||drive.Guide!=null||drive.Kind!="linear"||drive.AxisLocal==null||
           String.IsNullOrEmpty(drive.ReferenceComponentId)||drive.ComponentId==drive.ReferenceComponentId)return;
        var parts=UserComponents(doc);
        if(parts.Length!=2||parts.Any(c=>!ConnectionTopLevel(c)||!IsRigidOrPartChild(c)||
            !(c.GetModelDoc2() is IPartDoc)||!model.Files.Contains(c.GetPathName(),StringComparer.OrdinalIgnoreCase)))return;
        var moving=ResolveUserComponent(model,doc,drive.ComponentId);
        var reference=ResolveUserComponent(model,doc,drive.ReferenceComponentId);
        if(moving.IsFixed()||!reference.IsFixed())return;
        var active=EGAllMates(doc).Where(f=>!EGSuppressed(f)).ToArray();
        if(active.Length!=1)return;
        var feature=active[0];
        bool warning;
        if(feature.GetErrorCode2(out warning)!=0||warning)return;
        var mate=feature.GetSpecificFeature2() as IMate2;
        if(mate==null||mate.Type!=1||mate.GetMateEntityCount()!=2)return;
        var data=feature.GetDefinition() as IConcentricMateFeatureData;
        if(data==null||data.LockRotation)return;
        var axis=RelativeMotion.Unit(drive.AxisLocal);
        double[] point=null;
        bool referenceSeen=false;
        for(int i=0;i<2;i++){
            var entity=mate.MateEntity(i);
            var part=entity.ReferenceComponent as IComponent2;
            double[] p,a;
            if(part==null||part.IsRoot()||!ConcentricEntityAxisLocal(part,entity,out p,out a))return;
            if(part.Name2==reference.Name2)referenceSeen=true;
            if(part.Name2==moving.Name2&&Math.Abs(GTDot(a,axis))>1-1e-12)point=p;
        }
        if(point!=null&&referenceSeen)drive.Guide=new RelativeMotion.LinearGuide(point,feature.GetID(),true,false,null);
    }
    static bool ConcentricEntityAxisLocal(IComponent2 component,IMateEntity2 entity,out double[] pointLocal,out double[] axisLocal) {
        pointLocal=null;axisLocal=null;
        if(component==null||component.IsRoot()||entity==null)return false;
        object reference=entity.Reference;
        var face=reference as IFace2;
        if(face!=null) {
            var surface=face.GetSurface() as ISurface;
            if(surface!=null&&surface.IsCylinder()) {
                var p=surface.CylinderParams as double[];
                if(p!=null&&p.Length>=6&&!p.Take(6).Any(v=>double.IsNaN(v)||double.IsInfinity(v))) {
                    double norm=Math.Sqrt(p[3]*p[3]+p[4]*p[4]+p[5]*p[5]);
                    if(norm>=1e-12) {
                        pointLocal=new[]{p[0],p[1],p[2]};
                        axisLocal=new[]{p[3]/norm,p[4]/norm,p[5]/norm};
                        return true;
                    }
                }
            }
            return false;
        }
        var edge=reference as IEdge;
        if(edge!=null) {
            var curve=edge.GetCurve() as ICurve;
            if(curve!=null&&curve.IsCircle()) {
                var d=curve.CircleParams as double[];
                if(d!=null&&d.Length==7&&!d.Any(v=>double.IsNaN(v)||double.IsInfinity(v))&&d[6]>0) {
                    double norm=Math.Sqrt(d[3]*d[3]+d[4]*d[4]+d[5]*d[5]);
                    if(norm>=1e-12) {
                        pointLocal=new[]{d[0],d[1],d[2]};
                        axisLocal=new[]{d[3]/norm,d[4]/norm,d[5]/norm};
                        return true;
                    }
                }
            }
            return false;
        }
        return DatumAxisLocal(component,entity,out pointLocal,out axisLocal);
    }
    static bool PlanarEntityNormalLocal(IComponent2 component,IMateEntity2 entity,out double[] normalLocal) {
        normalLocal=null;
        if(component==null||component.IsRoot()||entity==null)return false;
        var face=entity.Reference as IFace2;
        if(face!=null) {
            var surface=face.GetSurface() as ISurface;
            if(surface!=null&&surface.IsPlane()) {
                var p=surface.PlaneParams as double[];
                if(p!=null&&p.Length>=3&&!p.Take(3).Any(v=>double.IsNaN(v)||double.IsInfinity(v))) {
                    double norm=Math.Sqrt(p[0]*p[0]+p[1]*p[1]+p[2]*p[2]);
                    if(norm>=1e-12) {
                        normalLocal=new[]{p[0]/norm,p[1]/norm,p[2]/norm};
                        return true;
                    }
                }
            }
            return false;
        }
        if(entity.ReferenceType2==(int)SolidWorks.Interop.swconst.swSelectType_e.swSelDATUMPLANES) {
            var feature=entity.Reference as IFeature;
            var plane=entity.Reference as IRefPlane;
            if(plane==null&&feature!=null) {
                var part=component.GetModelDoc2() as IModelDoc2;
                var local=part==null||part.GetType()!=1?null:((IPartDoc)part).FeatureByName(feature.Name) as IFeature;
                plane=local==null?null:local.GetSpecificFeature2() as IRefPlane;
            }
            var t=plane==null?null:plane.Transform;
            var arr=t==null?null:t.ArrayData as double[];
            if(arr!=null&&arr.Length>=9&&!arr.Skip(6).Take(3).Any(v=>double.IsNaN(v)||double.IsInfinity(v))) {
                double norm=Math.Sqrt(arr[6]*arr[6]+arr[7]*arr[7]+arr[8]*arr[8]);
                if(norm>=1e-12) {
                    normalLocal=new[]{arr[6]/norm,arr[7]/norm,arr[8]/norm};
                    return true;
                }
            }
        }
        return false;
    }
    static bool DatumAxisLocal(IComponent2 component,IMateEntity2 entity,out double[] pointLocal,out double[] axisLocal) {
        pointLocal=null;axisLocal=null;
        if(component==null||component.IsRoot()||entity==null||entity.ReferenceType2!=(int)SolidWorks.Interop.swconst.swSelectType_e.swSelDATUMAXES)return false;
        object reference=entity.Reference;var feature=reference as IFeature;var datum=reference as IRefAxis;
        if(datum==null&&feature!=null) {
            var part=component.GetModelDoc2() as IModelDoc2;
            var local=part==null||part.GetType()!=1?null:((IPartDoc)part).FeatureByName(feature.Name) as IFeature;
            datum=local==null?null:local.GetSpecificFeature2() as IRefAxis;
        }
        if(datum==null)return false;
        var values=datum.GetRefAxisParams() as double[];
        if(values==null||values.Length!=6)return false;
        pointLocal=values.Take(3).ToArray();
        var raw=values.Skip(3).Zip(pointLocal,(x,y)=>x-y).ToArray();
        double norm=Math.Sqrt(raw.Sum(v=>v*v));
        if(norm<1e-12||Double.IsNaN(norm))return false;
        axisLocal=raw.Select(v=>v/norm).ToArray();
        return true;
    }
    bool PairedPinPath(IComponent2 parent,IComponent2[] flex,IComponent2[] assemblies) {
        var roots=flex.Where(c=>!c.Name2.Contains("/")).ToArray();
        var leaves=flex.Where(c=>c.Name2.Contains("/")).ToArray();
        if(flex.Length!=4||roots.Length!=2||leaves.Length!=2||!leaves.Any(c=>c.Name2==parent.Name2))return false;
        foreach(var pair in new[]{roots,leaves}) {
            if(!String.Equals(pair[0].GetPathName(),pair[1].GetPathName(),StringComparison.OrdinalIgnoreCase)||
               pair[0].ReferencedConfiguration!=pair[1].ReferencedConfiguration||
               assemblies.Count(c=>String.Equals(c.GetPathName(),pair[0].GetPathName(),StringComparison.OrdinalIgnoreCase))!=2)return false;
        }
        var suffix=parent.Name2.Substring(parent.Name2.IndexOf('/'));
        return suffix.LastIndexOf('/')==0&&roots.All(c=>leaves.Count(l=>l.Name2==c.Name2+suffix)==1);
    }
    bool OppositeLimitedLink(IFeature[] features,IComponent2[] local,string moving,string reference,double angle) {
        var links=new Dictionary<string,List<string>>();
        string support=null;
        foreach(var feature in features) {
            var mate=feature.GetSpecificFeature2() as IMate2;
            if(mate==null||EGSuppressed(feature))return false;
            if(mate.Type!=1&&mate.Type!=6&&mate.Type!=0)continue;
            if(mate.GetMateEntityCount()!=2)continue;
            var u=mate.MateEntity(0).ReferenceComponent as IComponent2;
            var v=mate.MateEntity(1).ReferenceComponent as IComponent2;
            if(u==null||v==null||u.IsRoot()||v.IsRoot()||u.Name2==v.Name2)continue;
            if(mate.Type==6) {
                if(support!=null||(u.Name2!=moving&&v.Name2!=moving))return false;
                support=u.Name2==moving?v.Name2:u.Name2;
                var data=ProbeWorkingState.NonlinearParameters(feature,mate,6);
                if(data==null||!((double)data["maximum_angle_rad"]-(double)data["minimum_angle_rad"]>=angle)||
                   !local.Any(c=>c.Name2==support&&c.IsFixed()))return false;
            } else if(mate.Type==1) {
                var data=feature.GetDefinition() as IConcentricMateFeatureData;
                if(data==null||data.LockRotation)continue;
                foreach(var k in new[]{u.Name2,v.Name2}) {
                    if(!links.ContainsKey(k))links.Add(k,new List<string>());
                    links[k].Add(k==u.Name2?v.Name2:u.Name2);
                }
            } else {
                double[] p0,a0,p1,a1;
                if(!DatumAxisLocal(u,mate.MateEntity(0),out p0,out a0)||!DatumAxisLocal(v,mate.MateEntity(1),out p1,out a1))continue;
                foreach(var k in new[]{u.Name2,v.Name2}) {
                    if(!links.ContainsKey(k))links.Add(k,new List<string>());
                    links[k].Add(k==u.Name2?v.Name2:u.Name2);
                }
            }
        }
        if(support==null||!links.ContainsKey(moving)||!links.ContainsKey(support))return false;
        var paths=links[moving].Intersect(links[support]).ToArray();
        return paths.Length==2&&paths.Contains(reference)&&links[moving].Count==2&&
            paths.All(k=>links[support].Count(s=>s==k)==1&&local.Any(c=>c.Name2==k&&!c.IsFixed()));
    }
    static bool HasRootPlaneAngleLimit(IFeature[] features,string movingName,double requiredSpanRad) {
        // Check healthy limit_angle referencing the subassembly root datum (IsRoot)
        // on either the driven component itself or a component coaxially linked to it.
        var linked=new HashSet<string>(StringComparer.Ordinal){movingName};
        foreach(var feature in features) {
            if(EGSuppressed(feature))continue;
            var mate=feature.GetSpecificFeature2() as IMate2;
            if(mate==null||mate.Type!=1||mate.GetMateEntityCount()!=2)continue;
            var u=mate.MateEntity(0).ReferenceComponent as IComponent2;
            var v=mate.MateEntity(1).ReferenceComponent as IComponent2;
            if(u==null||v==null||u.IsRoot()||v.IsRoot())continue;
            if(u.Name2==movingName)linked.Add(v.Name2);
            else if(v.Name2==movingName)linked.Add(u.Name2);
        }
        foreach(var feature in features) {
            if(EGSuppressed(feature))continue;
            var mate=feature.GetSpecificFeature2() as IMate2;
            if(mate==null||mate.Type!=6||mate.GetMateEntityCount()!=2)continue;
            var u=mate.MateEntity(0).ReferenceComponent as IComponent2;
            var v=mate.MateEntity(1).ReferenceComponent as IComponent2;
            if(u==null||v==null||u.IsRoot()==v.IsRoot())continue;
            string partName=u.IsRoot()?v.Name2:u.Name2;
            if(!linked.Contains(partName))continue;
            var data=ProbeWorkingState.NonlinearParameters(feature,mate,6);
            if(data!=null&&(double)data["maximum_angle_rad"]-(double)data["minimum_angle_rad"]>=requiredSpanRad)
                return true;
        }
        return false;
    }
    object FlexiblePinTrial(UserModel model,IModelDoc2 doc,UserDrive drive,double duration,string[] blockers) {
        if(drive==null||(drive.Kind!="rotary"&&drive.Kind!="linear")||String.IsNullOrEmpty(drive.ReferenceComponentId)||
           !(duration>0&&duration<=1&&drive.Speed>0)||blockers.Length==0||
           blockers.Any(v=>!v.StartsWith("FLEXIBLE_SUBASSEMBLY_NOT_VALIDATED ",StringComparison.Ordinal)))return null;
        if(drive.Kind=="rotary"&&drive.Speed*duration*6>7)return null;
        if(drive.Kind=="linear"&&drive.Speed*duration>5.0)return null;
        var all=UserComponents(doc);
        if(!FlexibleTrialNodeBudgetAllowed(all.Length)||all.Any(c=>c.IsSuppressed()||c.IsVirtual||c.IsSpeedPak||c.GetModelDoc2()==null||
            !model.Files.Contains(c.GetPathName(),StringComparer.OrdinalIgnoreCase)))return null;
        var moving=ResolveUserComponent(model,doc,drive.ComponentId);
        var other=ResolveUserComponent(model,doc,drive.ReferenceComponentId);
        var parent=moving.GetParent() as IComponent2;var peer=other.GetParent() as IComponent2;
        if(parent==null||peer==null||peer.Name2!=parent.Name2||moving.Name2==other.Name2||parent.Solving!=1)return null;
        var assemblies=all.Where(c=>((IModelDoc2)c.GetModelDoc2()).GetType()==2).ToArray();
        var flexible=assemblies.Where(c=>c.Solving==1).ToArray();
        if(flexible.Length!=blockers.Length||!flexible.Any(c=>c.Name2==parent.Name2))return null;
        int ancestorFlexible=0;
        foreach(var c in assemblies) {
            var sub=(IModelDoc2)c.GetModelDoc2();
            if(sub.ConfigurationManager.ActiveConfiguration.Name!=c.ReferencedConfiguration)return null;
            bool ancestor=parent.Name2==c.Name2||parent.Name2.StartsWith(c.Name2+"/",StringComparison.Ordinal);
            if(ancestor) {
                if(c.Solving!=1)return null;
                ancestorFlexible++;
                RequireMatesHealthy(sub);
            } else if(c.Solving==1) {
                RequireMatesHealthy(sub);
            }
        }
        int sharedCount=assemblies.Count(v=>String.Equals(v.GetPathName(),parent.GetPathName(),StringComparison.OrdinalIgnoreCase));
        var child=(IModelDoc2)parent.GetModelDoc2();
        var direct=(((IAssemblyDoc)child).GetComponents(true) as object[]??new object[0]).Cast<IComponent2>().ToArray();
        if(direct.Any(c=>!IsRigidOrPartChild(c)))return null;
        var a=direct.SingleOrDefault(c=>parent.Name2+"/"+c.Name2==moving.Name2);
        var b=direct.SingleOrDefault(c=>parent.Name2+"/"+c.Name2==other.Name2);
        if(a==null||b==null||a.IsFixed()||!(a.GetModelDoc2() is IPartDoc)||!(b.GetModelDoc2() is IPartDoc))return null;
        var local=direct;
        string reference;if(!model.Entities.TryGetValue(drive.EntityId,out reference))return null;
        int err;var face=doc.Extension.GetObjectByPersistReference3(Convert.FromBase64String(reference),out err) as IFace2;
        if(err!=0||face==null)return null;
        var owner=((IEntity)face).GetComponent() as IComponent2;
        if(owner==null||owner.Name2!=moving.Name2)return null;
        var childFeatures=BasicMateFeatures(child).ToArray();
        if(drive.Kind=="linear") {
            if(!((ISurface)face.GetSurface()).IsPlane())return null;
            var planeParams=(double[])((ISurface)face.GetSurface()).PlaneParams;
            var axis=RelativeMotion.Unit(planeParams.Take(3).ToArray());
            double requestedTravelMm=drive.Speed*duration;
            int distanceLimits=0,angleLimits=0,coaxialGuides=0,otherPairMates=0;
            double[] guidePoint=null;
            bool unlocked=false;
            int guideFeature=0;
            int? rootAntiRotation=null;
            bool otherMovingConstraint=false;
            var planarGuides=new List<double[]>();
            foreach(var feature in childFeatures) {
                if(EGSuppressed(feature))continue;
                var mate=(IMate2)feature.GetSpecificFeature2();
                int entCount=mate.GetMateEntityCount();
                if(entCount!=2) {
                    // Any multi-entity joint in this branch is outside this
                    // measurement proof, including width/anti-rotation guides.
                    otherMovingConstraint=true;
                    if(mate.Type==11&&entCount==4) {
                        var w0=mate.MateEntity(0).ReferenceComponent as IComponent2;
                        var w1=mate.MateEntity(1).ReferenceComponent as IComponent2;
                        var w2=mate.MateEntity(2).ReferenceComponent as IComponent2;
                        var w3=mate.MateEntity(3).ReferenceComponent as IComponent2;
                        if(w0!=null&&w1!=null&&w2!=null&&w3!=null&&!w0.IsRoot()&&!w1.IsRoot()&&!w2.IsRoot()&&!w3.IsRoot()&&w0.Name2==w1.Name2&&w2.Name2==w3.Name2&&
                           ((w0.Name2==a.Name2&&w2.Name2==b.Name2)||(w0.Name2==b.Name2&&w2.Name2==a.Name2))) {
                            int aIdx=w0.Name2==a.Name2?0:2;
                            double[] nLocal;
                            if(PlanarEntityNormalLocal(aIdx==0?w0:w2,mate.MateEntity(aIdx),out nLocal))
                                planarGuides.Add(nLocal);
                            else otherPairMates++;
                            continue;
                        }
                    }
                    var refNames=new HashSet<string>(StringComparer.Ordinal);
                    for(int ei=0;ei<entCount;ei++) {
                        var rc=mate.MateEntity(ei).ReferenceComponent as IComponent2;
                        if(rc!=null&&!rc.IsRoot())refNames.Add(rc.Name2);
                    }
                    if(refNames.Contains(a.Name2)&&refNames.Contains(b.Name2))otherPairMates++;
                    continue;
                }
                var u=mate.MateEntity(0).ReferenceComponent as IComponent2;var v=mate.MateEntity(1).ReferenceComponent as IComponent2;
                if(u==null||v==null||u.IsRoot()||v.IsRoot()||!((u.Name2==a.Name2&&v.Name2==b.Name2)||(u.Name2==b.Name2&&v.Name2==a.Name2))){
                    if(u==null||v==null||u.Name2==a.Name2||v.Name2==a.Name2)otherMovingConstraint=true;
                    if(mate.Type==3&&u!=null&&v!=null&&u.IsRoot()!=v.IsRoot()&&b.IsFixed()){
                        var part=u.IsRoot()?v:u;
                        var ent=mate.MateEntity(u.IsRoot()?1:0);
                        var datum=mate.MateEntity(u.IsRoot()?0:1);
                        double[] normal;bool warning;
                        if(part.Name2==a.Name2&&datum.ReferenceType2==(int)SolidWorks.Interop.swconst.swSelectType_e.swSelDATUMPLANES
                           &&feature.GetErrorCode2(out warning)==0&&!warning
                           &&PlanarEntityNormalLocal(part,ent,out normal)&&Math.Abs(GTDot(axis,normal))<1e-6)
                            rootAntiRotation=feature.GetID();
                    }
                    continue;
                }
                if(mate.Type==16)return null;
                bool isLimit=feature.GetTypeName2().IndexOf("limit",StringComparison.OrdinalIgnoreCase)>=0;
                if(mate.Type==6) {
                    angleLimits++;
                } else if(mate.Type==5&&isLimit) {
                    var data=ProbeWorkingState.NonlinearParameters(feature,mate,5);
                    if(data==null||(double)data["maximum_distance_m"]-(double)data["minimum_distance_m"]<requestedTravelMm/1000.0)return null;
                    double[] normal;
                    if(!PlanarEntityNormalLocal(u.Name2==a.Name2?u:v,mate.MateEntity(u.Name2==a.Name2?0:1),out normal)
                       ||Math.Abs(GTDot(axis,normal))<1-1e-8)otherMovingConstraint=true;
                    distanceLimits++;
                } else if(mate.Type==1) {
                    var ent=mate.MateEntity(u.Name2==a.Name2?0:1);
                    double[] qPoint,qAxis;
                    if(ConcentricEntityAxisLocal(u.Name2==a.Name2?u:v,ent,out qPoint,out qAxis)&&Math.Abs(GTDot(axis,qAxis))>1-1e-6) {
                        coaxialGuides++;
                        var concentric=feature.GetDefinition() as IConcentricMateFeatureData;
                        bool warning;
                        if(Math.Abs(GTDot(axis,qAxis))>1-1e-12&&feature.GetErrorCode2(out warning)==0&&!warning){
                            guidePoint=qPoint;guideFeature=feature.GetID();
                            unlocked=concentric!=null&&!concentric.LockRotation;
                        }
                    }
                    else otherPairMates++;
                } else if(mate.Type==0) {
                    double[] p0,a0,p1,a1;
                    if(DatumAxisLocal(u,mate.MateEntity(0),out p0,out a0)&&DatumAxisLocal(v,mate.MateEntity(1),out p1,out a1)) {
                        var qAxis=u.Name2==a.Name2?a0:a1;
                        if(Math.Abs(GTDot(axis,qAxis))>1-1e-6)coaxialGuides++;
                        else otherPairMates++;
                    } else {
                        double[] nLocal;
                        if(PlanarEntityNormalLocal(u.Name2==a.Name2?u:v,mate.MateEntity(u.Name2==a.Name2?0:1),out nLocal))
                            planarGuides.Add(nLocal);
                        else otherPairMates++;
                    }
                } else if(mate.Type==3||(mate.Type==5&&!isLimit)) {
                    double[] nLocal;
                    if(PlanarEntityNormalLocal(u.Name2==a.Name2?u:v,mate.MateEntity(u.Name2==a.Name2?0:1),out nLocal))
                        planarGuides.Add(nLocal);
                    else otherPairMates++;
                } else {
                    otherPairMates++;
                }
            }
            bool planarPrismatic=HasIndependentPlanarGuides(planarGuides,axis);
            bool axialLocked=HasAxialPlanarLock(planarGuides,axis);
            bool unboundedCoaxial=distanceLimits==0&&angleLimits==0&&coaxialGuides==1&&local.Length==2&&!axialLocked&&otherPairMates==0;
            var inferredPrismatic=InferUnboundedPrismaticAxis(planarGuides);
            bool unboundedPrismatic=distanceLimits==0&&angleLimits==0&&coaxialGuides==0&&local.Length==2&&otherPairMates==0&&inferredPrismatic!=null&&Math.Abs(GTDot(inferredPrismatic,axis))>1-1e-6;
            string linearMode=FlexibleLinearTrialMode(flexible.Length,ancestorFlexible,sharedCount,distanceLimits,coaxialGuides+(planarPrismatic||unboundedPrismatic?1:0),b.IsFixed(),requestedTravelMm,unboundedCoaxial,unboundedPrismatic);
            if(linearMode==null)return null;
            // Other fasteners on the reference do not constrain this plunger.
            if(coaxialGuides==1&&guidePoint!=null)
                drive.Guide=new RelativeMotion.LinearGuide(guidePoint,guideFeature,unlocked,
                    otherMovingConstraint||angleLimits!=0||planarGuides.Count!=0||otherPairMates!=0,rootAntiRotation);
            return new {mode=linearMode,instance=parent.Name2,moving=moving.Name2,
                spin_permitted=drive.Guide!=null&&drive.Guide.AllowsSpin,
                spin_basis=drive.Guide==null?"no_unique_cylindrical_guide":drive.Guide.SpinBasis,
                guide_feature_id=drive.Guide==null?null:(int?)drive.Guide.Feature,anti_rotation_feature_id=rootAntiRotation,
                reference=other.Name2,requested_travel_mm=requestedTravelMm,flexible_layers=flexible.Length,
                other_flexible_branches=flexible.Length-ancestorFlexible,shared_document_instances=sharedCount,
                guide_basis=unboundedPrismatic?"unbounded_planar_prismatic_slider":unboundedCoaxial?(HasPlanarAntiRotationGuide(planarGuides,axis)?"unbounded_coaxial_anti_rotation_slider":"unbounded_coaxial_cylinder_slider"):coaxialGuides>0?"distance_limited_coaxial_slider":"distance_limited_planar_prismatic_slider",
                motion_verified=false,internal_mate_write_allowed=false};
        }
        bool paired=PairedPinPath(parent,flexible,assemblies);
        double requestedDegrees=drive.Speed*duration*6;
        if(!((ISurface)face.GetSurface()).IsCylinder())return null;
        var p=(double[])((ISurface)face.GetSurface()).CylinderParams;
        var rotAxis=RelativeMotion.Unit(p.Skip(3).Take(3).ToArray());int limits=0,pins=0,rootMatesOnA=0,rootMatesOnB=0;
        var rotPlanarNormals=new List<double[]>();
        foreach(var feature in childFeatures) {
            if(EGSuppressed(feature))continue;
            var mate=(IMate2)feature.GetSpecificFeature2();
            if(mate.GetMateEntityCount()!=2)continue;
            var u=mate.MateEntity(0).ReferenceComponent as IComponent2;var v=mate.MateEntity(1).ReferenceComponent as IComponent2;
            if(u==null||v==null)continue;
            if(u.IsRoot()!=v.IsRoot()) {
                bool rw;int re=feature.GetErrorCode2(out rw);
                if(!rw&&re==0) {
                    string targetName=(u.IsRoot()?v:u).Name2;
                    if(targetName==a.Name2)rootMatesOnA++;
                    else if(targetName==b.Name2)rootMatesOnB++;
                }
                continue;
            }
            if(u.IsRoot()||v.IsRoot()||!((u.Name2==a.Name2&&v.Name2==b.Name2)||(u.Name2==b.Name2&&v.Name2==a.Name2)))continue;
            if(mate.Type==16)return null;
            bool isLimit=feature.GetTypeName2().IndexOf("limit",StringComparison.OrdinalIgnoreCase)>=0;
            if(mate.Type==6) {
                var data=ProbeWorkingState.NonlinearParameters(feature,mate,6);
                if(data==null||(double)data["maximum_angle_rad"]-(double)data["minimum_angle_rad"]<drive.Speed*duration*Math.PI/30)return null;
                limits++;
            } else if(mate.Type==1) {
                var data=feature.GetDefinition() as IConcentricMateFeatureData;
                var ent=mate.MateEntity(u.Name2==a.Name2?0:1);
                double[] qPoint,qAxis;
                if(data==null||data.LockRotation||!ConcentricEntityAxisLocal(u.Name2==a.Name2?u:v,ent,out qPoint,out qAxis))return null;
                if(!(Math.Abs(GTDot(rotAxis,qAxis))>1-1e-12&&
                     GTGap(qPoint,p.Take(3).ToArray(),rotAxis)<=5e-8))return null;
                pins++;
            } else if(mate.Type==0) {
                double[] p0,a0,p1,a1;
                if(DatumAxisLocal(u,mate.MateEntity(0),out p0,out a0)&&DatumAxisLocal(v,mate.MateEntity(1),out p1,out a1)) {
                    var qPoint=u.Name2==a.Name2?p0:p1;var qAxis=u.Name2==a.Name2?a0:a1;
                    if(!(Math.Abs(GTDot(rotAxis,qAxis))>1-1e-12&&GTGap(qPoint,p.Take(3).ToArray(),rotAxis)<=5e-8))return null;
                    pins++;
                } else {
                    double[] nLocal;
                    if(PlanarEntityNormalLocal(u.Name2==a.Name2?u:v,mate.MateEntity(u.Name2==a.Name2?0:1),out nLocal))
                        rotPlanarNormals.Add(nLocal);
                }
            } else if(mate.Type==3||(mate.Type==5&&!isLimit)) {
                double[] nLocal;
                if(PlanarEntityNormalLocal(u.Name2==a.Name2?u:v,mate.MateEntity(u.Name2==a.Name2?0:1),out nLocal))
                    rotPlanarNormals.Add(nLocal);
            } else continue;
        }
        bool opposite=limits==0&&pins==1&&!b.IsFixed()&&OppositeLimitedLink(childFeatures,local,a.Name2,b.Name2,drive.Speed*duration*Math.PI/30);
        bool bearingChain=false;
        if(limits==0&&pins==0&&b.IsFixed()) {
            var aTf=moving.GetTotalTransform(false);var bTf=other.GetTotalTransform(false);
            if(aTf!=null&&bTf!=null) {
                var aPose=(double[])aTf.ArrayData;var bPose=(double[])bTf.ArrayData;
                var aAxisChild=ApplyPose(aPose,rotAxis,false);
                var aPointChild=ApplyPose(aPose,p.Take(3).ToArray(),true);
                var midsFromA=new HashSet<string>(StringComparer.Ordinal);
                var midsFromB=new HashSet<string>(StringComparer.Ordinal);
                foreach(var feature in childFeatures) {
                    if(EGSuppressed(feature))continue;
                    var mate=(IMate2)feature.GetSpecificFeature2();
                    if(mate.GetMateEntityCount()!=2||(mate.Type!=1&&mate.Type!=0))continue;
                    var u=mate.MateEntity(0).ReferenceComponent as IComponent2;var v=mate.MateEntity(1).ReferenceComponent as IComponent2;
                    if(u==null||v==null||u.IsRoot()||v.IsRoot()||u.Name2==v.Name2)continue;
                    if(mate.Type==1) {
                        var data=feature.GetDefinition() as IConcentricMateFeatureData;
                        if(data==null||data.LockRotation)continue;
                    }
                    if(u.Name2==a.Name2||v.Name2==a.Name2) {
                        int idx=u.Name2==a.Name2?0:1;
                        var otherName=idx==0?v.Name2:u.Name2;
                        if(otherName==b.Name2)continue;
                        double[] qPt,qAx;
                        bool ok=mate.Type==1?ConcentricEntityAxisLocal(idx==0?u:v,mate.MateEntity(idx),out qPt,out qAx)
                            :DatumAxisLocal(idx==0?u:v,mate.MateEntity(idx),out qPt,out qAx);
                        if(ok&&Math.Abs(GTDot(rotAxis,qAx))>1-1e-12&&GTGap(qPt,p.Take(3).ToArray(),rotAxis)<=5e-8)
                            midsFromA.Add(otherName);
                    } else if(u.Name2==b.Name2||v.Name2==b.Name2) {
                        int idx=u.Name2==b.Name2?0:1;
                        var otherName=idx==0?v.Name2:u.Name2;
                        if(otherName==a.Name2)continue;
                        double[] qPt,qAx;
                        bool ok=mate.Type==1?ConcentricEntityAxisLocal(idx==0?u:v,mate.MateEntity(idx),out qPt,out qAx)
                            :DatumAxisLocal(idx==0?u:v,mate.MateEntity(idx),out qPt,out qAx);
                        if(ok) {
                            var bAxisChild=ApplyPose(bPose,qAx,false);
                            var bPointChild=ApplyPose(bPose,qPt,true);
                            if(Math.Abs(GTDot(aAxisChild,bAxisChild))>1-1e-10&&GTGap(bPointChild,aPointChild,aAxisChild)<=1e-6)
                                midsFromB.Add(otherName);
                        }
                    }
                }
                if(midsFromA.Intersect(midsFromB).Any()) {
                    pins=1;
                    bearingChain=true;
                }
            }
        }
        bool rootLimited=limits==0&&pins==1&&b.IsFixed()&&!bearingChain&&HasRootPlaneAngleLimit(childFeatures,a.Name2,drive.Speed*duration*Math.PI/30);
        bool continuousFixedBase=limits==0&&pins==1&&b.IsFixed()&&!opposite;
        bool datumGroundedSwivel=limits==0&&pins==1&&!b.IsFixed()&&!opposite&&local.Length==2&&rootMatesOnB>=2&&rootMatesOnA==0&&HasAxialPlanarLock(rotPlanarNormals,rotAxis);
        string mode=FlexiblePinTrialMode(paired,flexible.Length,ancestorFlexible,sharedCount,limits,pins,b.IsFixed(),opposite,requestedDegrees,rootLimited||continuousFixedBase,datumGroundedSwivel);
        if(mode==null)return null;
        return new {mode=mode,instance=parent.Name2,moving=moving.Name2,
            reference=other.Name2,requested_degrees=requestedDegrees,flexible_layers=flexible.Length,
            other_flexible_branches=flexible.Length-ancestorFlexible,shared_document_instances=sharedCount,
            pin_basis=limits==1?"direct_limited_pivot":opposite?"opposite_link_four_bar":rootLimited?"root_plane_limited_pivot":bearingChain?"continuous_rotary_bearing_chain":datumGroundedSwivel?"datum_grounded_rotary_swivel":"continuous_rotary_fixed_base",
            motion_verified=false,internal_mate_write_allowed=false};
    }

    // Read definition-space constraints without activating or editing a child.
    // A flexible occurrence can have a different instantaneous pose in its parent.
    object FlexibleDefinition(IComponent2 occurrence,Dictionary<string,IComponent2> byName,IFeature[] features,int directPartCount=0) {
        var limits=new List<object>();var distances=new List<Dictionary<string,object>>();var pivots=new List<Dictionary<string,object>>();
        var pivotAxes=new List<double[]>();
        var planarNormalsByPair=new Dictionary<string,List<double[]>>(StringComparer.Ordinal);
        var otherPairMatesByPair=new Dictionary<string,int>(StringComparer.Ordinal);
        var rootMateCountByPart=new Dictionary<string,int>(StringComparer.Ordinal);
        Func<string,string,string> pairKey=(x,y)=>String.CompareOrdinal(x,y)<=0?x+"\0"+y:y+"\0"+x;
        Action<string> bumpOtherPair=k=>{int prev;otherPairMatesByPair[k]=otherPairMatesByPair.TryGetValue(k,out prev)?prev+1:1;};
        int unreadableLimits=0;
        if(features.Length>128)return new {status="definition_budget_exceeded"};
        foreach(var f in features) {
            var m=f.GetSpecificFeature2() as IMate2;
            if(m==null||EGSuppressed(f))continue;
            bool isLimit=f.GetTypeName2().IndexOf("limit",StringComparison.OrdinalIgnoreCase)>=0;
            if((m.Type==6||m.Type==5)&&isLimit) {
                var row=ConnectionNonlinearObservation(f,m) as Dictionary<string,object>;
                if(row==null||Convert.ToString(row["kind"])!=(m.Type==6?"limit_angle":"limit_distance")) {
                    unreadableLimits++;
                    continue;
                }
                bool limitWarning;
                int limitError=f.GetErrorCode2(out limitWarning);
                row["error"]=limitError;
                row["warning"]=limitWarning;
                row["suppressed"]=false;
                row["parameters_in_input_signature"]=false;
                var rootIndices=new List<int>();
                for(int i=0;i<m.GetMateEntityCount();i++) {
                    var owner=m.MateEntity(i).ReferenceComponent as IComponent2;
                    if(owner!=null&&owner.IsRoot())rootIndices.Add(i);
                }
                row["assembly_root_indices"]=rootIndices;
                if(m.Type==5&&rootIndices.Count==0&&!limitWarning&&limitError==0&&m.GetMateEntityCount()==2) {
                    var ends=Enumerable.Range(0,2).Select(i=>m.MateEntity(i).ReferenceComponent as IComponent2).ToArray();
                    if(!ends.Any(c=>c==null||c.IsRoot())&&ends[0].Name2!=ends[1].Name2) {
                        var gAxes=new List<double[]>();
                        for(int i=0;i<2;i++) {
                            double[] nLocal;
                            if(!PlanarEntityNormalLocal(ends[i],m.MateEntity(i),out nLocal))continue;
                            var qualified=occurrence.Name2+"/"+ends[i].Name2;
                            IComponent2 part;
                            if(!byName.TryGetValue(qualified,out part)||part.ReferencedConfiguration!=ends[i].ReferencedConfiguration||
                                !String.Equals(part.GetPathName(),ends[i].GetPathName(),StringComparison.OrdinalIgnoreCase))continue;
                            var transform=part.GetTotalTransform(false);if(transform==null)continue;
                            gAxes.Add(ApplyPose((double[])transform.ArrayData,nLocal,false));
                        }
                        if(gAxes.Count==2&&Math.Abs(GTDot(gAxes[0],gAxes[1]))>1-1e-5)
                            row["axis_global"]=gAxes[0];
                    }
                }
                if(m.Type==6)limits.Add(row);else distances.Add(row);
                continue;
            }
            int entCount=m.GetMateEntityCount();
            if(entCount!=2) {
                bool mw;int me=f.GetErrorCode2(out mw);
                if(!mw&&me==0&&m.Type==11&&entCount==4) {
                    var w0=m.MateEntity(0).ReferenceComponent as IComponent2;
                    var w1=m.MateEntity(1).ReferenceComponent as IComponent2;
                    var w2=m.MateEntity(2).ReferenceComponent as IComponent2;
                    var w3=m.MateEntity(3).ReferenceComponent as IComponent2;
                    if(w0!=null&&w1!=null&&w2!=null&&w3!=null&&!w0.IsRoot()&&!w1.IsRoot()&&!w2.IsRoot()&&!w3.IsRoot()&&w0.Name2==w1.Name2&&w2.Name2==w3.Name2&&w0.Name2!=w2.Name2) {
                        var pairEnds=new[]{w0,w2};var entIdx=new[]{0,2};var gNormals=new List<double[]>();
                        for(int i=0;i<2;i++) {
                            double[] nLocal;
                            if(!PlanarEntityNormalLocal(pairEnds[i],m.MateEntity(entIdx[i]),out nLocal))continue;
                            var qualified=occurrence.Name2+"/"+pairEnds[i].Name2;
                            IComponent2 part;
                            if(!byName.TryGetValue(qualified,out part)||part.ReferencedConfiguration!=pairEnds[i].ReferencedConfiguration||
                                !String.Equals(part.GetPathName(),pairEnds[i].GetPathName(),StringComparison.OrdinalIgnoreCase))continue;
                            var transform=part.GetTotalTransform(false);if(transform==null)continue;
                            gNormals.Add(ApplyPose((double[])transform.ArrayData,nLocal,false));
                        }
                        if(gNormals.Count==2&&Math.Abs(GTDot(gNormals[0],gNormals[1]))>1-1e-5) {
                            var key=pairKey(w0.Name2,w2.Name2);
                            List<double[]> bucket;
                            if(!planarNormalsByPair.TryGetValue(key,out bucket)){bucket=new List<double[]>();planarNormalsByPair[key]=bucket;}
                            bucket.Add(gNormals[0]);
                            continue;
                        }
                    }
                }
                var seenNames=new List<string>();
                for(int ei=0;ei<entCount;ei++) {
                    var rc=m.MateEntity(ei).ReferenceComponent as IComponent2;
                    if(rc!=null&&!rc.IsRoot()&&!seenNames.Contains(rc.Name2))seenNames.Add(rc.Name2);
                }
                for(int aIdx=0;aIdx<seenNames.Count;aIdx++)for(int bIdx=aIdx+1;bIdx<seenNames.Count;bIdx++)
                    bumpOtherPair(pairKey(seenNames[aIdx],seenNames[bIdx]));
                continue;
            }
            {
                var r0=m.MateEntity(0).ReferenceComponent as IComponent2;
                var r1=m.MateEntity(1).ReferenceComponent as IComponent2;
                if(r0!=null&&r1!=null&&r0.IsRoot()!=r1.IsRoot()) {
                    bool rw;int re=f.GetErrorCode2(out rw);
                    if(!rw&&re==0) {
                        string pn=(r0.IsRoot()?r1:r0).Name2;
                        int prev;rootMateCountByPart[pn]=rootMateCountByPart.TryGetValue(pn,out prev)?prev+1:1;
                    }
                    continue;
                }
            }
            if(m.Type==1) {
                var data=f.GetDefinition() as IConcentricMateFeatureData;
                var ends=Enumerable.Range(0,2).Select(i=>m.MateEntity(i).ReferenceComponent as IComponent2).ToArray();
                if(ends.Any(c=>c==null)||data==null)continue;
                bool warning;int error=f.GetErrorCode2(out warning);
                var axes=new List<object>();
                double[] firstAx=null;
                for(int i=0;i<2&&!warning&&error==0;i++) {
                    double[] ptLocal,axLocal;
                    if(!ConcentricEntityAxisLocal(ends[i],m.MateEntity(i),out ptLocal,out axLocal))continue;
                    var qualified=occurrence.Name2+"/"+ends[i].Name2;
                    IComponent2 part;
                    if(!byName.TryGetValue(qualified,out part)||part.ReferencedConfiguration!=ends[i].ReferencedConfiguration||
                        !String.Equals(part.GetPathName(),ends[i].GetPathName(),StringComparison.OrdinalIgnoreCase))continue;
                    var transform=part.GetTotalTransform(false);if(transform==null)continue;
                    var pose=(double[])transform.ArrayData;
                    var gAx=ApplyPose(pose,axLocal,false);
                    if(firstAx==null)firstAx=gAx;
                    axes.Add(new {instance=qualified,axis_global=gAx,
                        reference_point_global_m=ApplyPose(pose,ptLocal,true)});
                }
                pivots.Add(new Dictionary<string,object>{{"native_feature_id",f.GetID()},{"mate_kind","concentric"},{"components",ends.Select(c=>c.Name2).ToArray()},{"locked",data.LockRotation},
                    {"error",error},{"warning",warning},{"occurrence_axes",axes}});
                pivotAxes.Add(firstAx);
            } else if(m.Type==0||m.Type==3||(m.Type==5&&!isLimit)) {
                var ends=Enumerable.Range(0,2).Select(i=>m.MateEntity(i).ReferenceComponent as IComponent2).ToArray();
                if(ends.Any(c=>c==null||c.IsRoot())||ends[0].Name2==ends[1].Name2)continue;
                double[] p0,a0,p1,a1;
                if(m.Type==0&&DatumAxisLocal(ends[0],m.MateEntity(0),out p0,out a0)&&DatumAxisLocal(ends[1],m.MateEntity(1),out p1,out a1)) {
                    bool warning;int error=f.GetErrorCode2(out warning);
                    var axes=new List<object>();
                    var pts=new[]{p0,p1};var axs=new[]{a0,a1};
                    for(int i=0;i<2&&!warning&&error==0;i++) {
                        var qualified=occurrence.Name2+"/"+ends[i].Name2;
                        IComponent2 part;
                        if(!byName.TryGetValue(qualified,out part)||part.ReferencedConfiguration!=ends[i].ReferencedConfiguration||
                            !String.Equals(part.GetPathName(),ends[i].GetPathName(),StringComparison.OrdinalIgnoreCase))continue;
                        var transform=part.GetTotalTransform(false);if(transform==null)continue;
                        var pose=(double[])transform.ArrayData;
                        axes.Add(new {instance=qualified,axis_global=ApplyPose(pose,axs[i],false),
                            reference_point_global_m=ApplyPose(pose,pts[i],true)});
                    }
                    pivots.Add(new Dictionary<string,object>{{"native_feature_id",f.GetID()},{"mate_kind","datum_axis_coincident"},{"components",ends.Select(c=>c.Name2).ToArray()},{"locked",false},
                        {"error",error},{"warning",warning},{"occurrence_axes",axes}});
                    pivotAxes.Add(null);
                } else {
                    bool warning;int error=f.GetErrorCode2(out warning);
                    if(warning||error!=0)continue;
                    var gNormals=new List<double[]>();
                    for(int i=0;i<2;i++) {
                        double[] nLocal;
                        if(!PlanarEntityNormalLocal(ends[i],m.MateEntity(i),out nLocal))continue;
                        var qualified=occurrence.Name2+"/"+ends[i].Name2;
                        IComponent2 part;
                        if(!byName.TryGetValue(qualified,out part)||part.ReferencedConfiguration!=ends[i].ReferencedConfiguration||
                            !String.Equals(part.GetPathName(),ends[i].GetPathName(),StringComparison.OrdinalIgnoreCase))continue;
                        var transform=part.GetTotalTransform(false);if(transform==null)continue;
                        gNormals.Add(ApplyPose((double[])transform.ArrayData,nLocal,false));
                    }
                    if(gNormals.Count==2&&Math.Abs(GTDot(gNormals[0],gNormals[1]))>1-1e-5) {
                        var key=pairKey(ends[0].Name2,ends[1].Name2);
                        List<double[]> bucket;
                        if(!planarNormalsByPair.TryGetValue(key,out bucket)){bucket=new List<double[]>();planarNormalsByPair[key]=bucket;}
                        bucket.Add(gNormals[0]);
                    } else {
                        bumpOtherPair(pairKey(ends[0].Name2,ends[1].Name2));
                    }
                }
            } else {
                var ends=Enumerable.Range(0,2).Select(i=>m.MateEntity(i).ReferenceComponent as IComponent2).ToArray();
                if(!ends.Any(c=>c==null||c.IsRoot())&&ends[0].Name2!=ends[1].Name2)
                    bumpOtherPair(pairKey(ends[0].Name2,ends[1].Name2));
            }
        }
        foreach(var row in distances) {
            object axObj;object compObj;
            if(!row.TryGetValue("axis_global",out axObj)||!(axObj is double[])||!row.TryGetValue("components",out compObj))continue;
            var comps=compObj as string[];
            if(comps==null||comps.Length!=2)continue;
            List<double[]> bucket;
            if(planarNormalsByPair.TryGetValue(pairKey(comps[0],comps[1]),out bucket)&&HasIndependentPlanarGuides(bucket,(double[])axObj))
                row["planar_prismatic_guide"]=true;
        }
        for(int idx=0;idx<pivots.Count;idx++) {
            var pAx=pivotAxes[idx];
            if(pAx==null)continue;
            var comps=pivots[idx]["components"] as string[];
            if(comps==null||comps.Length!=2)continue;
            var pk=pairKey(comps[0],comps[1]);
            List<double[]> bucket;
            bool hasBucket=planarNormalsByPair.TryGetValue(pk,out bucket);
            if(hasBucket&&HasPlanarAntiRotationGuide(bucket,pAx))
                pivots[idx]["anti_rotation_planar_guide"]=true;
            bool axialLocked=hasBucket&&HasAxialPlanarLock(bucket,pAx);
            if(axialLocked)pivots[idx]["axial_locked"]=true;
            int otherCount;otherPairMatesByPair.TryGetValue(pk,out otherCount);
            if(!axialLocked&&otherCount==0&&limits.Count==0&&distances.Count==0&&unreadableLimits==0&&
               pivots.Count==1&&(int)pivots[idx]["error"]==0&&!(bool)pivots[idx]["warning"])
                pivots[idx]["unbounded_coaxial_slider"]=true;
            if(axialLocked&&limits.Count==0&&distances.Count==0&&unreadableLimits==0&&
               pivots.Count==1&&(int)pivots[idx]["error"]==0&&!(bool)pivots[idx]["warning"]&&!(bool)pivots[idx]["locked"]) {
                int r0,r1;
                rootMateCountByPart.TryGetValue(comps[0],out r0);
                rootMateCountByPart.TryGetValue(comps[1],out r1);
                if((r0>=2&&r1==0)||(r1>=2&&r0==0)) {
                    pivots[idx]["datum_grounded_reference"]=r0>=2?comps[0]:comps[1];
                    pivots[idx]["datum_grounded_root_mates"]=Math.Max(r0,r1);
                }
            }
        }
        var unboundedPrismatic=new List<object>();
        if(limits.Count==0&&distances.Count==0&&unreadableLimits==0&&pivots.Count==0&&(directPartCount==0||directPartCount==2)&&planarNormalsByPair.Count==1&&otherPairMatesByPair.Count==0) {
            var kv=planarNormalsByPair.First();
            var parts=kv.Key.Split('\0');
            var axis=InferUnboundedPrismaticAxis(kv.Value);
            if(parts.Length==2&&axis!=null)
                unboundedPrismatic.Add(new{components=parts,axis_global=axis,planar_mate_count=kv.Value.Count,axial_locked=false});
        }
        return new {status="document_observation",angle_limits=limits,distance_limits=distances,unreadable_limit_count=unreadableLimits,concentric=pivots,unbounded_prismatic_sliders=unboundedPrismatic,occurrence_pose_verified=false};
    }
    public object SurveyConnectionLayers(string id) {
        var total=System.Diagnostics.Stopwatch.StartNew();
        var m=GetUserModel(id);ConnectionLayerState state;
        string root=connectionLayers.TryGetValue(id,out state)?state.Root:m.Path;
        using(var scope=new Scope(this,root,null)) {
            double scopeMs=total.Elapsed.TotalMilliseconds;var step=System.Diagnostics.Stopwatch.StartNew();
            var rows=new List<object>();var omittedSuppressed=new List<string>();bool complete=false;double hierarchyMs=0,layersMs=0,sourceMs=0;bool unchanged=false;
            using(var batch=new NativeCommandBatch(()=>Sw.CommandInProgress,v=>Sw.CommandInProgress=v)) {
                var doc=scope.Doc;var cs=UserComponents(doc);var hierarchy=ConnectionHierarchyForModel(m,doc,true);
                hierarchyMs=step.Elapsed.TotalMilliseconds;step.Restart();
                var fileSet=new HashSet<string>(m.Files,StringComparer.OrdinalIgnoreCase);
                var pathCounts=new Dictionary<string,int>(StringComparer.OrdinalIgnoreCase);
                var byName=new Dictionary<string,IComponent2>(StringComparer.Ordinal);
                complete=true;
                foreach(var c in cs) {
                    if(c.IsSuppressed()){omittedSuppressed.Add(c.Name2);continue;}
                    string p=c.GetPathName();
                    int cnt;pathCounts[p]=pathCounts.TryGetValue(p,out cnt)?cnt+1:1;
                    byName[c.Name2]=c;
                    if(complete&&(c.IsVirtual||c.IsSpeedPak||c.GetModelDoc2()==null||!fileSet.Contains(p)))complete=false;
                }
                bool rigidTree=hierarchy==null||hierarchy.Values.All(n=>n.Suppressed||n.DocumentType!=2||n.Solving==0);
                var byParent=hierarchy==null?new Dictionary<string,List<ConnectionHierarchyNode>>():hierarchy.Values.Where(v=>!v.Suppressed&&v.Parent!=null).GroupBy(v=>v.Parent).ToDictionary(g=>g.Key,g=>g.ToList());
                foreach(var c in cs) {
                    if(c.IsSuppressed())continue;
                    var child=c.GetModelDoc2() as IModelDoc2;if(child==null||child.GetType()!=2)continue;
                    string path=c.GetPathName();int sharedCount=pathCounts[path];bool unique=sharedCount==1;
                    string activeName=child.ConfigurationManager.ActiveConfiguration.Name;
                    string refConfig=c.ReferencedConfiguration;
                    bool matched=activeName==refConfig;
                    int solving=c.Solving;
                    bool eligible=complete&&omittedSuppressed.Count==0&&rigidTree&&unique&&!c.IsSuppressed()&&!c.IsVirtual&&!c.IsSpeedPak&&solving==0&&matched&&fileSet.Contains(path);
                    var direct=matched?(((IAssemblyDoc)child).GetComponents(true) as object[]??new object[0]).Cast<IComponent2>().ToArray():new IComponent2[0];
                    var features=matched?BasicMateFeatures(child):new IFeature[0];
                    var cid=GTComponentId(doc,c);
                    List<ConnectionHierarchyNode> observedList;
                    var observed=byParent.TryGetValue(cid,out observedList)?observedList.ToArray():new ConnectionHierarchyNode[0];
                    if(!matched&&(observed.Length==0||observed.Any(v=>v.ParentActive!=activeName||v.ParentConfiguration!=refConfig)))
                        throw new CadFault("CONNECTION_SCOPE_UNSUPPORTED","引用配置层级证据未完成。");
                    object definition=null;
                    if(complete&&matched&&solving==1&&direct.All(v=>IsRigidOrPartChild(v)))
                        definition=FlexibleDefinition(c,byName,features,direct.Length);
                    rows.Add(new{instance=c.Name2,component_id=cid,document_path=path,configuration=refConfig,
                        solving_mode=solving,configuration_matched=matched,flexible_definition=definition,
                        native_rigid=solving==0,shared_document_instances=sharedCount,
                        active_configuration=activeName,configuration_switched=false,
                        inventory_source=matched?"active_document":"referenced_configuration_root",
                        internal_direct_components=matched?direct.Length:observed.Length,
                        internal_fixed_components=matched?direct.Count(v=>v.IsFixed()):observed.Count(v=>v.ParentDocumentFixed==true),
                        internal_mates=matched?(int?)features.Length:null,scope_selectable=eligible,
                        internal_completeness="not_certified_by_rigid_parent_mode_requires_scoped_goal_review",
                        refusal_reason=eligible?null:!unique?"shared_document_requires_multi_instance_policy":"unresolved_flexible_or_configuration_mismatch"});
                }
                layersMs=step.Elapsed.TotalMilliseconds;
            }
            step.Restart();unchanged=UserSourcesUnchanged(m);sourceMs=step.Elapsed.TotalMilliseconds;
            var timing=new{scope_enter_ms=scopeMs,hierarchy_ms=hierarchyMs,layers_ms=layersMs,source_verify_ms=sourceMs,total_ms=total.Elapsed.TotalMilliseconds};
            Log("LAYER_SURVEY_TIMING "+Json.Serialize(timing));
            return new{root_assembly_path=root,active_document_path=m.Path,layers=rows,inventory_complete=complete,
                omitted_suppressed_instances=omittedSuppressed.ToArray(),
                one_document_per_transaction=true,automatic_recursive_completion=false,layer_timing=timing,
                scope="document_level_inventory_not_internal_mate_completeness_or_design_intent",source_files_unchanged=unchanged};
        }
    }
    public object SelectConnectionLayer(string id,string instance) {
        var m=GetUserModel(id);
        if(connectionLayers.ContainsKey(id))throw new CadFault("CONNECTION_SCOPE_UNSUPPORTED","本次已选择内部装配范围；后续任务使用成果总装继续其他层，不在活方案中切换文档。");
        string root=m.Path;IComponent2 selected;string path,configuration;ConnectionLayerState state;
        using(var scope=new Scope(this,root,null)) {
            var doc=scope.Doc;var cs=UserComponents(doc);ConnectionHierarchyObservation(doc);
            var matches=cs.Where(c=>String.Equals(c.Name2,instance,StringComparison.Ordinal)).ToArray();
            if(matches.Length!=1)throw new CadFault("CONNECTION_INTENT_INVALID","内部装配范围必须匹配当前清单中的唯一完整实例名称，未猜测或截断名称。");
            selected=matches[0];var child=selected.GetModelDoc2() as IModelDoc2;path=selected.GetPathName();configuration=selected.ReferencedConfiguration;
            bool limited=UniqueLimitedLeaf(selected,cs);
            if(child==null||child.GetType()!=2||(!limited&&selected.Solving!=0)||selected.IsVirtual||selected.IsSuppressed()||selected.IsSpeedPak||
                child.ConfigurationManager.ActiveConfiguration.Name!=configuration||!m.Files.Contains(path,StringComparer.OrdinalIgnoreCase)||
                cs.Count(c=>String.Equals(c.GetPathName(),path,StringComparison.OrdinalIgnoreCase))!=1)
                throw new CadFault("CONNECTION_SCOPE_UNSUPPORTED","首批内部补齐只支持独立文档的唯一刚性实例及匹配配置，不改共享实例、柔性或配置。");
            RequireMatesHealthy(child);
            state=new ConnectionLayerState{Root=root,Selected=path,Instance=instance,Configuration=configuration,RootPoses=Transforms(doc),
                LimitedPivot=limited,
                PartFiles=m.Files.Where(p=>p.EndsWith(".SLDPRT",StringComparison.OrdinalIgnoreCase)).ToDictionary(p=>p,p=>FileHash(p),StringComparer.OrdinalIgnoreCase)};
            state.ProtectedParameters=ConnectionLayerProtectedParameters(m,doc,state);
        }
        using(var childScope=new Scope(this,path,null)) {
            if(childScope.Doc.ConfigurationManager.ActiveConfiguration.Name!=configuration)throw new CadFault("CONNECTION_SCOPE_UNSUPPORTED","打开子装配后的活动配置不符，未切换配置。");
        }
        m.Path=path;m.Configuration=configuration;m.Components.Clear();m.Entities.Clear();m.EntityRegistrationRevisions.Clear();m.EntityQueries.Clear();
        m.Revision++;SaveUserModel(m);
        using(var active=new Scope(this,path,null)){InspectUserCore(m,active.Doc);SaveUserModel(m);}
        connectionModelScopes.Remove(id);connectionLayers.Add(id,state);
        return new{model_id=id,root_assembly_path=root,selected_assembly_path=path,selected_instance=instance,configuration=configuration,
            full_import_file_count=m.Files.Length,protected_parameters_sha256=ConnectionRequestFingerprint.Hash(state.ProtectedParameters),original_files_written=false,mates_written=false,configuration_changed=false,
            limited_pivot_only=state.LimitedPivot,outer_file_frozen=state.LimitedPivot,shared_document_policy="unique_instance_only",parent_mode_changed=false};
    }
    public object VerifyConnectionLayer(string id,bool rebuildRoot=false,bool returnToRoot=false) {
        var m=GetUserModel(id);ConnectionLayerState state;
        if(!connectionLayers.TryGetValue(id,out state))return new{applicable=false,passed=true};
        if(!String.Equals(m.Path,state.Selected,StringComparison.OrdinalIgnoreCase))throw new CadFault("CONNECTION_EVIDENCE_FAILED","当前登记文档与已绑定的内部范围不同。");
        using(var scope=new Scope(this,state.Root,null)) {
            var doc=scope.Doc;
            if(rebuildRoot&&!doc.EditRebuild3())throw new CadFault("CONNECTION_EVIDENCE_FAILED","内部补齐后的总装重建未通过，不能保留为成功。");
            var actual=Transforms(doc);bool poses=actual.Count==state.RootPoses.Count&&state.RootPoses.All(p=>actual.ContainsKey(p.Key)&&PoseValidation.Matches(p.Value,actual[p.Key]));
            string protectedParameters=ConnectionLayerProtectedParameters(m,doc,state);
            bool parameters=state.ProtectedParameters==protectedParameters;
            bool parts=state.PartFiles.All(p=>File.Exists(p.Key)&&FileHash(p.Key)==p.Value);
            if(!poses||!parameters||!parts||!UserSourcesUnchanged(m)) {
                string diff=null;
                if(!parameters) {
                    int offset=0;
                    while(offset<protectedParameters.Length&&offset<state.ProtectedParameters.Length&&
                          protectedParameters[offset]==state.ProtectedParameters[offset])offset++;
                    int start=Math.Max(offset-80,0);
                    diff=Path.Combine(m.Directory,"layer-difference-"+Guid.NewGuid().ToString("N")+".json");
                    AtomicJson(diff,new{offset,expected=state.ProtectedParameters.Substring(start,Math.Min(200,state.ProtectedParameters.Length-start)),
                        actual=protectedParameters.Substring(start,Math.Min(200,protectedParameters.Length-start))});
                }
                throw new CadFault("CONNECTION_EVIDENCE_FAILED","总装姿态、非目标层配合／固定状态、零件文件或源文件未通过一致性核验。",new{root_poses_preserved=poses,non_target_assembly_parameters_preserved=parameters,part_files_preserved=parts,first_difference_path=diff});
            }
            if(rebuildRoot){SaveOwnedDocuments(m);VerifyConnectionLayer(id,false);}
            if(returnToRoot) {
                if(!rebuildRoot||!state.LimitedPivot)throw new CadFault("CONNECTION_SCOPE_UNSUPPORTED","只有已验证的唯一限位支链可切回总装复验。");
                m.Path=state.Root;m.Configuration=doc.ConfigurationManager.ActiveConfiguration.Name;
                m.Components.Clear();m.Entities.Clear();m.EntityRegistrationRevisions.Clear();m.EntityQueries.Clear();
                m.Revision++;connectionModelScopes.Remove(id);connectionLayers.Remove(id);
                InspectUserCore(m,doc);SaveUserModel(m);
            }
            return new{applicable=true,passed=true,returned_to_root=returnToRoot,root_assembly_path=state.Root,selected_assembly_path=state.Selected,
                selected_instance=state.Instance,root_poses_preserved=true,non_target_assembly_parameters_preserved=true,outer_file_hash_preserved=state.LimitedPivot,non_target_binding_policy=state.LimitedPivot?"byte_frozen_documents_and_live_feature_owners":"native_reference_ids",
                root_poses_expected=state.RootPoses,root_poses_actual=actual,
                protected_parameters_expected_sha256=ConnectionRequestFingerprint.Hash(state.ProtectedParameters),
                protected_parameters_actual_sha256=ConnectionRequestFingerprint.Hash(protectedParameters),
                preserved_part_file_sha256=state.PartFiles,
                part_files_preserved=true,source_files_unchanged=true,root_rebuilt=rebuildRoot,
                internal_completeness_scope="declared_targets_in_selected_document_only_not_recursive_all_layers"};
        }
    }
}
