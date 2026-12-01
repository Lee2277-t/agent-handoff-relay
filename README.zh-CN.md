# Agent 项目交接

[English](README.md)

在 Codex 和 DSH NEXT 之间继续未完成的工作。开工前登记验收步骤，用工具运行项目检查，检查结果立即写入项目。上一轮意外中断时，新对话说「继续这个项目」，可以跳过当前证据仍然有效的步骤，从首个待验收步骤接手。

Windows x64 便携版自带 Python。源码可用 Python 3.10+ 运行。交接记录保存在项目内，Git 基线检查需要 Git。本工具可在无 Git 项目使用关键文件指纹。解压后先运行 `./Handoff.bat demo`，用一次性示例看完整的中断与恢复过程。

## 接入项目

将下面路径替换为 Agent 实际打开的项目目录。在工具解压目录执行。

```powershell
.\Handoff.bat --project 'D:\项目' connect --dry-run --codex
.\Handoff.bat --project 'D:\项目' connect --codex
```

命令追加一小段项目路由，既有 `AGENTS.md` 和非空 `AGENTS.override.md` 的其他内容会保留。`--codex` 在项目缺少配置时生成只读 MCP 配置。Codex 使用原生 MCP 时需先信任该项目。DSH NEXT 走项目规则和 CLI。项目配置含本机路径，适合留在本地。

对你信任的项目，可用 `connect --codex --allow-verify` 生成额外开放 `verify_step` 的配置。它会执行本轮明确选择、与登记指纹一致的项目检查，并写入验收回执。Codex 工具审批仍由当前客户端设置决定。

如果项目已有一份 `HANDOFF.md`、`CODEX_HANDOFF.md`、`AGENT_HANDOFF.md` 或 `handoffs/<工作流>/current.md`，工具会沿用这一入口。找到多份时，使用 `connect --legacy 'handoffs/工作流/current.md'` 指定本轮入口。

升级或换解压目录后，从新版运行 `connect --codex`，工具会更新自己生成的项目 MCP 配置，并保留原有的 `verify_step` 选项。手写或修改过的配置会原样保留，可用返回的 `codexToml` 更新 `project_handoff` 一节。先加 `--dry-run` 可预览将改动的文件。读取含观察目录的回执需要 v0.4。

## 从中断中恢复

用 `scan` 找到已有测试，单步任务可直接登记。

```powershell
.\Handoff.bat --project 'D:\项目' scan --in tests
.\Handoff.bat --project 'D:\项目' track --goal '验收库存金额汇总' --check tests/test_totals.py --watch-dir src --ref pyproject.toml --expect none
```

`scan` 只读并给出运行方式建议。可以用 `--runner` 明确指定，单步任务的步骤 ID 为 `check`。`--watch-dir` 会记录目录内的文件名和内容，新增、删除或改动都会触发复验。v0.5 生成的快照支持在 `resume` 中查看具体变化和各类数量。已知缓存、虚拟环境和依赖安装目录会排除。目录缺失、不可读或超出扫描上限时，步骤保持待核对。目录外的配置用 `--ref` 补充。

多步骤任务用 `plan.json` 按顺序列出步骤。每步可同时设置 `files` 和 `watchDirs`。

```json
{
  "goal": "验收库存金额汇总",
  "steps": [
    {"id": "totals", "title": "按 SKU 汇总整数分", "check": "test_totals.py", "runner": "unittest", "files": ["pyproject.toml"], "watchDirs": ["src"]}
  ]
}
```

```powershell
.\Handoff.bat --project 'D:\项目' track --file 'D:\项目\plan.json' --expect none
$status = .\Handoff.bat --project 'D:\项目' resume --json | ConvertFrom-Json
.\Handoff.bat --project 'D:\项目' verify totals --check test_totals.py --runner unittest --expect $status.recovery.revision
```

`verify` 以项目目录为工作目录运行当前会话选定的检查，退出码、开始结束时间和输入指纹即时记录，检查输出留在本次终端。验收返回新的 `next` 和 `verifyArgs`，有结果后可以直接接手。启动恢复只读取证据，运行检查时使用本轮授权。

| `runner` | 复用方式 |
| --- | --- |
| `script`（默认） | 项目内用退出码报告结果的 Python 检查脚本 |
| `unittest` | 现有的 Python unittest 测试文件 |
| `pytest` | 现有 pytest 测试文件。优先使用项目的 `.venv` |
| `node-test` | 现有 Node.js `node:test` 测试文件。需要 Node.js 22 或更新版本 |

在能运行项目 Node.js 或 Python 的终端执行 `connect`。工具会在项目本地记录找到的运行时，方便 PATH 受限的 Agent 终端运行测试。Node 验收在独立进程中加载一个测试文件，不额外启动测试进程。测试全部跳过或提前退出时，步骤会保持待验收。

Windows 上，DSH NEXT 可直接运行 `recovery.next.nativePowerShell`，在当前终端运行普通脚本、`node-test`、`pytest` 或 `unittest` 并登记回执。会话在测试完成后中断时，下一轮可以根据 `finishArgs` 直接登记。升级后运行 `connect` 更新项目规则。

### 超时后接手

运行 `resume --json` 查看步骤的 `execution`。`prepared` 表示命令已准备，验收进程尚未登记。`process-present` 表示登记的进程号仍可见。`stopped` 表示该进程已退出或进程号已消失。`unknown` 表示无法判断，常见于旧记录、另一台机器或进程查询不可用。`execution.launchedAt` 是进程实际登记的时间，回执中的 `startedAt` 是准备验收的时间。

优先处理 `recovery.activeAttempt`。即使输入变更让更早的步骤重新出现在 `recovery.next`，也先收尾已经启动的验收。有 `activeAttempt.settleArgs` 时，一条命令就能等原验收进程结束并登记结果。

```powershell
$state = .\Handoff.bat --project 'D:\项目' resume --json | ConvertFrom-Json
$step = $state.recovery.activeAttempt.settleArgs
.\Handoff.bat --project 'D:\项目' settle $step.id --expect $step.revision --wait-seconds 15
```

默认等待 15 秒，范围为 0 到 60 秒。传 `0` 只检查一次。退出码 `0` 表示原验收通过，`4` 表示回执未通过验收，`5` 表示仍待结果，`6` 表示进程已停止且没有结果。遇到退出码 `3` 时，用 `resume --json` 获取最新版本。

有 `finishArgs` 时执行 `finish 步骤ID --expect 版本`，立即登记已完成的验收。有 `abandonArgs` 时可执行 `abandon 步骤ID --expect 版本`，撤回尚未启动或已停止且未产出结果的尝试，再重新验收。已撤回的准备命令即使后来才被调用，也会在运行测试前退出。工具观察自身登记的验收进程。客户端会话、手工命令及派生进程的状态在各自终端查看。受管理的验收记录需要 v0.6 或更高版本读取。

| 恢复结果 | 现场动作 |
| --- | --- |
| 有成功回执，脚本和输入仍匹配 | 跳过这一步 |
| 输入被修改或缺少通过回执 | 先检查现有改动并验收，再决定要改什么 |
| 验收仍在等待结果，有 `settleArgs` | 等原验收结束并登记结果 |
| 验收脚本本身发生变化 | 核对条件，恢复原脚本或用当前版本明确登记新计划 |

恢复范围取决于开工时登记的计划、列出的输入和实际通过 `verify` 运行的检查。测试跨过其他依赖文件时，请把会影响结果的文件加入 `files`。所有状态保存在项目的 `.agent-handoff` 中。用当前 `recovery.revision` 更新计划时会归档旧版。在同一目标下，步骤 ID、运行方式、测试文件和全部输入指纹都匹配的通过回执会保留。测试或输入变化的步骤重新验收。

## 手动交接长任务和决策

```powershell
.\Handoff.bat --project 'D:\项目' resume --json
.\Handoff.bat --project 'D:\项目' template --out 'D:\项目\.agent-handoff\draft.md'
```

填好草稿，再保存。`--expect` 使用首个命令返回的 `revision`。第一次保存且没有旧交接时使用 `none`。可以多次传 `--ref`，记录恢复时需要复验的关键文件。

```powershell
.\Handoff.bat --project 'D:\项目' save --file 'D:\项目\.agent-handoff\draft.md' --expect none --ref 'src\app.py' --writer 'Codex'
```

从旧交接迁移时，用 `resume --json` 返回的 `legacy-…` 版本保存结构化快照。旧文件会保留，启动规则会优先指向新快照。每次保存会归档前一份记录，可用 `history` 查看存档位置。保存时会拒绝已经过期的版本号，让多个对话先读取最新内容再合并。

## 新对话继续

在同一个项目开新对话，告诉 Agent「继续这个项目」。也可以先使用 `resume` 查看记录和差异。

- Git 核对提交、分支和工作树状态标记。已记录的关键文件会重新计算 SHA-256，能识别更改、缺失或无法访问。工作树状态标记只反映状态分类，关键文件请用 `--ref` 指定。
- 交接数据默认在 `.agent-handoff`，包括当前文件、草稿和历史。项目连接只写入项目目录。交接的下一步用于定位，实际执行范围由本轮授权决定。
- 工具进程之间使用项目锁和版本核对。`.agent-handoff/write.lock` 是常驻的协调文件，写入冲突以命令返回的状态为准。手工交接适合记录验收脚本覆盖不到的决策、限制和后续范围。

## 验证与参考

运行 `python -X utf8 tests\smoke.py`，便携版也可用 `.\runtime\python.exe -X utf8 tests\smoke.py`。测试用独立项目验证入口、旧文档保留、文件漂移和旧版本写入冲突。

交接字段沿用本地 `project-handoff` 技能的工作方式。参考了 [codex-session-skills](https://github.com/mm-arturo/codex-session-skills) 的仓库核对流程和 [cross-agent-handoff](https://github.com/kristianrolando/cross-agent-handoff) 的单一当前入口。
