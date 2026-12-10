import math
import unittest

from sw_mcp.conversation import core, drive_replay


def transform(degrees=0, lift=0):
    angle=math.radians(degrees)
    c,s=math.cos(angle),math.sin(angle)
    return [c,s,0,-s,c,0,0,0,1,0,lift,0,1,0,0,0]


def fixture():
    names=['hip','ankle']; parts=['base','leg','foot',*names]
    directions=[4,-6]
    drives=[{'name':'CM_'+name,'moving':name,'reference':'base','entity':'entity_'+'b'*24,
             'reverse':False,'axis':[0,0,1],'point':[0,0,0],'radius':.001,'area':.00001,
             'radians':[math.radians(direction*i/60) for i in range(61)]} for name,direction in zip(names,directions)]
    frames=[]
    for i in range(31):
        configuration={'base':transform(),'foot':transform(lift=i/30000)}
        configuration.update({name:transform(direction*i/30) for name,direction in zip(names,directions)})
        frames.append({'time_s':i/15,'poses':configuration})
    return {'schema':'clashmate-rotary-replay-v1','native':{
        'source_files':{'A.SLDASM':'a'*64,'B.SLDPRT':'b'*64},'initial':{n:transform() for n in parts},
        'ground':'base','flexible':['leg'],'outputs':['foot'],'drives':drives},
        'baseline':[row['poses'].copy() for row in frames]}, frames


class MultiDriveReplayTests(unittest.TestCase):
    def test_full_grid_preserves_independent_drive_outputs(self):
        recipe,frames=fixture()
        result,rows=drive_replay.audit(recipe,frames)
        self.assertTrue(result['declared_scope_passed'])
        self.assertFalse(result['saved_native_study_recalculation_verified'])
        self.assertEqual(len(rows),31*5)

    def test_swapped_motor_or_an_off_path_output_fails(self):
        recipe,frames=fixture()
        frame=frames[-1]['poses']
        frame['hip'],frame['ankle']=frame['ankle'],frame['hip']
        frame['foot']=transform(lift=.01)
        result,_=drive_replay.audit(recipe,frames)
        self.assertFalse(result['declared_scope_passed'])
        self.assertAlmostEqual(result['max_joint_error_deg'],10)
        self.assertAlmostEqual(result['max_output_error_mm'],9)

    def test_refuses_unknown_drive_fields_and_non_native_grid(self):
        recipe,frames=fixture()
        frames[1]['time_s']=.1
        with self.assertRaisesRegex(core.StopBatch,'MULTI_DRIVE_REPLAY_UNVERIFIED'):
            drive_replay.audit(recipe,frames)
        recipe['native']['drives'][0]['overrides']=True
        with self.assertRaisesRegex(core.StopBatch,'MULTI_DRIVE_REPLAY_UNVERIFIED'):
            drive_replay.validate(recipe)
