using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;

internal static class PlaybackParts {
    internal static string SelectRoot(string[] files,string name) {
        var roots=files.Where(p=>Path.GetExtension(p).Equals(".sldasm",StringComparison.OrdinalIgnoreCase)
            && (name==null || String.Equals(Path.GetFileName(p),name,StringComparison.Ordinal))).ToArray();
        if(roots.Length!=1)throw new Exception("PLAYBACK_ROOT_ASSEMBLY_INVALID");
        return roots[0];
    }
    // Only an edge from a reachable part can explain a non-occurrence file.
    // A package entry or an open document alone is not a dependency witness.
    internal static Dictionary<string,string> Check(string assembly,IEnumerable<string> expected,
        IEnumerable<string> instances,IEnumerable<string> loaded,Func<string,string[]> dependencies) {
        var cmp=StringComparer.OrdinalIgnoreCase;
        var all=new HashSet<string>(expected,cmp);
        var seen=new HashSet<string>(instances,cmp);
        var docs=new HashSet<string>(loaded,cmp);
        var witness=new Dictionary<string,string>(cmp);
        if(seen.Count==0||!seen.IsSubsetOf(all)||!docs.Remove(assembly)||!docs.IsSubsetOf(all))
            throw new Exception("PLAYBACK_REFERENCE_SET_MISMATCH document_scope");
        if(seen.SetEquals(all))return witness;
        if(!docs.SetEquals(all)||all.Count>256)throw new Exception("PLAYBACK_REFERENCE_SET_MISMATCH unobserved_input");
        var queue=new Queue<string>(seen);
        while(queue.Count!=0) {
            var parent=queue.Dequeue();
            foreach(string child in dependencies(parent)) {
                if(!all.Contains(child))throw new Exception("PLAYBACK_REFERENCE_SET_MISMATCH outside_dependency");
                if(!seen.Add(child))continue;
                witness.Add(Path.GetFileName(child),Path.GetFileName(parent));
                queue.Enqueue(child);
            }
        }
        if(!seen.SetEquals(all))throw new Exception("PLAYBACK_REFERENCE_SET_MISMATCH orphan_input");
        return witness;
    }
}
