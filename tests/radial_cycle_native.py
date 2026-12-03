"""Opt-in real MCP regression for the flat Part1–Part4 five-rod fixture."""
import argparse
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from dialogue_client import Client, core


def run(assembly):
    source = Path(assembly).resolve(strict=True)
    work = ROOT/'runs'/('radial-check-'+uuid.uuid4().hex[:8])
    client = Client(ROOT, work/'owner', work/'rt', work/'rpc', entry=ROOT/'motion_server.py')
    try:
        # A harmless query starts the owner before a motion command is sent.
        client.tool('get_mechanism_task')
        try:
            client.tool('replay_motion_frame', delivery_package='relative-only.zip')
        except core.StopBatch as error:
            assert error.code=='PLAYBACK_PACKAGE_INVALID'
            assert error.diagnostics['diagnostics']['cad_dispatched'] is False
            assert error.diagnostics['next_action']['automatic_retry'] is False
        else:
            raise AssertionError('Invalid package accepted')
        result=client.tool('run_motion_study',radial_slot_cycle={
            'assembly_path':str(source),'pinion':'Part4-2','cam':'Part3-2','support':'Part1-2',
            'rods':[f'Part2-{i}' for i in range(1,6)],'pinion_angle_deg':60})
        core.write(work/'result.json',result)
        rows=core.read(result['trajectory'])['rows']
        assert result['frames']==len(rows)==81 and result['animation_frames']==41
        assert all(abs(row['time_s']-i/20)<1e-8 and len(row['radial_mm'])==5 for i,row in enumerate(rows))
        assert all(abs(x+4.014478)<.02 for x in rows[40]['radial_mm'])
        assert all(abs(x)<.02 for x in rows[-1]['radial_mm'])
        assert abs(result['pinion_deg']-60)<.5 and abs(result['cam_deg']-14.8405)<.05
        assert result['saved_study_reopened'] and result['isometric_orientation_reopened']
        assert Path(result['animation_path']).stat().st_size>1024
        assert not (work/'owner/playback-pending.json').exists()
        exit_record=core.read(Path(result['directory'])/'exit.json')
        assert exit_record['native']['exit_requested'] and exit_record['exit_code']==result['native_exit_code']
        core.write(work/'verification.json',{'motion':'pass','native_exit_code':result['native_exit_code'],
                   'cleanup_status':result['cleanup_status'],'animation_sha256':core.digest(result['animation_path'])})
        print(work,flush=True)
    finally:
        client.close()


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('assembly')
    run(parser.parse_args().assembly)
