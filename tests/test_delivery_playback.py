import hashlib
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from sw_mcp.conversation import core, delivery_playback as playback


class DeliveryPlaybackTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.files = {'02_播放成果/装配.SLDASM': b'assembly', '02_播放成果/爪.SLDPRT': b'part',
                      '01_复验输入/装配.SLDASM': b'source', '测量.csv': b'frame'}
        self.manifest = {name:hashlib.sha256(data).hexdigest() for name,data in self.files.items()}

    def stage(self):
        archive = self.root/'test.zip'
        with zipfile.ZipFile(archive,'w') as z:
            for name,data in self.files.items():
                z.writestr(name,data)
            z.writestr(playback.MANIFEST,json.dumps(self.manifest))
        return playback.stage_package(archive,self.root/'copy')

    def test_checks_all_files_copies_only_result(self):
        self.assertEqual(self.stage(),4)
        self.assertEqual({p.name:p.read_bytes() for p in (self.root/'copy').iterdir()},
                         {'装配.SLDASM':b'assembly','爪.SLDPRT':b'part'})

    def test_changed_table_or_input_cannot_pass(self):
        self.files['测量.csv'] = b'changed'
        with self.assertRaisesRegex(core.StopBatch, 'PLAYBACK_FILE_HASH_MISMATCH.*测量.csv'):
            self.stage()

    def test_missing_part_identified(self):
        del self.files['02_播放成果/爪.SLDPRT']
        with self.assertRaisesRegex(core.StopBatch, 'PLAYBACK_FILE_MISSING.*爪.SLDPRT'):
            self.stage()

    def test_unlisted_cad_rejected(self):
        self.files['02_播放成果/额外.SLDPRT'] = b'extra'
        with self.assertRaisesRegex(core.StopBatch,'PLAYBACK_MANIFEST_INVALID'):
            self.stage()

    def test_refuses_unsafe_names(self):
        for name in ('../model','/model','a/../b','AUX.txt','input\\part','drive:c','f./part'):
            with self.subTest(name=name), self.assertRaises(core.StopBatch):
                playback.relative(name)

    def test_live_unconfirmed_instance_blocks_new_playback(self):
        import os
        record = {'cad':playback.observe(os.getpid()), 'directory':str(self.root)}
        core.write(self.root/'playback-pending.json',record)
        with self.assertRaisesRegex(core.StopBatch,'PLAYBACK_EXIT_UNCONFIRMED'):
            playback.require_previous_exit(self.root)
