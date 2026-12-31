######## BASE IMAGE ########
FROM python:3.13-slim-trixie AS img-base

# Arguments
ARG USER=lab
ARG USER_HOME=/home/$USER
ARG VOLUME=/app
ARG SHELL=/bin/bash

# Initial OS configuration. postgresql-client trae psql para explorar la base a mano.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        locales sudo git curl jq less make procps postgresql-client \
    && sed -i 's/^# *\(en_US.UTF-8\)/\1/' /etc/locale.gen \
    && locale-gen \
    && rm -rf /var/lib/apt/lists/*
ENV LANG=en_US.UTF-8 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1

# Set up non root user
RUN echo "$USER ALL=(ALL) NOPASSWD: ALL" >> /etc/sudoers \
    && useradd -ms $SHELL $USER \
    && mkdir -p $VOLUME \
    && chown -R $USER:$USER $VOLUME

# Preserve bash history
RUN SNIPPET="export PROMPT_COMMAND='history -a' && export HISTFILE=/commandhistory/.bash_history" \
    && mkdir /commandhistory \
    && touch /commandhistory/.bash_history \
    && chown -R $USER /commandhistory \
    && echo $SNIPPET >> "$USER_HOME/.bashrc"


######## LAB IMAGE ########
FROM img-base AS img-lab

COPY requirements.txt /tmp/requirements.txt
RUN pip3 install -r /tmp/requirements.txt

USER $USER
