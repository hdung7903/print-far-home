# ---------- 1) build the React frontend ----------
FROM node:24-slim AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web/ ./
RUN npm run build

# ---------- 2) hub + CUPS + built-in agent ----------
FROM python:3.12-slim-bookworm

# Set to "false" for a much smaller image without Word/Excel/PowerPoint support
ARG INSTALL_LIBREOFFICE=true

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DATA_DIR=/data \
    WEB_DIST=/srv/web/dist \
    AGENT_DIST=/srv/agent \
    PFH_IN_CONTAINER=1

# CUPS + open-source drivers covering most Brother printers:
#  brlaser (HL/DCP/MFC mono lasers), ptouch (QL/PT label printers), gutenprint + openprinting PPDs (inkjet/older)
RUN apt-get update && apt-get install -y --no-install-recommends \
        cups cups-client cups-bsd cups-filters ghostscript poppler-utils \
        printer-driver-brlaser printer-driver-ptouch printer-driver-gutenprint \
        foomatic-db-compressed-ppds openprinting-ppds \
        usbutils curl fonts-dejavu-core fonts-liberation fonts-noto-core \
    && if [ "$INSTALL_LIBREOFFICE" = "true" ]; then \
        apt-get install -y --no-install-recommends \
            libreoffice-writer-nogui libreoffice-calc-nogui libreoffice-impress-nogui ; \
    fi \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /srv
COPY server/requirements.txt server/requirements.txt
RUN pip install --no-cache-dir -r server/requirements.txt

# Agent: installed for the built-in local agent + packaged for download by remote machines
COPY agent/ /tmp/agent-src/
RUN pip install --no-cache-dir /tmp/agent-src \
    && mkdir -p "$AGENT_DIST" \
    && pip wheel --no-cache-dir --no-deps -w "$AGENT_DIST" /tmp/agent-src \
    && tar -C /tmp -czf "$AGENT_DIST/pfh_agent.tar.gz" --exclude=tests --exclude=__pycache__ \
           --transform 's,^agent-src,pfh-agent,' agent-src \
    && cp /tmp/agent-src/install.sh /tmp/agent-src/install.ps1 "$AGENT_DIST/" \
    && python -c "import pfh_agent; print(pfh_agent.__version__)" > "$AGENT_DIST/VERSION" \
    && rm -rf /tmp/agent-src

# Sign the wheel (docs/signed-updates.md). The key comes from a BuildKit secret
# (docker build --secret id=PFH_UPDATE_SIGNING_KEY,env=PFH_UPDATE_SIGNING_KEY), never an ARG/ENV (those stay in image history).
# No secret = no .sig, and the hub advertises signed:false.
COPY scripts/sign-wheel.py /tmp/sign-wheel.py
RUN --mount=type=secret,id=PFH_UPDATE_SIGNING_KEY,required=false \
    python /tmp/sign-wheel.py "$AGENT_DIST" && rm -f /tmp/sign-wheel.py

COPY server/ /srv/server/
COPY --from=web /web/dist /srv/web/dist
COPY docker/entrypoint.sh /entrypoint.sh
# Unprivileged user for the hub (parses untrusted uploads, runs LibreOffice) and the built-in agent.
# Membership in CUPS's SystemGroup (lpadmin) is enough for lpinfo/lpadmin/lp; only cupsd runs as root.
RUN useradd --system --create-home --home-dir /home/pfh --shell /usr/sbin/nologin pfh \
    && usermod -aG lpadmin pfh \
    && chmod +x /entrypoint.sh && mkdir -p /data && chown pfh:pfh /data

# 8001 (admin listener) is deliberately NOT exposed: publish it only as 127.0.0.1:8081:8001, never to the network.
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8000/healthz')" || exit 1
ENTRYPOINT ["/entrypoint.sh"]
