"""Create a case folder and save exact, reader-visible messages (Python 3)."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from functools import partial
from urllib.parse import quote
from uuid import uuid4


OPENING = "建库记录.md"
OPENING_HEADER = "# 建库记录\n".encode("utf-8")
TRANSCRIPT = "对话原文.md"
FILES = {
    TRANSCRIPT: "# 对话原文\n",
    "信息来源.md": "# 信息来源\n\n逐项记材料名、发布者、日期、链接或本地原件、原文位置和能确认的事实。引用数字就写明谁家的、何时的、按什么单位算。\n",
    "分析记录.md": "# 分析记录\n\n## 这次的经营决定\n\n## 钱怎么算、依据在哪里\n\n## 读者的判断、修正和待查处\n",
    "检查表.md": "# 检查表\n\n| 本例的问题 | 讲到哪里 | 当前有据的事实、出处或已撤回的说法 | 对应发言或分析 |\n| --- | --- | --- | --- |\n",
}


def add_write_rule_args(command):
    command.add_argument("--rules-revision", help="可选，开发试教时核对本轮已读的规则版本")
    command.add_argument("--speak-human", type=Path, help="核对版本时使用的 xys-speak-human SKILL.md 路径")


def no_rule_check():
    """Ordinary saves do not check development rule revisions."""


def check_write_rules(args):
    if args.rules_revision is None:
        return no_rule_check
    from rules import check_revision

    recheck = partial(check_revision, args.rules_revision, speak_human=args.speak_human)
    recheck()
    return recheck


@contextmanager
def writing(lock_path):
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+b") as lock:
        if os.name == "nt":
            import msvcrt
            if os.fstat(lock.fileno()).st_size == 0:
                lock.write(b"0")
                lock.flush()
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            yield
        finally:
            if os.name == "nt":
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(lock, fcntl.LOCK_UN)


def replace_file(path, content):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temp = Path(handle.name)
    try:
        temp.write_bytes(content)
        os.replace(temp, path)
    finally:
        if temp.exists():
            temp.unlink()


def digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def identity_for(row):
    return digest(json.dumps([row["session"], row["id"], row["role"]], ensure_ascii=False))


def add_messages(original, rows):
    if not isinstance(rows, list) or not rows:
        raise ValueError("输入应是按可见顺序排列的非空消息数组。")
    result = original
    for row in rows:
        if not isinstance(row, dict) or set(row) - {"session", "id", "role", "text", "time"}:
            raise ValueError("输入只收 session、id、role、text 和可选的 time。")
        for key in ("session", "id", "role", "text"):
            if not isinstance(row.get(key), str) or not row[key]:
                raise ValueError("每条消息都要有非空的 " + key)
        meta = [row["session"], row["id"], row.get("time", "")]
        if any(not isinstance(v, str) or len(v.splitlines()) > 1 or "\n" in v or "\r" in v for v in meta):
            raise ValueError("会话、消息编号和时间须各占一行。")
        names = {"user": "读者", "assistant": "教练"}
        if row["role"] not in names:
            raise ValueError("role 只收 user 或 assistant。")
        identity = identity_for(row)
        marker = "<!-- case-turn " + identity + " "
        receipt = marker + digest(row["text"]) + " -->"
        if marker.encode() in result:
            if receipt.encode() not in result:
                raise ValueError("同一发言已有不同原文，请保留两版并标明更正。")
            continue
        head = f'\n\n## {row["session"]} · {row["id"]} · {names[row["role"]]}'
        if meta[2]:
            head += " · " + meta[2]
        result += (head + "\n" + receipt + "\n\n" + row["text"] + "\n").encode("utf-8")
    return result


def read_rows(source):
    data = sys.stdin.buffer.read() if source is None or str(source) == "-" else source.read_bytes()
    return json.loads(data.decode("utf-8-sig"))


def read_opening(path):
    data = path.read_bytes()
    if data.decode("utf-8-sig").splitlines()[:1] != ["# 建库记录"]:
        raise ValueError(f"原文件不是本技能的建库记录，请先核对：{path}")
    return data


def note_recent(case, rows, recheck_rules=no_rule_check):
    """Index the newest dated reader turn, never a sync, answer or file mtime."""
    path = case.parent / OPENING
    lock = case.parent / ".opening.lock"
    if not path.is_file() or path.is_symlink() or lock.is_symlink():
        return
    times = []
    for row in rows:
        if row["role"] != "user":
            continue
        try:
            at = datetime.fromisoformat(row.get("time", "").replace("Z", "+00:00"))
            if at.tzinfo:
                times.append(at.astimezone(timezone.utc).isoformat(timespec="microseconds"))
        except (ValueError, OverflowError):
            continue
    if not times:
        return
    stamp = max(times)
    prefix = "**最近讨论**　"
    link = quote((Path(case.name) / TRANSCRIPT).as_posix())
    title = "".join(" " if c in "\r\n" else "\\" + c if c in r"\[]<>*_" else c for c in case.name)
    line = f"{prefix}{stamp}　[{title}](<{link}>)（按读者发言时间，末答见案内）\n"
    with writing(lock):
        try:
            original = read_opening(path)
        except ValueError:
            print("本案原话已写，建库记录格式不同，未更新最近讨论。请核对末轮。", file=sys.stderr)
            return
        first, _, tail = original.partition(b"\n")
        rest = tail.decode("utf-8")
        if rest.startswith(prefix):
            old, sep, rest = rest.partition("\n")
            previous, _, label = old[len(prefix):].partition("　")
            if not sep or not label.endswith("（按读者发言时间，末答见案内）") or previous >= stamp:
                return
        updated = first + b"\n" + (line + rest).encode("utf-8")
        recheck_rules()
        replace_file(path, updated)
        if read_opening(path) != updated:
            raise OSError(f"未能核对最近讨论：{path}")


def record_opening(path, rows, progress, recheck_rules=no_rule_check):
    if not progress.strip() or len(progress.splitlines()) != 1:
        raise ValueError("请用一行写清实际完成和下一步。")
    # Validate the complete batch before creating any directories.
    add_messages(b"", rows)
    with writing(path.parent / ".opening.lock"):
        original = read_opening(path) if path.exists() else OPENING_HEADER
        updated = add_messages(original, rows)
        recheck_rules()
        if updated != original:
            updated += ("\n**当时进度**　" + progress.strip() + "\n").encode("utf-8")
            replace_file(path, updated)
        if read_opening(path) != updated:
            raise OSError(f"写入后未能核对建库记录：{path}")


def new_case(case, opening=None, recheck_rules=no_rule_check):
    transcript = case / TRANSCRIPT
    with writing(case / "原始材料" / ".casefile.lock"):
        recheck_rules()
        for name, initial in FILES.items():
            path = case / name
            if not path.exists():
                replace_file(path, initial.encode("utf-8"))
        if opening is not None:
            # Preserve the exact checkpoint as it stood when this case began.
            snapshot = case / "原始材料" / OPENING
            if not snapshot.exists():
                replace_file(snapshot, read_opening(opening))
            link = "[建库到开讲前的逐轮原话](原始材料/建库记录.md)"
            original = transcript.read_bytes()
            if link.encode("utf-8") not in original:
                intro = ("\n" + link + "\n").encode("utf-8")
                if original.strip() == FILES[TRANSCRIPT].strip().encode("utf-8"):
                    intro += read_opening(snapshot).partition(b"\n")[2]
                replace_file(transcript, original + intro)


def open_case(case, opening, recheck_rules=no_rule_check):
    relative = case.relative_to(opening.parent)
    if not relative.parts or opening.name != OPENING:
        raise ValueError("请指定该读者的建库记录.md，以及同一读者目录下独立的案例文件夹。")
    with writing(opening.parent / ".opening.lock"):
        original = read_opening(opening)
        recheck_rules()
        new_case(case, opening, recheck_rules)
        link = f"[查看{TRANSCRIPT}](<{quote((relative / TRANSCRIPT).as_posix())}>)"
        if link.encode("utf-8") not in original:
            note = f"\n**案例位置**　{relative.as_posix()}。首讲的送达情况见案中原话。{link}\n"
            replace_file(opening, original + note.encode("utf-8"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("session", help="宿主未提供真实 ID 时，为当前新会话生成独立本地标记")
    new = sub.add_parser("new")
    new.add_argument("case", type=Path)
    new.add_argument("--opening", type=Path, help="本读者的建库记录.md")
    append = sub.add_parser("append")
    append.add_argument("case", type=Path)
    append.add_argument("--input", type=Path, help="UTF-8 JSON array; defaults to stdin")
    for command in (new, append):
        add_write_rule_args(command)
    args = parser.parse_args()
    if args.command == "session":
        print("本地会话-" + str(uuid4()))
        return
    case = args.case.expanduser().resolve()
    if args.command == "new":
        recheck_rules = check_write_rules(args)
        if args.opening is None:
            new_case(case, recheck_rules=recheck_rules)
        else:
            open_case(case, args.opening.expanduser().resolve(), recheck_rules)
        print(case)
        return

    transcript = case / TRANSCRIPT
    if not transcript.is_file():
        raise ValueError("找不到对话原文.md。先找到原案，或确认新案位置后执行 new。")
    rows = read_rows(args.input)
    recheck_rules = check_write_rules(args)
    with writing(case / "原始材料" / ".casefile.lock"):
        original = transcript.read_bytes()
        result = add_messages(original, rows)
        recheck_rules()
        if result != original:
            replace_file(transcript, result)
        if transcript.read_bytes() != result:
            raise OSError(f"写入后未能核对案例原话：{transcript}")
    if result != original:
        note_recent(case, rows, recheck_rules)
    print(transcript)


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    try:
        main()
    except (OSError, ValueError) as error:
        sys.exit(str(error))
