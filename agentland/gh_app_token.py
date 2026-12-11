#!/usr/bin/env python3
"""
Mint short-lived (1 hour) installation tokens for the agent's GitHub App.

Reads the credentials saved by create_app.py (~/.config/gh-agent-app/ by
default, or $GH_AGENT_APP_DIR, or --config-dir). Needs Python 3 and the
`openssl` CLI; no pip packages.

Commands:
  token       Print an installation token (default).
  identity    Print shell exports so commits are authored as <slug>[bot].
  credential  Act as a git credential helper (git passes get/store/erase).

Pick the installation with --repo OWNER/NAME (also narrows the token to that
one repo), --owner LOGIN, or neither if the app has exactly one installation.

Examples:
  # gh CLI
  GH_TOKEN=$(python3 gh_app_token.py --repo acme/api) gh pr create --fill

  # commit as the bot
  eval "$(python3 gh_app_token.py identity)"

  # let git fetch a fresh token on every push/pull over HTTPS
  git config credential.https://github.com.helper \\
    "!python3 /path/to/gh_app_token.py --owner acme credential"
"""
import argparse
import base64
import json
import os
import shlex
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

DEFAULT_DIR = Path(os.environ.get("GH_AGENT_APP_DIR", Path.home() / ".config" / "gh-agent-app"))
API = os.environ.get("GH_AGENT_API", "https://api.github.com")


class ApiError(Exception):
    def __init__(self, status, body):
        super().__init__(f"GitHub API {status}: {body}")
        self.status = status


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def make_jwt(issuer: str, pem_path: Path) -> str:
    now = int(time.time())
    header = b64url(json.dumps({"alg": "RS256", "typ": "JWT"}, separators=(",", ":")).encode())
    # iat 60s in the past to absorb clock drift; GitHub caps exp at 10 minutes.
    payload = b64url(json.dumps({"iat": now - 60, "exp": now + 540, "iss": issuer}, separators=(",", ":")).encode())
    signing_input = f"{header}.{payload}".encode()
    try:
        sig = subprocess.run(
            ["openssl", "dgst", "-sha256", "-sign", str(pem_path)],
            input=signing_input, capture_output=True, check=True,
        ).stdout
    except FileNotFoundError:
        sys.exit("The `openssl` command is required to sign the app JWT.")
    except subprocess.CalledProcessError as e:
        sys.exit(f"openssl failed to sign: {e.stderr.decode(errors='replace')}")
    return f"{header}.{payload}.{b64url(sig)}"


def api(method: str, path: str, token: str | None = None, body: dict | None = None):
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "gh-agent-app-token",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    elif method == "POST":
        data = b""
    req = urllib.request.Request(API + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req) as resp:
            return json.load(resp)
    except urllib.error.HTTPError as e:
        raise ApiError(e.code, e.read().decode(errors="replace")) from None


def load_app(config_dir: Path) -> dict:
    try:
        meta = json.loads((config_dir / "app.json").read_text())
    except FileNotFoundError:
        sys.exit(f"No app.json in {config_dir}. Run create_app.py first or pass --config-dir.")
    meta["pem_path"] = config_dir / "private-key.pem"
    if not meta["pem_path"].exists():
        sys.exit(f"Missing {meta['pem_path']}.")
    return meta


def find_installation(jwt: str, repo: str | None, owner: str | None) -> int:
    q = urllib.parse.quote
    if repo:
        o, _, n = repo.partition("/")
        return api("GET", f"/repos/{q(o)}/{q(n)}/installation", jwt)["id"]
    if owner:
        try:
            return api("GET", f"/orgs/{q(owner)}/installation", jwt)["id"]
        except ApiError as e:
            if e.status != 404:
                raise
            return api("GET", f"/users/{q(owner)}/installation", jwt)["id"]
    installs = api("GET", "/app/installations?per_page=100", jwt)
    if len(installs) == 1:
        return installs[0]["id"]
    if not installs:
        sys.exit("The app isn't installed anywhere yet. Install it from its GitHub page first.")
    accounts = ", ".join(i["account"]["login"] for i in installs)
    sys.exit(f"The app has several installations ({accounts}); pass --owner or --repo.")


def mint_token(app: dict, repo: str | None, owner: str | None) -> str:
    jwt = make_jwt(str(app.get("client_id") or app["id"]), app["pem_path"])
    inst = find_installation(jwt, repo, owner)
    body = {"repositories": [repo.split("/", 1)[1]]} if repo else None
    return api("POST", f"/app/installations/{inst}/access_tokens", jwt, body)["token"]


def bot_identity(app: dict) -> tuple[str, str]:
    login = f"{app['slug']}[bot]"
    user = api("GET", f"/users/{urllib.parse.quote(login)}")
    return login, f"{user['id']}+{login}@users.noreply.github.com"


def credential_helper(app: dict, action: str, repo: str | None, owner: str | None):
    if action != "get":  # store/erase: nothing to do, tokens are minted fresh
        return
    fields = {}
    for line in sys.stdin:
        line = line.strip()
        if not line:
            break
        k, _, v = line.partition("=")
        fields[k] = v
    if fields.get("host") not in (None, "github.com"):
        return  # not ours; let git try other helpers
    token = mint_token(app, repo, owner)
    sys.stdout.write(f"username=x-access-token\npassword={token}\n")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--config-dir", type=Path, default=DEFAULT_DIR)
    p.add_argument("--repo", help="OWNER/NAME; also scopes the token to this repo only")
    p.add_argument("--owner", help="User or org the app is installed on")
    sub = p.add_subparsers(dest="cmd")
    sub.add_parser("token")
    sub.add_parser("identity")
    cred = sub.add_parser("credential")
    cred.add_argument("action", choices=["get", "store", "erase"])
    args = p.parse_args()

    app = load_app(args.config_dir)
    try:
        if args.cmd in (None, "token"):
            print(mint_token(app, args.repo, args.owner))
        elif args.cmd == "identity":
            name, email = bot_identity(app)
            for var in ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"):
                print(f"export {var}={shlex.quote(name)}")
            for var in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
                print(f"export {var}={shlex.quote(email)}")
        elif args.cmd == "credential":
            credential_helper(app, args.action, args.repo, args.owner)
    except ApiError as e:
        sys.exit(str(e))


if __name__ == "__main__":
    main()
