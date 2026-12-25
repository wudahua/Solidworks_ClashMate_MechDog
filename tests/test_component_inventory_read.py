"""Bounded full-inventory reacquisition; never retries native failures or accepts a partial set."""
import json,os,pathlib,subprocess,tempfile,unittest
ROOT=pathlib.Path(__file__).resolve().parents[1]
@unittest.skipUnless(os.name=='nt','Windows compiler required')
class ComponentReadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp=tempfile.TemporaryDirectory();cls.addClassCleanup(cls.temp.cleanup);cls.exe=pathlib.Path(cls.temp.name)/'inventory.exe'
        compiler=pathlib.Path(os.environ['WINDIR'])/'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
        r=subprocess.run([str(compiler),'/nologo','/reference:System.Web.Extensions.dll','/out:'+str(cls.exe),*[str(ROOT/n) for n in ('executor/CadFault.cs','executor/ComponentInventoryRead.cs','tests/ComponentInventoryReadTests.cs')]],capture_output=True,timeout=30)
        if r.returncode:raise AssertionError((r.stdout+r.stderr).decode(errors='replace'))
    def read(self,mode):
        r=subprocess.run([str(self.exe),mode],capture_output=True,timeout=10);self.assertEqual(r.returncode,0,r.stderr);return json.loads(r.stdout)
    def test_valid_set_is_read_once_preserving_order_and_exact_objects(self):
        r=self.read('valid');self.assertTrue(r['ok']);self.assertEqual(r['rows'],[2,1]);self.assertTrue(r['same_original_instances']);self.assertEqual(r['calls'],1);self.assertEqual(r['pauses'],0)
    def test_one_bad_interface_reacquires_whole_set(self):
        r=self.read('recover_once');self.assertTrue(r['ok']);self.assertEqual(r['calls'],2);self.assertEqual(r['rows'],[2,1])
    def test_third_read_can_recover_but_never_exceeds_three(self):
        r=self.read('recover_twice');self.assertTrue(r['ok']);self.assertEqual(r['calls'],3);self.assertEqual(r['pauses'],2)
    def test_persistent_bad_interface_is_structured_failure_no_partial_rows(self):
        r=self.read('always_bad');self.assertFalse(r['ok']);self.assertEqual(r['code'],'API_TYPE_MISMATCH');self.assertEqual(r['calls'],3);self.assertNotIn('rows',r)
        self.assertFalse(r['details']['components_skipped']);self.assertFalse(r['details']['native_write_replayed']);self.assertFalse(r['details']['partial_inventory_returned'])
    def test_changed_count_refuses_instead_of_silently_dropping_component(self):
        r=self.read('count_change');self.assertFalse(r['ok']);self.assertEqual(r['details']['reason'],'component_count_changed');self.assertEqual(r['calls'],2)
    def test_changed_document_or_configuration_is_never_retried(self):
        r=self.read('context_change');self.assertFalse(r['ok']);self.assertEqual(r['details']['reason'],'document_context_changed')
    def test_native_com_failure_is_not_retried(self):
        r=self.read('com_error');self.assertEqual(r['type'],'COMException');self.assertEqual(r['calls'],1);self.assertEqual(r['pauses'],0)
    def test_array_getter_failure_is_not_a_bad_element_retry(self):
        r=self.read('fetch_invalidcast');self.assertEqual(r['type'],'InvalidCastException');self.assertEqual(r['calls'],1)
    def test_null_collection_is_not_replaced_by_empty(self):
        r=self.read('missing');self.assertFalse(r['ok']);self.assertEqual(r['details']['reason'],'native_collection_missing');self.assertEqual(r['calls'],1)
    def test_null_element_is_never_omitted(self):self.assertFalse(self.read('null_entry')['ok'])
    def test_real_empty_collection_remains_empty(self):self.assertEqual(self.read('empty')['rows'],[])
@unittest.skipUnless(os.name=='nt','Windows compiler required')
class OwnedReopenTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp=tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        path=pathlib.Path(tmp.name)
        cls.exe=path/'reopen.exe'
        driver=path/'reopen.cs'
        driver.write_text(r'''
using System;
using System.Linq;
using System.Web.Script.Serialization;
class Driver {
    static void Main(string[] args) {
        Console.OutputEncoding=new System.Text.UTF8Encoding(false);
        var mode=args[0];
        bool state=mode!="off" && mode!="changed_inside";
        int writes=0,opens=0;
        string error=null;
        object diagnostics=null;
        try {
            if(mode=="batch") {
                int loaded=0;
                for(int i=1;i<=45;i++) {
                    loaded++;
                    opens=Math.Max(loaded,opens);
                    if(OwnedAssemblyOpen.EndBatch(i,45,loaded)){writes++;loaded=0;}
                }
                state=loaded==0 && OwnedAssemblyOpen.EndBatch(1,45,9);
            } else if(mode=="small") {
                for(int total=1;total<=24;total++) {
                    for(int i=1;i<=total;i++)
                        if(OwnedAssemblyOpen.EndBatch(i,total,i)!=(i==total))throw new Exception("unexpected_boundary");
                }
                state=OwnedAssemblyOpen.EndBatch(5,22,24) && OwnedAssemblyOpen.EndBatch(6,25,6)
                    && !OwnedAssemblyOpen.EndBatch(5,25,5);
            } else if(mode.StartsWith("set_")) {
                var before=Enumerable.Range(0,20).Select(i=>"branch/"+i).ToArray();
                var after=mode=="set_same"?before.Reverse():mode=="set_many"?new string[0]:
                    before.Skip(1).Concat(new[]{"other/0"});
                OwnedAssemblyOpen.RequireSameInstances(before,after);
            } else if(mode.StartsWith("hidden_")) {
                state=mode!="hidden_off" && mode!="hidden_changed_inside";
                OwnedAssemblyOpen.HiddenParts(()=>state,value=>{
                    writes++;
                    if(mode=="hidden_both_fail"&&value)throw new Exception("lost_connection");
                    if(mode=="hidden_cannot_disable"&&!value || mode=="hidden_cannot_restore"&&value)return;
                    state=value;
                },()=>{
                    opens++;
                    if(state)throw new Exception("wrong_visibility");
                    if(mode=="hidden_changed_inside")state=true;
                    if(mode=="hidden_failure"||mode=="hidden_both_fail")throw new Exception("native_open_failed");
                    return true;
                });
            } else {
                OwnedAssemblyOpen.LocalReferences(()=>state,value=>{
                    writes++;
                    if(mode=="both_fail"&&value)throw new Exception("lost_connection");
                    if(mode=="cannot_disable"&&!value || mode=="cannot_restore"&&value)return;
                    state=value;
                },()=>{
                    opens++;
                    if(state)throw new Exception("wrong_policy");
                    if(mode=="changed_inside")state=true;
                    if(mode=="failure"||mode=="both_fail")throw new Exception("native_open_failed");
                    return true;
                });
            }
        } catch(CadFault f){error=f.Code;diagnostics=f.Diagnostics;}
          catch(Exception e){error=e.Message;}
        Console.Write(new JavaScriptSerializer().Serialize(new{state,writes,opens,error,diagnostics}));
    }
}
''',encoding='utf-8-sig')
        compiler=pathlib.Path(os.environ['WINDIR'])/'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
        subprocess.run([str(compiler),'/nologo','/reference:System.Web.Extensions.dll','/out:'+str(cls.exe),
                        str(ROOT/'executor/CadFault.cs'),str(ROOT/'executor/OwnedAssemblyOpen.cs'),str(driver)],
                       check=True,timeout=30)

    def call(self,mode):
        return json.loads(subprocess.check_output([str(self.exe),mode],timeout=10))

    def test_open_restores_both_initial_values(self):
        for mode,initial,writes in [('on',True,2),('off',False,0)]:
            result=self.call(mode)
            self.assertEqual((result['state'],result['writes'],result['opens'],result['error']),(initial,writes,1,None))

    def test_initially_disabled_setting_changed_by_open_is_restored(self):
        result=self.call('changed_inside')
        self.assertEqual((result['state'],result['writes'],result['opens'],result['error']),(False,1,1,None))

    def test_open_exception_restores_without_retry(self):
        result=self.call('failure')
        self.assertEqual((result['error'],result['state'],result['opens']),('native_open_failed',True,1))

    def test_refuses_open_if_search_stays_enabled(self):
        result=self.call('cannot_disable')
        self.assertEqual((result['error'],result['opens']),('MODEL_PREFLIGHT_FAILED',0))

    def test_hidden_parts_restores_and_refuses_unsafe_visibility(self):
        for mode,initial,writes in [('hidden_on',True,2),('hidden_off',False,0),('hidden_changed_inside',False,1)]:
            result=self.call(mode)
            self.assertEqual((result['state'],result['writes'],result['opens'],result['error']),(initial,writes,1,None))
        failed=self.call('hidden_failure')
        self.assertEqual((failed['error'],failed['state'],failed['opens']),('native_open_failed',True,1))
        blocked=self.call('hidden_cannot_disable')
        self.assertEqual((blocked['error'],blocked['opens']),('MODEL_PREFLIGHT_FAILED',0))
        unrestored=self.call('hidden_cannot_restore')
        self.assertEqual((unrestored['error'],unrestored['opens']),('MODEL_PREFLIGHT_FAILED',1))
        both=self.call('hidden_both_fail')
        self.assertEqual((both['error'],both['opens']),('MODEL_PREFLIGHT_FAILED',1))

    def test_bounded_metadata_batches_include_last_partial_and_extra_references(self):
        r=self.call('batch')
        self.assertEqual((r['opens'],r['writes'],r['state'],r['error']),(6,8,True,None))

    def test_small_preload_retains_single_close_unless_references_reach_limit(self):
        r=self.call('small')
        self.assertTrue(r['state'])
        self.assertIsNone(r['error'])

    def test_disconnect_does_not_hide_the_original_failure(self):
        r=self.call('both_fail')
        self.assertEqual(r['opens'],1)
        self.assertIn('native_open_failed',r['diagnostics']['original_failure'])
        self.assertIn('lost_connection',r['diagnostics']['preference_failure'])
        self.assertFalse(r['diagnostics']['retry_write_allowed'])

    def test_failed_preference_restore_is_not_success(self):
        result=self.call('cannot_restore')
        self.assertEqual(result['error'],'MODEL_PREFLIGHT_FAILED')
        self.assertEqual(result['diagnostics']['stage'],'gear_import_preference_restore')

    def test_reordering_allowed_but_same_count_replacement_refused(self):
        self.assertIsNone(self.call('set_same')['error'])
        result=self.call('set_changed')
        self.assertEqual(result['error'],'CHECKPOINT_COMPONENT_SET_MISMATCH')
        d=result['diagnostics']
        self.assertEqual((d['missing_instances'],d['unexpected_instances']),(['branch/0'],['other/0']))
        self.assertFalse(d['retry_write_allowed'])

    def test_bounded_instance_evidence_keeps_exact_totals(self):
        d=self.call('set_many')['diagnostics']
        self.assertTrue(d['details_truncated'])
        self.assertEqual((d['missing_count'],len(d['missing_instances'])),(20,12))

if __name__=='__main__':unittest.main()
