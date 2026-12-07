# Agent Handoff Relay

[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE) [![Latest release](https://img.shields.io/github/v/release/Lee2277-t/agent-handoff-relay?display_name=tag)](https://github.com/Lee2277-t/agent-handoff-relay/releases)

[简体中文](README.zh-CN.md)

Pick up unfinished work in Codex or DSH NEXT after a session ends unexpectedly. The next agent can skip checks with valid evidence and focus on the first unresolved step.

> **下载**：[v0.9.0 Windows x64 ZIP](https://github.com/Lee2277-t/agent-handoff-relay/releases/latest)（不再需要先点进预发布页）。
>
> **可复现性**：ZIP 内含 bundled Python，二进制无法与源码逐字节对账；仓库只保留了初版与发布两次提交，不含完整开发历史。需要审计二进制时，请自行用仓库源码打包。
## Try the Windows demo

Extract the Windows x64 ZIP and run this in PowerShell from the extracted folder.

```powershell
.\Handoff.bat demo
```

An editor process exits during a two-step inventory task. The demo recovers the unfinished step, reproduces a money calculation bug, and verifies the fix. The previously accepted check runs zero extra times. A change to a test input then reopens the receipt. The demo uses a temporary project and bundled Python. It works without an agent account.

## Use your project's tests

```powershell
.\Handoff.bat --project 'C:\my-project' connect --dry-run --codex
.\Handoff.bat --project 'C:\my-project' connect --codex
```

Run `connect --codex` from the new installation after moving or upgrading. It rebinds project MCP files it generated and carries forward any prior opt-in to `verify_step`. If the configuration has custom settings, it keeps that file intact and returns the replacement `codexToml` snippet. `--dry-run` reports the planned write before changing project files.

Find candidate tests with `scan`. Register one check before editing, using an existing test and the files or directories its result depends on.

```powershell
.\Handoff.bat --project 'C:\my-project' scan --in tests
.\Handoff.bat --project 'C:\my-project' track --goal 'Verify inventory totals' --check tests/totals.test.mjs --watch-dir src --ref package.json --expect none
```

`scan` reads candidate files and suggests a runner. The plan can specify a runner explicitly. The command above registers the step as `check`. Add several `--watch-dir` or `--ref` arguments as needed. New, changed, or removed files invalidate a prior receipt. `resume` shows the affected paths and change counts for snapshots recorded by v0.5. A missing or unreadable scope requires review. Directory checks exclude known caches, tool state, virtual environments, and `node_modules`.

Use a plan file for several ordered steps. Each step can use both `files` and `watchDirs`.

```json
{
  "goal": "Verify inventory totals",
  "steps": [
    {"id": "totals", "title": "Sum prices in cents", "check": "tests/totals.test.mjs", "runner": "node-test", "files": ["package.json"], "watchDirs": ["src"]}
  ]
}
```

```powershell
.\Handoff.bat --project 'C:\my-project' track --file 'C:\my-project\plan.json' --expect none
$state = .\Handoff.bat --project 'C:\my-project' resume --json | ConvertFrom-Json
.\Handoff.bat --project 'C:\my-project' verify totals --check tests/totals.test.mjs --runner node-test --expect $state.recovery.revision
```

To revise a plan, run `track` with the current `recovery.revision`. Within the same goal, a passed receipt carries forward when the step ID, runner, test file, and full set of input and directory fingerprints still match. A changed test or input reopens the affected step.

Use `unittest`, `pytest`, or `node-test` for an existing test file. `script` is the default for standalone Python checks. Run `connect` from a terminal that can see Node.js 22+ or the project's Python installation. It remembers detected runtime paths in the project's local state so agent terminals with a restricted `PATH` can still run checks. `pytest` prefers the project's `.venv` when present. The Node runner loads one test file in its own process without spawning another test worker. All-skipped and incomplete framework runs leave the step unresolved.

In a new conversation in the same project, say “Continue this project.” Codex can read the status through the project MCP server after trusting the project. DSH NEXT follows the project rules and CLI. The optional `--allow-verify` connection exposes a tool for running the registered check under Codex's tool approval policy.

On Windows, `recovery.next.nativePowerShell` runs registered scripts, `node-test`, `pytest`, or `unittest` in the current DSH NEXT terminal and saves the receipt. A later session can read `finishArgs` to record an already completed check after an interruption. Run `connect` after upgrading to update the DSH NEXT project instructions.

### After a timeout

Run `resume --json` and check the step's `execution` field. `prepared` means no runner has registered yet. `process-present` means the registered PID is still visible. `stopped` means the process has exited or its PID is absent. `unknown` means the status could not be established. `execution.launchedAt` is the time the runner registered. The receipt's `startedAt` is the time the attempt was prepared.

Resolve `recovery.activeAttempt` first, even if a changed input has reopened an earlier step in `recovery.next`. When `activeAttempt.settleArgs` is available, wait for that native check and record its original result in one command.

```powershell
$state = .\Handoff.bat --project 'C:\my-project' resume --json | ConvertFrom-Json
$step = $state.recovery.activeAttempt.settleArgs
.\Handoff.bat --project 'C:\my-project' settle $step.id --expect $step.revision --wait-seconds 15
```

The wait defaults to 15 seconds and accepts 0–60 seconds. Use `0` for a single observation. Exit code `0` means the original check passed, `4` means its receipt was not accepted, `5` means it is still pending, and `6` means the runner stopped without a result. On exit code `3`, read `resume --json` again to get the latest revision.

Use `finish` with `finishArgs` to record a completed check immediately. Use `abandon` with `abandonArgs` to withdraw an unlaunched or stopped attempt without a result before retrying. A withdrawn command that arrives late exits before executing the test. The tool observes its registered runner. Check the client or original terminal for the conversation, manually launched commands, and any child processes. Managed verification records require v0.6 or later.

## What is kept

State stays in the project's `.agent-handoff` folder. A receipt binds a check result to the exact test file and dependency contents. Changed inputs invalidate the receipt. Interrupted runs keep a start record, and overlapping writers are protected by a project lock and revision checks. The next action comes back with each verification result.

Recovery covers the steps, files and directories listed in the plan. Include configuration outside watched directories when it affects the check. Use a Markdown handoff for decisions, constraints or work that has no executable check. Reading a checkpoint is read-only, and running project tests still requires current authorization. Upgrade the project connection before using directory receipts created by v0.4.

## Source and verification

Run `python handoff.py demo` or `python tests/smoke.py` with Python 3.10+. If Node.js and pytest are available, the smoke suite exercises them as well as unittest. See the [build instructions](tools/README.md) for the portable package and [runtime notices](THIRD-PARTY.md) for bundled dependencies.

The project source is available under the [MIT License](LICENSE).
