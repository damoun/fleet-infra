# Release binaries, checksum-pinned. Renovate bumps a version but not its
# checksum, so update both by hand.
FROM debian:trixie-slim@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0 AS tools
# renovate: datasource=github-releases depName=cli/cli
ARG GH_VERSION=2.107.0
ADD --checksum=sha256:3ff57ee1d323cf8ccb836f8fa4e59b9490aec0ebf596478e90f2ddd796bbb270 https://github.com/cli/cli/releases/download/v${GH_VERSION}/gh_${GH_VERSION}_linux_amd64.tar.gz /tmp/gh.tar.gz
# renovate: datasource=github-releases depName=kubernetes/kubernetes
ARG KUBECTL_VERSION=v1.35.10
ADD --chmod=755 --checksum=sha256:c49a28f1f4efc4d475ed05f47f2ce8e563bf7bef69ed77fe1b924ea6d83b6327 https://dl.k8s.io/release/${KUBECTL_VERSION}/bin/linux/amd64/kubectl /out/kubectl
# Matches .tool-versions.
# renovate: datasource=github-releases depName=opentofu/opentofu
ARG TOFU_VERSION=1.13.2
ADD --checksum=sha256:ac05d9952662c7db28dd57e93f0a68018837bfdf9342384ec0987977c16a9645 https://github.com/opentofu/opentofu/releases/download/v${TOFU_VERSION}/tofu_${TOFU_VERSION}_linux_amd64.tar.gz /tmp/tofu.tar.gz
# renovate: datasource=github-releases depName=getsops/sops
ARG SOPS_VERSION=v3.13.3
ADD --chmod=755 --checksum=sha256:e5bec3346a873ae91d871550f3e698c1aad962aff462a080e40f25fde17fef6b https://github.com/getsops/sops/releases/download/${SOPS_VERSION}/sops-${SOPS_VERSION}.linux.amd64 /out/sops
# renovate: datasource=custom.lumo-code depName=lumo-code
ARG LUMO_VERSION=0.6.10
ADD --checksum=sha256:cd028831e78d2b9b7989f31078fe43cd9a105c22c0589266bccf1afccc02ba45 https://lumo.protondownload.com/code/${LUMO_VERSION}/lumo-x86_64-unknown-linux-musl.tar.gz /tmp/lumo.tar.gz
RUN set -eu; \
    tar -xzf /tmp/gh.tar.gz -C /out --strip-components=2 "gh_${GH_VERSION}_linux_amd64/bin/gh"; \
    tar -xzf /tmp/tofu.tar.gz -C /out tofu; \
    tar -xzf /tmp/lumo.tar.gz -C /out lumo

FROM debian:trixie-slim@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0

RUN apt-get update \
    && apt-get upgrade -y \
    && apt-get install -y --no-install-recommends \
        bash \
        ca-certificates \
        curl \
        git \
        jq \
        less \
        openssh-server \
        procps \
        python3 \
        python3-pymupdf \
        python3-pypdf \
        python3-reportlab \
        python3-venv \
        ripgrep \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --uid 10001 --create-home --shell /bin/bash agent

# Skill dependencies Debian doesn't package, hash-pinned. The venv also sees the
# apt packages above, and the skills call `python`, so its interpreter goes on
# the default SSH PATH through /usr/local/bin. Wrappers, not symlinks: Python
# only detects the venv from the path it is invoked through.
COPY requirements.txt /tmp/requirements.txt
RUN python3 -m venv --system-site-packages /opt/venv \
    && /opt/venv/bin/pip install --no-cache-dir --require-hashes -r /tmp/requirements.txt \
    && rm /tmp/requirements.txt \
    && for name in python python3; do \
        printf '#!/bin/sh\nexec /opt/venv/bin/python "$@"\n' >/usr/local/bin/$name \
        && chmod 0755 /usr/local/bin/$name; \
    done

COPY --from=tools /out/ /usr/local/bin/

# renovate: datasource=npm depName=@anthropic-ai/claude-code
ARG CLAUDE_CODE_VERSION=2.1.323
ADD --chmod=755 --checksum=sha256:604d29a6869409106b6a1110bdadcc8b72e8654a5a865d23258f938a696e348e https://downloads.claude.ai/claude-code-releases/${CLAUDE_CODE_VERSION}/linux-x64/claude /usr/local/bin/claude

# Updates come with the image. entrypoint.sh hands these on to SSH sessions.
ENV DISABLE_UPDATES=1 \
    LUMO_NO_UPDATE_CHECK=1

COPY sshd_config /etc/ssh/sshd_config
COPY entrypoint.sh /usr/local/bin/entrypoint.sh
COPY idle-wipe.sh /usr/local/bin/idle-wipe.sh

USER 10001
WORKDIR /home/agent
EXPOSE 2222
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
