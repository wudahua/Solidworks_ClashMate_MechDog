"""Host identity, real no-CAD scheduler roundtrip and old-install upgrade regression."""
import asyncio,hashlib,json,os,subprocess,sys,time,unittest,uuid,zipfile
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch
from sw_mcp.conversation import core,host_scheduler
from sw_mcp.conversation.owner_transport import OwnerClient,_recovery_route,fingerprint
from sw_mcp.conversation.frontend import transport_refusal,attach
from sw_mcp.validation import StrictMCPServer
from sw_mcp.errors import operational_error,NATIVE_ACTION_CLASSES
from scripts import upgrade as upgrader
from scripts.verify_release import validate_manifest,ReleasePathPolicyError
from test_alpha5 import contents

ROOT=Path(__file__).resolve().parents[1]
def folder():
    p=ROOT/'runs/host-contract-tests'/uuid.uuid4().hex[:8];p.mkdir(parents=True);return p

@unittest.skipUnless(os.name=='nt','Windows principal/Scheduler contract')
class PrincipalAndSchedulerTests(unittest.TestCase):
    def test_normalized_principal_fallback_and_strict_negative_cases_in_PS51(self):
        p=folder();helper=ROOT/'sw_mcp/conversation/host_contract.ps1'
        script=p/'cases.ps1'
        script.write_text(". '"+str(helper).replace("'","''")+"'\n"+r'''
$ErrorActionPreference='Stop'
$good='S-1-5-21-1-2-3-500';$other='S-1-5-21-1-2-3-501'
function Xml($id){return '<Task xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task"><Principals><Principal id="p"><UserId>'+$id+'</UserId></Principal></Principals></Task>'}
$fail={param($n) throw 'simulated account lookup failure'}
$local={param($n) if($n -ieq 'HOST\Administrator'){return $good};throw 'isolated name fails'}
$different={param($n) if($n -like 'HOST\*'){return $good};return $other}
$wrong={param($n) return $other}
$rows=@()
$rows+=Resolve-HostPrincipal 'Administrator' (Xml $good) $good $fail 'HOST'
$rows+=Resolve-HostPrincipal $good '' $good $fail 'HOST'
$rows+=Resolve-HostPrincipal 'Administrator' (Xml $other) $good $fail 'HOST'
$rows+=Resolve-HostPrincipal 'Administrator' (Xml 'Administrator') $good $local 'HOST'
$rows+=Resolve-HostPrincipal 'host\administrator' '' $good $local 'HOST'
$rows+=Resolve-HostPrincipal 'Administrator' '' $good $different 'HOST'
$rows+=Resolve-HostPrincipal 'Administrator' '' $good $fail 'HOST'
$rows+=Resolve-HostPrincipal 'Administrator' '' $good $wrong 'HOST'
$rows+=Resolve-HostPrincipal 'Administrator' '<!DOCTYPE Task [<!ENTITY x "bad">]><Task/>' $good $fail 'HOST'
$rows+=Resolve-HostPrincipal $other (Xml $good) $good $fail 'HOST'
$rows | ConvertTo-Json -Depth 10
''',encoding='utf8',newline='\n')
        run=subprocess.run(['powershell.exe','-NoProfile','-ExecutionPolicy','Bypass','-File',str(script)],capture_output=True,timeout=25)
        self.assertEqual(run.returncode,0,run.stderr.decode('utf8',errors='replace'))
        rows=json.loads(run.stdout)
        self.assertEqual([r['status'] for r in rows],['verified','verified','mismatch','verified','verified','unverifiable','unverifiable','mismatch','unverifiable','mismatch'])
        self.assertEqual(rows[0]['source'],'definition_xml_sid');self.assertFalse(rows[0]['attempts'])
        self.assertEqual(rows[3]['resolved_sid'],rows[3]['expected_sid'])
        core.write(p/'result.json',{'no_CAD':True,'principal_cases':rows})

    def make_spec(self):
        p=folder();entry=p/'no_CAD_probe.py'
        entry.write_text("import argparse,json,os\nfrom pathlib import Path\np=argparse.ArgumentParser();p.add_argument('--work');p.add_argument('--generation');a=p.parse_args()\nPath(a.work,'probe.json').write_text(json.dumps({'generation':a.generation,'pid':os.getpid(),'CAD_calls':0}),encoding='utf8')\n",encoding='utf8',newline='\n')
        return p,host_scheduler.spec_for(p,entry=entry,testing=True)

    def test_real_register_query_idempotent_and_collision_refusal_without_CAD(self):
        p,spec=self.make_spec()
        try:
            first=host_scheduler.control(spec,'register');query=host_scheduler.control(spec,'query')
            again=host_scheduler.control(spec,'register')
            self.assertTrue(first['created']);self.assertFalse(again['created'])
            for value in (first,query,again):
                self.assertTrue(value['contract']['ok']);self.assertEqual(value['contract']['principal']['resolved_sid'],value['interactive_user_sid'])
                self.assertFalse(value['launch_attempted']);self.assertEqual(value['running_instances'],0)
            with self.assertRaises(core.StopBatch) as e:host_scheduler.control({**spec,'marker':'unrelated-marker'},'query')
            self.assertEqual(e.exception.code,'HOST_TASK_COLLISION')
            self.assertIn('description',e.exception.diagnostics['contract']['failed_checks'])
            core.write(p/'roundtrip.json',{'first':first,'query':query,'again':again,'CAD_calls':0})
        finally:
            host_scheduler.control(spec,'unregister')
            self.assertFalse(host_scheduler.control(spec,'query')['registered'])

    def test_real_interactive_register_run_query_and_exit_without_CAD(self):
        import ctypes
        session=ctypes.c_uint();self.assertTrue(ctypes.windll.kernel32.ProcessIdToSessionId(os.getpid(),ctypes.byref(session)))
        if session.value==0:self.skipTest('Session 0 CI cannot run interactive RunEx; register/query and pure contracts remain covered')
        p,spec=self.make_spec();generation=uuid.uuid4().hex
        try:
            host_scheduler.control(spec,'register');started=host_scheduler.control(spec,'run',generation)
            self.assertTrue(started['launch_confirmed'])
            deadline=time.monotonic()+20
            while not (p/'probe.json').exists() and time.monotonic()<deadline:time.sleep(.1)
            proof=core.read(p/'probe.json');self.assertEqual(proof['generation'],generation);self.assertEqual(proof['CAD_calls'],0)
            for _ in range(20):
                state=host_scheduler.control(spec,'query')
                if not state['running_instances']:break
                time.sleep(.1)
            self.assertEqual(state['running_instances'],0);self.assertEqual(state['last_task_result'],0)
            core.write(p/'run-result.json',{'run':started,'final_query':state,'proof':proof})
        finally:
            host_scheduler.control(spec,'unregister')
            self.assertFalse(host_scheduler.control(spec,'query')['registered'])

    def test_real_public_stdio_refusals_and_reconnect_without_CAD(self):
        import ctypes
        from dialogue_client import Client
        from sw_mcp.conversation.process_identity import same_process
        session=ctypes.c_uint();ctypes.windll.kernel32.ProcessIdToSessionId(os.getpid(),ctypes.byref(session))
        if session.value==0:self.skipTest('Session 0 cannot start the real interactive owner; pure and register/query tests still run')
        p=folder();work=p/'work';runtime=ROOT/'runs/hr';client=None;started=False
        mate={'model_id':'m','entity_a':'a','entity_b':'b','mate_type':'parallel'}
        cases=[('import_assembly',{'path':'relative.SLDASM'},'INVALID_ASSEMBLY_PATH'),
               ('import_assembly',{'path':str(p/'bad.SLDPRT')},'INVALID_ASSEMBLY_TYPE'),
               ('import_assembly',{'path':str(p/'missing.SLDASM')},'ASSEMBLY_FILE_UNAVAILABLE'),
               ('preview_mate',{**mate,'distance_mm':1},'INVALID_MATE_PARAMETERS'),
               ('preview_mate',{**mate,'maximum_translation_mm':10001},'INVALID_POSE_BUDGET'),
               ('reset_study_time',{'model_id':'m','study':'s','reset_output_fps':30},'INVALID_RESET_OPTIONS'),
               ('reset_study_time',{'model_id':'m','study':'s','create_new_model':True},'INVALID_RESET_OPTIONS'),
               ('preflight_motion',{'model_id':'m','checkpoint_id':'cp'},'CHECKPOINT_ID_MISUSED'),
               ('replay_motion_frame',{'run_id':'r','frame':0,'saved_image_only':True,'use_input_snapshot':True},'INCOMPATIBLE_REPLAY_OPTIONS'),
               ('apply_mate',{'plan_id':'p','confirmed':False},'CONFIRMATION_REQUIRED'),
               ('prepare_mechanism_task',{'assembly_path':str(p/'missing.SLDASM'),'duration_s':6},'INVALID_MOTION_PARAMETERS'),
               ('get_mechanism_task',{'task_id':'bad'},'INVALID_TASK_ID'),
               ('get_mechanism_task',{'task_id':'bad','collect_evidence':True},'INVALID_TASK_ID'),
               ('execute_mechanism_task',{'task_id':'a'*32,'plan_token':'p'},'TASK_NOT_IN_CURRENT_SERVER')]
        try:
            client=Client(ROOT,work,runtime,p/'stdio1')
            self.assertEqual(len(client.rpc('tools/list',{})['tools']),30)
            value=client.tool('get_mechanism_task');self.assertIsNone(value['active_task']);started=True
            owner=core.read(work/'owner.json');rows=[]
            for name,args,code in cases:
                result=client.rpc('tools/call',{'name':name,'arguments':args})['structuredContent']
                self.assertFalse(result['ok']);self.assertEqual(result['error']['code'],code)
                self.assertFalse(result['error']['diagnostics']['cad_dispatched'])
                status=result['error']['next_action']['options_status']
                self.assertEqual(status,{'CONFIRMATION_REQUIRED':'explicit_human_confirmation_required',
                    'TASK_NOT_IN_CURRENT_SERVER':'task_record_selection_required'}.get(code,'user_parameter_correction_required'))
                rows.append({'tool':name,'expected':code,'actual':result['error']['code'],'options_status':status})
            self.assertTrue(client.close());client=None
            client=Client(ROOT,work,runtime,p/'stdio2');self.assertIsNone(client.tool('get_mechanism_task')['active_task'])
            self.assertEqual(core.read(work/'owner.json')['identity'],owner['identity'])
            evidence=client.tool('get_mechanism_task',collect_evidence=True)
            core.write(p/'public-contract-result.json',{'cases':rows,'tools':30,'same_owner':True,'CAD_calls':0,'evidence':evidence})
        finally:
            if client:client.close()
            if started:
                OwnerClient(ROOT,work,runtime).call('shutdown_idle');identity=core.read(work/'owner.json')['identity']
                deadline=time.monotonic()+15
                while same_process(identity)['status']=='same' and time.monotonic()<deadline:time.sleep(.1)
                self.assertNotEqual(same_process(identity)['status'],'same')
                spec=host_scheduler.spec_for(work)
                for _ in range(20):
                    if not host_scheduler.control(spec,'query')['running_instances']:break
                    time.sleep(.1)
                host_scheduler.control(spec,'unregister')
                self.assertFalse(host_scheduler.control(spec,'query')['registered'])

class StartupAndDiagnosticsTests(unittest.TestCase):
    def test_previous_owner_finish_route_argument_boundaries(self):
        for method,args,kwargs,allowed in (
            ('finish',('task',),{},True), ('finish',('task',True),{},True),
            ('finish',(),{'task_id':'task','close_unrestored':False},True),
            ('finish',('task',True,True),{},False), ('finish',('task',True),{'keep_result':True},False),
            ('finish',('task',),{'keep_result':False},False),
            ('tool',('finish_mechanism_task',{'keep_result':False}),{},True),
            ('tool',('finish_mechanism_task',{'keep_result':True}),{},False),
            ('tool',('finish_mechanism_task',{'keep_result':0}),{},False),
            ('tool',('finish_motion_session',{}),{},True),
            ('tool',('finish_motion_session',{'unexpected':True}),{},False),
        ):
            with self.subTest(method=method,args=args,kwargs=kwargs):
                self.assertIs(_recovery_route(method,args,kwargs),allowed)

    @unittest.skipUnless(os.name=='nt','Windows owner lease and process identity required')
    def test_previous_generation_get_and_direct_finish_use_real_file_rpc(self):
        from sw_mcp.conversation.process_context import snapshot
        from sw_mcp.conversation.process_identity import same_process
        p=folder()
        work,runtime=p/'work',p/'runtime'
        generation=uuid.uuid4().hex
        ipc=work/'ipc'/generation
        source=p/'fixture.SLDASM'
        source.write_bytes(b'no CAD in fixture')
        core.write(ipc/'launch.json',{'generation':generation,'secret':uuid.uuid4().hex,
            'project':str(ROOT),'runtime':str(runtime),'source_fingerprint':fingerprint()})
        client=OwnerClient(ROOT,work,runtime,timeout=8)
        # Session 0 can run the file RPC fixture but has no interactive desktop.
        context = nullcontext() if snapshot().get('session_id') else patch.object(client,'_verify_context')
        task_id=None
        with (p/'owner.log').open('wb') as log, context:
            process=subprocess.Popen([sys.executable,'-X','utf8',str(ROOT/'tests/dialogue_fixture_owner.py'),
                '--work',str(work),'--generation',generation,'--direct'],cwd=ROOT,stdin=subprocess.DEVNULL,
                stdout=log,stderr=log,creationflags=subprocess.CREATE_NO_WINDOW)
            def wait_for(check):
                deadline=time.monotonic()+15
                while time.monotonic()<deadline:
                    self.assertIsNone(process.poll(),(p/'owner.log').read_text(encoding='utf8',errors='replace'))
                    value=check()
                    if value is not None:return value
                    time.sleep(.05)
                self.fail('Timed out waiting for fixture owner')
            def settled():
                value=client.get(task_id)
                return value if not value['busy'] else None
            try:
                wait_for(lambda: True if (work/'owner.json').exists() else None)
                owner=core.read(work/'owner.json')
                self.assertEqual(owner['generation'],generation)
                self.assertEqual(same_process(owner['identity'])['status'],'same')
                task_id=client.prepare(str(source))['task_id']
                self.assertEqual(wait_for(settled)['phase'],'proposal_ready')
                with patch('sw_mcp.conversation.owner_transport.fingerprint',return_value='new-build'):
                    self.assertEqual(client.call('status')['owner_pid'],owner['identity']['pid'])
                    self.assertEqual(wait_for(settled)['phase'],'proposal_ready')
                    with self.assertRaisesRegex(core.StopBatch,'HOST_SOURCE_CHANGED'):
                        client.finish(task_id,keep_result=True)
                    client.finish(task_id,False)
                    self.assertTrue(wait_for(settled)['closed'])
                    self.assertIsNone(client.info)
                    self.assertEqual(core.read(work/'owner.json')['generation'],generation)
                accepted=[core.read(path)['method'] for path in (ipc/'accepted').glob('*.json')]
                self.assertEqual(accepted.count('finish'),1)
                self.assertIn('get',accepted)
            finally:
                try:
                    if process.poll() is None and (work/'owner.json').exists():
                        if task_id and not wait_for(settled)['closed']:
                            client.finish(task_id)
                            wait_for(settled)
                        self.assertTrue(client.call('shutdown_idle')['stopped_when_idle'])
                    self.assertEqual(process.wait(timeout=10),0)
                except Exception:
                    if process.poll() is None:
                        process.kill()  # This child is a Python-only fixture.
                        process.wait(timeout=10)
                    raise

    def test_live_previous_build_allows_read_and_finish_but_blocks_new_work(self):
        p=folder();client=OwnerClient(ROOT,p,p/'runtime')
        info={'project':str(client.project),'identity':{'pid':17},'generation':'a'*32,'source_fingerprint':'previous'}
        core.write(p/'owner.json',info)
        requests=[]
        def old_owner(bound,method,args,kwargs):
            self.assertEqual(bound,info)
            requests.append((method,args))
            if method=='shutdown_idle':raise core.StopBatch('TASK_SESSION_ACTIVE')
            return {'old_owner_replied':True}
        with (patch('sw_mcp.conversation.owner_transport.fingerprint',return_value='current'),
              patch('sw_mcp.conversation.owner_transport.same_process',return_value={'status':'same'}),
              patch('sw_mcp.conversation.owner_transport.start_host') as launch,
              patch.object(client,'_verify_context') as verify,
              patch.object(client,'_call_bound',side_effect=old_owner)):
            for tool,args in (('get_mechanism_task',{}),('get_recovery_state',{}),
                              ('finish_motion_session',{}),
                              ('finish_mechanism_task',{'task_id':'b'*32,'close_unrestored':True})):
                self.assertTrue(client.call('tool',tool,args)['old_owner_replied'])
                self.assertIsNone(client.info)
            for name,args in (('prepare_mechanism_task',{}),('execute_mechanism_task',{}),
                              ('finish_mechanism_task',{'keep_result':True})):
                with self.assertRaises(core.StopBatch) as raised:client.call('tool',name,args)
                self.assertEqual(raised.exception.code,'HOST_SOURCE_CHANGED')
                self.assertEqual(raised.exception.diagnostics['owner_shutdown_refusal'],'TASK_SESSION_ACTIVE')
                action=transport_refusal(raised.exception).structured_content['error']['next_action']
                self.assertEqual(action['arguments'],{})
                self.assertEqual(action['options_status'],'previous_owner_task_review_required')
            launch.assert_not_called()
            self.assertEqual(verify.call_count,7)
        self.assertEqual([n for n,_ in requests],['tool','tool','tool','tool',
            'shutdown_idle','status','shutdown_idle','status','shutdown_idle','status'])
        self.assertEqual(core.read(p/'owner.json'),info)

    def test_previous_unmodified_owner_idle_legacy_session_retires_and_starts_new_owner(self):
        p=folder();client=OwnerClient(ROOT,p,p/'runtime')
        old_info={'project':str(client.project),'identity':{'pid':17},'generation':'a'*32,'source_fingerprint':'previous'}
        core.write(p/'owner.json',old_info)
        requests=[];legacy_alive=[True];old_exited=[False]
        def old_owner(bound,method,args,kwargs):
            self.assertEqual(bound,old_info)
            requests.append((method,args))
            if method=='shutdown_idle':
                if legacy_alive[0]:raise core.StopBatch('TASK_SESSION_ACTIVE')
                old_exited[0]=True
                return {'stopped_when_idle':True,'CAD_dispatched':False}
            if method=='status':
                return {'owner_pid':17,'active_task':'legacy_session' if legacy_alive[0] else None,'prior_unfinished':[]}
            if method=='tool' and args==('finish_motion_session',{}):
                legacy_alive[0]=False
                return {'structuredContent':{'ok':True,'result':{'confirmed':True,'executor_exit_code':0,'force_kill':False,'CAD_exit_requested':False}}}
            self.fail(f'Unexpected RPC: {method} {args}')
        def fake_start(work,generation):
            new_info={'project':str(client.project),'identity':{'pid':99},'generation':generation,'secret':'s','source_fingerprint':'current'}
            core.write(p/'owner.json',new_info)
            return {'started':True}
        def proc_status(identity):
            if identity['pid']==17:return {'status':'exited' if old_exited[0] else 'same'}
            return {'status':'same'}
        with (patch('sw_mcp.conversation.owner_transport.fingerprint',return_value='current'),
              patch('sw_mcp.conversation.owner_transport.same_process',side_effect=proc_status),
              patch('sw_mcp.conversation.host_scheduler.register_host'),
              patch('sw_mcp.conversation.owner_transport.start_host',side_effect=fake_start) as launch,
              patch.object(client,'_verify_context'),
              patch.object(client,'_call_bound',side_effect=old_owner)):
            connected=client.connect()
        self.assertEqual(connected['identity']['pid'],99)
        self.assertEqual(connected['source_fingerprint'],'current')
        self.assertEqual(requests,[('shutdown_idle',()),('status',()),('tool',('finish_motion_session',{})),('shutdown_idle',())])
        launch.assert_called_once()

    def test_previous_owner_legacy_session_failure_reports_accurate_guidance(self):
        p=folder();client=OwnerClient(ROOT,p,p/'runtime')
        info={'project':str(client.project),'identity':{'pid':17},'generation':'a'*32,'source_fingerprint':'previous'}
        core.write(p/'owner.json',info)
        # Case 1: unmodified old owner refuses finish_motion_session (e.g., busy legacy job).
        def old_busy(bound,method,args,kwargs):
            if method=='shutdown_idle':raise core.StopBatch('TASK_SESSION_ACTIVE')
            if method=='status':return {'owner_pid':17,'active_task':'legacy_session','prior_unfinished':[]}
            if method=='tool' and args==('finish_motion_session',{}):
                return {'structuredContent':{'ok':False,'error':{'code':'LEGACY_JOBS_ACTIVE','message':'busy'}}}
            self.fail(f'Unexpected RPC: {method} {args}')
        with (patch('sw_mcp.conversation.owner_transport.fingerprint',return_value='current'),
              patch('sw_mcp.conversation.owner_transport.same_process',return_value={'status':'same'}),
              patch('sw_mcp.conversation.owner_transport.start_host') as launch,
              patch.object(client,'_verify_context'),
              patch.object(client,'_call_bound',side_effect=old_busy)):
            with self.assertRaises(core.StopBatch) as raised:client.call('tool','prepare_mechanism_task',{})
            launch.assert_not_called()
        self.assertEqual(raised.exception.code,'HOST_SOURCE_CHANGED')
        self.assertEqual(raised.exception.diagnostics['active_task'],'legacy_session')
        self.assertEqual(raised.exception.diagnostics['legacy_session_retire_error']['code'],'LEGACY_JOBS_ACTIVE')
        action=transport_refusal(raised.exception).structured_content['error']['next_action']
        self.assertEqual(action['tool'],'get_recovery_state')
        self.assertEqual(action['options_status'],'previous_owner_legacy_session_review_required')
        # Case 2: new owner already attempted handoff_legacy inside shutdown_idle and refused.
        calls=[]
        def new_refused(bound,method,args,kwargs):
            calls.append(method)
            raise core.StopBatch('TASK_SESSION_ACTIVE','refused',{'active_task':'legacy_session','prior_unfinished':[],
                'legacy_handoff_error':{'code':'NATIVE_STATE_UNKNOWN','message':'unknown'}})
        with (patch('sw_mcp.conversation.owner_transport.fingerprint',return_value='current'),
              patch('sw_mcp.conversation.owner_transport.same_process',return_value={'status':'same'}),
              patch('sw_mcp.conversation.owner_transport.start_host') as launch,
              patch.object(client,'_verify_context'),
              patch.object(client,'_call_bound',side_effect=new_refused)):
            with self.assertRaises(core.StopBatch) as raised2:client.call('tool','prepare_mechanism_task',{})
            launch.assert_not_called()
        self.assertEqual(calls,['shutdown_idle'])
        self.assertEqual(raised2.exception.diagnostics['legacy_session_retire_error']['code'],'NATIVE_STATE_UNKNOWN')

    def test_owner_shutdown_idle_retires_idle_legacy_session_and_preserves_unknown_state(self):
        from unittest.mock import Mock
        from sw_mcp.conversation import conversation_owner as owner
        # Subcase 1: idle legacy_session hands off cleanly and owner exits.
        work=folder();generation='c'*32;ipc=work/'ipc'/generation
        core.write(ipc/'launch.json',{'project':str(ROOT),'runtime':str(work/'rt'),
            'generation':generation,'secret':'fixture','source_fingerprint':'fixture'})
        core.write(ipc/'requests/01.json',{'id':'01','secret':'fixture','generation':generation,'method':'shutdown_idle','args':[],'kwargs':{}})
        class IdleLegacyEngine:
            server_instance_id='srv'
            prior_unfinished=[]
            def __init__(self):self.active='legacy_session'
            def handoff_legacy(self):
                self.active=None
                return {'confirmed':True,'executor_exit_code':0,'force_kill':False}
            def shutdown(self):pass
        with (patch.object(owner,'fingerprint',return_value='fixture'),patch.object(owner,'source_manifest',return_value={}),
              patch.object(owner,'snapshot',return_value={}),patch.object(owner,'observe',return_value={})):
            owner.serve(work,generation,engine_factory=lambda *_:IdleLegacyEngine(),idle_s=30)
        reply=core.read(ipc/'responses/01.json')
        self.assertTrue(reply['ok'])
        self.assertTrue(reply['result']['stopped_when_idle'])
        self.assertTrue(reply['result']['legacy_session_retired']['confirmed'])
        # Subcase 2: unknown legacy_session refuses shutdown_idle with structured diagnostics.
        work2=folder();generation2='d'*32;ipc2=work2/'ipc'/generation2
        core.write(ipc2/'launch.json',{'project':str(ROOT),'runtime':str(work2/'rt'),
            'generation':generation2,'secret':'fixture','source_fingerprint':'fixture'})
        core.write(ipc2/'requests/01.json',{'id':'01','secret':'fixture','generation':generation2,'method':'shutdown_idle','args':[],'kwargs':{}})
        class UnknownLegacyEngine:
            server_instance_id='srv2'
            prior_unfinished=[]
            active='legacy_session'
            def handoff_legacy(self):raise core.StopBatch('NATIVE_STATE_UNKNOWN','unknown state')
            def shutdown(self):pass
        def stop_after_first(_):
            if (ipc2/'responses/01.json').exists():raise StopIteration('stop loop after refusal')
        with (patch.object(owner,'fingerprint',return_value='fixture'),patch.object(owner,'source_manifest',return_value={}),
              patch.object(owner,'snapshot',return_value={}),patch.object(owner,'observe',return_value={}),
              patch.object(owner,'time',Mock(monotonic=lambda:0,time=lambda:0,sleep=stop_after_first))):
            with self.assertRaises(StopIteration):
                owner.serve(work2,generation2,engine_factory=lambda *_:UnknownLegacyEngine(),idle_s=30)
        refusal=core.read(ipc2/'responses/01.json')
        self.assertFalse(refusal['ok'])
        self.assertEqual(refusal['error']['code'],'TASK_SESSION_ACTIVE')
        self.assertEqual(refusal['error']['diagnostics']['active_task'],'legacy_session')
        self.assertEqual(refusal['error']['diagnostics']['legacy_handoff_error']['code'],'NATIVE_STATE_UNKNOWN')
        # Subcase 3: real FormalEngine with a real retained child subprocess exits via EOF without force_kill.
        from types import SimpleNamespace
        from sw_mcp.bridge import Bridge
        from sw_mcp.conversation.formal_engine import FormalEngine
        work3=folder();generation3='e'*32;ipc3=work3/'ipc'/generation3
        core.write(ipc3/'launch.json',{'project':str(ROOT),'runtime':str(work3/'rt'),
            'generation':generation3,'secret':'fixture','source_fingerprint':'fixture'})
        core.write(ipc3/'requests/01.json',{'id':'01','secret':'fixture','generation':generation3,'method':'shutdown_idle','args':[],'kwargs':{}})
        bridge=Bridge(work3/'install')
        child=subprocess.Popen([sys.executable,'-c','import sys;sys.stdin.buffer.read()'],stdin=subprocess.PIPE,stdout=subprocess.PIPE)
        self.addCleanup(lambda:(child.stdin.close() if not child.stdin.closed else None,child.wait(timeout=10),child.stdout.close(),bridge.close()))
        bridge._process=child;bridge._startup.set_result({'protocol_version':1,'ready':True,'process_id':999})
        bridge._ever_dispatched=True;bridge._acquire_lease()
        bridge._journal({'status':'idle','owner_id':bridge._owner_id,'executor_pid':child.pid,'solidworks_pid':999,'operation':'get_environment'})
        journal_before=bridge._journal_path.read_bytes()
        eng=FormalEngine.__new__(FormalEngine)
        eng.source_fingerprint='fixture';eng.managed_upgrade_guard=False
        eng.tasks=SimpleNamespace(active=None,prior_unfinished=[],sessions={},tasks={},work=work3,shutdown=lambda:None)
        eng.product=SimpleNamespace(ROOT=work3/'install',bridge=bridge,jobs=SimpleNamespace(_jobs={},bridge=bridge))
        self.assertEqual(eng.active,'legacy_session')
        with (patch.object(owner,'fingerprint',return_value='fixture'),patch.object(owner,'source_manifest',return_value={}),
              patch.object(owner,'snapshot',return_value={}),patch.object(owner,'observe',return_value={})):
            owner.serve(work3,generation3,engine_factory=lambda *_:eng,idle_s=30)
        reply3=core.read(ipc3/'responses/01.json')
        self.assertTrue(reply3['ok'] and reply3['result']['stopped_when_idle'])
        retired3=reply3['result']['legacy_session_retired']
        self.assertTrue(retired3['confirmed'] and retired3['executor_exit_code']==0 and not retired3['force_kill'])
        self.assertEqual(child.poll(),0)
        self.assertEqual(bridge._journal_path.read_bytes(),journal_before)

    @unittest.skipUnless(os.name=='nt','Windows PowerShell path resolution')
    def test_host_scheduler_missing_windir_uses_fallback_or_structured_error(self):
        cleaned={k:v for k,v in os.environ.items() if k.upper() not in {'WINDIR','SYSTEMROOT'}}
        with patch.dict(os.environ,cleaned,clear=True):
            resolved=host_scheduler._powershell_executable()
            self.assertTrue(resolved.is_file())
            with (patch('sw_mcp.conversation.host_scheduler.shutil.which',return_value=None),
                  patch.object(Path,'is_file',return_value=False)):
                with self.assertRaises(core.StopBatch) as error:
                    host_scheduler.control({'work':str(folder()),'entry':str(ROOT/'sw_mcp/conversation/owner_entry.py')},'query')
        self.assertEqual(error.exception.code,'HOST_RUNTIME_MISSING')
        self.assertIs(error.exception.diagnostics['launch_attempted'],False)

    def test_definite_pre_RunEx_refusal_does_not_become_30_second_start_wait(self):
        p=folder();client=OwnerClient(ROOT,p,p/'runtime')
        error=core.StopBatch('HOST_TASK_COLLISION',diagnostics={'launch_attempted':False})
        with patch('sw_mcp.conversation.host_scheduler.register_host'),patch('sw_mcp.conversation.owner_transport.start_host',side_effect=error) as start:
            for _ in range(2):
                with self.assertRaises(core.StopBatch) as e:client.connect()
                self.assertEqual(e.exception.code,'HOST_TASK_COLLISION')
            self.assertEqual(start.call_count,2)
        self.assertTrue(core.read(p/'owner-starting.json')['launch_rejected_before_RunEx'])
        self.assertEqual(len(list((p/'ipc').glob('*/start-rejected.json'))),2)

    def test_unknown_RunEx_outcome_keeps_protection(self):
        p=folder();client=OwnerClient(ROOT,p,p/'runtime')
        with patch('sw_mcp.conversation.host_scheduler.register_host'),patch('sw_mcp.conversation.owner_transport.start_host',side_effect=core.StopBatch('HOST_CONTROL_UNCONFIRMED')) as start:
            with self.assertRaises(core.StopBatch):client.connect()
            with self.assertRaises(core.StopBatch) as e:client.connect()
            self.assertEqual(e.exception.code,'TASK_OWNER_START_UNCONFIRMED');self.assertEqual(start.call_count,1)
        self.assertNotIn('launch_rejected_before_RunEx',core.read(p/'owner-starting.json'))

    def test_host_error_points_to_working_offline_diagnostics_not_broken_owner_query(self):
        for code in ('HOST_TASK_COLLISION','HOST_PRINCIPAL_UNVERIFIABLE','TASK_OWNER_START_UNCONFIRMED'):
            error=transport_refusal(core.StopBatch(code)).structured_content['error']
            self.assertEqual(error['next_action']['options_status'],'host_infrastructure_review_required_no_parameter_change')
            self.assertEqual(error['next_action']['arguments'],{'collect_evidence':True})
            self.assertFalse(error['next_action']['automatic_retry'])
        p=folder();mcp=StrictMCPServer('offline-test')
        @mcp.tool()
        async def get_mechanism_task(collect_evidence:bool=False):raise AssertionError('dispatcher must intercept')
        with patch.dict(os.environ,{'SW_MCP_TASK_WORK':str(p),'SW_MCP_TASK_RUNTIME':str(p/'runtime')}):client=attach(mcp,ROOT)
        with patch.object(client,'connect',side_effect=AssertionError('no startup for evidence')):
            value=asyncio.run(mcp.call_tool('get_mechanism_task',{'collect_evidence':True})).structured_content
        self.assertTrue(value['ok']);self.assertEqual(value['result']['CAD_calls'],0);self.assertTrue(Path(value['result']['zip_path']).is_file())

    def test_reported_native_codes_have_deliberate_nonautomatic_guidance(self):
        codes=set(NATIVE_ACTION_CLASSES)|{'EXECUTOR_ALREADY_RUNNING'}
        reported={'CHECKPOINT_REQUIRES_INITIAL_TIME','CREATE_STUDY_REQUIRES_INITIAL_TIME','ACTIVE_TIME_NOT_FRAME_ALIGNED',
                  'CHECKPOINT_SETTINGS_MISMATCH','CHECKPOINT_TIME_RESTORE_FAILED','STUDY_NOT_FOUND','MODEL_PREFLIGHT_FAILED',
                  'DRIVE_ENTITY_STALE','CANDIDATE_CURSOR_STALE','DRIVE_ENTITY_NOT_FOUND','COM_SESSION_NOT_FOUND',
                  'COM_SESSION_UNAVAILABLE','INVALID_SOLIDWORKS_PID','COM_SESSION_ID_MISMATCH','AMBIGUOUS_COM_SESSION',
                  'NATIVE_TIME_AXIS_MISMATCH','MOTION_RESULTS_INCOMPLETE','INVALID_MODEL_ID','MODEL_NOT_REGISTERED',
                  'EXECUTOR_ALREADY_RUNNING','RESULTS_STALE','PART_MATERIAL_WRITE_ROLLED_BACK','PART_MASS_PROPERTIES_UNAVAILABLE',
                  'GEOMETRY_RESPONSE_BUDGET_EXCEEDED'}
        self.assertTrue(reported<=codes,reported-codes)
        backend='\n'.join(p.read_text(encoding='utf-8-sig') for p in (ROOT/'executor').glob('*.cs'))
        backend+='\n'+'\n'.join(p.read_text(encoding='utf8') for p in (ROOT/'sw_mcp').glob('*.py'))
        for code in codes:
            with self.subTest(code=code):
                self.assertIn(code,backend)
                action=operational_error(code,code)['next_action']
                self.assertNotEqual(action['options_status'],'no_safe_parameter_change_inferred_from_error_code')
                self.assertFalse(action['automatic_retry']);self.assertEqual(action['options'],[])

    def test_geometry_budget_error_surfaces_callable_component_options_when_available(self):
        mid='user_'+'a'*32
        cid='component_'+'b'*24
        err=operational_error(
            'GEOMETRY_RESPONSE_BUDGET_EXCEEDED',
            'exceeded',
            'not_required',
            {'details':{'model_id':mid,'tool':'list_drive_candidates','suggested_component_ids':[cid],'header_metadata_bytes':15500,'mate_context_scan_bytes':9200}},
        )
        action=err['next_action']
        self.assertEqual(action['options_status'],'component_scope_narrowing_required')
        self.assertFalse(action['automatic_retry'])
        self.assertEqual(action['options'],[{'tool':'list_drive_candidates','arguments':{'model_id':mid,'component_id':cid,'detail_level':'compact','limit':5},'example_kind':'callable_arguments'}])

class UpgradeEntryTests(unittest.TestCase):
    def test_policy_refusal_lists_all_paths_without_running_package_code(self):
        files=contents();m=json.loads(files['发布清单.json'])
        names=['sw_mcp/unknown/private.py','runs/secret.py','executor/bin/secret.cs']
        m['files'] += [{'path':n,'bytes':0,'sha256':hashlib.sha256(b'').hexdigest()} for n in names]
        with self.assertRaises(ReleasePathPolicyError) as e:validate_manifest(m,lambda _:self.fail('refused package should not execute or read sources'))
        self.assertEqual(e.exception.diagnostics['rejected_paths'],names)

    def test_new_package_runner_targets_old_install_without_loading_old_validator(self):
        p=folder();target=p/'old';(target/'scripts').mkdir(parents=True)
        old=target/'scripts/verify_release.py';old.write_text("raise AssertionError('installed validator must not execute')\n",encoding='utf8')
        (target/'motion_server.py').write_bytes(b'# old installed entry\n');(target/'executor').mkdir()
        files=contents()
        for name,blob in (('sw_mcp/conversation/__init__.py',b'# new public subpackage\n'),
                          ('scripts/verify_release.py',b'# new package validator\n')):
            files[name]=blob
        m=json.loads(files['发布清单.json'])
        for name in ('sw_mcp/conversation/__init__.py','scripts/verify_release.py'):
            m['files'].append({'path':name,'bytes':len(files[name]),'sha256':hashlib.sha256(files[name]).hexdigest()})
        files['发布清单.json']=json.dumps(m,ensure_ascii=False).encode()
        package=p/'new.zip'
        with zipfile.ZipFile(package,'w') as z:
            for n,b in files.items():z.writestr('Solidworks_ClashMate_MechDog/'+n,b)
        package.with_suffix('.zip.sha256').write_text(hashlib.sha256(package.read_bytes()).hexdigest()+'  new.zip\n',encoding='utf8')
        with patch.object(upgrader,'idle_installation',return_value=nullcontext()):
            value=upgrader.upgrade(package,target,sys.executable,dry_run=True,install=False)
        self.assertEqual(value['path_policy_source'],'running_upgrade_entry')
        self.assertEqual(value['upgrade_entry'],str(Path(upgrader.__file__).resolve()))
        self.assertFalse(value['embedded_validator_executed']);self.assertFalse(value['target_mutation_started'])
        self.assertIn('installed validator must not execute',old.read_text())

if __name__=='__main__':unittest.main(verbosity=2)
