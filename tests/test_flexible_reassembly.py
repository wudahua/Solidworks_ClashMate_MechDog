from pathlib import Path
import tempfile
import unittest

from sw_mcp.conversation import core, reassembled, constraint_inventory
from sw_mcp.conversation.task_engine import matching_components
from sw_mcp.conversation.motion_tasks import paired_branch_check,paired_branch_snapshot

def pose(y=0):
    return [1.,0.,0.,0.,1.,0.,0.,0.,1.,0.,y,0.]

class FlexibleTests(unittest.TestCase):
    def test_failed_layer_retirement_requires_idle_and_byte_exact_checkpoint(self):
        from types import SimpleNamespace
        from sw_mcp.bridge import CadError
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp).resolve()
            root=base/'files'/'main.SLDASM'
            cp=base/'checkpoints'/'c'
            cp.mkdir(parents=True)
            root.parent.mkdir()
            root.write_bytes(b'original')
            (cp/root.name).write_bytes(root.read_bytes())
            core.write(cp/'checkpoint.json',dict(checkpoint_id='c',model_id='m',model={'Files':[str(root)]},
                                                  files={str(root):core.digest(root)}))
            core.write(base/'导入.json',dict(path=str(root),file_count=1))
            s=SimpleNamespace(selected_assembly_layer={'limited_pivot_only':True},unknown=False,committed=False,
                              import_restored=True,checkpoint='c',model='m',folder=base,runtime=base)
            receipt=dict(restoration_status='restored',source_files_unchanged=True,model_id='m',
                         checkpoint_id='c',maximum_transform_delta=0.)
            details=dict(root_poses_preserved=True,part_files_preserved=True,non_target_assembly_parameters_preserved=False)
            error=CadError('CONNECTION_EVIDENCE_FAILED','',diagnostics={'details':details})
            def retire():return reassembled.restored_layer_failure(s,{'passed':True},receipt,error)
            self.assertEqual(retire()['restoration_status'],'unverified')
            self.assertFalse(retire()['previous_task_passed'])
            for key in ('unknown','committed'):
                setattr(s,key,True)
                self.assertIsNone(retire())
                setattr(s,key,False)
            details['root_poses_preserved']=False
            self.assertIsNone(retire())
            details['root_poses_preserved']=True
            root.write_bytes(b'changed')
            self.assertIsNone(retire())

    def test_resume_keeps_root_checkpoint_and_revokes_local_approval(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        rows=[dict(instance=k,component_id=k,document_type=1,transform=pose()) for k in ('a/h','a/r','a/base','frame','press')]
        card=dict(relative_degrees=-4,minimum_signed_mm=.1,output_component='press',stationary_component='frame',output_axis='y')
        trial=dict(moving_component_hint='h',reference_component_hint='r',support='base')
        proof=dict(limit_pivot_trial=trial,declared_scope_passed=True,assembly_layer_guard={'root_rebuilt':True})
        task=dict(phase='verified',task_id='one',task_kind='assembly_constraints',execution_consumed=True,
                  proposal={},verification=proof,plan_token='local-only',confirmation={'confirmed':True})
        with tempfile.TemporaryDirectory() as tmp:
            s=SimpleNamespace(root_connection_survey={'components':rows},model='m',folder=Path(tmp),
                selected_assembly_layer={'limited_pivot_only':True,'selected_instance':'a'},
                checkpoint='leaf',root_import_checkpoint='root',call=Mock(return_value={'passed':True,'returned_to_root':True}),
                motion_inspection={'components':rows},persist_ownership=Mock(),rescan=Mock())
            e=Mock(sessions={'one':s})
            e._submit.side_effect=lambda t,phase,fn:fn()
            e._proposals.side_effect=lambda t,p:t.update(suggested_candidate_id='new',next_action={})
            for invalid in (dict(phase='failed'),dict(execution_consumed=False),dict(verification={}),
                            dict(verification=dict(proof,assembly_layer_guard={}))):
                with self.assertRaises(core.StopBatch):reassembled.resume(e,dict(task,**invalid),card)
            s.call.assert_not_called()
            reassembled.resume(e,task,card)
            self.assertEqual(s.checkpoint,'root')
            self.assertEqual(task['task_kind'],'motion')
            self.assertFalse(task['execution_consumed'])
            self.assertNotIn('plan_token',task)
            self.assertNotIn('confirmation',task)
            self.assertEqual(task['reassembled_motion']['moving'],'a/h')
            with self.assertRaises(core.StopBatch):reassembled.resume(e,task,card)
            s.call.assert_called_once_with('_verify_connection_layer',model_id='m',rebuild_root=True,return_to_root=True)

    def test_match_uses_full_occurrence(self):
        items=[dict(instance='0001_01234567_branch-'+str(i)+'/0002_abcdef01_pin-1') for i in (1,2)]
        self.assertEqual(matching_components(items,'branch-2/pin-1',None),items[1:])
        self.assertEqual(matching_components(items,'pin-1',None),items)

    def test_only_one_unique_path_with_one_limit(self):
        leaf=dict(solving_mode=1,shared_document_instances=1,configuration_matched=True,
            internal_fixed_components=1,internal_direct_components=5,instance='a/b',
            flexible_definition=dict(status='document_observation',angle_limits=[dict(status='observed')]))
        layers=[dict(leaf,instance='a',flexible_definition=None),leaf]
        inv=dict(inventory_complete=True,source_files_unchanged=True,layers=layers)
        rev=dict(component_count=31,write_scope_blockers=[dict(code='FLEXIBLE_SUBASSEMBLY_WRITE_UNVALIDATED')]*2)
        choose=constraint_inventory.limited_leaf
        self.assertEqual(choose(inv,rev),leaf)
        for change in [dict(shared_document_instances=2),dict(instance='c/d'),dict(solving_mode=0),
                       dict(configuration_matched=False),dict(internal_fixed_components=0),dict(flexible_definition=None)]:
            self.assertIsNone(choose(dict(inv,layers=[layers[0],dict(leaf,**change)]),rev))
        self.assertIsNone(choose(inv,dict(rev,component_count=129)))
        self.assertIsNone(choose(inv,dict(rev,write_scope_blockers=[])))

    def test_other_branch_every_sample_and_child_hash(self):
        with tempfile.TemporaryDirectory() as tmp:
            f=Path(tmp)/'child.SLDASM'
            f.write_bytes(b'original')
            rows=[dict(instance=n,component_id=i,path=str(f)) for i,n in enumerate(['a/b/pin','a/output','b/output','frame'])]
            state=paired_branch_snapshot(dict(axis_evidence=dict(occurrence='a/b',shared_document_instances=2)),rows)
            grid=[{i:pose() for i in range(4)} for _ in range(3)]
            grid[1][1]=pose(.01)
            self.assertEqual(paired_branch_check(state,grid)['protected_count'],2)
            grid[1][2]=pose(.00002)
            with self.assertRaises(core.StopBatch):paired_branch_check(state,grid)
            grid[1][2]=pose()
            f.write_bytes(b'changed')
            with self.assertRaises(core.StopBatch):paired_branch_check(state,grid)

    def test_output_binding_and_unrequested_movement(self):
        rows=[dict(instance=k,component_id=k,document_type=1) for k in ('a/h','a/r','a/base','frame','press')]
        trial=dict(moving_component_hint='h',reference_component_hint='r',support='base')
        spec=dict(relative_degrees=-4,minimum_signed_mm=.1,output_component='press',stationary_component='frame',output_axis='y')
        card=reassembled.bind(spec,rows,trial,'a')
        grid=[{k['instance']:pose() for k in rows} for _ in range(31)]
        grid[-1]['press']=pose(.00011)
        self.assertTrue(reassembled.audit(card,grid)['passed'])
        grid[4]['frame']=pose(.001)
        with self.assertRaises(core.StopBatch):reassembled.audit(card,grid)
        grid[4]['frame']=pose()
        grid[-1]['press']=pose(-.001)
        with self.assertRaises(core.StopBatch):reassembled.audit(card,grid)
        for change in [dict(relative_degrees=0),dict(relative_degrees=7),dict(output_component='a/r'),
                       dict(minimum_signed_mm=float('nan')),dict(output_component='frame'),dict(output_axis='v')]:
            with self.assertRaises(core.StopBatch):reassembled.bind(dict(spec,**change),rows,trial,'a')
