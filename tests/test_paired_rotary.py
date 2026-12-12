import copy
import math
import unittest
from sw_mcp.conversation import paired_rotary as pair, core


class PairedCycleTests(unittest.TestCase):
    def setUp(self):
        self.request={'schema':'clashmate-paired-rotary-v1','ground':'base','swing_deg':30,
                      'branches':[dict(moving='arm'+k,reference='case'+k,outputs=['wing'+k]) for k in '12']}
        names=['base','arm1','arm2','case1','case2','wing1','wing2']
        def pose(a):
            x,y=math.cos(a),math.sin(a)
            return [x,y,0,-y,x,0,0,0,1,.01*x,.01*y,0,1,0,0,0]
        self.survey={'inventory_complete':True,'nonlinear_constraints':[],
                     'components':[dict(instance=n,component_id=n,fixed_component=n=='base',transform=pose(0)) for n in names],
                     'mates':[dict(type=1,warning=False,error=0,suppressed=False,rotation_lock_observation={'locked':False},
                        entities=[dict(instance='case'+k),dict(instance='arm'+k,geometry=dict(instance='arm'+k,
                            component_id='arm'+k,kind='cylindrical_axis',entity_id='entity_'+k*24,axis_global=[0,0,1],
                            reference_point_global_m=[0,0,0],area_m2=.01,cylinder_radius_m=.002))]) for k in '12']}
        self.recipe=pair.bind(self.request,self.survey,{})
        self.frames=[]
        for i in range(31):
            a=self.recipe['drives'][0]['radians'][2*i]
            self.frames.append(dict(time_s=i/15,pairs_mm3={'old':1.0},
                                poses={n:pose(0 if n=='base' or n.startswith('case') else a if n.endswith('1') else -a)
                                       for n in names}))

    def result(self):
        return pair.audit(self.request,self.recipe,self.frames,{'old':1.})[0]

    def test_opposite_commands_and_outputs(self):
        self.assertTrue(self.result()['declared_scope_passed'])
        self.assertFalse(self.result()['single_mechanical_input'])

    def test_wrong_output_axis_or_translation(self):
        self.frames[15]['poses']['wing1'][9]+=.00006
        self.assertFalse(self.result()['declared_scope_passed'])

    def test_motion_on_one_side_only(self):
        self.frames[15]['poses']['wing2']=self.frames[0]['poses']['wing2']
        self.assertFalse(self.result()['declared_scope_passed'])

    def test_drifting_ground(self):
        self.frames[20]['poses']['base'][11]=.0001
        self.assertFalse(self.result()['declared_scope_passed'])

    def test_sampling_and_interference(self):
        self.frames[5]['pairs_mm3']['new']=.012
        self.assertEqual(self.result()['first_increases'][0]['frame'],5)
        self.assertFalse(self.result()['declared_scope_passed'])
        self.frames.pop()
        with self.assertRaises(core.StopBatch): self.result()

    def test_invalid_scope(self):
        for value in (True,0,46,float('nan')):
            with self.assertRaises(core.StopBatch):pair.validate_request(dict(self.request,swing_deg=value))
        extra=copy.deepcopy(self.request)
        extra['branches'][1]['outputs']=['arm1']
        with self.assertRaises(core.StopBatch):pair.validate_request(extra)
        self.survey['mates'][0]['rotation_lock_observation']['locked']=True
        with self.assertRaises(core.StopBatch):pair.bind(self.request,self.survey,{})

    def test_known_overlap_requires_explicit_bound_and_never_passes_clearance(self):
        self.request['kinematic_only_peak_limits_mm3']={'wing1|case1':1.3}
        self.frames[5]['pairs_mm3']['wing1|case1']=1.2
        def review():
            return pair.audit(self.request,self.recipe,self.frames,{'old':1.,'wing1|case1':1.})[0]
        self.assertFalse(self.result()['declared_scope_passed'])
        self.assertTrue(review()['declared_scope_passed'])
        self.assertFalse(review()['sampled_interference_passed'])
        self.assertTrue(review()['interference_warning'])
        self.frames[6]['pairs_mm3']['wing1|case1']=1.4
        self.assertFalse(review()['declared_scope_passed'])
        self.frames[6]['pairs_mm3']={'other':.02}
        self.assertFalse(review()['declared_scope_passed'])
