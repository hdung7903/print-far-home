# E2E "print PC": real CUPS + brlaser + a fake Brother queue and a fake scanimage. The agent itself is installed
# at test time from the hub's /agent/install.sh (see scripts/e2e-real.sh). No systemd here.
FROM debian:bookworm-slim
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
      cups cups-client printer-driver-brlaser python3 python3-venv python3-pip curl ca-certificates procps util-linux usbutils \
    && rm -rf /var/lib/apt/lists/* \
    && sed -i 's/^#\?FileDevice.*/FileDevice Yes/' /etc/cups/cups-files.conf
# Backend that "prints" into /var/spool/pfh-out/<job>.prn (+ <job>.json with title/copies/options) instead of paper.
COPY pfhfile /usr/lib/cups/backend/pfhfile
# Fake SANE front-end for a Brother MFC-L2710DW; /usr/local/bin comes before /usr/bin so it also wins over sane-utils.
COPY scanimage /usr/local/bin/scanimage
COPY agent-entrypoint.sh /agent-entrypoint.sh
RUN chmod 700 /usr/lib/cups/backend/pfhfile && chmod 755 /usr/local/bin/scanimage /agent-entrypoint.sh \
    && mkdir -p /var/spool/pfh-out && chmod 1777 /var/spool/pfh-out
ENTRYPOINT ["/agent-entrypoint.sh"]
