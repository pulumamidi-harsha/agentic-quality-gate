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
