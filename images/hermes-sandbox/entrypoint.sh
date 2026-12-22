#!/bin/sh
set -eu

# sshd rejects host keys readable by anyone but their owner, and mounted
# Secret files are root-owned. Copy a provided key so it stays stable across
# restarts; otherwise generate one. /run/sshd is writable, / is not.
key=/run/sshd/ssh_host_ed25519_key
if [ -f /etc/ssh/host/ssh_host_ed25519_key ]; then
	install -m 0600 /etc/ssh/host/ssh_host_ed25519_key "$key"
elif [ ! -f "$key" ]; then
	ssh-keygen -q -t ed25519 -N '' -f "$key"
fi

# Only Chromium needs it, so a broken ~/.pki must not keep sshd down.
/usr/local/bin/trust-egress-ca.sh || echo "sandbox: egress CA not trusted by Chromium" >&2

# Chromium's proxy comes from the Playwright CLI, not from HTTPS_PROXY.
if [ -n "${HTTPS_PROXY:-}" ]; then
	export PLAYWRIGHT_MCP_PROXY_SERVER="$HTTPS_PROXY"
	export PLAYWRIGHT_MCP_PROXY_BYPASS="${NO_PROXY:-}"
fi

# Hand the image's settings and the listed container env vars (proxy, CA,
# dummy tokens) to SSH sessions.
# sshd keeps only the first SetEnv line, so all pairs go on one.
pairs=""
for name in DISABLE_UPDATES LUMO_NO_UPDATE_CHECK NO_UPDATE_NOTIFIER PLAYWRIGHT_BROWSERS_PATH \
	PLAYWRIGHT_MCP_CONFIG PLAYWRIGHT_MCP_PROXY_SERVER PLAYWRIGHT_MCP_PROXY_BYPASS \
	${SSH_SETENV:-}; do
	case "$name" in *[!A-Za-z0-9_]*) continue ;; esac
	eval "value=\${$name:-}"
	if [ -n "$value" ]; then
		pairs="$pairs \"$name=$value\""
	fi
done
if [ -n "$pairs" ]; then
	echo "SetEnv$pairs" >/run/sshd/env.conf
else
	: >/run/sshd/env.conf
fi

/usr/local/bin/idle-wipe.sh &

exec /usr/sbin/sshd -D -e -f /etc/ssh/sshd_config
