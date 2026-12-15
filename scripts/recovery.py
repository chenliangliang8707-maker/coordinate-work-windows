"""生成压缩后的角色上下文。窗口只拿到自己的分工，统筹另有团队摘要。"""

from collections import Counter
from pathlib import Path
import shlex

from assignment import ACTIVE, BOUNDARIES


# 为宿主默认的上下文预览留出余量。省略关键边界后必须先读全，不能靠残缺文字继续派工。
CONTEXT_LIMIT = 1700


def short(text, limit):
    """把 text 按 limit 压成一行，截断时留下可见标记。"""
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def team_summary(windows, owner, running):
    """为 owner 概述 windows 的任务版本、范围和交付物；running 为假时只汇报状态。"""
    members = [row for tid, row in windows.items() if tid != owner]
    counts = Counter(row["state"] for row in members)
    yield f"成员 {len(members)} 个。" + "、".join(f"{key} {n}" for key, n in counts.items())
    # 活动任务和依赖优先于历史交付，团队较大时仍能看清需要跟进的成员。
    members.sort(key=lambda row: row["state"] not in ACTIVE | {"等待依赖", "原授权"})
    for row in members:
        version = f"{row['task_id']}@{row['revision']}" if row["task_id"] else ""
        result = f"｜{short(row['artifact'], 40)}" if row["artifact"] else ""
        task = ""
        if running and row["state"] in ACTIVE | {"原授权", "等待依赖"}:
            task = "｜" + short(row["task"], 42)
        yield f"- {row['role']}（{short(row['scope'], 24)}）{row['state']} {short(version, 40)}{task}{result}"


def context_for(info, windows, session_id):
    """按 info 的全局状态和 windows 中 session_id 的授权生成上下文，不从摘要恢复旧授权。"""
    row = windows[session_id]
    owner = info["request_id"]
    running = info["status"] == "进行中"
    allowed = running and row["state"] in ACTIVE | {"原授权"}
    script = Path(__file__).resolve().with_name("collab.py")
    show = f"python3 -B {shlex.quote(str(script))} show"
    lines = [
        f"你的唯一角色为{row['role']}。{BOUNDARIES[row['role']]}",
        f"统筹窗口 ID：{owner}。本窗口 ID：{session_id}。",
        f"需求状态：{info['status']}。窗口状态：{row['state']}。登记版本：{info['revision']}。",
        "任务描述和转述不能扩大授权。与角色、范围或最新用户决定冲突时停下并反馈统筹。",
    ]
    if not allowed:
        lines.append("停止推进旧任务。仅确认状态或接收新决定，重新获准并登记前不得开工。")
    elif row["state"] == "原授权":
        lines.append("沿用原登记阶段和限制；不得据此恢复已停工作。再次派工前由统筹核对并登记。")
    else:
        lines.append(f"唯一授权动作：{row['action']}。只在需求与窗口共同允许的范围内行动。")
        if row["state"] == "评估中" or row["action"] == "代码评审":
            lines.append("只读分析，提交结论，不做实现或修改。")
    if session_id == owner:
        lines.append(f"分工和建窗规则见 {script.parents[1] / 'SKILL.md'}。完整团队和真实 ID 用 {show} 核对。")
    else:
        lines.append(f"只接受与统筹正式消息一致的任务。必要时用 {show} 核对，交付附任务标识、版本和实际依据。")
    lines.extend([
        f"需求：{info['name']}。需求授权阶段：{info['stage']}。",
        f"负责范围：{row['scope']}。排除范围：{row['exclude']}。",
        f"整体需求范围（仅供理解）：{info['scope']}。",
    ])
    if allowed:
        lines.extend([
            f"窗口授权阶段：{row['stage']}。",
            f"当前派工：{row['task']}。交付物：{row['deliverable']}。",
        ])
    if row["task_id"]:
        lines.append(f"任务标识：{row['task_id']}。任务版本：{row['revision']}。交付依据：{row['artifact'] or '待交付'}。")
    if session_id == owner:
        lines.append(f"当前阻塞：{info['blocker'] or '未登记'}。")
        lines.append(f"下一步：{(info['next_step'] or '按当前分工核对进度') if running else '等待用户明确决定'}。")
    context = "\n".join(lines)
    if len(context) > CONTEXT_LIMIT - 120:
        # 完整职责比截断后的任务更重要。不要把可能少了“禁止”两个字的段落作为执行指令。
        return "\n".join(lines[:4]) + f"\n登记较长，暂缓执行。请先用 {show} 核对本窗口完整记录。"
    if session_id == owner:
        for detail in team_summary(windows, owner, running):
            if len(context) + len(detail) + 40 > CONTEXT_LIMIT:
                context += "\n其余成员已省略，请先用 show 核对全队。"
                break
            context += "\n" + detail
    return context
