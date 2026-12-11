# syntax=docker/dockerfile:1
#
# opencode, sandboxed: runs as an unprivileged user and is meant to run with
# agentland/compose.yaml, which locks the root filesystem and only lets it
# reach the internet through an allowlisting proxy.
#
# The official image is bare Alpine with only opencode. Add git, bash, ssh and
# gh for cloning, PRs and deploy.sh, and uv (which installs Python for projects).

FROM ghcr.io/anomalyco/opencode:2.4.4

# netcat-openbsd: ssh tunnels through the HTTP proxy with `nc -X connect`.
# python3 and openssl: gh-app-token, which mints the GitHub App's tokens.
RUN apk add --no-cache git bash openssh-client github-cli netcat-openbsd ca-certificates \
      python3 openssl
COPY --from=ghcr.io/astral-sh/uv:0.13.9 /uv /uvx /usr/local/bin/

# GitHub access is as a GitHub App, set by GH_APP_ID, GH_APP_SLUG and
# GH_APP_PRIVATE_KEY (base64), which the entrypoint writes out for
# gh-app-token at $GH_AGENT_APP_DIR. gh-app-token mints 1-hour tokens;
# the gh wrapper (ahead of /usr/bin/gh on PATH) gets a fresh one per call, and
# so does git, as its credential helper. GH_APP_OWNER picks the installation if
# the app has several. The entrypoint sets the bot's commit identity;
# useConfigOnly stops git guessing one if that fails.
COPY gh_app_token.py /usr/local/bin/gh-app-token
COPY gh /usr/local/bin/gh
COPY entrypoint.sh /usr/local/bin/agentland-entrypoint
# `box` runs builds and toolchains in containers of their own; box-runner,
# the compose `runner` service, starts them.
COPY box.py /usr/local/bin/box
COPY box_runner.py /usr/local/bin/box-runner
RUN git config --system credential.https://github.com.helper \
      '!gh-app-token ${GH_APP_OWNER:+--owner "$GH_APP_OWNER"} credential' \
 && git config --system user.useConfigOnly true

# Global instructions (branches and PRs). Kept outside the home volume, so
# image updates reach existing installs.
COPY opencode.json AGENTS.md /etc/opencode/
ENV OPENCODE_CONFIG=/etc/opencode/opencode.json

# The container has no direct route out, so ssh goes through the proxy too
# (which only allows port 22 to the hosts it lists).
RUN printf '%s\n' 'Host *' '  ProxyCommand nc -X connect -x egress:3128 %h %p' \
      > /etc/ssh/ssh_config.d/proxy.conf

# Run as an unprivileged user. Its home is one volume, so the read-only root
# filesystem doesn't break whatever opencode, gh, uv or bun write there; new
# volumes copy this directory's ownership.
RUN adduser -D -u 1000 -h /home/agent agent \
 && mkdir -p /workspace /home/agent/.ssh \
 && chown -R agent:agent /workspace /home/agent \
 && chmod 700 /home/agent/.ssh

ENV HOME=/home/agent \
    UV_LINK_MODE=copy \
    OPENCODE_DISABLE_AUTOUPDATE=true

USER agent
WORKDIR /workspace
ENTRYPOINT ["agentland-entrypoint"]
