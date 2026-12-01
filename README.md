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

## Try it in your repo (step by step)

Use this to test the gate on a real application repo in Cursor. It takes about 10 minutes. You only need the terminal and Cursor.

### Before you start

| You need | Check it with | If it is missing |
|:---------|:--------------|:-----------------|
| Git | `git --version` | Install Git |
| Python 3 | `python3 --version` | Install Python 3 |
| Node.js 20 or newer (for the duplication scan) | `npx --version` | Install Node.js |
| jq | `jq --version` | macOS: `brew install jq` |
| Cursor | Open Cursor | Install Cursor |

macOS and Linux are supported. On Windows, use `scripts/install-app.ps1` instead (not yet tested end to end).

Your repo must be a git repository, and your work must be a branch with a change or uncommitted changes. The gate checks the diff against `main`.

### Step 1: Open a terminal in your app repo

```bash
cd /path/to/your-app
git status
```

Pick a repo with a real change in it. Dependencies (`node_modules`, `.venv`) should already be installed, because the coverage step runs your unit tests.

### Step 2: Install the gate (one command)

```bash
curl -fsSL https://raw.githubusercontent.com/pulumamidi-harsha/agentic-quality-gate/main/scripts/install-app.sh | bash && export PATH="$HOME/.local/bin:$PATH" && hash -r
```

This downloads the gate from GitHub and sets it up on your machine. It does not upload anything from your repo.

| It changes | What for |
|:-----------|:---------|
| `~/.cursor/agentic-quality-gate/` | The gate itself (cloned from GitHub) |
| `~/.cursor/mcp.json` | Registers the gate with Cursor |
| `~/.local/bin/run-qg` and your shell `rc` files | Lets you type `run-qg` |
| `.git/hooks/pre-push` in your repo | Runs the gate before each push |
| `.vscode/`, `.cursor/skills/quality-gate/` in your repo | Optional VS Code task and Cursor skill |

The repo files are untracked. Do not commit them unless you want the whole team to get them.

### Step 3: Check the install

```bash
run-qg --help
```

You should see the usage text with `--coverage`, `--no-coverage` and `--block-on-fail`. If you see `command not found`, run `export PATH="$HOME/.local/bin:$PATH" && hash -r` and try again. Open a new terminal once to make it permanent.

### Step 4: Run the gate

```bash
run-qg
```

The first run is slow (about 3 to 5 minutes), because it installs Semgrep. Later runs take about 30 seconds.

You should see these stages in order:

1. `Local Quality Gate (pre-PR)`. It lists your base branch and how many files changed.
2. `→ semgrep`, `→ jscpd`, `→ lizard`. Scanner results.
3. `→ coverage`. Coverage on new code. If your repo has no test coverage tool yet, this stage says why and continues.
4. A final line: `✅ pass`, `⚠️ warn` or `❌ fail`, then the findings.

Artifacts are written to `/tmp/agentic-review/` (for example `quality-gate.md`, `findings.json`).

### Step 5: Read the coverage result

Coverage on new code only looks at the lines you changed. It runs your tests when no report exists, or when the report is older than your changes. A fresh report is reused.

| You see | Meaning | What to do |
|:--------|:--------|:-----------|
| `Coverage on new code: 85.0% (17/20 lines)` | Your new lines are covered | Nothing |
| `cannot run tests with coverage: dependencies not installed` | Your test tools are missing | Run your install (`pnpm install`, `pip install -e .`) and run `run-qg` again |
| `cannot run tests with coverage: no known test runner` | The gate found no test command it recognises | Add a `test:cov` script, or add `coverage_command: "<your command>"` to `.agentic-quality-gate.yml` |
| `Coverage on new code 40.0%` under Warnings | Under 80% (default) | Add tests for the uncovered lines listed in the output. It is a warning, not a block |
| `not measured — run-qg could not produce a report` | The gate could not get a coverage report | Fix the message above, then run `run-qg` again |

To run your tests every time, use `run-qg --coverage`. To skip coverage, use `run-qg --no-coverage`.

### Step 6: Make a test push (safe)

```bash
git push
```

The pre-push hook runs the gate first. Under the default policy only real failures block the push:

| Result | Push |
|:-------|:-----|
| `pass` or `warn` (for example, coverage below 80%) | Goes through |
| `fail` (a hardcoded secret, an error-severity finding, or a scanner that crashed) | Blocked. Fix it and push again |

To push anyway: `git push --no-verify`.

Test it on purpose: add a TypeScript line `export const k = "AKIAABCDEFGHIJKLMNOP";` to a file, `git add` it, then `git push`. The push should be blocked with `❌ 2 secret(s) in changed code`. Remove the line afterwards.

### Step 7: Use it from the Cursor chat

1. Restart Cursor once after Step 2 (`Cmd+Q`, then reopen). Cursor loads the MCP server at startup.
2. Open Settings → MCP and check that `agentic-quality-gate` is listed and enabled.
3. In a chat in your repo, type `run-qg` or `run quality gate`.

The agent calls the gate, shows the live log, and explains the result. It does not need any coverage option. The default includes coverage.

### Step 8: Tell us what happened

Send this to the gate owner:

- Repo name and language (TypeScript, Python, Java, …)
- The final line of `run-qg` (`pass`, `warn` or `fail`)
- The coverage line, or the message if it could not run
- Anything that surprised you, and the last 20 lines of the output if it failed

### Known limitations (for testers)

- **Base branch:** the gate compares to `main`. For another base, run `run-qg --base master`. The pre-push hook uses `AGENTIC_GATE_BASE` for this.
- **Coverage needs a test run:** if tests need a database or services, the coverage step can fail. Use `run-qg --no-coverage` for those repos.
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
