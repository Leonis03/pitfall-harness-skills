#!/usr/bin/env python3
"""Analyze and trim Claude Code conversation JSONL files to resolve branch conflicts.

Usage:
  analyze.py <jsonl_path>                    # Show all branches
  analyze.py <jsonl_path> --extract <line>   # Extract branch containing that line number
  analyze.py <jsonl_path> --extract-tip <N>  # Extract the Nth longest branch (1=longest)
"""

import json
import sys
import argparse
from collections import defaultdict
from pathlib import Path


# Session JSONL is UTF-8. A bare open() uses the locale encoding, which is GBK
# (cp936) on a Chinese Windows: the read fails with UnicodeDecodeError, or worse,
# decodes and the trimmed file is written back in GBK -- corrupting the very
# session this script repairs. So both sides name UTF-8, and the write keeps LF.
def load_jsonl(path):
    entries = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.rstrip()
            if not line:
                continue
            try:
                entries.append((line, json.loads(line)))
            except json.JSONDecodeError:
                entries.append((line, None))
    return entries


def build_index(entries):
    uuid_to_idx = {}
    children = defaultdict(list)
    for i, (raw, obj) in enumerate(entries):
        if obj and "uuid" in obj:
            uuid_to_idx[obj["uuid"]] = i
        if obj and "parentUuid" in obj:
            children[obj["parentUuid"]].append(i)
    return uuid_to_idx, children


def trace_back(entries, uuid_to_idx, start_idx):
    chain = set()
    idx = start_idx
    visited = set()
    while idx is not None and idx >= 0:
        obj = entries[idx][1]
        if obj is None:
            break
        uuid = obj.get("uuid", "")
        if uuid in visited:
            break
        visited.add(uuid)
        chain.add(uuid)
        parent = obj.get("parentUuid", "")
        if parent and parent in uuid_to_idx:
            idx = uuid_to_idx[parent]
        else:
            break
    return chain


def get_content_preview(obj, max_len=80):
    msg_type = obj.get("type", "")
    if msg_type not in ("user", "assistant"):
        return ""
    msg = obj.get("message", {})
    content = msg.get("content", "")
    if isinstance(content, str):
        return content[:max_len]
    if isinstance(content, list):
        for item in content:
            if isinstance(item, dict):
                if item.get("type") == "text":
                    return item.get("text", "")[:max_len]
                if item.get("type") == "thinking":
                    return "[thinking]"
    return ""


# WHAT IS NOT A BRANCH
#
# Two shapes in a perfectly linear session look like forks to a naive
# "parent with several children" scan. Measured on a Claude Code 2.x session
# with no rewind at all: the naive scan reported 7 branch points and 31 tips,
# and extracting the "deepest" one dropped 7 tool results, leaving tool_use
# blocks without a tool_result: the output is gone from the file, and the
# Messages API requires every tool_use to be answered by a tool_result.
#
# 1. Records that are not messages sit between two messages: attachments
#    (hook output, reminders) chain through parentUuid like messages do. A
#    message whose only child is an attachment is not a leaf, so the tree is
#    built over messages, skipping such records (build_message_tree).
# 2. Parallel tool calls. One API response with three tool_use blocks is
#    written as a chain of assistant records, one block each:
#
#      thinking -> tool_use A -> tool_use B -> tool_use C -> result C -> ...
#                      |             |
#                   result A      result B
#
#    Each result hangs off the record holding its tool_use, and the
#    conversation goes on from whichever result was written LAST -- the call
#    that finished last, not the last call. Measured: in 4 of 16 real sessions
#    the last call (B) finished first and the conversation went on from result
#    A, so the whole "tool_use B -> result B" limb hung off the chain:
#
#      thinking -> tool_use A -> result A -> ...
#                      |
#                  tool_use B -> result B
#
#    A rule that looked only at childless results next to a continuing sibling
#    missed that limb, and the extraction dropped tool_use B together with its
#    result, so no orphan tool_use was left for a check to find.
#
#    So the unit is the API response: every assistant record sharing one
#    message.id, plus the tool results answering it (response_groups). A
#    member whose subtree never leaves the response is a side record
#    (find_side_results): not a branch point, not a tip. An extraction keeps
#    every member of a response that has a record on the chosen chain.

MSG_TYPES = ("user", "assistant")


def is_msg(obj):
    return bool(obj) and obj.get("type") in MSG_TYPES


def content_blocks(obj):
    content = (obj.get("message") or {}).get("content")
    return [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []


def tool_use_ids(obj):
    return {b.get("id") for b in content_blocks(obj) if b.get("type") == "tool_use"}


def tool_result_ids(obj):
    """The tool_use ids a user record answers; empty unless it holds only tool results."""
    if not obj or obj.get("type") != "user":
        return set()
    blocks = content_blocks(obj)
    if not blocks or any(b.get("type") != "tool_result" for b in blocks):
        return set()
    return {b.get("tool_use_id") for b in blocks}


def message_parent(entries, uuid_to_idx, idx):
    """The nearest ancestor of entries[idx] that is a message, or None at the root."""
    seen = set()
    parent = entries[idx][1].get("parentUuid")
    while parent and parent in uuid_to_idx and parent not in seen:
        seen.add(parent)
        pidx = uuid_to_idx[parent]
        pobj = entries[pidx][1]
        if is_msg(pobj):
            return pidx
        parent = pobj.get("parentUuid") if pobj else None
    return None


def build_message_tree(entries, uuid_to_idx):
    """Map each message's index (None for roots) to its message children's indices."""
    msg_children = defaultdict(list)
    for i, (raw, obj) in enumerate(entries):
        if is_msg(obj):
            msg_children[message_parent(entries, uuid_to_idx, i)].append(i)
    return msg_children


def response_groups(entries, uuid_to_idx, msg_children):
    """Map a message index to its response key, for every member of a parallel-call response.

    A response is the assistant records sharing one message.id, plus the user
    records holding only tool results that answer its tool_use blocks and hang
    off one of its records. Responses with a single assistant record are left
    out: they have no parallel calls to split.
    """
    by_id = defaultdict(list)
    for i, (raw, obj) in enumerate(entries):
        if obj and obj.get("type") == "assistant":
            mid = (obj.get("message") or {}).get("id")
            if mid:
                by_id[mid].append(i)
    group = {}
    for mid, members in by_id.items():
        if len(members) < 2:
            continue
        uses = set()
        for i in members:
            uses |= tool_use_ids(entries[i][1])
        if not uses:
            continue
        for i in members:
            group[i] = mid
        for i in members:
            for c in msg_children.get(i, ()):
                ids = tool_result_ids(entries[c][1])
                if ids and ids <= uses:
                    group[c] = mid
    return group


def find_side_results(entries, uuid_to_idx, msg_children):
    """Indices of the records of a parallel-call response that the conversation does not go through.

    Within one response, a member "continues" when some message below it lies
    outside the response. Members that do not continue are side records. If no
    member continues (the session stopped inside the response), the member
    written last stands in for the continuation, and only the others are side.
    """
    group = response_groups(entries, uuid_to_idx, msg_children)
    members_of = defaultdict(list)
    for i, key in group.items():
        members_of[key].append(i)

    continues = {}

    def reaches_out(i):
        if i not in continues:
            continues[i] = False  # cycle guard; parentUuid loops are corrupt input
            continues[i] = any(
                group.get(c) != group[i] or reaches_out(c)
                for c in msg_children.get(i, ())
            )
        return continues[i]

    side = set()
    for key, members in members_of.items():
        flowing = [i for i in members if reaches_out(i)]
        if flowing:
            side.update(i for i in members if i not in flowing)
        else:
            leaves = [i for i in members if not msg_children.get(i)]
            last = max(leaves) if leaves else None
            on_path = set(trace_back_idx(entries, uuid_to_idx, last)) if last is not None else set()
            side.update(i for i in members if i not in on_path)
    return side, group


def trace_back_idx(entries, uuid_to_idx, start_idx):
    """Indices from start_idx up to the root, following parentUuid."""
    return [uuid_to_idx[u] for u in trace_back(entries, uuid_to_idx, start_idx) if u in uuid_to_idx]


def find_branch_tips(entries, uuid_to_idx, msg_children, side):
    tips = []
    for idx, (raw, obj) in enumerate(entries):
        if not is_msg(obj) or idx in side or msg_children.get(idx):
            continue
        chain = trace_back(entries, uuid_to_idx, idx)
        depth = sum(1 for u in chain if is_msg(entries[uuid_to_idx[u]][1]))
        tips.append((idx, depth, obj.get("uuid", "")))
    tips.sort(key=lambda x: -x[1])
    return tips


def find_branch_points(entries, msg_children, side):
    points = []
    for parent_idx, kids in msg_children.items():
        kids = [c for c in kids if c not in side]
        if len(kids) > 1:
            parent_uuid = entries[parent_idx][1].get("uuid") if parent_idx is not None else None
            points.append((parent_idx, parent_uuid, kids))
    points.sort(key=lambda x: (x[0] if x[0] is not None else -1))
    return points


def extract_branch(entries, uuid_to_idx, chain_uuids, side, group):
    # Keep the side records of every response that has a record on the chain,
    # and the non-message records (attachments) between them and the chain,
    # so each kept record still finds its parent in the file.
    on_chain = {group[uuid_to_idx[u]] for u in chain_uuids if uuid_to_idx.get(u) in group}
    keep = set(chain_uuids)
    for i in side:
        if group.get(i) not in on_chain:
            continue
        path = []
        uuid = entries[i][1].get("uuid")
        while uuid and uuid not in keep and uuid in uuid_to_idx and uuid not in path:
            path.append(uuid)
            uuid = entries[uuid_to_idx[uuid]][1].get("parentUuid")
        if uuid in keep:
            keep.update(path)
    side_uuids = keep - set(chain_uuids)
    output = []
    for i, (raw, obj) in enumerate(entries):
        if obj is None:
            continue
        uuid = obj.get("uuid", "")
        parent = obj.get("parentUuid", "")
        msg_type = obj.get("type", "")
        msg_id = obj.get("messageId", "")

        if uuid in chain_uuids:
            output.append(raw)
        elif uuid in side_uuids:
            output.append(raw)
        elif msg_type == "system" and parent in chain_uuids:
            output.append(raw)
        elif msg_type == "file-history-snapshot" and msg_id in chain_uuids:
            output.append(raw)
    return output


def lost_tool_results(entries, output_lines):
    """tool_use ids of a kept response that are answered in the input but not in the output.

    Expected calls come from the input, per response (message.id) present in the
    output: a check that read the tool_use blocks off the output alone would
    miss a call dropped together with its result.
    """
    answered = set()
    for raw, obj in entries:
        answered |= tool_result_ids(obj)
    kept_ids, results = set(), set()
    for line in output_lines:
        obj = json.loads(line)
        if obj.get("type") == "assistant":
            kept_ids.add((obj.get("message") or {}).get("id") or obj.get("uuid"))
        results |= tool_result_ids(obj)
    expected = set()
    for raw, obj in entries:
        if obj and obj.get("type") == "assistant" and \
                ((obj.get("message") or {}).get("id") or obj.get("uuid")) in kept_ids:
            expected |= tool_use_ids(obj)
    return (expected & answered) - results


def analyze(path):
    entries = load_jsonl(path)
    uuid_to_idx, _ = build_index(entries)
    msg_children = build_message_tree(entries, uuid_to_idx)
    side, _ = find_side_results(entries, uuid_to_idx, msg_children)

    branch_points = find_branch_points(entries, msg_children, side)
    tips = find_branch_tips(entries, uuid_to_idx, msg_children, side)

    print(f"File: {path}")
    print(f"Total lines: {len(entries)}")
    print(f"Branch points: {len(branch_points)}")
    print(f"Branch tips (leaf nodes): {len(tips)}")
    print(f"Parallel-call side records (one response, not branches): {len(side)}")
    print()

    if not branch_points:
        print("No branches found — conversation is linear.")
        return

    print("=" * 70)
    print("BRANCH POINTS")
    print("=" * 70)
    for parent_idx, parent_uuid, child_indices in branch_points:
        parent_obj = entries[parent_idx][1] if parent_idx is not None else None
        preview = get_content_preview(parent_obj) if parent_obj else "(root)"
        print(f"\n  L{parent_idx + 1 if parent_idx is not None else '?'}: "
              f"{parent_obj.get('type', '?') if parent_obj else '?'} — {preview}")
        for ci in child_indices:
            cobj = entries[ci][1]
            cpreview = get_content_preview(cobj)
            print(f"    → L{ci + 1}: {cobj.get('type', '')} — {cpreview}")

    print()
    print("=" * 70)
    print("BRANCH TIPS (ordered by depth, deepest first)")
    print("=" * 70)
    for rank, (idx, depth, uuid) in enumerate(tips, 1):
        obj = entries[idx][1]
        preview = get_content_preview(obj)
        msg_type = obj.get("type", "")
        ts = obj.get("timestamp", "")
        print(f"\n  #{rank} L{idx + 1} (depth={depth}, type={msg_type}, ts={ts})")
        print(f"     {preview}")

    print()
    print("=" * 70)
    print("USAGE")
    print("=" * 70)
    print(f"  Extract branch by line:  python3 {sys.argv[0]} {path} --extract <LINE>")
    print(f"  Extract deepest branch:  python3 {sys.argv[0]} {path} --extract-tip 1")


def do_extract(path, target_idx, out_path=None):
    entries = load_jsonl(path)
    uuid_to_idx, _ = build_index(entries)
    side, group = find_side_results(entries, uuid_to_idx, build_message_tree(entries, uuid_to_idx))

    chain_uuids = trace_back(entries, uuid_to_idx, target_idx)
    output_lines = extract_branch(entries, uuid_to_idx, chain_uuids, side, group)

    if out_path is None:
        p = Path(path)
        out_path = str(p.parent / (p.stem + ".trimmed" + p.suffix))

    backup_path = str(Path(path).parent / (Path(path).stem + ".original" + Path(path).suffix))
    import shutil
    if not Path(backup_path).exists():
        shutil.copy2(path, backup_path)
        print(f"Backup: {backup_path}")

    with open(out_path, "w", encoding="utf-8", newline="\n") as f:
        for line in output_lines:
            f.write(line + "\n")

    print(f"Extracted {len(output_lines)} lines (from {len(entries)} total)")
    print(f"Output:  {out_path}")

    tip_obj = entries[target_idx][1]
    preview = get_content_preview(tip_obj)
    print(f"Tip:     L{target_idx + 1} — {preview}")

    # A tool_use whose answer exists in the input but not in the output is data
    # the trim destroyed (see WHAT IS NOT A BRANCH). A tool_use that was never
    # answered (the call still running when the session stopped) is left alone.
    lost = lost_tool_results(entries, output_lines)
    if lost:
        print(f"WARNING: {len(lost)} tool_use block(s) lost their tool_result in the output: "
              f"{', '.join(sorted(lost))}")
    return out_path, lost


def make_output_safe():
    # The previews print session text, which can hold emoji. A piped stdout on a
    # Chinese Windows is GBK and cannot encode them; replace instead of crashing.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass


def main():
    make_output_safe()
    parser = argparse.ArgumentParser(description="Analyze/trim Claude Code JSONL branches")
    parser.add_argument("jsonl", help="Path to JSONL file")
    parser.add_argument("--extract", type=int, metavar="LINE",
                        help="Extract branch containing this line number")
    parser.add_argument("--extract-tip", type=int, metavar="N",
                        help="Extract the Nth longest branch (1=longest)")
    parser.add_argument("--output", "-o", help="Output path (default: <name>.trimmed.jsonl)")
    parser.add_argument("--replace", action="store_true",
                        help="Replace original file (backup created as .original.jsonl)")
    args = parser.parse_args()

    if args.extract is not None:
        target_idx = args.extract - 1
    elif args.extract_tip is not None:
        entries = load_jsonl(args.jsonl)
        uuid_to_idx, _ = build_index(entries)
        msg_children = build_message_tree(entries, uuid_to_idx)
        side, _ = find_side_results(entries, uuid_to_idx, msg_children)
        tips = find_branch_tips(entries, uuid_to_idx, msg_children, side)
        n = args.extract_tip
        if n < 1 or n > len(tips):
            print(f"Error: only {len(tips)} branch tips found, requested #{n}")
            sys.exit(1)
        target_idx = tips[n - 1][0]
    else:
        analyze(args.jsonl)
        return

    out_path, lost = do_extract(args.jsonl, target_idx, args.output)
    if lost:
        if args.replace:
            print("Not replacing the original: the output lacks tool results the input has.")
        sys.exit(1)
    if args.replace:
        import shutil
        shutil.copy2(out_path, args.jsonl)
        print(f"Replaced: {args.jsonl}")


if __name__ == "__main__":
    main()
