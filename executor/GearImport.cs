using System;
using System.IO;
using System.Linq;
using System.Collections.Generic;
using SolidWorks.Interop.sldworks;
using SolidWorks.Interop.swconst;

public partial class Cad {
    // Shared copy isolation policy; this does not infer gear roles or intent.
    public object ImportGearAssembly(string source,bool materializeVirtual,string copyId=null) {
        return ImportNamedOwnedAssembly(source,materializeVirtual,copyId,false);
    }
    public object ImportConstraintAssembly(string source,bool materializeVirtual,string copyId=null) {
        return ImportNamedOwnedAssembly(source,materializeVirtual,copyId,true);
    }
    object ImportNamedOwnedAssembly(string source,bool materializeVirtual,string copyId,bool constraintScope) {
        if((Sw.GetDocuments() as object[]??new object[0]).Length!=0)
            throw new CadFault("MODEL_PREFLIGHT_FAILED","保名导入要求本次专用空实例，未关闭或替换任何已有文档。");
        if(materializeVirtual)throw new CadFault(constraintScope?"CONNECTION_SCOPE_UNSUPPORTED":"EXTERNAL_GEAR_SCOPE_UNSUPPORTED","保名导入目前要求外部零件，不静默外部化虚拟组件。");
        return WithLocalReferences(()=>ImportUserAssembly(source,null,null,null,copyId,false,true,constraintScope));
    }
    T WithLocalReferences<T>(Func<T> open) {
        int option=(int)swUserPreferenceToggle_e.swUseFolderAsDefaultSearchLocation;
        return OwnedAssemblyOpen.LocalReferences(()=>Sw.GetUserPreferenceToggle(option),
            value=>Sw.SetUserPreferenceToggle(option,value),open);
    }
    void PrepareGearCopyMetadata(UserModel model) {
        var timer=System.Diagnostics.Stopwatch.StartNew();
        var changes=new List<object>();
        var batches=new List<object>();
        var fileSet=new HashSet<string>(model.Files,StringComparer.OrdinalIgnoreCase);
        string[] parts=model.Files.Where(p=>p.EndsWith(".SLDPRT",StringComparison.OrdinalIgnoreCase)).ToArray();
        int completed=0;
        OwnedAssemblyOpen.HiddenParts(()=>Sw.GetDocumentVisible((int)swDocumentTypes_e.swDocPART),
            value=>Sw.DocumentVisible(value,(int)swDocumentTypes_e.swDocPART),()=>{
                foreach(string path in parts) {
                    Progress(activeJobId,"prepare_gear_copy_metadata",completed++,parts.Length,null);int error=0,warning=0;var doc=Sw.OpenDoc6(path,1,1,"",ref error,ref warning) as IModelDoc2;
                    if(doc==null||!String.Equals(doc.GetPathName(),path,StringComparison.OrdinalIgnoreCase))
                        throw new CadFault("MODEL_PREFLIGHT_FAILED","副本零件预加载身份不符，未保存其他路径。",new{requested_path=path,actual_path=doc==null?null:doc.GetPathName(),native_error=error,native_warning=warning});
                    var loaded=(Sw.GetDocuments() as object[]??new object[0]).Cast<IModelDoc2>().ToArray();
                    if(loaded.Any(d=>!fileSet.Contains(d.GetPathName())))
                        throw new CadFault("MODEL_PREFLIGHT_FAILED","副本预加载带入外部文档，停止写入。",new{stage="gear_copy_metadata_isolation"});
                    int before=doc.Extension.ToolboxPartType;
                    if(before!=0) {
                        doc.Extension.ToolboxPartType=0;
                        if(doc.Extension.ToolboxPartType!=0)throw new CadFault("MODEL_PREFLIGHT_FAILED","副本 Toolbox 标记清理未生效。");
                        Save(doc,path);changes.Add(new{path=path,before=before,after=0,scope="copy_only_toolbox_metadata_not_geometry_or_original_library"});
                    }
                    // In-context references can bring in more documents than the batch size.
                    if(OwnedAssemblyOpen.EndBatch(completed,parts.Length,loaded.Length)) {
                        CloseUserDocuments(model.Files);
                        int remaining=Sw.GetDocumentCount();
                        batches.Add(new{completed,loaded=loaded.Length,remaining});
                        Log("OWNED_COPY_METADATA_BATCH "+Json.Serialize(batches.Last()));
                        if(remaining!=0)throw new CadFault("MODEL_PREFLIGHT_FAILED","副本零件批次结束后仍有加载的文档，未继续预加载。",
                            new{stage="gear_copy_batch_close",completed,remaining});
                    }
                }
                return true;
            });
        // Metadata preparation can load the assembly through in-context references.
        // Discard that cache; the actual import must reopen the prepared disk copies.
        Progress(activeJobId,"reload_after_gear_copy_metadata",0,0,null);
        if((Sw.GetDocuments() as object[]??new object[0]).Length!=0)throw new CadFault("MODEL_PREFLIGHT_FAILED","副本元数据准备后仍有文档加载，未混用旧缓存。",new{stage="gear_copy_cache_close"});
        VerifyUserSources(model);
        AtomicJson(Path.Combine(model.Directory,"gear-copy-preparation.json"),new{naming="original_basename_in_unique_owned_directory",toolbox_copy_metadata_changes=changes,
            metadata_batches=batches,hidden_parts_mode=true,elapsed_ms=timer.Elapsed.TotalMilliseconds,source_and_global_library_written=false,reason="preserve_component_pattern_names_and_prevent_library_substitution_on_reopen"});
    }
    string ImportMateParameters(IModelDoc2 doc,bool includeReferenceCalculation=false) {
        return ProbeWorkingState.MateParameters(doc,includeReferenceCalculation);
    }
}
