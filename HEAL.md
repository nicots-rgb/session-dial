# HEAL.md: diagnosing and repairing session-dial

`session-dial` talks to Claude Code, Codex (ChatGPT desktop app), and Antigravity through each app's local files, CLI commands, and plugins. Any app update can change a flag, database column, or transcript row type. Hand this file to your AI agent whenever `doctor` reports a `FAIL`.

## 1. Run the read-only health check

Single-PC mode:

```powershell
python dial.py doctor
```

Multi-PC mode (checks this PC and every peer listed in `peers.json`):

```powershell
python dial.py doctor --peers
```

Each check prints `OK`, `SKIP`, `INFO`, `WARN`, or `FAIL`. Every PC also saves `~/.session-dial/last-known-good.json` on a clean run and prints which app versions changed since then, so an update-related break stands out immediately.

## 2. Setup issues: rerun the installer

Rerun `install.ps1` (or double-click `setup.cmd`) on the affected PC if `doctor` flags:

- a connector is not registered or points to an old path
- the Claude inbox add-on is not installed
- the peer service is not running or missing its Startup shortcut
- `tailscale serve` does not map the configured port (default `47810`) to `127.0.0.1:<local_port>` (default `47811`)

`install.ps1` is safe to rerun, validates `~/.codex/config.toml` before writing, and backs up every modified config file first (`*.bak-session-dial-*`). In multi-PC mode, verify that `peers.json` is identical on every PC and that every machine alias uses lowercase letters, digits, and single internal hyphens (`a-z`, `0-9`, `-`, max 30 chars, excluding `all`, `local`, `here`, `this`).

Two cases do not need the installer:
- **A peer PC runs an older `dial.py` version:** the `serve` supervisor reloads automatically within about a minute of a `VERSION` change in `dial.py`.
- **A Claude Code session has no active heartbeat (`WARN`):** sessions started before the inbox add-on was installed need a new session to load the plugin.

## 3. App update seam map

When an app update breaks a check, `doctor` identifies the seam:

| Seam | What session-dial relies on | How to inspect the new shape |
|---|---|---|
| Claude session list | `claude agents --json` (`sessionId`, `name`, `status`, `cwd`, `startedAt`) | Run `claude agents --json` and inspect keys |
| Claude transcripts | `~/.claude/projects/*/<sessionId>.jsonl` | Inspect the last 20 lines of a recent transcript |
| Claude inbox hand-over | `claude-marketplace/plugins/session-dial/hooks/register.ts` (`$.prompt.submit`, `$.fs.*`) | Read `~/.session-dial/claude/<sessionId>/last-error.json` beside `alive.json` |
| Codex thread list | `~/.codex/state_*.sqlite`, table `threads` | Run `PRAGMA table_info(threads);` |
| Codex send | `codex queue --thread <id> --message <text>` | Run `codex queue --help` |
| Codex replies | Rollout JSONL `response_item` + `event_msg` (`task_complete`, `turn_aborted`) | Inspect the end of a recent rollout file |
| Antigravity list | `~/.gemini/antigravity/conversation_summaries.db` | Run `PRAGMA table_info(conversation_summaries);` |
| Antigravity send | `language_server.exe agentapi send-message` (path parsed from `bin/agentapi.bat`) | Run the binary with `agentapi send-message --help` |
| Antigravity replies | `brain/<id>/.system_generated/logs/transcript.jsonl` row types (`USER_INPUT`, `PLANNER_RESPONSE`, `SYSTEM_MESSAGE`, `GENERIC`, `ERROR_MESSAGE`) | Count row types in a recent transcript |

## 4. Safe repair workflow

1. **Back up before editing:** copy `dial.py` or `register.ts` first.
2. **Stay backward-compatible:** accept both the old and new field shapes so a second PC that has not updated yet keeps working. Detect optional APIs by feature check (like `$.fs.remove` in `register.ts`) rather than version branches.
3. **Validate before shipping:**
   - Syntax check: `python -m py_compile dial.py`
   - Unit and security suite: `python -m unittest discover -s tests -v`
   - If you edited the Claude plugin: run `claude plugin validate claude-marketplace/plugins/session-dial`, bump `version` in `plugin.json`, then run `claude plugin marketplace update session-dial-local` and `claude plugin update session-dial@session-dial-local --scope user`.
4. **Bump `VERSION` in `dial.py`** once verified so any running `serve` supervisor reloads automatically, then rerun `python dial.py doctor --peers`.

## 5. Adapting to macOS or Linux

v1.0 is built and tested on Windows 11, and `dial.py serve` intentionally fails closed on non-Windows platforms so an unverified loopback server cannot accept spoofed local headers. Almost all of `dial.py` is cross-platform standard-library Python; four seams need porting:

1. **Tailscale client socket verification (`tcp_client_pid`, `parent_map`, `tailscale_service_pid`, `PeerHandler._allowed`):** uses Win32 `GetExtendedTcpTable`, `CreateToolhelp32Snapshot`, and `sc queryex Tailscale`. On Linux/macOS, verify the loopback client PID via `/proc/net/tcp` + `/proc/<pid>/status` (Linux) or `lsof` (macOS) against the `tailscaled` daemon PID before removing the Windows-only guard in `serve_main`, `serve_worker`, and `PeerHandler._allowed`.
2. **Codex executable discovery (`Codex.exe`):** falls back to PowerShell `Get-AppxPackage` when `codex` is not on `PATH`. On macOS/Linux, check `shutil.which('codex')` or the app bundle path.
3. **Codex thread wake-up (`Codex.poll`):** uses `os.startfile("codex://threads/wake/<id>")`. On macOS use `open`, on Linux use `xdg-open`.
4. **Antigravity `agentapi` discovery (`Antigravity.agentapi_exe`):** parses `~/.gemini/antigravity/bin/agentapi.bat`. On macOS/Linux, inspect the shell wrapper in `~/.gemini/antigravity/bin/`.

The Claude plugin (`register.ts`) already resolves `/Users/<name>` and `/home/<name>` paths alongside `C:/Users/<name>`.
