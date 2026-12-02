import asyncio
import tempfile
import unittest
from pathlib import Path

import motion_server as server
from sw_mcp.conversation.source_backup import backup_folder


class RadialSlotRequestTests(unittest.TestCase):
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
