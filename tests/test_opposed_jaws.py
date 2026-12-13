import copy
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from sw_mcp.conversation import core, opposed_jaws as jaws, task_views


def example():
    parts={}
    mates=[]
    def pair(u,v,x,y,slide=False,axial=False):
        refs=[]
        for k in [u,v]:
            parts[k]=dict(component_id=k,instance='item-'+k,fixed_component=k=='frame',
                          subassembly=False,suppressed=False,speedpak=False,loaded=True)
            refs.append(dict(component_id=k,instance=parts[k]['instance'],reference_kind='edge',
                       geometry=dict(component_id=k,kind='circular_edge',circle_radius_m=.002,
                                     full_circle=True,native_reference_roundtrip_verified=True,
                                     reference_point_global_m=[x*.001,y*.001,0.],
                                     axis_global=[1.,0.,0.] if slide or axial else [0.,0.,1.])))
        mates.append(dict(type=int(slide),entities=refs,error=0,warning=False,suppressed=False,
                          rotation_lock_observation={'locked':False}))
    pair('frame','rod',0,0,True)
    pair('rod','slider',10,0,axial=True)
    for direction,key in [(1,'A'),(-1,'B')]:
        pair('slider',key+'link',10,direction*15)
        pair(key+'arm',key+'link',20,direction*15)
        pair('frame',key+'arm',20,direction*25)
        pair(key+'arm',key+'out',40,direction*35)
        pair(key+'out',key+'support',55,direction*30)
        pair(key+'support','frame',35,direction*20)
    return dict(components=list(parts.values()),mates=mates)


def with_root():
    data=example()
    other=copy.deepcopy(data['mates'][0]['entities'][0])
    root=dict(component_id='root',reference_owner_scope='assembly_root',reference_kind='null',
              reference_type_name='swSelEDGES',unresolved_root_edge_hint=dict(
                  source='IMateEntity2.EntityParams',point_m=[0,0,0],axis=[1,0,0],radius_m=.002,
                  identity_proven=False,usable_for_writes=False))
    data['mates'].append(dict(name='example',native_feature_id=31,type=0,entities=[root,other],
                               suppressed=False,warning=False,error=0))
    return data


class JawReview(unittest.TestCase):
    def test_detect_unnamed_reflected_linkages(self):
        data=example()
        result=jaws.offer(data)
        self.assertEqual(result['outputs'],['item-Aout','item-Bout'])
        self.assertEqual(result['closing_direction_hint'],[-1,0,0])
        data['components'].reverse()
        data['mates'].reverse()
        for m in data['mates']:
            m['entities'].reverse()
        self.assertEqual(jaws.offer(data),result)

    def test_only_diagnostic_fixed_root(self):
        offer=jaws.offer(with_root())
        self.assertFalse(offer['mate_writes_allowed_by_hint'])
        self.assertFalse(offer['unverified_root_references'][0]['reference_identity_verified'])
        self.assertEqual(offer['prepare_arguments']['moving_component_hint'],'item-rod')
        self.assertEqual(offer['plan_arguments'],{'candidate_id':'opposed-jaws'})

    def test_malformed_observation_does_not_break_ordinary_motion(self):
        for value in (None,{},True,[],{'components':[None]}):
            self.assertIsNone(jaws.offer(value))
        for value in (None,float('nan'),0,-1):
            data=example()
            data['mates'][0]['entities'][1]['geometry']['circle_radius_m']=value
            self.assertIsNone(jaws.offer(data))

    def test_both_tips_and_interference_determine_retention(self):
        data=example()
        spec=jaws.recommend(data)
        card=dict(scope='trial',topology=spec,stroke_mm=.5,minimum_gap_reduction_mm=.1,
                  tip_local_points_m={'a':[],'b':[]})
        plan=dict(aperture_validation=card,direction_binding={'native_reverse_direction':False})
        for reduction,clash,keep in [(1,False,True),(1,True,False),(.01,False,False)]:
            finishes=[]
            def call(op,**params):
                if op=='_run_aperture_cycle':
                    return {'Study':'trial','run_id':params['run_id']}
                self.assertEqual(op,'_finish_aperture_cycle')
                finishes.append(params['keep'])
                return {'saved':params['keep'],'sha256':'digest'}
            rows=[]
            for i in range(41):
                progress=min(i,40-i)/20
                gap=5-reduction*progress
                rows.append(dict(frame=i,time_s=i/10,input_mm=progress/2,gaps_mm=[gap],
                                 tip_radii_mm={'a':gap/2,'b':gap/2},interferences_mm3={'a|b':1} if clash and i==15 else {}))
            with tempfile.TemporaryDirectory() as tmp, patch('sw_mcp.conversation.aperture.samples',return_value=(rows,{'x|y':2})):
                session=SimpleNamespace(motion_inspection=data,call=call,model='test',folder=Path(tmp),state=lambda *args:None)
                result=jaws.run(session,plan,dict(component_id='rod',entity_id='edge'),dict(component_id='frame'))
                self.assertEqual(finishes,[keep])
                self.assertIs(result['declared_scope_passed'],keep)
                self.assertFalse(result['interference_free_certified'])
                self.assertEqual(result['opposed_output_review']['kinematics_passed'],reduction>=.1)

    def test_unknown_identity_or_geometry_stops_hint(self):
        for change in [{'axis':[0,0,1]}, {'point_m':[0,0,.02]}, {'radius_m':.004},
                       {'usable_for_writes':True}, {'source':'guess'}]:
            data=with_root()
            data['mates'][-1]['entities'][0]['unresolved_root_edge_hint'].update(change)
            self.assertIsNone(jaws.offer(data))
        data=with_root()
        data['mates'][-1]['entities'][1]=data['mates'][0]['entities'][1]
        self.assertIsNone(jaws.offer(data))

    def test_incomplete_branch_or_unhealthy_joint_never_guessed(self):
        for i in range(len(example()['mates'])):
            data=example()
            del data['mates'][i]
            self.assertIsNone(jaws.recommend(data))
        for change in [{'suppressed':True},{'warning':True},{'error':1},
                       {'rotation_lock_observation':{'locked':True}}]:
            data=example()
            data['mates'][0].update(change)
            self.assertIsNone(jaws.recommend(data))

    def test_pin_discontinuity_is_rejected(self):
        data=example()
        spec=jaws.recommend(data)
        initial={c['instance']:[1,0,0,0,1,0,0,0,1,0,0,0] for c in data['components']}
        card=dict(topology=spec,tip_local_points_m={'item-Aout':[.05,.01,0],'item-Bout':[.05,-.01,0]})
        self.assertEqual(jaws.measure(initial,initial,card)[0],[20])
        for name in ('item-Alink','item-Barm','item-Asupport','item-Bout'):
            moved=copy.deepcopy(initial)
            moved[name][9]=.00006
            with self.assertRaises(core.StopBatch):
                jaws.measure(moved,initial,card)

    def test_output_does_not_override_failed_clearance(self):
        verdict=task_views.conclusions(dict(verification=dict(declared_scope_passed=False,
                  opposed_output_review=dict(kinematics_passed=True))))
        self.assertEqual(verdict['mechanism_output_validation'],'pass')
        self.assertEqual(verdict['declared_scope_validation'],'fail')
