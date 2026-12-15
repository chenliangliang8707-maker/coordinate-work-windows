"""协作窗口的角色、派工和交付规则。只处理登记数据，不访问宿主或文件。"""

import re
from uuid import UUID


# 每个角色的固定职责优先于聊天摘要和任务描述，评估只能在本角色范围内只读进行。
BOUNDARIES = {
    "统筹": "只协调、派工、更新范围和汇总验收，业务实现和独立验证交给对应窗口。",
    "产品": "明确业务规则、范围和验收条件，待决事项交统筹，不代做开发或测试。",
    "设计": "核对稿件、交互、状态并交付设计依据，业务代码交开发修改。",
    "开发": "在负责范围内实现、修复和自测，独立验收交测试窗口。",
    "测试": "设计用例、复现、记录缺陷和独立复测，业务代码修复交开发窗口。",
}
# 正式派工必须选择单一动作。授权来源是角色、状态、动作的交集，描述文本不能增加权限。
ACTIONS = {
    "统筹": ("协调",),
    "产品": ("需求梳理",),
    "设计": ("设计核对",),
    "开发": ("开发自测", "代码评审"),
    "测试": ("用例设计", "复现", "独立验证", "复测"),
}
# 暂停、结束或依赖未满足时，保留历史交付依据，不再注入可执行任务。
ACTIVE = {"执行中", "评估中"}
STATES = ACTIVE | {"待命", "等待依赖", "已暂停", "已完成", "已撤回"}
# 首次创建成员时先待命，获得具体派工时再填写任务标识和依据。
IDLE_TASK = {"state": "待命", "action": "无", "task_id": "", "artifact": ""}
# 修改执行指令时必须给出完整的新派工，防止旧版本、旧交付物混进新任务。
DISPATCH = {"state", "action", "stage", "task_id", "task", "deliverable", "artifact"}
# 已交付或被明确叫停的工作，再次派发时需要统筹同步填写当前有效的全局授权。
STOPPED = {"已暂停", "已完成", "已撤回"}


def valid_id(value):
    """验证 value 是本地宿主使用的规范 UUID；真实窗口由登记时的宿主查询确认。"""
    if not isinstance(value, str):
        return False
    try:
        identifier = UUID(value)
    except ValueError:
        return False
    return str(identifier) == value and identifier.int != 0


def require_text(data, key):
    """读取 data 中 key 指定的非空字符串。"""
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"字段 {key} 需要非空文本")
    return value


def check_revision(value, current):
    """校验调用方读到的 value 与磁盘中的 current 相符，防止过期写入重启已暂停的任务。"""
    if type(value) is not int or value != current:
        raise ValueError(f"缺少版本号或版本已变化（当前为 {current}），请先执行 show 核对最新决定")


def check_stage(stage, row):
    """核对需求 stage 与本次新派的成员 row。只拦明确冲突，实际获准窗口仍由统筹逐一指定。"""
    # “仅恢复 Android 测试”不能同时派开发。“恢复开发和测试”等多角色描述留给统筹核对。
    phrase = "".join(re.split(r"[。，,；;\n！？]", stage, maxsplit=1)[0].split())
    if re.fullmatch(r"(?:仅|只|先)?(?:允许)?(?:建窗)?待命|(?:全队)?暂停|已收尾", phrase):
        raise ValueError("当前需求尚未获准开工，请先核对授权阶段")
    if re.fullmatch(r"(?:仅|只)?(?:允许|授权)?(?:只读)?评估", phrase) and row["state"] != "评估中":
        raise ValueError("本阶段仅允许只读评估，不能登记执行任务")
    match = re.fullmatch(
        r"(?:仅|只)(?:允许|授权)?(?:恢复|启动)?[A-Za-z0-9._+-]*(产品|设计|开发|测试)(?:窗口|成员|工作|任务)?",
        phrase,
    )
    if match and row["role"] != match[1]:
        raise ValueError(f"当前阶段仅允许{match[1]}窗口开工，不能派给{row['role']}窗口")
    if re.match(r"(?:仅|只)(?:验证|复测)已交付的", phrase) and row["role"] != "测试":
        raise ValueError("当前仅获准验证已交付版本，其他任务仍须等待授权")


def check_action(row):
    """按 row 的角色、状态和动作校验授权；显式挡住与动作相反的直接派工。"""
    role, state, action = row["role"], row["state"], row["action"]
    if state not in STATES:
        raise ValueError(f"无法识别窗口状态：{state}")
    if action not in (*ACTIONS[role], "评估", "无"):
        raise ValueError(f"{role}窗口不能接收「{action}」任务")
    if state not in ACTIVE:
        return
    if (state == "评估中" and action != "评估") or (state == "执行中" and action not in ACTIONS[role]):
        raise ValueError("评估中只能只读评估，执行中必须指定本角色的正式动作")
    require_text(row, "task_id")
    if action in ("独立验证", "复测"):
        require_text(row, "artifact")

    # “复测修复后的返回键”属于测试，“直接修复返回键”属于开发。仅拦明确指令，
    # 不把被测对象、交给其他人的工作或排除项中的动词当作本窗口授权。
    for key in ("task", "stage", "scope", "deliverable"):
        for clause in re.split(r"[。，,；;\n！？]", row[key]):
            instruction = re.sub(r"^(?:请|由你|你|本窗口|负责|允许|已授权|立即|直接|开始|继续|同时|并|需要|去|\s)+", "", clause)
            if action != "开发自测" and re.match(
                r"(?:修复(?!后|前|版|的|结果|效果|验证|方案)|(?:改|修改|编写|改动|提交|重构|实现|重写|新增|调整)(?:业务|应用|生产|项目|Android|iOS|源)?代码|开发自测|编码实现|开发\s*$)",
                instruction,
            ):
                raise ValueError(f"「{action}」不能授权修改业务代码，请交开发窗口处理")
            if action not in ("独立验证", "复测") and re.match(r"(?:独立验收|独立复测|执行独立测试)", instruction):
                raise ValueError("独立验收与复测须交测试窗口")


def update_window(old, change, request_id, revision):
    """把 change 应用到 old，按 request_id 核实角色。新派工取 revision，回执保留被验任务的版本。"""
    is_lead = change["thread_id"] == request_id
    if old is None:
        if "revision" in change:
            raise ValueError("新窗口的任务版本由登记脚本生成")
        row = dict(IDLE_TASK)
        if is_lead:
            row.update(state="执行中", action="协调", task_id="PMO")
        row.update(change)
        if not is_lead and (row["state"] != "待命" or row["action"] != "无"):
            raise ValueError("新成员必须先登记为待命，确认就绪后再派工")
    else:
        check_revision(change.get("revision"), old["revision"])
        row = dict(old, **change)
        if old["role"] != row["role"]:
            raise ValueError("已登记窗口不能更换角色")
        if row == old:
            return old
        if row["state"] in ACTIVE and not DISPATCH.issubset(change):
            raise ValueError("激活或变更任务时须带齐 " + "、".join(sorted(DISPATCH)))
        if row["state"] == "已完成":
            # 回执来自成员实际拿到的任务，不能把第一版的测评记到第二版上。
            if old["state"] not in ACTIVE or not old["task_id"] or change.get("task_id") != old["task_id"]:
                raise ValueError("只接受当前已派出任务的回执，请核对 task_id、revision 和状态")
            artifact = require_text(change, "artifact")
            if old["artifact"] and artifact != old["artifact"]:
                raise ValueError("回执与本次任务依据不一致，请按实际送测版本重新核对")
            if set(change) - {"thread_id", "revision", "task_id", "state", "artifact"}:
                raise ValueError("完成回执不能同时改派任务")
            return row
        if row["state"] not in ACTIVE:
            if set(change) - {"thread_id", "revision", "state"}:
                raise ValueError("停工时只能变更状态，不得同时覆盖历史任务或交付依据")
            if old["state"] in STOPPED and row["state"] != "已撤回":
                raise ValueError("原任务已停止，恢复时须明确新的授权和完整派工")
    row["revision"] = revision
    return row


def freeze_members(windows, status, revision):
    """需求进入 status 时冻结 windows；原任务只作历史保留，用 revision 作废在途旧回执。"""
    for row in windows.values():
        if row["role"] == "统筹" or row["state"] in ("已完成", "已撤回"):
            continue
        state = "已暂停" if status == "暂停" else "已撤回"
        if row["state"] != state:
            row.update(state=state, revision=revision)
