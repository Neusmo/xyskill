"""Check toolbox metadata and, optionally, the files in an installed copy."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys


def files(folder):
    return {
        path.relative_to(folder): hashlib.sha256(path.read_bytes()).digest()
        for path in folder.rglob('*') if path.is_file()
    }


def require(condition, message):
    if not condition:
        raise SystemExit(message)


def check_statement_units(skills):
    practice = skills / 'xys-demand-practice'
    script = practice / 'scripts/bill.py'
    if 'scripts/bill.py' not in (practice / 'SKILL.md').read_text():
        require(not script.exists(), 'Remove the unused calculator from the package')
        require(not any('bill.py' in p.read_text() for p in practice.rglob('*.md')),
                'Remove stale calculator instructions')
        return
    require(script.is_file(), 'Missing calculator required by SKILL.md')

    def check(args, expected):
        r = subprocess.run([sys.executable, '-B', script, '总额', *args.split()],
                           capture_output=True, text=True, timeout=10)
        if expected:
            require(r.returncode == 0 and expected in r.stdout, f'Incorrect statement amount for {args}')
        else:
            require(r.returncode == 2 and not r.stdout, f'Unconfirmed unit accepted for {args}')

    check('247128.75 222358+22810 --currency 美元', None)
    check('247128.75 222358+22810 --unit 百万美元', '1960.75百万美元（合19.6075亿美元）')
    check('37050917.7 21038464+2917554+2925295+1702039 --unit 千美元', '84.675657亿美元')
    check('0.030001 0.01+0.02 --unit 万元', '还剩0.000001万元')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--installed', type=Path, help='skill parent directory in the clean test account')
    parser.add_argument('--worktree', action='store_true',
                        help='allow additional draft skills beyond the published update manifest')
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    version = (root / 'VERSION').read_text().strip()
    update = json.loads((root / 'UPDATE.json').read_text())
    plugin = json.loads((root / '.claude-plugin/plugin.json').read_text())
    market = json.loads((root / '.claude-plugin/marketplace.json').read_text())
    require(re.fullmatch(r'\d+\.\d+\.\d+', version), 'Invalid toolbox VERSION')
    require(version == update['version'] == plugin['version'] == market['plugins'][0]['version']
            == market['metadata']['version'], 'Release versions differ')
    require(update['notice'] and update['details_url'].endswith('/xyskill-v' + version),
            'Missing update notice or release link')
    entries = sorted((root / 'skills').glob('*/SKILL.md'))
    names = sorted(entry.parent.name for entry in entries)
    require(sorted(plugin['skills']) == sorted('./skills/' + n for n in names),
            'Claude plugin and skill directories differ')
    if args.worktree:
        require(set(update['skills']) <= set(names), 'Published skills are missing from the worktree')
    else:
        require(names == sorted(update['skills']), 'Skill directories and update manifest differ')
    for entry in entries:
        name = entry.parent.name
        metadata = entry.read_text().split('---', 2)[1]
        require('name: ' + name in metadata.splitlines(), 'Incorrect skill name in ' + str(entry))
        if args.installed:
            require(files(entry.parent) == files(args.installed / name),
                    'Installed files differ for ' + name)
    if not args.worktree:
        require((root / 'LICENSE').read_text().strip(), 'Missing license text')
        shift = root / 'skills' / 'xys-paradigm-shift'
        require(shift.name in names and (shift / 'scripts/explore.py').is_file(),
                'Missing paradigm shift skill or helper')
        require('../xys-paradigm-shift/SKILL.md' in (root / 'skills/xys/SKILL.md').read_text(),
                'Missing paradigm shift entry in xys')
    check_statement_units(root / 'skills')
    version_label = f'Worktree based on {version}' if args.worktree else version
    print(version_label, ', '.join(names))


if __name__ == '__main__':
    main()
