"""Synthetic hydraulic joint observations and actual CSV audit. No CAD connection."""
import copy
import csv
import json
import math
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from sw_mcp.conversation import core, hydraulic_hinge_sample as h

SYNTHETIC_SIGNATURE = '3af5b12e3ee96d93e83c50d85350e59f675d87bb7eaf4d2969379d83218cabd6'


def pose(angle=0, z=0):
    c,s=math.cos(angle),math.sin(angle)
    return [c,s,0,-s,c,0,0,0,1,0,0,z,1,0,0,0]


def survey():
    names=[h.ROD,h.TUBE,h.LINKAGE,h.PIN]+[f'part{i}' for i in range(8)]
    parts=[dict(component_id=str(i),instance=n,transform=pose(),planes=[]) for i,n in enumerate(names)]
    parts[3]['parent_component_id']='2'
    geom=dict(axis_global=[0,0,1],reference_point_global_m=[0,0,0])
    parts[0]['planes']=[dict(geom,native_reference='rod-face')]
    parts[2]['planes']=[dict(geom,axis_global=[0,0,-1],native_reference='pin-face',reference_owner_component_id='3')]
    mates=[dict(native_feature_id=i,name='mate'+str(i),type=1 if i<2 else 0,error=0,suppressed=False,
                entities=[dict(component_id=k,geometry=geom) for k in pair])
           for i,pair in enumerate([('0','3'),('0','1')]+[('4','5')]*16)]
    return dict(inventory_complete=True,components=parts,mates=mates,reference_state_signature='copy',
                studies=[dict(name=h.STUDY,type=4,duration_s=5,fps=25,time_s=0)])


class HydraulicTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.task=dict(task_id='t',phase='constraint_review_ready')
        self.s=survey()
        self.session=SimpleNamespace(connection_survey=self.s,model='copy',folder=Path(temp.name),
            runtime=Path(temp.name),result_inspection=dict(components=copy.deepcopy(self.s['components']),mates=[{}]*19),
            call=Mock(side_effect=self.solve))
        self.applied=dict(added_mates=1,motion_plot_removal=dict(removed_plot_id=69,
                          study_states_preserved=True,mate_parameters_preserved=True))
        self.fault=None

    def test_frozen_signature_and_inventory_drift(self):
        self.assertEqual(h.signature(self.s),SYNTHETIC_SIGNATURE)
        self.assertIsNone(h.option(self.s))
        self.s['components'].reverse()
        self.assertEqual(h.signature(self.s),SYNTHETIC_SIGNATURE)
        self.s['components'][0]['transform'][10]=.001
        self.assertNotEqual(h.signature(self.s),SYNTHETIC_SIGNATURE)
        self.s['mates'][0]['warning']=True
        self.assertIsNone(h.signature(self.s))

    def test_preview_confirmation_only_for_exact_bound_faces_and_plot(self):
        engine=SimpleNamespace(_require_session=Mock(),sessions={'t':self.session},
                               _submit=lambda task,stage,work:work())
        self.session.call=Mock(return_value=dict(expected_added_mates=1,motion_plot_removal=h.PLOT,write_dispatched=False))
        with patch.object(h,'SIGNATURE',SYNTHETIC_SIGNATURE):
            h.propose(engine,self.task)
        self.assertEqual(self.task['phase'],'awaiting_confirmation')
        self.assertEqual(self.session.call.call_args.args,('_preview_assembly_connections',))
        payload=json.loads(self.session.call.call_args.kwargs['proposal_json'])
        self.assertEqual(payload['motion_plot_removal'],dict(study=h.STUDY,plot_id=69,plot_name='Plot1'))
        self.assertEqual([(a['reference_a'],a['reference_b'],a['kind']) for a in payload['actions']],
                         [('rod-face','pin-face','coincident')])
        with self.assertRaisesRegex(core.StopBatch,'TASK_NOT_READY_FOR_PLAN'):h.propose(engine,self.task)
        self.session.call.assert_called_once()

    def test_duplicate_bearing_face_or_changed_plot_blocks_proposal(self):
        self.session.call=Mock(return_value=dict(expected_added_mates=1,motion_plot_removal={},write_dispatched=False))
        engine=SimpleNamespace(_require_session=Mock(),sessions={'t':self.session},_submit=lambda task,stage,work:work())
        with patch.object(h,'SIGNATURE',SYNTHETIC_SIGNATURE):
            with self.assertRaises(core.StopBatch):h.propose(engine,self.task)
            self.s['components'][2]['planes']*=2
            with self.assertRaises(core.StopBatch):h.propose(engine,self.task)
        self.session.call.assert_called_once()
        self.assertNotIn('plan_token',self.task)

    def solve(self,method,*,model_id,study,run_id,duration_s,output_fps):
        self.assertEqual((method,model_id,study,duration_s,output_fps),('run_user_study','copy',h.STUDY,5,25))
        out=self.session.runtime/'runs'/run_id
        out.mkdir(parents=True)
        path=out/'component-poses.csv'
        with path.open('w',newline='',encoding='utf8') as file:
            rows=csv.writer(file)
            rows.writerow(['frame','time_s','component_id']+[f'r{i}{j}' for i in range(3) for j in range(3)]+['x_m','y_m','z_m'])
            for i in range(126):
                z=(.2011 if self.fault=='reverse' else -.2011)*i/125
                pin=pose(math.radians(2.73)*i/125,z)
                if i==63 and self.fault=='drift':pin[11]+=.0002
                for j in range(12):
                    p=pin if j==3 else pose(0,z) if j==0 else pose()
                    rows.writerow([i,i/25,j,*p[:12]])
        core.write(out/'solve.json',dict(poses_sha256='bad' if self.fault=='digest' else core.digest(path)))
        return dict(run_id=run_id,solver_status='completed',sampling_status='completed',frames=126,
                    restoration_status='unknown' if self.fault=='restore' else 'restored')

    def test_real_csv_measurement_and_verified_transition(self):
        h.verify(self.task,self.session,self.applied)
        proof=self.task['verification']
        self.assertEqual(self.task['phase'],'verified')
        self.assertAlmostEqual(proof['actuator_signed_final_mm'],-201.1)
        self.assertAlmostEqual(proof['hinge_maximum_twist_deg'],2.73)
        self.assertTrue(proof['hinge_valid_at_all_frames'])

    def test_invalid_removal_never_runs_solver(self):
        self.applied['motion_plot_removal']['removed_plot_id']=70
        with self.assertRaises(core.StopBatch):h.verify(self.task,self.session,self.applied)
        self.session.call.assert_not_called()

    def test_unknown_restoration_bad_digest_midpoint_drift_or_reverse_rejected(self):
        for fault in ('restore','digest','drift','reverse'):
            with self.subTest(fault=fault):
                self.fault=fault
                task={}
                with self.assertRaises(core.StopBatch) as caught:h.verify(task,self.session,self.applied)
                self.assertEqual(caught.exception.diagnostics['reason'],dict(restore='native_hydraulic_motion_not_completed',
                    digest='native_pose_artifact_digest_mismatch').get(fault,'hydraulic_sample_joint_motion_failed'))
                self.assertNotEqual(task.get('phase'),'verified')
                if fault=='drift':self.assertFalse(task['verification']['hinge_valid_at_all_frames'])
