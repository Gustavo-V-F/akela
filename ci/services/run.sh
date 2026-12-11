#!/usr/bin/env bash
# rqlite and the agent as services, and what the agent learns from the system (WI-2026-12-11-002). Changes the machine: only for GitHub Actions runners.
set -euo pipefail
[ -n "${GITHUB_ACTIONS:-}" ] || { echo "only for GitHub Actions runners"; exit 1; }
# GitHub shows annotations publicly; job logs need a token.
trap 'rc=$?; echo "::error file=ci/services/run.sh,line=$LINENO::exit $rc from: $BASH_COMMAND"' ERR
cd "$(dirname "$0")"
annotate() { # one annotation with the end of the log
    "$@" 2>&1 | tee "$RUNNER_TEMP/log" && return
    echo "::error::$(grep -vE '^ *$' "$RUNNER_TEMP/log" | tail -60 | sed 's/%/%25/g' | awk '{printf "%s%%0A", $0}')"
    exit 1
}
version=v10.7.4
download() { # <asset> <sha256>
    curl -fsSLo rqlite.pkg "https://github.com/rqlite/rqlite/releases/download/$version/$1"
    echo "$2  rqlite.pkg" | sha256sum -c
}
export CARGO_TARGET_DIR="$RUNNER_TEMP/target"
case $RUNNER_OS in
Linux)
    programs=/opt/akela data=/var/lib/akela python="sudo python3"
    sudo install -d -o "$USER" "$programs"
    download "rqlite-$version-linux-amd64.tar.gz" e545dc12f6e161f04e80c3e382ea83e1c3bdb62ba071b875234007ff09361b14
    tar xzf rqlite.pkg --strip-components=1 -C "$programs"
    sudo apt-get update -qq && sudo apt-get install -y -qq python3-dbusmock >/dev/null
    docker build -q -t boot-linux - <<'IMAGE'
FROM ubuntu:24.04
RUN apt-get update -qq && apt-get install -y -qq systemd-sysv curl
CMD ["/sbin/init"]
IMAGE
    ;;
macOS)
    programs=/usr/local/akela data=/var/akela python="sudo python3"
    sudo install -d -o "$USER" "$programs"
    # rqlite publishes no macOS build.
    HOMEBREW_NO_AUTO_UPDATE=1 brew install -q go
    git -c advice.detachedHead=false clone -q --depth 1 -b "$version" https://github.com/rqlite/rqlite "$RUNNER_TEMP/rqlite"
    (cd "$RUNNER_TEMP/rqlite" && go build -o "$programs/rqlited" ./cmd/rqlited)
    annotate swiftc -O -o "$programs/ups" ups.swift
    ;;
Windows)
    programs='C:\akela' data='C:\akela-data' python=python
    powershell -NoProfile -Command 'Start-Service docker' # not always running on the runner
    mkdir -p "$programs"
    download "rqlite-$version-win64.zip" 1e013384be22887bd97ada13f2d8263b5ab941db2db48043eb1e0639b3ffbe94
    7z e -y -o"$programs" rqlite.pkg >/dev/null
    export RUSTFLAGS="-C target-feature=+crt-static" # a clean Windows has no Visual C++ runtime
    ;;
esac
annotate cargo build -q --color never
cp "$CARGO_TARGET_DIR"/debug/akela-agent* "$programs"
annotate $python -B test_services.py "$programs" "$data"
