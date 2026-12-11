#!/bin/sh
# Checks that this container can simulate network failures (roadmap 2.3): isolated machines on one
# network, a partition between two of them, latency and packet loss. Everything runs in new user
# and network namespaces, so it needs no privilege and changes nothing outside them.
# Needs iproute2 (ip, tc), ping, unshare and nsenter.
set -eu

if [ "${1:-}" != inside ]; then
    exec unshare -U -r -n -m "$0" inside
fi

# on MACHINE COMMAND...: nsenter instead of ip -n, tc -n or ip netns exec, which mount /sys and the
# container forbids that.
on() {
    net=/run/netns/$1
    shift
    nsenter --net="$net" "$@"
}

reaches() { on a ping -c 3 -W 2 10.9.0.2 >/dev/null; }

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
    on $n ip addr add 10.9.0.$i/24 dev eth0
    on $n ip link set eth0 up
done
reaches

echo "partition"
on a ip route add blackhole 10.9.0.2
refuses
on a ip route del blackhole 10.9.0.2
reaches

echo "latency"
on a tc qdisc add dev eth0 root netem delay 200ms
on a ping -c 3 -W 2 10.9.0.2 | awk -F'[= ]' '/time=/ { n++; for (f = 1; f < NF; f++) if ($f == "time" && $(f + 1) < 200) bad = 1 } END { exit bad || !n }'

echo "packet loss"
on a tc qdisc change dev eth0 root netem loss 100%
refuses
echo "PASS: network failures can be simulated"
