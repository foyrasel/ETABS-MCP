# ETABS-MCP: use ETABS with Claude and other AI apps

[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![Windows](https://img.shields.io/badge/platform-Windows-0078D6)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB)
![Status: alpha](https://img.shields.io/badge/status-alpha-orange)

**Talk to your ETABS model in plain English.** ETABS-MCP is a free, open source
[MCP server](https://modelcontextprotocol.io) for structural engineers. It connects
Claude, Cursor and other AI apps to the ETABS open on your PC, so you can
ask about results, edit the model, and run analysis and design by chatting.

> "Which story governs drift under EX, and by how much?"
>
> "List the columns with a P-M ratio over 0.95 with their governing combination."
>
> "Add 200 mm beams on grid B at every story, then show me what you added."
>
> "Change the live load on Story 5 to 4.8 kPa and run the analysis again."

**Why use it**

- **Nearly the whole ETABS API**, about 1,270 calls, not a short list of features.
- **Any ETABS table**: drifts, reactions, forces, design results. Filter it, sort it,
  or get the envelope.
- **No scripting.** You don't need to know the ETABS API or write Python or VBA.
- **Careful with your model.** It backs up the model file before the first change, and
  has a read-only mode.
- **Runs on your PC**, on your own ETABS license. No extra account.

**Status: alpha.** Its calls are checked against ETABS's published type library
and a simulated model, but it has **not yet been run against a live ETABS**. Try
it on a copy of a model, and please [open an issue](../../issues) with what you
find. If the idea is useful to you, a star helps other engineers find it.

[Install](#install) · [What it can do](#what-it-can-do) · [Staying in control](#staying-in-control) · [Known limits](#known-limits)

## What it can do

It isn't limited to a list of features. It looks the calls up in the API of the
ETABS you have installed, so an AI can use nearly all of it: about 1,270 calls
in the version it was built against.

| Tool | What it does | Changes the model |
|---|---|---|
| `etabs_status` | Connection, model, units, which load cases have results | |
| `etabs_loads` | Load patterns, cases and combinations | |
| `etabs_selection` | The objects selected in ETABS | |
| `etabs_tables` | Finds a table, or lists its columns and units | |
| `etabs_read_table` | Reads any table: drifts, reactions, forces, design, definitions | |
| `etabs_api_search` | Finds API calls with their arguments | |
| `etabs_api_read` | Makes any call that only reads | |
| `etabs_start` | Connects to ETABS, or starts it | |
| `etabs_api_change` | Makes any other call, up to 500 in order: geometry, sections, loads, combinations, save, export | yes |
| `etabs_edit_table` | Changes, adds or deletes rows of a definition table, after a preview | yes |
| `etabs_run_analysis` | Runs the analysis | yes |
| `etabs_run_design` | Runs concrete, steel, composite, slab or shell design | yes |

Tables can be filtered, sorted, paged, or reduced to an envelope (the largest
and smallest value per story, say, with the row each comes from).

## Install

You need Windows, ETABS (built against version 22's API), and
[uv](https://docs.astral.sh/uv/getting-started/installation/), which fetches
Python for you:

```
winget install astral-sh.uv
```

**Claude Desktop, Cursor and most other apps**: add this to the app's MCP
settings and restart it. In Claude Desktop it is Settings > Developer > Edit
Config (`claude_desktop_config.json`).

```json
{
  "mcpServers": {
    "etabs": {
      "command": "uvx",
      "args": ["--from", "https://github.com/foyrasel/ETABS-MCP/archive/refs/heads/main.zip", "open-etabs-mcp"]
    }
  }
}
```

**Claude Code**

```
claude mcp add --scope user etabs -- uvx --from https://github.com/foyrasel/ETABS-MCP/archive/refs/heads/main.zip open-etabs-mcp
```

Open your model in ETABS and ask: *"Check the ETABS status and list the load
combinations."*

## Staying in control

- **Your app asks before a tool runs.** Read what it is about to change. Don't
  choose "always allow" for the tools that change the model.
- **Backup.** Before the first change to a model, its file is copied to
  `etabs-mcp-backups` beside it. That is the file as last saved: save your own
  edits first. If the copy fails, nothing is changed.
- **Nothing is saved** until the AI calls `File.Save` or runs the analysis.
- **Results are lost when a model is unlocked.** The AI is told to ask you first,
  but it is the AI that has to do it.
- **Read only.** Set `ETABS_MCP_READ_ONLY=1` and the changing tools are not
  offered at all.
- **Privacy.** The server runs on your PC and connects only to ETABS. What the AI
  reads goes to that AI's provider, as part of your conversation.

An AI can misread a table, mix up units or misunderstand an API argument. **The
engineer of record is responsible for the model and every result.** Check them
in ETABS.

| Environment variable | |
|---|---|
| `ETABS_MCP_READ_ONLY` | `1` offers only the tools that read |
| `ETABS_MCP_BACKUP` | `off` stops the backups |
| `ETABS_MCP_PID` | The process id of the ETABS to use, when several are open |
| `ETABS_MCP_ETABS_FOLDER` | The folder of ETABS.exe, if its type library isn't found |

## If it can't attach to ETABS

1. Run ETABS and the AI app the same way: both as administrator, or neither.
2. In the ETABS folder, run `RegisterETABS.exe` once as administrator.
3. Restart both.

## Known limits

- Only what CSI's API offers. It can't start the shear wall design, for example,
  and it reads Section Designer shapes but can't draw them.
- `etabs_api_search` gives names and types. What each argument means is in CSI's
  API documentation, installed with ETABS.
- ETABS does one thing at a time. A long analysis goes on in the background and
  `etabs_status` says when it is done.

## Developing

```
uv sync
uv run pytest
uv run ruff check . && uv run ruff format --check .
```

The tests run on any system against a simulated ETABS. On Windows, set
`ETABS_TLB` to an `ETABSv1.tlb` to check the calls against ETABS's own type
library too, through real COM.

`manifest.json` packs the server as a one-click Claude Desktop extension:
`npx @anthropic-ai/mcpb pack . open-etabs-mcp.mcpb`.

## Contributing

This is an open source project and help is welcome. The most useful thing right
now is a report from a real ETABS: your version, what you asked, and what
happened. Open an [issue](../../issues) or a pull request. Please don't attach
client models or files from CSI.

## License

[MIT](LICENSE). ETABS is a trademark of Computers and Structures, Inc. This
project is independent of CSI, and contains none of its code or documentation.
You need your own ETABS license.
