# agentland

[opencode](https://opencode.ai) running as a server, sandboxed. You use it
through its web UI; it clones repos, works on branches and opens pull requests
as a GitHub App's bot account, and can reach only the hosts you allow. Builds
and toolchains run in throwaway containers it starts with `box`.

## How it's put together

```
browser ──▶ ingress (Caddy) ──▶ opencode ──▶ egress (squid) ──▶ allowed hosts
              host port 4096      `agent` network, no route out
                                     │                ▲
                                   `box`              │ `boxes` network,
                                     ▼                │ no route out
                                  runner ──Docker──▶ boxes
```

- **opencode** (`Dockerfile`, published as
  `ghcr.io/temannin/devcontainers-agentland`): the official opencode image plus
  git, gh, ssh, Python and uv. It runs as an unprivileged user with a read-only
  root filesystem, no Linux capabilities, no privilege escalation and capped
  CPU, memory and processes. Only `/workspace` (cloned repos) and
  `/home/agent` (opencode's data, caches, ssh keys) are writable, each a volume.
- **egress**: a squid proxy, the only way out. It allows HTTPS to the hosts in
  `allowed-domains.txt` and ssh (port 22) only to Home Assistant; everything
  else is refused. opencode's `agent` network is internal, so nothing can bypass
  it.
- **runner** (`box_runner.py`, in the same image): starts containers
  ("boxes") for the agent. See [Boxes](#boxes).
- **ingress**: a Caddy reverse proxy, the only way in. It doesn't authenticate;
  opencode's own password (`OPENCODE_SERVER_PASSWORD`) is the only login.

## Setup

1. Create a GitHub App for the agent and install it on the repos it should
   work on. It needs **Contents** and **Pull requests** read and write (plus
   whatever else you want it to do). Its commits and PRs come from
   `<slug>[bot]`.
2. Copy `.env.example` to `.env` and fill it in (see the comments there). Or run
   `./make-env.sh`, which asks for the secrets, reads the app's `app.json` and
   `private-key.pem`, makes a password and prints the variables to paste.
3. Start it:

   ```bash
   docker compose up -d
   ```

4. Open `http://127.0.0.1:4096` and log in with the password from `.env`.

`docker compose build` builds the opencode image from your local `Dockerfile`
instead of pulling it.

## Configuration

| Variable | |
| --- | --- |
| `AGENTLAND_BIND` | Host address the web UI listens on (default `127.0.0.1`) |
| `OPENCODE_SERVER_PASSWORD` | Web UI password; `openssl rand -hex 24` |
| `OPENROUTER_API_KEY` | Model access through OpenRouter |
| `GH_APP_ID`, `GH_APP_SLUG` | The GitHub App's ID (or client ID) and slug |
| `GH_APP_PRIVATE_KEY` | Its private key, base64: `base64 < private-key.pem \| tr -d '\n'` |
| `GH_APP_OWNER` | User or org the app is installed on; only needed if it has several installations |
| `HASSETTE__TOKEN` | Token of a non-admin Home Assistant user |

**Allowed hosts**: edit `allowed-domains.txt` (a leading dot also allows
subdomains), then `docker compose restart egress`.

**Agent instructions**: `AGENTS.md` is loaded as opencode's global
instructions: work on `agent/*` branches, never push to the default branch,
open a PR and leave merging to a human.

## Boxes

The agent runs builds and toolchains in boxes instead of its own container, so
a JDK, Gradle and their caches don't pile up in its home or leak between
tasks. `AGENTS.md` tells it to:

```bash
box run eclipse-temurin:21 -- ./gradlew test     # a new box, removed afterwards
box start gradle eclipse-temurin:21              # or keep one for several commands
box exec gradle -- ./gradlew build
box ls
box rm gradle
```

`box` talks to the `runner` service, which holds the Docker socket; the agent
never gets Docker. The runner only starts boxes one way: from any image, as
user 1000 with no capabilities and no privilege escalation, capped at 2 CPUs,
4 GB and 512 processes, with only the current repo mounted (at its own path)
and an empty home. Boxes are on their own internal network, so their only way
out is the egress proxy, and they can't reach opencode or the runner. Java
gets the proxy through `JAVA_TOOL_OPTIONS`, the rest through `HTTPS_PROXY`.

At most 4 boxes run at once. A box and everything it downloaded is removed by
`box rm`, after 12 hours, or when the runner stops (`docker compose down` or
restart). Needs Docker Engine 26 or later.

## GitHub access

The entrypoint writes the app's key to a tmpfs and removes it from the
environment opencode sees. `gh-app-token` (`gh_app_token.py`) mints 1-hour
installation tokens from it; the `gh` wrapper and git's credential helper each
get a fresh one per call, so no long-lived token is stored. The entrypoint also
sets git's author to `<slug>[bot]`; if that lookup fails at startup, commits
are refused until the container restarts.

## Security notes

- Anyone who can reach the web UI and knows the password can run the agent
  with its credentials. Keep `AGENTLAND_BIND` on loopback or a trusted LAN
  address; never `0.0.0.0` or a forwarded port.
- The sandbox limits where the agent can connect, not what it does there: it
  can do anything the GitHub App and the Home Assistant user are permitted to.
  Give them only the permissions you need.
- The app's private key isn't in opencode's environment, but the agent runs as
  the same user and can read it from `/tmp/gh-app`. Unlike its tokens, the key
  doesn't expire: if you suspect it leaked, delete it in the app's settings and
  generate a new one.
- The runner holds the Docker socket, which is root on the host; it only
  exposes the fixed box API above. Images are pulled by the host's Docker
  daemon, not through egress, so the agent can run any image it can name
  (inside a box's limits).
- `AGENTS.md` only asks the agent to stay off the default branch. To enforce
  it, add a branch ruleset that requires pull requests for the default branch,
  without the app in its bypass list.
