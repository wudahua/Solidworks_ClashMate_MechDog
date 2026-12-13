using System;
using System.IO;
using System.Linq;
using System.Collections.Generic;
using System.Text.RegularExpressions;

public static class ImportReferences {
    public static bool VirtualHint(string path) {
        return Regex.IsMatch(path??"",@"(?:^|[\\/])VC~~[\\/]",RegexOptions.IgnoreCase)&&Path.GetFileNameWithoutExtension(path).Contains("^")&&new[]{".SLDPRT",".SLDASM"}.ContainsExtension(Path.GetExtension(path));
    }
    static bool ContainsExtension(this string[] values,string extension){foreach(string v in values)if(v.Equals(extension,StringComparison.OrdinalIgnoreCase))return true;return false;}
    // Only enrich a rejection. Opening an assembly with skipped references or
    // rebinding a similar file would change the mechanism under test.
    public static void RequireImportReference(string path,string[] catalog,Func<string,string[]> direct) {
        try { RequireExternal(path); }
        catch(CadFault failure) {
            if(failure.Code!="SOURCE_REFERENCE_MISSING")throw;
            var missing=catalog.Where(p=>!VirtualHint(p)&&!File.Exists(p)&&
                new[]{".SLDASM",".SLDPRT"}.ContainsExtension(Path.GetExtension(p))).ToArray();
            var parents=catalog.Where(p=>!VirtualHint(p)&&File.Exists(p)&&
                new[]{".SLDASM",".SLDPRT"}.ContainsExtension(Path.GetExtension(p)))
                .OrderByDescending(p=>p.EndsWith(".SLDASM",StringComparison.OrdinalIgnoreCase)).ToArray();
            var edges=new List<KeyValuePair<string,string>>();
            int scanned=0,failed=0;
            foreach(string doc in parents.Take(32)) {
                try {
                    foreach(string child in direct(doc))
                        edges.Add(new KeyValuePair<string,string>(doc,child));
                    scanned++;
                } catch(System.Runtime.InteropServices.COMException) {failed++;break;}
                catch(Exception e) {if(e.Message!="DEPENDENCY_LIST_INVALID")throw;failed++;}
            }
            var rows=missing.Take(16).Select(p=>new {
                name=Path.GetFileName(p),
                referencing_documents=edges.Where(e=>String.Equals(e.Value,p,StringComparison.OrdinalIgnoreCase))
                    .Select(e=>Path.GetFileName(e.Key)).Distinct(StringComparer.OrdinalIgnoreCase).ToArray()
            }).ToArray();
            throw new CadFault(failure.Code,"外部引用在当前路径不可读。请补齐原文件或提供完整打包的装配体，未跳过或替换引用。",new {
                reference_name=Path.GetFileName(path),reference_status="missing_or_unreadable_external_file",
                native_is_virtual_checked=false,source_documents_opened=false,missing_reference_count=missing.Length,
                missing_references=rows,missing_list_truncated=rows.Length<missing.Length,
                parent_lookup_scope="direct_disk_dependencies_not_active_component_proof",
                documents_scanned=scanned,documents_unchecked=parents.Length-scanned,lookup_errors=failed,
                root_direct_references=edges.Where(e=>e.Key==catalog[0]).Select(e=>Path.GetFileName(e.Value)).Take(32).ToArray(),
                root_reference_count_observed=edges.Count(e=>e.Key==catalog[0])
            });
        }
    }
    public static void RequireExternal(string path) {
        if(VirtualHint(path))throw new CadFault("VIRTUAL_COMPONENT_REFERENCE_UNSUPPORTED","检测到疑似内嵌虚拟组件引用；旧临时路径不等于丢失外部零件。当前默认导入不外部化，请显式开启副本外部化或在装配副本中另存为外部零件。",new{reference_name=Path.GetFileName(path),reference_status="suspected_virtual_embedded_reference",classification_source="VC_directory_and_embedded_name_hint_not_native_confirmation",native_is_virtual_checked=false,required_option="materialize_virtual_components",required_value=true,old_machine_path_redacted=true});
        if(!new[]{".SLDASM",".SLDPRT"}.ContainsExtension(Path.GetExtension(path)))throw new CadFault("SOURCE_REFERENCE_TYPE_UNSUPPORTED","引用不是受支持的零件或装配文件。",new{reference_name=Path.GetFileName(path),reference_status="unsupported_document_type"});
        if(!File.Exists(path))throw new CadFault("SOURCE_REFERENCE_MISSING","外部零件或装配引用在当前路径不可读；未将其判为已确认虚拟组件。",new{reference_name=Path.GetFileName(path),reference_status="missing_or_unreadable_external_file",native_is_virtual_checked=false});
    }
}
