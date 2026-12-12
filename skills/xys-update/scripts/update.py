"""Install or update an xyskill release in a skills directory. Python 3.8+ and Git."""
import argparse
from contextlib import contextmanager
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import uuid

OFFICIAL = "https://github.com/Neusmo/xyskill.git"
TAG = re.compile(r"xyskill-v((?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*))$")
NAME = re.compile(r"xys(?:-[a-z][a-z0-9-]*)?$")
REQUIRED = {"xys", "xys-update", "xys-demand-practice", "xys-business-mentor"}
PENDING = ".xyskill-updating"
# Git tree IDs of the original public skill releases, before toolbox versioning.
LEGACY = {
    "xys-demand-practice": {"5652a260cacfd4442fab6e77cb0ad22d3c3faaf3": "1.2.0",
                            "4bf2a52a3397825e5068e3989acd87e20434ceb1": "1.3.3"},
    "xys-business-mentor": {"aa7fb08cab623f265ae3ae840b8ba4d8395fd3fb": "0.1.0"},
}


def git(repo, *args):
    command = ["git"] + (["-C", str(repo)] if repo else []) + list(args)
    result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
    if result.returncode:
        raise ValueError(result.stderr.decode(errors="replace").strip() or "Git 读取失败")
    return result.stdout


def git_hash(kind, data):
    header = ("%s %d\0" % (kind, len(data))).encode()
    return hashlib.sha1(header + data).digest()


def tree_id(path):
    """Use Git's tree format, including names, contents, modes and empty directories."""
    if path.is_symlink() or not path.is_dir():
        raise ValueError("保留同名文件或软链接：" + str(path))
    entries = []
    for item in path.iterdir():
        mode = item.lstat().st_mode
        name = os.fsencode(item.name)
        if stat.S_ISDIR(mode):
            key = name + b"/"
            entry = b"40000 " + name + b"\0" + bytes.fromhex(tree_id(item))
        elif stat.S_ISREG(mode):
            key = name
            prefix = b"100755 " if mode & stat.S_IXUSR else b"100644 "
            entry = prefix + name + b"\0" + git_hash("blob", item.read_bytes())
        else:
            raise ValueError("保留含链接或特殊文件的技能目录：" + str(item))
        entries.append((key, entry))
    return git_hash("tree", b"".join(data for _, data in sorted(entries))).hex()


def exists(path):
    return os.path.lexists(path)


class Releases:
    def __init__(self, source, scratch):
        self.local = source is not None
        if self.local:
            self.repo = Path(source).resolve()
            origin = git(self.repo, "config", "--local", "--get", "remote.origin.url").decode().strip().lower()
            if (origin[:-4] if origin.endswith(".git") else origin) not in {
                "https://github.com/neusmo/xyskill", "git@github.com:neusmo/xyskill",
                "ssh://git@github.com/neusmo/xyskill"
            }:
                raise ValueError("--source 需要来源为 Neusmo/xyskill 的本地发行仓库")
            names = git(self.repo, "tag", "--list", "xyskill-v*").decode().splitlines()
        else:
            self.repo = scratch / "releases.git"
            git(None, "init", "--bare", "--quiet", str(self.repo))
            refs = git(None, "ls-remote", "--refs", "--tags", OFFICIAL, "refs/tags/xyskill-v*")
            names = [line.split("\t")[1].rsplit("/", 1)[-1] for line in refs.decode().splitlines()]
        self.tags = sorted((n for n in names if TAG.fullmatch(n)),
                           key=lambda n: tuple(map(int, TAG.fullmatch(n)[1].split("."))), reverse=True)
        if not self.tags:
            raise ValueError("来源尚无正式的 xyskill-vX.Y.Z 标签")
        self.cache = {}

    def commit(self, tag):
        if tag not in self.cache:
            ref = "refs/tags/" + tag
            if not self.local:
                git(self.repo, "fetch", "--quiet", "--depth=1", "--no-tags", OFFICIAL, ref + ":" + ref)
            self.cache[tag] = git(self.repo, "rev-parse", "--verify", ref + "^{commit}").decode().strip()
        return self.cache[tag]

    def trees(self, tag):
        records = git(self.repo, "ls-tree", "-z", self.commit(tag) + ":skills")
        result = {}
        for record in records.split(b"\0"):
            if record:
                metadata, name = record.decode().split("\t", 1)
                mode, kind, oid = metadata.split()
                if mode == "040000" and kind == "tree":
                    result[name] = oid
        return result

    def prepare(self, scratch):
        tag = self.tags[0]
        commit = self.commit(tag)
        version = git(self.repo, "show", commit + ":VERSION").decode().strip()
        info = json.loads(git(self.repo, "show", commit + ":UPDATE.json"))
        names = info["skills"]
        if (TAG.fullmatch(tag)[1] != version or info["version"] != version or not isinstance(names, list)
                or not all(isinstance(n, str) and NAME.fullmatch(n) for n in names)
                or len(names) != len(set(names)) or not REQUIRED.issubset(names)):
            raise ValueError("发行标签、VERSION 或 UPDATE.json 的版本或技能清单不一致")
        verified = self.trees(tag)
        output = scratch / "release"
        output.mkdir()
        prefixes = ["skills/" + name for name in names]
        archive = git(self.repo, "archive", "--format=tar", commit, "--", *prefixes)
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:") as tar:
            for item in tar:
                parts = PurePosixPath(item.name).parts
                if parts == ("skills",) and item.isdir():
                    continue
                if (len(parts) < 2 or parts[0] != "skills" or parts[1] not in names or ".." in parts
                        or any("\\" in p or ":" in p for p in parts)):
                    raise ValueError("发行包出现无效路径：" + item.name)
                dest = output.joinpath(*parts[1:])
                if item.isdir():
                    dest.mkdir()
                elif item.isfile():
                    with dest.open("xb") as file:
                        shutil.copyfileobj(tar.extractfile(item), file)
                    os.chmod(dest, 0o755 if item.mode & 0o100 else 0o644)
                else:
                    raise ValueError("发行技能含链接或特殊文件：" + item.name)
        for name in names:
            if not (output / name / "SKILL.md").is_file() or tree_id(output / name) != verified.get(name):
                raise ValueError("发行技能与标签中记录的文件不一致：" + name)
        return output, info, {n: verified[n] for n in names}


def plugin_path(path):
    pieces = path.resolve().parts
    return any(pieces[i:i + 2] in (("plugins", "cache"), ("plugins", "marketplaces"))
               for i in range(len(pieces) - 1))


def canonical(directory, names):
    """Recognize links the skills CLI creates from a host into shared .agents/skills."""
    shared = directory.parent.parent / ".agents" / "skills"
    if directory.name != "skills" or directory.parent.name not in {".claude", ".codex"}:
        return directory
    if not shared.is_dir() or shared.is_symlink() or shared.parent.is_symlink():
        return directory
    present = [directory / n for n in names if exists(directory / n)]
    if present and all((entry.is_symlink() or directory.is_symlink())
                       and (shared / entry.name).is_dir() and not (shared / entry.name).is_symlink()
                       and entry.resolve() == (shared / entry.name).resolve() for entry in present):
        return shared
    return directory


def destination(dest, names):
    if dest:
        parent = canonical(Path(dest).expanduser().absolute(), names)
    else:
        cwd, home = Path.cwd(), Path.home()
        levels = list(dict.fromkeys([cwd, *cwd.parents, home]))
        candidates = []
        for level in levels:
            for name in (".agents", ".claude", ".codex"):
                directory = level / name / "skills"
                if exists(directory / PENDING) or any(exists(directory / n) for n in names):
                    root = canonical(directory, names)
                    if root not in candidates:
                        candidates.append(root)
        script = Path(__file__).resolve()
        loaded = [d for d in candidates if (d / "xys-update/scripts/update.py").resolve() == script]
        if len(loaded) == 1:
            candidates = loaded
        if len(candidates) > 1:
            raise ValueError("找到多份安装，请用 --dest 指定本次使用的技能父目录：\n"
                             + "\n".join(map(str, candidates)))
        if not candidates:
            raise ValueError("当前项目和用户技能目录未找到旧安装。首次安装或自定义位置请指定 --dest <技能父目录>。")
        parent = candidates[0]
    if plugin_path(parent):
        raise ValueError("这是 Claude 插件管理目录，请通过 claude plugin update xys@xyskill 更新。")
    if parent.is_symlink() or any(p.is_symlink() for p in parent.parents if p.name in {".agents", ".codex", ".claude"}):
        raise ValueError("保留链接目录，请核对实际安装位置：" + str(parent))
    return parent


def host_aliases(parent, wanted, check):
    if parent.name != "skills" or parent.parent.name != ".agents":
        return
    for host in (".claude", ".codex"):
        directory = parent.parent.parent / host / "skills"
        if directory.is_symlink() or directory.parent.is_symlink() or canonical(directory, wanted) != parent:
            continue
        for name in wanted:
            entry = directory / name
            if not exists(entry):
                if not check:
                    try:
                        entry.symlink_to(os.path.relpath(parent / name, directory), target_is_directory=True)
                    except OSError as error:
                        raise ValueError("技能目录已核对，宿主入口尚未补齐。请检查权限后重试：" + str(entry)) from error
                print(("可补齐" if check else "已补齐") + "原宿主入口：" + str(entry))


def plan(parent, releases, wanted):
    try:
        old = {name: tree_id(parent / name) if exists(parent / name) else None for name in wanted}
    except ValueError as error:
        raise ValueError("本机安装版本无法确认。" + str(error)) from error
    changes = {n: {"old": oid, "new": wanted[n]} for n, oid in old.items() if oid != wanted[n]}
    previous = {n: oid for n, oid in old.items() if oid}
    legacy = {n: LEGACY.get(n, {}).get(oid) for n, oid in previous.items()}
    unknown = {n for n in changes if old[n] and not legacy[n]}
    exact = releases.tags[0] if not changes else None
    for tag in releases.tags[1:]:
        if not unknown:
            break
        known = releases.trees(tag)
        unknown = {n for n in unknown if known.get(n) != old[n]}
        if previous == {n: oid for n, oid in known.items() if NAME.fullmatch(n)}:
            exact = tag
            break
    if exact:
        print("本机安装与 " + exact + " 一致。")
    elif not previous:
        print("本机该位置尚未安装。")
    else:
        print("本机该位置含以下技能，无法确认为一套完整的工具箱版本：")
        for name in previous:
            state = legacy[name] or ("与目标版一致" if name not in changes else
                                     "未识别或有本地改动" if name in unknown else "已确认的历史发行文件")
            print("  " + name + "　" + state)
    if unknown:
        raise ValueError("保留含本地改动或来源不明的目录，本轮未切换技能：\n"
                         + "\n".join(str(parent / n) for n in sorted(unknown)))
    return changes


@contextmanager
def lock_directory(parent):
    if os.name == "nt":
        import msvcrt
        lockfile = parent / ".xyskill-update.lock"
        if exists(lockfile) and (lockfile.is_symlink() or not lockfile.is_file()):
            raise ValueError("更新锁路径已被占用：" + str(lockfile))
        with lockfile.open("a+b") as handle:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            yield
    else:
        import fcntl
        descriptor = os.open(parent, os.O_RDONLY)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield
        finally:
            os.close(descriptor)


def retire(pending, label):
    saved = pending.with_name(".xyskill-" + label + "-" + uuid.uuid4().hex[:12])
    pending.rename(saved)
    return saved


def rollback(parent):
    pending = parent / PENDING
    if pending.is_symlink() or not pending.is_dir():
        raise ValueError("更新暂存位置异常，请先核对：" + str(pending))
    snapshot = pending / "previous"
    ready = pending / "ready"
    journal = pending / "plan.json"
    if (any(p.is_symlink() for p in (snapshot, ready, journal)) or not snapshot.is_dir()
            or not ready.is_dir() or not journal.is_file()):
        raise ValueError("保留无法识别的暂存目录：" + str(pending))
    changes = json.loads(journal.read_text(encoding="utf-8"))
    if not isinstance(changes, dict) or not all(NAME.fullmatch(n) for n in changes):
        raise ValueError("更新日志无效：" + str(journal))
    for name, change in reversed(list(changes.items())):
        target, old, new = parent / name, snapshot / name, ready / name
        if change["old"] and not exists(old):
            continue  # Original still in place, or already restored.
        if exists(target) and not exists(new):
            if tree_id(target) != change["new"]:
                raise ValueError("升级过程中有人修改了目标，保留现场：" + str(pending))
            target.rename(new)
        if exists(old):
            if exists(target) or old.is_symlink() or not old.is_dir():
                raise ValueError("原技能与现有目标需人工核对：" + str(pending))
            old.rename(target)
    saved = retire(pending, "recovered")
    print("已恢复中断前的安装，恢复记录：" + str(saved))


def apply(parent, source, changes):
    pending = parent / PENDING
    staging = Path(tempfile.mkdtemp(prefix=".xyskill-prepare-", dir=parent))
    try:
        (staging / "previous").mkdir()
        (staging / "ready").mkdir()
        for name, change in changes.items():
            copied = staging / "ready" / name
            shutil.copytree(source / name, copied)
            if tree_id(copied) != change["new"]:
                raise ValueError("新版复制不完整：" + str(copied))
        (staging / "plan.json").write_text(json.dumps(changes), encoding="utf-8")
        staging.rename(pending)
    finally:
        if staging.exists():
            shutil.rmtree(staging)
    try:
        for name, change in changes.items():
            target, saved = parent / name, pending / "previous" / name
            if change["old"]:
                target.rename(saved)
                if tree_id(saved) != change["old"]:
                    raise ValueError("旧技能在更新期间发生变化：" + str(target))
            if exists(target):
                raise ValueError("安装位置在更新期间已被占用：" + str(target))
            (pending / "ready" / name).rename(target)
        for name, change in changes.items():
            if tree_id(parent / name) != change["new"]:
                raise ValueError("安装后文件核对失败：" + str(parent / name))
    except BaseException:
        rollback(parent)
        raise
    saved = retire(pending, "backup")
    if any(c["old"] for c in changes.values()):
        print("旧版完整备份：" + str(saved / "previous"))
    else:
        shutil.rmtree(saved)


def main():
    parser = argparse.ArgumentParser(description="在原技能目录安装或更新 xyskill 工具箱")
    parser.add_argument("--dest", help="技能父目录，可用于自定义位置或首次安装")
    parser.add_argument("--source", help="使用操作者已核实的官方发行 Git 仓库，在本地标签中选择版本")
    parser.add_argument("--check", action="store_true", help="只核对版本及安装状态")
    parser.add_argument("--latest", action="store_true", help="只显示正式发行信息，供插件渠道对照")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="xyskill-release-") as tmp:
        releases = Releases(args.source, Path(tmp))
        source, info, wanted = releases.prepare(Path(tmp))
        tag = releases.tags[0]
        print(("本地发行标签" if args.source else "官方最新发行标签") + "：" + tag + " @ " + releases.commit(tag))
        print("xyskill " + info["version"] + "　" + info.get("notice", ""))
        if info.get("details_url"):
            print("更新说明：" + info["details_url"])
        if args.latest:
            return
        parent = destination(args.dest, wanted)
        print("技能目录：" + str(parent))
        if args.check:
            if exists(parent / PENDING):
                raise ValueError("发现中断的更新，请运行更新以恢复：" + str(parent / PENDING))
            changes = plan(parent, releases, wanted)
            host_aliases(parent, wanted, check=True)
        else:
            parent.mkdir(parents=True, exist_ok=True)
            with lock_directory(parent):
                if exists(parent / PENDING):
                    rollback(parent)
                changes = plan(parent, releases, wanted)
                if changes:
                    apply(parent, source, changes)
                host_aliases(parent, wanted, check=False)
        if not changes:
            print("已是当前版本，全部技能与所选标签一致。")
        else:
            for name, change in changes.items():
                action = "升级" if change["old"] else "安装"
                print(("可" if args.check else "已") + action + " " + name)
            if not args.check:
                practice = parent / "xys-demand-practice"
                if (practice / "scripts" / "rules.py").is_file():
                    print("继续当前案例时，请从刚更新的位置重读需求陪练主文件，再按其中的规则检查接续原案：" + str(practice / "SKILL.md"))
                else:
                    print("请打开新对话加载新版。")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError, tarfile.TarError) as exc:
        sys.exit(str(exc))
