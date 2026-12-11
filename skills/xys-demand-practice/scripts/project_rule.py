"""Read and update this skill's bounded entry in a local project's rules."""
import hashlib
import os
from pathlib import Path
import stat
import tempfile

from casefile import writing


MAIN = 'AGENTS.md'
SUPPLEMENT = '案例库位置.md'
PREFIX = '<!-- xys-demand-practice:library '
LIB = '案例库：'
OWNER = '读者目录（相对库根）：'


def one_line(value):
    if not value or value.splitlines() != [value] or '\x00' in value:
        raise ValueError('案例库、读者和路径应分别占一行。')
    return value


def markers(reader):
    if reader is not None and not reader.strip():
        raise ValueError('多人共用时请提供明确的读者标识。')
    key = 'personal' if reader is None else hashlib.sha256(one_line(reader).encode()).hexdigest()
    return PREFIX + key + ' -->', PREFIX + '/' + key + ' -->'


def content(path):
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return b''


def sections(lines):
    spans = {}
    active = None
    for i, line in enumerate(lines):
        marker = line.rstrip('\r\n')
        if not marker.startswith(PREFIX):
            continue
        if not marker.endswith(' -->'):
            raise ValueError('项目案例库规则的标记不完整，请核对原文。')
        name = marker[len(PREFIX):-4]
        if name.startswith('/'):
            if not active or name[1:] != active:
                raise ValueError('项目案例库规则的起止标记不对应，请核对原文。')
            spans[active] = (begin, i + 1)
            active = None
        else:
            if not name or active or name in spans:
                raise ValueError('项目案例库规则有空标记、重复或交叠，请核对原文。')
            active, begin = name, i
    if active:
        raise ValueError('项目案例库规则缺少结束标记，请核对原文。')
    return spans


def entry(lines, spans, reader):
    start, _ = markers(reader)
    span = spans.get(start[len(PREFIX):-4])
    if span is None:
        return None
    begin, stop = span
    block = lines[begin + 1:stop - 1]
    fields = []
    for label in (LIB, OWNER):
        values = [s[len(label):].rstrip('\r\n') for s in block if s.startswith(label)]
        if len(values) != 1:
            raise ValueError(f'项目规则须有一行「{label}」。')
        fields.append(one_line(values[0]))
    return lines, begin, stop, fields


def paths(project, fields):
    folder = (project / Path(fields[0])).resolve()
    owner_path = Path(fields[1])
    if owner_path.is_absolute() or '..' in owner_path.parts:
        raise ValueError('项目规则里的读者目录应位于案例库内。')
    owner = (folder / owner_path).resolve()
    owner.relative_to(folder)
    return folder, owner


def lookup(project, reader):
    found = []
    has_named_readers = False
    for name in (MAIN, SUPPLEMENT):
        path = project / name
        if path.is_symlink():
            # A shared rules symlink can belong to several unrelated projects.
            continue
        data = content(path)
        if PREFIX.encode() not in data:
            continue
        lines = data.decode('utf-8-sig').splitlines(keepends=True)
        spans = sections(lines)
        has_named_readers |= any(name != 'personal' for name in spans)
        item = entry(lines, spans, reader)
        if item:
            found.append((path, *paths(project, item[3])))
    if len(found) > 1:
        raise ValueError('项目的两份规则均有这位读者的案例库条目，请核对后保留一处。')
    return (found[0] if found else None), has_named_readers


def write_atomic(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temp = Path(handle.name)
    try:
        temp.write_bytes(data)
        if path.exists():
            os.chmod(temp, stat.S_IMODE(path.stat().st_mode))
        os.replace(temp, path)
    finally:
        if temp.exists():
            temp.unlink()


def bind(project, folder, owner, reader, replace):
    folder = folder.resolve(strict=True)
    owner = (owner or folder).resolve(strict=True)
    if not owner.is_dir():
        raise ValueError(f'读者目录必须是文件夹：{owner}')
    relative_owner = owner.relative_to(folder)
    current, _ = lookup(project, reader)
    if current and current[1:] == (folder, owner):
        return current[0]
    try:
        place = folder.relative_to(project).as_posix()
    except ValueError:
        place = str(folder)
    start, end = markers(reader)
    title = '## 本项目的案例库' if reader is None else '## 本项目的案例库（' + one_line(reader) + '）'
    block = [start, title, '', LIB + one_line(place), OWNER + one_line(relative_owner.as_posix()),
             '新对话从上面的读者目录打开《建库记录.md》，按其中的案例位置接着读。', end]
    with writing(project / '.xys-demand-practice.lock'):
        current, _ = lookup(project, reader)
        if current:
            path, previous, previous_owner = current
            if (previous, previous_owner) == (folder, owner):
                return path
            if not replace:
                raise ValueError(f'这个项目已约定使用 {previous}（读者目录 {previous_owner}）。'
                                 '读者确认改用新位置后，可带 --replace-project 更新规则。')
        else:
            path = project / MAIN
            if path.is_symlink() or (path.exists() and not os.access(path, os.W_OK)):
                path = project / SUPPLEMENT
        if path.is_symlink() or (path.exists() and not os.access(path, os.W_OK)):
            raise ValueError(f'这份项目规则无法安全写入：{path}')
        data = content(path)
        source = data.decode('utf-8-sig')
        nl = '\r\n' if '\r\n' in source else '\n'
        section = nl.join(block) + nl
        lines = source.splitlines(keepends=True)
        item = entry(lines, sections(lines), reader)
        if item:
            lines, begin, stop, _ = item
            updated = ''.join(lines[:begin]) + section + ''.join(lines[stop:])
        else:
            sep = '' if not source else (nl if source.endswith(('\n', '\r')) else nl * 2)
            updated = source + sep + section
        bom = b'\xef\xbb\xbf' if data.startswith(b'\xef\xbb\xbf') else b''
        if path.is_symlink() or content(path) != data:
            raise ValueError(f'项目规则刚刚被别的程序修改，请读回后重试：{path}')
        write_atomic(path, bom + updated.encode())
        if lookup(project, reader)[0] != (path, folder, folder / relative_owner):
            raise ValueError(f'写入后未能核对项目规则：{path}')
        return path
