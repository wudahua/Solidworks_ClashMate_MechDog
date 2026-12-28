using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;

// Keep the native search policy identical at import and at cold reopen.
// Do not retry an open or silently continue if the previous setting was lost.
public static class OwnedAssemblyOpen {
    // Only a fresh, verified local copy with its two separate part files.
    public static bool SmallFlatImport(string assembly,string[] files) {
        return !String.IsNullOrEmpty(assembly) && files!=null && files.Length==3 &&
            String.Equals(files[0],assembly,StringComparison.OrdinalIgnoreCase) &&
            assembly.EndsWith(".sldasm",StringComparison.OrdinalIgnoreCase) &&
            files.Skip(1).All(p=>!String.IsNullOrEmpty(p) &&
                p.EndsWith(".sldprt",StringComparison.OrdinalIgnoreCase) &&
                String.Equals(Path.GetDirectoryName(p),Path.GetDirectoryName(assembly),StringComparison.OrdinalIgnoreCase)) &&
            files.Distinct(StringComparer.OrdinalIgnoreCase).Count()==3;
    }

    public static T OpenOnce<T>(bool resolved, Func<Func<T>,T> inBatch,
                                Action<string> stage, Func<bool,T> open) {
        Func<T> invoke=()=>{
            stage(resolved?"open_resolved_assembly":"open_native_assembly");
            T doc=open(resolved);
            stage("assembly_open_returned");
            return doc;
        };
        return resolved ? inBatch(invoke) : invoke();
    }

    public static bool UsesLocalReferences(string directory) {
        return !string.IsNullOrEmpty(directory) && File.Exists(Path.Combine(directory,"gear-copy-preparation.json"));
    }

    public static bool EndBatch(int completed,int total,int loaded) {
        // Avoid extra close/reopen cycles on small graphs with interdependent parts.
        // Large preloads use a smaller working set, including incidental references.
        return completed==total || loaded>=24 || (total>24 && loaded>=6);
    }

    public static T LocalReferences<T>(Func<bool> read, Action<bool> set, Func<T> open) {
        bool original=read();
        Exception failure=null;
        try {
            if(original)set(false);
            if(original && read())throw new CadFault("MODEL_PREFLIGHT_FAILED","无法临时关闭标准件自动替换，未打开副本。",
                new{stage="owned_assembly_search_option",open_dispatched=false});
            return open();
        } catch(Exception e) {
            failure=e;
            throw;
        } finally {
            try {
                if(original || read()!=original)set(original);
                if(read()!=original)throw new CadFault("MODEL_PREFLIGHT_FAILED","标准件搜索设置恢复核验失败，请检查当前实例。",
                    new{stage="gear_import_preference_restore",expected=original});
            } catch(Exception restore) {
                if(failure==null)throw;
                throw new CadFault("MODEL_PREFLIGHT_FAILED","副本操作失败，且标准件搜索设置恢复未确认。",
                    new{stage="gear_import_preference_restore",expected=original,original_failure=failure.ToString(),
                        preference_failure=restore.ToString(),retry_write_allowed=false});
            }
        }
    }

    public static T HiddenParts<T>(Func<bool> read, Action<bool> set, Func<T> open) {
        bool original=read();
        Exception failure=null;
        try {
            if(original)set(false);
            if(original && read())throw new CadFault("MODEL_PREFLIGHT_FAILED","无法临时隐藏零件窗口，未打开副本。",
                new{stage="owned_assembly_hidden_parts",open_dispatched=false});
            return open();
        } catch(Exception e) {
            failure=e;
            throw;
        } finally {
            try {
                if(original || read()!=original)set(original);
                if(read()!=original)throw new CadFault("MODEL_PREFLIGHT_FAILED","零件窗口可见性恢复核验失败，请检查当前实例。",
                    new{stage="owned_assembly_hidden_parts_restore",expected=original});
            } catch(Exception restore) {
                if(failure==null)throw;
                throw new CadFault("MODEL_PREFLIGHT_FAILED","副本预加载失败，且零件窗口可见性恢复未确认。",
                    new{stage="owned_assembly_hidden_parts_restore",expected=original,original_failure=failure.ToString(),
                        visibility_failure=restore.ToString(),retry_write_allowed=false});
            }
        }
    }

    public static void RequireSameInstances(IEnumerable<string> expected,IEnumerable<string> observed) {
        var before=new HashSet<string>(expected,StringComparer.Ordinal);
        var after=new HashSet<string>(observed,StringComparer.Ordinal);
        if(before.SetEquals(after))return;
        var missing=before.Except(after).OrderBy(k=>k,StringComparer.Ordinal).ToArray();
        var added=after.Except(before).OrderBy(k=>k,StringComparer.Ordinal).ToArray();
        throw new CadFault("CHECKPOINT_COMPONENT_SET_MISMATCH","恢复时组件实例清单与检查点不一致，未按部分组件判定恢复成功。",
            new{expected_count=before.Count,observed_count=after.Count,missing_count=missing.Length,
                unexpected_count=added.Length,missing_instances=missing.Take(12).ToArray(),
                unexpected_instances=added.Take(12).ToArray(),details_truncated=missing.Length>12||added.Length>12,
                retry_write_allowed=false});
    }
}
