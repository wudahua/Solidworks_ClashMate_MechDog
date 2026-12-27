from pathlib import Path
import tempfile
import unittest

from sw_mcp.conversation import core, reassembled, constraint_inventory, axis_guidance
from sw_mcp.conversation.task_engine import matching_components
from sw_mcp.conversation.motion_tasks import (
    paired_branch_check, paired_branch_snapshot,
    flexible_branch_check, flexible_branch_snapshot,
)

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

    def test_unified_instance_path_review_multi_config_and_datum_axis_four_bar(self):
        # Multi-config z1/z2 (non-active) vs z3 (active) on shared document
        cs=[
            dict(component_id='c1',instance='sa-1',configuration='z1',subassembly_solving=1,document_type=2),
            dict(component_id='c1a',instance='sa-1/p1',parent_component_id='c1',document_type=1,
                 parent_referenced_configuration='z1',parent_active_configuration='z3',
                 parent_fixed_source='referenced_configuration_root',parent_document_fixed_component=True),
            dict(component_id='c2',instance='sa-2',configuration='z2',subassembly_solving=1,document_type=2),
            dict(component_id='c2a',instance='sa-2/p1',parent_component_id='c2',document_type=1,
                 parent_referenced_configuration='z2',parent_active_configuration='z3',
                 parent_fixed_source='referenced_configuration_root',parent_document_fixed_component=True),
            dict(component_id='c3',instance='sa-3',configuration='z3',subassembly_solving=1,document_type=2),
            dict(component_id='c3a',instance='sa-3/p1',parent_component_id='c3',document_type=1,
                 parent_document_fixed_component=True),
        ]
        layers=[
            dict(component_id='c1',instance='sa-1',document_path='sa.sldasm',configuration='z1',active_configuration='z3',
                 configuration_matched=False,configuration_switched=False,solving_mode=1,native_rigid=False,
                 shared_document_instances=3,inventory_source='referenced_configuration_root',
                 internal_direct_components=1,internal_fixed_components=1,internal_mates=None,scope_selectable=False),
            dict(component_id='c2',instance='sa-2',document_path='sa.sldasm',configuration='z2',active_configuration='z3',
                 configuration_matched=False,configuration_switched=False,solving_mode=1,native_rigid=False,
                 shared_document_instances=3,inventory_source='referenced_configuration_root',
                 internal_direct_components=1,internal_fixed_components=1,internal_mates=None,scope_selectable=False),
            dict(component_id='c3',instance='sa-3',document_path='sa.sldasm',configuration='z3',active_configuration='z3',
                 configuration_matched=True,configuration_switched=False,solving_mode=1,native_rigid=False,
                 shared_document_instances=3,inventory_source='active_document',
                 internal_direct_components=1,internal_fixed_components=1,internal_mates=10,scope_selectable=False),
        ]
        preflight=dict(blockers=['REFERENCED_CONFIGURATION_READ_ONLY sa-1','REFERENCED_CONFIGURATION_READ_ONLY sa-2'])
        cfg=constraint_inventory.configuration_inventory(cs,layers,preflight)
        self.assertEqual(cfg['nonactive_occurrences'],2)
        self.assertEqual(cfg['matched_active_occurrences'],1)
        self.assertEqual(cfg['matched_active_examples'][0]['internal_mates'],10)
        self.assertFalse(cfg['nonactive_mate_inventory_verified'])
        rev=constraint_inventory.flexible_review(dict(inventory_complete=True,layers=layers),cs)
        by_inst={b['instance']:b for b in rev['branches']}
        self.assertEqual(by_inst['sa-1']['mate_inventory_scope'],'non_active_configuration_unobserved')
        self.assertIn('non_active_configuration_read_only',by_inst['sa-1']['read_only_reasons'])
        self.assertIn('shared_document_read_only',by_inst['sa-1']['read_only_reasons'])
        self.assertIsNone(by_inst['sa-1']['internal_mates'])
        self.assertEqual(by_inst['sa-3']['mate_inventory_scope'],'active_document_observed')
        self.assertEqual(by_inst['sa-3']['internal_mates'],10)
        self.assertNotIn('non_active_configuration_read_only',by_inst['sa-3']['read_only_reasons'])

        # Datum-axis 4-bar clamp (MC02-like) surfaces route and trial_drive_scope + axis guidance
        clamp_cs=[
            dict(component_id='clamp',instance='sa/mc',configuration='Default',subassembly_solving=1,document_type=2),
            dict(component_id='p1',instance='sa/mc/base',parent_component_id='clamp',document_type=1,parent_document_fixed_component=True),
            dict(component_id='p2',instance='sa/mc/link1',parent_component_id='clamp',document_type=1,parent_document_fixed_component=False),
            dict(component_id='p5',instance='sa/mc/link2',parent_component_id='clamp',document_type=1,parent_document_fixed_component=False),
            dict(component_id='p6',instance='sa/mc/arm',parent_component_id='clamp',document_type=1,parent_document_fixed_component=False),
        ]
        pin_axis=[0.,0.,1.];pin_pt=[0.1,0.2,0.]
        defn=dict(status='document_observation',
                  angle_limits=[dict(kind='limit_angle',native_feature_id=85,components=['arm','base'],status='observed',
                                     suppressed=False,error=0,warning=False,assembly_root_indices=[],
                                     minimum_angle_rad=0.,maximum_angle_rad=2.7)],
                  distance_limits=[],unreadable_limit_count=0,
                  concentric=[
                      dict(native_feature_id=24,mate_kind='datum_axis_coincident',components=['base','link1'],locked=False,error=0,warning=False,occurrence_axes=[]),
                      dict(native_feature_id=44,mate_kind='datum_axis_coincident',components=['link1','arm'],locked=False,error=0,warning=False,occurrence_axes=[]),
                      dict(native_feature_id=49,mate_kind='datum_axis_coincident',components=['link2','arm'],locked=False,error=0,warning=False,
                           occurrence_axes=[dict(instance='sa/mc/link2',axis_global=pin_axis,reference_point_global_m=pin_pt),
                                            dict(instance='sa/mc/arm',axis_global=pin_axis,reference_point_global_m=pin_pt)]),
                      dict(native_feature_id=93,mate_kind='datum_axis_coincident',components=['base','link2'],locked=False,error=0,warning=False,occurrence_axes=[]),
                  ])
        clamp_inv=dict(inventory_complete=True,source_files_unchanged=True,layers=[
            dict(component_id='clamp',instance='sa/mc',configuration='Default',active_configuration='Default',
                 configuration_matched=True,solving_mode=1,native_rigid=False,shared_document_instances=1,
                 internal_mates=11,flexible_definition=defn)])
        frev=constraint_inventory.flexible_review(clamp_inv,clamp_cs)
        branch=frev['branches'][0]
        self.assertEqual(branch['trial_drive_scope'],'scoped_flexible_rotary_trial_candidate')
        self.assertEqual(branch['bound_angle_limits'][0]['topology'],'opposite_links_two_pivot_paths')
        self.assertEqual(branch['bound_angle_limits'][0]['moving_component_hint'],'sa/mc/arm')
        rows=[dict(component_name='sa/mc/arm',reference_name='sa/mc/link2',
                   drive=dict(axis_global=pin_axis,reference_point_global_m=pin_pt),reason='')]
        axis_guidance.annotate_flexible_axes(rows,clamp_inv)
        self.assertTrue(rows[0].get('recommended_from_native_mate_axis'))
        self.assertEqual(rows[0]['axis_evidence']['mate_kind'],'datum_axis_coincident')

    def test_scoped_flexible_branch_check_protects_ground_peers_and_child_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root_f=Path(tmp)/'root.SLDASM';root_f.write_bytes(b'root')
            clamp_f=Path(tmp)/'clamp.SLDASM';clamp_f.write_bytes(b'clamp')
            sib_f=Path(tmp)/'sib.SLDASM';sib_f.write_bytes(b'sib')
            comps=[
                dict(component_id='frame',instance='frame',fixed_component=True,subassembly_solving=0,path=str(sib_f)),
                dict(component_id='frame_p',instance='frame/plate',parent_component_id='frame',fixed_component=False,path=str(sib_f)),
                dict(component_id='sa',instance='sa',fixed_component=False,subassembly_solving=1,path=str(sib_f)),
                dict(component_id='mc1',instance='sa/mc-1',parent_component_id='sa',subassembly_solving=1,path=str(clamp_f)),
                dict(component_id='mc1_base',instance='sa/mc-1/base',parent_component_id='mc1',parent_document_fixed_component=True,path=str(clamp_f)),
                dict(component_id='mc1_arm',instance='sa/mc-1/arm',parent_component_id='mc1',parent_document_fixed_component=False,path=str(clamp_f)),
                dict(component_id='mc2',instance='sa/mc-2',subassembly_solving=1,path=str(clamp_f)),
                dict(component_id='mc2_arm',instance='sa/mc-2/arm',parent_component_id='mc2',parent_document_fixed_component=False,path=str(clamp_f)),
                dict(component_id='sib',instance='sa/sib-1',subassembly_solving=1,path=str(sib_f)),
                dict(component_id='sib_p',instance='sa/sib-1/rod',parent_component_id='sib',parent_document_fixed_component=False,path=str(sib_f)),
            ]
            snap=flexible_branch_snapshot(dict(axis_evidence=dict(occurrence='sa/mc-1')),comps,root_path=str(root_f))
            self.assertEqual(snap['peer_shared_occurrences'],['sa/mc-2'])
            self.assertEqual(snap['other_flexible_branches'],['sa/sib-1'])
            grid=[{c['component_id']:pose() for c in comps} for _ in range(3)]
            # Sibling flexible branch (coupled output) is allowed to move and is reported honestly; root file may change
            grid[1]['mc1_arm']=pose(.01)
            grid[1]['sib_p']=pose(.005)
            root_f.write_bytes(b'root-updated-by-study')
            proof=flexible_branch_check(snap,grid,comps)
            self.assertTrue(proof['child_files_unchanged'])
            self.assertFalse(proof['output_certified'])
            self.assertTrue(proof['other_flexible_branches'][0]['moved'])
            # Rigidly riding with a floating/rotating flexible parent (SW row-vector R_child = R_local * R_parent)
            import math
            c_th,s_th=math.cos(0.05),math.sin(0.05)
            ry=[c_th,0.0,s_th, 0.0,1.0,0.0, -s_th,0.0,c_th]
            r_loc=[0.0,-1.0,0.0, 1.0,0.0,0.0, 0.0,0.0,1.0]
            def rmul(a,b):return [a[i*3]*b[j]+a[i*3+1]*b[3+j]+a[i*3+2]*b[6+j] for i in range(3) for j in range(3)]
            rot_grid=[dict(f) for f in grid]
            rot_grid[0]['mc1_base']=r_loc+[0.0,0.0,0.0]
            rot_grid[1]['sa']=ry+[.00035,0.0,0.0]
            rot_grid[1]['mc1']=ry+[.00035,0.0,0.0]
            rot_grid[1]['mc1_base']=rmul(r_loc,ry)+[.00035,0.0,0.0]
            rot_grid[2]['mc1_base']=r_loc+[0.0,0.0,0.0]
            proof_riding=flexible_branch_check(snap,rot_grid,comps)
            self.assertLessEqual(proof_riding['local_base_relative_max_translation_mm'],1e-6)
            self.assertLessEqual(proof_riding['local_base_relative_max_rotation_deg'],1e-6)
            self.assertTrue(proof_riding['ancestor_flexible_branches'][0]['moved'])
            # Drift on root fixed frame, local base relative to its parent, or shared peer must fail
            for bad_id in ('frame_p','mc1_base','mc2_arm'):
                bad_grid=[dict(f) for f in grid];bad_grid[1][bad_id]=pose(.00005)
                with self.assertRaises(core.StopBatch):flexible_branch_check(snap,bad_grid,comps)
            # Child/shared file modification must fail
            clamp_f.write_bytes(b'tampered')
            with self.assertRaises(core.StopBatch):flexible_branch_check(snap,grid,comps)

    def test_motion_worker_uses_named_import_unless_materializing(self):
        from unittest import mock
        from sw_mcp.conversation import mate_worker
        for materialize,expected_tool in ((False,'_import_gear_assembly'),(True,'import_assembly')):
            with tempfile.TemporaryDirectory() as td:
                root=Path(td);sample=root/'sample.SLDASM';sample.write_bytes(b'asm')
                session=mate_worker.Session(root,root/'session',root/'runtime')
                session.task_kind='motion'
                calls=[]
                session.call=lambda tool,**kw:(calls.append((tool,kw)) or {'model_id':'m1','checkpoint':{'checkpoint_id':'c1'},'preflight':{}})
                session.rescan=lambda hint='':{'recommendations':[]}
                fake_proc=mock.Mock(pid=1234)
                with mock.patch.object(mate_worker.startup_gate,'require_idle'), \
                     mock.patch.object(mate_worker.core,'runtime_path_budget'), \
                     mock.patch.object(mate_worker,'stage'), \
                     mock.patch.object(mate_worker.sw_install,'resolve',return_value={'resolved_directory':str(root)}), \
                     mock.patch.object(mate_worker,'compile_runtime'), \
                     mock.patch.object(mate_worker.core,'launch',return_value=fake_proc), \
                     mock.patch('sw_mcp.bridge.Bridge',return_value=mock.Mock()):
                    session.discover(sample,materialize=materialize)
                self.assertEqual(calls[0][0],expected_tool)
                self.assertEqual('import_id' in calls[0][1],not materialize)

    def test_flexible_linear_root_angle_and_continuous_rotary_primitives(self):
        from sw_mcp.conversation import constraint_inventory, axis_guidance, task_engine
        # 1. Distance-limited coaxial cylinder (e.g. pneumatic cylinder inside root-fixed flexible parent)
        comps = [
            dict(component_id='sa1', instance='sa1-1', fixed_component=True, subassembly_solving=1, configuration='Default', document_type=2),
            dict(component_id='base', instance='sa1-1/base-1', parent_component_id='sa1', fixed_component=True, parent_document_fixed_component=True, document_type=1),
            dict(component_id='cyl', instance='sa1-1/cyl-1', parent_component_id='sa1', fixed_component=True, subassembly_solving=1, configuration='Default', document_type=2),
            dict(component_id='body', instance='sa1-1/cyl-1/body-1', parent_component_id='cyl', fixed_component=True, parent_document_fixed_component=True, document_type=1),
            dict(component_id='rod', instance='sa1-1/cyl-1/rod-1', parent_component_id='cyl', fixed_component=True, parent_document_fixed_component=False, document_type=1),
            dict(component_id='cam_sa', instance='sa1-1/cam-1', parent_component_id='sa1', fixed_component=True, subassembly_solving=1, configuration='Default', document_type=2),
            dict(component_id='pin', instance='sa1-1/cam-1/pin-1', parent_component_id='cam_sa', fixed_component=True, parent_document_fixed_component=True, document_type=1),
            dict(component_id='cam', instance='sa1-1/cam-1/cam-1', parent_component_id='cam_sa', fixed_component=True, parent_document_fixed_component=False, document_type=1),
            dict(component_id='arm', instance='sa1-1/cam-1/arm-1', parent_component_id='cam_sa', fixed_component=True, parent_document_fixed_component=False, document_type=1),
            dict(component_id='mot', instance='sa1-1/mot-1', parent_component_id='sa1', fixed_component=True, subassembly_solving=1, configuration='Default', document_type=2),
            dict(component_id='stator', instance='sa1-1/mot-1/stator-1', parent_component_id='mot', fixed_component=True, parent_document_fixed_component=True, document_type=1),
            dict(component_id='rotor', instance='sa1-1/mot-1/rotor-1', parent_component_id='mot', fixed_component=True, parent_document_fixed_component=False, document_type=1),
        ]
        # Verify fixed-ancestor flexible floating child selection
        found_rod = task_engine.matching_components(comps, 'sa1-1/cyl-1/rod-1', False)
        self.assertEqual([c['component_id'] for c in found_rod], ['rod'])
        self.assertEqual(task_engine.matching_components(comps, 'sa1-1/cyl-1/body-1', False), [])
        inv = dict(inventory_complete=True, source_files_unchanged=True, layers=[
            dict(instance='sa1-1/cyl-1', component_id='cyl', configuration='Default', active_configuration='Default',
                 solving_mode=1, native_rigid=False, configuration_matched=True, shared_document_instances=1, internal_mates=4,
                 flexible_definition=dict(status='document_observation', angle_limits=[],
                     distance_limits=[dict(kind='limit_distance', native_feature_id=51, status='observed', suppressed=False, error=0, warning=False,
                                           assembly_root_indices=[], components=['rod-1', 'body-1'], minimum_distance_m=0.0, distance_m=0.0, maximum_distance_m=0.05)],
                     concentric=[dict(native_feature_id=22, mate_kind='concentric', locked=False, error=0, warning=False, components=['body-1', 'rod-1'],
                                      occurrence_axes=[dict(instance='sa1-1/cyl-1/body-1', axis_global=[0,0,1], reference_point_global_m=[0,0,0]),
                                                       dict(instance='sa1-1/cyl-1/rod-1', axis_global=[0,0,1], reference_point_global_m=[0,0,0.02])])])),
            dict(instance='sa1-1/cam-1', component_id='cam_sa', configuration='Default', active_configuration='Default',
                 solving_mode=1, native_rigid=False, configuration_matched=True, shared_document_instances=1, internal_mates=6,
                 flexible_definition=dict(status='document_observation', distance_limits=[],
                     angle_limits=[dict(kind='limit_angle', native_feature_id=150, status='observed', suppressed=False, error=0, warning=False,
                                        assembly_root_indices=[1], components=['arm-1', 'cam'], minimum_angle_rad=2.7, current_angle_rad=2.7, maximum_angle_rad=4.1)],
                     concentric=[dict(native_feature_id=27, mate_kind='concentric', locked=False, error=0, warning=False, components=['arm-1', 'cam-1'], occurrence_axes=[]),
                                 dict(native_feature_id=99, mate_kind='concentric', locked=False, error=0, warning=False, components=['cam-1', 'pin-1'],
                                      occurrence_axes=[dict(instance='sa1-1/cam-1/cam-1', axis_global=[0,1,0], reference_point_global_m=[0,0,0]),
                                                       dict(instance='sa1-1/cam-1/pin-1', axis_global=[0,1,0], reference_point_global_m=[0,0.01,0])])])),
            dict(instance='sa1-1/mot-1', component_id='mot', configuration='Default', active_configuration='Default',
                 solving_mode=1, native_rigid=False, configuration_matched=True, shared_document_instances=1, internal_mates=4,
                 flexible_definition=dict(status='document_observation', angle_limits=[], distance_limits=[],
                     concentric=[dict(native_feature_id=21, mate_kind='concentric', locked=False, error=0, warning=False, components=['stator-1', 'rotor-1'],
                                      occurrence_axes=[dict(instance='sa1-1/mot-1/stator-1', axis_global=[1,0,0], reference_point_global_m=[0,0,0]),
                                                       dict(instance='sa1-1/mot-1/rotor-1', axis_global=[1,0,0], reference_point_global_m=[0.01,0,0])])])),
        ])
        rev = constraint_inventory.flexible_review(inv, comps)
        by_inst = {b['instance']: b for b in rev['branches']}
        self.assertEqual(by_inst['sa1-1/cyl-1']['trial_drive_scope'], 'scoped_flexible_linear_trial_candidate')
        self.assertEqual(by_inst['sa1-1/cyl-1']['bound_distance_limits'][0]['moving_component_hint'], 'sa1-1/cyl-1/rod-1')
        self.assertEqual(by_inst['sa1-1/cam-1']['trial_drive_scope'], 'scoped_flexible_rotary_trial_candidate')
        self.assertEqual(by_inst['sa1-1/cam-1']['root_plane_angle_limits'][0]['moving_component_hint'], 'sa1-1/cam-1/cam-1')
        self.assertEqual(by_inst['sa1-1/mot-1']['trial_drive_scope'], 'scoped_flexible_rotary_trial_candidate')
        self.assertEqual(by_inst['sa1-1/mot-1']['continuous_rotary_pivots'][0]['moving_component_hint'], 'sa1-1/mot-1/rotor-1')
        # Linear axis guidance matches parallel plane normal only
        lin_rows = [
            dict(component_name='sa1-1/cyl-1/rod-1', reference_name='sa1-1/cyl-1/body-1', axis_global=[0,0,1], reason=''),
            dict(component_name='sa1-1/cyl-1/rod-1', reference_name='sa1-1/cyl-1/body-1', axis_global=[1,0,0], reason=''),
        ]
        axis_guidance.annotate_flexible_axes(lin_rows, inv, motion='linear')
        self.assertTrue(lin_rows[0].get('recommended_from_native_mate_axis'))
        self.assertEqual(lin_rows[0]['axis_evidence']['scope'], 'distance_limited_coaxial_slider_in_selected_flexible_occurrence')
        self.assertFalse(lin_rows[1].get('recommended_from_native_mate_axis'))

    def test_planar_prismatic_rail_and_rigid_child_local_bases(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / 'part.sldprt'
            p.write_bytes(b'x')
            comps = [
                dict(component_id='rail_sa', instance='rail-1', parent_component_id=None, document_type=2,
                     subassembly_solving=1, fixed_component=False, configuration='Default', path=str(p)),
                dict(component_id='r_base', instance='rail-1/base-1', parent_component_id='rail_sa', document_type=1,
                     fixed_component=False, parent_document_fixed_component=True, path=str(p)),
                dict(component_id='r_block', instance='rail-1/block-1', parent_component_id='rail_sa', document_type=1,
                     fixed_component=False, parent_document_fixed_component=False, path=str(p)),
                dict(component_id='sub_rigid', instance='rail-1/bolt-1', parent_component_id='rail_sa', document_type=2,
                     subassembly_solving=0, fixed_component=False, parent_document_fixed_component=False, path=str(p)),
                dict(component_id='sub_part', instance='rail-1/bolt-1/head-1', parent_component_id='sub_rigid', document_type=1,
                     fixed_component=False, parent_document_fixed_component=True, path=str(p)),
            ]
            inv = dict(inventory_complete=True, source_files_unchanged=True, layers=[
                dict(instance='rail-1', component_id='rail_sa', configuration='Default', active_configuration='Default',
                     solving_mode=1, native_rigid=False, configuration_matched=True, shared_document_instances=1, internal_mates=3,
                     flexible_definition=dict(status='document_observation', angle_limits=[], concentric=[],
                         distance_limits=[dict(kind='limit_distance', native_feature_id=25, status='observed', suppressed=False, error=0, warning=False,
                                               assembly_root_indices=[], components=['block-1', 'base-1'],
                                               minimum_distance_m=0.012, distance_m=0.025, maximum_distance_m=0.042,
                                               planar_prismatic_guide=True, axis_global=[0, 1, 0])]))
            ])
            rev = constraint_inventory.flexible_review(inv, comps)
            br = rev['branches'][0]
            self.assertEqual(br['trial_drive_scope'], 'scoped_flexible_linear_trial_candidate')
            self.assertEqual(br['bound_distance_limits'][0]['guide_kind'], 'planar_prismatic')
            self.assertEqual(br['bound_distance_limits'][0]['moving_component_hint'], 'rail-1/block-1')
            self.assertEqual(br['bound_distance_limits'][0]['reference_component_hint'], 'rail-1/base-1')
            lin_rows = [
                dict(component_name='rail-1/block-1', reference_name='rail-1/base-1', axis_global=[0, 1, 0], reason=''),
                dict(component_name='rail-1/block-1', reference_name='rail-1/base-1', axis_global=[1, 0, 0], reason=''),
            ]
            axis_guidance.annotate_flexible_axes(lin_rows, inv, motion='linear')
            self.assertTrue(lin_rows[0].get('recommended_from_native_mate_axis'))
            self.assertEqual(lin_rows[0]['axis_evidence']['scope'], 'distance_limited_planar_prismatic_slider_in_selected_flexible_occurrence')
            self.assertFalse(lin_rows[1].get('recommended_from_native_mate_axis'))
            # Direct child only in local_bases; fixed part inside floating rigid child subassembly must NOT be added
            from sw_mcp.conversation import motion_tasks
            snap = motion_tasks.flexible_branch_snapshot(lin_rows[0], comps)
            self.assertEqual(snap['local_bases'], {'r_base': 'rail-1/base-1'})

    def test_bearing_mounted_coaxial_rotary_shaft_hub(self):
        comps = [
            dict(component_id='sa', instance='sa-1', parent_component_id=None, document_type=2,
                 subassembly_solving=1, fixed_component=True, configuration='Default'),
            dict(component_id='holder', instance='sa-1/holder-1', parent_component_id='sa', document_type=1,
                 fixed_component=True, parent_document_fixed_component=True),
            dict(component_id='bearing', instance='sa-1/bearing-1', parent_component_id='sa', document_type=1,
                 fixed_component=True, parent_document_fixed_component=False),
            dict(component_id='shaft', instance='sa-1/shaft-1', parent_component_id='sa', document_type=1,
                 fixed_component=True, parent_document_fixed_component=False),
            dict(component_id='pulley', instance='sa-1/pulley-1', parent_component_id='sa', document_type=1,
                 fixed_component=True, parent_document_fixed_component=False),
            dict(component_id='plate', instance='sa-1/plate-1', parent_component_id='sa', document_type=1,
                 fixed_component=True, parent_document_fixed_component=False),
        ]
        def conc(fid, a, b, x0=0.0):
            return dict(native_feature_id=fid, mate_kind='concentric', locked=False, error=0, warning=False,
                        components=[a, b], occurrence_axes=[
                            dict(instance=f'sa-1/{a}', axis_global=[1, 0, 0], reference_point_global_m=[x0, 0.09, 0.0]),
                            dict(instance=f'sa-1/{b}', axis_global=[-1, 0, 0], reference_point_global_m=[x0 + 0.01, 0.09, 0.0]),
                        ])
        inv = dict(inventory_complete=True, source_files_unchanged=True, layers=[
            dict(instance='sa-1', component_id='sa', configuration='Default', active_configuration='Default',
                 solving_mode=1, native_rigid=False, configuration_matched=True, shared_document_instances=1, internal_mates=8,
                 flexible_definition=dict(status='document_observation', angle_limits=[], distance_limits=[],
                     concentric=[
                         conc(1, 'holder-1', 'bearing-1', 0.02),
                         conc(2, 'bearing-1', 'shaft-1', 0.04),
                         conc(3, 'shaft-1', 'pulley-1', -0.01),
                         conc(4, 'shaft-1', 'plate-1', -0.02),
                     ]))
        ])
        rev = constraint_inventory.flexible_review(inv, comps)
        br = rev['branches'][0]
        self.assertEqual(br['trial_drive_scope'], 'scoped_flexible_rotary_trial_candidate')
        piv = br['continuous_rotary_pivots'][0]
        self.assertEqual(piv['mate_kind'], 'coaxial_bearing_chain')
        self.assertEqual(piv['moving_component_hint'], 'sa-1/shaft-1')
        self.assertEqual(piv['reference_component_hint'], 'sa-1/holder-1')
        self.assertEqual(piv['coaxial_hop_via'], ['sa-1/bearing-1'])
        rows = [
            dict(component_name='sa-1/shaft-1', reference_name='sa-1/holder-1', reason='',
                 drive=dict(axis_global=[1, 0, 0], reference_point_global_m=[0.0, 0.09, 0.0])),
            dict(component_name='sa-1/shaft-1', reference_name='sa-1/holder-1', reason='',
                 drive=dict(axis_global=[0, 1, 0], reference_point_global_m=[0.0, 0.09, 0.0])),
        ]
        axis_guidance.annotate_flexible_axes(rows, inv, motion='rotary')
        self.assertTrue(rows[0].get('recommended_from_native_mate_axis'))
        self.assertEqual(rows[0]['axis_evidence']['scope'], 'coaxial_bearing_chain_in_selected_flexible_occurrence')
        self.assertEqual(rows[0]['axis_evidence']['via_component'], 'sa-1/bearing-1')
        self.assertFalse(rows[1].get('recommended_from_native_mate_axis'))

    def test_parallel_coupled_shared_peers_vs_independent_shared_peers(self):
        import tempfile
        from sw_mcp.conversation import motion_tasks
        with tempfile.TemporaryDirectory() as tmp:
            p_sa = Path(tmp) / 'ssa01.sldasm'
            p_part = Path(tmp) / 'part.sldprt'
            p_sa.write_bytes(b'ssa')
            p_part.write_bytes(b'prt')
            comps = [
                dict(component_id='frame', instance='frame-1', parent_component_id=None, document_type=1,
                     fixed_component=True, path=str(p_part)),
                dict(component_id='sa_flex', instance='SA03-2', parent_component_id=None, document_type=2,
                     subassembly_solving=1, fixed_component=True, path=str(p_part)),
                dict(component_id='ssa1', instance='SA03-2/SSA01-1', parent_component_id='sa_flex', document_type=2,
                     subassembly_solving=1, fixed_component=False, parent_document_fixed_component=True, path=str(p_sa)),
                dict(component_id='ssa1_base', instance='SA03-2/SSA01-1/base-1', parent_component_id='ssa1', document_type=1,
                     fixed_component=False, parent_document_fixed_component=True, path=str(p_part)),
                dict(component_id='ssa1_rod', instance='SA03-2/SSA01-1/rod-1', parent_component_id='ssa1', document_type=1,
                     fixed_component=False, parent_document_fixed_component=False, path=str(p_part)),
                dict(component_id='ssa2', instance='SA03-2/SSA01-2', parent_component_id='sa_flex', document_type=2,
                     subassembly_solving=1, fixed_component=False, parent_document_fixed_component=False, path=str(p_sa)),
                dict(component_id='ssa2_rod', instance='SA03-2/SSA01-2/rod-1', parent_component_id='ssa2', document_type=1,
                     fixed_component=False, parent_document_fixed_component=False, path=str(p_part)),
                dict(component_id='other_sa', instance='SA09-1', parent_component_id=None, document_type=2,
                     subassembly_solving=1, fixed_component=True, path=str(p_part)),
                dict(component_id='ssa_indep', instance='SA09-1/SSA01-1', parent_component_id='other_sa', document_type=2,
                     subassembly_solving=1, fixed_component=False, parent_document_fixed_component=False, path=str(p_sa)),
                dict(component_id='ssa_indep_rod', instance='SA09-1/SSA01-1/rod-1', parent_component_id='ssa_indep', document_type=1,
                     fixed_component=False, parent_document_fixed_component=False, path=str(p_part)),
            ]
            row = dict(axis_evidence=dict(occurrence='SA03-2/SSA01-1'))
            snap = motion_tasks.flexible_branch_snapshot(row, comps)
            self.assertEqual(snap['coupled_shared_peers'], ['SA03-2/SSA01-2'])
            self.assertEqual(snap['peer_shared_occurrences'], ['SA09-1/SSA01-1'])
            self.assertIn('ssa_indep_rod', snap['protected'])
            self.assertNotIn('ssa2_rod', snap['protected'])
            eye = [1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0]
            moved = [1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0.0025, 0]
            f0 = {c['component_id']: list(eye) for c in comps}
            f1 = {c['component_id']: (list(moved) if c['component_id'] in {'ssa1_rod', 'ssa2_rod'} else list(eye)) for c in comps}
            proof = motion_tasks.flexible_branch_check(snap, [f0, f1], comps)
            self.assertTrue(proof['child_files_unchanged'])
            self.assertEqual(len(proof['coupled_shared_peer_branches']), 1)
            self.assertTrue(proof['coupled_shared_peer_branches'][0]['moved'])
            self.assertAlmostEqual(proof['coupled_shared_peer_branches'][0]['max_translation_mm'], 2.5, places=4)
            # Independent branch twin drifting must still fail
            f1_bad = {**f1, 'ssa_indep_rod': list(moved)}
            with self.assertRaises(motion_tasks.core.StopBatch) as ctx:
                motion_tasks.flexible_branch_check(snap, [f0, f1_bad], comps)
            self.assertEqual(ctx.exception.code, 'CONNECTION_EVIDENCE_FAILED')

    def test_unbounded_coaxial_gas_spring_slider(self):
        comps = [
            dict(component_id='gs', instance='SA02-1/GFU-1', parent_component_id=None, document_type=2,
                 subassembly_solving=1, fixed_component=False, configuration='Default'),
            dict(component_id='body', instance='SA02-1/GFU-1/body-1', parent_component_id='gs', document_type=1,
                 fixed_component=False, parent_document_fixed_component=False),
            dict(component_id='rod', instance='SA02-1/GFU-1/rod-1', parent_component_id='gs', document_type=1,
                 fixed_component=False, parent_document_fixed_component=False),
        ]
        def make_inv(anti_rot):
            return dict(inventory_complete=True, source_files_unchanged=True, layers=[
                dict(instance='SA02-1/GFU-1', component_id='gs', configuration='Default', active_configuration='Default',
                     solving_mode=1, native_rigid=False, configuration_matched=True, shared_document_instances=1, internal_mates=4,
                     flexible_definition=dict(status='document_observation', angle_limits=[], distance_limits=[],
                         concentric=[dict(native_feature_id=19, mate_kind='concentric', locked=False, error=0, warning=False,
                                          anti_rotation_planar_guide=anti_rot, components=['body-1', 'rod-1'],
                                          occurrence_axes=[
                                              dict(instance='SA02-1/GFU-1/body-1', axis_global=[0, 0, 1], reference_point_global_m=[0.1, 0.2, 0.0]),
                                              dict(instance='SA02-1/GFU-1/rod-1', axis_global=[0, 0, -1], reference_point_global_m=[0.1, 0.2, 0.05]),
                                          ])]))
            ])
        rev_ok = constraint_inventory.flexible_review(make_inv(True), comps)
        br = rev_ok['branches'][0]
        self.assertEqual(br['trial_drive_scope'], 'scoped_flexible_linear_trial_candidate')
        self.assertEqual(br['unbounded_coaxial_sliders'][0]['max_trial_travel_mm'], 3.0)
        lin_rows = [
            dict(component_name='SA02-1/GFU-1/body-1', reference_name='SA02-1/GFU-1/rod-1', axis_global=[0, 0, 1], reason=''),
            dict(component_name='SA02-1/GFU-1/body-1', reference_name='SA02-1/GFU-1/rod-1', axis_global=[1, 0, 0], reason=''),
        ]
        axis_guidance.annotate_flexible_axes(lin_rows, make_inv(True), motion='linear')
        self.assertTrue(lin_rows[0].get('recommended_from_native_mate_axis'))
        self.assertEqual(lin_rows[0]['axis_evidence']['scope'], 'unbounded_coaxial_anti_rotation_slider_in_selected_flexible_occurrence')
        self.assertFalse(lin_rows[1].get('recommended_from_native_mate_axis'))
        # Pure 2-part cylinder without internal anti-rotation plane (unbounded_coaxial_slider=True) also supported
        inv_cyl = make_inv(False)
        inv_cyl['layers'][0]['flexible_definition']['concentric'][0]['unbounded_coaxial_slider'] = True
        rev_cyl = constraint_inventory.flexible_review(inv_cyl, comps)
        self.assertEqual(rev_cyl['branches'][0]['trial_drive_scope'], 'scoped_flexible_linear_trial_candidate')
        self.assertEqual(rev_cyl['branches'][0]['unbounded_coaxial_sliders'][0]['guide_kind'], 'unbounded_coaxial_cylinder_slider')
        # Without anti_rotation_planar_guide or unbounded_coaxial_slider must stay read_only_review_required
        rev_no = constraint_inventory.flexible_review(make_inv(False), comps)
        self.assertEqual(rev_no['branches'][0]['trial_drive_scope'], 'read_only_review_required')
        self.assertNotIn('unbounded_coaxial_sliders', rev_no['branches'][0])

    def test_declared_output_linkage_and_task_views_interference(self):
        from sw_mcp.conversation import motion_tasks, task_views
        comps = [
            dict(component_id='drv', instance='SA03-2/SSA01-1/rod-1', fixed_component=False),
            dict(component_id='plate', instance='SA03-2/Plate-1', fixed_component=False),
            dict(component_id='base', instance='frame-1', fixed_component=True),
        ]
        resolved = motion_tasks.resolve_declared_outputs(comps, ['SA03-2/Plate-1'], 'drv')
        self.assertEqual(resolved, [dict(hint='SA03-2/Plate-1', component_id='plate', instance='SA03-2/Plate-1')])
        with self.assertRaises(motion_tasks.core.StopBatch):
            motion_tasks.resolve_declared_outputs(comps, ['SA03-2/SSA01-1/rod-1'], 'drv')
        eye = [1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0]
        moved = [1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0.0025, 0]
        cert_pass = motion_tasks.verify_declared_outputs(resolved, [{'plate': eye}, {'plate': moved}])
        self.assertTrue(cert_pass['output_certified'])
        self.assertFalse(cert_pass['whole_travel_certified'])
        self.assertFalse(cert_pass['global_DOF_certified'])
        self.assertAlmostEqual(cert_pass['outputs'][0]['max_translation_mm'], 2.5, places=4)
        cert_fail = motion_tasks.verify_declared_outputs(resolved, [{'plate': eye}, {'plate': eye}])
        self.assertFalse(cert_fail['output_certified'])
        verdict = task_views.conclusions(dict(verification=dict(
            declared_scope_passed=True, direction_verified_about_selected_native_axis=True,
            output_certification=cert_pass,
            trajectory_interference=dict(status='clean', clash_detected=False))))
        self.assertEqual(verdict['mechanism_output_validation'], 'pass')
        self.assertEqual(verdict['mechanism_output_basis'], 'declared_outputs_sampled_trial')
        self.assertEqual(verdict['trajectory_interference_validation'], 'pass')
        verdict_clash = task_views.conclusions(dict(verification=dict(
            declared_scope_passed=True,
            output_certification=cert_fail,
            trajectory_interference=dict(status='clash_detected', clash_detected=True,
                first_clash=dict(first_clash_frame=5, safe_travel_before_first_clash=0.4, travel_unit='mm')),
            keyframe_screenshots=dict(captured_count=3, images=[]))))
        self.assertEqual(verdict_clash['mechanism_output_validation'], 'fail')
        self.assertEqual(verdict_clash['trajectory_interference_validation'], 'clash_detected')
        self.assertEqual(verdict_clash['first_clash_frame'], 5)
        self.assertEqual(verdict_clash['safe_travel_before_first_clash'], 0.4)
        self.assertEqual(verdict_clash['safe_travel_unit'], 'mm')
        self.assertEqual(verdict_clash['keyframe_screenshot_count'], 3)

    def test_bmp_to_png_and_keyframe_screenshot_packaging(self):
        import struct, tempfile, zlib
        from sw_mcp.conversation import motion_tasks
        with tempfile.TemporaryDirectory() as tmp:
            bmp = Path(tmp) / 'frame-0000-initial.bmp'
            w, h = 4, 3
            row_stride = ((w * 3 + 3) // 4) * 4
            pixel_bytes = bytearray()
            for y in range(h):
                row = bytearray(row_stride)
                for x in range(w):
                    # BGR pixel: B=10, G=20, R=30+x
                    row[x * 3:x * 3 + 3] = bytes([10, 20, 30 + x])
                pixel_bytes.extend(row)
            file_size = 54 + len(pixel_bytes)
            header = struct.pack('<2sIHHI', b'BM', file_size, 0, 0, 54)
            dib = struct.pack('<IIIHHIIIIII', 40, w, h, 1, 24, 0, len(pixel_bytes), 2835, 2835, 0, 0)
            bmp.write_bytes(header + dib + pixel_bytes)
            raw_shots = dict(status='captured', zero_extra_solve=True, count=1, captured_count=1,
                             images=[dict(frame=0, role='initial', status='captured', bmp_path=str(bmp))])
            packaged = motion_tasks.package_keyframe_screenshots(raw_shots, Path(tmp) / 'out_png')
            self.assertEqual(packaged['png_count'], 1)
            png_path = Path(packaged['images'][0]['png_path'])
            self.assertTrue(png_path.is_file())
            png_bytes = png_path.read_bytes()
            self.assertEqual(png_bytes[:8], b'\x89PNG\r\n\x1a\n')
            # Verify IHDR dimensions and decompressed RGB scanlines
            ihdr_w, ihdr_h = struct.unpack_from('>II', png_bytes, 16)
            self.assertEqual((ihdr_w, ihdr_h), (4, 3))
            idat_len = struct.unpack_from('>I', png_bytes, 33)[0]
            idat_data = zlib.decompress(png_bytes[41:41 + idat_len])
            self.assertEqual(idat_data[:4], bytes([0, 30, 20, 10]))

    def test_datum_grounded_two_part_rotary_swivel(self):
        comps = [
            dict(component_id='gfu', instance='SA02-1/GFU-1', parent_component_id=None, document_type=2,
                 subassembly_solving=1, fixed_component=False, configuration='Default'),
            dict(component_id='p1', instance='SA02-1/GFU-1/p1-1', parent_component_id='gfu', document_type=1,
                 fixed_component=False, parent_document_fixed_component=False),
            dict(component_id='p2', instance='SA02-1/GFU-1/p2-1', parent_component_id='gfu', document_type=1,
                 fixed_component=False, parent_document_fixed_component=False),
        ]
        def make_inv(axial_locked, ref_name):
            return dict(inventory_complete=True, source_files_unchanged=True, layers=[
                dict(instance='SA02-1/GFU-1', component_id='gfu', configuration='Default', active_configuration='Default',
                     solving_mode=1, native_rigid=False, configuration_matched=True, shared_document_instances=1, internal_mates=4,
                     flexible_definition=dict(status='document_observation', angle_limits=[], distance_limits=[],
                         concentric=[dict(native_feature_id=19, mate_kind='concentric', locked=False, error=0, warning=False,
                                          axial_locked=axial_locked, datum_grounded_reference=ref_name, datum_grounded_root_mates=2,
                                          components=['p1-1', 'p2-1'],
                                          occurrence_axes=[
                                              dict(instance='SA02-1/GFU-1/p1-1', axis_global=[0, 0, -1], reference_point_global_m=[0.04, 0.36, -0.2]),
                                              dict(instance='SA02-1/GFU-1/p2-1', axis_global=[0, 0, 1], reference_point_global_m=[0.04, 0.36, -0.2]),
                                          ])]))
            ])
        rev_ok = constraint_inventory.flexible_review(make_inv(True, 'p1-1'), comps)
        br = rev_ok['branches'][0]
        self.assertEqual(br['trial_drive_scope'], 'scoped_flexible_rotary_trial_candidate')
        piv = br['continuous_rotary_pivots'][0]
        self.assertEqual(piv['mate_kind'], 'datum_grounded_rotary_swivel')
        self.assertEqual(piv['moving_component_hint'], 'SA02-1/GFU-1/p2-1')
        self.assertEqual(piv['reference_component_hint'], 'SA02-1/GFU-1/p1-1')
        self.assertEqual(piv['datum_grounded_root_mates'], 2)
        # Without axial_locked must NOT surface as datum_grounded_rotary_swivel
        rev_no_lock = constraint_inventory.flexible_review(make_inv(False, 'p1-1'), comps)
        self.assertEqual(rev_no_lock['branches'][0]['trial_drive_scope'], 'read_only_review_required')
        self.assertNotIn('continuous_rotary_pivots', rev_no_lock['branches'][0])
        # Without datum_grounded_reference must NOT surface
        rev_no_ref = constraint_inventory.flexible_review(make_inv(True, None), comps)
        self.assertEqual(rev_no_ref['branches'][0]['trial_drive_scope'], 'read_only_review_required')

    def test_unbounded_planar_prismatic_slider_rigid_ancestor_guard_and_candidate_priority(self):
        # 12 flexible branches (exceeding 8-branch display slice), with:
        # - branch #10: flexible parent SA03 -> flexible 2-part prismatic guide RS306 (MUST surface first!)
        # - branch #11: RIGID parent SA04 -> flexible child SSECB16 (MUST stay blocked by rigid_ancestor!)
        comps = [
            dict(component_id='sa03', instance='SA03-1', parent_component_id=None, document_type=2,
                 subassembly_solving=1, fixed_component=False, configuration='Default'),
            dict(component_id='rs306', instance='SA03-1/RS306-1', parent_component_id='sa03', document_type=2,
                 subassembly_solving=1, fixed_component=False, configuration='Default'),
            dict(component_id='rs_b', instance='SA03-1/RS306-1/rail-1', parent_component_id='rs306', document_type=1,
                 fixed_component=False, parent_document_fixed_component=True),
            dict(component_id='rs_m', instance='SA03-1/RS306-1/block-1', parent_component_id='rs306', document_type=1,
                 fixed_component=False, parent_document_fixed_component=False),
            dict(component_id='sa04', instance='SA04-1', parent_component_id=None, document_type=2,
                 subassembly_solving=0, fixed_component=False, configuration='Default'),
            dict(component_id='ssecb', instance='SA04-1/SSECB-1', parent_component_id='sa04', document_type=2,
                 subassembly_solving=1, fixed_component=False, configuration='Default'),
            dict(component_id='ss_b', instance='SA04-1/SSECB-1/rail-1', parent_component_id='ssecb', document_type=1,
                 fixed_component=False, parent_document_fixed_component=True),
            dict(component_id='ss_m', instance='SA04-1/SSECB-1/block-1', parent_component_id='ssecb', document_type=1,
                 fixed_component=False, parent_document_fixed_component=False),
        ]
        layers = []
        for idx in range(9):
            cid = f'pad{idx}'
            comps.append(dict(component_id=cid, instance=f'PAD-{idx}', parent_component_id=None, document_type=2,
                              subassembly_solving=1, fixed_component=False, configuration='Default'))
            layers.append(dict(instance=f'PAD-{idx}', component_id=cid, configuration='Default', active_configuration='Default',
                               solving_mode=1, native_rigid=False, configuration_matched=True, shared_document_instances=1,
                               internal_mates=5, flexible_definition=dict(status='document_observation', angle_limits=[], distance_limits=[], concentric=[])))
        layers.extend([
            dict(instance='SA03-1', component_id='sa03', configuration='Default', active_configuration='Default',
                 solving_mode=1, native_rigid=False, configuration_matched=True, shared_document_instances=1, internal_mates=12),
            dict(instance='SA03-1/RS306-1', component_id='rs306', configuration='Default', active_configuration='Default',
                 solving_mode=1, native_rigid=False, configuration_matched=True, shared_document_instances=1, internal_mates=3,
                 flexible_definition=dict(status='document_observation', angle_limits=[], distance_limits=[], concentric=[],
                     unbounded_prismatic_sliders=[dict(components=['rail-1', 'block-1'], axis_global=[0.0, 0.0, 1.0],
                                                       planar_mate_count=3, axial_locked=False)])),
            dict(instance='SA04-1/SSECB-1', component_id='ssecb', configuration='Default', active_configuration='Default',
                 solving_mode=1, native_rigid=False, configuration_matched=True, shared_document_instances=1, internal_mates=2,
                 flexible_definition=dict(status='document_observation', angle_limits=[], distance_limits=[], concentric=[],
                     unbounded_prismatic_sliders=[dict(components=['rail-1', 'block-1'], axis_global=[1.0, 0.0, 0.0],
                                                       planar_mate_count=2, axial_locked=False)])),
        ])
        inv = dict(inventory_complete=True, source_files_unchanged=True, layers=layers)
        rev = constraint_inventory.flexible_review(inv, comps)
        self.assertEqual(rev['count'], 12)
        self.assertTrue(rev['truncated'])
        self.assertEqual(len(rev['branches']), 8)
        # Candidate branch at index 10 must be prioritized to index 0!
        top = rev['branches'][0]
        self.assertEqual(top['instance'], 'SA03-1/RS306-1')
        self.assertTrue(top['all_ancestors_flexible'])
        self.assertEqual(top['trial_drive_scope'], 'scoped_flexible_linear_trial_candidate')
        slider = top['unbounded_prismatic_sliders'][0]
        self.assertEqual(slider['guide_kind'], 'unbounded_planar_prismatic_slider')
        self.assertEqual(slider['moving_component_hint'], 'SA03-1/RS306-1/block-1')
        self.assertEqual(slider['reference_component_hint'], 'SA03-1/RS306-1/rail-1')
        self.assertEqual(slider['max_trial_travel_mm'], 3.0)
        # Rigid-ancestor branch must NOT be promoted to candidate
        rev_rigid = constraint_inventory.flexible_review(
            dict(inventory_complete=True, source_files_unchanged=True, layers=[layers[-1]]), comps)
        rig_br = rev_rigid['branches'][0]
        self.assertFalse(rig_br['all_ancestors_flexible'])
        self.assertIn('rigid_ancestor_blocks_flexible_motion', rig_br['read_only_reasons'])
        self.assertEqual(rig_br['trial_drive_scope'], 'read_only_review_required')
        # axis_guidance must match aligned planar face and reject orthogonal face
        rows = [
            dict(component_name='SA03-1/RS306-1/block-1', reference_name='SA03-1/RS306-1/rail-1',
                 axis_global=[0.0, 0.0, 1.0], reason='plane'),
            dict(component_name='SA03-1/RS306-1/block-1', reference_name='SA03-1/RS306-1/rail-1',
                 axis_global=[1.0, 0.0, 0.0], reason='wrong_plane'),
        ]
        axis_guidance.annotate_flexible_axes(rows, inv, motion='linear')
        self.assertTrue(rows[0].get('recommended_from_native_mate_axis'))
        self.assertEqual(rows[0]['axis_evidence']['scope'], 'unbounded_planar_prismatic_slider_in_selected_flexible_occurrence')
        self.assertFalse(rows[1].get('recommended_from_native_mate_axis'))

    def test_limit_margins_incomplete_travel_diagnostics_and_redundant_plan_hints(self):
        from types import SimpleNamespace
        from sw_mcp.conversation import motion_tasks
        # F-2a: flexible_review computes document_lower_margin_mm / document_upper_margin_mm
        comps = [
            dict(component_id='ssa', instance='_0015_SA03-2/_0015_SSA01-1', parent_component_id=None, document_type=2,
                 subassembly_solving=1, fixed_component=False, configuration='Default'),
            dict(component_id='shaft', instance='_0015_SA03-2/_0015_SSA01-1/shaft-1', parent_component_id='ssa', document_type=1,
                 fixed_component=False, parent_document_fixed_component=True),
            dict(component_id='bush', instance='_0015_SA03-2/_0015_SSA01-1/bush-1', parent_component_id='ssa', document_type=1,
                 fixed_component=False, parent_document_fixed_component=False),
        ]
        inv = dict(inventory_complete=True, source_files_unchanged=True, layers=[
            dict(instance='_0015_SA03-2/_0015_SSA01-1', component_id='ssa', configuration='Default', active_configuration='Default',
                 solving_mode=1, native_rigid=False, configuration_matched=True, shared_document_instances=1, internal_mates=4,
                 flexible_definition=dict(status='document_observation', angle_limits=[],
                     distance_limits=[dict(kind='limit_distance', native_feature_id=32, status='observed', suppressed=False, error=0, warning=False,
                                           assembly_root_indices=[], components=['shaft-1', 'bush-1'],
                                           minimum_distance_m=0.0, distance_m=0.0045124631843738786, maximum_distance_m=0.005)],
                     concentric=[dict(native_feature_id=21, mate_kind='concentric', locked=False, error=0, warning=False,
                                      components=['shaft-1', 'bush-1'],
                                      occurrence_axes=[dict(instance='_0015_SA03-2/_0015_SSA01-1/shaft-1', axis_global=[0,0,1], reference_point_global_m=[0,0,0]),
                                                       dict(instance='_0015_SA03-2/_0015_SSA01-1/bush-1', axis_global=[0,0,1], reference_point_global_m=[0,0,0.01])])])),
        ])
        rev = constraint_inventory.flexible_review(inv, comps)
        lim = rev['branches'][0]['bound_distance_limits'][0]
        self.assertAlmostEqual(lim['document_lower_margin_mm'], 4.512463, places=5)
        self.assertAlmostEqual(lim['document_upper_margin_mm'], 0.487537, places=5)
        self.assertEqual(lim['margin_scope'], 'child_document_only_not_occurrence_or_available_travel')

        # F-2b: incomplete_travel_review separates motor identity_fallback_used and surfaces smaller limit margin clue
        run = dict(restoration_status='restored', source_files_unchanged=True, failure_diagnostics=dict(
            time_axis=dict(finite=True, strictly_increasing=True, configuration_changed_during_native_solve=False,
                           expected_count=31, actual_count=12, first_time_s=0.0, last_time_s=0.36666666666666664,
                           maximum_grid_error_s=0.0),
            native_motor_snapshot=dict(status='native_feature_identity_and_parameters_observed', identity_fallback_used=True),
        ))
        params = dict(motion='linear', speed=1.0, duration_s=1.0, output_fps=30, reverse_direction=True)
        proposal = dict(initial_state='saved', component_name='_0015_SA03-2/_0015_SSA01-1/bush-1',
                        reference_name='_0015_SA03-2/_0015_SSA01-1/shaft-1')
        it = motion_tasks.incomplete_travel_review(run, params, proposal, session_layers=inv)
        self.assertEqual(it['cause_status'], 'not_proven')
        self.assertFalse(it['motor_identity_assessment']['likely_cause_of_truncation'])
        self.assertTrue(it['motor_identity_assessment']['persistent_reference_invalid_is_expected_for_motion_motors'])
        clue = it['observed_limit_margin_clue']
        self.assertTrue(clue['exceeds_smaller_document_margin'])
        self.assertAlmostEqual(clue['smaller_margin'], 0.487537, places=5)
        self.assertEqual(clue['requested_travel'], 1.0)
        self.assertEqual(clue['unit'], 'mm')

        # F-3: plan_mechanism_task at proposal_ready tolerates identical redundant hints and rejects differing hints
        eng = motion_tasks.MotionTaskEngine.__new__(motion_tasks.MotionTaskEngine)
        tid = 'f' * 32
        sess = SimpleNamespace(moving_hint='bush-1', reference_hint='shaft-1', motion_candidates=[])
        eng.sessions = {tid: sess}
        eng.tasks = {tid: dict(task_id=tid, task_kind='motion', phase='proposal_ready', requires_selection=False,
                               motion_parameters=params, studies=[],
                               proposals=[dict(candidate_id='candidate-1', component_name='_0015_SA03-2/_0015_SSA01-1/bush-1',
                                               reference_name='_0015_SA03-2/_0015_SSA01-1/shaft-1', axis_global=[0,0,1])])}
        eng._require_session = lambda _: None
        eng._submit = lambda t, p, fn: {'submitted': True, 'task_id': t['task_id']}
        # Identical redundant hints pass without raising COMPONENT_SELECTION_NOT_REQUESTED
        res_ok = eng.plan(tid, candidate_id='candidate-1', moving_component_hint='bush-1', reference_component_hint='shaft-1')
        self.assertTrue(res_ok['submitted'])
        # Differing hint still raises COMPONENT_SELECTION_NOT_REQUESTED with cad_dispatched=False
        with self.assertRaises(core.StopBatch) as err:
            eng.plan(tid, candidate_id='candidate-1', moving_component_hint='other-part-1', reference_component_hint='shaft-1')
        self.assertEqual(err.exception.code, 'COMPONENT_SELECTION_NOT_REQUESTED')
        self.assertIs(err.exception.diagnostics['cad_dispatched'], False)

        # v0.6.2 Finding B: stop_frame_observation populates measured_travel, solver_termination_diagnostics & stop_exceeds_document_margin
        run_b = dict(
            restoration_status='restored', source_files_unchanged=True,
            stop_frame_observation=dict(
                last_solved_frame=16, last_solved_time_s=0.533333, expected_frames=31,
                driven_component=dict(instance='_0015_SA03-2/_0015_SSA01-1/bush-1', translation_mm=0.533, rotation_deg=0.0, signed_travel=-0.533, travel_unit='mm'),
                top_moving_components=[dict(instance='_0015_SA03-2/_0015_SSA01-1/bush-1', translation_mm=0.533, rotation_deg=0.0, fixed=False)],
                stop_frame_mate_health=dict(checked_mate_count=38, error_count=0, warning_count=0, issues=[]),
                native_solver_stop_reason_api_available=False, cross_run_stop_point_variance_possible=True,
            ),
            failure_diagnostics=dict(
                time_axis=dict(finite=True, strictly_increasing=True, configuration_changed_during_native_solve=False,
                               expected_count=31, actual_count=17, first_time_s=0.0, last_time_s=0.533333,
                               maximum_grid_error_s=0.0),
            ),
        )
        it_b = motion_tasks.incomplete_travel_review(run_b, params, proposal, session_layers=inv)
        self.assertAlmostEqual(it_b['measured_travel'], -0.533, places=5)
        self.assertEqual(it_b['measured_travel_status'], 'sampled_at_last_native_frame')
        self.assertTrue(it_b['solver_termination_diagnostics']['cross_run_stop_point_variance_possible'])
        self.assertFalse(it_b['solver_termination_diagnostics']['native_solver_stop_reason_api_available'])
        self.assertTrue(it_b['observed_limit_margin_clue']['stop_exceeds_document_margin'])
