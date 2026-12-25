FROM python:3.15.2-slim-trixie@sha256:08a4c22c92b79ec821a7ad49768480039ee5b7accac3955228e75366e30abc8e
RUN apt-get update && apt-get install -y --no-install-recommends \
        nginx python3-venv openssl curl python3-certbot-nginx libnss3-tools \
    && rm -rf /var/lib/apt/lists/*
COPY requirements.txt /lab/requirements.txt
RUN /usr/bin/python3 -m venv /opt/deployment-python \
    && python3.15 -m venv /opt/hybrid-python \
    && for venv in /opt/deployment-python /opt/hybrid-python; do \
        "$venv/bin/pip" install --require-hashes --only-binary=:all: -r /lab/requirements.txt; \
    done
RUN apt-get update && apt-get install -y --no-install-recommends chromium firefox-esr \
    && rm -rf /var/lib/apt/lists/* \
    && /opt/deployment-python/bin/pip install --only-binary=:all: playwright==1.63.0 websocket-client==1.9.0
