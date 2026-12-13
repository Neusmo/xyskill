"""Read Codex public messages and reconcile registered turns for one case."""

import argparse
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import sys
from typing import Optional
from uuid import UUID

sys.dont_write_bytecode = True
from casefile import (TRANSCRIPT, add_messages, add_write_rule_args, check_write_rules,
                      no_rule_check, note_recent, replace_file, writing)
from workbuddy import chronological


INDEX = "Codex采集记录.json"
PUBLIC = "Codex实发原话.md"
LINK = f"[Codex 实发原话与待核轮次](原始材料/{PUBLIC})"
LINK_NOTE = f"\n> {LINK}。本案 Codex 发言以此页已核的轮次为准，旧手抄供对照。\n".encode("utf-8")
WAITING = "最终答复待实发核对"
COMPLETE = "读者输入和最终答复均已核对"


class ScopeError(ValueError):
    """The available source positively identifies a different scope."""


def uuid(value):
    try:
        if str(UUID(value)) == value:
            return value
    except (AttributeError, TypeError, ValueError):
        pass
    raise ValueError("需要宿主给出的完整会话或轮次 UUID。")


def source_id(source):
    if source.suffix != ".jsonl":
        raise ValueError("Codex 原件应为会话 JSONL。")
    ident = uuid(source.stem[-36:])
    if source.stem != ident and not source.name.startswith("rollout-"):
        raise ValueError("Codex 原件名应含真实会话 UUID。")
    return ident


def source_for(ident, supplied=None):
    if supplied is not None:
        if source_id(supplied) != ident:
            raise ValueError("原件文件名和登记的会话不同。")
        return supplied
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    basename = f"rollout-*-{ident}.jsonl"
    matches = {p.resolve() for p in (home / "sessions").glob(f"*/*/*/{basename}") if p.is_file()}
    matches.update(p.resolve() for p in (home / "archived_sessions").glob(basename) if p.is_file())
    if len(matches) != 1:
        raise ValueError("找不到唯一的会话原件。请指定宿主确认的文件，或从可见对话核对。")
    return matches.pop()


def same_project(value, project):
    return isinstance(value, str) and Path(value).is_absolute() and Path(value).resolve() == project


def events(source):
    with source.open("rb") as stream:
        for line in stream:
            if not line.endswith(b"\n"):
                # The host may be in the middle of writing this event.
                return
            try:
                event = json.loads(line)
            except (UnicodeError, ValueError):
                event = None
            yield event if isinstance(event, dict) else {}


def text_parts(item, kind):
    parts = item.get("content")
    if isinstance(parts, list) and len(parts) == 1 and isinstance(parts[0], dict):
        if parts[0].get("type") == kind:
            return parts[0].get("text")
    return None


def make_row(session, message, role, text, timestamp):
    if (not isinstance(message, str) or not message or message.splitlines() != [message]
            or message.endswith(("\n", "\r")) or not isinstance(text, str) or not text):
        return None
    row = dict(session=session, id=message, role=role, text=text)
    if isinstance(timestamp, str) and timestamp.splitlines() == [timestamp] and not timestamp.endswith(("\n", "\r")):
        row["time"] = timestamp
    return row


@dataclass
class Turn:
    context: list = field(default_factory=list)
    user_rows: dict = field(default_factory=lambda: {"item": [], "event": []})
    final_rows: dict = field(default_factory=lambda: {"item": [], "event": []})
    terminal: str = ""
    final_text: Optional[str] = None
    obscured: bool = False
    last_order: int = 0

    def result(self, project):
        if not self.context or not all(same_project(cwd, project) for cwd in self.context):
            return [], "本轮项目归属无法核对"
        inputs = self.user_rows["item"] or self.user_rows["event"]
        rows = [row for row in inputs if row is not None]
        if not inputs or len(rows) != len(inputs):
            # Keep any independently verified text while making the missing input visible.
            return rows, "读者输入含附件或未识别内容，最终答复待核"
        if self.terminal == "turn_aborted":
            return rows, "已存输入，本轮中断，最终答复待核"
        if not self.terminal:
            return rows, "已存输入，" + WAITING
        finals = self.final_rows["item"] or self.final_rows["event"]
        final = finals[-1] if finals else None
        if self.obscured or not final or final["text"] != self.final_text:
            return rows, "已存输入，公开最终答复与结束事件未能核对"
        return rows + [final], COMPLETE


def logical_turn_id(payload):
    ident = payload.get("turn_id")
    if payload.get("root_turn_id", ident) != ident:
        return None
    try:
        return uuid(ident)
    except ValueError:
        return None


def public_item(payload, session, timestamp):
    if payload.get("thread_id") != session:
        return None
    item = payload.get("item")
    if not isinstance(item, dict):
        return None
    if item.get("type") == "UserMessage":
        return "user_rows", make_row(session, item.get("id"), "user", text_parts(item, "text"), timestamp)
    if (item.get("type") == "AgentMessage" and item.get("phase") == "final_answer"
            and item.get("delivery") is None):
        return "final_rows", make_row(session, item.get("id"), "assistant", text_parts(item, "Text"), timestamp)
    return None


def record(rows, row):
    if row is None:
        rows.append(None)
        return
    for previous in rows:
        if previous is not None and row["id"] == previous["id"]:
            if previous["text"] != row["text"]:
                rows.append(None)
            return
    rows.append(row)


def read_turns(source, session, project):
    if source_id(source) != session:
        raise ScopeError("原件文件名和指定的会话不同。")
    feed = iter(events(source))
    metadata = next(feed, {})
    meta = metadata.get("payload")
    if metadata.get("type") != "session_meta" or not isinstance(meta, dict) or not meta.get("id") or not meta.get("cwd"):
        raise ValueError("原件缺少可识别的会话和项目元信息。")
    if meta["id"] != session or meta.get("parent_thread_id") or not same_project(meta["cwd"], project):
        raise ScopeError("该原件不属于指定项目的读者会话。")

    turns = {}
    current = None
    for order, event in enumerate(feed):
        payload = event.get("payload")
        if not isinstance(payload, dict):
            if current is not None:
                turns[current].obscured = True
            continue
        ident = logical_turn_id(payload)
        kind = payload.get("type")
        if event.get("type") == "turn_context" and ident in turns:
            turns[ident].context.append(payload.get("cwd"))
        if event.get("type") != "event_msg":
            continue
        if kind == "task_started" and ident is not None:
            if current is not None and current != ident and not turns[current].terminal:
                turns[current].obscured = True
            turns.setdefault(ident, Turn()).last_order = order
            current = ident
        elif kind in ("task_complete", "turn_aborted") and ident in turns:
            turn = turns[ident]
            if turn.terminal and (turn.terminal != kind or turn.final_text != payload.get("last_agent_message")):
                turn.obscured = True
            turn.terminal = kind
            turn.final_text = payload.get("last_agent_message")
            if ident == current:
                current = None
        elif kind == "item_completed" and ident in turns and not turns[ident].terminal:
            item = public_item(payload, session, event.get("timestamp"))
            if item is not None:
                channel, row = item
                record(getattr(turns[ident], channel)["item"], row)
        elif kind in ("user_message", "agent_message") and current is not None:
            # Older rollouts used the open root turn to scope these public events.
            if "turn_id" in payload and ident != current:
                continue
            if payload.get("thread_id", session) != session:
                continue
            turn = turns[current]
            role = "user" if kind == "user_message" else "assistant"
            if role == "assistant" and payload.get("phase") != "final_answer":
                continue
            rows = turn.user_rows["event"] if role == "user" else turn.final_rows["event"]
            message = payload.get("id") or f"{current}-{role}-{len(rows) + 1}"
            has_attachments = role == "user" and (payload.get("images") or payload.get("local_images"))
            row = None if has_attachments else make_row(session, message, role, payload.get("message"),
                                                        event.get("timestamp"))
            record(rows, row)
    return turns, current


def registration(args):
    requested = [uuid(value) for value in getattr(args, "turn", None) or []]
    supplied = args.source.expanduser().resolve() if args.source else None
    ident = source_id(supplied) if supplied is not None else uuid(args.session or os.environ.get("CODEX_THREAD_ID"))
    return ident, supplied, requested


def read_selection(args, project, ident, path, requested):
    turns, current = read_turns(source_for(ident, path), ident, project)
    if args.through_current:
        if current is None:
            raise ValueError("找不到仍在进行的本轮，请按 locate 的结果明确指定 --turn。")
        requested = [key for key, turn in turns.items() if turn.last_order <= turns[current].last_order]
    elif not requested:
        if current is None:
            raise ValueError("找不到仍在进行的本轮，请按 locate 的结果明确指定 --turn。")
        requested = [current]
    return restrict_project(turns, requested, project)


def restrict_project(turns, requested, project):
    for key in requested:
        if key in turns and any(cwd is not None and not same_project(cwd, project) for cwd in turns[key].context):
            raise ScopeError("指定轮次的工作项目与会话绑定项目不同。")
    return turns, set(requested)


def store(path, data):
    if path.is_symlink():
        raise ValueError("案例采集文件指向其他位置，请先核对原案。")
    if not path.exists() or path.read_bytes() != data:
        replace_file(path, data)
    if path.read_bytes() != data:
        raise OSError("写入以后读回不一致，请复查原案。")


def save_index(target, archive):
    store(target, (json.dumps(archive, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))


def note_verified_page(original):
    header, newline, body = original.partition(b"\n")
    preface, heading, messages = body.partition(b"\n## ")
    if LINK_NOTE not in preface:
        old_note = f"\n> {LINK}\n".encode("utf-8")
        preface = preface.replace(old_note, LINK_NOTE, 1) if old_note in preface else LINK_NOTE + preface
    return header + (newline or b"\n") + preface + heading + messages


def scan_pending(archive):
    for ident, entry in archive.items():
        cached = entry["turns"]
        pending = [key for key, turn in cached.items() if turn["status"] != COMPLETE]
        if not pending:
            continue
        path = Path(entry["source"]) if entry.get("source") else None
        project = Path(entry["project"])
        try:
            seen, _ = read_turns(source_for(uuid(ident), path), ident, project)
        except (OSError, ValueError):
            for key in pending:
                cached[key]["status"] = "原会话暂不可核，已保留登记和已核原话"
            continue
        for key in pending:
            turn = cached[key]
            rows, status = seen[key].result(project) if key in seen else ([], "该轮尚未从原件核到")
            if rows[:len(turn["rows"])] == turn["rows"]:
                turn.update(rows=rows, status=status)
            else:
                turn["status"] = "本轮原件与已保存原话有异，请在界面核对"


def collect(case, project=None, selection=None, recheck_rules=no_rule_check):
    transcript = case / TRANSCRIPT
    if not transcript.is_file() or transcript.is_symlink():
        raise ValueError("请明确指定已有案例及其本地《对话原文》。")
    materials = case / "原始材料"
    if materials.is_symlink():
        raise ValueError("案例的原始材料目录指向其他位置，请先核对原案。")
    target = materials / INDEX
    public = materials / PUBLIC
    with writing(materials / ".casefile.lock"):
        if target.is_symlink() or public.is_symlink():
            raise ValueError("案例采集文件指向其他位置，请先核对原案。")
        archive = json.loads(target.read_text("utf-8")) if target.exists() else {"sessions": {}}
        sessions = archive["sessions"]
        if selection is not None:
            ident, supplied, requested = selection
            entry = sessions.setdefault(ident, dict(project=str(project), turns={}))
            if entry["project"] != str(project):
                raise ValueError("此会话已按另一个项目登记，请核对归属。")
            if supplied is not None:
                entry["source"] = str(supplied)
            for key in sorted(requested):
                entry["turns"].setdefault(key, dict(rows=[], status="输入和最终答复均待核"))
            # Keep the scope even if the session file or its format is temporarily unavailable.
            recheck_rules()
            save_index(target, archive)
        if not sessions:
            print("本案尚无 Codex 待核轮次。")
            return
        scan_pending(sessions)
        status = []
        rows = []
        for ident, entry in sessions.items():
            for key, turn in entry["turns"].items():
                status.append(f"- 会话 {ident}，轮次 {key}：{turn['status']}。")
                rows.extend(turn["rows"])
        rows = chronological(rows)
        header = ("# Codex 实发原话\n\n" + "\n".join(status) + "\n").encode("utf-8")
        checked = header + b"".join(add_messages(b"", [row]) for row in rows)
        original = note_verified_page(transcript.read_bytes())
        recheck_rules()
        save_index(target, archive)
        store(public, checked)
        if rows:
            original = add_messages(original, rows)
        store(transcript, original)
        print(public)
        print("\n".join(status))
    if selection is not None:
        selected = sessions[selection[0]]["turns"]
        note_recent(case, (row for key in selection[2] for row in selected[key]["rows"]), recheck_rules)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="command", required=True)
    export = subs.add_parser("export", help="输出指定轮次已核对的公开话语 JSON")
    locate = subs.add_parser("locate", help="只读显示宿主轮次和核对状态")
    track = subs.add_parser("track", help="为本案登记指定轮次并核对实发")
    sync = subs.add_parser("sync", help="仅回补指定案例已登记的旧轮次")
    for command in (track, sync):
        command.add_argument("case", type=Path)
        add_write_rule_args(command)
    for command in (export, locate, track):
        source = command.add_mutually_exclusive_group()
        source.add_argument("--session", help="宿主的真实会话 UUID，默认使用 CODEX_THREAD_ID")
        source.add_argument("--source", type=Path, help="确切的 Codex 会话 JSONL 路径")
        command.add_argument("--project", type=Path, required=True, help="此会话绑定的项目目录")
    for command in (export, track):
        choice = command.add_mutually_exclusive_group()
        choice.add_argument("--turn", action="append", help="只选这些已确认相关的轮次，可重复；默认当前轮")
        choice.add_argument("--through-current", action="store_true", help="首轮至当前轮均获准收录时使用")
    args = parser.parse_args()
    if args.command == "sync":
        return collect(args.case.expanduser().resolve(), recheck_rules=check_write_rules(args))
    project = args.project.expanduser().resolve(strict=True)
    if not project.is_dir():
        raise ValueError("请提供会话实际绑定的项目目录。")
    ident, path, requested = registration(args)
    if args.command == "locate":
        turns, current = read_turns(source_for(ident, path), ident, project)
        print(ident)
        for key, turn in turns.items():
            _, status = turn.result(project)
            print(f"{key} {'当前轮，' if key == current else ''}{status}")
        return
    if args.command == "track":
        recheck = check_write_rules(args)
        if not requested:
            _, requested = read_selection(args, project, ident, path, requested)
        else:
            try:
                read_selection(args, project, ident, path, requested)
            except ScopeError:
                raise
            except (OSError, ValueError):
                # The explicit turn can be registered even if the host has not written it yet.
                pass
        return collect(args.case.expanduser().resolve(), project, (ident, path, requested), recheck)
    turns, requested = read_selection(args, project, ident, path, requested)
    if not requested.issubset(turns):
        raise ValueError("有指定轮次尚未从原件核到，请从已发界面核对。")
    rows = []
    for key, turn in turns.items():
        if key not in requested:
            continue
        messages, status = turn.result(project)
        if status != COMPLETE:
            print(f"{key} {status}", file=sys.stderr)
        rows.extend(messages)
    if not rows:
        raise ValueError("选定范围尚无可可靠导出的公开文字。")
    print(json.dumps(chronological(rows), ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError) as error:
        sys.exit(str(error))
