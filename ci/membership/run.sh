#!/bin/sh
# Runs the tests of one file in new user and network namespaces, where they can break the network.
set -eu
apk add -q --no-cache iproute2 openssl python3 util-linux-misc
cd "$(dirname "$0")"
exec timeout 900 unshare -U -r -n -m python3 -B -W ignore -m unittest -v "$@"
