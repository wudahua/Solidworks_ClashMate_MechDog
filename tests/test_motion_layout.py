"""The no-edit route uses current constraints, never part names or a larger write budget."""
import copy
import unittest

from sw_mcp import assembly_overview, motion_layout
from tests.test_assembly_constraints import component, mate
from tests.test_assembly_connections import survey


def pivot():
    return survey([mate(1,'moving','body','cylindrical_axis'),mate(2,'moving','body','planar_normal')])


def trial(s, **overrides):
    a=dict(accounting_complete=True,candidate_search={'all_pair_ranges_read':True},
           proposal_review_issues=[{'reason':'automatic_goal_budget_exceeded'}])
    a.update(overrides)
    return motion_layout.route(assembly_overview.recommend(s),a,dict(complete=True))


class LayoutTests(unittest.TestCase):
    def test_loop_needs_input_choice_unless_unique_shared_axis(self):
        s=survey()
        s['components']+=[component('z'),component('m')]
        for a,b,x,y in [('body','moving',0,0),('moving','m',1,1),('m','z',3,1),('z','body',4,0)]:
            for k in ('cylindrical_axis','planar_normal'):
                s['mates'].append(mate(len(s['mates'])+1,a,b,k,point=[x*.01,y*.01,0]))
        layout=assembly_overview.recommend(s)['motion_layout']
        self.assertEqual(layout['summary']['review_reasons'],['choose_input_group'])
        self.assertIsNone(trial(s))
        s['components'].append(component('f'))
        s['mates'].extend([mate(9,'f','moving','lock'),mate(10,'body','f','cylindrical_axis'),
                           mate(11,'body','f','planar_normal')])
        self.assertEqual(trial(s)['basis'],'shared_coaxial_pivots_in_one_moving_group')
        rows=assembly_overview.recommend(s)['motion_layout']['members']
        self.assertEqual({x['instance']:x['moving_path_steps'] for x in rows},
                         {'body':None,'moving':0,'f':0,'m':1,'z':2})
        s['components'].append(component('a'))
        s['mates'].extend([mate(12,'a','z','lock'),mate(13,'body','a','cylindrical_axis',point=[.04,0,0]),
                           mate(14,'body','a','planar_normal')])
        self.assertIsNone(trial(s))

    def test_existing_rotary_keeps_native_owners_and_no_authority(self):
        s=pivot()
        s['components'][1]['instance']='anonymous slider'
        before=copy.deepcopy(s)
        info=trial(s)
        self.assertEqual(s,before)
        self.assertEqual((info['motion'],info['moving_component_hint'],info['reference_component_hint']),
                         ('rotary','anonymous slider','body'))
        self.assertFalse(info['confirmation_token_created'])
        self.assertFalse(info['native_preview_completed'])
        self.assertEqual(info['mate_writes'],0)

    def test_shared_group_preserves_physical_pivot_and_is_stable_to_order(self):
        s=pivot()
        s['components'].extend([component('c'),component('attachment')])
        s['mates'].extend([mate(3,'c','moving','lock'),mate(4,'attachment','c','lock'),
                           mate(5,'body','c','cylindrical_axis'),mate(6,'body','c','planar_normal')])
        first=trial(s)
        self.assertEqual(first['moving_component_hint'],'c')
        s['components'].reverse()
        s['mates'].reverse()
        self.assertEqual(first['moving_component_hint'],trial(s)['moving_component_hint'])
        layout=assembly_overview.recommend(s)['motion_layout']
        self.assertEqual(layout['summary']['body_count'],2)
        self.assertEqual(len(layout['members']),4)
        self.assertEqual(len(layout['links']),2)

    def test_prismatic_and_underconstrained(self):
        s=survey([mate(1,'moving','body','planar_normal',[1,0,0]),
                  mate(2,'moving','body','planar_normal',[0,1,0])])
        self.assertEqual(trial(s)['motion'],'linear')
        s['mates'].pop()
        self.assertIsNone(trial(s))

    def test_unresolved_candidates_and_writes_block_offer(self):
        for values in [dict(expected_added_mates=1),dict(candidate_search={}),
                       dict(mechanical_question_groups=[{}]),dict(unresolved_connection_candidates=[{}]),
                       dict(accounting_complete=False),dict(proposal_review_issues=[dict(reason='unknown')])]:
            with self.subTest(values=values):
                self.assertIsNone(trial(pivot(),**values))

    def test_incomplete_reference_and_grounding_counterexamples(self):
        for reason in ('inactive','unhealthy','missing','multi','unclassified','fixed','unfixed','duplicate','conflict','pattern'):
            s=pivot()
            if reason=='inactive':s['mates'][1]['suppressed']=True
            if reason=='unhealthy':s['mates'][0]['warning']=True
            if reason=='missing':s['mates'].pop()
            if reason=='multi':
                s['components'].append(component('other'))
                s['mates'] += [mate(3,'other','body','cylindrical_axis'),mate(4,'other','body','planar_normal')]
            if reason=='unclassified':s['mates'].append(mate(3,'moving','body','lock',t=999))
            if reason=='fixed':s['components'][1]['fixed_component']=True
            if reason=='unfixed':s['components'][0]['fixed_component']=False
            if reason=='duplicate':s['components'][0]['instance']='MOVING'
            if reason=='conflict':s['components'][1]['constraint_state']={'fully_constrained':True}
            if reason=='pattern':s['structural_relations']={'feature_inventory_truncated':True}
            with self.subTest(reason=reason):self.assertIsNone(trial(s))
