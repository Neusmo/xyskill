"""Check toolbox metadata and, optionally, the files in an installed copy."""
import argparse
import hashlib
import json
from pathlib import Path
import re


def files(folder):
    return {
        path.relative_to(folder): hashlib.sha256(path.read_bytes()).digest()
        for path in folder.rglob('*') if path.is_file()
    }


def require(condition, message):
    if not condition:
        raise SystemExit(message)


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
    version_label = f'Worktree based on {version}' if args.worktree else version
    print(version_label, ', '.join(names))


if __name__ == '__main__':
    main()
