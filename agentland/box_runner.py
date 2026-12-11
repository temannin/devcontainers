#!/usr/bin/env python3
"""
box-runner: starts containers ("boxes") for the agent, so builds and toolchains
(a JDK and Gradle, a Node version, ...) run in a throwaway container instead of
landing in the agent's own home. The agent asks for them with `box` (box.py).

It holds the host's Docker socket, so the agent never gets Docker itself: it
can only ask for a box from an image, run commands in it, list and remove its
boxes. Every box gets the same fixed settings: user 1000 with no capabilities
and no privilege escalation, capped CPU, memory and processes, only its repo
from /workspace and its own empty home mounted, and only the `boxes` network,
whose way out is the egress proxy.

Boxes last until removed, until they're BOX_MAX_AGE old, or until the runner
stops. Needs Docker Engine 26 or later (volume subpaths). Python stdlib only.

HTTP API (JSON), on port 8080 of the `agent` network:
  GET    /boxes              list boxes
  POST   /boxes              {name, image, repo, env} start one
  DELETE /boxes/NAME         remove one
  POST   /boxes/NAME/exec    {cmd, cwd, env} run a command in one
  POST   /run                {image, repo, cmd, cwd, env} run a command in a
                             new box and remove it afterwards
exec and run reply with Docker's multiplexed stream (8-byte frame headers;
1 stdout, 2 stderr), then a frame of type 9 holding the exit code.
"""
import http.client
import http.server
import json
import os
import re
import secrets
import shutil
import signal
import socket
import struct
import sys
import threading
import time
import urllib.parse
from contextlib import closing
from pathlib import Path

DOCKER_SOCKET = "/var/run/docker.sock"
DOCKER_API = "/v1.45"  # Engine 26: the first with volume subpaths
LABEL = "agentland.box"  # value: the compose project the box belongs to
WORKSPACE = Path("/workspace")  # the agent's repos, mounted read-only here
HOMES = Path("/boxhomes")  # one home folder per box
UID = 1000  # the agent's user, so files a box writes stay the agent's

MAX_BOXES = 4
MAX_AGE = 12 * 3600
MEMORY = 4 * 1024**3
CPUS = 2
PIDS = 512

PROXY = "http://egress:3128"
# Proxy settings for the box. Java ignores the environment, so give it the same
# proxy as system properties (Gradle, Maven and the Gradle wrapper read them).
BASE_ENV = {
    "HOME": "/home/box",
    "HTTP_PROXY": PROXY,
    "HTTPS_PROXY": PROXY,
    "http_proxy": PROXY,
    "https_proxy": PROXY,
    "NO_PROXY": "localhost,127.0.0.1",
    "no_proxy": "localhost,127.0.0.1",
    "JAVA_TOOL_OPTIONS": "-Dhttp.proxyHost=egress -Dhttp.proxyPort=3128"
    " -Dhttps.proxyHost=egress -Dhttps.proxyPort=3128",
}

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,39}$")
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
ENV_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
EXIT_FRAME = 9


class Refused(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


class DockerError(Exception):
    def __init__(self, status, message):
        super().__init__(f"Docker: {message}")
        self.status = status


class UnixConnection(http.client.HTTPConnection):
    def __init__(self, timeout):
        super().__init__("localhost", timeout=timeout)

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(DOCKER_SOCKET)


def docker_request(method, path, body=None, timeout=60):
    """Send a request to Docker; return the open connection and response."""
    conn = UnixConnection(timeout)
    headers = {"Content-Type": "application/json"} if body is not None else {}
    conn.request(method, DOCKER_API + path, None if body is None else json.dumps(body), headers)
    resp = conn.getresponse()
    if resp.status >= 400:
        data = resp.read()
        conn.close()
        try:
            message = json.loads(data)["message"]
        except (ValueError, KeyError):
            message = data.decode(errors="replace")
        raise DockerError(resp.status, message)
    return conn, resp


def docker(method, path, body=None, timeout=60):
    conn, resp = docker_request(method, path, body, timeout)
    with closing(conn):
        data = resp.read()
    return json.loads(data) if data else None


def query(**params):
    return "?" + urllib.parse.urlencode(params)


class Runner:
    def __init__(self):
        me = docker("GET", f"/containers/{socket.gethostname()}/json")
        self.project = me["Config"]["Labels"]["com.docker.compose.project"]
        mounts = {m["Destination"]: m.get("Name") for m in me["Mounts"]}
        self.workspace_volume = mounts[str(WORKSPACE)]
        self.homes_volume = mounts[str(HOMES)]
        networks = docker("GET", "/networks" + query(filters=json.dumps({"label": [
            f"com.docker.compose.project={self.project}",
            "com.docker.compose.network=boxes",
        ]})))
        if len(networks) != 1:
            raise SystemExit(f"box-runner: no `boxes` network in compose project {self.project}")
        self.network = networks[0]["Name"]
        self.lock = threading.Lock()

    # Boxes

    def boxes(self):
        found = docker("GET", "/containers/json" + query(all="true", filters=json.dumps(
            {"label": [f"{LABEL}={self.project}"]})))
        return [{
            "name": c["Labels"]["agentland.box.name"],
            "image": c["Image"],
            "repo": c["Labels"]["agentland.box.repo"],
            "created": c["Created"],
            "state": c["State"],
            "id": c["Id"],
        } for c in found]

    def find(self, name):
        for box in self.boxes():
            if box["name"] == name:
                return box
        raise Refused(f"no box named {name}", 404)

    def start(self, name, image, repo, env):
        if not NAME_RE.match(name or ""):
            raise Refused("box names are lowercase letters, digits, '.', '_' and '-', up to 40")
        if not isinstance(image, str) or not image or image.startswith("-"):
            raise Refused("give an image, like eclipse-temurin:21")
        if not REPO_RE.match(repo or "") or repo in (".", ".."):
            raise Refused("run box from inside a repo in /workspace")
        source = WORKSPACE / repo
        if source.is_symlink() or not source.is_dir():
            raise Refused(f"/workspace/{repo} isn't a folder")
        env = self.environment(env)
        self.pull(image)

        with self.lock:
            boxes = self.boxes()
            if any(b["name"] == name for b in boxes):
                raise Refused(f"there's already a box named {name}", 409)
            if len(boxes) >= MAX_BOXES:
                raise Refused(f"there are already {MAX_BOXES} boxes; remove one first", 409)
            home = HOMES / name
            shutil.rmtree(home, ignore_errors=True)
            home.mkdir(mode=0o700)
            os.chown(home, UID, UID)
            try:
                created = docker("POST", "/containers/create" + query(name=f"{self.project}-box-{name}"), {
                    "Image": image,
                    # Keep the box running, whatever the image's own command is.
                    "Entrypoint": ["sh", "-c", "while :; do sleep 3600; done"],
                    "Cmd": None,
                    "User": f"{UID}:{UID}",
                    "WorkingDir": f"/workspace/{repo}",
                    "Env": env,
                    "Labels": {LABEL: self.project, "agentland.box.name": name, "agentland.box.repo": repo},
                    "HostConfig": {
                        "Init": True,
                        "CapDrop": ["ALL"],
                        "SecurityOpt": ["no-new-privileges:true"],
                        "Memory": MEMORY,
                        "MemorySwap": MEMORY,
                        "NanoCpus": CPUS * 10**9,
                        "PidsLimit": PIDS,
                        "Ulimits": [{"Name": "nofile", "Soft": 8192, "Hard": 8192}],
                        "NetworkMode": self.network,
                        "Mounts": [
                            {"Type": "volume", "Source": self.workspace_volume, "Target": f"/workspace/{repo}",
                             "VolumeOptions": {"Subpath": repo}},
                            {"Type": "volume", "Source": self.homes_volume, "Target": "/home/box",
                             "VolumeOptions": {"Subpath": name}},
                        ],
                    },
                })
                docker("POST", f"/containers/{created['Id']}/start")
            except Exception:
                self.remove(name, quiet=True)
                raise
        return {"name": name, "image": image, "repo": repo}

    def pull(self, image):
        try:
            docker("GET", f"/images/{urllib.parse.quote(image, safe='')}/json")
            return
        except DockerError as e:
            if e.status != 404:
                raise
        # Without a tag, Docker would pull every tag of the image.
        if "@" not in image and ":" not in image.rsplit("/", 1)[-1]:
            image += ":latest"
        conn, resp = docker_request("POST", "/images/create" + query(fromImage=image), timeout=1800)
        with closing(conn):
            for line in resp:
                if line.strip() and "error" in (event := json.loads(line)):
                    raise Refused(f"couldn't pull {image}: {event['error']}", 502)

    def remove(self, name, quiet=False):
        try:
            docker("DELETE", f"/containers/{self.find(name)['id']}" + query(force="true", v="true"))
        except (Refused, DockerError):
            if not quiet:
                raise
        shutil.rmtree(HOMES / name, ignore_errors=True)

    def remove_all(self):
        for box in self.boxes():
            self.remove(box["name"], quiet=True)
        for leftover in HOMES.iterdir():
            shutil.rmtree(leftover, ignore_errors=True)

    def reap(self, stop):
        while not stop.wait(600):
            try:
                for box in self.boxes():
                    if time.time() - box["created"] > MAX_AGE:
                        print(f"box-runner: removing {box['name']}, older than {MAX_AGE // 3600}h", flush=True)
                        self.remove(box["name"], quiet=True)
            except Exception as e:
                print(f"box-runner: couldn't check for old boxes: {e}", flush=True)

    # Commands

    def exec(self, name, cmd, cwd, env):
        box = self.find(name)
        if not isinstance(cmd, list) or not cmd or not all(isinstance(a, str) for a in cmd):
            raise Refused("give a command to run")
        root = f"/workspace/{box['repo']}"
        if not isinstance(cwd, str) or os.path.normpath(cwd) != cwd or not (cwd == root or cwd.startswith(root + "/")):
            raise Refused(f"box {name} only has {root}; run box from inside it")
        created = docker("POST", f"/containers/{box['id']}/exec", {
            "AttachStdout": True,
            "AttachStderr": True,
            "Cmd": cmd,
            "WorkingDir": cwd,
            "Env": self.environment(env, base=False),
            "User": f"{UID}:{UID}",
            "Privileged": False,
        })
        return created["Id"]

    def environment(self, env, base=True):
        env = env or {}
        if not isinstance(env, dict) or not all(ENV_RE.match(k) and isinstance(v, str) for k, v in env.items()):
            raise Refused("environment variables are NAME=value")
        merged = {**BASE_ENV, **env} if base else env
        return [f"{k}={v}" for k, v in merged.items()]


class Handler(http.server.BaseHTTPRequestHandler):
    runner: Runner
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        self.handle_request(lambda: self.reply(200, self.runner.boxes()) if self.path == "/boxes" else self.not_found())

    def do_DELETE(self):
        def go():
            if not self.path.startswith("/boxes/"):
                return self.not_found()
            self.runner.remove(urllib.parse.unquote(self.path[len("/boxes/"):]))
            self.reply(200, {})
        self.handle_request(go)

    def do_POST(self):
        def go():
            body = self.body()
            if self.path == "/boxes":
                return self.reply(200, self.runner.start(body.get("name"), body.get("image"), body.get("repo"), body.get("env")))
            if self.path == "/run":
                return self.run_once(body)
            match = re.fullmatch(r"/boxes/([^/]+)/exec", self.path)
            if match:
                exec_id = self.runner.exec(urllib.parse.unquote(match[1]), body.get("cmd"), body.get("cwd"), body.get("env"))
                return self.stream(exec_id)
            self.not_found()
        self.handle_request(go)

    def run_once(self, body):
        name = "run-" + secrets.token_hex(4)
        self.runner.start(name, body.get("image"), body.get("repo"), body.get("env"))
        try:
            self.stream(self.runner.exec(name, body.get("cmd"), body.get("cwd"), None))
        finally:
            self.runner.remove(name, quiet=True)

    def stream(self, exec_id):
        """Pass the command's output through as it comes, then its exit code."""
        conn, resp = docker_request("POST", f"/exec/{exec_id}/start", {"Detach": False, "Tty": False}, timeout=None)
        self.send_response(200)
        self.send_header("Content-Type", "application/vnd.docker.multiplexed-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        try:
            with closing(conn):
                while chunk := resp.read1(65536):
                    self.wfile.write(chunk)
                    self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            return  # `box` went away; a one-off box is removed by run_once
        # The output can end a moment before Docker records the exit code.
        for _ in range(50):
            info = docker("GET", f"/exec/{exec_id}/json")
            if not info["Running"]:
                break
            time.sleep(0.1)
        code = 125 if info["ExitCode"] is None else info["ExitCode"]
        self.wfile.write(struct.pack(">BxxxI", EXIT_FRAME, 4) + struct.pack(">i", code))

    def handle_request(self, go):
        try:
            go()
        except Refused as e:
            self.reply(e.status, {"error": str(e)})
        except DockerError as e:
            self.reply(502 if e.status >= 500 else 400, {"error": str(e)})
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:
            self.log_message("failed: %r", e)
            self.reply(500, {"error": f"box-runner failed: {e}"})

    def body(self):
        length = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            raise Refused("the request isn't JSON")
        if not isinstance(body, dict):
            raise Refused("the request isn't a JSON object")
        return body

    def not_found(self):
        self.reply(404, {"error": "not found"})

    def reply(self, status, data):
        payload = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, fmt, *args):
        print(f"box-runner: {self.address_string()} {fmt % args}", flush=True)


def main():
    runner = Runner()
    runner.remove_all()  # boxes from before a restart; their homes are stale
    Handler.runner = runner
    server = http.server.ThreadingHTTPServer(("0.0.0.0", 8080), Handler)
    server.daemon_threads = True
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    threading.Thread(target=server.serve_forever, daemon=True).start()
    threading.Thread(target=runner.reap, args=(stop,), daemon=True).start()
    print(f"box-runner: serving boxes for {runner.project} on :8080", flush=True)
    stop.wait()
    # Remove the boxes, or `docker compose down` can't remove their network.
    server.shutdown()
    runner.remove_all()


if __name__ == "__main__":
    sys.exit(main())
