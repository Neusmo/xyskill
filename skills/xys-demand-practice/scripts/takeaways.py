"""Save a reader's takeaways and later observations in one Markdown file."""

import argparse
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import date, datetime
import hashlib
from html import escape, unescape
import json
from pathlib import Path
import re
import sys
from typing import Optional
from urllib.parse import quote, unquote

sys.dont_write_bytecode = True
from casefile import (
    OPENING, TRANSCRIPT, add_write_rule_args, check_write_rules, digest, identity_for, no_rule_check, replace_file,
    writing,
)


INDEX = "我的收获.md"
HEADER = "# 我的收获\n"
ROLES = {"user": "读者", "assistant": "教练"}
STATUS = {"self": "读者自己提出（按可见对话顺序）", "prompted": "教练提示后提出", "unobserved": "未观察到运用"}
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


def saved_blocks(content):
    cursor = 0
    for match in TURN.finditer(content):
        if match.start() < cursor:
            continue
        end = turn_end(content, match.end(), match["checksum"])
        if end is None:
            continue
        cursor = end + 1
        yield match, end


def find_turns(content, excerpts, allow_drafts=False):
    found = {}
    mismatched = set()
    for match, end in saved_blocks(content):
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


def comes_before(first, second, turns, paths):
    a, b = turns[first], turns[second]
    if a.time is not None and b.time is not None and a.time != b.time:
        return a.time < b.time
    if paths[first] == paths[second]:
        return a.position < b.position
    # File offsets do not order two cases. Local fallback transcripts can
    # identify turns in the same conversation even without timestamps.
    def sequence(ref):
        suffix = "输入" if ref.role == "user" else "答复"
        match = re.fullmatch(r"([0-9]+)\." + suffix, ref.message_id)
        if match:
            return int(match[1]), ref.role == "assistant"

    left, right = sequence(first), sequence(second)
    if first.session == second.session and left and right:
        return left < right
    raise ValueError("跨案发言缺少可比时间或同会话轮次。先只记读者原话，用 --note 说明顺序待核。")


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


def review_source(reader, entry, entry_id):
    """Resolve only the original quotation made by save, including existing indexes."""
    match = re.search(r"^((?:>[^\n]*\n)+)\n\[(?:读者|教练)原话\]\(<([^#\n]+)"
                      r"#case-turn-([a-f0-9]{64})-([a-f0-9]{64})>\)$",
                      entry.split("### 后来在哪里用过", 1)[0].replace("\r\n", "\n"), re.M)
    if not match:
        return None
    name = unquote(match[2])
    relative = Path(name)
    lines = [line[2:-2] for line in match[1].split("\n")[:-1]]
    text = unescape(re.sub(r"\\(.)", r"\1", "\n".join(lines)))
    if entry_id != "takeaway-" + block_key(name, [match[3], text]):
        return None
    if relative.is_absolute() or ".." in relative.parts or relative.name != TRANSCRIPT:
        raise ValueError("收获原句的链接超出当前读者目录。")
    path = reader / relative
    if path.resolve() != path or locate_case(reader, path.parent) != path.parent:
        raise ValueError("请核对收获原句的案例路径和读者归属。")
    return path, text, match[3].encode(), match[4].encode()


def repeated_quote(source, content, current, turn):
    """A later verbatim repeat is observable. Whether it helped the reader is not."""
    path, text, identity, checksum = source
    seen = asked = False
    for match, end in saved_blocks(content):
        if match["kind"] != b"turn":
            continue
        body = content[match.end():end]
        if match["identity"] == identity:
            seen = match["checksum"] == checksum and text.encode() in body
            continue
        if not seen:
            continue
        fields = match["heading"].decode().split(" · ")
        if len(fields) not in (3, 4):
            continue
        session, ident, role = fields[:3]
        if role == ROLES["user"]:
            # Do not count the acknowledgement of the original save itself.
            asked = True
        if not asked or role != ROLES["assistant"] or text.encode() not in body:
            continue
        prior = Excerpt(session, ident, "assistant", text)
        if prior.identity().encode() != match["identity"]:
            continue
        prefix = " · ".join(fields[:3]).encode()
        earlier = Turn(match.start(), "", time_from_heading(match["heading"], prefix))
        try:
            if comes_before(prior, current, {prior: earlier, current: turn}, {prior: path, current: None}):
                return prior
        except ValueError:
            continue
    return None


def save_or_observe(args, recheck_rules=no_rule_check):
    reader = args.reader.expanduser().resolve(strict=True)
    if not reader.is_dir():
        raise ValueError("请提供已确认的读者目录。")
    case = locate_case(reader, args.case)
    transcript = case / TRANSCRIPT
    index = reader / INDEX
    index_lock = reader / ".takeaways.lock"
    relative = transcript.relative_to(reader)
    case_scope = f"<!-- takeaway-origin-case {block_key(relative.as_posix())} -->"
    excerpt = get_excerpt(args.session, args.id, args.role, args.quote)
    prompt = get_excerpt(args.prompt_session, args.prompt_id, "assistant", args.prompt_quote)
    prompt_path = transcript
    saving = args.command == "save"
    if saving:
        if not excerpt or (prompt and args.role != "user"):
            raise ValueError("保存收获要引用一条原话；引用教练提示时还需有读者回应。")
        entry_id = "takeaway-" + block_key(relative.as_posix(), excerpt.key())
    else:
        if not excerpt or args.role != "user":
            raise ValueError("补一次观察须引用读者当时的原话。")
        if args.prompt_case:
            if not prompt:
                raise ValueError("指定提示所在案例时，请同时引用该案教练原话。")
            prompt_path = locate_case(reader, args.prompt_case) / TRANSCRIPT
        args.status = args.status or ("prompted" if prompt else "used")
        if (args.status == "prompted") != bool(prompt):
            raise ValueError("只有『教练提示后提出』要同时引用这次的教练提示。")
        entry_id = args.takeaway
    first_answer = None if saving else get_excerpt(args.first_session, args.first_id, "user", args.first_quote)
    paths = {ref: prompt_path if ref == prompt else transcript
             for ref in (excerpt, prompt, first_answer) if ref}
    if index.is_symlink() or index_lock.is_symlink():
        raise ValueError("请指定读者目录内的原始索引。")
    with writing(index_lock):
        original = read_index(index)
        bounds = entry_bounds(original, entry_id)
        if not saving and bounds is None:
            raise ValueError("当前读者的索引里没有这条收获编号。")
        review = None
        if not saving:
            entry = original[bounds[0]:bounds[1]]
            if case_scope in entry.splitlines():
                raise ValueError("这是收获的来源案例。请在另一案例核对之后的运用。")
            observation = block_key(relative.as_posix(), excerpt.identity())
            previous = re.search(r"^<!-- takeaway-observation " + observation +
                                 r" (\w+) ([0-9a-f]{24}) -->\r?$", entry, re.M)
            if not prompt and args.status in ("used", "self") and (not previous or previous[1] == "reviewed"):
                review = review_source(reader, entry, entry_id)
        files = set(paths.values())
        if review:
            files.add(review[0])
        locks = {p: p.parent / "原始材料" / ".casefile.lock" for p in files}
        for path, lock in locks.items():
            if any(p.is_symlink() for p in (path, lock.parent, lock)):
                raise ValueError(f"请指定读者目录内的原档文件位置：{path}")
            if not path.is_file():
                raise ValueError(f"未找到原案文件：{path}")
        recheck_rules()
        with ExitStack() as stack:
            for lock in sorted(locks.values()):
                stack.enter_context(writing(lock))
            sources = {path: path.read_bytes() for path in locks}
            if review:
                earlier_than = first_answer or excerpt
                turn = find_turns(sources[transcript], [earlier_than])[earlier_than]
                prompt = repeated_quote(review, sources[review[0]], earlier_than, turn)
                if prompt:
                    prompt_path = paths[prompt] = review[0]
                    if args.status == "self" and args.note:
                        print("原案有更早的逐字复述。已链接原话，未采纳 self 的附注，请核对。", file=sys.stderr)
                        args.note = None
                    args.status = "reviewed"
            keys = [ref.key() for ref in paths]
            if prompt_path != transcript:
                keys.append(prompt_path.relative_to(reader).as_posix())
            reference_key = block_key(*keys)

            already_saved = False
            if saving:
                reference_marker = f"<!-- takeaway-references {reference_key} -->"
                if bounds:
                    already_saved = reference_marker in original[bounds[0]:bounds[1]].splitlines()
            else:
                marker = f"<!-- takeaway-observation {observation} {args.status} {reference_key} -->"
                if previous and previous[1] != args.status:
                    raise ValueError("这条发言已记过另一观察状态，请核对索引中的原记录。")
                already_saved = previous is not None and previous[2] == reference_key

            turns = {}
            for path, source in sources.items():
                refs = [ref for ref in paths if paths[ref] == path]
                turns.update(find_turns(source, refs, allow_drafts=already_saved))
            if already_saved:
                recheck_rules()
                return entry_id
            if (saving and bounds) or (not saving and previous):
                raise ValueError("这条记录已有摘句或提示出处，请在索引中核对原记录。")
            if prompt and not comes_before(prompt, excerpt, turns, paths):
                raise ValueError("所引用的教练提示须发生在读者这句原话之前。")
            later = excerpt if not saving and args.status == "reviewed" else prompt or excerpt
            if first_answer and not comes_before(first_answer, later, turns, paths):
                raise ValueError("单独引用的首答须发生在这次提示或后续答复之前。")

            case_name = literal(relative.parent.as_posix())
            if saving:
                body = f"<!-- takeaway-entry {entry_id} -->\n{case_scope}\n{reference_marker}\n\n## {case_name}\n"
                body += quoted_turn(f"{ROLES[args.role]}原话", relative, turns[excerpt], excerpt)
                body += f"\n- 收录日期　{args.date}\n- 原话提出者　{ROLES[args.role]}\n"
                if args.origin:
                    body += f"- 当时情况　{literal(args.origin)}\n"
            else:
                label = ("此前教练复述过原句" if args.status == "reviewed"
                         else "换案前已谈过这一点" if prompt_path != transcript
                         else STATUS.get(args.status, "在这次讨论中用过"))
                body = f"{marker}\n\n#### {args.date} · {label}\n\n- 案例　{case_name}\n"
            if args.note:
                body += f"- 说明　{literal(args.note)}\n"
            if excerpt and not saving:
                body += quoted_turn(f"{ROLES[args.role]}原话", relative, turns[excerpt], excerpt)
            if first_answer:
                body += quoted_turn("读者首答", relative, turns[first_answer], first_answer)
            if prompt:
                origin = prompt_path.relative_to(reader)
                label = "在前的教练提示"
                if prompt_path != transcript:
                    kind = "原案中的逐字复述" if args.status == "reviewed" else "换案前的教练原话"
                    label = f"{kind} · {literal(origin.parent.as_posix())}"
                body += quoted_turn(label, origin, turns[prompt], prompt)
            if saving:
                suffix = "" if original.endswith("\n\n") else "\n" if original.endswith("\n") else "\n\n"
                updated = original + suffix + body + "\n" + EMPTY_OBSERVATIONS + f"<!-- /takeaway-entry {entry_id} -->\n"
            else:
                start, end = bounds
                if entry.endswith(EMPTY_OBSERVATIONS):
                    entry = entry[:-len("暂无记录。\n\n")]
                updated = original[:start] + entry + body + "\n" + original[end:]

            for path, source in sources.items():
                anchored = add_anchors(source, [turns[ref] for ref in paths if paths[ref] == path])
                if anchored != source:
                    recheck_rules()
                    replace_file(path, anchored)
                    if path.read_bytes() != anchored:
                        raise OSError(f"写入后未能核对原话锚点：{path}")
            recheck_rules()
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
    observe.add_argument("--status", choices=STATUS, help="顺序不明时省略，只记用过。引用教练提示时默认为 prompted")
    observe.add_argument("--prompt-case", type=Path, help="提示在另一案时，给出那一案的目录")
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
