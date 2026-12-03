from pathlib import Path
from types import SimpleNamespace
import asyncio
import csv
import os
import subprocess
import unittest
import uuid
from unittest.mock import Mock, patch

from sw_mcp.conversation import aperture, core
from sw_mcp.bridge import CadError


def sample(frame, stroke, gaps, collisions=None):
    return {'frame': frame, 'time_s': frame / 10, 'input_mm': stroke, 'gaps_mm': gaps,
            'tip_radii_mm': dict.fromkeys(('a', 'b', 'c', 'd'), gaps[0] / 2), 'interferences_mm3': collisions or {}}


class ApertureTests(unittest.TestCase):
    def setUp(self):
        self.session = SimpleNamespace(model='model', folder=Path('test-not-written'), state=Mock(), call=Mock())
        self.proposal = {'aperture_validation': {'target_openings_mm': [30, 40], 'scope': 'test'},
                         'direction_binding': {'native_reverse_direction': False, 'expected_sign_about_selected_native_axis': 1}}
        self.drive = {'component_id': 'drive', 'entity_id': 'face', 'axis_global': [0, 0, 1]}
        self.reference = {'component_id': 'support'}

    def test_targets_are_both_required_and_parameter_type_is_strict(self):
        self.assertFalse(aperture.reached(sample(20, 15, [29, 41]), [30, 40]))
        import motion_server
        engine = SimpleNamespace(tasks={'a' * 32: {}}, plan=Mock(return_value={'accepted': True}))
        with patch.object(motion_server, '_task_engine', engine):
            valid = asyncio.run(motion_server.mcp.call_tool('plan_mechanism_task', {'task_id': 'a' * 32, 'target_openings_mm': [30, 40]}))
            self.assertFalse(valid.is_error)
            self.assertEqual(engine.plan.call_args.kwargs['target_openings_mm'], [30, 40])
            engine.plan.reset_mock()
            invalid = asyncio.run(motion_server.mcp.call_tool('plan_mechanism_task', {'task_id': 'a' * 32, 'target_openings_mm': [True, 40]}))
            self.assertTrue(invalid.is_error)
            engine.plan.assert_not_called()

    def test_probe_collision_reports_safe_stroke_and_stops_expansion(self):
        initial = sample(0, 0, [70, 80])
        safe = sample(10, 2.5, [65, 75])
        collision = sample(15, 4.3, [40, 50], {'clip|rod': 6})
        inaccessible = sample(20, 5, [29, 39])
        self.session.call.return_value = {'run_id': 'b' * 32}
        with patch.object(aperture, 'samples', return_value=([initial, safe, collision, inaccessible], {})), patch.object(core, 'write'):
            result = aperture.run(self.session, self.proposal, self.drive, self.reference)
        self.assertFalse(result['declared_scope_passed'])
        self.assertEqual(result['first_sample_with_interference'], collision)
        self.assertEqual(result['last_clear_probe_sample'], safe)
        self.assertFalse(result['native_study_saved'])
        self.session.call.assert_called_once()
        self.assertEqual(self.session.call.call_args.kwargs['stroke_mm'], 5)

    def test_dense_scan_vetoes_saving_when_return_leg_hits(self):
        first = sample(0, 0, [70, 80])
        accepted = sample(20, 5, [30, 40])
        new_interference = sample(24, 4.5, [34, 44], {'guide|neighbor': 2})
        rows = [dict(first, frame=i) for i in range(41)]
        rows[20], rows[24] = accepted, new_interference
        self.session.call.side_effect = [{'run_id': 'b' * 32}, {'run_id': 'c' * 32, 'Study': 'temporary'}, {'saved': False}]
        with patch.object(aperture, 'samples', side_effect=[([first, accepted], {}), (rows, {})]), patch.object(core, 'write'):
            result = aperture.run(self.session, self.proposal, self.drive, self.reference)
        self.assertEqual(result['first_sample_with_interference'], new_interference)
        self.assertFalse(result['declared_scope_passed'])
        self.session.call.assert_called_with('_finish_aperture_cycle', model_id='model', study='temporary', keep=False)

    def test_sample_rejects_coarse_return_interference_even_if_target_reached(self):
        first = sample(0, 0, [70, 80])
        closed = sample(20, 5, [30, 40])
        hit = sample(30, 2.5, [55, 65], {'clip|rod': 6})
        self.session.call.return_value = {'run_id': 'b' * 32}
        with patch.object(aperture, 'samples', return_value=([first, closed, hit], {})), patch.object(core, 'write'):
            result = aperture.run(self.session, self.proposal, self.drive, self.reference,
                                  strokes=(5., 7.5), require_clear_probe_cycle=True)
        self.assertEqual(result['first_sample_with_interference'], hit)
        self.assertFalse(result['declared_scope_passed'])
        self.session.call.assert_called_once()

    def test_four_finger_plan_refuses_incomplete_survey(self):
        from sw_mcp.conversation import four_finger_sample
        with self.assertRaises(core.StopBatch) as raised:
            four_finger_sample.preview_payload({'inventory_complete': False})
        self.assertEqual(raised.exception.code, 'CONNECTION_SCOPE_UNSUPPORTED')

    def test_sample_axis_and_stationary_supports_are_checked_at_interior_frames(self):
        pose = [1., 0., 0., 0., 1., 0., 0., 0., 1., 0., 0., 0.]
        card = {'driver_name': 'disc', 'linked_drive_instance': 'shaft', 'stationary_instance_names': ['support']}
        initial = dict.fromkeys(('disc', 'shaft', 'support'), pose)
        axial = pose[:11] + [-.005]
        frame = {'disc': axial, 'shaft': axial, 'support': pose}
        aperture.audit_axial_group(20, initial, frame, card, [0, 0, -1], 5.)
        for component in ('shaft', 'support'):
            changed = dict(frame, **{component: frame[component][:9] + [.001, 0., frame[component][11]]})
            with self.subTest(component=component), self.assertRaises(core.StopBatch) as raised:
                aperture.audit_axial_group(20, initial, changed, card, [0, 0, -1], 5.)
            self.assertEqual(raised.exception.diagnostics['frame'], 20)

    def test_suppressed_mates_bind_the_discard_checkpoint_before_sampling(self):
        self.session.initial_inspection = {'mates': [{'suppressed': True}]}
        checkpoint = 'd' * 32
        self.session.call.side_effect = [{'checkpoint_id': checkpoint}, {'run_id': 'b' * 32}]
        initial = sample(0, 0, [70, 80])
        collision = sample(10, 2.5, [55, 60], {'clip|rod': 6})
        with patch.object(aperture, 'samples', return_value=([initial, collision], {})), patch.object(core, 'write'):
            result = aperture.run(self.session, self.proposal, self.drive, self.reference)
        self.assertFalse(result['declared_scope_passed'])
        calls = self.session.call.call_args_list
        self.assertEqual(calls[0].args, ('create_model_checkpoint',))
        self.assertEqual(calls[1].kwargs['discard_checkpoint'], checkpoint)

    def test_endpoint_failure_stops_the_sweep_and_preserves_cleanup_status_in_views(self):
        from sw_mcp.conversation import assembly_snapshot, task_progress
        for failure_code, restoration in (('CONNECTION_EVIDENCE_FAILED','restored'),('RESTORATION_FAILED','unknown')):
            def rejected(operation, **args):
                details={'reason':'aperture_cycle_did_not_return_to_saved_pose','run_id':args['run_id'],
                    'endpoint':{'frame':40,'maximum_translation_m':.04672,'maximum_rotation_rad':.38515}}
                if failure_code=='RESTORATION_FAILED':
                    details={'original_failure':{'details':details}}
                raise CadError(failure_code,'endpoint failure',restoration,{'details':details})
            self.session.call.reset_mock(side_effect=True)
            self.session.call.side_effect=rejected
            with self.subTest(failure_code=failure_code), self.assertRaises(CadError) as raised:
                aperture.run(self.session,self.proposal,self.drive,self.reference)
            self.session.call.assert_called_once()
            self.assertEqual(raised.exception.code,failure_code)
            endpoint=raised.exception.diagnostics['aperture_endpoint']
            self.assertEqual(endpoint['maximum_translation_m'],.04672)
            self.assertEqual(endpoint['trial_restoration_status'],restoration)
            task={'task_id':'a'*32,'phase':'failed','error':{'code':failure_code,'diagnostics':raised.exception.diagnostics}}
            self.assertEqual(assembly_snapshot.summary(task)['error']['aperture_endpoint'],endpoint)
            self.assertEqual(task_progress.compact_status(task,None,'owner')['aperture_endpoint'],endpoint)

    @unittest.skipUnless(os.name=='nt','Windows .NET Framework compiler required')
    def test_production_endpoint_diagnostics_retain_strict_thresholds_and_rank_both_axes(self):
        root=Path(__file__).resolve().parents[1]
        compiler=Path(os.environ['WINDIR'])/'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
        directory=root/'runs/aperture-endpoint-tests'/uuid.uuid4().hex[:10]
        directory.mkdir(parents=True)
        exe=directory/'aperture.exe'
        files=('executor/AperturePoseReview.cs','executor/PoseValidation.cs','executor/CadFault.cs','executor/AtomicMetadata.cs',
               'tests/AperturePoseReviewTests.cs')
        result=subprocess.run([str(compiler),'/nologo','/utf8output','/out:'+str(exe),'/reference:System.Web.Extensions.dll',
                               *(str(root/file) for file in files)],capture_output=True,timeout=30)
        self.assertEqual(result.returncode,0,(result.stdout+result.stderr).decode('utf-8',errors='replace'))
        result=subprocess.run([str(exe),str(directory)],capture_output=True,timeout=15)
        self.assertEqual(result.returncode,0,(result.stdout+result.stderr).decode('utf-8',errors='replace'))

    def test_endpoint_connections_only_name_observed_links_between_ranked_outliers(self):
        inspection={'components':[{'component_id':'a','instance':'jaw'}, {'component_id':'b','instance':'link','fixed_component':True},
                                  {'component_id':'c','instance':'outside'}]}
        def mate(name,a,b,suppressed=False):
            return {'name':name,'suppressed':suppressed,'error':0,'entities':[{'component_id':a},{'component_id':b}]}
        inspection['mates']=[mate('healthy','a','b'),mate('hidden','a','b',True),mate('outside','a','c')]
        endpoint={'allowed_translation_m':1e-7,'allowed_rotation_rad':1e-6,
                  'worst_translation_components':[{'instance':'jaw','translation_m':.0467}],
                  'worst_rotation_components':[{'instance':'link','rotation_rad':.385}]}
        note=aperture.endpoint_connections(inspection,endpoint)
        self.assertEqual(note['fixed_affected_instances'],['link'])
        self.assertEqual([m['name'] for m in note['observed_links']],['healthy'])
        self.assertFalse(note['root_cause_proven'])

    def test_failed_terminal_frame_is_measured_without_relaxing_the_full_assembly_gate(self):
        root = Path(__file__).resolve().parents[1] / 'runs/aperture-endpoint-tests'
        root.mkdir(parents=True, exist_ok=True)
        cases = ((.000732, .0017, .0007, 1), (0., 0., 0., 0))
        for driver_offset, first_gap, second_gap, hits in cases:
            with self.subTest(driver_offset=driver_offset):
                self.session.runtime = root / uuid.uuid4().hex[:10]
                card = self.proposal['aperture_validation']
                tips = dict.fromkeys('abcd', [0., 0., 0.])
                card.update(driver_name='drive', pairs=[('a', 'b'), ('c', 'd')],
                            tip_local_points_m=tips, projection_axis_global=[0., 0., 1.])
                xyz = {'drive':(0.,0.,0.), 'a':(-.02,0.,0.), 'b':(.02,0.,0.),
                       'c':(0.,-.025,0.), 'd':(0.,.025,0.), 'outside':(0.,0.,0.)}
                rotation = [1.,0.,0.,0.,1.,0.,0.,0.,1.]
                self.session.initial_inspection = {'components':[
                    {'instance':name, 'transform':rotation+list(point)+[1.,0.,0.,0.]} for name, point in xyz.items()]}

                def reply(operation, **args):
                    folder = self.session.runtime / 'runs' / args['run_id']
                    folder.mkdir(parents=True)
                    poses = folder / 'aperture-poses.csv'
                    clashes = folder / 'aperture-interference.json'
                    with poses.open('w', newline='', encoding='utf8') as output:
                        writer = csv.writer(output)
                        writer.writerow(['frame','time_s','instance','x_m','y_m','z_m']
                                        + [f'r{i}{j}' for i in range(3) for j in range(3)])
                        for frame in range(0, 41, 5):
                            for name, point in xyz.items():
                                end_pose = {'drive':(0.,0.,driver_offset), 'b':(.02-first_gap,0.,0.),
                                            'd':(0.,.025-second_gap,0.), 'outside':(.04672,0.,0.)}
                                writer.writerow([frame,frame/10,name,*(end_pose.get(name, point) if frame==40 else point),*rotation])
                    core.write(clashes, {'threshold_mm3':.01, 'rows':[
                        {'frame':f, 'new_or_increased':{'outside|c':.02} if f==40 and hits else {}}
                        for f in range(0, 41, 5)]})
                    details = {'run_id':args['run_id'], 'poses_path':str(poses), 'interference_path':str(clashes),
                               'reason':'aperture_cycle_did_not_return_to_saved_pose',
                               'endpoint':{'frame':40, 'allowed_translation_m':1e-7, 'allowed_rotation_rad':1e-6}}
                    raise CadError('CONNECTION_EVIDENCE_FAILED', 'drift', 'restored', {'details':details})

                self.session.call.side_effect = reply
                with self.assertRaises(CadError) as failure:
                    aperture.run(self.session, self.proposal, self.drive, self.reference)
                review = failure.exception.diagnostics['aperture_endpoint']['return_review']
                self.assertEqual(review['status'], 'measured')
                self.assertEqual(review['frame'], 40)
                outputs={r['instance']:r['translation_mm'] for r in review['output_components']}
                self.assertEqual(set(outputs),set(tips))
                for name,value in {'a':0.,'b':1000*first_gap,'c':0.,'d':1000*second_gap}.items():
                    self.assertAlmostEqual(outputs[name],value)
                self.assertAlmostEqual(review['driver']['signed_axis_residual_mm'], 1000 * driver_offset)
                self.assertAlmostEqual(review['openings'][0]['signed_residual_mm'], -1000 * first_gap)
                self.assertAlmostEqual(review['openings'][1]['signed_residual_mm'], -1000 * second_gap)
                self.assertAlmostEqual(review['other_components']['worst_translation']['translation_mm'], 46.72)
                self.assertEqual(review['final_frame_new_or_increased_interference_count'], hits)
                self.assertTrue(review['all_component_return_required'])
                self.assertEqual(failure.exception.restoration_status, 'restored')

    def test_unverified_return_keeps_failed_gate_and_missing_paths(self):
        card=self.proposal['aperture_validation']
        self.assertEqual(aperture.endpoint_return_review(self.session,{},card,[],1)['missing'],
                         ['poses_path','interference_path'])
        details={'run_id':'a'*32,'poses_path':'poses','interference_path':'clashes'}
        with patch.object(aperture,'cycle_artifacts',return_value=(Path('poses'),Path('clashes'))), \
             patch.object(aperture,'read_cycle_poses',return_value={}),patch.object(core,'read',return_value={'rows':[]}):
            review=aperture.endpoint_return_review(self.session,details,card,[],1)
        self.assertEqual((review['status'],review['code'],review['reason']),
                         ('artifacts_unverified','CONNECTION_EVIDENCE_FAILED','aperture_frame_grid_mismatch'))

    def test_sample_signature_is_order_independent_and_mismatch_explains_rejection(self):
        from sw_mcp.conversation import four_finger_sample as sample
        components=[dict(component_id=str(i),instance='part'+str(i),fixed_component=i==0,
                         transform=[1,0,0,0,1,0,0,0,1,0,0,0]) for i in range(49)]
        reference={'component_id':'1','reference_kind':'face','geometry':{'kind':'plane',
                   'axis_global':[0,0,1],'reference_point_global_m':[0,0,0]}}
        mates=[dict(name='test'+str(i),type=0,alignment=0,suppressed=False,error=0,warning=0,entities=[reference])
               for i in range(101)]
        survey={'components':components,'mates':mates,'inventory_complete':True}
        digest=sample.signature(survey)
        self.assertEqual(len(digest),64)
        self.assertEqual(sample.signature({**survey,'components':components[::-1],'mates':mates[::-1]}),digest)
        self.assertEqual(sample.identification(survey)['reason'],'signature_differs')
        with patch.object(sample,'SIGNATURE',digest):
            option=sample.option(survey)
            self.assertEqual((option['expected_added_mates'],option['suppressed_mates'],option['target_openings_mm'],
                              option['stroke_limits_mm']),(8,['重合57'],[485,494],[5,7.5]))
            review=sample.identification({**survey,'components':components[:-1]})
            self.assertEqual(review['reason'],'inventory_counts_differ')
            for update,reason in [({'warning':1},'mate_state_unverified'),({'entities':[{'component_id':'1'}]},'mate_geometry_unavailable')]:
                altered={**survey,'mates':[{**mates[0],**update},*mates[1:]]}
                self.assertIsNone(sample.option(altered))
                with self.assertRaises(core.StopBatch) as error:sample.preview_payload(altered)
                self.assertEqual(error.exception.diagnostics['reason'],reason)
                self.assertEqual(error.exception.diagnostics['mate_name'],'test0')
                self.assertFalse(error.exception.diagnostics['write_dispatched'])


if __name__ == '__main__':
    unittest.main()
