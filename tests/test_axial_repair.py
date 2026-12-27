import copy
import unittest
from unittest.mock import patch

from sw_mcp import assembly_assessment, assembly_connections, assembly_overview, axial_repair, connection_recommendations
from tests.test_assembly_connections import survey
from tests.test_assembly_constraints import mate


def chain(missing=()):
    # Different names, axes at different points, unrelated native feature IDs.
    s = survey()
    parts = ['frame', 'coupler', 'joint', 'lever', 'tip']
    base = s['components'][1]
    s['components'] = []
    for i, name in enumerate(parts):
        c = copy.deepcopy(base)
        c.update(instance=name, component_id=name, fixed_component=(i == 0))
        c['cylinders'] = []
        for ref in c['completion_planes']:
            ref['native_reference'] = name + ref['native_reference']
        s['components'].append(c)
    for i, (left, right) in enumerate(zip(parts, parts[1:])):
        point = [i*.02, 0, 0]
        for c in s['components'][i:i+2]:
            c['cylinders'].append(dict(native_reference=c['instance']+str(100+i), reference_kind='cylindrical_face',
                                       axis_global=[0,0,1], reference_point_global_m=point))
        m = mate(700+i, left, right, 'cylindrical_axis', point=point)
        for e in m['entities']:
            e['geometry'].update(cylinder_radius_m=.003, area_m2=.0002)
        s['mates'].append(m)
        if i not in missing:
            s['mates'].append(mate(900+i, left, right, 'planar_normal'))
    return s


def support_chain():
    s = chain([2])
    s['mates'] = [m for m in s['mates'] if m['native_feature_id'] not in (700,900)]
    for m in s['mates']:
        if m['native_feature_id'] == 703:
            for e in m['entities']:
                e['geometry']['reference_point_global_m'] = [.06,.02,0]
    s['mates'] += [mate(11, 'frame','coupler','planar_normal',axis=[0,1,0]),
                   mate(12, 'coupler','origin','planar_normal',axis=[1,0,0]),
                   mate(13, 'tip','frame','cylindrical_axis',point=[0,.02,0]),
                   mate(14, 'tip','frame','planar_normal')]
    s['mates'][-3]['entities'][1].update(reference_owner_scope='assembly_root',root_reference_verified=True)
    return s


def shared():
    s=chain([1,2])
    s['components'].pop()
    s['mates']=[m for m in s['mates'] if m['native_feature_id'] not in (703,903)]
    for m in s['mates']:
        if m['native_feature_id']==702:
            for e in m['entities']:e['geometry']['reference_point_global_m']=[.04,.02,0]
    for c in s['components']:
        for f in c['cylinders']:
            if f['reference_point_global_m']==[.04,0,0]:f.update(reference_point_global_m=[.04,.02,0])
        if c['instance'] in ['lever','frame']:
            c['cylinders'].append(dict(native_reference=c['instance']+'end',reference_kind='cylindrical_face',axis_global=[0,0,1],reference_point_global_m=[0,.02,0]))
    s['mates']+=[mate(703,'lever','frame','cylindrical_axis',point=[0,.02,0]),mate(903,'lever','frame','planar_normal')]
    return s


def limited_slide():
    s = shared()
    limit = mate(960,'joint','lever','planar_normal',t=5)
    limit.update(native_feature_type='MateLimitDistanceDim')
    s['mates'].append(limit)
    for m in s['mates']:
        for e in m['entities']:
            e.update(instance=e['component_id'])
    s['nonlinear_constraints']=[dict(kind='limit_distance',status='observed',native_feature_id=960,
        components=['lever','joint'],minimum_distance_m=0,maximum_distance_m=.024,modelled_as_linear_equality=False)]
    return s


def evaluate(s):
    review = assembly_connections.review(s)
    overview = assembly_overview.recommend(s, review)
    draft = connection_recommendations.draft(s, review, binding='unit')
    a = assembly_assessment.build(s, review, overview, draft, binding='unit')
    return review, overview['motion_layout'], a


class AxialRepairTests(unittest.TestCase):
    def test_shared_stop_covers_both_hinges_with_one_distance(self):
        s = shared()
        before = copy.deepcopy(s)
        result = axial_repair.recommend(s,*evaluate(s))
        self.assertEqual(s,before)
        self.assertEqual(result['expected_added_mates'],1)
        self.assertEqual(len(result['plan_arguments']['connection_intent']),2)
        effect, = result['shared_axial_effects']
        self.assertEqual((effect['before_rank'],effect['projected_rank'],effect['separate_action']),(4,5,False))
        self.assertFalse(result['write_dispatched'])
        self.assertEqual(result,axial_repair.recommend(s,*evaluate(s)))

    def test_shared_stop_without_confirmed_pair_coverage_is_not_selected(self):
        s = shared()
        rev, layout, a = evaluate(s)
        for row in a['axial_locations']:
            row['geometry_complete_for_pair'] = False
        self.assertNotIn('plan_arguments',axial_repair.recommend(s,rev,layout,a))

    def test_no_automatic_stop_if_an_unmentioned_slide_is_affected(self):
        s = shared()
        rev, layout, a = evaluate(s)
        a['axial_locations'].pop()
        result = axial_repair.recommend(s,rev,layout,a)
        self.assertEqual(result['reason'],'undeclared_cylindrical_slide_would_change')
        self.assertNotIn('plan_arguments',result)

    def test_existing_stop_on_branch_leaves_no_second_repair(self):
        s = shared()
        s['mates'].append(mate(901,'coupler','joint','planar_normal'))
        rev, layout, a = evaluate(s)
        row, = a['axial_locations']
        self.assertEqual(row['effective_rank'],5)
        self.assertIsNone(axial_repair.recommend(s,rev,layout,a))

    def test_travel_evidence_rejects_direct_and_indirect_stops(self):
        s = limited_slide()
        protected, = axial_repair.protected_slides(s)
        self.assertEqual(protected['limits_mm'],[0,24])
        self.assertFalse(protected['motion_verified'])
        for left,right,kind in [('joint','lever','rigid'),('lever','joint','revolute'),('coupler','joint','revolute')]:
            with self.assertRaisesRegex(assembly_connections.ConnectionPlanningError,'active_axial_stroke_requires_preservation'):
                assembly_connections.plan(s,[dict(component_a=left,component_b=right,kind=kind)])

    def test_limit_requires_matching_healthy_native_axes_and_instance(self):
        for change in ('unrelated','skew','zero','suppressed','invalid','unknown'):
            s=limited_slide()
            m=s['mates'][-1]
            limit=s['nonlinear_constraints'][0]
            if change=='unrelated':limit['components'][1]='frame'
            if change=='skew':m['entities'][0]['geometry']['axis_global']=[1,0,0]
            if change=='zero':limit['maximum_distance_m']=0
            if change=='suppressed':m['suppressed']=True
            if change=='invalid':limit['maximum_distance_m']=float('nan')
            if change=='unknown':limit['status']='definition_unavailable'
            self.assertEqual(axial_repair.protected_slides(s),[],change)
    def test_healthy_single_double_and_open_end(self):
        for missing in ([], [1], [1, 2], [0]):
            with self.subTest(missing=missing):
                s = chain(missing)
                original = copy.deepcopy(s)
                r = axial_repair.recommend(s, *evaluate(s))
                self.assertEqual(s, original)
                if not missing:
                    self.assertIsNone(r)
                elif missing == [0]:
                    self.assertEqual(r['reason'], 'end_joint_may_allow_sliding')
                    self.assertNotIn('plan_arguments', r)
                else:
                    self.assertEqual(r['status'], 'conditional_preview_available')
                    self.assertEqual(r['expected_added_mates'], len(missing))
                    self.assertEqual(r['retained_joint_spaces'], 4-len(missing))
                    self.assertEqual({row['concentric_ids'][0] for row in r['actions']}, {700+i for i in missing})
                    self.assertFalse(r['native_verified'] or r['write_dispatched'] or r['design_intent_proven'])
                    self.assertTrue(all(g['kind']=='revolute' for g in r['plan_arguments']['connection_intent']))

    def test_similar_hinge_is_optional_and_does_not_replace_joint_evidence(self):
        s = chain([1])
        rev, layout, a = evaluate(s)
        plan = axial_repair.recommend(s, rev, layout, a)
        peer = plan['actions'][0]['similar_hinge_evidence_only']
        self.assertEqual(set(peer['mate_ids']), {703,903})
        next(m for m in s['mates'] if m['native_feature_id']==703)['entities'][0]['geometry']['cylinder_radius_m'] = .004
        changed = axial_repair.recommend(s, *evaluate(s))
        self.assertNotIn('similar_hinge_evidence_only', changed['actions'][0])
        self.assertEqual(changed['plan_arguments'], plan['plan_arguments'])
        s['mates'] = [m for m in s['mates'] if m['native_feature_id'] != 701]
        self.assertIsNone(axial_repair.recommend(s, *evaluate(s)))

    def test_retained_motion_conflict_cannot_produce_tool_arguments(self):
        s = chain([1])
        rev, layout, a = evaluate(s)
        with patch.object(assembly_connections, 'plan', side_effect=ValueError('existing_constraints_conflict_with_declared_motion')) as planner:
            answer = axial_repair.recommend(s, rev, layout, a)
        self.assertEqual(len(planner.call_args.kwargs['preserved_goals']), 3)
        self.assertNotIn('plan_arguments', answer)
        self.assertEqual(answer['status'], 'review_required')

    def test_indirect_support_effect_is_explicit_without_a_support_action(self):
        s = support_chain()
        args = evaluate(s)
        result = axial_repair.recommend(s, *args)
        effect, = result['indirect_support_effects']
        self.assertEqual((effect['before_rank'], effect['projected_rank']), (5,6))
        self.assertTrue(effect['requires_stationary_support_intent'])
        self.assertFalse(effect['separate_action'])
        self.assertIn('coupler / frame', result['instruction'])
        self.assertEqual(result['expected_added_mates'], 1)
        self.assertEqual(result['actions'][0]['concentric_ids'], [702])
        self.assertEqual(result, axial_repair.recommend(s, *args))

    def test_other_planners_can_project_a_support_slide_without_mutating_the_survey(self):
        s = support_chain()
        before = copy.deepcopy(s)
        review, layout, assessment = evaluate(s)
        result = axial_repair.recommend(s, review, layout, assessment)
        link, = [link for link in layout['links']
                 if {link['instance_a'], link['instance_b']} == {'coupler', 'frame'}]
        slides = [(link, 'coupler', 'frame')]
        goals = result['plan_arguments']['connection_intent']
        plan = assembly_connections.plan(s, goals)
        self.assertEqual(axial_repair._project_slides(s, slides, plan), result['indirect_support_effects'])
        self.assertEqual(axial_repair._project_slides(s, slides, {'goals': []}), [])
        self.assertEqual(s, before)

    def test_direct_guide_cannot_be_reclassified_as_support(self):
        s = support_chain()
        s['mates'].append(mate(15,'coupler','frame','planar_normal',axis=[1,0,0]))
        result = axial_repair.recommend(s, *evaluate(s))
        self.assertEqual(result['status'], 'review_required')
        self.assertEqual(result['reason'], 'proposed_batch_conflicts_with_previously_verified_goal')
        self.assertNotIn('plan_arguments', result)

    def test_no_partial_or_unsafe_batch(self):
        s = chain([1,2])
        rev, layout, a = evaluate(s)
        with patch.object(assembly_connections, 'plan', return_value=dict(status='plan_ready', actions=[], goals=[])):
            self.assertEqual(axial_repair.recommend(s, rev, layout, a)['reason'], 'shared_or_unresolved_coordinates')
        for field in ('suppressed_mates','mate_health_issues'):
            self.assertNotIn('plan_arguments', axial_repair.recommend(s, dict(rev, **{field:[1]}), layout, a))
        a['candidate_search']['all_pair_ranges_read'] = False
        self.assertNotIn('plan_arguments', axial_repair.recommend(s, rev, layout, a))
