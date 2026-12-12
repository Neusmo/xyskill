"""Save a reader's takeaways and later observations in one Markdown file."""

import argparse
from dataclasses import dataclass
from datetime import date, datetime
import hashlib
from html import escape
import json
from pathlib import Path
import re
import sys
from typing import Optional
from urllib.parse import quote

sys.dont_write_bytecode = True
from casefile import (
    OPENING, TRANSCRIPT, add_write_rule_args, check_write_rules, digest, identity_for, no_rule_check, replace_file,
    writing,
)


INDEX = "我的收获.md"
HEADER = "# 我的收获\n"
ROLES = {"user": "读者", "assistant": "教练"}
STATUS = {"self": "读者自己提出", "prompted": "教练提示后提出", "unobserved": "未观察到运用"}
TURN = re.compile(
    rb"^## (?P<heading>[^\n]*)\n(?:> [^\n]*\n)?"
    rb"<!-- case-(?P<kind>turn|draft) (?P<identity>[0-9a-f]{64}) (?P<checksum>[0-9a-f]{64}) -->\n\n",
    re.M,
)
ENTRY_ID = r"takeaway-[0-9a-f]{24}"
ENTRY = re.compile(r"^<!-- takeaway-entry (" + ENTRY_ID + r") -->\r?$", re.M)
EMPTY_OBSERVATIONS = "### 后来在哪里用过\n\n暂无记录。\n\n"


@dataclass(frozen=True)
class Excerpt:
    session: str
    message_id: str
    role: str
    text: str

    def identity(self):
        return identity_for({"session": self.session, "id": self.message_id, "role": self.role})

    def key(self):
        return [self.identity(), self.text]


@dataclass(frozen=True)
class Turn:
    position: int
    anchor: str
    time: Optional[datetime]


def locate_case(reader, path):
    path = path.expanduser()
    candidates = {candidate.resolve() for candidate in (path, reader / path) if candidate.is_dir()}
    if len(candidates) != 1:
        raise ValueError("请提供唯一、已存在的案例目录，必要时用绝对路径。")
    case = candidates.pop()
    if case == reader or reader not in case.parents:
        raise ValueError("案例须在当前读者自己的目录下。")
    for folder in (case, *case.parents):
        if folder == reader:
            break
        if (folder / OPENING).exists() or (folder / INDEX).exists():
            raise ValueError("路径经过另一个读者目录，请重新核对归属。")
    return case


def turn_end(content, start, checksum):
    """Match the exact saved body, including any original trailing newlines."""
    accumulated = hashlib.sha256()
    cursor = start
    while True:
        newline = content.find(b"\n", cursor)
        if newline == -1:
            return None
        accumulated.update(content[cursor:newline])
        if accumulated.hexdigest().encode("ascii") == checksum:
            return newline
        accumulated.update(b"\n")
        cursor = newline + 1


def time_from_heading(heading, prefix):
    suffix = heading[len(prefix):].decode("utf-8")
    if suffix.startswith(" · "):
        try:
            parsed = datetime.fromisoformat(suffix[3:].replace("Z", "+00:00"))
            return parsed if parsed.utcoffset() is not None else None
        except ValueError:
            pass
    return None


def find_turns(content, excerpts, allow_drafts=False):
    found = {}
    mismatched = set()
    cursor = 0
    for match in TURN.finditer(content):
        if match.start() < cursor:
            continue
        end = turn_end(content, match.end(), match["checksum"])
        if end is None:
            continue
        cursor = end + 1
        if match["kind"] != b"turn" and not allow_drafts:
            continue
        for excerpt in excerpts:
            identity = excerpt.identity()
            if identity.encode("ascii") != match["identity"]:
                continue
            prefix = f"{excerpt.session} · {excerpt.message_id} · {ROLES[excerpt.role]}".encode("utf-8")
            heading = match["heading"]
            if heading != prefix and not heading.startswith(prefix + " · ".encode("utf-8")):
                raise ValueError("消息编号与原档标题不一致，请核对原案。")
            if excerpt.text.encode("utf-8") not in content[match.end():end]:
                mismatched.add(excerpt)
                continue
            checksum = match["checksum"].decode("ascii")
            anchor = "case-turn-" + identity + "-" + checksum
            found.setdefault(excerpt, Turn(match.start(), anchor, time_from_heading(heading, prefix)))
    missing = set(excerpts) - found.keys()
    if missing & mismatched:
        raise ValueError("摘句须逐字出现在该轮已存原话里。")
    if missing:
        raise ValueError("找不到可核对的已存消息。请核对会话、编号和角色；手写原档可用手工回链。")
    return found


def add_anchors(content, turns):
    for turn in sorted(set(turns), key=lambda item: item.position, reverse=True):
        tag = f'<a id="{turn.anchor}"></a>\n\n'.encode("ascii")
        if not content[:turn.position].endswith(tag):
            content = content[:turn.position] + tag + content[turn.position:]
    return content


def literal(value):
    escaped = re.sub(r"([\\`*_{}\[\]()#!|~$])", r"\\\1", escape(value, quote=False))
    escaped = re.sub(r"(?i)\b((?:https?|ftp)):", r"\1&#58;", escaped)
    escaped = re.sub(r"(?i)\b(www)\.", r"\1&#46;", escaped)
    return escaped.replace("@", "&#64;")


def quoted_turn(label, relative, turn, excerpt):
    link = quote(relative.as_posix()) + "#" + turn.anchor
    lines = []
    for line in excerpt.text.split("\n"):
        escaped = re.sub(r"^(\s*(?:\d+)?)([.+\-=])", r"\1\\\2", literal(line))
        lines.append("> " + escaped + "  " if line else ">")
    quotation = "\n".join(lines)
    return f"\n{quotation}\n\n[{label}](<{link}>)\n"


def comes_before(first, second):
    if first.time is not None and second.time is not None and first.time != second.time:
        return first.time < second.time
    return first.position < second.position


def one_line(value):
    if not value.strip() or len(value.splitlines()) != 1 or value.endswith(("\r", "\n")):
        raise argparse.ArgumentTypeError("请填写非空的一行文字。")
    return value


def local_date(value):
    try:
        parsed = date.fromisoformat(value)
        if parsed.isoformat() == value:
            return value
    except ValueError:
        pass
    raise argparse.ArgumentTypeError("日期须为 YYYY-MM-DD。")


def get_excerpt(session, message_id, role, text):
    if session is None and message_id is None and text is None:
        return None
    if not session or not message_id or not text or not text.strip():
        raise ValueError("引用消息要同时给出会话、编号和逐字摘句。")
    return Excerpt(session, message_id, role, text)


def block_key(*values):
    return digest(json.dumps(values, ensure_ascii=False))[:24]


def entry_bounds(content, entry_id):
    starts = list(ENTRY.finditer(content))
    matches = [match for match in starts if match[1] == entry_id]
    ends = list(re.finditer(r"^<!-- /takeaway-entry " + entry_id + r" -->\r?$", content, re.M))
    if not matches and not ends:
        return None
    if len(matches) == len(ends) == 1:
        start, end = matches[0], ends[0]
        if start.end() < end.start() and not any(start.start() < other.start() < end.start() for other in starts):
            return start.end(), end.start()
    raise ValueError("这条收获的 Markdown 边界已损坏，请先核对原文件。")


def read_index(path):
    content = path.read_bytes().decode("utf-8") if path.exists() else HEADER
    if content.lstrip("\ufeff").splitlines()[:1] != [HEADER.rstrip("\n")]:
        raise ValueError(f"原文件不是本读者的《我的收获》，请先核对：{path}")
    return content


def save_or_observe(args, recheck_rules=no_rule_check):
    reader = args.reader.expanduser().resolve(strict=True)
    if not reader.is_dir():
        raise ValueError("请提供已确认的读者目录。")
    case = locate_case(reader, args.case)
    transcript = case / TRANSCRIPT
    index = reader / INDEX
    index_lock = reader / ".takeaways.lock"
    case_lock = case / "原始材料" / ".casefile.lock"
    for path in (transcript, index, index_lock, case_lock.parent, case_lock):
        if path.is_symlink():
            raise ValueError(f"请指定读者目录内的原档文件位置：{path}")
    if not transcript.is_file():
        raise ValueError(f"未找到本案例的{TRANSCRIPT}，请先核对原案。")

    relative = transcript.relative_to(reader)
    case_scope = f"<!-- takeaway-origin-case {block_key(relative.as_posix())} -->"
    excerpt = get_excerpt(args.session, args.id, args.role, args.quote)
    prompt = get_excerpt(args.prompt_session, args.prompt_id, "assistant", args.prompt_quote)
    saving = args.command == "save"
    if saving:
        if not excerpt or (prompt and args.role != "user"):
            raise ValueError("保存收获要引用一条原话；引用教练提示时还需有读者回应。")
        entry_id = "takeaway-" + block_key(relative.as_posix(), excerpt.key())
    else:
        if not excerpt or args.role != "user":
            raise ValueError("补一次观察须引用读者当时的原话。")
        if (args.status == "prompted") != bool(prompt):
            raise ValueError("只有『教练提示后提出』要同时引用这次的教练提示。")
        entry_id = args.takeaway
    first_answer = None if saving else get_excerpt(args.first_session, args.first_id, "user", args.first_quote)
    references = [reference for reference in (excerpt, prompt, first_answer) if reference]
    reference_key = block_key(*(reference.key() for reference in references))

    with writing(index_lock):
        original = read_index(index)
        bounds = entry_bounds(original, entry_id)
        if not saving and bounds is None:
            raise ValueError("当前读者的索引里没有这条收获编号。")
        already_saved = False
        if saving:
            reference_marker = f"<!-- takeaway-references {reference_key} -->"
            if bounds:
                already_saved = reference_marker in original[bounds[0]:bounds[1]].splitlines()
        else:
            entry = original[bounds[0]:bounds[1]]
            if case_scope in entry.splitlines():
                raise ValueError("这是收获的来源案例。请在另一案例核对之后的运用。")
            observation = block_key(relative.as_posix(), excerpt.identity())
            marker = f"<!-- takeaway-observation {observation} {args.status} {reference_key} -->"
            previous = re.search(r"^<!-- takeaway-observation " + observation +
                                 r" (\w+) ([0-9a-f]{24}) -->\r?$", entry, re.M)
            if previous and previous[1] != args.status:
                raise ValueError("这条发言已记过另一观察状态，请核对索引中的原记录。")
            already_saved = previous is not None and previous[2] == reference_key

        recheck_rules()
        with writing(case_lock):
            source = transcript.read_bytes()
            turns = find_turns(source, references, allow_drafts=already_saved)
            if already_saved:
                recheck_rules()
                return entry_id
            if (saving and bounds) or (not saving and previous):
                raise ValueError("这条记录已有摘句或提示出处，请在索引中核对原记录。")
            if prompt and not comes_before(turns[prompt], turns[excerpt]):
                raise ValueError("所引用的教练提示须发生在读者这句原话之前。")
            later = prompt or excerpt
            if first_answer and (not later or not comes_before(turns[first_answer], turns[later])):
                raise ValueError("单独引用的首答须发生在这次提示或后续答复之前。")

            case_name = literal(relative.parent.as_posix())
            if saving:
                body = f"<!-- takeaway-entry {entry_id} -->\n{case_scope}\n{reference_marker}\n\n## {case_name}\n"
                body += quoted_turn(f"{ROLES[args.role]}原话", relative, turns[excerpt], excerpt)
                body += f"\n- 收录日期　{args.date}\n- 原话提出者　{ROLES[args.role]}\n"
                if args.origin:
                    body += f"- 当时情况　{literal(args.origin)}\n"
            else:
                body = f"{marker}\n\n#### {args.date} · {STATUS[args.status]}\n\n- 案例　{case_name}\n"
            if args.note:
                body += f"- 说明　{literal(args.note)}\n"
            if excerpt and not saving:
                body += quoted_turn(f"{ROLES[args.role]}原话", relative, turns[excerpt], excerpt)
            if first_answer:
                body += quoted_turn("读者首答", relative, turns[first_answer], first_answer)
            if prompt:
                body += quoted_turn("在前的教练提示", relative, turns[prompt], prompt)
            if saving:
                suffix = "" if original.endswith("\n\n") else "\n" if original.endswith("\n") else "\n\n"
                updated = original + suffix + body + "\n" + EMPTY_OBSERVATIONS + f"<!-- /takeaway-entry {entry_id} -->\n"
            else:
                start, end = bounds
                if entry.endswith(EMPTY_OBSERVATIONS):
                    entry = entry[:-len("暂无记录。\n\n")]
                updated = original[:start] + entry + body + "\n" + original[end:]

            anchored = add_anchors(source, turns.values())
            recheck_rules()
            if anchored != source:
                replace_file(transcript, anchored)
                if transcript.read_bytes() != anchored:
                    raise OSError(f"写入后未能核对原话锚点：{transcript}")
            if read_index(index) != original:
                raise ValueError("索引刚有别处修改，请重试以保留编辑。")
            replace_file(index, updated.encode("utf-8"))
            if read_index(index) != updated:
                raise OSError(f"写入后未能核对收获索引：{index}")
    return entry_id


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="command", required=True)
    save = subs.add_parser("save", help="从已存原案摘录一条收获")
    save.add_argument("--origin", type=one_line, help="当时的具体情境和先提出的人")
    observe = subs.add_parser("observe", help="在既有收获下补一次观察")
    observe.add_argument("--status", choices=STATUS, required=True)
    observe.add_argument("--first-session", type=one_line)
    observe.add_argument("--first-id", type=one_line)
    observe.add_argument("--first-quote")
    for command in (save, observe):
        command.add_argument("reader", type=Path, help="已确认的读者目录")
        command.add_argument("case", type=Path, help="该读者目录下的案例目录")
        command.add_argument("--session", type=one_line)
        command.add_argument("--id", type=one_line)
        command.add_argument("--role", choices=ROLES, default="user")
        command.add_argument("--quote")
        command.add_argument("--prompt-session", type=one_line)
        command.add_argument("--prompt-id", type=one_line)
        command.add_argument("--prompt-quote")
        command.add_argument("--date", type=local_date, default=date.today().isoformat())
        command.add_argument("--note", type=one_line)
        add_write_rule_args(command)
    observe.add_argument("takeaway", help="save 输出的收获编号")
    args = parser.parse_args()
    if args.command == "observe" and not re.fullmatch(ENTRY_ID, args.takeaway):
        parser.error("请使用 save 输出的完整收获编号。")
    recheck_rules = check_write_rules(args)
    print(save_or_observe(args, recheck_rules))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as error:
        sys.exit(str(error))
