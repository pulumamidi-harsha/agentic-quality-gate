# agentic-quality-gate

Sonar-style checks on your change: security hotspots, secrets, duplication, complexity, and coverage. No AI in this repo.

One of four hubs. The full picture is the [Agentic AppSec overview](https://github.com/pulumamidi-harsha/agentic-review#readme).

## What this repo does

![What agentic-quality-gate does](docs/flow.png)

| Where you run it | What you see |
|:-----------------|:-------------|
| Terminal: `run-qg` | Live log, then the report. No pull request needed |
| IDE chat: `run quality gate` | Same checks, then an explanation |
| `git push` | Same checks in a pre-push hook |
| Pull request | Same checks, plus line comments. Coverage runs here when `lcov` exists |

The local command and the pull request use the same engines and the same rules.

## How to use it (command line, Cursor chat, Copilot chat)

There are three ways to run the same checks on your change. Do **Step 0 once**, then use any of them.

| Way | Where | Jump to |
|:----|:------|:--------|
| Command line | Any terminal | [A. Command line](#a-command-line) |
| Cursor chat | Cursor Agent chat | [B. Cursor chat](#b-cursor-chat) |
| GitHub Copilot chat | VS Code Copilot Chat in Agent mode | [C. GitHub Copilot chat](#c-github-copilot-chat-vs-code) |

All three run the same engines: Semgrep (security hotspots and secrets), jscpd (duplication on new code), Lizard (complexity), and coverage on new code. They compare your change to `main`. Nothing is uploaded from your repo.

Every run also writes an **HTML report** you open in a browser, like the SonarQube page ([details below](#the-html-report-see-everything-in-your-browser)). It is stored outside your repo, so it never shows up in `git status`.

### Step 0 (once per repo): install

Before you start, check these:

| You need | Check it with | If it is missing |
|:---------|:--------------|:-----------------|
| Git | `git --version` | Install Git |
| Python 3 | `python3 --version` | Install Python 3 |
| Node.js 20 or newer (duplication scan) | `npx --version` | Install Node.js |
| jq | `jq --version` | macOS: `brew install jq` |
| Cursor and/or VS Code with GitHub Copilot | Open the app | Install it |

macOS and Linux are supported. On Windows, use `scripts/install-app.ps1` instead (not yet tested end to end).

Open a terminal in your app repo (a git repo with a branch that has a change) and run:

```bash
cd /path/to/your-app
curl -fsSL https://raw.githubusercontent.com/pulumamidi-harsha/agentic-quality-gate/main/scripts/install-app.sh | bash && export PATH="$HOME/.local/bin:$PATH" && hash -r
```

What each part of that command does:

| Part | What it does |
|:-----|:-------------|
| `cd /path/to/your-app` | Goes to your repo. The installer wires up the repo you are in |
| `curl -fsSL <url>` | Downloads `install-app.sh` from GitHub. `-f` fails on errors, `-s` is quiet, `-S` still shows errors, `-L` follows redirects |
| `\| bash` | Runs the downloaded script |
| `export PATH="$HOME/.local/bin:$PATH"` | Lets this terminal find the `run-qg` command. A script cannot change the PATH of the terminal that started it, so this must run in your terminal |
| `hash -r` | Clears the shell's command cache so `run-qg` is found immediately |

What the installer changes:

| It changes | What for |
|:-----------|:---------|
| `~/.cursor/agentic-quality-gate/` | The gate itself (cloned from GitHub) |
| `~/.cursor/mcp.json` | Registers the gate with Cursor |
| `~/.local/bin/run-qg` and your shell `rc` files | Lets you type `run-qg` anywhere |
| `.vscode/mcp.json` in your repo | Registers the gate with VS Code and Copilot |
| `.vscode/tasks.json` in your repo | A `run-qg` task in VS Code |
| `.cursor/skills/quality-gate/` in your repo | Tells the Cursor agent what `run-qg` means |
| `.git/hooks/pre-push` in your repo | Runs the gate before each push (see the push test below) |
| `.github/workflows/quality-gate.yml` in your repo | A pull request check. It only runs on GitHub if you commit and push this file |

The new files in your repo are untracked. To just try the gate, do not commit them. Commit `.github/workflows/quality-gate.yml` only if you want the pull request check for the whole team.

Check the install:

```bash
run-qg --help
```

You should see the usage text with `--coverage`, `--no-coverage` and `--block-on-fail`. If you see `command not found`, run `export PATH="$HOME/.local/bin:$PATH" && hash -r` and try again.

---

### A. Command line

Use this in any terminal, with no IDE needed.

1. Go to your repo, on the branch that has your change:

   ```bash
   cd /path/to/your-app
   git status
   ```

2. Run the gate:

   ```bash
   run-qg
   ```

   What `run-qg` does, in order:

   1. Finds the files you changed compared to `main` (committed, staged and unstaged).
   2. **Semgrep** checks them for security hotspots and secrets.
   3. **jscpd** measures duplication on your new lines.
   4. **Lizard** measures function complexity.
   5. **Coverage** checks that your new lines are covered by tests. If there is no fresh coverage report, it runs your tests first.
   6. Prints a verdict: `✅ pass`, `⚠️ warn` or `❌ fail`, with the findings and their file and line.

   7. Writes the HTML report and **opens it in your default browser** (Chrome, Edge, Safari, whichever you set as default). It also prints the link as the last line. A file link clicked inside Cursor opens in the editor, so use `run-qg --open-last` to reopen the report in the browser.

   The first run can take a few minutes, because it installs Semgrep and its rule packs. Later runs reuse the cache in `~/.cache/agentic-quality-gate` and are faster. Results are also written to `/tmp/agentic-review/` (for example `quality-gate.md`).

3. Read the verdict:

   | Verdict | Meaning |
   |:--------|:--------|
   | `✅ pass` | Nothing to fix |
   | `⚠️ warn` | Worth fixing (for example coverage below 80% or duplication). Does not block anything |
   | `❌ fail` | Fix before pushing: a hardcoded secret, an error-severity finding, or a scanner that crashed |

4. Useful variations:

   | Command | What it does |
   |:--------|:-------------|
   | `run-qg --staged` | Checks only the files you staged (good before a commit) |
   | `run-qg --base master` | Compares to `master` instead of `main` |
   | `run-qg --coverage` | Always runs your tests with coverage first |
   | `run-qg --coverage=report` | Reads an existing coverage report and does not run tests |
   | `run-qg --no-coverage` | Skips coverage (use when your tests need a database or services) |
   | `run-qg --open-last` | Opens the report from the last run in your default browser, without scanning again |
   | `run-qg --no-open` | Does not open the browser (the link is still printed) |
   | `run-qg --open` | Always opens the browser, even where it normally stays closed (for example with `--strict`) |
   | `run-qg --no-report` | Does not write the HTML report |
   | `run-qg --strict` | Exits with code 1 on any warning or failure (for scripts) |
   | `run-qg --block-on-fail` | Exits with code 1 only on a real failure (this is what the push hook uses) |

   In VS Code you can also use Terminal → Run Task → `run-qg`.

5. Read the coverage line. Coverage on new code only counts the lines you changed:

   | You see | Meaning | What to do |
   |:--------|:--------|:-----------|
   | `Coverage on new code: 85.0% (17/20 lines)` | Your new lines are covered | Nothing |
   | `cannot run tests with coverage: dependencies not installed` | Your test tools are missing | Run your install (`pnpm install`, `pip install -e .`) and run `run-qg` again |
   | `cannot run tests with coverage: no known test runner` | The gate found no test command it recognises | Add a `test:cov` script, or add `coverage_command: "<your command>"` to `.agentic-quality-gate.yml` |
   | `Coverage on New Code 40.0%` under warnings | Under 80% | Add tests for the uncovered lines listed in the output |

6. Optional, test the push hook:

   ```bash
   git push
   ```

   The hook runs the gate first. A `pass` or `warn` goes through. Only a `fail` blocks the push. To push anyway: `git push --no-verify`.

   To test the block on purpose, add `export const k = "AKIAABCDEFGHIJKLMNOP";` to a TypeScript file, `git add` it, then `git push`. The push should be blocked and the output should show `❌ 2 secret(s) in changed code`. Remove the line afterwards.

---

### B. Cursor chat

Use this to run the gate from the Cursor Agent chat. The agent runs it, shows the live log, and explains the result.

1. Complete **Step 0** in your repo. It registers the gate in `~/.cursor/mcp.json`.
2. **Quit Cursor completely** (`Cmd+Q`) and open it again. Cursor loads MCP servers at startup.
3. Open your repo as the workspace: File → Open Folder → pick your app repo.
4. Check the server: Cursor Settings → MCP. `agentic-quality-gate` should be listed and enabled.
5. Open the chat in **Agent** mode and type:

   ```text
   run-qg
   ```

What happens when you type it:

| Step | What happens |
|:-----|:-------------|
| 1 | The agent calls the `run_quality_gate` tool from the `agentic-quality-gate` server for your repo |
| 2 | The tool starts the scan and returns progress with a live log |
| 3 | The agent shows you the live log and calls the tool again, until the reply starts with `# Quality gate` |
| 4 | The agent gives you the final report and explains each finding: what it is, why it matters, and how to fix it |
| 5 | The report opens in your default browser by itself, and the agent tells you it did |

You do not need any coverage option. Coverage is included by default, and it runs your tests when the report is missing or old.

Other things you can type:

| You type | What it does |
|:---------|:-------------|
| `run-qg` or `run quality gate` | Checks everything you changed compared to `main` |
| `run-qg on staged files only` | Checks only staged files |
| `run-qg against master` | Compares to `master` |
| `run-qg without coverage` | Skips coverage |

If it does not work:

| Problem | Fix |
|:--------|:----|
| The agent says the tool is missing | Quit Cursor with `Cmd+Q` and reopen it. Then check Settings → MCP |
| `Not connected` or the server shows an error | In Settings → MCP, switch `agentic-quality-gate` off and on |
| It still says "Coverage is CI-only" | Your Cursor is using an old copy. Re-run Step 0, then quit and reopen Cursor |

---

### C. GitHub Copilot chat (VS Code)

Use this to run the gate from Copilot Chat in VS Code. Copilot talks to the same gate through MCP.

Requirements: VS Code 1.99 or newer, the GitHub Copilot Chat extension, and MCP enabled for Copilot in your GitHub organisation (an admin policy can switch MCP off).

1. Complete **Step 0** in your repo. It creates `.vscode/mcp.json` in the repo.
2. Open your repo as the workspace in VS Code: File → Open Folder.
3. Start the server. Either:
   - open `.vscode/mcp.json` and click **Start** above `agentic-quality-gate`, or
   - open the Command Palette (`Cmd+Shift+P`), run **MCP: List Servers**, pick `agentic-quality-gate`, and choose **Start Server**.

   If VS Code asks whether you trust the server, choose **Trust**. The server shows as **Running** when it is up.
4. Open Copilot Chat and switch the mode dropdown to **Agent**.
5. Click the **Tools** icon in the chat box and make sure `run_quality_gate` under `agentic-quality-gate` is ticked.
6. Type this prompt:

   ```text
   Run the quality gate on this repo with the run_quality_gate tool from agentic-quality-gate. Call it again until the result starts with "# Quality gate", show me the live log each time, then explain each finding and how to fix it.
   ```

What happens: Copilot calls the `run_quality_gate` tool, shows the progress and live log, calls it again until the final report (`# Quality gate`), then explains the findings. The HTML report opens in your default browser by itself. It is the same result as `run-qg` in the terminal, including coverage.

Notes for Copilot:

- Copilot does not read the `.cursor/skills` file, so a bare `run-qg` may not trigger the tool. Use the prompt above. After the first run you can say "run it again".
- To scan only staged files or compare to another branch, add that to the prompt (for example "compare to master").
- If the server does not start, open View → Output and pick `MCP: agentic-quality-gate` to see the error.
- Status: the command line and Cursor paths are verified. The Copilot steps follow the VS Code MCP documentation and have not been verified end to end yet. Please report what you see.

---

### The HTML report: see everything in your browser

The terminal and the chat show a summary. The HTML report shows everything on one page, like the SonarQube project page.

**Where it is.** One file per repo, outside your repo:

```text
~/.cache/agentic-quality-gate/reports/<repo>-<id>/latest.html
```

It is never inside your repo, so it cannot be committed and does not appear in `git status`. Each run overwrites `latest.html` with the new results (the last 10 runs are kept in `history/` next to it). Keep the tab open, run again, and refresh.

**How to open it:**

| From | How |
|:-----|:----|
| Command line | It opens in your default browser when `run-qg` finishes. To open the last report again without scanning, run `run-qg --open-last` |
| Cursor chat | It opens in your default browser when the gate finishes. The agent also shows the file link, but a link clicked in the chat opens in the editor, so use `run-qg --open-last` in a terminal to reopen it in the browser |
| Copilot chat | Same as Cursor chat |

The browser is your operating system's default web browser. It does not open in CI, over SSH, with `--json`, with `--strict`, or in the pre-push hook. There you only get the link.

**What is on the page:**

| Section | What it shows |
|:--------|:--------------|
| Verdict | Pass, warnings or fail, with the reasons, and how many new lines were checked |
| Gate conditions | Security hotspots, secrets, errors, coverage on new code, duplication, complexity and scanner health, each against its limit |
| Issues | Every finding with what it is, why it matters, how to fix it, and the code around it. Filter by severity, category or text, and copy findings as a fix prompt to paste into Cursor or Copilot |
| Changed files | New lines, issues and coverage per file. Select a file to see only its issues |
| Coverage | The lines your tests do not run, which report was used, and whether tests ran |
| Complexity and duplication | The most complex changed functions and the duplicated blocks |
| Scanners | Which scanners ran, failed or were skipped |
| History | The last runs on this machine, so you can see if you are improving |

**Privacy and safety:**

- The report is one file with no network calls. Nothing is uploaded and nothing loads from the internet.
- For secrets, the report shows the finding and location but hides the code line, so a secret is not copied into a second file.
- The report contains your code snippets and file paths. Treat it like source code: do not attach it to tickets or chats outside the team.
- To stop the browser from opening, use `run-qg --no-open` or set `AGENTIC_OPEN_REPORT=0`. To skip writing the report, use `run-qg --no-report` or set `AGENTIC_REPORT=off`. To delete all reports, remove `~/.cache/agentic-quality-gate/reports`. To store them somewhere else, set `AGENTIC_REPORT_DIR`.

---

### What to send back after testing

- Repo name and language (TypeScript, Python, Java, …)
- Which way you used: command line, Cursor chat, or Copilot chat
- A screenshot of the HTML report if it looked wrong or was hard to read (remove code you cannot share)
- The final line (`pass`, `warn` or `fail`)
- The coverage line, or the message if it could not run
- Anything that surprised you, and the last 20 lines of the output if it failed

### Known limitations

- **Base branch:** the gate compares to `main`. For another base, use `run-qg --base master`. The pre-push hook reads `AGENTIC_GATE_BASE` for this.
- **Coverage needs a test run:** if your tests need a database or services, the coverage step can fail. Use `run-qg --no-coverage` for those repos.
- **Coverage formats:** lcov, Istanbul, Cobertura, JaCoCo and Go cover. Other tools need a `coverage_command` that writes one of these.
- **Secrets:** local hardcoded-secret rules cover TypeScript and JavaScript. Secret scanning in Python and other languages depends on the Semgrep registry and is not reliable locally yet.
- **Unmeasured files:** a changed file missing from the coverage report is only flagged when overall coverage is also under the threshold.

## Run it locally

From your app repo. One line installs the `run-qg` command.

macOS or Linux, hub cloned next to the app:

```bash
cd /path/to/my-app && bash ../agentic-quality-gate/scripts/install-app.sh && export PATH="$HOME/.local/bin:$PATH" && hash -r
```

Or from GitHub:

```bash
cd /path/to/my-app && curl -fsSL https://raw.githubusercontent.com/pulumamidi-harsha/agentic-quality-gate/main/scripts/install-app.sh | bash && export PATH="$HOME/.local/bin:$PATH" && hash -r
```

Windows (PowerShell, with Git for Windows and Python 3):

```powershell
cd C:\path\to\my-app; irm https://raw.githubusercontent.com/pulumamidi-harsha/agentic-quality-gate/main/scripts/install-app.ps1 | iex
```

Then:

```bash
run-qg
```

The first run installs Semgrep and is slow. Later runs reuse `~/.cache/agentic-quality-gate`.

In VS Code: Terminal → Run Task… → `run-qg`.

Skip the pre-push hook once with `git push --no-verify`. Skip the pull-request job with the label `skip-quality-gate` or `no-review`.

Rules live in `config/quality-gate.yml`, `config/profiles/`, and `config/packages/`. Pin the workflow to a full commit SHA before production use.

### Profiles and language packages

Copy [`examples/agentic-quality-gate.yml`](examples/agentic-quality-gate.yml) to your app root as `.agentic-quality-gate.yml`:

| Field | Values |
|:------|:-------|
| `profile` | `advisory` (default), `strict-security` (soft_fail on secrets/errors), `legacy-tolerant` (looser smells) |
| `package` | `default`, `java`, `csharp`, `kotlin`, `python`, `go` |
| `mode` | optional override: `advisory` \| `soft_fail` \| `hard_fail` |

Env without editing YAML: `AGENTIC_GATE_PROFILE`, `AGENTIC_GATE_PACKAGE`, `AGENTIC_GATE_MODE`.

### Coverage on new code (no CI needed)

Same model as Sonar: the gate does not measure coverage itself. It **imports a coverage report** from your test run and checks only the lines you changed (`git diff -U0`).

`coverage on new code = covered new lines / coverable new lines` (comments and blank lines are not coverable). Default threshold is 80%. It warns in `advisory` mode and never blocks unless you change the mode.

Reports read: lcov (`lcov.info`), Istanbul (`coverage-final.json`), Cobertura (`coverage.xml`), JaCoCo (`jacoco.xml`), Go (`coverage.out`).

`run-qg` does this by itself. When a coverage report is missing or older than your changes, it runs your unit tests with coverage, then checks the lines you changed. A fresh report is reused, so a second run is fast.

| You run | What happens |
|:--------|:-------------|
| `run-qg` | Coverage included. Runs tests only when the report is missing or stale. |
| `run-qg --coverage` | Always runs your tests with coverage first. |
| `run-qg --coverage=report` | Only reads a report that already exists. Does not run tests. |
| `run-qg --no-coverage` | Skips the coverage engine. |

In Cursor, `run-qg` is enough. The agent does not pass an extra coverage flag.

Test commands are detected from your repo: a `test:cov` / `test:coverage` script, else Jest or Vitest, `pytest --cov`, `go test -coverprofile`, Maven or Gradle with JaCoCo, `dotnet test` with coverlet. Set your own with `coverage_command:` in `.agentic-quality-gate.yml`. Dependencies must already be installed. The run is time-limited (`coverage_timeout`, default 900 seconds).

Changed code files that appear in no report are flagged (untested or excluded from collection). Test files, `*.config.*`, `*.d.ts`, and migrations are ignored by default; add more with `coverage_exclude: ["src/generated/**"]`.

CI is unchanged: the AI-review job publishes the `agentic-coverage` artifact and the gate reads it with the same engine.

Local hotspot rules cover TypeScript, Python, Java, Kotlin, C#, Go, Terraform, and more under `config/packages/default/rules/`. Each run appends a metrics snapshot to `~/.cache/agentic-quality-gate/metrics/history.jsonl` (`python3 scripts/metrics/summarize-metrics.py` for a short trend).
