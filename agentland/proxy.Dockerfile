# The proxies around opencode, built by compose.yaml (not published): squid for
# `egress`, caddy for `ingress`. Alpine's caddy, unlike the official image's,
# has no file capabilities, so both run with every capability dropped.
FROM alpine:3.22
RUN apk add --no-cache squid caddy
USER squid
