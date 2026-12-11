# `new-repo` — Automated Repository Provisioning CLI

`new-repo` is a portable, zero-dependency Python 3 command-line utility designed to automate repository provisioning on GitHub with optional homelab Gitea mirroring:
- **Primary Forge (Default)**: **GitHub** for cloud availability, issue/project planning, and CI/CD automation.
- **Optional Backup Forge (`-m` / `--mirror`, `--gitea-mirror`)**: Self-hosted **Gitea** for homelab redundancy via automated server-side **pull mirroring** when explicitly requested.

It automates the multi-step setup required to create a repository on GitHub, prepare a local working tree, and optionally attach a Gitea pull mirror in a single command.

---

## 🎯 Key Design Principles

1. **Zero External Dependencies**: Built strictly with Python 3 standard library modules (`urllib.request`, `argparse`, `json`, `subprocess`, `dataclasses`, `typing`). Requires no virtual environment, compilation step, or third-party package installation.
2. **Universal Portability (12-Factor)**: Standard environment variables (`GITHUB_TOKEN`, plus optional `GITEA_TOKEN` when mirroring) and optional `.env` files serve as the primary configuration contract. The utility runs out-of-the-box on any POSIX system, container, or CI/CD runner.
3. **In-Memory Credential Safety**: Tokens are injected exclusively via native HTTPS authorization headers. Secrets are never passed as command-line arguments to subprocesses, preventing exposure in system process tables (`ps`, `/proc/$PID/cmdline`) or persistent disk logs.
4. **Resilient Failure Recovery**: Adheres to a *retain-and-report* policy. If homelab Gitea pull-mirror registration encounters an error after the primary GitHub repository is created, the GitHub repository is preserved and diagnostic URLs are printed for manual review or `--gitea-mirror` retry.
5. **Strict Static Typing**: Enforces full static type hints validated via **Pyright** and formatted/linted via **Ruff**.

Architecture Decision Records (ADRs) are maintained in [`docs/adr/`](docs/adr/):
- [**ADR 001**: Adopt Zero-Dependency Python Over Compiled Rust](docs/adr/0001-adopt-zero-dependency-python.md)
- [**ADR 002**: Environment Variables as Primary Configuration Interface with Pluggable Secret Resolvers](docs/adr/0002-environment-variables-as-primary-interface-with-sops-fallback.md)
- [**ADR 003**: Dual-Forge Topology with Automated Push Mirroring and Retain-and-Report Error Policy](docs/adr/0003-dual-forge-topology-with-automated-push-mirroring.md)
- [**ADR 004**: Existing Repository Linking and Auto-Detection](docs/adr/0004-existing-repository-linking-and-auto-detection.md)
- [**ADR 005**: GitHub-to-Gitea Migration with Automated Push Mirroring](docs/adr/0005-github-to-gitea-migration-with-automated-push-mirroring.md)
- [**ADR 006**: Gitea Organization Binding and Auto-Provisioning](docs/adr/0006-gitea-organization-binding.md)

---

## 💻 CLI Specification

```text
Usage: new-repo [NAME] [OPTIONS]

Arguments:
  name                  Optional repository name ('[org/]repo', defaults to current directory if omitted or '.')

Options:
  -o, --org ORG         Target GitHub organization to own the repository (defaults to personal GITHUB_USER)
  --gitea-org ORG       Optional Gitea organization for the homelab pull mirror (auto-created if missing; defaults to GITEA_USER)
  --gitea-mirror [URL]  Attach a Gitea pull mirror to an existing GitHub repository (URL or auto-detect from local origin)
  -p, --private         Make repository private (default: public)
  -d, --description     Optional repository description string
  -l, --license         GitHub license template identifier (default: unlicense, pass "" to disable)
  -t, --template        Optional GitHub template repository ('[owner/]template-name')
  -m, --mirror          Also create an automated homelab pull mirror on Gitea (default: GitHub only)
  --no-clone            Skip cloning the repository locally after creation
  --empty               Create an empty GitHub repository with auto_init=False (no initial commit)
  --as PERSONA          Persona / login identity to provision as (e.g. anneux)
  -h, --help            Show help message and exit
```

### Examples

```bash
# 1. Standard greenfield creation (Public GitHub + unlicense + auto-clone; GitHub-only by default)
new-repo service-api

# 2. Provision with an automated homelab Gitea pull mirror
new-repo service-api --mirror

# 3. Provision as a specific agent persona (binds persona credentials and SSH keys)
new-repo frontend-app --as anneux

# 4. Provision under a GitHub organization (via shorthand or -o/--org flag)
new-repo my-org/core
new-repo core -o my-org

# 5. Attach remotes & push an existing local repository (into personal account or organization)
cd ~/Projects/my-existing-app
new-repo -o my-org

# 6. Provision from an existing GitHub template
new-repo web-client --template template-react-app

# 7. Private repository with MIT license
new-repo utility-lib --private --license mit

# 8. Attach a Gitea pull mirror to an existing GitHub repository (explicit URL or local origin)
new-repo --gitea-mirror https://github.com/my-org/existing-service
cd ~/Projects/existing-service && new-repo --gitea-mirror
```

---

## 🔐 Credentials & Configuration

### 1. Environment Variables (Universal / CI/CD)
The script resolves credentials from standard environment variables:

```bash
# Required
export GITHUB_TOKEN="your_github_personal_access_token"

# Optional (required only when using -m/--mirror or --gitea-mirror)
export GITEA_TOKEN="your_gitea_personal_access_token"

# Optional overrides (defaults shown)
export GITEA_URL="https://gitea.example.com"
export GITEA_USER="git_username"
export GITHUB_USER="github_username"
```

### 2. Local `.env` File
Alternatively, create a `.env` file in the working directory or project root:

```env
GITEA_TOKEN=your_gitea_token
GITHUB_TOKEN=your_github_token
GITEA_URL=https://gitea.example.com
GITEA_USER=git_username
GITHUB_USER=github_username
```

### 3. Optional Workstation SOPS Integration
When environment variables are unset, the built-in `SecretProvider` optionally checks for SOPS-encrypted configuration files (e.g. `~/Config/secrets.yaml`), extracting values directly into process memory without persisting plaintext tokens to disk:

```yaml
system:
  gh_repo_token: <github_token>
gitea:
  api_token: <gitea_token>
```

---

## 🏛️ Provisioning Architecture & Workflow

```mermaid
sequenceDiagram
    autonumber
    actor User as Developer / CI Runner
    participant CLI as new-repo (Python 3)
    participant SP as SecretProvider (Env / .env / SOPS)
    participant GitHub as GitHub API (Primary)
    participant Git as Local Git
    participant Gitea as Gitea API (Pull Mirror)

    User->>CLI: new-repo <repo-name> [flags]
    CLI->>SP: Resolve API credentials
    SP-->>CLI: Credentials (GitHub token; Gitea token if mirroring)

    alt Existing Local Git Repo
        CLI->>GitHub: POST /user/repos or /orgs/{org}/repos (auto_init=False)
        GitHub-->>CLI: Empty primary repository created
        CLI->>Git: git remote add/set-url origin git@github.com:<owner>/<repo>.git && git push -u origin <branch>
    else Template Repo Specified (-t <template>)
        CLI->>GitHub: POST /repos/{owner}/{template}/generate
        GitHub-->>CLI: Primary repository generated
    else Standard Greenfield Repository
        CLI->>GitHub: POST /user/repos or /orgs/{org}/repos (auto_init=True, license_template)
        GitHub-->>CLI: Primary repository created
    end

    opt Local Clone Enabled (Greenfield Default)
        CLI->>Git: git clone git@github.com:<owner>/<repo>.git
        Git-->>CLI: Working tree cloned to ./<repo-name>
    end

    opt Homelab Pull Mirror Enabled (-m / --mirror)
        CLI->>Gitea: POST /api/v1/repos/migrate (mirror=True, service=github, auth_token=gh_token)
        Gitea->>GitHub: Server-to-server pull mirror sync
        Gitea-->>CLI: Pull mirror registered
    end
```

### Attach Pull Mirror Workflow (`--gitea-mirror`)

```mermaid
sequenceDiagram
    autonumber
    actor User as Developer
    participant CLI as new-repo (--gitea-mirror)
    participant Gitea as Gitea API (Pull Mirror)
    participant GitHub as GitHub (Primary)

    User->>CLI: new-repo --gitea-mirror [github-target]
    CLI->>Gitea: GET /api/v1/repos/{owner}/{repo} (Conflict Check)
    alt Repo Exists on Gitea
        Gitea-->>CLI: 200 OK (Abort to avoid overwriting)
    else Repo Does Not Exist
        CLI->>Gitea: POST /api/v1/repos/migrate (mirror=True, auth_token=gh_token)
        Gitea->>GitHub: Server-to-server pull mirror sync
        Gitea-->>CLI: Pull mirror created
    end
```

---

## 🧪 Development & Quality Assurance

Run verification commands using the standard Python toolchain:

```bash
# Execute unit tests
python3 test_new_repo.py

# Static type checking
pyright new_repo.py test_new_repo.py

# Linting and formatting
ruff check new_repo.py test_new_repo.py
ruff format --check new_repo.py test_new_repo.py
```
