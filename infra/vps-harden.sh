#!/usr/bin/env bash
# Ubuntu 24.04 VPS baseline hardening for VidMotion (Coolify host).
# Configures UFW (22/80/443 only), SSH key-only authentication, and fail2ban.
#
# Usage (as root, AFTER verifying your SSH public key is in authorized_keys):
#   sudo bash infra/vps-harden.sh

set -euo pipefail

if [[ "${EUID}" -ne 0 ]]; then
  echo "Error: run this script as root (sudo bash infra/vps-harden.sh)." >&2
  exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# Safety check: refuse to disable password auth unless an authorized_keys file exists
HAS_SSH_KEY=false
if [[ -s /root/.ssh/authorized_keys ]]; then
  HAS_SSH_KEY=true
elif [[ -n "${SUDO_USER:-}" && -s "/home/${SUDO_USER}/.ssh/authorized_keys" ]]; then
  HAS_SSH_KEY=true
fi

if [[ "${HAS_SSH_KEY}" != "true" ]]; then
  echo "Error: no non-empty authorized_keys file found for root or ${SUDO_USER:-current user}." >&2
  echo "Add your SSH public key first so you do not lock yourself out." >&2
  exit 1
fi

echo "==> Installing ufw and fail2ban..."
apt-get update -y
DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends ufw fail2ban

echo "==> Configuring UFW firewall (22/80/443 only)..."
ufw default deny incoming
ufw default allow outgoing
ufw allow 22/tcp comment "SSH"
ufw allow 80/tcp comment "HTTP"
ufw allow 443/tcp comment "HTTPS"
ufw --force enable
ufw status verbose

echo "==> Hardening OpenSSH (key-only authentication)..."
cat >/etc/ssh/sshd_config.d/99-vidmotion-hardening.conf <<'EOF'
PubkeyAuthentication yes
PasswordAuthentication no
KbdInteractiveAuthentication no
ChallengeResponseAuthentication no
PermitEmptyPasswords no
PermitRootLogin prohibit-password
MaxAuthTries 3
X11Forwarding no
UsePAM yes
EOF

sshd -t
systemctl reload ssh || systemctl reload sshd

echo "==> Configuring fail2ban..."
install -m 0644 "${SCRIPT_DIR}/fail2ban-sshd.local" /etc/fail2ban/jail.d/sshd.local
systemctl enable --now fail2ban
systemctl restart fail2ban
fail2ban-client status sshd

echo "==> VPS hardening complete."
