#!/usr/bin/env python3
"""在 macOS 的新 Terminal 窗口打开本项目的 Codex Hook 审核界面。"""

import os
import re
import shlex
import shutil
import subprocess
from pathlib import Path

from install_hook import classify_command
from hook_status import DEFAULT_CODEX


# Codex 直接使用 Terminal 的终端设备。导航只操作本次打开的标签页，并保留最终确认键给用户。
NAVIGATE = """
on run argv
    tell application id "com.apple.Terminal"
        set reviewTab to do script (item 1 of argv)
        set reviewTTY to tty of reviewTab
        set reviewID to id of front window
        activate

        set stage to 1
        repeat 100 times
            if not (exists window id reviewID) then return ""
            if tty of tab 1 of window id reviewID is not reviewTTY then return ""
            set screenText to get contents of tab 1 of window id reviewID
            if screenText contains "SessionStart hooks" and screenText contains "esc back" then return screenText

            if stage is 1 and screenText contains "› 1. Review hooks" and screenText contains "enter confirm" then
                do script "" in tab 1 of window id reviewID
                set stage to 2
            else if stage is 2 and screenText contains "enter review" then
                repeat with rowText in paragraphs of screenText
                    if rowText starts with "› SessionStart " then
                        set fields to words of rowText
                        if (count fields) ≥ 4 and items 1 thru 4 of fields is {"SessionStart", "1", "0", "1"} then
                            do script "" in tab 1 of window id reviewID
                            set stage to 3
                        end if
                        exit repeat
                    end if
                end repeat
            end if
            delay 0.15
        end repeat
    end tell
    return ""
end run
"""


def review_detail(screen, script):
    """从 Terminal 可见文本 screen 核对 script 对应的单条待信任详情。"""
    lines = [line.strip() for line in screen.splitlines()]
    command = next((line.split(None, 1)[1] for line in lines if line.startswith("Command ")), "")
    return ("SessionStart hooks" in lines
            and any(re.fullmatch(r"Matcher\s+\^compact\$", line) for line in lines)
            and any(re.fullmatch(r"Mode\s+Sync", line) for line in lines)
            and any(line.startswith("› [!]") for line in lines)
            and "t trust · esc back" in lines
            and "t trust all" not in screen and "^[[<" not in screen
            and classify_command(command, script) == "match")


def open_review(project, codex):
    """在 project 下启动 codex，按新建标签页的实际内容报告用户可以执行的操作。"""
    config_dir = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser().resolve()
    args = ["/usr/bin/env", f"CODEX_HOME={config_dir}", codex,
            "-c", "check_for_update_on_startup=false", "-C", str(project)]
    result = subprocess.run(["/usr/bin/osascript", "-", "exec " + shlex.join(args)],
                            input=NAVIGATE, capture_output=True, text=True)
    if result.returncode:
        raise SystemExit("打开或读取 Terminal 审核页失败：" + result.stderr.strip())
    if review_detail(result.stdout, Path(__file__).resolve().with_name("collab.py")):
        return "已核对职责恢复 Hook 的详情，请在该窗口按小写 t 信任。"
    return "已打开 Terminal，但未核对到单条职责恢复 Hook 的详情。请先查看当前选项。"


if __name__ == "__main__":
    cli = shutil.which(DEFAULT_CODEX)
    if not cli:
        raise SystemExit("未找到本机 Codex CLI")
    print(open_review(Path.cwd(), cli))
