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
        if(all.Length>128||all.Any(c=>c.IsSuppressed()||c.IsVirtual||c.IsSpeedPak||c.GetModelDoc2()==null||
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
        var local=UserComponents(child);
        if(local.Any(c=>!(c.GetModelDoc2() is IPartDoc)||c.IsSuppressed()))return null;
        var a=local.SingleOrDefault(c=>parent.Name2+"/"+c.Name2==moving.Name2);
        var b=local.SingleOrDefault(c=>parent.Name2+"/"+c.Name2==other.Name2);
        if(a==null||b==null||a.IsFixed())return null;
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
            int distanceLimits=0,coaxialGuides=0;
            foreach(var feature in childFeatures) {
                if(EGSuppressed(feature))return null;
                var mate=(IMate2)feature.GetSpecificFeature2();
                if(mate.GetMateEntityCount()!=2)continue;
                var u=mate.MateEntity(0).ReferenceComponent as IComponent2;var v=mate.MateEntity(1).ReferenceComponent as IComponent2;
                if(u==null||v==null||u.IsRoot()||v.IsRoot()||!((u.Name2==a.Name2&&v.Name2==b.Name2)||(u.Name2==b.Name2&&v.Name2==a.Name2)))continue;
                if(mate.Type==16)return null;
                if(mate.Type==5&&feature.GetTypeName2().IndexOf("limit",StringComparison.OrdinalIgnoreCase)>=0) {
                    var data=ProbeWorkingState.NonlinearParameters(feature,mate,5);
                    if(data==null||(double)data["maximum_distance_m"]-(double)data["minimum_distance_m"]<requestedTravelMm/1000.0)return null;
                    distanceLimits++;
                } else if(mate.Type==1) {
                    var f=mate.MateEntity(u.Name2==a.Name2?0:1).Reference as IFace2;
                    if(f==null||!((ISurface)f.GetSurface()).IsCylinder())continue;
                    var q=(double[])((ISurface)f.GetSurface()).CylinderParams;
                    if(Math.Abs(GTDot(axis,RelativeMotion.Unit(q.Skip(3).Take(3).ToArray())))>1-1e-6)coaxialGuides++;
                } else if(mate.Type==0) {
                    double[] p0,a0,p1,a1;
                    if(!DatumAxisLocal(u,mate.MateEntity(0),out p0,out a0)||!DatumAxisLocal(v,mate.MateEntity(1),out p1,out a1))continue;
                    var qAxis=u.Name2==a.Name2?a0:a1;
                    if(Math.Abs(GTDot(axis,qAxis))>1-1e-6)coaxialGuides++;
                }
            }
            string linearMode=FlexibleLinearTrialMode(flexible.Length,ancestorFlexible,sharedCount,distanceLimits,coaxialGuides,b.IsFixed(),requestedTravelMm);
            if(linearMode==null)return null;
            return new {mode=linearMode,instance=parent.Name2,moving=moving.Name2,
                reference=other.Name2,requested_travel_mm=requestedTravelMm,flexible_layers=flexible.Length,
                other_flexible_branches=flexible.Length-ancestorFlexible,shared_document_instances=sharedCount,
                guide_basis="distance_limited_coaxial_slider",
                motion_verified=false,internal_mate_write_allowed=false};
        }
        bool paired=PairedPinPath(parent,flexible,assemblies);
        double requestedDegrees=drive.Speed*duration*6;
        if(!((ISurface)face.GetSurface()).IsCylinder())return null;
        var p=(double[])((ISurface)face.GetSurface()).CylinderParams;
        var rotAxis=RelativeMotion.Unit(p.Skip(3).Take(3).ToArray());int limits=0,pins=0;
        foreach(var feature in childFeatures) {
            if(EGSuppressed(feature))return null;
            var mate=(IMate2)feature.GetSpecificFeature2();
            if(mate.GetMateEntityCount()!=2)continue;
            var u=mate.MateEntity(0).ReferenceComponent as IComponent2;var v=mate.MateEntity(1).ReferenceComponent as IComponent2;
            if(u==null||v==null||u.IsRoot()||v.IsRoot()||!((u.Name2==a.Name2&&v.Name2==b.Name2)||(u.Name2==b.Name2&&v.Name2==a.Name2)))continue;
            if(mate.Type==16)return null;
            if(mate.Type==6) {
                var data=ProbeWorkingState.NonlinearParameters(feature,mate,6);
                if(data==null||(double)data["maximum_angle_rad"]-(double)data["minimum_angle_rad"]<drive.Speed*duration*Math.PI/30)return null;
                limits++;
            } else if(mate.Type==1) {
                var data=feature.GetDefinition() as IConcentricMateFeatureData;
                var f=mate.MateEntity(u.Name2==a.Name2?0:1).Reference as IFace2;
                if(data==null||data.LockRotation||f==null||!((ISurface)f.GetSurface()).IsCylinder())return null;
                var q=(double[])((ISurface)f.GetSurface()).CylinderParams;
                if(!(Math.Abs(GTDot(rotAxis,RelativeMotion.Unit(q.Skip(3).Take(3).ToArray())))>1-1e-12&&
                     GTGap(q.Take(3).ToArray(),p.Take(3).ToArray(),rotAxis)<=5e-8))return null;
                pins++;
            } else if(mate.Type==0) {
                double[] p0,a0,p1,a1;
                if(!DatumAxisLocal(u,mate.MateEntity(0),out p0,out a0)||!DatumAxisLocal(v,mate.MateEntity(1),out p1,out a1))continue;
                var qPoint=u.Name2==a.Name2?p0:p1;var qAxis=u.Name2==a.Name2?a0:a1;
                if(!(Math.Abs(GTDot(rotAxis,qAxis))>1-1e-12&&GTGap(qPoint,p.Take(3).ToArray(),rotAxis)<=5e-8))return null;
                pins++;
            } else continue;
        }
        bool opposite=limits==0&&pins==1&&!b.IsFixed()&&OppositeLimitedLink(childFeatures,local,a.Name2,b.Name2,drive.Speed*duration*Math.PI/30);
        bool rootLimited=limits==0&&pins==1&&b.IsFixed()&&HasRootPlaneAngleLimit(childFeatures,a.Name2,drive.Speed*duration*Math.PI/30);
        bool continuousFixedBase=limits==0&&pins==1&&b.IsFixed()&&!opposite;
        string mode=FlexiblePinTrialMode(paired,flexible.Length,ancestorFlexible,sharedCount,limits,pins,b.IsFixed(),opposite,requestedDegrees,rootLimited||continuousFixedBase);
        if(mode==null)return null;
        return new {mode=mode,instance=parent.Name2,moving=moving.Name2,
            reference=other.Name2,requested_degrees=requestedDegrees,flexible_layers=flexible.Length,
            other_flexible_branches=flexible.Length-ancestorFlexible,shared_document_instances=sharedCount,
            pin_basis=limits==1?"direct_limited_pivot":opposite?"opposite_link_four_bar":rootLimited?"root_plane_limited_pivot":"continuous_rotary_fixed_base",
            motion_verified=false,internal_mate_write_allowed=false};
    }

    // Read definition-space constraints without activating or editing a child.
    // A flexible occurrence can have a different instantaneous pose in its parent.
    object FlexibleDefinition(IComponent2 occurrence,Dictionary<string,IComponent2> byName,IFeature[] features) {
        var limits=new List<object>();var distances=new List<object>();var pivots=new List<object>();
        int unreadableLimits=0;
        if(features.Length>128)return new {status="definition_budget_exceeded"};
        foreach(var f in features) {
            var m=f.GetSpecificFeature2() as IMate2;
            if(m==null||EGSuppressed(f))continue;
            if((m.Type==6||m.Type==5)&&f.GetTypeName2().IndexOf("limit",StringComparison.OrdinalIgnoreCase)>=0) {
                var row=ConnectionNonlinearObservation(f,m) as Dictionary<string,object>;
                if(row==null||Convert.ToString(row["kind"])!=(m.Type==6?"limit_angle":"limit_distance")) {
                    unreadableLimits++;
                    continue;
                }
                bool limitWarning;
                row["error"]=f.GetErrorCode2(out limitWarning);
                row["warning"]=limitWarning;
                row["suppressed"]=false;
                row["parameters_in_input_signature"]=false;
                var rootIndices=new List<int>();
                for(int i=0;i<m.GetMateEntityCount();i++) {
                    var owner=m.MateEntity(i).ReferenceComponent as IComponent2;
                    if(owner!=null&&owner.IsRoot())rootIndices.Add(i);
                }
                row["assembly_root_indices"]=rootIndices;
                if(m.Type==6)limits.Add(row);else distances.Add(row);
                continue;
            }
            if(m.GetMateEntityCount()!=2)continue;
            if(m.Type==1) {
                var data=f.GetDefinition() as IConcentricMateFeatureData;
                var ends=Enumerable.Range(0,2).Select(i=>m.MateEntity(i).ReferenceComponent as IComponent2).ToArray();
                if(ends.Any(c=>c==null)||data==null)continue;
                bool warning;int error=f.GetErrorCode2(out warning);
                var axes=new List<object>();
                for(int i=0;i<2&&!warning&&error==0;i++) {
                    var face=m.MateEntity(i).Reference as IFace2;
                    if(face==null||!((ISurface)face.GetSurface()).IsCylinder())continue;
                    var qualified=occurrence.Name2+"/"+ends[i].Name2;
                    IComponent2 part;
                    if(!byName.TryGetValue(qualified,out part)||part.ReferencedConfiguration!=ends[i].ReferencedConfiguration||
                        !String.Equals(part.GetPathName(),ends[i].GetPathName(),StringComparison.OrdinalIgnoreCase))continue;
                    var transform=part.GetTotalTransform(false);if(transform==null)continue;
                    var pose=(double[])transform.ArrayData;var p=(double[])((ISurface)face.GetSurface()).CylinderParams;
                    axes.Add(new {instance=qualified,axis_global=ApplyPose(pose,p.Skip(3).Take(3).ToArray(),false),
                        reference_point_global_m=ApplyPose(pose,p.Take(3).ToArray(),true)});
                }
                pivots.Add(new {native_feature_id=f.GetID(),mate_kind="concentric",components=ends.Select(c=>c.Name2).ToArray(),locked=data.LockRotation,
                    error=error,warning=warning,occurrence_axes=axes});
            } else if(m.Type==0) {
                var ends=Enumerable.Range(0,2).Select(i=>m.MateEntity(i).ReferenceComponent as IComponent2).ToArray();
                if(ends.Any(c=>c==null||c.IsRoot())||ends[0].Name2==ends[1].Name2)continue;
                double[] p0,a0,p1,a1;
                if(!DatumAxisLocal(ends[0],m.MateEntity(0),out p0,out a0)||!DatumAxisLocal(ends[1],m.MateEntity(1),out p1,out a1))continue;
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
                pivots.Add(new {native_feature_id=f.GetID(),mate_kind="datum_axis_coincident",components=ends.Select(c=>c.Name2).ToArray(),locked=false,
                    error=error,warning=warning,occurrence_axes=axes});
            }
        }
        return new {status="document_observation",angle_limits=limits,distance_limits=distances,unreadable_limit_count=unreadableLimits,concentric=pivots,occurrence_pose_verified=false};
    }
    public object SurveyConnectionLayers(string id) {
        var total=System.Diagnostics.Stopwatch.StartNew();
        var m=GetUserModel(id);ConnectionLayerState state;
        string root=connectionLayers.TryGetValue(id,out state)?state.Root:m.Path;
        using(var scope=new Scope(this,root,null)) {
            double scopeMs=total.Elapsed.TotalMilliseconds;var step=System.Diagnostics.Stopwatch.StartNew();
            var rows=new List<object>();bool complete=false;double hierarchyMs=0,layersMs=0,sourceMs=0;bool unchanged=false;
            using(var batch=new NativeCommandBatch(()=>Sw.CommandInProgress,v=>Sw.CommandInProgress=v)) {
                var doc=scope.Doc;var cs=UserComponents(doc);var hierarchy=ConnectionHierarchyForModel(m,doc,true);
                hierarchyMs=step.Elapsed.TotalMilliseconds;step.Restart();
                var fileSet=new HashSet<string>(m.Files,StringComparer.OrdinalIgnoreCase);
                var pathCounts=new Dictionary<string,int>(StringComparer.OrdinalIgnoreCase);
                var byName=new Dictionary<string,IComponent2>(StringComparer.Ordinal);
                complete=true;
                foreach(var c in cs) {
                    string p=c.GetPathName();
                    int cnt;pathCounts[p]=pathCounts.TryGetValue(p,out cnt)?cnt+1:1;
                    byName[c.Name2]=c;
                    if(complete&&(c.IsSuppressed()||c.IsVirtual||c.IsSpeedPak||c.GetModelDoc2()==null||!fileSet.Contains(p)))complete=false;
                }
                bool rigidTree=hierarchy==null||hierarchy.Values.All(n=>n.DocumentType!=2||n.Solving==0);
                var byParent=hierarchy==null?new Dictionary<string,List<ConnectionHierarchyNode>>():hierarchy.Values.Where(v=>v.Parent!=null).GroupBy(v=>v.Parent).ToDictionary(g=>g.Key,g=>g.ToList());
                foreach(var c in cs) {
                    var child=c.GetModelDoc2() as IModelDoc2;if(child==null||child.GetType()!=2)continue;
                    string path=c.GetPathName();int sharedCount=pathCounts[path];bool unique=sharedCount==1;
                    string activeName=child.ConfigurationManager.ActiveConfiguration.Name;
                    string refConfig=c.ReferencedConfiguration;
                    bool matched=activeName==refConfig;
                    int solving=c.Solving;
                    bool eligible=complete&&rigidTree&&unique&&!c.IsSuppressed()&&!c.IsVirtual&&!c.IsSpeedPak&&solving==0&&matched&&fileSet.Contains(path);
                    var direct=matched?(((IAssemblyDoc)child).GetComponents(true) as object[]??new object[0]).Cast<IComponent2>().ToArray():new IComponent2[0];
                    var features=matched?BasicMateFeatures(child):new IFeature[0];
                    var cid=GTComponentId(doc,c);
                    List<ConnectionHierarchyNode> observedList;
                    var observed=byParent.TryGetValue(cid,out observedList)?observedList.ToArray():new ConnectionHierarchyNode[0];
                    if(!matched&&(observed.Length==0||observed.Any(v=>v.ParentActive!=activeName||v.ParentConfiguration!=refConfig)))
                        throw new CadFault("CONNECTION_SCOPE_UNSUPPORTED","引用配置层级证据未完成。");
                    object definition=null;
                    if(complete&&matched&&solving==1&&direct.All(v=>v.GetModelDoc2() is IPartDoc))
                        definition=FlexibleDefinition(c,byName,features);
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
