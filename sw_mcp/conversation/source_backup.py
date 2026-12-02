"""Archive saved sibling CAD files independently from mutable import copies."""
import shutil
import uuid
from . import core


def backup_folder(assembly, base):
    assembly = core.no_links(assembly)
    def hashes(folder):
        return {p.name:core.digest(core.no_links(p)) for p in sorted(folder.iterdir())
                if p.suffix.lower() in {'.sldasm','.sldprt'} and not p.name.startswith('~$') and p.is_file()}
    before = hashes(assembly.parent)
    if assembly.name not in before:
        raise ValueError('Requested assembly missing from saved file inventory')
    destination = core.no_links(base / uuid.uuid4().hex)
    destination.mkdir(parents=True)
    for name in before:
        shutil.copyfile(core.no_links(assembly.parent/name), destination/name)
    if hashes(destination) != before or hashes(assembly.parent) != before:
        raise ValueError('Saved CAD file set changed during backup')
    result = {'assembly_path':str(destination/assembly.name),'sha256':before,'source':str(assembly),
              'scope':'saved_sibling_CAD_files','external_references_checked':False}
    core.write(destination/'备份清单.json',result)
    return result
