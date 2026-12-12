"""Locate a reader's case library, or initialize one after the reader agrees."""
import argparse
from contextlib import ExitStack
import hashlib
import os
from pathlib import Path
from stat import S_ISDIR
import sys
import tempfile

# Running a read-only lookup should not add files to the installation.
sys.dont_write_bytecode = True
import casefile
import project_rule


GUIDE = '共读说明.md'
INTRO = """# 案例共读

每个案例有自己的文件夹，里面保存逐轮对话、来源、研究记录和已讲与待讲的内容。
开讲前的原话和进度见读者目录中的《建库记录》。打开已开始的案例，可从《对话原文》接着读。
"""
READY = '已建库'
UNKNOWN = '已有文件，先辨认是否为旧案例库'
EMPTY = ('未建库', '空目录，尚未建库')


def inspect(folder):
    try:
        mode = folder.stat().st_mode
    except FileNotFoundError:
        if folder.is_symlink():
            raise ValueError(f'目录链接指向的位置不存在：{folder}')
        return EMPTY[0]
    if not S_ISDIR(mode):
        raise ValueError(f'这里是文件，请选一个目录：{folder}')
    guide = folder / GUIDE
    if guide.is_file():
        with guide.open(encoding='utf-8-sig') as stream:
            if stream.readline().rstrip('\r\n') == '# 案例共读':
                return READY
    has_files = any(item.name != project_rule.LOCK or not item.is_file() for item in folder.iterdir())
    return UNKNOWN if has_files else EMPTY[1]


def registry(reader):
    config = Path(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config')
    if not config.is_absolute():
        raise ValueError('配置目录需要是绝对路径')
    root = config / 'xys-demand-practice' / 'locations'
    if reader is None:
        return root / 'personal'
    # A single portable component, also for readers whose names differ only by case.
    if not reader.strip():
        raise ValueError('多人共用时请提供明确的读者标识')
    return root / 'readers' / hashlib.sha256(reader.encode('utf-8')).hexdigest()


def saved_folders(reader):
    directory = registry(reader)
    try:
        records = sorted(directory.iterdir())
    except FileNotFoundError:
        return []
    folders = []
    for record in records:
        if record.suffix != '.txt':
            continue
        lines = record.read_text(encoding='utf-8-sig').splitlines()
        if len(lines) != 1 or not Path(lines[0]).is_absolute():
            raise ValueError(f'位置记录不完整，请先辨认：{record}')
        folders.append(Path(lines[0]))
    return folders


def remember(folder, reader):
    path = str(folder.resolve(strict=True))
    if len(path.splitlines()) != 1 or path.endswith(('\n', '\r')):
        raise ValueError('这个目录名无法保存为一行位置记录')
    directory = registry(reader)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    record = directory / (hashlib.sha256(path.encode('utf-8')).hexdigest() + '.txt')
    if record.is_file() and record.read_text(encoding='utf-8-sig') == path + '\n':
        return
    with tempfile.NamedTemporaryFile(dir=directory, delete=False) as temp:
        temp_path = Path(temp.name)
    try:
        temp_path.write_text(path + '\n', encoding='utf-8')
        os.replace(temp_path, record)
    finally:
        if temp_path.exists():
            temp_path.unlink()


def default_documents():
    if os.name == 'nt':
        import winreg
        key = r'Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders'
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as folders:
                return Path(os.path.expandvars(winreg.QueryValueEx(folders, 'Personal')[0]))
        except FileNotFoundError:
            pass
    return Path.home() / 'Documents'


def project_folder(project):
    if project is None:
        return None
    if not project.is_absolute() or not project.is_dir():
        raise ValueError(f'绑定项目需要一个已存在的本地绝对目录：{project}')
    project = project.resolve()
    parts = [part.casefold() for part in project.parts]
    if any(pair == ('doubaowork', 'chats') for pair in zip(parts, parts[1:])):
        return None
    return project


def proposed_folder(project, documents):
    if project is not None:
        if inspect(project) == READY or project.name in ('案例档案', '案例共读'):
            return project
        return project / '案例档案'
    documents = documents if documents is not None else default_documents()
    if not documents.is_absolute():
        raise ValueError('文档目录需要是本机的绝对路径')
    return documents / '案例共读'


def locate(args):
    project = project_folder(args.project)
    # A shortcut for a new agent started in a project which already has a rule.
    search_root = Path.cwd() if args.project is None else project
    current, has_named = project_rule.lookup(search_root, args.reader) if search_root else (None, False)
    if has_named and args.reader is None and not args.personal:
        print('项目规则按读者分别登记，请先确认读者标识，再带 --reader 重查。'
              '确认要用原来的默认个人库时可加 --personal。')
        return
    if current:
        rule, folder, owner = current
        state = inspect(folder)
        if state in EMPTY or not owner.is_dir():
            state = '项目规则的位置现已失效，请先确认原档在哪里'
        print(f'{state}  {folder}\n项目规则  {rule}\n读者目录  {owner}')
        return
    proposed = proposed_folder(project, args.documents)
    if project:
        state = inspect(proposed)
        label = '建议建库' if state in EMPTY else state
        print(f'{label}  {proposed}\n项目尚未登记这位读者的案例库，可选择项目外的已有库。')
        return
    registered = saved_folders(args.reader)
    candidates = {folder: inspect(folder) for folder in registered}
    state = inspect(proposed)
    if state not in EMPTY:
        candidates.setdefault(proposed.resolve(), state)
    if not candidates:
        print(f'建议建库  {proposed.absolute()}')
        return
    if len(candidates) > 1:
        print('有多个案例库位置，请读者辨认')
    for folder, state in candidates.items():
        if folder in registered and state in EMPTY:
            state = f'已记住的位置现在{state}，请确认原档在哪里'
        print(f'{state}  {folder}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='action', required=True)
    find = commands.add_parser('locate', help='只读查看约定位置并给出已有库或建议位置')
    find.add_argument('--project', type=Path, help='仅传入确实绑定的本地项目文件夹')
    find.add_argument('--documents', type=Path, help='系统实际的用户文档文件夹')
    for action in ('status', 'init', 'remember'):
        cmd = commands.add_parser(action)
        cmd.add_argument('folder', type=Path)
        if action == 'init':
            cmd.add_argument('--remember', action='store_true', help='建库成功后记住此位置')
            cmd.add_argument('--input', type=Path, help='实际可见消息的 JSON 数组文件；用 - 从标准输入读取')
            cmd.add_argument('--progress', help='本批消息对应的实际进度与待做的事')
            cmd.add_argument('--record-dir', type=Path, help='多人共用库中已确认的个人子目录')
        if action == 'remember':
            cmd.add_argument('--record-dir', type=Path, help='要写入项目规则的已确认读者子目录')
            cmd.add_argument('--legacy', action='store_true', help='已核对这里有早期案例档案')
        if action != 'status':
            casefile.add_write_rule_args(cmd)
            cmd.add_argument('--project', type=Path, help='把实际库位置写入这个已绑定项目的规则')
            cmd.add_argument('--replace-project', action='store_true', help='读者已确认改用新库或个人目录')
            cmd.add_argument('--reader', help='多人共用本机时，这位读者的稳定标识')
    identity = find.add_mutually_exclusive_group()
    identity.add_argument('--reader')
    identity.add_argument('--personal', action='store_true', help='多人项目中，读者已确认要用默认个人库')
    args = parser.parse_args()
    if args.action == 'locate':
        locate(args)
        return
    folder = args.folder.expanduser().absolute()
    project = project_folder(getattr(args, 'project', None))
    if getattr(args, 'project', None) is not None and project is None:
        raise ValueError('这是按日期生成的会话目录，请提供实际绑定的长期项目。')
    if getattr(args, 'replace_project', False) and project is None:
        raise ValueError('--replace-project 需要同时提供 --project')
    owner = None
    current = None
    if getattr(args, 'record_dir', None) is not None:
        owner = (folder / args.record_dir).resolve()
        owner.relative_to(folder.resolve())
    if project:
        current, _ = project_rule.lookup(project, args.reader)
        if current and not args.replace_project:
            _, old_library, old_owner = current
            if old_library != folder.resolve() or (owner is not None and owner != old_owner):
                raise ValueError(f'项目已登记 {old_library}（读者目录 {old_owner}）。'
                                 '确认改用新位置后，用 --replace-project 更新。')
            if inspect(old_library) in EMPTY or not old_owner.is_dir():
                raise ValueError(f'项目规则原指向 {old_library}（读者目录 {old_owner}），'
                                 '该位置现已失效，请先确认原档在哪里。')
            if owner is None:
                owner = old_owner
    state = inspect(folder)
    if args.action == 'status':
        print(f'{state}  {folder}')
        return
    opening = None
    rows = None
    if args.action == 'init' and (args.input is not None or args.progress is not None or args.record_dir is not None):
        if args.input is None or not args.progress:
            raise ValueError('保存建库对话需同时给出 --input 与 --progress')
        if args.reader is not None and args.record_dir is None:
            raise ValueError('多人库请用 --record-dir 指向该读者的个人子目录')
        owner = (owner or folder).resolve()
        relative = owner.relative_to(folder.resolve())
        if args.reader is not None and not relative.parts:
            raise ValueError('多人库的开场原话应存到读者自己的子目录')
        opening = owner / casefile.OPENING
        interrupted = state == UNKNOWN and not (folder / GUIDE).exists() and (
            opening.is_file() or (owner / '.opening.lock').is_file()
        )
        if state not in (*EMPTY, READY) and not interrupted:
            raise ValueError(f'{state}，请先核对库的位置：{folder}')
        rows = casefile.read_rows(args.input)
    initialize = args.action == 'init' and (state in EMPTY or opening is not None)
    save_location = args.action == 'remember' or getattr(args, 'remember', False)
    acceptable = (READY, UNKNOWN) if getattr(args, 'legacy', False) else (READY,)
    if (project or save_location) and not initialize and state not in acceptable:
        raise ValueError(f'{state}，未登记位置：{folder}')
    recheck_rules = casefile.check_write_rules(args)
    target = (folder.resolve(), (owner or folder).resolve())
    already_bound = current is not None and current[1:] == target and target[1].is_dir()
    with ExitStack() as locks:
        project_error = None
        if project and not already_bound:
            try:
                locks.enter_context(casefile.writing(project / project_rule.LOCK))
            except OSError as error:
                # The reader's library can still be saved when a project is read-only.
                project_error = error
        if opening is None or (project and not already_bound):
            recheck_rules()
        if opening is not None:
            casefile.record_opening(opening, rows, args.progress, recheck_rules)
        if initialize:
            folder.mkdir(exist_ok=True, parents=True)
            try:
                with (folder / GUIDE).open('x', encoding='utf-8') as guide:
                    guide.write(INTRO)
            except FileExistsError:
                pass
            state = inspect(folder)
        if (project or save_location) and state not in acceptable:
            raise ValueError(f'{state}，未登记位置：{folder}')
        if project:
            try:
                if project_error is not None:
                    raise project_error
                if already_bound:
                    current, _ = project_rule.lookup(project, args.reader)
                    if current is None or current[1:] != target:
                        raise ValueError('项目规则里的库位置刚刚改变，请读回后重试。')
                    rule = current[0]
                else:
                    rule = project_rule.bind_locked(project, folder, owner, args.reader, args.replace_project)
                print(f'已读回项目规则  {rule}')
            except (OSError, ValueError) as error:
                raise ValueError(f'已核对案例库在 {folder}，项目位置规则未更新：{error}') from error
        if save_location:
            try:
                remember(folder, args.reader)
            except (OSError, ValueError) as error:
                raise ValueError(f'已核对案例库在 {folder}，位置记录未写入：{error}') from error
    print(f'{state}  {folder}')
    if opening is not None:
        print(f'已读回建库原话和进度  {opening}')


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError) as error:
        sys.exit(str(error))
