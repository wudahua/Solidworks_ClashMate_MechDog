"""Only native evidence may support the recommendations; these cases never call CAD."""
import unittest

from sw_mcp.conversation import motion_diagnosis as md
from sw_mcp.conversation.task_progress import compact_status


class MotionDiagnosisTests(unittest.TestCase):
    def setUp(self):
        self.trial=dict(moving='child/plunger',reference='child/shaft',instance='child',
                        spin_permitted=False,spin_basis='parallel_to_assembly_datum',
                        guide_feature_id=5,anti_rotation_feature_id=6)
        self.created={'flexible_trial':self.trial}
        self.stop=dict(last_solved_frame=7,last_solved_time_s=.7,
            driven_component=dict(instance='child/plunger',reference_instance='child/shaft',
                                  found_in_poses=True,rotation_deg=1,signed_travel=-.7,travel_unit='mm'),
            top_moving_components=[dict(instance='child/shaft',rotation_deg=41),
                                   dict(instance='child',rotation_deg=41)],
            stop_frame_mate_health=dict(checked_mate_count=17,error_count=0,warning_count=0,issues=[]),
            stop_frame_interference=dict(new_count=1,increased_count=0,baseline_pair_count=4,
                new_interferences=[dict(parts=['fixture','child/shaft'],volume_mm3=1.2)]))
        self.run=dict(error_code='MOTION_RESULTS_INCOMPLETE',failure_diagnostics=dict(stop_frame_observation=self.stop))

    def test_stop_coexisting_observations_no_causal_claim(self):
        d=md.diagnose(self.run,self.created)
        self.assertEqual(set(d['findings']),{'anti_rotation_mismatch','reference_rotation_observed',
                                             'interference_increment','incomplete_grid'})
        self.assertAlmostEqual(d['rotation_evidence']['deg'],40,places=5)
        self.assertEqual(d['rotation_evidence']['basis'],'stop_relative_lower_bound')
        self.assertEqual(d['guide']['anti_rotation_feature_id'],6)
        self.assertEqual(d['interference']['observation'],'stop_frame_only')
        self.assertEqual(d['interference']['pairs'][0]['involved'],'reference')
        self.assertIsNone(d['interference']['travel_mm'])
        self.assertFalse(any(d[k] for k in ('root_cause_proven','automatic_write_allowed','automatic_retry')))
        self.assertNotIn('protected_frame_drift',d['findings'])

    def test_no_assumption_from_missing_or_duplicate_reference_or_different_instance(self):
        r=self.stop['top_moving_components'][0]
        for items in ([],[r,r],[dict(r,instance='other/shaft')],[dict(r,rotation_deg=float('nan'))]):
            self.stop['top_moving_components']=items
            self.assertNotIn('rotation_evidence',md.diagnose(self.run,self.created))
        self.stop['top_moving_components']=[r]
        self.stop['driven_component']['reference_instance']='other/shaft'
        self.assertNotIn('rotation_evidence',md.diagnose(self.run,self.created))

    def test_unlocked_and_rounding_boundary(self):
        self.trial.update(spin_permitted=True,spin_basis='unlocked_concentric',anti_rotation_feature_id=None)
        self.assertNotIn('rotation_evidence',md.diagnose(self.run,self.created))
        self.trial['spin_permitted']=False
        self.stop['top_moving_components'][0]['rotation_deg']=1.100001
        self.assertNotIn('rotation_evidence',md.diagnose(self.run,self.created))

    def test_incomplete_is_not_itself_an_interference(self):
        d=md.diagnose({'error_code':'MOTION_RESULTS_INCOMPLETE'}, {})
        self.assertEqual(d['findings'],['incomplete_grid'])
        self.assertEqual(d['interference_status'],'not_verified')

    def test_mate_health_issues_and_protected_drift(self):
        self.stop['stop_frame_mate_health'].update(error_count=1,issues=[dict(name='test')])
        d=md.diagnose(self.run,self.created)
        self.assertIn('native_mate_issues',d['findings'])
        md.record_drift(d,dict(instance='unknown'))
        self.assertNotIn('protected_drift',d)
        md.record_drift(d,dict(instance='frame',frame=2,translation_mm=.04,rotation_deg=0))
        self.assertEqual(d['findings'][0],'protected_frame_drift')
        self.assertEqual(d['protected_drift']['instance'],'frame')

    def test_drive_rejection_uses_relative_angle_not_absolute_rotation(self):
        failed=dict(error_code='DRIVE_MEASUREMENT_OUT_OF_SCOPE',failure_diagnostics={
            'moving_global_orientation_peak_deg':20,'reference_global_orientation_peak_deg':20,
            'slide_rotation_deg':0})
        self.assertNotIn('anti_rotation_mismatch',md.diagnose(failed,self.created)['findings'])
        failed['failure_diagnostics']['slide_rotation_deg']=12
        self.assertIn('anti_rotation_mismatch',md.diagnose(failed,self.created)['findings'])

    def test_first_observation_and_bounded_pair_priority(self):
        other=[dict(parts=['A',str(i)]) for i in range(8)]
        clash=dict(frame=3,new_count=9,new_interferences=other+[dict(parts=['child/plunger','pad'])])
        r=dict(trajectory_interference=dict(frames=[dict(clash,frame=5),clash]),
               axial_travel_samples_mm=[0,-1,-2,-3,-4,-5])
        item=md.diagnose(r,self.created)['interference']
        self.assertEqual(item['travel_mm'],-3)
        self.assertEqual(item['pairs'][0]['involved'],'drive')
        self.assertEqual(item['omitted_pairs'],4)

    def test_repeat_requires_distinct_runs_same_sign_and_same_occurrences(self):
        pair=dict(parts=['a','b'])
        t=dict(run_id='r1',status='clash',requested_mm=.1,affected_pairs=[pair,pair])
        rows=[t,dict(t,run_id='r2',requested_mm=-.1),dict(t,run_id='r3',affected_pairs=[dict(parts=['x/a','b'])])]
        self.assertEqual(md.summarize(rows)['repeated_pair_count'],0)
        rows.append(dict(t,run_id='r4',requested_mm=.01,affected_pairs=[dict(parts=['b','a'])]))
        self.assertEqual(md.summarize(rows)['repeated_first_hit_pairs'],[dict(parts=['a','b'],sign=1,runs=2)])

    def test_no_clearance_from_one_or_repeated_samples(self):
        for indexes in ([0],[0,0],[1,2],[0,2,1],[0,1]):
            trace=dict(clash_detected=False,checked_frame_indices=indexes,frames=[
                dict(frame=i,new_count=0,increased_count=0) for i in indexes])
            d=md.diagnose(dict(trajectory_interference=trace,native_time_axis_verified=True),self.created)
            expected='no_increment_at_checked_samples' if indexes==[0,1] else 'not_verified'
            self.assertEqual(d['interference_status'],expected)

    def test_no_clearance_from_empty_report_and_no_writes_on_poll(self):
        d=md.diagnose({'trajectory_interference':{'clash_detected':False}},self.created)
        self.assertEqual(d['interference_status'],'not_verified')
        t=dict(task_id='a',phase='failed',motion_diagnosis=md.diagnose(self.run,self.created))
        view=compact_status(t,None,'owner')
        self.assertIn('incomplete_grid',view['motion_findings'])
        self.assertTrue(view['poll_only'])
