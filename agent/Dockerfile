# Standalone Print Far Home agent (Linux PC / Raspberry Pi). Build context: agent/
FROM debian:bookworm-slim
ENV DEBIAN_FRONTEND=noninteractive PYTHONUNBUFFERED=1
RUN apt-get update && apt-get install -y --no-install-recommends \
      cups cups-client printer-driver-brlaser printer-driver-ptouch printer-driver-gutenprint \
      openprinting-ppds usbutils python3 python3-venv python3-pip \
    && rm -rf /var/lib/apt/lists/*
RUN python3 -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"
COPY pyproject.toml /src/pyproject.toml
COPY pfh_agent /src/pfh_agent
RUN pip install --no-cache-dir /src && rm -rf /src
COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN chmod +x /usr/local/bin/docker-entrypoint.sh
# Run with: --device /dev/bus/usb (or --privileged) -e PFH_SERVER=... -e PFH_TOKEN=...
ENTRYPOINT ["/usr/local/bin/docker-entrypoint.sh"]
