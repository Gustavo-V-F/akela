#!/bin/sh
# Checks that this container can simulate network failures (roadmap 2.3): isolated machines on one
# network, a partition between two of them, latency and packet loss. Everything runs in a new network
# namespace, so nothing outside it changes.
# Needs iproute2 (ip, tc), ping and unshare.
set -eu

if [ "${1:-}" != inside ]; then
    for flags in "-n -m" "-U -r -n -m"; do
        echo "--- unshare $flags"
        # shellcheck disable=SC2086
        if unshare $flags "$0" inside; then
            echo "PASS: network failures can be simulated with unshare $flags"
            exit 0
        fi
    done
    echo "FAIL: this container cannot simulate network failures"
    exit 1
fi

reaches() { ip netns exec a ping -c 3 -W 2 10.9.0.2 >/dev/null; }

refuses() {
    if reaches; then
        echo "FAIL: a still reaches b"
        exit 1
    fi
}

echo "two machines on one network"
mount -t tmpfs tmpfs /run
ip link add br0 type bridge
ip link set br0 up
i=0
for n in a b; do
    i=$((i + 1))
    ip netns add $n
    ip link add "v$n" type veth peer name eth0 netns $n
    ip link set "v$n" master br0 up
    ip -n $n addr add 10.9.0.$i/24 dev eth0
    ip -n $n link set eth0 up
done
reaches

echo "partition"
ip -n a route add blackhole 10.9.0.2
refuses
ip -n a route del blackhole 10.9.0.2
reaches

echo "latency"
tc -n a qdisc add dev eth0 root netem delay 200ms
ip netns exec a ping -c 3 -W 2 10.9.0.2 | awk -F'[= ]' '/time=/ { n++; for (f = 1; f < NF; f++) if ($f == "time" && $(f + 1) < 200) bad = 1 } END { exit bad || !n }'

echo "packet loss"
tc -n a qdisc change dev eth0 root netem loss 100%
refuses
