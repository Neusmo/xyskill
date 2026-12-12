"""Check the installed rules without saving any conversation state."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import stat
import sys


SKILL_ROOT = Path(__file__).resolve().parents[1]
SPEAK_HUMAN_ENV = 'XYS_SPEAK_HUMAN_SKILL'
CACHE_SUFFIXES = {'.pyc', '.pyo'}
READABLE_ASSET_SUFFIXES = {'.md', '.txt', '.json', '.yaml', '.yml', '.tmpl'}


class RuleRevisionError(ValueError):
    pass


def raise_walk_error(error):
    raise error


def skill_files():
    for folder, dirs, files in os.walk(SKILL_ROOT, onerror=raise_walk_error):
        current = Path(folder)
        dirs[:] = [name for name in dirs if not name.startswith('.') and name != '__pycache__']
        if current == SKILL_ROOT and 'agents' in dirs:
            dirs.remove('agents')
        for name in files:
            path = current / name
            if name.startswith('.') or path.suffix in CACHE_SUFFIXES:
                continue
            if stat.S_ISREG(path.stat().st_mode):
                yield path.relative_to(SKILL_ROOT).as_posix(), path


def speak_human_file(configured):
    configured = configured or os.environ.get(SPEAK_HUMAN_ENV)
    if configured:
        path = Path(configured).expanduser()
        if not path.is_absolute() or not path.is_file():
            raise RuleRevisionError(f'请为 xys-speak-human 指定实际的 SKILL.md 绝对路径：{path}')
        return path.resolve()

    sibling = SKILL_ROOT.parent / 'xys-speak-human' / 'SKILL.md'
    return sibling.resolve() if sibling.is_file() else None


def snapshot(speak_human=None):
    try:
        files = dict(skill_files())
        main = files.pop('SKILL.md', None)
        if main is None:
            raise RuleRevisionError(f'技能主文件缺失，请检查当前安装：{SKILL_ROOT / "SKILL.md"}')
        companion = speak_human_file(speak_human)
        sources = [('xys-demand-practice/SKILL.md', main)]
        sources.extend(('xys-demand-practice/' + name, path) for name, path in sorted(files.items()))
        if companion:
            sources.append(('xys-speak-human/SKILL.md', companion))

        digest = hashlib.sha256()
        for name, path in sources:
            digest.update(name.encode('utf-8', errors='surrogateescape') + b'\0')
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    except OSError as error:
        raise RuleRevisionError(f'无法读取本机技能规则，请检查当前安装：{error}') from error

    paths = [str(main)]
    if companion:
        paths.append(str(companion))
    for name, path in sorted(files.items()):
        is_template = 'templates' in name.split('/')[:-1]
        is_text_asset = name.startswith('assets/') and path.suffix in READABLE_ASSET_SUFFIXES
        if name.startswith('references/') or is_template or is_text_asset:
            paths.append(str(path))
    return digest.hexdigest(), paths, str(companion) if companion else None


def check_revision(expected, speak_human=None):
    """Return the verified revision or stop a write prepared under older rules."""
    revision, _, _ = snapshot(speak_human)
    if expected != revision:
        reason = '本机技能规则已更新。' if expected else '这次写入缺少已读的规则指纹。'
        raise RuleRevisionError(
            reason + '请运行 scripts/rules.py 查看当前指纹，先读取 paths 中的规则，'
            '按新规则核对待写内容，再带上当前指纹重试。'
        )
    return revision


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--seen', help='当前对话已读规则的指纹')
    mode.add_argument('--verify', help='实际写入前应匹配的规则指纹')
    parser.add_argument('--speak-human', help=f'分开安装的 SKILL.md 绝对路径，也可设置 {SPEAK_HUMAN_ENV}')
    args = parser.parse_args()

    try:
        if args.verify is not None:
            revision = check_revision(args.verify, args.speak_human)
            result = {'revision': revision, 'changed': False, 'paths': []}
        else:
            revision, paths, companion = snapshot(args.speak_human)
            changed = args.seen != revision
            result = {
                'revision': revision,
                'changed': changed,
                'paths': paths if changed else [],
                'speak_human': companion,
            }
    except RuleRevisionError as error:
        print(error, file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    sys.exit(main())
