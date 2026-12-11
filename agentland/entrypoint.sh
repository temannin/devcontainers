#!/bin/sh
# Set up GitHub access as the GitHub App in GH_APP_ID, GH_APP_SLUG and
# GH_APP_PRIVATE_KEY (its PEM, base64-encoded), then start opencode.
#
# gh-app-token reads app.json and private-key.pem from a folder, so write them
# to /tmp (a tmpfs) and drop the key from the environment opencode inherits.
umask 077
export GH_AGENT_APP_DIR=/tmp/gh-app
mkdir -p "$GH_AGENT_APP_DIR"
printf '%s' "$GH_APP_PRIVATE_KEY" | base64 -d > "$GH_AGENT_APP_DIR/private-key.pem"
python3 -c 'import json, os; print(json.dumps({"id": os.environ["GH_APP_ID"], "slug": os.environ["GH_APP_SLUG"]}))' \
  > "$GH_AGENT_APP_DIR/app.json"
unset GH_APP_PRIVATE_KEY

# Commit as <slug>[bot]. If the identity can't be looked up, opencode still
# starts, but git refuses to commit (useConfigOnly) until it's restarted.
if identity="$(gh-app-token identity)"; then
  eval "$identity"
else
  echo "agentland: couldn't look up the bot's git identity; commits will fail" >&2
fi
umask 022
exec opencode "$@"
