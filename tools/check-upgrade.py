"""Verify in-place migrations from pre-toolbox and toolbox 1.0.0 installations."""
import io
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile


ROOT = Path(__file__).resolve().parents[1]
OFFICIAL = 'https://github.com/Neusmo/xyskill.git'
DEMAND = 'xys-demand-practice'
PSYCH = 'xys-psych-check'


def run(*args, **options):
    return subprocess.run(list(map(str, args)), check=True, capture_output=True, **options).stdout


def contents(root):
    return {f.relative_to(root): f.read_bytes() for f in root.rglob('*') if f.is_file()}


def install_from_tag(checkout, ref, project, *paths):
    archive_data = run('git', '-C', checkout, 'archive', '--format=tar', ref, '--', *paths)
    agents = project / '.agents'
    agents.mkdir(parents=True)
    # Extraction into a clean fixture preserves Git's executable file modes.
    with tarfile.open(fileobj=io.BytesIO(archive_data)) as archive:
        archive.extractall(agents, filter='data')
    return agents / 'skills'


def verify_in_place(checkout, project, dest, command):
    case = project / '案例' / '上次的判断.md'
    case.parent.mkdir(parents=True)
    case.write_text('上次讨论到第二次订货，下一轮要核实退单后的成本。')
    old_case = case.read_bytes()
    original = contents(dest)
    modified = dest / DEMAND / '读者的改动.md'
    modified.write_text('本地自用')
    with_edit = contents(dest)
    attempt = subprocess.run(list(map(str, command)), cwd=project, capture_output=True)
    assert attempt.returncode != 0 and contents(dest) == with_edit
    modified.unlink()
    run(*command, '--check', cwd=project)
    assert contents(dest) == original
    run(*command, cwd=project)
    installed = contents(dest)
    run(*command, cwd=project)
    assert contents(dest) == installed
    names = json.loads((checkout / 'UPDATE.json').read_text())['skills']
    backup, = dest.glob('.xyskill-backup-*/previous')
    for name in names:
        skill = contents(checkout / 'skills' / name)
        prior = {path.relative_to(name): data for path, data in original.items() if path.parts[0] == name}
        assert contents(dest / name) == skill, name
        if prior and prior != skill:
            assert contents(backup / name) == prior, name
    assert case.read_bytes() == old_case
    return names


def verify_pre_toolbox(checkout, project):
    dest = install_from_tag(checkout, 'xys-demand-practice-v1.3.3', project, 'skills/' + DEMAND)
    command = [sys.executable, '-B', checkout / 'skills/xys-update/scripts/update.py',
               '--source', checkout, '--dest', dest]
    verify_in_place(checkout, project, dest, command)
    print('Pre-toolbox demand practice upgraded in place.')


def verify_toolbox_100(checkout, project):
    dest = install_from_tag(checkout, 'xyskill-v1.0.0', project, 'skills')
    old_names = sorted(path.parent.name for path in dest.glob('*/SKILL.md'))
    assert len(old_names) == 4
    personal = dest / 'psych-check'
    personal.mkdir()
    (personal / 'SKILL.md').write_text('User-owned psych-check used only in this test fixture.')
    old_personal = contents(personal)
    hosts = [project / host / 'skills' for host in ('.codex', '.claude')]
    for host in hosts:
        host.mkdir(parents=True)
        for name in [*old_names, personal.name]:
            (host / name).symlink_to(dest / name, target_is_directory=True)

    # Run the updater installed from the actual 1.0.0 tag through a host alias.
    command = [sys.executable, '-B', hosts[0] / 'xys-update/scripts/update.py',
               '--source', checkout, '--dest', hosts[0]]
    names = verify_in_place(checkout, project, dest, command)
    assert set(names) >= {*old_names, PSYCH}
    assert contents(personal) == old_personal
    for host in hosts:
        for name in [*names, personal.name]:
            alias = host / name
            assert alias.is_symlink() and alias.resolve() == dest / name, alias
    print('Toolbox 1.0.0 updater installed every current skill and added the new host aliases.')


def verify(work):
    checkout = work / 'repo'
    run('git', 'clone', '--quiet', '--no-hardlinks', ROOT, checkout)
    run('git', '-C', checkout, 'remote', 'set-url', 'origin', OFFICIAL)
    tag = 'xyskill-v' + (checkout / 'VERSION').read_text().strip()
    head = run('git', '-C', checkout, 'rev-parse', 'HEAD').strip()
    # Simulate publication in this disposable clone, including pre-tag PRs.
    run('git', '-C', checkout, 'tag', '--force', tag, head.decode())
    verify_pre_toolbox(checkout, work / 'pre-toolbox-reader')
    verify_toolbox_100(checkout, work / 'toolbox-reader')
    print('Local edits, backups, case preservation, and idempotence verified.')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as tmp:
        verify(Path(tmp).resolve())
