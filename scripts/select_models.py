#!/usr/bin/env python3
"""为同一批新增协作窗口查询一次本机模型目录，输出候选和建窗参数，不创建聊天或修改登记。"""

import argparse
import json
import re
import sys

from assignment import BOUNDARIES, require_text
from hook_status import DEFAULT_CODEX, request, server


# 只把建窗工具可以接收的档位送入参数。目录中的其他档位不代表建窗工具也支持。
EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra")
# 每个角色先看主要能力，再看次要偏好。例如只写“高效”不能推断为擅长编码。
ROLES = {
    "统筹": (("综合分析",), ()),
    "产品": (("需求理解", "通用"), ("综合分析",)),
    "设计": (("视觉",), ()),
    "开发": (("编码",), ("效率",)),
    "测试": (("综合分析",), ("验证",)),
}
# 只从说明和专长提取有限的能力提示，不根据型号、版本号或家族名称推测性能和成本。
TRAITS = {
    "综合分析": r"\b(?:reasoning|most capable|complex|analytical|analysis)\b|推理|综合|复杂|分析",
    "需求理解": r"\b(?:requirements?|language understanding)\b|需求理解|语言理解",
    "通用": r"\b(?:general|everyday|versatile)\b|通用|日常",
    "视觉": r"\b(?:visual|vision|screenshots?|computer use)\b|视觉|图像理解|界面操作",
    "编码": r"\b(?:coding|programming|software engineering|code)\b|编程|编码|代码",
    "验证": r"\b(?:testing|verification|quality assurance)\b|测试|验证",
    "效率": r"\b(?:fast|efficient|low latency)\b|快速|高效|低延迟",
    "简单任务": r"\b(?:simple|simpler|easier|lightweight)\b|简单|轻量",
}
# 旧版提示仅用于优先级比较，不影响用户明确指定的可用选项。
PREVIOUS = re.compile(r"legacy|previous[- ]generation|deprecated|旧版|上一代|已弃用", re.I)
# “不擅长编码”同样含有“编码”。遇到明确的否定表达，保留原文供统筹判断其适用范围。
NEGATIVE = re.compile(r"\b(?:not|no|without|cannot|can't|unable|unsuitable|unsupported|lacks?)\b|"
                      r"不(?:适|能|支持|擅长|建议|具备|用于|可用|提供)|无法|并非|缺乏", re.I)


def text_list(values, field):
    """校验 field 的字符串数组 values，防止把单个字符串当成可用输入或强度列表。"""
    if not isinstance(values, list) or any(not isinstance(v, str) or not v.strip() for v in values):
        raise ValueError(f"{field} 应为非空字符串组成的数组")
    return values


def prepare_window(row):
    """校验新增窗口 row。区分强制输入、用户明确指定的配置和可调整的任务偏好。"""
    if not isinstance(row, dict) or row.keys() - {"role", "kind", "scope", "inputs", "model", "thinking"}:
        raise ValueError("请仅传新增窗口的 role、kind、scope、inputs、model、thinking")
    role, kind = require_text(row, "role"), row.get("kind", "常规")
    if role not in BOUNDARIES or kind not in ("常规", "复杂", "界面核对", "资料整理"):
        raise ValueError("请使用已知角色及常规、复杂、界面核对或资料整理任务")
    if kind == "界面核对" and role != "测试":
        raise ValueError("界面核对用于测试窗口，设计窗口默认按视觉任务选择")
    for field in ("model", "thinking", "scope"):
        if field in row:
            require_text(row, field)
    inputs = {"text", *text_list(row.get("inputs", []), "inputs")}
    if role == "设计" or kind == "界面核对":
        inputs.add("image")
    if inputs - {"text", "image", "audio"}:
        raise ValueError("只支持 text、image、audio 输入，不能忽略其他输入要求")
    return dict(row, kind=kind, scope=row.get("scope", ""), inputs=sorted(inputs))


def task_preference(role, kind):
    """按 role 和 kind 返回主要能力、次要偏好与目标档位。复杂产品仍用 high。"""
    if kind == "资料整理":
        return ("效率",), ("简单任务",), "medium"
    if kind == "界面核对":
        return ("视觉",), (), "high"
    if kind == "复杂" and role == "开发":
        return ("综合分析",), ("编码",), "xhigh"
    if kind == "复杂" and role == "产品":
        return ("综合分析",), ("需求理解",), "high"
    return (*ROLES[role], "high")


def tool_catalog(entries):
    """整理建窗工具明示的 entries。未限定型号时不传此字段，不能把示例当成完整名单。"""
    if not isinstance(entries, list):
        raise ValueError("tool_models 应为数组")
    models = {}
    for item in entries:
        row = {"model": item} if isinstance(item, str) else item
        if not isinstance(row, dict) or row.keys() - {"model", "description", "inputs", "thinking"}:
            raise ValueError("tool_models 仅接受型号或含 model、description、inputs、thinking 的对象")
        model = require_text(row, "model")
        if model in models or not isinstance(row.get("description", ""), str):
            raise ValueError("工具型号重复或说明无效")
        for field in ("inputs", "thinking"):
            if field in row:
                text_list(row[field], field)
        models[model] = row
    return models


def list_models(codex):
    """通过同一 codex 连接读完所有非隐藏模型。超时、重复游标或中途失败均不使用残缺目录。"""
    rows, cursors, hidden = [], set(), set()
    params = {"includeHidden": False, "limit": 100}
    with server(codex) as process:
        while True:
            page = request(process, len(cursors) + 2, "model/list", params)
            if not isinstance(page, dict) or not isinstance(page.get("data"), list):
                raise ValueError("模型目录返回格式异常")
            for row in page["data"]:
                if not isinstance(row, dict):
                    raise ValueError("模型条目格式异常")
                if row.get("hidden", False) is False:
                    rows.append(row)
                elif isinstance(row.get("model"), str):
                    # 目录只返回隐藏项时，不能又从工具备用名单中选中同一型号。
                    hidden.add(row["model"])
            cursor = page.get("nextCursor")
            if cursor is None:
                return rows, hidden
            if not isinstance(cursor, str) or not cursor or cursor in cursors:
                raise ValueError("模型目录返回无效或重复游标")
            cursors.add(cursor)
            params = dict(params, cursor=cursor)


def describe(row, tool, allowed):
    """合并目录 row 与工具 tool 的能力证据，按 allowed 过滤可传强度。没有目录时仅采信工具。"""
    # 官方旧目录缺 inputModalities 时约定支持文字与图片。工具备用说明无此约定。
    inputs = text_list(row.get("inputModalities", ["text", "image"]) if row else ["text"], "inputModalities")
    if "inputs" in tool:
        inputs = set(tool["inputs"]).intersection(inputs) if row else tool["inputs"]
    options = [item["reasoningEffort"] for item in row.get("supportedReasoningEfforts", [])]
    if "thinking" in tool:
        options = set(tool["thinking"]).intersection(options) if row else tool["thinking"]
    thinking = [value for value in EFFORTS if value in allowed and value in options]
    description = " ".join(filter(None, (row.get("description"), tool.get("description"))))
    specialty = row.get("modelSpecialty") or ""
    # 专长标签可能以下划线分词。英文按完整词判断，避免把文本修订 revision 当成视觉 vision。
    hints = re.sub("[-_]", " ", f"{specialty} {description}")
    upgrade = row.get("upgrade") or (row.get("upgradeInfo") or {}).get("model")
    return {
        "model": row.get("model") or tool["model"], "description": description, "specialty": specialty,
        "inputs": sorted(inputs), "thinking": thinking, "default_thinking": row.get("defaultReasoningEffort"),
        "default": row.get("isDefault") is True, "upgrade": upgrade,
        "previous": bool(upgrade or PREVIOUS.search(description)), "uncertain": bool(NEGATIVE.search(hints)),
        "traits": [key for key, pattern in TRAITS.items() if re.search(pattern, hints, re.I)],
    }


def catalog(codex, tools, allowed):
    """为本次调用读取 codex 目录。仅当目录失败或为空时，才按 tools 和 allowed 提供备用信息。"""
    try:
        rows, hidden = list_models(codex)
        if tools and hidden:
            tools = {name: item for name, item in tools.items() if name not in hidden}
        if rows:
            models = {}
            for row in rows:
                model = require_text(row, "model")
                if model not in hidden and (tools is None or model in tools):
                    models[model] = describe(row, (tools or {}).get(model, {}), allowed)
            return "model/list", "", list(models.values())
        warning = "本批模型目录没有可见条目"
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        warning = f"本批模型目录查询失败，未采用部分结果。{error}"
    if tools:
        return "create_thread", warning, [describe({}, tool, allowed) for tool in tools.values()]
    return "host_default", warning, []


def recommend(row, models, source):
    """在 source 返回的 models 中，为新增窗口 row 过滤硬约束，再按任务偏好给出建议。"""
    primary, secondary, target = task_preference(row["role"], row["kind"])
    preferred = primary + secondary
    target = row.get("thinking", target)
    result = {**row, "target": target, "preferred": preferred, "candidates": [], "params": None}
    if source == "host_default" and row["inputs"] == ["text"] and not row.keys() & {"model", "thinking"}:
        return dict(result, status="default", params={}, reason="目录不可用，纯文字且没有用户指定项，省略两项并核对宿主实际配置")

    # 指定型号或强度不能改成其他选项。设计、界面核对及音频任务不能靠默认模型猜测输入能力。
    eligible = [m for m in models if "model" not in row or m["model"] == row["model"]]
    if not eligible:
        reason = "指定型号未确认可用" if "model" in row else "没有目录与建窗工具共同确认的型号"
        return dict(result, status="blocked", reason=reason + "，暂停并向用户说明可选项")
    eligible = [m for m in eligible if set(row["inputs"]).issubset(m["inputs"])]
    if not eligible:
        return dict(result, status="blocked", reason="不能确认候选支持全部所需输入：" + "、".join(row["inputs"]))
    if "thinking" in row:
        eligible = [m for m in eligible if target in m["thinking"]]
        if not eligible:
            return dict(result, status="blocked", reason=f"无法同时满足输入要求和用户指定的 {target}，等待用户决定")

    def rank(model):
        """按 model 的能力、旧版提示、可用档位及默认标记比较，同等条件保留目录顺序。"""
        matches = tuple(trait in model["traits"] for trait in preferred)
        relevant = any(matches[:len(primary)])
        return (relevant, not model["uncertain"], not model["previous"],
                target in model["thinking"], matches, model["default"])

    eligible.sort(key=rank, reverse=True)
    result["candidates"] = [m["model"] for m in eligible]
    chosen = eligible[0]
    matched = [trait for trait in preferred if trait in chosen["traits"]]
    if chosen["uncertain"]:
        return dict(result, status="review", reason="说明中有否定表达，先核对原文和官方能力说明")
    if not set(primary).intersection(matched) and "model" not in row:
        return dict(result, status="review", reason="无法确认主要能力，统筹须结合候选的官方说明和工具限制再选")
    if len(eligible) > 1 and rank(chosen) == rank(eligible[1]):
        return dict(result, status="review", reason="首选候选并列，请结合本次任务及官方说明判断")
    params = {"model": chosen["model"]}
    reasons = ["用户指定型号" if "model" in row else "说明或专长提示" + "、".join(matched)]
    if chosen["default"]:
        reasons.append("目录标记为默认型号")
    if chosen["previous"]:
        reasons.append("有旧版或升级提示，请核对迁移信息")
    if chosen["upgrade"] and chosen["upgrade"] not in result["candidates"]:
        reasons.append("升级目标未列入本次可选范围")
    if "thinking" in row:
        reasons.append("用户指定强度")
    if target in chosen["thinking"]:
        params["thinking"] = target
    else:
        lower = [e for e in EFFORTS[:EFFORTS.index(target)] if e in chosen["thinking"]]
        if lower:
            params["thinking"] = lower[-1]
            reasons.append(f"目标 {target} 不可用，降至 {lower[-1]}")
        else:
            reasons.append(f"未确认可用的 {target} 或较低档位，省略强度并核对实际值")
    return dict(result, status="ready", params=params, reason="。".join(reasons))


def select(batch, codex=DEFAULT_CODEX):
    """先校验 batch 内所有窗口和工具约束，再用同一 codex 目录为本批新增成员给出建议。"""
    if not isinstance(batch, dict) or batch.keys() - {"windows", "tool_models", "tool_thinking"}:
        raise ValueError("输入应只包含 windows 及可选的 tool_models、tool_thinking")
    if not isinstance(batch.get("windows"), list) or not batch["windows"]:
        raise ValueError("windows 应为非空新增窗口数组")
    windows = [prepare_window(row) for row in batch["windows"]]
    tools = tool_catalog(batch["tool_models"]) if "tool_models" in batch else None
    allowed = text_list(batch.get("tool_thinking", list(EFFORTS)), "tool_thinking")
    source, warning, models = catalog(codex, tools, allowed)
    return {"source": source, "warning": warning, "models": models,
            "windows": [recommend(row, models, source) for row in windows]}


def main():
    """从标准输入接收一批新增窗口，输出结构化候选，配置输入错误时不启动查询。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex", default=DEFAULT_CODEX, help="本机 Codex CLI 路径")
    args = parser.parse_args()
    try:
        result = select(json.load(sys.stdin), args.codex)
    except (TypeError, ValueError) as error:
        parser.exit(1, f"模型选型输入无效：{error}\n")
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
