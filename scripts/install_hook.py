#!/usr/bin/env python3
"""首次建窗时增量补齐职责恢复命令，信任与开关由 Codex 管理。"""

import fcntl
import json
import os
import re
import shlex
import stat
import sys
import tempfile
from pathlib import Path


def classify_command(command, script_path):
    """按 shell 实际能展开的形式核对 command 和 script_path，其他相关写法留给用户确认。"""
    if not isinstance(command, str) or "collab.py" not in command:
        return "other"
    # shlex.split 会抹去单引号，随后 expandvars 会把实际无法执行的 '$HOME/…' 误判为有效。
    # 只认可安装器生成的路径、带引号的绝对路径和确实会展开的家目录写法。
    target = str(script_path)
    candidates = {shlex.quote(target)}
    if not any(char in target for char in ('"', '$', '\\', '`')):
        candidates.add('"' + target + '"')
    if "'" not in target:
        candidates.add("'" + target + "'")
    if script_path.is_relative_to(Path.home()):
        relative = str(script_path.relative_to(Path.home()))
        if not any(char in relative for char in ('"', '$', '\\', '`')):
            candidates.update('"' + home + '/' + relative + '"' for home in ('$HOME', '${HOME}'))
        if shlex.quote(relative) == relative and shlex.quote(str(Path.home())) == str(Path.home()):
            candidates.update(home + '/' + relative for home in ('$HOME', '${HOME}', '~'))
    match = re.fullmatch(r"/usr/bin/python3[ \t]+(.+?)[ \t]+hook", command.strip())
    if match and match[1] in candidates:
        return "match"
    if target in command or "coordinate-work-windows/scripts/collab.py" in command:
        return "related"
    return "other"


def add_definition(config, script_path):
    """在 config 尾部添加 script_path 的处理程序，原有条目的顺序和信任标识保持稳定。"""
    if not isinstance(config, dict):
        raise ValueError("hooks.json 顶层必须为对象")
    events = config.setdefault("hooks", {})
    if not isinstance(events, dict):
        raise ValueError("hooks.json 的 hooks 字段必须为对象")
    matches = 0
    for event, groups in events.items():
        if not isinstance(groups, list):
            raise ValueError(f"{event} 应为数组")
        for group in groups:
            if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
                raise ValueError(f"{event} 的处理程序组缺少 hooks 数组")
            for handler in group["hooks"]:
                if not isinstance(handler, dict):
                    raise ValueError(f"{event} 含有格式错误的处理程序")
                kind = classify_command(handler.get("command"), script_path)
                if kind == "other":
                    continue
                if (kind != "match" or event != "SessionStart" or group.get("matcher") != "^compact$"
                        or handler.get("type") != "command" or handler.get("async", False)
                        or handler.get("enabled") is False or group.get("enabled") is False):
                    raise ValueError("已有相关自定义或停用的定义，保留原配置，请核对具体差异")
                matches += 1
    if matches > 1:
        raise ValueError("已发现重复定义，请核对已有配置")
    if matches:
        return False
    command = "/usr/bin/python3 " + shlex.quote(str(script_path)) + " hook"
    events.setdefault("SessionStart", []).append({
        "matcher": "^compact$", "hooks": [{"type": "command", "command": command}]
    })
    return True


def install(directory, script_path):
    """在 Codex 用户配置 directory 内原子更新 hooks.json，只登记可读的 script_path。"""
    if not script_path.is_file() or not os.access(script_path, os.R_OK):
        raise ValueError("职责恢复脚本缺失或不可读")
    directory.mkdir(parents=True, exist_ok=True)
    path = (directory / "hooks.json").resolve()
    # 多个需求可能同时首次建窗。在同一目录上锁，避免后写入的需求覆盖刚合并的配置。
    fd = os.open(directory, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            info = path.stat()
            config = json.loads(path.read_text(encoding="utf-8"))
            mode = stat.S_IMODE(info.st_mode)
        except FileNotFoundError:
            config, mode = {}, 0o600
        if not add_definition(config, script_path):
            return "已配置，保留现有定义"
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as tmp:
            temporary = Path(tmp.name)
            try:
                os.fchmod(tmp.fileno(), mode)
                json.dump(config, tmp, ensure_ascii=False, indent=2)
                tmp.write("\n")
                tmp.flush()
                os.replace(temporary, path)
            finally:
                temporary.unlink(missing_ok=True)
    finally:
        os.close(fd)
    return "已写入配置，请核对 Codex 信任状态"


if __name__ == "__main__":
    try:
        home_dir = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser()
        print(install(home_dir, Path(__file__).resolve().with_name("collab.py")))
    except (OSError, ValueError) as error:
        sys.exit(f"未完成 Hook 配置：{error}")
