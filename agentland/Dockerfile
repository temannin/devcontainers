# syntax=docker/dockerfile:1
#
# opencode, sandboxed: runs as an unprivileged user and is meant to run with
# agentland/compose.yaml, which locks the root filesystem and only lets it
# reach the internet through an allowlisting proxy.
#
# The official image is bare Alpine with only opencode. Add git, bash, ssh and
# gh for cloning, PRs and deploy.sh, and uv (which installs Python itself).

FROM ghcr.io/anomalyco/opencode:2.4.4

# netcat-openbsd: ssh tunnels through the HTTP proxy with `nc -X connect`.
RUN apk add --no-cache git bash openssh-client github-cli netcat-openbsd ca-certificates
COPY --from=ghcr.io/astral-sh/uv:0.13.9 /uv /uvx /usr/local/bin/

# git clone/push over HTTPS authenticates with GH_TOKEN, through gh.
RUN git config --system credential.https://github.com.helper '!gh auth git-credential'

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
