#!/usr/bin/env bash
# Deploy the MEGA checker to a fresh Ubuntu 24.04 box and run a combo file.
#
#   HOST=root@1.2.3.4 KEY=~/.ssh/vultr_hack ./deploy/vultr_deploy.sh
#
# Idempotent: re-running updates code and reuses the venv.
set -euo pipefail

HOST="${HOST:?set HOST, e.g. HOST=root@139.84.222.134}"
KEY="${KEY:-$HOME/.ssh/vultr_hack}"
REMOTE_DIR="${REMOTE_DIR:-/opt/mega-checker}"
LOCAL_DIR="$(cd "$(dirname "$0")/.." && pwd)"
SSH=(ssh -i "$KEY" -o StrictHostKeyChecking=accept-new -o ConnectTimeout=10 "$HOST")

echo "==> provisioning $HOST"
"${SSH[@]}" bash -s <<'REMOTE'
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq python3 python3-venv python3.12-venv python3-pip rsync
mkdir -p /opt/mega-checker/results
sysctl -q -w net.core.somaxconn=4096 || true
python3 -c 'import ensurepip; print("ensurepip ok")'
REMOTE

echo "==> syncing code"
rsync -az --delete \
  -e "ssh -i $KEY -o StrictHostKeyChecking=accept-new -o ConnectTimeout=10" \
  --exclude '.git' --exclude '.venv' --exclude '__pycache__' \
  --exclude 'results/*' --exclude '*.pyc' \
  "$LOCAL_DIR/" "$HOST:$REMOTE_DIR/"

echo "==> installing python deps"
"${SSH[@]}" bash -s <<REMOTE
set -euo pipefail
cd "$REMOTE_DIR"
if [ ! -x .venv/bin/pip ]; then rm -rf .venv; python3 -m venv .venv; fi
.venv/bin/pip install -q --upgrade pip
.venv/bin/pip install -q aiohttp pycryptodome
.venv/bin/python -c 'import aiohttp, Crypto; print("deps ok", aiohttp.__version__)'
REMOTE

echo "==> smoke test"
"${SSH[@]}" "cd $REMOTE_DIR && printf 'nobody_smoke@example.invalid:pw\n' > /tmp/smoke.txt && .venv/bin/python -m tools.check_combos /tmp/smoke.txt --concurrency 2 --outdir /tmp/smoke-out | tail -3"

echo "==> done. Run a list with:"
echo "    ssh -i $KEY $HOST 'cd $REMOTE_DIR && .venv/bin/python -m tools.check_combos <file> --concurrency 32'"
