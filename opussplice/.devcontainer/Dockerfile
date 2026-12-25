ARG VARIANT
FROM mcr.microsoft.com/devcontainers/python:${VARIANT}
RUN rm /etc/sudoers.d/vscode

RUN apt-get update &&\
    export DEBIAN_FRONTEND=noninteractive &&\
    apt-get install -y --no-install-recommends neovim just ffmpeg &&\
    apt-get clean &&\
    rm -rf /var/lib/apt/lists/*

# Temporarily switch user.
USER vscode
RUN printf '\nPS1="${PS1::-2}\\n$ "\nexport EDITOR=nvim\n' >> ~/.bashrc &&\
    printf '\neval "$(fnm env --shell bash)"\n' >> ~/.bashrc
# Go back to the default Dockerfile user (can be checked with "whoami" during
# build), terminal and other processes will still run as vscode.
USER root

ENV CODEX_HOME=/opt/codex
ENV FNM_DIR=/home/vscode/.local/share/fnm
ENV PATH="/home/vscode/.local/bin:${FNM_DIR}/aliases/default/bin:${PATH}"
RUN install -d -o vscode -g vscode /opt/codex &&\
    install -d /usr/local/share/codex

ARG CODEX_URL
ARG CODEX_SHA256
RUN curl --fail --location --output /usr/local/share/codex/install.sh "${CODEX_URL}" &&\
    echo "${CODEX_SHA256}  /usr/local/share/codex/install.sh" | sha256sum --check - &&\
    chmod +x /usr/local/share/codex/install.sh

ARG FNM_URL
ARG FNM_SHA256
RUN download_dir="$(mktemp -d)" &&\
    curl --fail --location --output "$download_dir/fnm.zip" "${FNM_URL}" &&\
    echo "${FNM_SHA256}  $download_dir/fnm.zip" | sha256sum --check - &&\
    unzip -q "$download_dir/fnm.zip" fnm -d "$download_dir" &&\
    install -m 0755 "$download_dir/fnm" /usr/local/bin/fnm &&\
    rm -rf "$download_dir" &&\
    fnm --version

# Codex runs inside Docker and it's restricted to the workspace, using bwrap
# would make setup way more complex for little to no benefit.
RUN printf '%s\n' \
        'sandbox_mode = "danger-full-access"' \
        'approval_policy = "on-request"' \
        '[features]' \
        'memories = false' \
        'daemon_auto_start = false' \
        '[memories]' \
        'generate_memories = false' \
        'use_memories = false' \
        '[analytics]' \
        'enabled = false' \
        '[tui]' \
        'mouse_scroll_speed = 3.0' \
        > /usr/local/share/codex/config.toml
