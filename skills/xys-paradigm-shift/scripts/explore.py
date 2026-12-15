"""交叉组合、按参与者行动更新情境、汇总主观概率。Python 3.9+。"""
import argparse
from collections import Counter, deque
from itertools import combinations
import json
import math
from pathlib import Path
import random
import sys


def require(ok, why):
    if not ok:
        raise ValueError(why)


def tags(data):
    require(isinstance(data, list) and all(isinstance(s, str) and s.strip() for s in data), "标签须为非空字符串组成的数组")
    return frozenset(data)


def option(obj):
    if isinstance(obj, str):
        obj = {"name": obj}
    require(isinstance(obj, dict) and isinstance(obj.get("name"), str) and obj["name"].strip(), "每个选项需要名称")
    require(not set(obj).difference({"name", "need", "give", "block"}), "选项只支持 name, need, give, block")
    return (obj["name"], *(tags(obj.get(k, [])) for k in ("need", "give", "block")))


def unpack(index, axes):
    chosen = []
    for axis in reversed(axes):
        index, n = divmod(index, len(axis))
        chosen.append(axis[n])
    return chosen[::-1]


def missing(chosen, known):
    """要求前一步真正能交付后一步的前提，避免循环自证。"""
    if any(o[3] & known.union(*(x[2] for x in chosen)) for o in chosen):
        return None
    pending = list(chosen)
    while pending:
        ready = [o for o in pending if o[1] <= known]
        if not ready:
            return frozenset().union(*(o[1] for o in pending)) - known
        known = known.union(*(o[2] for o in ready))
        pending = [o for o in pending if o not in ready]
    return frozenset()


def spread(rows, n, rng):
    """先覆盖没出现过的单项，再覆盖没出现过的配对。只用于阅读顺序。"""
    rows = list(rows)
    rng.shuffle(rows)
    single, pairs, result = set(), set(), []
    def key(row):
        names = row[1]
        return (sum((i, v) not in single for i, v in enumerate(names)),
                sum(p not in pairs for p in combinations(enumerate(names), 2)))
    for _ in range(min(len(rows), n)):
        row = max(rows, key=key)
        rows.remove(row)
        code, names, gap = row
        single.update(enumerate(names))
        pairs.update(combinations(enumerate(names), 2))
        result.append({"id": code, "pick": names, "missing": gap})
    return result


def mix(data, args):
    require(set(data) <= {"axes", "given"} and isinstance(data.get("axes"), dict) and len(data["axes"]) >= 2, "需要至少两个 axes")
    axes = []
    for label, values in data["axes"].items():
        require(isinstance(values, list) and values and label.strip(), "轴和选项不能为空")
        items = list(map(option, values))
        require(len(set(x[0] for x in items)) == len(items), "轴内名称重复 " + label)
        axes.append(items)
    given = tags(data.get("given", []))
    total = math.prod(map(len, axes))
    require(total <= sys.maxsize, "组合空间太大，请拆分维度")
    rng = random.Random(args.seed)
    if args.ids:
        require(all(1 <= i <= total for i in args.ids), "编号越界")
        indices = [i-1 for i in dict.fromkeys(args.ids)]
    else:
        indices = range(total) if total <= args.limit else rng.sample(range(total), args.limit)
    fits, near, counts = [], [], Counter()
    for idx in indices:
        choice = unpack(idx, axes)
        gap = missing(choice, given)
        if gap is None:
            counts["conflict"] += 1
        elif len(gap) > 1:
            counts["more_gaps"] += 1
        else:
            counts["one_gap" if gap else "connected"] += 1
            (near if gap else fits).append((idx+1, [c[0] for c in choice], sorted(gap)))
    return dict(axes=list(data["axes"]), space=total, checked=len(indices), counts=dict(counts), seed=args.seed,
                connected=spread(fits, args.take, rng), one_gap=spread(near, args.gaps, rng))


def chance(x):
    require(type(x) in (int, float) and 0 <= x <= 1, "概率应在 0 到 1 之间")
    return x


def odds(data):
    require(set(data) == {"scope", "weights", "events"} and data["scope"] and data["events"], "需要 scope, weights 和 events")
    weights = data["weights"]
    require(isinstance(weights, dict) and abs(sum(map(chance, weights.values())) - 1) < 1e-9, "互斥且覆盖全部情境的权重之和须为 1")
    out = {}
    for label, by_state in data["events"].items():
        require(isinstance(by_state, dict) and set(by_state) == set(weights), "每件事均须覆盖所有情境 " + label)
        probs = {k: chance(p) for k, p in by_state.items()}
        value = sum(weights[k] * p for k, p in probs.items())
        out[label] = {"estimate": round(value, 8), "given_state": probs}
    return {"scope": data["scope"], "subjective_weights": weights, "events": out}


def react(data, args):
    """按条件枚举可接续的行动。每个观察项记录一条最短出现路径和一条撤销路径。"""
    require(set(data) == {"start", "moves", "watch"}, "需要 start, moves 和 watch")
    start, watch = tags(data["start"]), tags(data["watch"])
    require(watch and isinstance(data["moves"], list) and data["moves"], "请提供观察项和行动")
    require(args.steps > 0 and args.limit > 0, "步数和状态上限须为正")
    moves = {}
    for row in data["moves"]:
        require(isinstance(row, dict) and set(row) <= {"by","do","need","block","add","drop"},
                "行动只支持 by, do, need, block, add, drop")
        require(all(isinstance(row.get(k), str) and row[k].strip() for k in ("by","do")), "须写明谁做什么")
        label = row["do"]
        require(label not in moves, "行动名称须唯一 " + label)
        need, block, add, drop = (tags(row.get(k, [])) for k in ("need","block","add","drop"))
        require((add or drop) and not (need & block or add & drop), "空行动或自相矛盾 " + label)
        moves[label] = (row["by"], need, block, add, drop)
    skip = set(args.skip or [])
    require(skip <= moves.keys(), "找不到要跳过的行动")
    todo, seen = deque([(start, ())]), {start}
    changes = {w: {"initial": w in start, "on": None, "off": None} for w in sorted(watch)}
    cuts, outcomes, examples = set(), 0, []
    while todo:
        state, path = todo.popleft()
        acted = False
        for label, (who, need, block, add, drop) in moves.items():
            if label in skip or not need <= state or block & state:
                continue
            nxt = (state - drop) | add
            if nxt == state:
                continue
            acted = True
            if len(path) >= args.steps:
                if nxt not in seen:
                    cuts.add("steps")
                continue
            if nxt not in seen and len(seen) >= args.limit:
                cuts.add("limit")
                continue
            route = path + (who + " · " + label,)
            for w in (state ^ nxt) & watch:
                key = "on" if w in nxt else "off"
                if changes[w][key] is None:
                    changes[w][key] = list(route)
            if nxt not in seen:
                seen.add(nxt)
                todo.append((nxt, route))
        if not acted:
            outcomes += 1
            if len(examples) < 6:
                examples.append({"path":list(path), "holds":sorted(state & watch)})
    return {"states":len(seen), "cutoffs":sorted(cuts), "skipped":sorted(skip),
            "changes":changes, "stops":outcomes, "examples":examples}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(required=True, dest="mode")
    exp = sub.add_parser("mix", help="组合选项，按差异取样供人判断")
    exp.add_argument("file", type=Path)
    exp.add_argument("--seed", type=int, default=17)
    exp.add_argument("--limit", type=int, default=50000, help="超出时不放回抽样")
    exp.add_argument("--take", type=int, default=24)
    exp.add_argument("--gaps", type=int, default=8)
    exp.add_argument("--ids", type=int, nargs="+", help="只复查指定的组合编号")
    sub.add_parser("odds", help="汇总互斥情境下的主观概率").add_argument("file", type=Path)
    dyn = sub.add_parser("react", help="检查参与者依次行动时，哪些条件会出现或消失")
    dyn.add_argument("file", type=Path)
    dyn.add_argument("--steps", type=int, default=12)
    dyn.add_argument("--limit", type=int, default=20000)
    dyn.add_argument("--skip", nargs="+", action="extend", help="排除指定行动。可重复使用，各组累加")
    args = parser.parse_args()
    try:
        data = json.loads(args.file.read_text(encoding="utf-8"))
        require(isinstance(data, dict), "输入应为 JSON 对象")
        if args.mode == "mix":
            require(args.limit > 0 and min(args.take, args.gaps) >= 0, "检查量须为正，抽读量不能为负")
            result = mix(data, args)
        elif args.mode == "react":
            result = react(data, args)
        else:
            result = odds(data)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except (ValueError, TypeError, KeyError, AttributeError, OSError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
