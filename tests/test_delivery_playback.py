import hashlib
import os
import json
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch

from sw_mcp.conversation import core, delivery_playback as playback


class DeliveryPlaybackTests(unittest.TestCase):
    @unittest.skipUnless(os.name=='nt','Windows .NET Framework compiler required')
    def test_native_indirect_part_coverage(self):
        source=r'''
using System;
using System.Collections.Generic;
class Test {
    static void Main(){
        var inputs=new[]{"sub.sldasm","root.SLDASM","part.sldprt"};
        if(PlaybackParts.SelectRoot(inputs,"root.SLDASM")!=inputs[1])throw new Exception("root");
        foreach(string name in new[]{null,"part.sldprt","../root.SLDASM","absent.sldasm"}){
            try{PlaybackParts.SelectRoot(inputs,name);}catch(Exception ex){
                if(ex.Message=="PLAYBACK_ROOT_ASSEMBLY_INVALID")continue;
                throw;
            }
            throw new Exception("ambiguous assembly");
        }
        var graph=new Dictionary<string,string[]>{
            {"a",new[]{"b"}},{"b",new[]{"c"}},{"c",new[]{"a"}}};
        var loaded=new[]{"main","a","b","c"};
        var parts=new[]{"a","b","c"};
        Func<string[],string[],Dictionary<string,string>> check=(direct,docs)=>
            PlaybackParts.Check("main",parts,direct,docs,path=>graph[path]);
        var ok=check(new[]{"a"},loaded);
        if(ok.Count!=2||ok["b"]!="a"||ok["c"]!="b")throw new Exception("witness");
        if(check(parts,loaded).Count!=0)throw new Exception("direct");
        Action<string[],string[]> reject=(direct,docs)=>{
            try{check(direct,docs);}catch(Exception ex){
                if(ex.Message.StartsWith("PLAYBACK_REFERENCE_SET_MISMATCH"))return;
                throw;
            }
            throw new Exception("invalid scope accepted");
        };
        reject(new[]{"a"},new[]{"main","a","b"});
        reject(new[]{"a"},new[]{"main","a","b","c","outside"});
        reject(new[]{"outside"},loaded);
        graph["a"]=new[]{"outside"};reject(new[]{"a"},loaded);
        graph["a"]=new string[0];reject(new[]{"a"},loaded);
    }
}'''
        src=self.root/'test.cs'
        src.write_text(source,encoding='utf-8')
        exe=self.root/'check.exe'
        csc=Path(os.environ['WINDIR'])/'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
        subprocess.run([csc,'/nologo','/out:'+str(exe),src,
            Path(__file__).resolve().parents[1]/'executor/PlaybackParts.cs'],check=True)
        subprocess.run([exe],check=True)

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

    def test_multi_assembly_requires_verified_root(self):
        child='02_播放成果/子装配.SLDASM'
        self.files[child]=b'child'
        self.manifest[child]=hashlib.sha256(b'child').hexdigest()
        with self.assertRaisesRegex(core.StopBatch,'PLAYBACK_MANIFEST_INVALID'):
            self.stage()
        self.files[playback.ROOT_ENTRY]='装配.SLDASM\r\n'.encode('utf-8-sig')
        self.manifest[playback.ROOT_ENTRY]=hashlib.sha256(self.files[playback.ROOT_ENTRY]).hexdigest()
        self.assertEqual(self.stage(),6)
        roots=[]
        playback.stage_package(self.root/'test.zip',self.root/'checked',roots=roots)
        self.assertEqual(roots,['装配.SLDASM'])
        self.assertEqual(len(list((self.root/'checked').iterdir())),3)

    def test_root_must_be_in_verified_result(self):
        self.files[playback.ROOT_ENTRY]=b'../alias.sldasm'
        self.manifest[playback.ROOT_ENTRY]=hashlib.sha256(self.files[playback.ROOT_ENTRY]).hexdigest()
        with self.assertRaisesRegex(core.StopBatch,'PLAYBACK_MANIFEST_INVALID'):
            self.stage()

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
        with self.assertRaisesRegex(core.StopBatch,'PLAYBACK_EXIT_UNCONFIRMED') as refused:
            playback.require_previous_exit(self.root)
        self.assertEqual(refused.exception.diagnostics['reason'],'previous_instance_pending')

    def playback_output(self):
        frames = self.root/'frames'
        frames.mkdir()
        frame = bytearray.fromhex('47494638396101000100800000000000ffffff2c00000000010001000002024401003b')
        (frames/'0000.gif').write_bytes(frame)
        frame[13] = 255
        (frames/'0001.gif').write_bytes(frame)
        pending = self.root/'playback-pending.json'
        pending.touch()
        return pending, {'study_name':'Aperture','frames':2,'duration_s':0.1,'recalculated':False}

    def test_nonzero_native_exit_keeps_animation_and_releases_pending(self):
        pending, rendered = self.playback_output()
        process = Mock(pid=23524)
        process.poll.return_value = 1
        response = {'result':{'rendered':rendered,'rejection':None,'exit':{'exit_requested':True}}}
        with patch.object(core,'control',return_value=response):
            result = playback.collect_playback(self.root,process,self.root,pending,35)
        self.assertEqual(result['playback_status'],'complete')
        self.assertEqual(result['cleanup_status'],'abnormal_exit')
        self.assertEqual(result['warning']['code'],'PLAYBACK_NATIVE_EXIT_NONZERO')
        self.assertEqual(result['native_exit_code'],1)
        self.assertFalse(pending.exists())
        self.assertEqual(core.read(self.root/'回放结果.json'),result)
        self.assertEqual(core.digest(result['animation_path']),result['animation_sha256'])

    def test_helper_timeout_with_completed_render_preserves_animation_and_pending(self):
        pending, rendered = self.playback_output()
        core.write(self.root/'saved-study-rendered.json',rendered)
        process = Mock(pid=23524)
        process.poll.return_value = None
        with patch.object(core,'control',side_effect=core.StopBatch('CONTROL_PENDING_NO_TERMINATION')):
            result = playback.collect_playback(self.root,process,self.root,pending,35)
        self.assertEqual(result['playback_status'],'complete')
        self.assertEqual(result['cleanup_status'],'exit_unconfirmed')
        self.assertEqual(result['warning']['reason'],'control_result_unavailable')
        self.assertEqual(Path(result['frames_path']),self.root/'frames')
        self.assertTrue(pending.exists())

    def test_wait_timeout_keeps_pending_and_distinguishes_reason(self):
        pending, rendered = self.playback_output()
        process = Mock(pid=23524)
        process.wait.side_effect = subprocess.TimeoutExpired('cad',45)
        process.poll.return_value = None
        with patch.object(core,'control',return_value={'result':{'rendered':rendered}}):
            result = playback.collect_playback(self.root,process,self.root,pending,35)
        self.assertEqual(result['warning']['reason'],'cad_exit_wait_expired')
        self.assertTrue(Path(result['animation_path']).is_file())
        self.assertTrue(pending.exists())

    def test_without_completion_receipt_partial_frames_cannot_pass(self):
        pending, _ = self.playback_output()
        process = Mock(pid=23524)
        process.poll.return_value = None
        with patch.object(core,'control',side_effect=core.StopBatch('CONTROL_PENDING_NO_TERMINATION')):
            with self.assertRaisesRegex(core.StopBatch,'CONTROL_PENDING_NO_TERMINATION'):
                playback.collect_playback(self.root,process,self.root,pending,35)
        self.assertFalse((self.root/'运动回放.gif').exists())
        self.assertTrue(pending.exists())
