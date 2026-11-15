# hermes-sandbox-nettools

Evidence and recipe for the "network tools with raw sockets and LAN reach" addendum.

- `Dockerfile.net` — nmap, fping, masscan, hping3, mtr, tcpdump etc. with `cap_net_raw` file capabilities and all setuid bits stripped.
- `seccomp-hermes-net.json` — the default-deny profile from `../hermes-sandbox-seccomp` plus `socket(AF_PACKET)` and `setuid/setgid/setgroups/capset` (runc init needs them when no-new-privileges is off).
- `hermes-sandbox-egress.sh` — host firewall script: LAN allow + anti-spoof rule (`<HOME_LAN>` and the bridge id are placeholders).
- `config-snippet.yaml` — the three config lines that matter.

This is a deliberate, operator-approved **widening** of the sandbox. Read the tradeoff section of the main README first.
