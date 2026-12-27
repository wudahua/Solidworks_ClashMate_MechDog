"""Frozen task pages reduce dialogue payload without changing CAD admission."""
import asyncio,copy,json,os,subprocess,unittest,uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock,patch
from sw_mcp import assembly_connections as joints,assembly_overview as overview,assembly_assessment as assessment,connection_recommendations as drafts
from sw_mcp.conversation import assembly_snapshot as snapshots,core
from sw_mcp.conversation.motion_tasks import MotionTaskEngine
from tests.test_assembly_connections import survey
from tests.test_assembly_constraints import mate

ROOT=Path(__file__).resolve().parents[1]


class SnapshotTests(unittest.TestCase):
    def test_coupled_stop_preview_preserves_all_trial_targets_and_counts_real_actions(self):
        from tests.test_axial_repair import shared
        self.survey.update(shared())
        review=joints.review(self.survey)
        layout=overview.recommend(self.survey,review)
        draft=drafts.draft(self.survey,review)
        self.task.update(assembly_overview=layout,connection_review=review,connection_draft=draft,
                         assembly_assessment=assessment.build(self.survey,review,layout,draft))
        core.write(self.session_dir/'通用配合原生调查.json',self.survey)
        self.publish()
        result=snapshots.summary(self.task)
        repair=result['assembly_brief']['axial_location_review']['minimal_repair']
        self.assertEqual(repair['expected_added_mates'],1)
        self.assertEqual(len(result['next_action']['arguments']['connection_intent']),2)
        self.assertIn('不另加配合',result['next_action']['instruction'])
        self.assertNotIn('plan_token',result)
        self.session.bridge.assert_not_called()

    def test_protected_stroke_in_summary_has_no_motion_pass_or_write_authority(self):
        from tests.test_axial_repair import limited_slide
        self.survey.update(limited_slide())
        review=joints.review(self.survey)
        layout=overview.recommend(self.survey,review)
        draft=drafts.draft(self.survey,review)
        self.task.update(assembly_overview=layout,connection_review=review,connection_draft=draft,
                         assembly_assessment=assessment.build(self.survey,review,layout,draft))
        core.write(self.session_dir/'通用配合原生调查.json',self.survey)
        self.publish()
        result=snapshots.summary(self.task)
        info=result['assembly_brief']['axial_location_review']
        self.assertEqual(info['protected_slide_count'],1)
        self.assertFalse(info['protected_slide_examples'][0]['motion_verified'])
        self.assertNotIn('plan_arguments',info.get('minimal_repair',{}))
        self.session.bridge.assert_not_called()

    def test_readonly_motion_groups_and_trial_do_not_change_plan_limits(self):
        self.survey['mates'].append(mate(2,'body','moving','planar_normal'))
        core.write(self.session_dir/'通用配合原生调查.json',self.survey)
        self.task['connection_review']=joints.review(self.survey)
        self.task['assembly_overview']=overview.recommend(self.survey)
        self.task['assembly_assessment']=dict(automatic_plan_available=False,accounting_complete=True,
            candidate_search=dict(all_pair_ranges_read=True),proposal_review_issues=[dict(reason='automatic_goal_budget_exceeded')])
        entry=self.publish()
        self.assertEqual(len(self.collect(entry,'motion_members')),2)
        pair,=self.collect(entry,'motion_links')
        self.assertEqual(pair['mate_ids'],[1,2])
        brief=snapshots.summary(self.task)['assembly_brief']
        self.assertEqual(brief['preserve_motion_trial']['moving_component_hint'],'moving')
        self.assertFalse(brief['automatic_plan_available'])
        self.assertNotIn('plan_token',self.task)
        self.session.bridge.assert_not_called()

    def test_mount_candidates_page_does_not_require_group_hints(self):
        from tests.test_role_evidence import inventory
        self.survey.update(inventory())
        for c in self.survey['components']:
            c['transform']=[1,0,0,0,1,0,0,0,1,0,0,0,1,0,0,0]
        self.task['assembly_overview']=overview.recommend(self.survey)
        self.task['connection_review']={}
        self.task['assembly_assessment']={}
        self.task['connection_draft']={}
        core.write(self.session_dir/'通用配合原生调查.json',self.survey)
        entry=self.publish()
        hosts=self.collect(entry,'mounting_hosts')
        self.assertEqual({r['attachment']:r['host'] for r in hosts},{'C':'A','D':'B'})
        self.assertEqual(self.task['assembly_brief']['motion_layout']['fixed_only_member_count'],5)
        self.assertNotIn('plan_token',self.task)
        self.assertFalse(self.task['assembly_brief']['mounting_review']['write_dispatched'])
        self.session.bridge.assert_not_called()

    def test_repeated_paths_use_bound_snapshot(self):
        self.task['assembly_overview']=overview.recommend(self.survey)
        layout=self.task['assembly_overview']['motion_layout']
        layout['branches']=[dict(group_path=[3,i,0],motion_verified=False) for i in range(4,34)]
        layout['summary']['repeated_branch_count']=30
        entry=self.publish()
        self.assertEqual(self.collect(entry,'motion_branches'),layout['branches'])
        self.session.bridge.assert_not_called()

    def test_missing_files_and_parents_survive_status(self):
        rows=[dict(name='shaft.SLDPRT',referencing_documents=['drive.SLDASM'])]
        self.task.update(error=dict(code='SOURCE_REFERENCE_MISSING',diagnostics=dict(details=dict(
            missing_references=rows,missing_reference_count=1))))
        result=snapshots.summary(self.task)
        self.assertEqual(result['error']['missing_references'],rows)
        self.assertIn('missing_references',result['next_action']['instruction'])

    def test_in_place_status_preserves_full_evidence(self):
        rows=[dict(native_feature_id=i,member_instances=['a','b'],parent_components=['b','a']) for i in range(5)]
        self.task['assembly_brief']={'in_place_review':dict(features=rows,in_place_count=5)}
        brief=snapshots.summary(self.task)['assembly_brief']['in_place_review']
        self.assertTrue(brief['truncated'])
        self.assertEqual(len(brief['features']),4)
        self.assertEqual(len(rows),5)
    def test_hydraulic_hinge_plan_shows_confirmed_plot_and_mate_scope(self):
        from sw_mcp.conversation import hydraulic_hinge_sample
        self.task['proposal']={'hydraulic_hinge':True,'review':{'motion_plot_removal':hydraulic_hinge_sample.PLOT,
                             'axial_mate':{'material_instances':[hydraulic_hinge_sample.ROD,hydraulic_hinge_sample.PIN]}}}
        self.assertEqual(snapshots.summary(self.task)['hydraulic_hinge_review']['motion_plot_removal']['plot_id'],69)
        self.assertIsNone(hydraulic_hinge_sample.option(self.survey))
        with self.assertRaises(core.StopBatch):hydraulic_hinge_sample.preview_payload(self.survey)

    def test_minimal_repair_is_a_conditional_native_preview_without_token(self):
        from tests.test_axial_repair import chain
        self.survey.update(chain([1,2]))
        review=joints.review(self.survey)
        layout=overview.recommend(self.survey,review)
        draft=drafts.draft(self.survey,review)
        self.task.update(assembly_overview=layout,connection_review=review,connection_draft=draft,
                         assembly_assessment=assessment.build(self.survey,review,layout,draft))
        core.write(self.session_dir/'通用配合原生调查.json',self.survey)
        self.publish()
        result=snapshots.summary(self.task)
        repair=result['assembly_brief']['axial_location_review']['minimal_repair']
        self.assertEqual(repair['expected_added_mates'],2)
        self.assertEqual(result['next_action']['arguments'],dict(repair['plan_arguments'],task_id=self.task['task_id']))
        self.assertNotIn('plan_token',self.task)
        self.session.bridge.assert_not_called()

    def test_default_summary_points_to_conditional_axial_plan(self):
        entry=self.publish()
        brief=snapshots.summary(self.task)['assembly_brief']['axial_location_review']
        self.assertEqual(brief['pair_count'],1)
        self.assertEqual(brief['examples'][0]['axial_stops_if_revolute'],1)
        row,=self.collect(entry,'axial_locations')
        self.assertEqual(row['finding'],'axial_stop_needed_for_revolute')
        self.assertEqual(row['connection_intent']['kind'],'revolute')
        self.assertNotIn('plan_token',self.task)
        self.session.bridge.assert_not_called()

    def test_cross_layer_review_is_available_in_the_default_read_only_view(self):
        from tests.test_assembly_hierarchy import node
        from tests.test_assembly_constraints import component
        self.survey['components']=[{**component('rod'),**node('rod')},
                                   {**component('carrier'),**node('carrier',2,mode=0)},
                                   {**component('pin'),**node('pin',parent='carrier')}]
        self.survey['mates']=[mate(7,'rod','pin','cylindrical_axis')]
        review=joints.review(self.survey)
        self.task['connection_review']=review
        self.task['connection_draft']=drafts.draft(self.survey,review)
        self.task['assembly_assessment']=assessment.build(
            self.survey,review,overview.recommend(self.survey,review),self.task['connection_draft'])
        core.write(self.session_dir/'通用配合原生调查.json',self.survey)
        entry=self.publish()
        brief=snapshots.summary(self.task)['assembly_brief']['cross_layer_hinge_review']
        self.assertEqual(brief['pair_count'],1)
        self.assertIn(':cross_layer_hinges:',brief['query']['arguments']['snapshot_cursor'])
        row,=self.collect(entry,'cross_layer_hinges')
        self.assertEqual(row['motion_targets'],['rod','carrier'])
        self.assertEqual(row['material_owners'],['rod','pin'])
        self.assertFalse(row['write_authorized'])
        self.session.bridge.assert_not_called()

    def test_default_failure_view_identifies_native_rebuild_feature_after_rollback(self):
        native={'stage':'rebuild_after_mate','native_rebuild_return':False,
                'mate_health':{'affected_feature_count':0},'root_feature_issue_count':1,
                'root_feature_issues':[{'name':'Results','native_feature_id':53,
                    'native_feature_type':'SimResultFolder','native_error':1,
                    'native_error_name':'swFeatureErrorUnknown','referenced_part_path':'private'}]}
        self.task['error']={'code':'CONNECTION_APPLY_ROLLED_BACK','diagnostics':{
            'details':{'original_failure':{'details':native}}}}
        problem=snapshots.summary(self.task)['error']['connection_rebuild']
        self.assertEqual(problem['stage'],'rebuild_after_mate')
        self.assertEqual(problem['mate_issue_count'],0)
        self.assertEqual(problem['root_features'][0]['native_feature_type'],'SimResultFolder')
        self.assertNotIn('referenced_part_path',problem['root_features'][0])

    def test_compact_query_preserves_pending_native_exit(self):
        self.task.update(phase='failed', native_close_pending=True,
                         connection_status='original_native_exit_pending',
                         next_action={'tool':'get_mechanism_task','automatic_retry':False})
        view=snapshots.summary(self.task)
        self.assertTrue(view['native_close_pending'])
        self.assertFalse(view['next_action']['automatic_retry'])

    def test_repeated_connection_types_are_paged_without_assuming_symmetry(self):
        from sw_mcp import inspection_snapshot
        rows=[{'component_id':i,'instance':name,'path':path,'configuration':'Default'}
            for i,name,path in (('a','零件8-1','8.SLDPRT'),('b','零件8-3','8.SLDPRT'),
                                ('c','零件12-6','12.SLDPRT'),('d','零件12-5','12.SLDPRT'))]
        def observed(feature,kind,left,right,suppressed=False):
            return {'native_feature_id':feature,'type':kind,'suppressed':suppressed,'error':0,
                    'entities':[{'component_id':left},{'component_id':right}]}
        value={'model_id':'pair-review','components':rows,'mates':[
            observed(59,0,'a','c'),observed(73,0,'a','c'),observed(57,1,'b','d'),observed(78,0,'b','d',True)]}
        summary=inspection_snapshot.store(self.folder,value)
        query=summary['queries']['connection_variations']
        first=inspection_snapshot.page(self.folder,value['model_id'],query['cursor'],1)
        second=inspection_snapshot.page(self.folder,value['model_id'],first['next_cursor'],1)
        a,b=first['rows'][0],second['rows'][0]
        self.assertEqual(a['mate_type_counts'],{'coincident':2})
        self.assertEqual(b['mate_type_counts'],{'concentric':1})
        self.assertEqual(a['compared_components'],['零件8-3','零件12-5'])
        self.assertFalse(a['design_symmetry_proven']);self.assertFalse(a['mechanical_DOF_proven'])
        self.assertEqual(a['observed_native_mirror_links'],[])
        self.assertFalse(first['cad_dispatched'])

    def test_public_inspection_sections_are_frozen_and_model_bound(self):
        from sw_mcp import inspection_snapshot
        result=inspection_snapshot.store(self.folder, self.survey)
        key=self.survey['model_id']
        start=result['queries']['components']['cursor']
        first=inspection_snapshot.page(self.folder,key,start,1)
        self.assertEqual(first['range_start'],0)
        next_page=inspection_snapshot.page(self.folder,key,first['next_cursor'],2)
        self.assertEqual(next_page['range_start'],1)
        self.assertIsNone(next_page['next_cursor'])
        with self.assertRaises(ValueError):inspection_snapshot.page(self.folder,'different-model',start,1)
        section=inspection_snapshot.page(self.folder,key,result['queries']['geometry']['cursor'],100)
        self.assertTrue(all('native_feature_id' in x for x in section['rows']))
        self.assertFalse(section['cad_dispatched'])

    def test_mirror_binding_is_directed_and_peers_stable_across_both_snapshots(self):
        from sw_mcp import inspection_snapshot
        value={'model_id':self.session.model,'components':[],'mates':[]}
        for index in range(8):
            for name in ('a','b'):
                component={'component_id':f'{name}{index}','instance':f'{name}{index}',
                           'configuration':'Default','path':f'{name}.SLDPRT'}
                if index==6:component['parent_component_id']='sub'
                if index==7:component['suppressed']=True
                value['components'].append(component)
            row={'native_feature_id':100+index,'type':index,'suppressed':index==3,'error':int(index==4),
                 'warning':'fixture warning' if index==5 else None,
                 'entities':[{'component_id':f'{name}{index}'} for name in ('a','b')]}
            value['mates'].append(row)
        value['structural_relations']={
            'feature_inventory_truncated':False,'issues':[],
            'components':[{'component_id':'a0','native_feature_id':20,'is_pattern_instance':False},
                          {'component_id':'a1','native_feature_id':21,'is_pattern_instance':True,
                           'parent_features':[{'type':'MirrorCompFeat','native_feature_id':22,'name':'mirror A'}]},
                          {'component_id':'b1','native_feature_id':31,'is_pattern_instance':True,
                           'parent_features':[{'type':'MirrorCompFeat','native_feature_id':32,'name':'unbound mirror B'}]}],
            'mirrors':[{'native_feature_id':22,'definition_available':True,'suppressed':False,
                        'definition_source_component_ids':['a0'],'child_features':[{'native_feature_id':21}]},
                       {'native_feature_id':32,'definition_available':False,'suppressed':False,
                        'definition_source_component_ids':['b0'],'child_features':[{'native_feature_id':31}]}]}
        self.session.connection_survey=value
        core.write(self.session_dir/'通用配合原生调查.json',value)
        prepared=self.collect(self.publish(),'connection_variations')
        inspected=inspection_snapshot.store(self.folder,value)
        cursor=inspected['queries']['connection_variations']['cursor']
        live=inspection_snapshot.page(self.folder,value['model_id'],cursor,100)
        self.assertEqual(prepared,live['rows'])
        self.assertFalse(live['cad_dispatched'])
        self.assertEqual([row['component_ids'] for row in prepared],[['a0','b0'],['a1','b1'],['a2','b2']])
        self.assertEqual([row['compared_component_ids'] for row in prepared],[['a1','b1'],['a0','b0'],['a0','b0']])
        directed={'source_component_id':'a0','derived_component_id':'a1','source_instance':'a0','derived_instance':'a1'}
        for row in prepared[:2]:
            self.assertEqual(row['observed_native_mirror_bindings'],[directed])
            self.assertFalse(row['design_symmetry_proven'])
            self.assertFalse(row['mechanical_DOF_proven'])
        self.assertEqual(prepared[2]['observed_native_mirror_bindings'],[])

    def test_readonly_motion_summary_preserves_aperture_result_and_offers_full_record(self):
        from sw_mcp.conversation import assembly_snapshot
        record={'task_id':'1'*32,'task_kind':'motion','phase':'verified',
                'verification':{'declared_scope_passed':True,'achieved_openings_mm':[25.5,25.7],'frames':41,'pose_rows':['heavy']*100}}
        compact=assembly_snapshot.summary(record)
        self.assertEqual(compact['verification']['achieved_openings_mm'],[25.5,25.7])
        self.assertNotIn('pose_rows',compact['verification'])
        self.assertTrue(compact['full_record_query']['arguments']['full_record'])
    def test_progress_only_stays_small_and_does_not_reconcile(self):
        import time
        import motion_server
        tid=self.task['task_id'];owner='owner'
        self.task.update(server_instance_id=owner,busy=True,native_stage='capture_solver_poses',stage_started_at=time.time()-2,
                         assembly_brief={'large':'x'*10000},progress={'operation':'run_user_study','operation_started_at':time.time()-3,
                             'stage':'capture_solver_poses','native_progress_observed':True,'completed_frames':4,'total_frames':41})
        self.session.current_call_for_observation={'operation':'run_user_study','started':time.time()-3}
        engine=MotionTaskEngine(ROOT,self.folder/'progress-work',self.folder/'progress-rt')
        engine.server_instance_id=owner;engine.tasks[tid]=self.task;engine.sessions[tid]=self.session
        try:
            with patch.object(motion_server,'_task_engine',engine),patch('sw_mcp.conversation.task_engine.TaskEngine.get',side_effect=AssertionError('default get called')):
                wire=asyncio.run(motion_server.mcp.call_tool('get_mechanism_task',{'task_id':tid,'progress_only':True}))
                self.assertFalse(wire.is_error)
                self.assertLess(len(snapshots.encoded(wire.structured_content)),500)
                view=wire.structured_content['result']
                self.assertEqual((view['stage'],view['completed_frames'],view['total_frames']),('capture_solver_poses',4,41))
                self.assertGreaterEqual(view['elapsed_s'],3)
                self.assertTrue(view['owner_available'])
                self.assertNotIn('assembly_brief',view)
                self.task['server_instance_id']='retired-owner'
                stale=asyncio.run(motion_server.mcp.call_tool('get_mechanism_task',{'task_id':tid,'progress_only':True})).structured_content['result']
                self.assertFalse(stale['owner_available'] or stale['busy'] or stale['native_progress_observed'])
                self.assertTrue(self.task['busy'])
                invalid=asyncio.run(motion_server.mcp.call_tool('get_mechanism_task',{'task_id':tid,'progress_only':True,'summary_only':True}))
                self.assertTrue(invalid.is_error)
            self.session.bridge.request.assert_not_called()
        finally:engine.shutdown()

    def setUp(self):
        self.folder=ROOT/'runs/assembly-snapshot-unit'/uuid.uuid4().hex[:10];self.session_dir=self.folder/'session';self.session_dir.mkdir(parents=True)
        self.survey=survey([mate(1,'moving','body','cylindrical_axis')]);self.survey['model_id']='user_'+'c'*32
        for c in self.survey['components']:c['geometry_complete']=True
        self.session=SimpleNamespace(folder=self.session_dir,model=self.survey['model_id'],connection_survey=self.survey,bridge=Mock())
        self.task={'task_id':uuid.uuid4().hex,'directory':str(self.folder),'phase':'constraint_review_ready','busy':False,'closed':False,'task_kind':'assembly_constraints',
                   'connection_review':joints.review(self.survey),'next_action':{'tool':'plan_mechanism_task'}}
        review=self.task['connection_review'];draft=drafts.draft(self.survey,review)
        self.task['connection_draft']=draft
        self.task['assembly_assessment']=assessment.build(self.survey,review,overview.recommend(self.survey,review),draft)
        core.write(self.session_dir/'通用配合原生调查.json',self.survey)
    def publish(self):snapshots.publish_prepare(self.task,self.session);return self.task['assembly_prepare_snapshot']
    def collect(self,entry,kind):
        query=next(q for q in entry['queries'] if (':'+kind+':') in q['arguments']['snapshot_cursor'])
        cursor=query['arguments']['snapshot_cursor'];rows=[];seen=set()
        while cursor:
            self.assertNotIn(cursor,seen);seen.add(cursor)
            result=snapshots.page(self.task,cursor,True);self.assertLessEqual(len(snapshots.encoded(result)),snapshots.PAGE_BYTES)
            self.assertLessEqual(len(json.dumps(result,ensure_ascii=False).encode('utf-8')),snapshots.PAGE_BYTES)
            page=result['snapshot_page'];self.assertEqual(page['range_start'],len(rows));rows+=page['rows']
            self.assertFalse(page['all_collections_read']);self.assertFalse(page['native_calls']);cursor=page['next_cursor']
        self.assertEqual(len(rows),entry['counts'][kind]);return rows
    def test_full_geometry_stays_bound_while_AI_rows_omit_native_bytes(self):
        entry=self.publish();rows=self.collect(entry,'geometry')
        self.assertEqual(len(rows),sum(len(c.get(k,[])) for c in self.survey['components'] for k in ('cylinders','planes','completion_planes')))
        self.assertNotIn('native_reference"',json.dumps(rows));self.assertTrue(any('native_reference_sha256' in r for r in rows))
        self.assertEqual(core.read(self.session_dir/'通用配合原生调查.json'),self.survey)
        self.session.bridge.request.assert_not_called()
    def test_existing_mate_identity_and_named_components_are_readable_without_CAD(self):
        self.survey['mates'][0]['name']='同心1';core.write(self.session_dir/'通用配合原生调查.json',self.survey)
        entry=self.publish();rows=self.collect(entry,'mates')
        self.assertEqual(len(rows),1);row=rows[0]
        self.assertEqual((row['native_feature_id'],row['name'],row['type'],row['suppressed']),(1,'同心1',1,False))
        self.assertEqual(row['component_instances'],['moving','body']);self.assertTrue(row['component_bindings_complete'])
        self.assertFalse(row['automatic_suppression_recommended']);self.session.bridge.request.assert_not_called()
    def test_geometry_truncation_and_search_truncation_are_independent(self):
        self.survey['components'][0]['geometry_complete']=False
        self.task['assembly_assessment']['candidate_search']['all_pair_ranges_read']=False
        core.write(self.session_dir/'通用配合原生调查.json',self.survey);self.publish();brief=self.task['assembly_brief']
        self.assertFalse(brief['geometry_complete_for_captured_scope']);self.assertFalse(brief['candidate_pair_search_complete'])
        self.assertFalse(brief['mechanical_intent_proven']);self.assertFalse(brief['motion_verified'])
    def test_child_fixed_observation_and_selected_coordinate_scope_are_preserved(self):
        c=self.survey['components'][0];c.update(parent_document_fixed_component=True,fixed_flag_observation_scope='parent_document_not_global',parent_component_id='parent')
        self.task['selected_assembly_layer']={'selected_instance':'parent/subasm'}
        core.write(self.session_dir/'通用配合原生调查.json',self.survey);entry=self.publish();rows=self.collect(entry,'components')
        self.assertTrue(rows[0]['parent_document_fixed_component']);self.assertEqual(rows[0]['fixed_flag_observation_scope'],'parent_document_not_global')
        self.assertEqual(self.task['assembly_brief']['selected_scope']['coordinate_frame'],'selected_assembly_document')
        self.assertEqual(self.task['assembly_brief']['selected_scope']['instance'],'parent/subasm')
    def test_large_collection_pages_are_strictly_bounded_and_do_not_drop_siblings(self):
        c=self.survey['components'][0];c['planes']=[{'axis_global':[0,0,1],'reference_point_global_m':[0,0,i*.001],'native_reference':'private'+str(i)} for i in range(77)]
        c['geometry_complete']=False;core.write(self.session_dir/'通用配合原生调查.json',self.survey)
        entry=self.publish();self.assertGreater(entry['counts']['geometry'],77)
        self.collect(entry,'geometry');self.collect(entry,'components')
        self.assertEqual(set(q['arguments']['snapshot_cursor'].split(':')[1] for q in entry['queries']),{k for k,v in entry['counts'].items() if v})

    def test_expanded_pages_cover_the_same_rows_and_bind_cursor_size(self):
        c=self.survey['components'][0]
        c['planes']=[{'axis_global':[0,0,1],'reference_point_global_m':[0,0,i],
                     'native_reference':'参考'+str(i)} for i in range(110)]
        core.write(self.session_dir/'通用配合原生调查.json',self.survey)
        entry=self.publish()
        query=next(q['arguments'] for q in entry['queries'] if ':geometry:' in q['arguments']['snapshot_cursor'])
        self.assertEqual(query['snapshot_page_size'],50)
        cursor,size=query['snapshot_cursor'],100
        expected=self.collect(entry,'geometry')
        rows=[]
        while cursor:
            result=snapshots.page(self.task,cursor,page_size=size)
            view=result['snapshot_page']
            self.assertEqual(view['requested_page_size'],100)
            self.assertEqual(view['range_start'],len(rows))
            self.assertLessEqual(snapshots.page_bytes(result),snapshots.EXPANDED_PAGE_BYTES)
            self.assertFalse(view['all_collections_read'] or view['native_calls'])
            rows.extend(view['rows'])
            cursor,size=view['next_cursor'],None
            if cursor:
                self.assertTrue(cursor.endswith(':100'))
                with self.assertRaises(core.StopBatch):snapshots.page(self.task,cursor,page_size=50)
        self.assertEqual(rows,expected)
        self.session.bridge.request.assert_not_called()
    def test_cached_page_boundaries_are_reused_but_evidence_hashes_still_checked(self):
        c=self.survey['components'][0];c['planes']=[{'axis_global':[0,0,1],'reference_point_global_m':[0,0,i]} for i in range(55)]
        core.write(self.session_dir/'通用配合原生调查.json',self.survey);entry=self.publish()
        with patch.object(snapshots,'_page_offsets',wraps=snapshots._page_offsets) as offsets:self.collect(entry,'geometry')
        self.assertEqual(offsets.call_count,len(entry['counts']))
        cursor=entry['queries'][0]['arguments']['snapshot_cursor'];first=snapshots.page(self.task,cursor)
        first['snapshot_page']['rows'][0]['instance']='caller mutation'
        self.assertNotEqual(snapshots.page(self.task,cursor)['snapshot_page']['rows'][0]['instance'],'caller mutation')
        (self.session_dir/'通用配合原生调查.json').write_bytes(b'changed after cache')
        with self.assertRaises(core.StopBatch):snapshots.page(self.task,cursor)
    def analytic(self):
        self.session.runtime=self.folder/'rt';self.session.runtime.mkdir()
        self.survey['reference_state_signature']='state-frozen'
        artifact=self.session.runtime/'geometry.json'
        core.write(artifact,{'model_id':self.session.model,'reference_state_signature':'state-frozen',
            'rows':[{'instance':'body','component_id':'body','axis_global':[0,0,1],'reference_point_global_m':[0,0,i],
                     'registration_status':'observation_only_not_native_write_reference'} for i in range(40)],
            'analytic_geometry_complete':True,'scope':'analytic_only'})
        self.survey['components'][0]['geometry_complete']=False
        self.survey['geometry_snapshot']={'path':str(artifact),'sha256':core.digest(artifact),'row_count':40}
        core.write(self.session_dir/'通用配合原生调查.json',self.survey)
        return artifact
    def test_complete_analytic_observation_does_not_expand_planner_reference_scope(self):
        self.analytic();entry=self.publish();brief=self.task['assembly_brief']
        self.assertTrue(brief['geometry_complete_for_captured_scope']);self.assertFalse(brief['planner_reference_geometry_complete'])
        self.assertFalse(brief['native_write_references_expanded']);self.assertEqual(brief['analytic_geometry_row_count'],40)
        self.assertEqual(sum(r['collection']=='analytic_faces' for r in self.collect(entry,'geometry')),40)
    def test_analytic_artifact_hash_path_and_copied_evidence_are_checked(self):
        artifact=self.analytic();self.survey['geometry_snapshot']['sha256']='0'*64
        with self.assertRaises(core.StopBatch):self.publish()
        self.survey['geometry_snapshot']['sha256']=core.digest(artifact);entry=self.publish()
        (self.session_dir/'原生批量几何观察.json').write_bytes(b'changed')
        with self.assertRaises(core.StopBatch):snapshots.page(self.task,entry['queries'][0]['arguments']['snapshot_cursor'])
    @unittest.skipUnless(os.name=='nt','Windows .NET compiler required')
    def test_actual_CSharp_world_coordinates_invalid_and_budget_policy(self):
        compiler=Path(os.environ['WINDIR'])/'Microsoft.NET/Framework64/v4.0.30319/csc.exe';target=self.folder/'policy.exe'
        result=subprocess.run([str(compiler),'/nologo','/out:'+str(target),str(ROOT/'executor/AssemblyGeometrySnapshot.cs'),str(ROOT/'tests/AssemblyGeometrySnapshotTests.cs')],capture_output=True)
        self.assertEqual(result.returncode,0,(result.stdout+result.stderr).decode(errors='replace'))
        result=subprocess.run([str(target)],capture_output=True)
        self.assertEqual(result.returncode,0,(result.stdout+result.stderr).decode(errors='replace'))
        self.assertIn(b'4 analytic geometry snapshot policy cases passed',result.stdout)
    def test_cross_task_and_changed_source_never_regenerate_or_call_CAD(self):
        entry=self.publish();cursor=entry['queries'][0]['arguments']['snapshot_cursor']
        other=copy.deepcopy(self.task);other['task_id']=uuid.uuid4().hex
        with self.assertRaises(core.StopBatch):snapshots.page(other,cursor)
        self.survey['components'][0]['fixed_component']=False;core.write(self.session_dir/'通用配合原生调查.json',self.survey)
        with self.assertRaises(core.StopBatch) as error:snapshots.page(self.task,cursor)
        self.assertEqual(error.exception.code,'CONNECTION_EVIDENCE_FAILED');self.session.bridge.request.assert_not_called()
    def test_changed_snapshot_and_forged_offset_are_rejected(self):
        entry=self.publish();cursor=entry['queries'][0]['arguments']['snapshot_cursor']
        with self.assertRaises(core.StopBatch):snapshots.page(self.task,cursor[:-1]+'1')
        p=self.folder/entry['path'];snap=core.read(p);snap['collections']['components'][0]['instance']='changed';core.write(p,snap)
        with self.assertRaises(core.StopBatch):snapshots.page(self.task,cursor)
    def plan(self):
        self.publish();self.task.update(phase='awaiting_confirmation',plan_token=uuid.uuid4().hex)
        self.task['proposal']={'goals':[{'component_a':'moving','component_b':'body','kind':'revolute','axis_global':[0,0,1]}],
             'actions':[{'component_a':'moving','component_b':'body','kind':'distance','value':.025,
                         'reference_a':{'native_reference':'private-a','axis_global':[0,0,1]},'reference_b':{'native_reference':'private-b'}}],
             'expected_added_mates':1,'fixed_state_changes':[],'rigid_groups':[{'name':'rotor','anchor':'moving','members':['moving']}],
             'scope':'bounded_trial','completion_scope':'whole_assembly','batches':[{},{}]}
        snapshots.publish_plan(self.task,self.session);return self.task['assembly_plan_snapshot']
    def test_plan_review_contains_exact_change_and_group_membership_not_raw_reference(self):
        entry=self.plan();actions=self.collect(entry,'actions');self.assertEqual(actions[0]['value'],.025)
        self.assertEqual(actions[0]['exact_action_sha256'],snapshots.digest(self.task['proposal']['actions'][0]))
        self.assertNotIn('private-a',json.dumps(actions));self.assertEqual(self.collect(entry,'groups')[0]['member'],'moving')
        self.assertEqual(self.task['assembly_plan_review']['native_batch_count'],2)
    def test_historical_or_owner_lost_plan_page_is_not_current(self):
        entry=self.plan();cursor=entry['queries'][0]['arguments']['snapshot_cursor']
        self.assertFalse(snapshots.page(self.task,cursor)['snapshot_page']['plan_current'])
        self.assertTrue(snapshots.page(self.task,cursor,True)['snapshot_page']['plan_current'])
        self.task['phase']='closed';self.assertFalse(snapshots.page(self.task,cursor,True)['snapshot_page']['plan_current'])
        self.task['phase']='awaiting_confirmation';self.task['execution_consumed']=True
        self.assertFalse(snapshots.page(self.task,cursor,True)['snapshot_page']['plan_current'])
    def test_real_action_shape_keeps_flip_units_and_native_reference_identity_hashes(self):
        self.plan();a=self.task['proposal']['actions'][0]
        a.update(reference_a='native-base64-a',reference_b='native-base64-b',reference_kind_a='datum_plane',reference_kind_b='datum_plane',flip_dimension=True)
        self.task['proposal']['goals'][0]['reference_point_global_m']=[.1,.2,.3]
        snapshots.publish_plan(self.task,self.session);entry=self.task['assembly_plan_snapshot'];row=self.collect(entry,'actions')[0]
        self.assertTrue(row['flip_dimension']);self.assertEqual(row['value_unit'],'m');self.assertEqual(row['reference_kind_a'],'datum_plane')
        self.assertEqual(row['reference_a_sha256'],snapshots.digest('native-base64-a'))
        self.assertEqual(self.collect(entry,'goals')[0]['reference_point_global_m'],[.1,.2,.3])
    def test_summary_preserves_token_but_routes_confirmation_to_full_plan_review(self):
        self.plan();before=copy.deepcopy(self.task);result=snapshots.summary(self.task)
        self.assertEqual(result['plan_token'],self.task['plan_token']);self.assertIn('snapshot_cursor',result['next_action']['arguments'])
        self.assertFalse(result['native_calls']);self.assertEqual(self.task,before)
        self.assertLess(len(snapshots.encoded(result)),10000)
    def test_engine_summary_and_snapshot_need_no_native_session(self):
        entry=self.publish();engine=MotionTaskEngine.__new__(MotionTaskEngine)
        engine.lock=__import__('threading').RLock();engine.tasks={self.task['task_id']:self.task};engine.sessions={};engine.server_instance_id='new'
        result=engine.get(self.task['task_id'],summary_only=True);self.assertFalse(result['task_owner_available'])
        page=engine.get(self.task['task_id'],snapshot_cursor=entry['queries'][0]['arguments']['snapshot_cursor'])
        self.assertFalse(page['snapshot_page']['native_calls'])
        with self.assertRaises(core.StopBatch):engine.get(self.task['task_id'],summary_only=True,draft_cursor='bad')
    def test_large_finish_and_failure_details_remain_available_without_bloating_summary(self):
        self.publish();self.task.update(phase='closed',closed=True,
            error={'code':'CONNECTION_EVIDENCE_FAILED','message':'read saved detail','diagnostics':{'large':['x'*1000]*100}},
            verification={'declared_scope_passed':True,'completed_trials':41,'trials':[{'large':'x'*1000}]*100},
            finish={'cleanup_status':'pass','next_round_allowed':True,'source_files_unchanged':True,
                    'restoration':{'restoration_status':'restored','source_files_unchanged':True,'maximum_transform_delta':0,'large':['x'*1000]*100}})
        before=copy.deepcopy(self.task);result=snapshots.summary(self.task)
        self.assertLess(len(json.dumps(result,ensure_ascii=False).encode('utf-8')),10000)
        self.assertEqual(result['verification']['completed_trials'],41)
        self.assertEqual(result['finish']['restoration']['restoration_status'],'restored')
        self.assertEqual(result['next_action']['arguments'],{'task_id':self.task['task_id'],'full_record':True});self.assertEqual(self.task,before)
    def test_frontend_does_not_route_conflicting_snapshot_options_to_evidence(self):
        from sw_mcp.conversation import frontend
        from sw_mcp.validation import StrictMCPServer
        client=SimpleNamespace(call=Mock(),evidence=Mock());mcp=StrictMCPServer('fixture')
        with patch.object(frontend,'OwnerClient',return_value=client):frontend.attach(mcp,ROOT)
        result=asyncio.run(mcp.tool_dispatcher('get_mechanism_task',{'task_id':self.task['task_id'],'collect_evidence':True,'summary_only':True}))
        self.assertTrue(result.is_error);self.assertEqual(result.structured_content['error']['code'],'CONNECTION_INTENT_INVALID')
        client.call.assert_not_called();client.evidence.assert_not_called()
    def test_public_schema_rejects_conflicting_modes_and_forwards_new_parameters(self):
        import motion_server as server
        engine=SimpleNamespace(tasks={self.task['task_id']:{}},get=Mock(return_value={'summary_only':True}))
        with patch.object(server,'_task_engine',engine):
            v=asyncio.run(server.mcp.call_tool('get_mechanism_task',{'task_id':self.task['task_id'],'summary_only':True}))
            self.assertFalse(v.is_error);self.assertTrue(engine.get.call_args.kwargs['summary_only'])
            v=asyncio.run(server.mcp.call_tool('get_mechanism_task',{'task_id':self.task['task_id'],'summary_only':True,'snapshot_cursor':'bad'}))
            self.assertTrue(v.is_error)
        self.assertEqual(engine.get.call_count,1)


class DraftContextTests(unittest.TestCase):
    def sample(self):
        s=survey([]);template=s['components'][1]
        for i in range(7):
            c=copy.deepcopy(template);c.update(component_id='other'+str(i),instance='other'+str(i));s['components'].append(c)
        return s
    def test_multiple_pages_match_original_queries_with_one_pair_graph(self):
        s=self.sample();review=joints.review(s)
        with patch.object(drafts,'MAX_CANDIDATES',1):
            with patch.object(drafts.constraint_graph,'model',wraps=drafts.constraint_graph.model) as graph:
                context=drafts.prepare_context(s,review,'task');cursor='';cached=[]
                for _ in range(8):
                    page=drafts.draft(s,review,cursor=cursor,binding='task',context=context);cached.append(page)
                    cursor=page['next_cursor']
                    if not cursor:break
                self.assertEqual(graph.call_count,1)
            cursor='';uncached=[]
            for _ in range(len(cached)):
                page=drafts.draft(s,review,cursor=cursor,binding='task');uncached.append(page);cursor=page['next_cursor']
        self.assertEqual(cached,uncached);self.assertGreater(len(cached),1)
    def test_changed_snapshot_or_binding_cannot_reuse_context(self):
        s=survey([]);review=joints.review(s);context=drafts.prepare_context(s,review,'first')
        with self.assertRaisesRegex(ValueError,'context_snapshot'):drafts.draft(s,review,binding='second',context=context)
        s['components'][0]['fixed_component']=False
        with self.assertRaisesRegex(ValueError,'context_snapshot'):drafts.draft(s,review,binding='first',context=context)


if __name__=='__main__':unittest.main()
