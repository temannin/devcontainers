#!/usr/bin/env bash
# Prints agentland's environment, ready to paste into the Komodo Stack's
# Environment. Needs openssl and python3.
set -euo pipefail

read -rsp "OpenRouter API key: " openrouter; echo >&2
read -rp "Folder with the GitHub App's app.json and private-key.pem [~/.config/gh-agent-app]: " gh_app_dir
gh_app_dir=${gh_app_dir:-$HOME/.config/gh-agent-app}
read -rp "User or org the GitHub App is installed on (blank if only one): " gh_app_owner
read -rsp "Home Assistant token (non-admin user): " ha_token; echo >&2

pw=$(openssl rand -hex 24)
app_field() { python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' "$gh_app_dir/app.json" "$1"; }
gh_app_id=$(app_field id)
gh_app_slug=$(app_field slug)
gh_app_key=$(base64 < "$gh_app_dir/private-key.pem" | tr -d '\n')

echo >&2
cat <<END
OPENCODE_SERVER_PASSWORD=$pw
OPENROUTER_API_KEY=$openrouter
GH_APP_ID=$gh_app_id
GH_APP_SLUG=$gh_app_slug
GH_APP_PRIVATE_KEY=$gh_app_key
GH_APP_OWNER=$gh_app_owner
HASSETTE__TOKEN=$ha_token
END
