#!/usr/bin/env python3
"""由统筹维护仓库外的协作记录；压缩恢复只依赖本地文件。"""

import argparse
from contextlib import contextmanager, nullcontext
import fcntl
import json
import os
from pathlib import Path
import re
import sys
import tempfile

# 普通聊天压缩时也会启动此脚本，不在用户的 Skill 目录生成模块缓存。
if __name__ == "__main__":
    sys.dont_write_bytecode = True

from assignment import (ACTIVE, BOUNDARIES, IDLE_TASK, STOPPED, check_action, check_revision,
                        check_stage, freeze_members, require_text, update_window, valid_id)
from hook_status import verify_threads


# 卡片是需求和派工的唯一内容来源。索引只保存归属，不能据此推断任务或执行权限。
REQUEST_FIELDS = {"request_id": "需求标识", "name": "需求名称", "scope": "需求范围",
                  "stage": "需求授权阶段", "status": "需求状态", "revision": "登记版本",
                  "blocker": "当前阻塞", "next_step": "下一步"}
WINDOW_FIELDS = {"thread_id": "窗口标识", "role": "唯一角色", "scope": "负责范围",
                 "exclude": "排除范围", "stage": "窗口授权阶段", "task": "当前任务",
                 "deliverable": "交付物", "model": "模型", "thinking": "推理强度",
                 "state": "窗口状态", "action": "授权动作", "task_id": "任务标识",
                 "revision": "任务版本", "artifact": "交付依据"}
# 旧版没有结构化授权。保留原来的文字限制，直到统筹明确派发新的任务。
LEGACY_REQUEST = {"revision": 0, "blocker": "", "next_step": ""}
LEGACY_WINDOW = dict(IDLE_TASK, state="原授权", revision=0)
MD_HEADER = "# 协作规则\n\n```json\n"
MD_END = "\n```\n"
# 只在完整的 JSON 身份字段上匹配，兼容中文键和 JSON 转义键。任务中转述的 ID 不算身份。
WINDOW_ID = re.compile(rb'(?<!\\)(?:' + b'|'.join(
    re.escape(json.dumps(WINDOW_FIELDS["thread_id"], ensure_ascii=ascii_only).encode("utf-8"))
    for ascii_only in (False, True)
) + rb')\s*:\s*"([0-9a-f-]{36})"')


def check_fields(record, fields, optional):
    """按 fields 校验 record；optional 只允许空文本，版本必须是非负整数。"""
    if not isinstance(record, dict) or set(record) != set(fields):
        raise ValueError(f"字段应为 {', '.join(fields)}")
    for key in fields:
        if key == "revision":
            if type(record[key]) is not int or record[key] < 0:
                raise ValueError("版本号应为非负整数")
        elif key in optional:
            if not isinstance(record[key], str):
                raise ValueError(f"{key} 必须是文本")
        else:
            require_text(record, key)


def check_window(window, request_id):
    """核对 window 的唯一角色、授权动作，以及它与 request_id 的对应关系。"""
    check_fields(window, WINDOW_FIELDS, ("task_id", "artifact"))
    if not valid_id(window["thread_id"]) or window["role"] not in BOUNDARIES:
        raise ValueError("窗口标识或唯一角色无效")
    if (window["thread_id"] == request_id) != (window["role"] == "统筹"):
        raise ValueError("每个需求只能由 request_id 对应的窗口担任统筹")
    if window["state"] == "原授权" and window["revision"] == 0 and window["action"] == "无":
        return
    check_action(window)


def check_request(info, request_id):
    """校验 info 的归属和需求状态，避免误读其他统筹的登记。"""
    check_fields(info, REQUEST_FIELDS, ("blocker", "next_step"))
    if info["request_id"] != request_id or info["status"] not in ("进行中", "暂停", "已收尾"):
        raise ValueError("需求标识或需求状态不符")


def decode_row(data, fields, legacy):
    """从 data 按 fields 读取中文字段。只对完全没有新版字段的旧记录补 legacy 默认值。"""
    if not isinstance(data, dict):
        raise ValueError("协作记录应为对象")
    row = {key: data[label] for key, label in fields.items() if label in data}
    if not row.keys() & legacy.keys():
        row.update(legacy)
    return row


def card_path(root, request_id):
    """返回 root 中以 request_id 命名的需求卡片路径。"""
    return root / "requests" / request_id / "协作规则.md"


def read_card(path, request_id):
    """读取 path 并校验 request_id、版本和每个窗口的角色及范围。"""
    raw = path.read_text(encoding="utf-8")
    if not raw.startswith(MD_HEADER) or not raw.endswith(MD_END):
        raise ValueError("协作规则 Markdown 结构不完整")
    data = json.loads(raw[len(MD_HEADER):-len(MD_END)])
    info = decode_row(data, REQUEST_FIELDS, LEGACY_REQUEST)
    check_request(info, request_id)
    windows = {}
    for row in data["协作窗口"]:
        window = decode_row(row, WINDOW_FIELDS, LEGACY_WINDOW)
        check_window(window, request_id)
        thread_id = window["thread_id"]
        if thread_id in windows or window["revision"] > info["revision"]:
            raise ValueError("分工记录存在重复窗口或版本不符")
        windows[thread_id] = window
    if request_id not in windows:
        raise ValueError("缺少统筹窗口记录")
    # 旧版暂停和收尾只改需求状态。先冻结所有成员，避免仅恢复测试时开发又拿到旧任务。
    if info["status"] != "进行中":
        freeze_members(windows, info["status"], info["revision"])
    return info, windows


def atomic_write(path, content):
    """以同目录临时文件替换 path，避免 Hook 读到只写了一半的 content。"""
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="utf-8") as tmp:
        temporary = Path(tmp.name)
        try:
            tmp.write(content)
            tmp.flush()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def current_id():
    """从本机宿主取得调用窗口 ID，禁止用输入数据替代缺失的调用者身份。"""
    caller = os.environ.get("CODEX_THREAD_ID")
    if not valid_id(caller):
        raise ValueError("缺少本机 Codex 真实线程 ID，请回到对应的桌面聊天执行")
    return caller


@contextmanager
def locked(root):
    """串行化 root 中的版本比较和写入，避免并发登记同一窗口或覆盖较新派工。"""
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (root / ".sync.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def binding_for(row, request_id):
    """提取 row 在 request_id 下固定不变的三项身份信息。"""
    return {"thread_id": row["thread_id"], "request_id": request_id, "role": row["role"]}


def marker_path(root, thread_id):
    """定位 root 下已校验过的 thread_id 的身份索引。"""
    return root / "sessions" / (thread_id + ".json")


def matching_cards(root, ids, skip=None):
    """在 root 中查找登记了 ids 的卡片。写入或核对时跳过已读的 skip，其他卡片必须可核实。"""
    wanted = {thread_id.encode("ascii") for thread_id in ids}
    for path in (root / "requests").glob("*/协作规则.md"):
        owner = path.parent.name
        if owner == skip:
            continue
        try:
            raw = path.read_bytes()
        except FileNotFoundError:
            continue
        except OSError:
            # 无索引的普通聊天不受其他需求的文件权限影响。登记和修复不能跳过归属检查。
            if skip is not None or owner in ids:
                raise
            continue
        if owner not in ids and not any(match[1] in wanted for match in WINDOW_ID.finditer(raw)):
            continue
        _, rows = read_card(path, owner)
        for thread_id in ids.intersection(rows):
            yield thread_id, owner


def verify_bindings(root, request_id, windows, *, audit=False):
    """核对 windows 的身份，返回 root 中待补索引；audit 时另查跨需求重复和多余索引。"""
    missing = {}
    for thread_id, row in windows.items():
        expected = binding_for(row, request_id)
        try:
            actual = json.loads(marker_path(root, thread_id).read_text(encoding="utf-8"))
        except FileNotFoundError:
            missing[thread_id] = expected
            continue
        if actual != expected:
            raise ValueError(f"窗口 {thread_id} 已绑定其他需求或角色，须核实原登记")
    ids = set(windows if audit else missing)
    if ids:
        for thread_id, owner in matching_cards(root, ids, request_id):
            raise ValueError(f"窗口 {thread_id} 已登记在需求 {owner}，禁止重新绑定")
    if audit:
        for path in (root / "sessions").glob("*.json"):
            if path.stem in windows:
                continue
            try:
                owner = json.loads(path.read_text(encoding="utf-8"))["request_id"]
            except (ValueError, KeyError, TypeError, FileNotFoundError):
                continue
            if owner == request_id:
                raise ValueError(f"窗口 {path.stem} 只有索引，请核对上次登记并补齐原窗口")
    return missing


def write_bindings(root, missing):
    """把已核对的 missing 索引保存到 root，不覆盖其他需求的窗口。"""
    (root / "sessions").mkdir(mode=0o700, exist_ok=True)
    for thread_id, binding in missing.items():
        atomic_write(marker_path(root, thread_id), json.dumps(binding, ensure_ascii=False))


def load_update(root, request_id, patch):
    """核对 patch 的登记版本；root 中 request_id 的卡片丢失时，必须保留原团队和停工状态。"""
    path = card_path(root, request_id)
    try:
        info, windows = read_card(path, request_id)
    except FileNotFoundError:
        check_revision(patch.get("revision", 0), 0)
        if path.parent.exists() or marker_path(root, request_id).exists():
            # 确认中途失败的初次登记可以重试；已丢失的授权阶段不能靠猜测重新激活。
            if "status" not in patch:
                raise ValueError("重建登记时请核实并明确传入需求状态和全部原窗口")
        return dict(LEGACY_REQUEST, status="进行中"), {}
    check_revision(patch.get("revision"), info["revision"])
    if info["status"] != "进行中" and patch.get("status") == "进行中":
        require_text(patch, "stage")
    return info, windows


def merge_windows(info, windows, patch):
    """合并 patch，只更新有变化的 windows；info 暂停或结束时一并冻结成员。"""
    updates = patch.get("windows", [])
    if not isinstance(updates, list):
        raise ValueError("windows 应为窗口数组")
    request_id, revision = info["request_id"], info["revision"]
    seen = set()
    dispatch = set()
    for change in updates:
        if not isinstance(change, dict) or change.keys() - WINDOW_FIELDS.keys():
            raise ValueError("请检查窗口字段")
        thread_id = require_text(change, "thread_id")
        if not valid_id(thread_id) or thread_id in seen:
            raise ValueError("窗口 ID 须为不重复的真实线程 UUID")
        seen.add(thread_id)
        old = windows.get(thread_id)
        row = update_window(old, change, request_id, revision)
        check_window(row, request_id)
        if thread_id != request_id and row["state"] in ACTIVE and row != old:
            if info["status"] != "进行中":
                raise ValueError("暂停或已收尾的需求不能派工")
            if old and old["state"] in STOPPED and "stage" not in patch:
                raise ValueError("请先确认该窗口获准重新开工，并在本次更新中明确需求授权阶段 stage")
            check_stage(info["stage"], row)
            dispatch.add(thread_id)
        windows[thread_id] = row
    if request_id not in windows:
        raise ValueError("首次登记须包含本需求的统筹窗口")
    if info["status"] != "进行中":
        freeze_members(windows, info["status"], revision)
    return dispatch


def sync(root, patch, *, allow_without_hook=False):
    """将统筹的 patch 写入 root；仅用户明确跳过本次恢复保护时传 allow_without_hook。"""
    if not isinstance(patch, dict) or patch.keys() - (REQUEST_FIELDS.keys() | {"windows"}):
        raise ValueError("请输入含 request_id 的需求更新对象")
    request_id = require_text(patch, "request_id")
    if request_id != current_id():
        raise ValueError("仅本需求的统筹窗口可以修改登记")
    with locked(root):
        info, windows = load_update(root, request_id, patch)
        info.update({k: patch[k] for k in REQUEST_FIELDS if k in patch and k != "revision"})
        info["revision"] += 1
        check_request(info, request_id)
        previous = set(windows)
        dispatch = merge_windows(info, windows, patch)
        # 卡片和统筹索引可能一起遗失。首次落卡也核对其他成员索引，防止遗漏原团队。
        missing = verify_bindings(root, request_id, windows, audit=not previous)
        added = set(windows) - previous
        # 初始登记和派工需要真实窗口；暂停、撤回不依赖宿主查询，以便故障时仍能停工。
        affected = added | dispatch | set(missing)
        if affected:
            probes = (dispatch | {request_id}) if dispatch else set()
            targets = [windows[wid] for wid in sorted(affected | probes)]
            # 仅重建原卡时兼容旧版已绑定但没有待命标记的窗口。补建的新成员仍要核对首条消息。
            new_ids = added if previous else added.intersection(missing)
            statuses = verify_threads(targets, new_ids, request_id, probes)
            if not allow_without_hook and any(s != "ready" for s in statuses.values()):
                raise ValueError(f"职责恢复 Hook 未就绪，保持待命，先完成审核并复查：{statuses}")
        data = {label: info[key] for key, label in REQUEST_FIELDS.items()}
        data["协作窗口"] = [{label: row[key] for key, label in WINDOW_FIELDS.items()}
                          for row in windows.values()]
        path = card_path(root, request_id)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        # 先预留唯一身份再发布整张卡片；中途失败的成员只会收到暂停提示，可用同一输入重试。
        write_bindings(root, missing)
        atomic_write(path, MD_HEADER + json.dumps(data, ensure_ascii=False, indent=2) + MD_END)
    return path


def check(root, *, repair=False):
    """由统筹双向核对 root 中的登记和本机线程；repair 只补回归属唯一、确实缺失的索引。"""
    owner = current_id()
    with locked(root) if repair else nullcontext():
        info, windows = read_card(card_path(root, owner), owner)
        missing = verify_bindings(root, owner, windows, audit=True)
        statuses = verify_threads(windows.values(), set(), owner, set(windows))
        if missing and not repair:
            raise ValueError(f"缺少窗口索引：{', '.join(missing)}，核对后由统筹执行 check --repair")
        if missing:
            write_bindings(root, missing)
            remaining = verify_bindings(root, owner, windows, audit=True)
            if remaining:
                raise ValueError(f"修复后仍缺少窗口索引：{', '.join(remaining)}")
        return {"request_id": owner, "status": info["status"], "revision": info["revision"],
                "windows": len(windows), "repaired": list(missing), "hooks": statuses}


def lookup(root, session_id):
    """从 root 读取 session_id 的绑定。普通窗口无返回值，已登记窗口缺索引时明确停止。"""
    try:
        raw = marker_path(root, session_id).read_text(encoding="utf-8")
    except FileNotFoundError:
        if next(matching_cards(root, {session_id}), None):
            raise ValueError("本窗口登记索引缺失，请统筹执行 check --repair")
        return None
    binding = json.loads(raw)
    owner = binding["request_id"]
    if not valid_id(owner) or binding["thread_id"] != session_id:
        raise ValueError("窗口登记身份不符")
    info, windows = read_card(card_path(root, owner), owner)
    if binding != binding_for(windows[session_id], owner):
        raise ValueError("登记角色与派工不同")
    return info, windows


def show(root):
    """只读显示 root 内当前调用窗口的授权；仅统筹返回整队记录。"""
    caller = current_id()
    records = lookup(root, caller)
    if records is None:
        raise ValueError("本窗口未登记")
    info, windows = records
    return {**info, "windows": list(windows.values()) if caller == info["request_id"] else [windows[caller]]}


def restore(root, event):
    """按 event 的 session_id 恢复 root 内登记的独立窗口，忽略其他事件和子代理。"""
    if not isinstance(event, dict) or event.get("hook_event_name") != "SessionStart":
        return None
    if event.get("source") != "compact" or event.get("agent_id"):
        return None
    session_id = event.get("session_id")
    if not valid_id(session_id):
        return None
    try:
        records = lookup(root, session_id)
        if records is None:
            return None
        from recovery import context_for
        context = context_for(*records, session_id)
    except (OSError, ValueError, KeyError, TypeError) as error:
        return {"continue": False, "stopReason": f"窗口 {session_id} 的职责恢复失败，请统筹核对登记：{error}"}
    return {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": context}}


def main():
    """在宿主里分开处理登记、只读查看、完整性检查和自动恢复。"""
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("show", help="查看本窗口的登记信息")
    actions.add_parser("check", help="核对统筹的整支团队").add_argument(
        "--repair", action="store_true", help="只补齐已核实的缺失索引")
    actions.add_parser("sync", help="统筹从标准输入同步更新").add_argument(
        "--allow-without-hook", action="store_true", help="用户明确允许本次跳过 Hook 保护")
    actions.add_parser("hook", help="由 Codex 在压缩后调用")
    args = parser.parse_args()
    root = Path(os.environ.get("CODEX_COLLAB_HOME") or Path.home() / ".local/share/codex-collab").expanduser()
    try:
        if args.action == "sync":
            print(sync(root, json.load(sys.stdin), allow_without_hook=args.allow_without_hook))
            return
        if args.action == "show":
            result = show(root)
        elif args.action == "check":
            result = check(root, repair=args.repair)
        else:
            result = restore(root, json.load(sys.stdin))
        if result is not None:
            print(json.dumps(result, ensure_ascii=False))
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(1, f"协作记录处理失败：{error}\n")


if __name__ == "__main__":
    main()
