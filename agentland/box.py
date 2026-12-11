#!/usr/bin/env python3
"""
box: run builds and toolchains in a container of their own, so what they
download (a JDK, Gradle and its caches, ...) never lands in your home.

  box run IMAGE [-e NAME=value]... -- COMMAND...
      Run COMMAND in a new box from IMAGE, then remove the box.
  box start NAME IMAGE [-e NAME=value]...
      Start a box that stays, for running several commands with the same
      caches (a Gradle daemon and its downloads, say).
  box exec NAME [-e NAME=value]... -- COMMAND...
      Run COMMAND in box NAME.
  box ls
      List your boxes.
  box rm NAME...
      Remove boxes, and everything they downloaded.

Run it from inside a repo in /workspace: the box gets that repo, at the same
path, and commands run in the folder you're in. Nothing else of yours is in
the box, and its home starts empty. A box reaches the same hosts you can, and
lasts until it's removed or 12 hours old.

Examples:
  box run eclipse-temurin:21 -- ./gradlew test
  box start gradle eclipse-temurin:21 && box exec gradle -- ./gradlew build
"""
import http.client
import json
import os
import signal
import struct
import sys
import time
from contextlib import closing

RUNNER = os.environ.get("BOX_RUNNER", "runner:8080")
EXIT_FRAME = 9


def request(method, path, body=None, timeout=1800):
    conn = http.client.HTTPConnection(RUNNER, timeout=timeout)
    try:
        conn.request(method, path, None if body is None else json.dumps(body),
                     {"Content-Type": "application/json"})
        resp = conn.getresponse()
    except OSError as e:
        sys.exit(f"box: can't reach the box runner at {RUNNER}: {e}")
    if resp.status != 200:
        data = resp.read()
        try:
            message = json.loads(data)["error"]
        except (ValueError, KeyError):
            message = data.decode(errors="replace")
        print(f"box: {message}", file=sys.stderr)
        sys.exit(125)
    return conn, resp


def call(method, path, body=None):
    conn, resp = request(method, path, body)
    with closing(conn):
        return json.loads(resp.read())


def stream(path, body):
    """Print the command's output as it comes and exit with its exit code."""
    conn, resp = request("POST", path, body, timeout=None)
    out = {1: sys.stdout.buffer, 2: sys.stderr.buffer, 3: sys.stderr.buffer}
    with closing(conn):
        while header := resp.read(8):
            kind, size = struct.unpack(">BxxxI", header)
            data = resp.read(size)
            if kind == EXIT_FRAME:
                sys.exit(struct.unpack(">i", data)[0])
            out.get(kind, sys.stderr.buffer).write(data)
            out.get(kind, sys.stderr.buffer).flush()
    sys.exit("box: lost the connection before the command finished")


def where():
    """The repo in /workspace and the folder we're in."""
    cwd = os.getcwd()
    parts = cwd.split("/")
    if len(parts) < 3 or parts[:2] != ["", "workspace"]:
        sys.exit("box: run it from inside a repo in /workspace")
    return parts[2], cwd


def options(args):
    """Split -e NAME=value options from the rest, up to a `--`."""
    env, rest = {}, []
    while args:
        arg = args.pop(0)
        if arg == "--":
            return env, rest, args
        if arg in ("-e", "--env") and args:
            name, sep, value = args.pop(0).partition("=")
            env[name] = value if sep else os.environ.get(name, "")
        else:
            rest.append(arg)
    return env, rest, []


def usage():
    sys.exit(__doc__.strip())


def main(argv):
    if not argv or argv[0] in ("-h", "--help", "help"):
        usage()
    command, args = argv[0], argv[1:]

    if command == "ls":
        boxes = call("GET", "/boxes")
        if not boxes:
            print("no boxes")
        for box in boxes:
            age = int((time.time() - box["created"]) // 60)
            print(f"{box['name']}\t{box['image']}\t/workspace/{box['repo']}\t{box['state']}, {age} min old")
    elif command == "rm" and args:
        for name in args:
            call("DELETE", f"/boxes/{name}")
    elif command == "start":
        env, rest, _ = options(args)
        if len(rest) != 2:
            usage()
        repo, _ = where()
        call("POST", "/boxes", {"name": rest[0], "image": rest[1], "repo": repo, "env": env})
        print(f"started box {rest[0]}; run commands with: box exec {rest[0]} -- COMMAND")
    elif command == "exec":
        env, rest, cmd = options(args)
        if len(rest) != 1 or not cmd:
            usage()
        _, cwd = where()
        stream(f"/boxes/{rest[0]}/exec", {"cmd": cmd, "cwd": cwd, "env": env})
    elif command == "run":
        env, rest, cmd = options(args)
        if len(rest) != 1 or not cmd:
            usage()
        repo, cwd = where()
        stream("/run", {"image": rest[0], "repo": repo, "cmd": cmd, "cwd": cwd, "env": env})
    else:
        usage()


if __name__ == "__main__":
    # Stopped (a tool timeout, say): drop the connection, so the runner
    # removes a `box run` box rather than leaving it to time out.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    main(sys.argv[1:])
