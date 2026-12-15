# 自动配置与首次信任

适用于本机运行的 Codex 桌面独立聊天和同一用户配置下的 Codex CLI。用户授权用本 Skill 建窗后，由统筹完成检查和配置。用户无需复制文件或手写 JSON。以下菜单文字与按键已在 macOS 的 Codex CLI 0.172.0 核对，其他版本以屏幕底部的按键提示为准。

## 第一步 · 统筹检查状态并按需配置

1. 在目标项目目录运行 `python3 -B <本 Skill 的绝对路径>/scripts/hook_status.py`。它从 Codex 的 `hooks/list` 只读查询本项目配置。按事件、匹配器、命令和同步模式找到本 Skill 的处理程序，确认启用开关和信任状态。用户目录受沙箱限制时由统筹申请运行这次检查所需的权限。避免用文件存在或历史信任记录推断当前定义已获信任。
2. 返回 `ready` 表示已启用且为 `trusted` 或 `managed`，直接继续，保留现有配置及信任。用户主动停用、管理员禁用或已有相关自定义定义时保留现状，说明对职责恢复的影响。
3. 返回 `missing` 时，核对用户配置目录（默认 `~/.codex/`，设置了 `CODEX_HOME` 时使用其值）下的 `hooks.json`、`config.toml` 内联定义及生效的 hooks 功能开关。已停用或已有相关定义时避免重复注册。确认缺失后由统筹运行 `python3 <本 Skill 的绝对路径>/scripts/install_hook.py`，自动创建或合并 `hooks.json`，保留其他处理程序和顺序。若沙箱要求写入批准，由统筹发起该次审批。配置无法解析或存在冲突时保留原文件，报告具体问题。
4. 写入后再次查询运行时状态。本次建窗首次得到 `needs_review` 时，统筹在目标项目目录运行 `python3 -B <本 Skill 的绝对路径>/scripts/open_hook_review.py`，按宿主要求申请打开可见终端的权限。它会在 macOS Terminal 显示原生审核菜单。仅当选中 SessionStart 且只有一条待审命令时自动定位。核对到单条详情且底部为 `t trust · esc back` 时，请用户核对 `^compact$`、`collab.py hook` 并按小写 `t`；其他界面按下表指导。已打开的审核窗口直接复用。未信任时 Codex 会跳过此项，压缩时不会补弹审核框。确认后复查实际状态。
5. 若查询失败或结果含糊，报告「状态待确认」并通过下方的 `/hooks` 复核，不能据此推定缺失并重复安装。用户要求一步步指导时，根据当前画面一次只给下一步。

审核期间可登记待命成员。统筹和待派成员所在项目的状态均为 `ready` 后，才能启动正式执行或只读评估。停用、冲突、待审和无法确认都先待命。若用户在了解「压缩后无法保证自动恢复职责」后明确同意当次跳过，统筹可对这一笔 `sync` 加 `--allow-without-hook`，并在派工消息写明职责和手动 `show` 核对方式。该选项仅跳过本次 Hook 就绪检查，不能代替用户授权、真实身份校验或修复失败的宿主连接。

以下配置示例供审核时核对。安装器使用实际的绝对路径。手工使用 `$HOME` 时须用双引号，单引号会让 shell 把变量当成字面路径。首次信任由用户确认，统筹不代填信任记录。

```json
{
  "hooks": {
    "SessionStart": [{
      "matcher": "^compact$",
      "hooks": [{
        "type": "command",
        "command": "/usr/bin/python3 \"$HOME/.codex/skills/coordinate-work-windows/scripts/collab.py\" hook"
      }]
    }]
  }
}
```

## 第二步 · 在 Codex 中审核并信任

通常直接在已打开的详情里完成确认。若自动打开失败或用户选择手动操作，可在项目目录运行 `codex`，或指定目录，例如 `codex -C ~/my-project`。

| 屏幕上看到什么 | 下一步怎么做 |
|---|---|
| 启动时出现 **Hooks need review** | 选 **Review hooks**，按回车。如果启动后直接进入聊天，在 **Codex 输入框**输入 `/hooks` 并回车。 |
| **Hooks** 事件列表中，`SessionStart` 的 `Review` 为 1 | 选中 `SessionStart`，按回车查看具体条目。 |
| **SessionStart hooks** 中出现 `Unnamed hook · new` | 核对 `Matcher` 为 `^compact$`，`Source` 是刚配置的用户文件，`Command` 是指定的 Python 执行本 Skill 的 `scripts/collab.py hook`，`Mode` 为 `Sync`。与预期相符后按小写 **t** 信任这一条。 |
| 条目前是 `[x]`，详情显示 `Trust  Trusted` | 已启用并信任，设置自动保存。按 **Esc** 返回。此时空格或回车会切换开关，无需再按一次确认。 |

其他 Hook 也在待审核时，只信任已核对的这一条。修改 Hook 定义后，按 Codex 的提示重新审核。若管理策略禁用 Hook，向用户说明限制。出现 `[x]` 和 `Trusted` 后，配置流程即告完成；以后创建需求窗口直接沿用。

[Codex 官方 Hook 配置与信任说明](https://learn.chatgpt.com/docs/hooks#review-and-trust-hooks)
