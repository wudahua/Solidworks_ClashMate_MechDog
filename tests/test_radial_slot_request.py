import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pydantic import ValidationError

import motion_server as server
from sw_mcp.conversation.core import StopBatch
from sw_mcp.conversation.source_backup import backup_folder


class RadialSlotRequestTests(unittest.TestCase):
    def test_scissor_survey_and_drive_are_distinct(self):
        self.assertEqual(server.ScissorLiftRequest(assembly_path='lift.SLDASM').platform,'')
        roles=dict(assembly_path='lift.SLDASM',platform='deck',base='frame',upper_mm=50)
        for changes in ({'up':[0,0,0]}, {'base':'deck'}, {'actuator_moving':'piston'}):
            with self.subTest(changes=changes),self.assertRaises(ValidationError):
                server.ScissorLiftRequest(**{**roles,**changes})
        with self.assertRaises(server.InputRefusal):
            asyncio.run(server.run_motion_study(study='existing',scissor_lift=server.ScissorLiftRequest(**roles)))

    def test_scissor_requires_independent_rigid_groups_and_unique_joint_sources(self):
        graph=dict(hinge_mates=['pivot'],rail_mates=['rail'],planar_components=['arm'],
                   rigid_followers={'brace':'arm'},hinge_axis=[0,1,0])
        self.assertEqual(server.ScissorRebuild(**graph).hinge_mates,['pivot'])
        for changes in ({'rigid_followers':{'brace':'arm','arm':'brace'}}, {'rail_mates':['pivot']},
                        {'hinge_axis':[0,2,0]}):
            with self.subTest(changes=changes),self.assertRaises(ValidationError):
                server.ScissorRebuild(**{**graph,**changes})

    def test_scissor_native_refusal_preserves_failure_reason_and_evidence(self):
        request=server.ScissorLiftRequest(assembly_path='lift.SLDASM',platform='deck',base='frame',upper_mm=50)
        with patch('sw_mcp.conversation.radial_cycle.solve',
                   side_effect=StopBatch('SCISSOR_CYCLE_UNVERIFIED','Unknown source joint: pivot',{'directory':'evidence'})):
            response=asyncio.run(server.run_motion_study(scissor_lift=request)).structured_content
        self.assertFalse(response['ok'])
        self.assertEqual(response['error']['code'],'SCISSOR_CYCLE_UNVERIFIED')
        self.assertIn('Unknown source joint',str(response))
        self.assertIn('evidence',str(response))

    def test_radial_branch_rejects_duplicate_roles_before_cad(self):
        request = server.RadialSlotRequest(assembly_path='assembly.SLDASM', pinion='gear',
            cam='wheel', support='support', rods=['rod1', 'rod1'])
        with self.assertRaises(server.InputRefusal):
            asyncio.run(server.run_motion_study(radial_slot_cycle=request))

    def test_radial_branch_rejects_mixed_regular_study(self):
        request = server.RadialSlotRequest(assembly_path='assembly.SLDASM', pinion='gear',
            cam='wheel', support='support', rods=['rod1','rod2'])
        with self.assertRaises(server.InputRefusal):
            asyncio.run(server.run_motion_study(study='existing',radial_slot_cycle=request))

    def test_backup_keeps_saved_siblings_and_omits_native_lock_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            source=root/'sample.SLDASM'
            source.write_bytes(b'assembly')
            (root/'part.SLDPRT').write_bytes(b'part')
            (root/'~$part.SLDPRT').write_bytes(b'lock')
            result=backup_folder(source,root/'backups')
            self.assertEqual(set(result['sha256']),{'sample.SLDASM','part.SLDPRT'})
            self.assertEqual(Path(result['assembly_path']).read_bytes(),source.read_bytes())
