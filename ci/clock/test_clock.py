"""A machine whose clock is a day wrong, and technical keys under a clock that goes back or stops
(WI-2026-12-11-002). Feasibility test, not product code.

The machine is a virtual machine with its own clock; it joins two rqlite nodes on this runner, all
with mutual TLS. Usage, as root: test_clock.py <work directory with rqlited, keys and base.img>
"""

import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import uuid

WORK = pathlib.Path(sys.argv[1])
HOST, GUEST = "192.168.77.1", "192.168.77.2"  # this runner and the virtual machine, on tap0
DAY = 86400
FAKETIME = "/usr/lib/x86_64-linux-gnu/faketime/libfaketime.so.1"


def run(*cmd, **options):
    return subprocess.run(cmd, check=True, **options)


def wait(what, condition, seconds=60):
    end = time.monotonic() + seconds
    while not (value := condition()):
        if time.monotonic() > end:
            raise AssertionError(f"not in {seconds} s: {what}")
        time.sleep(1)
    return value


class Keys(unittest.TestCase):
    def frozen(self, clock):
        """Environment for a process whose clock stands at the time written in the file clock."""
        return {**os.environ, "LD_PRELOAD": FAKETIME, "FAKETIME_TIMESTAMP_FILE": str(clock), "FAKETIME_NO_CACHE": "1"}

    def check(self, keys, count):
        self.assertEqual(len(keys), count)
        self.assertEqual(len(set(keys)), count)
        self.assertTrue(all(uuid.UUID(k).version == 7 for k in keys))

    def test_a_clock_that_goes_back_repeats_no_key(self):
        clock = pathlib.Path(tempfile.mkdtemp(dir=WORK)) / "clock"
        clock.write_text("2026-12-11 12:00:00")
        n = 200_000
        keys = subprocess.Popen([str(WORK / "keys"), str(n)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=self.frozen(clock))
        before = [keys.stdout.readline().strip() for _ in range(n)]
        clock.write_text("2026-12-10 12:00:00")  # a day back, and stopped there
        after, _ = keys.communicate("go\n")
        keys = before + after.split()
        self.check(keys, 2 * n)
        # The uuid crate holds the last time instead of going back, so the keys also stay in order.
        self.assertEqual(keys, sorted(keys))

    def test_two_machines_on_a_stopped_clock_repeat_no_key(self):
        clock = pathlib.Path(tempfile.mkdtemp(dir=WORK)) / "clock"
        clock.write_text("2026-12-11 12:00:00")
        n = 200_000
        cmd = [str(WORK / "keys"), str(n)]
        machines = [subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True, env=self.frozen(clock)) for _ in range(2)]
        keys = [k for m in machines for k in m.communicate()[0].split()]
        self.check(keys, 2 * n)
        self.assertEqual(len({k[:13] for k in keys}), 1)  # every key carries the same millisecond


NETWORK = """version: 2
ethernets:
  nic:
    match: {name: "en*"}
    addresses: [%s/24]
""" % GUEST

USER_DATA = """#cloud-config
runcmd:
  - [timedatectl, set-ntp, "false"]
  - [sh, -c, 'date -s "@$(( $(date +%s) + {skew} ))"']
  - [sh, -c, 'echo "guest clock: $(date -u +%s)" > /dev/ttyS0']
  - [sh, -c, 'mkdir -p /opt/akela && cd /opt/akela && for f in rqlited ca.crt f2.crt f2.key; do python3 -c "import sys, urllib.request; urllib.request.urlretrieve(*sys.argv[1:])" http://{host}:8000/$f $f; done && chmod +x rqlited']
  - [systemd-run, --unit=akela, -p, StandardOutput=file:/dev/ttyS0, -p, StandardError=file:/dev/ttyS0, /opt/akela/rqlited, -node-id, f2, -http-addr, "{guest}:4001", -raft-addr, "{guest}:4002", -join, "{host}:4012", {tls}, /var/lib/akela]
"""


class Skew(unittest.TestCase):
    """Three voters: f1 and f3 on this runner, f2 on the virtual machine. With f1 stopped, only f3
    and f2 remain, so the Location keeps its majority only if f2 still works with its clock."""

    def setUp(self):
        self.dir = pathlib.Path(tempfile.mkdtemp(dir=WORK))
        self.processes = []
        self.addCleanup(self.clean_up)

    def clean_up(self):
        for process in reversed(self.processes):
            process.kill()
            process.wait()
        for log in "f1.log", "f3.log", "guest.log":
            path = self.dir / log
            if path.exists():
                print(f"--- {log}", path.read_text(errors="replace")[-2500:], sep="\n", flush=True)

    def certificates(self, backdate):
        """Certificates for 92 days; backdated ones start two days before they are issued."""
        fake = ["faketime", "-f", "-2d"] if backdate else []
        new = [*fake, "openssl", "req", "-x509", "-nodes", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-days", "92"]
        run(*new, "-keyout", "ca.key", "-out", "ca.crt", "-subj", "/CN=ca", cwd=self.dir, capture_output=True)
        for name, ip in ("f1", HOST), ("f3", HOST), ("f2", GUEST), ("client", HOST):
            run(
                *new,
                *("-keyout", f"{name}.key", "-out", f"{name}.crt", "-subj", f"/CN={name}"),
                *("-CA", "ca.crt", "-CAkey", "ca.key", "-addext", f"subjectAltName=IP:{ip}"),
                *("-addext", "extendedKeyUsage=serverAuth,clientAuth"),
                cwd=self.dir,
                capture_output=True,
            )

    def tls(self, name, directory):
        cert, key, ca = (f"{directory}/{f}" for f in (f"{name}.crt", f"{name}.key", "ca.crt"))
        return [
            *("-node-cert", cert, "-node-key", key, "-node-ca-cert", ca, "-node-verify-client"),
            *("-http-cert", cert, "-http-key", key, "-http-ca-cert", ca, "-http-verify-client"),
        ]

    def call(self, port, path, body=None):
        d = self.dir
        data = [] if body is None else ["-H", "Content-Type: application/json", "-d", json.dumps(body)]
        tls = ["--cacert", f"{d}/ca.crt", "--cert", f"{d}/client.crt", "--key", f"{d}/client.key"]
        done = subprocess.run(["curl", "-s", "-f", "-m", "10", *tls, *data, f"https://{HOST}:{port}{path}"], stdout=subprocess.PIPE, text=True)
        return done.stdout if done.returncode == 0 else None

    def start(self, *cmd, log):
        out = open(self.dir / log, "w")
        self.processes.append(subprocess.Popen(cmd, stdout=out, stderr=out))
        return self.processes[-1]

    def node(self, name, port, *join):
        addresses = ["-http-addr", f"{HOST}:{port}", "-raft-addr", f"{HOST}:{port + 1}"]
        return self.start(str(WORK / "rqlited"), "-node-id", name, *addresses, *self.tls(name, self.dir), *join, str(self.dir / name), log=f"{name}.log")

    def guest(self):
        """Whether f2 votes and is reachable, as f3 sees it."""
        reply = self.call(4021, "/nodes?ver=2&nonvoters")
        nodes = {n["id"]: n for n in json.loads(reply)["nodes"]} if reply else {}
        return nodes.get("f2", {}).get("voter") and nodes["f2"].get("reachable")

    def write(self, port):
        reply = self.call(port, "/db/execute?timeout=2s", ["CREATE TABLE IF NOT EXISTS t (x)", "INSERT INTO t VALUES (1)"])
        return reply is not None and '"error"' not in reply

    def location(self, skew, backdate=True):
        self.certificates(backdate)
        shutil.copy(WORK / "rqlited", self.dir / "rqlited")
        self.start("python3", "-m", "http.server", "--bind", HOST, "--directory", str(self.dir), "8000", log="files.log")
        f1 = self.node("f1", 4011)
        wait("f1", lambda: self.call(4011, "/readyz"))
        self.node("f3", 4021, "-join", f"{HOST}:4012")
        wait("f3", lambda: self.call(4021, "/readyz"))

        image, seed = self.dir / "vm.qcow2", self.dir / "seed.img"
        run("qemu-img", "create", "-q", "-f", "qcow2", "-b", str(WORK / "base.img"), "-F", "qcow2", str(image))
        (self.dir / "network").write_text(NETWORK)
        tls = ", ".join(self.tls("f2", "/opt/akela"))
        (self.dir / "user-data").write_text(USER_DATA.format(skew=skew, host=HOST, guest=GUEST, tls=tls))
        run("cloud-localds", f"--network-config={self.dir / 'network'}", str(seed), str(self.dir / "user-data"))
        self.start(
            *("qemu-system-x86_64", "-enable-kvm", "-m", "1024", "-smp", "2", "-display", "none"),
            *("-serial", f"file:{self.dir / 'guest.log'}"),
            *("-drive", f"file={image},if=virtio", "-drive", f"file={seed},if=virtio,format=raw"),
            *("-netdev", "tap,id=n0,ifname=tap0,script=no,downscript=no", "-device", "virtio-net-pci,netdev=n0"),
            log="qemu.log",
        )
        log = self.dir / "guest.log"
        match = wait("the guest's clock", lambda: re.search(r"guest clock: (\d+)", log.read_text(errors="replace")) if log.exists() else None, 300)
        self.assertAlmostEqual(int(match[1]) - time.time(), skew, delta=300)
        return f1

    def keeps_the_majority(self, skew):
        f1 = self.location(skew)
        wait("f2 voting", self.guest, 300)
        f1.kill()
        wait("a write with only f3 and f2", lambda: self.write(4021), 60)

    def test_a_machine_a_day_behind_keeps_the_majority(self):
        self.keeps_the_majority(-DAY)

    def test_a_machine_a_day_ahead_keeps_the_majority(self):
        self.keeps_the_majority(DAY)

    def test_without_backdating_a_machine_a_day_behind_is_locked_out(self):
        """Control: certificates valid only from the moment they are issued look not yet valid to a
        machine whose clock is behind, so it cannot join."""
        self.location(-DAY, backdate=False)
        log = self.dir / "guest.log"
        wait("the guest's refusal", lambda: "not yet valid" in log.read_text(errors="replace"), 300)
        self.assertFalse(self.guest())


if __name__ == "__main__":
    unittest.main(argv=sys.argv[:1], verbosity=2)
