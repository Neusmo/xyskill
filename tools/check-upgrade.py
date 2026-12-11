"""Verify migration from the pre-toolbox release using the current Git checkout."""
import io
import json
import subprocess
import sys
import tempfile
from pathlib import Path
import zipfile


ROOT = Path(__file__).resolve().parents[1]
OFFICIAL = 'https://github.com/Neusmo/xyskill.git'


def run(*args):
    return subprocess.run(list(map(str, args)), check=True, capture_output=True).stdout


def contents(root):
    return {f.relative_to(root): f.read_bytes() for f in root.rglob('*') if f.is_file()}


def verify(work):
    checkout = work / 'repo'
    run('git', 'clone', '--quiet', '--no-hardlinks', ROOT, checkout)
    run('git', '-C', checkout, 'remote', 'set-url', 'origin', OFFICIAL)
    tag = 'xyskill-v' + (checkout / 'VERSION').read_text().strip()
    head = run('git', '-C', checkout, 'rev-parse', 'HEAD').strip()
    # Simulate publication in this disposable clone, including pre-tag PRs.
    run('git', '-C', checkout, 'tag', '--force', tag, head.decode())
    project = work / 'reader'
    dest = project / '.agents' / 'skills'
    old = run('git', '-C', checkout, 'archive', '--format=zip',
              'xys-demand-practice-v1.3.3:skills/xys-demand-practice')
    with zipfile.ZipFile(io.BytesIO(old)) as archive:
        archive.extractall(dest / 'xys-demand-practice')
    case = project / '案例' / '上次的判断.md'
    case.parent.mkdir(parents=True)
    case.write_text('上次讨论到第二次订货，下一轮要核实退单后的成本。')
    old_case = case.read_bytes()
    original = contents(dest)
    cmd = [sys.executable, '-B', checkout / 'skills/xys-update/scripts/update.py',
           '--source', checkout, '--dest', dest]
    modified = dest / 'xys-demand-practice' / '读者的改动.md'
    modified.write_text('本地自用')
    with_edit = contents(dest)
    attempt = subprocess.run(list(map(str, cmd)), capture_output=True)
    assert attempt.returncode != 0 and contents(dest) == with_edit
    modified.unlink()
    assert contents(dest) == original
    run(*cmd)
    run(*cmd)
    names = json.loads((checkout / 'UPDATE.json').read_text())['skills']
    for name in names:
        assert contents(dest / name) == contents(checkout / 'skills' / name), name
    assert case.read_bytes() == old_case
    print('Old installation updated in place. Local changes and case preservation verified.')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as tmp:
        verify(Path(tmp))
