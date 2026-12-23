"""Stream a root-owned fixture to docker cp, independent of host UID."""
from pathlib import Path
import sys
import tarfile

with tarfile.open(fileobj=sys.stdout.buffer, mode='w|') as archive:
    directory = tarfile.TarInfo('profiles')
    directory.type = tarfile.DIRTYPE
    directory.mode = 0o755
    archive.addfile(directory)
    with Path(__file__).with_name('profiles').joinpath('active.json').open('rb') as src:
        profile = tarfile.TarInfo('profiles/active.json')
        if sys.argv[1:] == ['--factory-owned']:
            profile.uid = 10001
        profile.size = src.seek(0, 2)
        src.seek(0)
        archive.addfile(profile, src)
