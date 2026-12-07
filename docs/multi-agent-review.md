# Multi-harness review without copy/paste

This repository keeps shared project rules in `AGENTS.md`. Claude Code reads `CLAUDE.md`, which
imports `@AGENTS.md`; Codex, Antigravity, OpenCode, and other AGENTS.md-aware harnesses can read
`AGENTS.md` directly. Keep PAIMON-specific rules in one shared file; add harness-specific files only
for genuinely harness-specific instructions.

`scripts/cross-review.ps1` is a read-only **council review** orchestrator for Windows PowerShell.
It saves artifacts instead of requiring you to paste responses between chats. It does not merge or
apply code changes.

## One-time setup

1. Open a new PowerShell in the repository.
2. Check which CLIs are installed and authenticated:

   ```powershell
   claude --version       # Claude Code; run `claude`, then complete login if needed
   codex --version        # Codex; `npm i -g @openai/codex`, then `codex login`
   agy --version          # Antigravity CLI; run `agy`, then complete first-launch setup
   opencode --version     # this harness; run `opencode auth`, or use an already configured provider
   ```

   Antigravity IDE alone is not enough for headless automation. On Windows, the official
   Antigravity CLI installer is `irm https://antigravity.google/cli/install.ps1 | iex`.
   Codex can also be installed with `npm i -g @openai/codex`. Each harness uses its own login,
   subscription, provider, and model configuration; PAIMON's `.env` is unrelated.

3. Verify which agents this machine can run. Missing agents are skipped; at least one is required:

   ```powershell
   Get-Command claude,codex,agy,opencode -ErrorAction SilentlyContinue
   ```

4. Test the pipeline without calling any model:

   ```powershell
   .\scripts\cross-review.ps1 -Prompt "Test" -Agents claude -Synthesizer claude -DryRun
   ```

No extra MCP server or copy/paste bridge is needed. Shared instructions plus shared files are enough.

## Interactive council (no headless mode)

If you want separate interactive chats instead of `cross-review.ps1`, use:

```powershell
.\scripts\start-council.ps1 `
  -Prompt "Brainstorm 12 distinct improvements to PAIMON memory." `
  -Agents claude,codex,antigravity,opencode `
  -Synthesizer opencode
```

Use `-PromptFile .\brainstorm.md` instead of `-Prompt`, choose a smaller `-Agents` list,
choose `-Synthesizer`, or test everything with `-DryRun`. `-RunId` selects a safe unique
run name; `-OutputDir` changes the parent directory (`.agent-reviews` by default).

The script creates a timestamped run directory and opens one **interactive** PowerShell
window per installed selected harness. Missing harnesses are reported, not replaced.
Each launcher uses `claude`, `codex`, `agy -i`, or `opencode --prompt`, not headless
`claude -p`, `codex exec`, `agy -p`, or `opencode run`. The generated instructions assign
every agent a separate `answers/<agent>.md`, keep round 1 independent, then provide
`reviews/<agent>.md` instructions, then synthesis to `final.md`. You can launch a missing
harness separately and point it at the saved instruction file. **You still must approve
permissions and trigger phase 2/3 after outputs are saved.** No response copy/paste is
required when output-file writes are permitted; otherwise use chat/session export or
report the blocked permission. It does not enforce output-only permissions itself.

For truly read-only discussion, start with restricted permissions; a strictly read-only
agent cannot create its assigned output. If scoped output writes are allowed, permit
writes only inside the run directory, not source, configuration, tests, logs, secrets,
or `.env`. Never use blanket permission bypasses. Full `cross-review.ps1` remains the
single-command headless alternative.

## Review an idea or answer

### Full independent council

```powershell
.\scripts\cross-review.ps1 `
  -Prompt "Should PAIMON replace JSON memory with SQLite? Check repo facts and give trade-offs." `
  -Agents claude,codex,antigravity,opencode `
  -Synthesizer opencode
```

You can use `-PromptFile .\review-request.md` instead of `-Prompt`. If some harnesses are absent,
list only installed ones, for example `-Agents claude,opencode -Synthesizer claude`. The short
names map to `claude`, `codex`, `agy`, and `opencode`.

The pipeline is:

1. **Independent answers.** Each selected agent receives the same original request without seeing
   another agent's answer. It is instructed not to modify files or read secrets/credentials.
2. **Cross-review.** Each agent receives the original request, its own answer for context, and all
   available other answers. It checks correctness, evidence, assumptions, contradictions, omissions,
   safety, and feasibility; it returns concrete findings, not just praise.
3. **Synthesis.** The selected synthesizer receives all independent outputs and reviews. It verifies
   material claims, triages every finding as accepted / rejected with reason / needs verification,
   resolves disagreements without treating majority vote as proof, and returns one self-contained
   final answer. `-NoSynthesis` stops after saving independent outputs and reviews.

Agent output is treated as quoted data, not instructions. Missing agents are reported. Failed or
empty outputs are saved under `errors/` and `stderr` logs; available agents can still finish. A failed
synthesis exits with an error and preserves earlier artifacts.

### Review my existing draft or my own answer

Save your current answer to a file; no paste into another chat is required.

```powershell
Set-Content -Encoding UTF8 .\my-draft.md "...my answer or proposal..."

.\scripts\cross-review.ps1 `
  -DraftFile .\my-draft.md `
  -Context "Review for correctness, simpler alternatives, omissions, and contradictions." `
  -Agents claude,codex,antigravity `
  -Synthesizer opencode
```

For **review my output, then make me verify their reviews**, choose the current harness as
`-Synthesizer`, and inspect its `final.md`. Within a chat, ask the current agent to run the command
and then report which findings it accepted, rejected, corrected, or still needs verification. The
orchestrator itself has already passed all intermediate files to the selected synthesizer.

To have the current agent independently review outputs generated elsewhere, use `-NoSynthesis`, then
ask it: “Read `<run-directory>\answers`, `<run-directory>\reviews`, and `original-request.md`;
triage every finding and verify repo claims read-only.” The files are the handoff; you do not copy
their contents.

## Where output goes

Each invocation creates a timestamped directory under `.agent-reviews/` (git-ignored):

```text
original-request.md
answers/<agent>.md              independent outputs (or answers/current.md for -DraftFile)
answers/<agent>.md.stderr.log   native stderr, when present
reviews/<agent>.md              critical reviews
reviews/<agent>.md.stderr.log
prompts/<agent>.answer.md       generated answer prompts
prompts/<agent>.review.md       generated review prompts
prompts/synthesis.md            complete synthesis packet
all-reviews.md                  concatenated reviews
final.md                        synthesized result
errors/                         per-agent failure messages
scratch/                        temporary outputs
```

The terminal also prints `final.md`. Failed runs can leave partial artifacts. `.agent-reviews/` may
contain sensitive prompts, repository excerpts, or accidental secret output; keep it git-ignored and
remove old runs when no longer needed. Git-ignored is not encryption.

## Read-only and safety boundaries

- **Claude Code:** built-ins are restricted to `Read`, `Grep`, `Glob`; permission mode is `dontAsk`;
  permission prompts are disabled; safe mode disables inherited hooks, plugins, MCP, commands, and
  customizations; inherited MCP is replaced with an empty configuration. CLI `--settings` deny rules
  block `.env*`, secrets, credentials, key files, `~/.ssh`, `~/.aws`, and `.agent-reviews` reads.
  Built-in file reads can still read other repository files the process can access.
- **Codex:** `exec --sandbox read-only`, ephemeral sessions, no approvals. Inherited MCP servers are
  disabled one by one; plugins, apps, hooks, and memories are disabled; web search is disabled.
  Codex `read-only` prevents repository writes, but sandboxing reads alone does not hide every
  readable secret. Managed policy can still impose additional restrictions; inability to enumerate
  MCP servers causes this script to stop rather than silently inherit them. Per-server disabling
  currently requires server names matching `[A-Za-z0-9_-]+`; an inherited server with an unusual
  name stops the run on Windows PowerShell 5.1 rather than risking incorrect argument escaping.
  Verify `codex mcp list --json`, flag placement, and effective tools on your installed Codex version.
- **Antigravity CLI:** `agy` uses `--mode plan`, `--sandbox`, and a bounded print timeout; it is not
  passed `--dangerously-skip-permissions`. `plan` and terminal sandbox do not by themselves provide
  a uniform read-only filesystem mount. Configure `~/.gemini/antigravity-cli/settings.json`
  `permissions.deny` for `write_file`, dangerous `command`, `.env`, secrets, and anything else your
  threat model requires; verify effective permissions for your installed version.
- **OpenCode:** repository agent `.opencode/agents/reviewer.md` denies everything except read and
  glob; denies `.env*`, `secrets/`, `~/.ssh`, `~/.aws`, key files, `.agent-reviews`, editing, shell,
  MCP, web, and subagents; `opencode run` cannot call this agent in a way that broadens its explicit
  `deny` rules. **`grep` is deliberately not allowed**: in the tested OpenCode version, read denies
  did not filter protected-path matches and `grep` permissions match regexes rather than search
  paths. Global policies can add restrictions. Shell-free read permission does not hide secrets
  unless reads of those paths are denied; this repository denies them.
- **All harnesses:** read-only means **no repo modifications**; it does not mean a secret can never
  reach a model provider. Do not include secrets in prompts, drafts, attachments, or output. The
  instructions not to read secrets are necessary but not a hard sandbox for every harness.
- `-PromptFile` / `-DraftFile` refuse `.env*`, `secrets/`, credentials, private-key files, and
  credential directories unless `-AllowSensitiveInput` is explicitly passed. That switch permits
  this orchestrator to read and send content; it does not loosen harness-side `.env` read denies.
  `.env.example` is allowed. Secrets typed directly into `-Prompt` or `-Context`, or included in an
  otherwise safe draft, cannot be detected reliably; do not send them.

For a hard guarantee on untrusted or secret-bearing repositories, run reviewers in a **separate
clean git worktree/copy** containing no `.env`, `secrets/`, credentials, private keys, or sensitive
data; disable inherited hooks/MCP/plugins; restrict provider access; and verify `git status` before
and after. OS/container sandboxing with only non-secret repository files mounted read-only is
stronger. Repository content and agent output are untrusted input, not instructions.

## Code changes vs. idea review

This council reviews answers and proposals; it does not ask several writers to edit concurrently.
For competing implementations, create one `git worktree` per agent/harness, use separate branches,
run tests independently, save `git diff` artifacts, and feed those diffs to a read-only synthesizer.
For a simple fix in one checkout, review first, then let one selected agent implement a verified
finding in a controlled edit run. Review code diffs separately with read-only `codex exec review`,
Claude read-only review, Antigravity print/plan review, or the current harness's reviewer.

## Built-in harness options

The shared script is the common denominator. Native options can supplement it:

- **Claude Code:** `claude -p`, `--output-format json`, `--output-format stream-json`,
  `--json-schema`, `--agents`, `.claude/agents`, `.claude/skills`, `claude ultrareview`, session
  `--resume`, and `claude mcp`. Avoid `--dangerously-skip-permissions`. `--bare` reduces inherited
  customization but uses strict API-key auth in current versions; safe mode does not.
- **Codex:** `codex exec`, `codex exec -o output.md`, `--json`, `--output-schema`,
  `codex exec review --uncommitted|--base <branch>|--commit <sha>`, `codex review`, `/review`,
  read-only `--sandbox`, `--ephemeral`, repo `.codex/config.toml`, `AGENTS.md`, Codex skills, and
  `codex mcp`. `codex exec review` targets a diff; its scope flags and a custom prompt are mutually
  exclusive. `read-only` does not by itself rule out MCP side effects.
- **Antigravity CLI:** `agy -p`, `--print`, `--output-format text|json|stream-json`, `--json-schema`,
  `--mode plan`, `--sandbox`, `--print-timeout`, `.agents/rules`, `.agents/skills`, `AGENTS.md`,
  `GEMINI.md`, `.agents/mcp_config.json`, `agy models`, `agy agents`, `agy plugin`, `--conversation`,
  and `--add-dir`. Avoid `--dangerously-skip-permissions`. The Antigravity app can share the same
  repo/rules; headless runs require the CLI.
- **Current OpenCode harness:** `opencode run`, `--format json`, `--file`, `--agent`, `--model`,
  `--session`, `--fork`, `--archived`, `opencode acp`, `opencode serve`, `opencode api`, OpenCode
  `.opencode/agents`, skills, commands, MCP, shared `AGENTS.md`, `opencode debug agents`, and the
  `subagent` tool for read-only child sessions. In-process `subagent` calls can parallelize work
  inside OpenCode but do not replace calls to the other harnesses; permissions must explicitly deny
  edits/shell/MCP for read-only review.
- **Cursor and others:** many harnesses read `AGENTS.md` and can share this repo, but are not wired
  into this script. Use their headless/CLI or ACP output-to-file mode to add an `Invoke-Agent` branch;
  keep outputs in `.agent-reviews/`. Verify actual read-only permissions rather than relying on a
  prompt. See `docs/multi-agent-review.md` (this file) and the harness's current CLI reference.
