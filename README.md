# session-dial

[![Tests](https://github.com/nicots-rgb/session-dial/actions/workflows/tests.yml/badge.svg)](https://github.com/nicots-rgb/session-dial/actions/workflows/tests.yml) [![nicots-rgb/session-dial MCP server](https://glama.ai/mcp/servers/nicots-rgb/session-dial/badges/score.svg)](https://glama.ai/mcp/servers/nicots-rgb/session-dial)

Ask your open **Codex** session to review what **Claude Code** just built, dial an **Antigravity** or **Hermes** session on your other PC, or spawn a fresh desktop-visible session when existing chats are busy. Built for Windows with Python 3.11+ standard library only and optional peer-to-peer multi-PC routing over Tailscale.

https://github.com/user-attachments/assets/d73726ea-0cb9-4e07-8d4f-72009fb79446

## Why I built this

I work in marketing, where my daily work involves writing, design and visuals, and building my own internal tools with AI. Like a lot of people using AI, I keep multiple subscriptions because each tool excels at different things. You start a project in one app and want another app to verify it, review it, or handle one specific piece. For the longest time I'd just copy-paste between tabs and apps. I wished those live sessions could simply talk to each other, and now they can.

I also run an always-on workstation at home and travel frequently with a laptop. Each app's remote features help me continue my workstation chats, but I often start new sessions on my laptop since it has a stronger GPU for design work. I wanted a simple, zero-dependency way for my open Windows sessions in Claude Code, Codex, and Antigravity to read and message each other directly on one PC or across machines over Tailscale. I built this for my own setup, cleaned it up so other people's agents can install and maintain it, and shared it here under MIT as-is.

## What makes it different

- **Native open sessions:** Talks directly to your existing Claude Code, Codex Desktop, and Antigravity sessions with their full local history intact, rather than opening fresh API chats in a separate hub.
- **Direct peer-to-peer multi-PC routing:** Single-PC mode works with zero configuration; optional multi-PC mode connects Windows machines directly over Tailscale with zero central server.
- **Synchronous replies back to the caller:** Wakes the target session through each app's native door and returns its final reply straight to the calling session (instead of leaving messages in a polling-only mailbox).

## Fastest setup: ask your AI to install it

> **Before you run:** Windows 11 tested · Python 3.11+ · Tailscale optional (single-PC works out of the box) · Every edited config is backed up first · See [Security model](#security-model) and [Uninstall](#uninstall) below.

Paste this into Claude Code, Codex, or Antigravity:

```text
Clone https://github.com/nicots-rgb/session-dial into a local folder outside any cloud-sync directory. Read README.md and install.ps1 first, summarize what install.ps1 will change on this PC, wait for my go-ahead, then run install.ps1 and verify everything with `python dial.py doctor`. Report the doctor output back to me.
```

Single-PC mode works immediately with zero extra configuration. Multi-PC mode over Tailscale is opt-in through `peers.json`.

## How it works

`dial.py` is a single standard-library Python script that exposes five MCP tools (`list_sessions`, `read_session`, `send_message`, `start_session`, `get_reply`) to whichever desktop apps you have installed.

```mermaid
flowchart LR
    subgraph PC1["PC 1 (local)"]
        CC1["Claude Code"] <-->|MCP stdio| D1["dial.py"]
        CX1["Codex Desktop"] <-->|MCP stdio| D1
        AG1["Antigravity"] <-->|MCP stdio| D1
        HM1["Hermes"] <-->|MCP stdio| D1
        D1 -->|inbox/outbox plugin| CC1
        D1 -->|codex queue + SQLite| CX1
        D1 -->|agentapi + SQLite| AG1
        D1 -->|hermes CLI + state.db| HM1
    end
    subgraph PC2["PC 2 (optional, over Tailscale)"]
        TS["tailscale serve :47810"] -->|127.0.0.1:47811| S2["dial.py serve"]
        S2 <--> APPS2["Claude Code / Codex / Antigravity / Hermes"]
    end
    D1 -.->|optional multi-PC HTTP over tailnet| TS
```

### The five MCP tools

| Tool | What it does |
|---|---|
| `list_sessions` | Searches live sessions across installed apps (and configured peer PCs) by `app`, `machine`, and `query` |
| `read_session` | Reads recent turns from any session without waking it, and lists or opens Antigravity conversation artifacts (`artifact=<name>`) |
| `send_message` | Delivers a visible, labeled turn into a target session (`expect_reply=true` waits and auto-delivers late replies if the wait expires; `expect_reply=false` sends a one-way FYI) |
| `start_session` | Starts a fresh session in Claude Code, Codex, Antigravity, or Hermes with optional `model` and reasoning `effort` overrides (persisted across resumed turns) |
| `get_reply` | Continues waiting for or fetches a reply sent earlier, including live progress hints while the target is still working |

### How each app receives messages

| App | Discover | Read | Deliver, start, and collect reply |
|---|---|---|---|
| **Claude Code** (Code tab) | `claude agents --json` | `~/.claude/projects/*/<id>.jsonl` | Writes to `~/.session-dial/claude/<id>/inbox/`. The included MIT plugin (`claude-marketplace/`) submits the turn and writes the final answer to `outbox/<id>.json`. `start_session` runs the opening turn via `claude -p --session-id` and opens it in Claude Desktop (`claude --desktop --resume`). |
| **Codex** (ChatGPT desktop) | `~/.codex/state_*.sqlite` | Thread rollout JSONL | Runs `codex queue --thread <id> --message <text> --resume` (with `codex://threads/wake/<id>` fallback). `start_session` runs `codex exec --json` and wakes the thread in Codex Desktop. |
| **Antigravity** | `~/.gemini/antigravity/conversation_summaries.db` | `brain/<id>/.system_generated/logs/transcript.jsonl` plus artifacts | Calls `language_server.exe agentapi send-message` (or `new-conversation` for `start_session`) against the running local hub and extracts the final `PLANNER_RESPONSE`. |
| **Hermes** (`v1.0+`) | `state.db` (`%LOCALAPPDATA%\hermes` or `~/.hermes`) | `messages` table in `state.db` | Runs `hermes chat --resume <id> --query-file` (or `--source desktop` for `start_session`) with `--format stream-json`. Supports optional local-backend auto-start and idle unload hooks in `peers.json`. |

## Requirements

**Required (single-PC mode):**
- Windows 10 or 11 (tested on Windows 11)
- Python 3.11+ from [python.org](https://www.python.org/downloads/windows/) (standard library only, zero `pip` installs; uses built-in `tomllib` to validate Codex config edits)
- Any combination of two or more of **Claude Code**, **Codex (ChatGPT desktop app)**, **Antigravity**, and **Hermes** (or one app if you want sessions within it to talk)

**Optional (multi-PC mode):**
- [Tailscale](https://tailscale.com/) signed in to the same tailnet account on each PC
- An identical `peers.json` file on each PC copied from `peers.example.json`

## Manual setup

### 1. Single-PC setup (no Tailscale needed)

Inspect `install.ps1`, then double-click `setup.cmd` or run:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1
```

What `install.ps1` modifies:
1. Detects Python 3.11+ and whichever of Claude Code, Codex, and Antigravity are installed (uninstalled apps are skipped cleanly).
2. Backs up each edited config file first (`<file>.bak-session-dial-<timestamp>`).
3. Registers the `session-dial` MCP server in `~/.claude.json` (via `claude mcp add`), `~/.codex/config.toml` (validated before writing), and `~/.gemini/config/mcp_config.json`, plus installs the local Claude Code inbox add-on.

Then verify with the read-only health check:

```powershell
python dial.py doctor
```

Restart Antigravity (and open a new Claude Code session or Codex thread) to pick up the new MCP tools.

### Try your first single-PC call

Open any two supported apps (for example, a new Claude Code session and an open Codex thread) and ask one of them:

```text
Use session-dial to list my open sessions, then send a short message to [other session name] asking it to reply READY.
```

You will see a labeled turn (`[session-dial message ...] From: ...`) appear live inside the receiving app, and its `READY` reply return straight back to the calling session. Keep normal tool approval prompts on during your first test so you can watch each step.

### 2. Multi-PC setup over Tailscale (optional)

1. Copy `peers.example.json` to `peers.json` on each PC (ignored by `.gitignore` so personal IPs stay private). Keep `peers.json` identical across every PC, and use canonical lowercase aliases (`a-z`, `0-9`, single internal `-`, max 30 chars; avoid reserved names `all`, `local`, `here`, `this`):

```json
{
  "port": 47810,
  "local_port": 47811,
  "machines": {
    "desktop": { "host": "my-desktop", "ip": "100.x.y.z" },
    "laptop": { "host": "my-laptop", "ip": "100.x.y.w" }
  }
}
```

Use each PC's Windows hostname (`$env:COMPUTERNAME`) and its Tailscale IPv4 address (`tailscale ip -4`). You can add 2, 3, or more machines.

2. Rerun the installer on each PC:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1 -WithTailscale
```

This starts the hidden `dial.py serve` supervisor on `127.0.0.1:47811`, verifies it owns the listener before writing the Windows Startup shortcut, and maps tailnet port `47810` to `127.0.0.1:47811` via `tailscale serve`.

3. Verify every configured PC from one command:

```powershell
python dial.py doctor --peers
```

## Security model

- **Loopback-only local binding:** `dial.py serve` listens strictly on `127.0.0.1` with `SO_EXCLUSIVEADDRUSE` on Windows, and refuses to start on macOS or Linux until OS-level socket-owner verification is ported.
- **OS-level Tailscale verification:** Every remote request must arrive through `tailscale serve` AND pass two live checks on every call: (1) the `Tailscale-User-Login` header matches the local PC's own Tailscale account, and (2) the TCP client socket belongs to the Windows `Tailscale` service PID or its child process tree (`GetExtendedTcpTable` + `sc queryex Tailscale` + `CreateToolhelp32Snapshot`, read fresh per request so recycled PIDs and renamed user binaries are rejected with `403`).
- **Tailscale trust boundary:** Any device signed in to your same Tailscale user account (such as a phone or another laptop on your tailnet) can send prompts to your open sessions, which may carry local tool access. Tagged tailnet devices and Tailscale Funnel traffic carry no user login header and are rejected with `403`.
- **Rate caps and size limits:** Serialized hourly rate caps of 30 messages per target session and 120 messages total per PC (this is a rate cap rather than a hard loop detector, so slow back-and-forth exchanges can still run up to the hourly cap), 1 MB HTTP body limit (`413`), 30,000 characters to Codex/Antigravity (Windows command-line ceiling), 100,000 characters to Claude Code, regex-validated message IDs (blocking path traversal), and self-message refusal.
- **Local data exposure:** `read_session` can read conversation messages and Antigravity artifacts from any session reachable by the bridge, and `~/.session-dial/messages/` stores sent message metadata and collected replies on disk under your user profile.
- **Explicit sender framing:** Every delivered message names the sending app, machine, and session ID and states explicitly that it arrived from another AI session rather than typed by the user, reminding the receiver not to treat peer messages as approval for external actions.

## Self-healing and maintenance

Desktop AI apps update frequently and occasionally rename CLI flags or SQLite columns. `session-dial` is built for AI-assisted upkeep:

- **Per-call hot reload:** Each MCP tool call runs `dial.py` from disk in a fresh subprocess, so bug fixes reach already-open sessions without restarting your apps. If the file on disk has a syntax error mid-edit, it falls back cleanly to the in-memory copy.
- **Supervised peer service:** `dial.py serve` restarts crashed workers with backoff and automatically reloads when `VERSION` in `dial.py` changes and settles for 30 seconds.
- **Diagnostics and repair guide:** Run `python dial.py doctor` (or `doctor --peers`) to pinpoint which app seam moved, and hand [HEAL.md](HEAL.md) to your AI to patch it.

## Limitations and OS scope

- **Undocumented app internals:** `session-dial` relies on private local interfaces (`codex` SQLite schema and `codex://threads/wake`, Antigravity's `conversation_summaries.db`, `transcript.jsonl`, and `agentapi`, plus Claude Code plugin hooks). Any vendor update can move these seams; `doctor` and [HEAL.md](HEAL.md) exist to diagnose and repair them quickly.
- **Windows-tested v1.0:** Built and tested on Windows 11. macOS and Linux paths are untested, and `dial.py serve` fails closed off Windows until socket-owner verification is ported. [HEAL.md](HEAL.md) lists the exact four Windows-specific seams if you want your AI to port it, and PRs are welcome.
- **Claude sessions need a fresh start after install:** A Claude Code session opened before the inbox plugin was installed loads the plugin only in sessions started afterwards.
- **Approval prompts:** Codex and Antigravity may prompt you before their first MCP tool call. In Codex, you can optionally add `default_tools_approval_mode = "approve"` under `[mcp_servers.session_dial]` in `~/.codex/config.toml` if you want unattended reads and messaging.
- **Antigravity tool timeout:** Antigravity cancels individual MCP calls after 180 seconds, so `session-dial` caps waits from Antigravity at 140 seconds and returns a `message_id` for `get_reply`.
- **Independent project:** `session-dial` is a personal open-source utility and is unaffiliated with Anthropic, OpenAI, or Google.

## Uninstall

1. `claude mcp remove session-dial --scope user`
2. `claude plugin uninstall session-dial@session-dial-local`
3. Remove `[mcp_servers.session_dial]` from `~/.codex/config.toml`
4. Remove `"session-dial"` from `~/.gemini/config/mcp_config.json`
5. If multi-PC mode was enabled:
   - Delete `session-dial service.lnk` from your Windows Startup folder.
   - Stop the running `dial.py serve` and `dial.py serve-worker` processes (or sign out and back in).
   - Run `tailscale serve --http=<port> off` (default `47810`, or whichever `port` you set in `peers.json`).
6. Optionally delete `~/.session-dial` (runtime inbox, saved replies, and logs).

## Directory listing

`session-dial` is listed on [Glama](https://glama.ai/mcp/servers/nicots-rgb/session-dial) where you can browse the server listing and tools.

## License

MIT. See [LICENSE](LICENSE).
