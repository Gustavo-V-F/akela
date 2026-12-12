#!/usr/bin/env bash
# A machine whose clock is wrong, and technical keys under a clock that goes back (WI-2026-12-11-002).
# Changes the machine: only for GitHub Actions Linux runners.
set -euo pipefail
[ -n "${GITHUB_ACTIONS:-}" ] || { echo "only for GitHub Actions runners"; exit 1; }
# GitHub shows annotations publicly; job logs need a token.
trap 'rc=$?; echo "::error file=ci/clock/run.sh,line=$LINENO::exit $rc from: $BASH_COMMAND"' ERR
cd "$(dirname "$0")"
annotate() { # one annotation with the end of the log
    "$@" 2>&1 | tee "$RUNNER_TEMP/log" && return
    echo "::error::$(grep -vE '^ *$' "$RUNNER_TEMP/log" | tail -60 | sed 's/%/%25/g' | awk '{printf "%s%%0A", $0}')"
    exit 1
}
[ -e /dev/kvm ] || { echo "::error::this runner has no /dev/kvm"; exit 1; }
work=$RUNNER_TEMP/clock
mkdir -p "$work"
sudo apt-get update -qq && sudo apt-get install -y -qq qemu-system-x86 qemu-utils cloud-image-utils faketime >/dev/null

version=v10.7.4
curl -fsSLo "$work/rqlite.tar.gz" "https://github.com/rqlite/rqlite/releases/download/$version/rqlite-$version-linux-amd64.tar.gz"
echo "e545dc12f6e161f04e80c3e382ea83e1c3bdb62ba071b875234007ff09361b14  $work/rqlite.tar.gz" | sha256sum -c
tar xzf "$work/rqlite.tar.gz" --strip-components=1 -C "$work"

images=https://cloud-images.ubuntu.com/minimal/releases/noble/release
image=ubuntu-24.04-minimal-cloudimg-amd64.img
curl -fsSLo "$work/SHA256SUMS" "$images/SHA256SUMS"
curl -fsSLo "$work/$image" "$images/$image"
(cd "$work" && grep -E " \*?$image\$" SHA256SUMS | sha256sum -c && mv "$image" base.img)

sudo ip tuntap add tap0 mode tap
sudo ip addr add 192.168.77.1/24 dev tap0
sudo ip link set tap0 up

export CARGO_TARGET_DIR="$RUNNER_TEMP/target"
annotate cargo build -q --release --color never --manifest-path keys/Cargo.toml
cp "$CARGO_TARGET_DIR/release/keys" "$work/"
annotate sudo python3 -B test_clock.py "$work"
