using System;
using System.Collections;
using System.Linq;
using System.Text;
using System.Collections.Generic;

// Pure pagination policy. Geometry completeness is independent of page end.
public static class GeometryPageBudget {
    public static void CompactMetadata(Dictionary<string,object> response) {
        if(response==null)return;
        object raw;
        if(response.TryGetValue("mate_context_scan",out raw)&&raw is Dictionary<string,object>) {
            var ctx=(Dictionary<string,object>)raw;
            object urRaw;
            if(ctx.TryGetValue("unresolved_references",out urRaw)&&urRaw is IEnumerable&&!(urRaw is string)) {
                var counts=new Dictionary<string,int>(StringComparer.Ordinal);
                var meta=new Dictionary<string,Tuple<string,string>>(StringComparer.Ordinal);
                int omitted=0;
                foreach(var item in (IEnumerable)urRaw) {
                    if(item==null)continue;
                    omitted++;
                    string reason="unknown",cause="unknown";
                    var dict=item as Dictionary<string,object>;
                    if(dict!=null) {
                        object v;
                        if(dict.TryGetValue("reason",out v)&&v!=null)reason=v.ToString();
                        if(dict.TryGetValue("cause",out v)&&v!=null)cause=v.ToString();
                    } else {
                        var t=item.GetType();
                        var rp=t.GetProperty("reason");
                        var cp=t.GetProperty("cause");
                        if(rp!=null){var rv=rp.GetValue(item,null);if(rv!=null)reason=rv.ToString();}
                        if(cp!=null){var cv=cp.GetValue(item,null);if(cv!=null)cause=cv.ToString();}
                    }
                    string key=reason+"\u001f"+cause;
                    int prev;
                    counts.TryGetValue(key,out prev);
                    counts[key]=prev+1;
                    if(!meta.ContainsKey(key))meta[key]=Tuple.Create(reason,cause);
                }
                if(omitted>0) {
                    var summary=counts.OrderByDescending(kv=>kv.Value).ThenBy(kv=>kv.Key,StringComparer.Ordinal)
                        .Take(16)
                        .Select(kv=>new Dictionary<string,object>{
                            {"reason",meta[kv.Key].Item1},
                            {"cause",meta[kv.Key].Item2},
                            {"count",kv.Value}
                        }).ToArray();
                    ctx["unresolved_references"]=new object[0];
                    ctx["unresolved_references_omitted_in_compact"]=true;
                    ctx["unresolved_references_omitted_count"]=omitted;
                    ctx["unresolved_references_summary"]=summary;
                    ctx["unresolved_references_truncated"]=true;
                }
            }
        }
        if(response.ContainsKey("scan_host_timings")&&response.ContainsKey("host_timings")) {
            response.Remove("scan_host_timings");
            response["scan_host_timings_omitted_in_compact"]=true;
        }
    }

    public static void MeasureHeaderBytes(Dictionary<string,object> response,Func<object,string> serialize,out int headerBytes,out int mateContextBytes) {
        headerBytes=0;mateContextBytes=0;
        if(response==null||serialize==null)return;
        var header=new Dictionary<string,object>(response);
        header["entities"]=new object[0];
        headerBytes=Encoding.UTF8.GetByteCount(serialize(header));
        object raw;
        if(response.TryGetValue("mate_context_scan",out raw)&&raw!=null)
            mateContextBytes=Encoding.UTF8.GetByteCount(serialize(raw));
    }

    public static void Apply(Dictionary<string,object> response,List<Dictionary<string,object>> page,int offset,int total,int requested,Func<int,string> cursor,Func<object,string> serialize,int budget=16000){
        if(offset<0||offset>total||page.Count>total-offset)throw new InvalidOperationException("page_range_invalid");
        response["entities"]=page;response["requested_limit"]=requested;response["payload_budget_bytes"]=budget;
        response["page_reduction_reason"]=null;
        while(true){
            int next=checked(offset+page.Count);bool more=next<total;
            if(more&&page.Count==0)throw new InvalidOperationException("empty_page_cannot_advance");
            string token=more?cursor(next):null;
            if(more&&(string.IsNullOrEmpty(token)||token==cursor(offset)))throw new InvalidOperationException("cursor_did_not_advance");
            response["returned"]=page.Count;response["next_offset"]=more?(object)next:null;
            response["next_offset_delta"]=more?page.Count:0;response["next_cursor"]=token;
            response["frozen_pages_complete"]=!more;
            if(Encoding.UTF8.GetByteCount(serialize(response))<=budget)return;
            if(page.Count<=1)throw new InvalidOperationException("metadata_and_single_entity_exceed_budget");
            page.RemoveAt(page.Count-1);response["page_reduction_reason"]="payload_byte_budget";
        }
    }
}
