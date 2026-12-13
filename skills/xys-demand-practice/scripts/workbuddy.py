"""Archive confirmed public turns from a verified WorkBuddy session."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sys
from uuid import UUID, uuid4

sys.dont_write_bytecode = True
from casefile import (
    TRANSCRIPT, add_messages, add_write_rule_args, check_write_rules, digest, identity_for, no_rule_check, replace_file,
    note_recent, writing,
)


INDEX = "WorkBuddy采集记录.json"
VERIFIED = "WorkBuddy实发原话.md"
BEFORE = "WorkBuddy核对前对话原文.md"
LINK = "[WorkBuddy 实发原话与待核轮次](原始材料/" + VERIFIED + ")"
VERIFIED_NOTE = "。已核实的 WorkBuddy 正文和待核进度以该页为准。"
VERIFIED_INTRO = "# WorkBuddy 实发原话\n\n下方按公开发言时间排列，同刻或缺时间的发言保留相对顺序。\n\n"
RECEIPT = re.compile(rb"^<!-- case-turn ([0-9a-f]{64}) ([0-9a-f]{64}) -->\n\n", re.M)
BINDING_PREFIX = "WorkBuddy-binding="


def session_id(value):
    if str(UUID(value)) != value:
        raise ValueError("请提供宿主给出的完整会话 UUID。")
    return value


def find_source(args):
    if args.source:
        source = args.source.expanduser().resolve()
        if source.suffix != ".jsonl":
            raise ValueError("WorkBuddy 原会话文件应为「真实会话 UUID.jsonl」。")
        session_id(source.stem)
        return source
    ident = session_id(args.session)
    hits = list((Path.home() / ".workbuddy/projects").glob("*/" + ident + ".jsonl"))
    if len(hits) != 1:
        raise ValueError("按该会话 ID 未找到唯一文件，请提供宿主显示的原文件路径。")
    return hits[0].resolve()


def events(source):
    with source.open("rb") as stream:
        for line in stream:
            # A writer may still be appending the final event.
            if not line.endswith(b"\n"):
                try:
                    event = json.loads(line)
                except (UnicodeError, ValueError):
                    return
            else:
                event = json.loads(line)
            if isinstance(event, dict):
                yield event


def starts_user_turn(event):
    return (event.get("type") == "message" and event.get("role") == "user"
            and (event.get("providerData") or {}).get("startsNewUserRequest") is True)


def input_text(event):
    parts = event.get("content", [])
    if len(parts) != 1 or parts[0].get("type") != "input_text":
        raise ValueError("这轮含附件或未知输入格式。请核对界面可见消息及附件。")
    text = parts[0].get("text", "")
    if text.count("<user_query>") == text.count("</user_query>") == 1:
        match = re.search(r"<user_query>(.*?)</user_query>\s*\Z", text, re.S)
        if match and match[1]:
            return match[1]
    raise ValueError("不能可靠分离该轮用户可见原话，请用界面导出。")


def output_text(event):
    parts = event.get("content", [])
    if len(parts) == 1 and parts[0].get("type") == "output_text" and parts[0].get("text"):
        return parts[0]["text"]
    raise ValueError("最终答复含未知内容格式，请用界面核对。")


def make_row(event, text):
    row = dict(session=event["sessionId"], id=event["id"], role=event["role"], text=text)
    timestamp = event.get("timestamp")
    if type(timestamp) is int:
        timestamp = datetime.fromtimestamp(timestamp / 1000, timezone.utc).isoformat(timespec="milliseconds")
    if timestamp is not None and not isinstance(timestamp, str):
        raise ValueError("宿主时间字段不可识别，请核对界面。")
    if timestamp:
        row["time"] = timestamp
    return row


def chronological(rows):
    # Undated rows keep their place. Stable sorting preserves source order on ties.
    dated = []
    for index, row in enumerate(rows):
        try:
            date = datetime.fromisoformat(row.get("time", "").replace("Z", "+00:00"))
        except ValueError:
            continue
        if date.tzinfo is not None:
            dated.append((index, date.astimezone(timezone.utc), row))
    ordered = list(rows)
    for (index, _, _), (_, _, row) in zip(dated, sorted(dated, key=lambda item: item[1])):
        ordered[index] = row
    return ordered


def render_verified(header, existing, rows):
    messages = {}
    for row in rows:
        identity = identity_for(row)
        if messages.setdefault(identity, row)["text"] != row["text"]:
            raise ValueError("同一条 WorkBuddy 实发消息有两份内容，请核对原件。")

    preserved = {}
    remainder = b""
    if existing:
        if not existing.startswith(VERIFIED_INTRO.encode("utf-8")):
            raise ValueError("无法识别已有 WorkBuddy 实发原话页，请先核对原页。")
        # The status list ends in one newline. The historical formatter starts
        # every saved block with two more, including the first one on the page.
        boundary = existing.find(b"\n\n\n", len(VERIFIED_INTRO.encode("utf-8")))
        if boundary != -1:
            cursor = boundary + 1
            for match in RECEIPT.finditer(existing, cursor):
                if match.start() < cursor:
                    continue
                identity = match[1].decode("ascii")
                row = messages.get(identity)
                if row is None or identity in preserved or match[2] != digest(row["text"]).encode("ascii"):
                    raise ValueError("旧对照页的实发标记与采集记录无法对应，请核对原页。")
                body = row["text"].encode("utf-8") + b"\n"
                if not existing.startswith(body, match.end()):
                    raise ValueError("旧对照页的实发正文与采集记录有异，请核对原页。")
                end = match.end() + len(body)
                # Cut at the known body boundary. Inside it, even an exact copy
                # of another message's receipt is still part of this message.
                preserved[identity] = existing[cursor:end]
                cursor = end
            if not preserved:
                raise ValueError("旧对照页的消息区没有可核对的实发标记，请核对原页。")
            remainder = existing[cursor:]

    blocks = [preserved[identity] if identity in preserved else add_messages(b"", [row])
              for identity, row in messages.items()]
    return header + b"".join(blocks) + remainder


def in_project(event, project):
    cwd = event.get("cwd")
    return isinstance(cwd, str) and Path(cwd).is_absolute() and Path(cwd).resolve() == project


def binding_output(event, token):
    if (event.get("type") != "function_call_result" or event.get("name") != "Bash"
            or event.get("status") != "completed"):
        return False
    output = event.get("output") or {}
    if output.get("type") != "text" or not isinstance(output.get("text"), str):
        return False
    marker = BINDING_PREFIX + token
    lines = output["text"].splitlines()
    nonempty = [line for line in lines if line]
    return nonempty in ([marker], ["Stdout: " + marker, "Stderr: (empty)", "Exit Code: 0", "Signal: (none)"])


def match_current_turn(project, query, token, projects=None):
    """Bind the complete input to this turn's independently generated tool output."""
    if not query.strip() or not re.fullmatch(r"[0-9a-f]{32}", token or ""):
        raise ValueError("请提供本轮完整的读者输入和本轮工具新生成的绑定码。")
    if projects is None:
        projects = Path.home() / ".workbuddy/projects"
    folder = project.as_posix().lstrip("/").replace(":", "").replace("/", "-")
    directory = projects / folder
    if not folder or directory.is_symlink() or not directory.is_dir():
        raise ValueError("找不到绑定项目的 WorkBuddy 会话目录，请用宿主给出的 UUID 或原件。")

    matches = []
    for source in directory.glob("*.jsonl"):
        if source.is_symlink() or not source.is_file():
            continue
        try:
            ident = session_id(source.stem)
        except ValueError:
            continue
        count = 0
        current = None
        bindings = []
        terminated = set()
        for event in events(source):
            data = event.get("providerData") or {}
            if not starts_user_turn(event):
                if event.get("type") == "acp-terminal-state":
                    terminated.update((event.get("requestId"), event.get("rootRequestId")))
                elif (event.get("sessionId") == ident and in_project(event, project)
                      and binding_output(event, token)):
                    bindings.append((data.get("conversationRequestId"), count))
                continue
            count += 1
            current = event
        if bindings:
            matches.append((source, count, bindings, current, terminated))

    if len(matches) == 1:
        source, count, bindings, current, terminated = matches[0]
        if current and current.get("sessionId") == source.stem and in_project(current, project):
            request = (current.get("providerData") or {}).get("conversationRequestId")
            if request and bindings == [(request, count)] and request not in terminated:
                actual = input_text(current)
                if actual == query:
                    return source.resolve(), count
                if query in (actual + "\n", actual + "\r\n"):
                    raise ValueError("输入文件末尾多了一个换行。请按本轮原话重建文件再试，保留原有换行。")
                raise ValueError("已定位本轮，但输入与原话不一致。核对原字、空格和换行后重试。")
    raise ValueError("未能用本轮绑定码和完整输入确认当前宿主请求。请在一次新的 Bash 里只运行 "
                     "python3 scripts/workbuddy.py binding-token，等结果返回后再另一次调用。"
                     "与 sync 或 export 合并、用变量现场取码都无效。也可用宿主明确给出的 UUID 和获准范围。")


def read_turns(source, project, wanted):
    """Identify selected user requests, then accept only their terminal messages."""
    ident = session_id(source.stem)
    turns = {}
    requests = {}
    final_ids = {}
    count = 0
    for event in events(source):
        typ = event.get("type")
        data = event.get("providerData") or {}
        if starts_user_turn(event):
            count += 1
            if count not in wanted:
                continue
            if event.get("sessionId") != ident or not in_project(event, project):
                raise ValueError("该轮的项目或会话 ID 与指定范围不符。")
            request = data.get("conversationRequestId")
            if not request or request in requests:
                raise ValueError("该轮没有唯一的宿主请求 ID。")
            requests[request] = count
            turns[count] = [make_row(event, input_text(event))]
        elif typ == "acp-terminal-state" and event.get("requestId") in requests:
            request = event["requestId"]
            if (event.get("rootRequestId") == request and event.get("stopReason") == "end_turn"
                    and event.get("sessionId", ident) == ident and in_project(event, project)
                    and event.get("parentId")):
                final_ids[request] = event["parentId"]
    if not wanted.issubset(turns):
        raise ValueError(f"本会话只有 {count} 轮读者输入，一问一答算一轮。请核对获准范围。当前输入可用绑定码和原话核定，省略 --last。")
    if final_ids:
        for event in events(source):
            request = (event.get("providerData") or {}).get("conversationRequestId")
            if (request in final_ids and event.get("id") == final_ids[request]
                    and event.get("sessionId") == ident and event.get("type") == "message"
                    and event.get("role") == "assistant" and event.get("status") == "completed"
                    and in_project(event, project)):
                turns[requests[request]].append(make_row(event, output_text(event)))
    return turns


def collect(case, registration=None, recheck_rules=no_rule_check):
    materials = case / "原始材料"
    transcript = case / TRANSCRIPT
    if not transcript.is_file():
        raise ValueError("请先定位到已有案例和对话原文.md。")
    with writing(materials / ".casefile.lock"):
        path = materials / INDEX
        archive = json.loads(path.read_text("utf-8")) if path.exists() else {}
        if registration:
            source, project, first, last = registration
            read_turns(source, project, set(range(first, last + 1)))
            entry = archive.setdefault(source.stem, dict(source=str(source), project=str(project), turns={}))
            if (entry["source"], entry["project"]) != (str(source), str(project)):
                raise ValueError("会话原件或项目与已有登记不同，请核对旧记录。")
            for number in range(first, last + 1):
                entry["turns"].setdefault(str(number), [])
        if not archive:
            recheck_rules()
            print("本案尚未登记 WorkBuddy 轮次，未回补任何原话。请先用 track 登记。")
            return
        all_rows = []
        status = []
        issues = []
        for ident, entry in archive.items():
            source = Path(entry["source"])
            if source.stem != session_id(ident):
                raise ValueError("采集记录里标注的 ID 与原件名不一致。")
            cached = entry["turns"]
            wanted = {int(number) for number in cached}
            try:
                found = read_turns(source, Path(entry["project"]), wanted)
            except (OSError, ValueError) as err:
                # Keep the previously confirmed rows and allow other sessions to sync.
                issues.append(ident + " 的原件仍待核对（" + type(err).__name__ + "）。")
            else:
                for number, rows in found.items():
                    previous = cached[str(number)]
                    if rows[:len(previous)] == previous:
                        cached[str(number)] = rows
                    else:
                        issues.append(ident + " 第 " + str(number) + " 轮原件与已核对记录有异，请核对界面。")
            for number in sorted(wanted):
                rows = cached[str(number)]
                all_rows.extend(rows)
                detail = ("输入和最终答复均已核对" if len(rows) == 2 else
                          "已存输入，最终答复待实发核对" if rows else "输入和最终答复均待核")
                status.append(f"- {ident} 第 {number} 轮，{detail}。")
        all_rows = chronological(all_rows)
        public_file = materials / VERIFIED
        confirmed = sum(len(rows) == 2 for entry in archive.values() for rows in entry["turns"].values())
        progress = f"已登记 {len(status)} 轮，已核对 {confirmed} 轮问答"
        if len(status) > confirmed:
            progress += f"，仍有 {len(status)-confirmed} 轮待核"
        if issues:
            progress += "，部分原件需复查"
        public_header = (VERIFIED_INTRO + progress + "。\n" + "\n".join(status + issues) + "\n").encode("utf-8")
        public = render_verified(public_header, public_file.read_bytes() if public_file.exists() else b"", all_rows)
        original = transcript.read_bytes()
        # Persist the scope before the reply. A later sync can replay interrupted writes.
        recheck_rules()
        replace_file(path, (json.dumps(archive, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
        if LINK.encode("utf-8") not in original:
            note = "\n> " + LINK + VERIFIED_NOTE
            if b"\n## " in original:
                before = materials / BEFORE
                if not before.exists():
                    replace_file(before, original)
                note += "[首次核对前的原档](原始材料/" + BEFORE + ")保留原样。"
            head, split, body = original.partition(b"\n")
            original = head + split + note.encode("utf-8") + b"\n" + body
        # Update only the generated line directly after our link, never a quoted message.
        head, sep, rest = original.partition(b"\n> " + LINK.encode("utf-8"))
        if sep and b"\n## " not in head:
            link, _, body = rest.partition(b"\n")
            prefix = "> **WorkBuddy 核对进度**　".encode("utf-8")
            if body.startswith(prefix):
                body = body.partition(b"\n")[2]
            original = head + sep + link + b"\n" + prefix + (progress + "。\n").encode("utf-8") + body
        if all_rows:
            # Preserve an old manually transcribed version, even when it reused
            # the real ID and the sent message later gained a paragraph.
            for row in all_rows:
                start = ("<!-- case-turn " + identity_for(row) + " ").encode()
                receipt = start + digest(row["text"]).encode() + b" -->"
                exact = receipt + b"\n\n" + row["text"].encode("utf-8") + b"\n"
                if start in original and exact not in original:
                    label = "> 旧录与已核实的实发原话不同，见本页顶部的逐轮核对。\n".encode("utf-8")
                    original = original.replace(start, label + start.replace(b"case-turn", b"case-draft"))
            original = add_messages(original, all_rows)
        for target, content in [(public_file, public), (transcript, original)]:
            if not target.exists() or target.read_bytes() != content:
                replace_file(target, content)
            if target.read_bytes() != content:
                raise OSError("写入后读回不一致：" + str(target))
        print(materials / VERIFIED)
        print("\n".join(status + issues))
        if issues:
            raise ValueError("部分记录待核。已保留原范围、已确认内容和可读的其他轮次。")
    if registration:
        source, _, first, last = registration
        selected = archive[source.stem]["turns"]
        note_recent(case, (row for n in range(first, last + 1) for row in selected[str(n)]), recheck_rules)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="command", required=True)
    export = subs.add_parser("export", help="输出可交给建库记录工具的可见消息 JSON")
    track = subs.add_parser("track", help="登记并核对本案已发生的指定轮次")
    sync = subs.add_parser("sync", help="回补本案过去已登记范围内的实发末答")
    subs.add_parser("binding-token", help="在 WorkBuddy 当前 Bash 工具中生成只用一次的绑定码")
    for cmd in (track, sync):
        cmd.add_argument("case", type=Path)
        add_write_rule_args(cmd)
    for cmd in (export, track):
        group = cmd.add_mutually_exclusive_group(required=True)
        group.add_argument("--session", help="当前宿主提供的真实会话 UUID")
        group.add_argument("--source", type=Path, help="准确的 WorkBuddy 会话 JSONL")
        group.add_argument("--match-input", help="本轮完整原话，按原字和换行核对。默认只登记这一轮")
        group.add_argument("--match-input-file", type=Path,
                           help="没有宿主 ID 时，从 UTF-8 文件或 -（标准输入）读取本轮完整输入")
        cmd.add_argument("--binding-token", help="本轮用 binding-token 工具命令新生成的绑定码")
        cmd.add_argument("--project", type=Path, required=True, help="此会话实际绑定的项目目录")
        cmd.add_argument("--first", type=int, help="从指定轮次开始收录。按完整输入核对时默认为本轮")
        cmd.add_argument("--last", type=int, help="获准收录的最后一轮，按完整输入定位时可自动核定")
    args = parser.parse_args()
    if args.command == "binding-token":
        print(BINDING_PREFIX + uuid4().hex)
        return
    if args.command == "sync":
        recheck_rules = check_write_rules(args)
        return collect(args.case.resolve(), recheck_rules=recheck_rules)
    project = args.project.expanduser().resolve()
    if args.match_input is not None or args.match_input_file is not None:
        if not args.project.expanduser().is_absolute():
            raise ValueError("按完整输入定位时，请提供宿主绑定项目的绝对路径。")
        query = args.match_input
        if query is None:
            query = (sys.stdin.buffer.read() if str(args.match_input_file) == "-"
                     else args.match_input_file.read_bytes()).decode("utf-8")
        source, matched = match_current_turn(project, query, args.binding_token)
        if args.last is not None and args.last != matched:
            raise ValueError(f"已核到第 {matched} 轮，与 --last 不符。只数读者输入，核对范围后省略 --last 重试。")
        args.last = matched
        if args.first is None:
            args.first = matched
    else:
        if args.first is None or args.last is None:
            raise ValueError("按宿主 UUID 或原件取数时，请用 --first 和 --last 指定获准收录的范围。当前输入可用绑定码和原话核定，不猜轮次。")
        source = find_source(args)
    if args.first < 1 or args.last < args.first:
        raise ValueError("需要明确的本案例轮次范围。")
    if args.command == "track":
        recheck_rules = check_write_rules(args)
        return collect(args.case.resolve(), (source, project, args.first, args.last), recheck_rules)
    turns = read_turns(source, project, set(range(args.first, args.last + 1)))
    print(json.dumps([row for rows in turns.values() for row in rows], ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError) as exc:
        sys.exit(str(exc))
