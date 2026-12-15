#!/usr/bin/env python3
"""向本地 Codex 查询当前项目的压缩恢复 Hook，无需创建聊天或发起模型请求。"""

import argparse
from contextlib import contextmanager
import json
from pathlib import Path
import signal
import subprocess

from install_hook import classify_command


# 优先使用桌面本身的引擎，安装在其他位置时可通过 --codex 指定。
DESKTOP_CODEX = Path("/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex")
# 配置检查和派工校验使用同一个宿主，避免命令行与桌面的 Hook 状态不一致。
DEFAULT_CODEX = str(DESKTOP_CODEX) if DESKTOP_CODEX.is_file() else "codex"


def request(process, number, method, params):
    """向 process 提交编号 number 的 method 和 params，取回这一请求的结果。"""
    process.stdin.write(json.dumps({"id": number, "method": method, "params": params}) + "\n")
    process.stdin.flush()
    for line in process.stdout:
        message = json.loads(line)
        if message.get("id") == number:
            if "error" in message:
                raise ValueError(f"{method} 查询失败：{message['error'].get('message', '未知错误')}")
            return message["result"]
    raise ValueError("Codex 服务启动失败或连接提前关闭，请检查运行权限")


def initialize(process):
    """在只读查询前向本机 process 完成协议握手。"""
    request(process, 1, "initialize", {
        "clientInfo": {"name": "coordinate_work_windows", "version": "1"},
        "capabilities": {"experimentalApi": True},
    })
    process.stdin.write('{"method":"initialized"}\n')
    process.stdin.flush()


def inspect(process, cwd, script):
    """查询已握手进程 process 中指定 cwd 对应的 script 状态及依据。"""
    feature = request(process, 2, "experimentalFeature/list", {"limit": 1000})
    flag = next((item["enabled"] for item in feature["data"] if item["name"] == "hooks"), None)
    if flag is False:
        return "disabled", "Codex 已关闭 Hooks 功能"
    if flag is not True:
        return "unknown", "Codex 未返回 Hooks 功能状态"

    entries = request(process, 3, "hooks/list", {"cwds": [str(cwd)]})["data"]
    if len(entries) != 1 or entries[0]["errors"] or entries[0]["warnings"]:
        return "unknown", "Codex 返回的 Hook 配置存在错误、警告或缺少工作目录"
    if "cwd" in entries[0] and Path(entries[0]["cwd"]).resolve() != cwd.resolve():
        return "unknown", "Codex 返回了其他项目的 Hook 配置"
    found = []
    for hook in entries[0]["hooks"]:
        match = classify_command(hook.get("command", ""), script)
        if match == "other":
            continue
        if (match != "match" or hook.get("handlerType", "command") != "command"
                or hook["eventName"] != "sessionStart"
                or hook.get("matcher") != "^compact$" or hook.get("async", False)):
            return "conflict", "有同一脚本的其他配置，请核对并避免重复登记"
        found.append(hook)
    if not found:
        return "missing", "当前项目未加载该恢复 Hook"
    if len(found) > 1:
        return "conflict", "当前项目加载了多条恢复 Hook"
    hook = found[0]
    if hook["trustStatus"] in ("untrusted", "modified"):
        return "needs_review", "请用户在 /hooks 中审核此定义"
    if not hook["enabled"]:
        return "disabled", "该恢复 Hook 已被停用"
    if hook["trustStatus"] in ("managed", "trusted"):
        return "ready", f"已启用，信任状态 {hook['trustStatus']}，来源 {hook['sourcePath']}"
    return "unknown", "Codex 未返回可识别的信任状态"


def timeout(signum, frame):
    """处理超时信号 signum；frame 是 Python 在等待响应时的执行帧。"""
    raise TimeoutError("Codex 状态查询超时")


@contextmanager
def server(codex=DEFAULT_CODEX):
    """启动 codex 的短时只读连接，离开时结束本次进程并恢复信号处理。"""
    previous = signal.signal(signal.SIGALRM, timeout)
    try:
        with subprocess.Popen([codex, "app-server", "--stdio"], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True) as process:
            try:
                signal.alarm(12)
                initialize(process)
                yield process
            finally:
                signal.alarm(0)
                if process.poll() is None:
                    process.kill()
    finally:
        signal.signal(signal.SIGALRM, previous)


def verify_threads(windows, new_ids, request_id, probe_ids):
    """核实 windows 的真实本机身份及 new_ids 的建窗标记，按 probe_ids 窗口所在目录查 Hook。

    request_id 必须对应统筹。只取元数据，不读取历史轮次或把预览写入登记文件。
    """
    projects = {}
    with server() as process:
        for number, row in enumerate(windows, 10):
            thread_id = row["thread_id"]
            params = {"threadId": thread_id, "includeTurns": False}
            thread = request(process, number, "thread/read", params)["thread"]
            # 子代理、隐藏的附属线程和临时会话都不能作为用户可独立打开的协作窗口。
            source = thread.get("source")
            if (thread.get("id") != thread_id or thread.get("parentThreadId") or thread.get("agentRole")
                    or thread.get("attachedToThreadId") or thread.get("ephemeral")
                    or (isinstance(source, dict) and "subAgent" in source)):
                raise ValueError(f"需要本机独立聊天：{thread_id}")
            if thread_id in new_ids:
                role = row["role"]
                title = (thread.get("name") or "").split("｜", 2)
                if len(title) != 3 or title[1] != role or not title[0].strip() or not title[2].strip():
                    raise ValueError(f"请先核对 {thread_id} 的窗口标题和角色，等待名称生效")
                # 宿主预览可能把换行折叠为空格。只接受开头完整的标记，避免误收转述消息。
                marker = f"协作待命｜{request_id}｜{role}"
                first = (thread.get("preview") or "").split(maxsplit=1)[:1]
                if thread_id != request_id and first != [marker]:
                    raise ValueError(f"未核实 {thread_id} 的首条待命标记，请核对建窗回执和首条消息")
            if thread_id in probe_ids:
                cwd = Path(thread["cwd"])
                if cwd not in projects:
                    script = Path(__file__).resolve().with_name("collab.py")
                    projects[cwd] = inspect(process, cwd, script)[0]
    return {str(cwd): status for cwd, status in projects.items()}


def main():
    """从当前项目运行；默认检查与本文件同目录的 collab.py。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--script", type=Path, default=Path(__file__).with_name("collab.py"))
    parser.add_argument("--codex", default=DEFAULT_CODEX)
    args = parser.parse_args()
    try:
        with server(args.codex) as process:
            status, detail = inspect(process, Path.cwd(), args.script.resolve(strict=True))
    except (OSError, ValueError, KeyError, TypeError) as error:
        status, detail = "unknown", str(error)
    print(json.dumps({"status": status, "detail": detail}, ensure_ascii=False))


if __name__ == "__main__":
    main()
