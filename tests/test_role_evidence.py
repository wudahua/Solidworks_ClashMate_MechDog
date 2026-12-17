"""Task-independent, non-writing evidence for support, hosts and repeated branches."""
import copy
import unittest
from unittest.mock import patch

from sw_mcp import assembly_overview, motion_layout
from sw_mcp.conversation import mounting_hosts
from tests.test_assembly_constraints import component, mate
from tests.test_jaw_cycle import fixture


def inventory():
    survey,_=fixture()
    survey['inventory_complete']=True
    for part in survey['components']:
        part.update(geometry_complete=True,fixed_component=True)
    return survey


class HostEvidenceTests(unittest.TestCase):
    def test_hosts_inferred_without_group_or_release_hints(self):
        survey=inventory()
        before=copy.deepcopy(survey)
        found=mounting_hosts.observe(survey)
        self.assertEqual(before,survey)
        self.assertEqual(found['summary']['observed_matches'],2)
        self.assertEqual([(r['attachment'],r['host']) for r in found['rows']],[('C','A'),('D','B')])
        self.assertTrue(all(not r['native_write_reference'] and not r['design_intent_proven'] for r in found['rows']))
        survey['components'].reverse()
        for c in survey['components']:
            c['cylinders'].reverse()
        self.assertEqual([(r['attachment'],r['host']) for r in mounting_hosts.observe(survey)['rows']],[('C','A'),('D','B')])

    def test_ambiguous_hosts_kept_instead_of_file_order(self):
        survey=inventory()
        other=copy.deepcopy(survey['components'][0])
        other.update(component_id='Q',instance='Q')
        for cylinder in other['cylinders']:
            cylinder['component_id']='Q'
        survey['components'].append(other)
        proof=mounting_hosts.observe(survey)
        self.assertEqual(proof['summary']['ambiguous'],1)
        self.assertEqual({r['host'] for r in proof['rows'] if r['status']=='ambiguous'},{'A','Q'})

    def test_unmatched_and_incomplete_are_distinct(self):
        survey=inventory()
        survey['components'][0]['cylinders'].pop()
        self.assertEqual(mounting_hosts.observe(survey)['summary']['unmatched'],1)
        survey['components'][0]['geometry_complete']=False
        proof=mounting_hosts.observe(survey)
        self.assertEqual(proof['summary']['observed_matches'],0)
        self.assertEqual(proof['summary']['incomplete'],2)
        self.assertFalse(proof['summary']['observed_search_complete'])

    def test_bound_analytic_inventory_and_owner_mismatch(self):
        survey=inventory()
        rows=[]
        for part in survey['components']:
            for i,face in enumerate(part.pop('cylinders')):
                rows.append(dict(face,kind='cylindrical_axis',instance=part['instance'],
                                 reference_owner_instance=part['instance'],reference_index=i))
            part['geometry_complete']=False
        data=dict(analytic_geometry_complete=True,rows=rows)
        self.assertEqual(mounting_hosts.observe(survey,data)['summary']['observed_matches'],2)
        rows[-1]['reference_owner_instance']='different'
        summary=mounting_hosts.observe(survey,data)['summary']
        self.assertEqual(summary['invalid_observations'],1)
        self.assertEqual(summary['observed_matches'],0)

    def test_search_budget_discards_partial_matches(self):
        with patch.object(mounting_hosts,'MAX_COMPARISONS',40):
            proof=mounting_hosts.observe(inventory())
        self.assertTrue(proof['summary']['budget_exhausted'])
        self.assertFalse(proof['summary']['observed_search_complete'])
        self.assertFalse(proof['rows'])

    def test_no_suggestions_for_wrong_scope(self):
        survey=inventory()
        self.assertIsNone(mounting_hosts.observe(dict(survey,inventory_complete=False)))
        self.assertIsNone(mounting_hosts.observe(dict(survey,mates=[{}])))
        survey['components'][0]['parent_component_id']='B'
        self.assertIsNone(mounting_hosts.observe(survey))


class RoleTests(unittest.TestCase):
    def test_all_fixed_without_connections_has_no_support_assignment(self):
        survey=dict(inventory_complete=True,components=[component(i,True) for i in 'abc'],mates=[])
        layout=assembly_overview.recommend(survey)['motion_layout']
        self.assertEqual(layout['summary']['support_count'],0)
        self.assertEqual(layout['summary']['fixed_only_member_count'],3)
        self.assertTrue(all(m['native_fixed'] and m['role']=='review_required' for m in layout['members']))
        self.assertNotIn('preferred_input',layout['summary'])

    def test_ground_equations_only_offer_a_candidate(self):
        lock=mate(1,'a','world','lock')
        lock['entities'][1].update(reference_owner_scope='assembly_root',root_reference_verified=True)
        survey=dict(inventory_complete=True,components=[component('a'),component('b')],mates=[lock])
        layout=assembly_overview.recommend(survey)['motion_layout']
        self.assertEqual(layout['summary']['root_support_candidate_count'],1)
        self.assertEqual(layout['summary']['support_count'],0)
        self.assertNotIn('preferred_input',layout['summary'])
        lock['entities'][1]['root_reference_verified']=False
        self.assertEqual(assembly_overview.recommend(survey)['motion_layout']['summary']['root_support_candidate_count'],0)

    @staticmethod
    def branch_paths(extra=(),different=False):
        edges=[dict(group_a=a,group_b=b,kind='prismatic' if different and a==3 else 'revolute')
               for a,b in [(1,0),(1,2),(2,3),(2,4),(3,0),(4,0),*extra]]
        return motion_layout.repeated_paths(edges,{0},{1:0,2:1,3:2,4:2})

    def test_equal_joint_sequences_are_not_proof_of_symmetry(self):
        branches=self.branch_paths()
        self.assertEqual([b['group_path'] for b in branches],[[2,3,0],[2,4,0]])
        self.assertTrue(all(not b['geometry_symmetry_proven'] and not b['motion_verified'] for b in branches))

    def test_unlike_paths_parallel_reference_or_cross_link(self):
        self.assertEqual(self.branch_paths(different=True),[])
        self.assertEqual(self.branch_paths([(2,3)]),[])
        self.assertEqual(self.branch_paths([(3,4)]),[])
