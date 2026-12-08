# EO Terminal private website

The service reads only the generated research report. It does not place orders, modify models, access credentials or control either broker service.

Install deploy/eo-v3-web.service into /etc/systemd/system after stopping the foreground Uvicorn test with Ctrl+C. Verify with systemd-analyze verify, daemon-reload, and enable --now eo-v3-web.service.

From the client Mac:
    ssh -N -o ExitOnForwardFailure=yes -o ServerAliveInterval=30 -o ServerAliveCountMax=3 -L 127.0.0.1:8765:127.0.0.1:8765 eo-broker

Open http://localhost:8765. The tunnel must remain connected; the server service does not depend on the SSH session. Reports refresh every five minutes. No public firewall changes required. Do not bind Uvicorn to a public interface.

Public HTTPS or private overlay-network access requires separate authentication and origin/host policy review before exposure.

Rollback: sudo systemctl disable --now eo-v3-web.service. The shadow and production services are independent.
