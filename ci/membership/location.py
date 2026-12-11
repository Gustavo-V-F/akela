"""A simulated Location for the Membership Manager tests: one rqlite node per machine, each on its own
network namespace, plus the Cloud Node. Clients write through every node all the time.

Two networks: "eth0" carries the cluster's traffic and is the one the tests break; "eth1" is how the
tests and the managers talk to each node, and never breaks.
"""

import functools
import itertools
import json
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
import uuid

from manager import CLOUD, Manager, call


def ip(*args, on=None):
    # nsenter instead of ip -n, which mounts /sys and the container forbids that.
    enter = ["nsenter", f"--net=/run/netns/{on}"] if on else []
    subprocess.run([*enter, "ip", *args], check=True)


@functools.cache  # once for all test files
def set_up_network():
    subprocess.run(["mount", "-t", "tmpfs", "tmpfs", "/run"], check=True)
    for bridge in "cluster", "tests", "internet":
        ip("link", "add", bridge, "type", "bridge")
        ip("link", "set", bridge, "up")
    ip("addr", "add", "10.8.0.254/24", "dev", "tests")


class Location:
    def __init__(self, *machines, cloud=True):
        """machines: names in stability order; "f1" is a fixed machine, "l1" a laptop."""
        self.initial = (*machines, CLOUD) if cloud else machines
        self.machines = sorted(machines)  # fixed machines come before laptops
        self.dir = tempfile.mkdtemp()
        self.address, self.processes, self.managers, self.clients = {}, {}, [], []
        self.closing = threading.Event()
        self.confirmed = []  # (row, Raft index) of every write a node confirmed
        self.pending = []  # (node, row) of every write without an answer
        self.refused = []  # rows cancelled after that
        self.late = 0  # pending writes that turned out to have taken effect
        self.written_by = {}
        self.leaving = set()
        self.cuts = set()
        self.history = []  # (voters, Leader), one entry per change

    def start(self):
        for name in self.initial:
            self.add(name)
        watch = threading.Thread(target=self.watch, daemon=True)
        self.clients.append(watch)
        watch.start()

    def url(self, name):
        return f"http://10.8.0.{self.address[name]}:4001"

    def add(self, name):
        """Plugs a machine into the network and starts it; all but the first join as replicas."""
        number = self.address[name] = len(self.address) + 1
        self.plug(name)
        # The previous test's machines had the same addresses.
        ip("neigh", "flush", "dev", "tests")
        if name != CLOUD and name not in self.machines:
            self.machines[:] = sorted([*self.machines, name])
        self.power_on(name)
        if number == 1:
            wait(60, lambda: self.leader(), "the first machine to become Leader")
            self.write(name, "CREATE TABLE t (id TEXT PRIMARY KEY)")
            self.write(name, "CREATE TABLE cancelled (id TEXT PRIMARY KEY)")
        wait(60, lambda: name in self.nodes(), f"{name} to join")
        manager = Manager(name, self.url(name), self.machines, self.leaving)
        client = threading.Thread(target=self.client, args=(name,), daemon=True)
        self.managers.append(manager)
        self.clients.append(client)
        manager.start()
        client.start()

    def plug(self, name):
        ip("netns", "add", name)
        ip("link", "set", "lo", "up", on=name)
        self.connect(name, "eth0", "cluster", "10.9.0")
        self.connect(name, "eth1", "tests", "10.8.0")

    def connect(self, name, device, bridge, network):
        ip("link", "add", f"{device}-{name}", "type", "veth", "peer", "name", device, "netns", name)
        ip("link", "set", f"{device}-{name}", "master", bridge, "up")
        ip("addr", "add", f"{network}.{self.address[name]}/24", "dev", device, on=name)
        ip("link", "set", device, "up", on=name)

    def raft(self, name):
        """The address where the other nodes reach this one."""
        return f"10.9.0.{self.address[name]}"

    def certificate(self, name):
        """The rqlited flags for the node's certificate, if it has one."""
        return []

    def power_on(self, name):
        """Starts a machine, which joins as a replica unless it is still a member."""
        others = ",".join(f"{self.raft(other)}:4002" for other in self.address if other != name)
        join = ["-join", others, "-raft-non-voter"] if others else []
        with open(f"{self.dir}/{name}.log", "a") as log:
            self.processes[name] = subprocess.Popen(
                ["nsenter", f"--net=/run/netns/{name}", "rqlited", "-node-id", name]
                + ["-http-addr", f"10.8.0.{self.address[name]}:4001"]
                + ["-raft-addr", f"{self.raft(name)}:4002"]
                + [*self.certificate(name), *join, f"{self.dir}/{name}"],
                stdout=log,
                stderr=log,
            )

    def power_off(self, name):
        self.processes[name].kill()
        self.processes[name].wait()

    def split(self, *groups):
        """Cuts the network between the groups, after restoring every earlier cut."""
        for a, b in self.cuts:
            ip("route", "del", "blackhole", f"10.9.0.{self.address[b]}", on=a)
        self.cuts = {
            pair
            for x, y in itertools.permutations(groups, 2)
            for pair in itertools.product(x, y)
        }
        for a, b in self.cuts:
            ip("route", "add", "blackhole", f"10.9.0.{self.address[b]}", on=a)

    def internet(self, up):
        self.split() if up else self.split(self.machines, [CLOUD])

    def slow_internet(self):
        """300 ms round trip and 10% of the packets lost each way between the cloud and the rest."""
        tc = ["root", "netem", "delay", "150ms", "loss", "10%"]
        to_cloud = ["tc", "qdisc", "add", "dev", f"eth0-{CLOUD}", *tc]
        from_cloud = ["nsenter", f"--net=/run/netns/{CLOUD}", "tc", "qdisc", "add", "dev", "eth0", *tc]
        subprocess.run(to_cloud, check=True)
        subprocess.run(from_cloud, check=True)

    # --- what the cluster says ---

    def leader_status(self):
        """The Leader's own status, or None."""
        for name in list(self.address):
            try:
                status = json.loads(call(self.url(name), "/status"))["store"]
                if status["raft"]["state"] == "Leader":
                    return status
            except (OSError, ValueError, KeyError):
                pass
        return None

    def leader(self):
        status = self.leader_status()
        return status and status["leader"]["node_id"]

    def nodes(self):
        """{node: whether it votes}, as the Leader sees it; empty without a Leader."""
        status = self.leader_status()
        return {n["id"]: n["suffrage"] == "voter" for n in status["nodes"]} if status else {}

    def voters(self):
        return {name for name, votes in self.nodes().items() if votes}

    def watch(self):
        while not self.closing.wait(0.05):
            status = self.leader_status()
            if status:
                voters = {n["id"] for n in status["nodes"] if n["suffrage"] == "voter"}
                now = voters, status["leader"]["node_id"]
                if not self.history or self.history[-1] != now:
                    self.history.append(now)

    def settles(self, *expected):
        """The voters become exactly the expected ones and stay so for longer than any timeout."""
        wait(60, lambda: self.voters() == set(expected), f"voters {expected}", lambda: self.nodes())
        for _ in range(20):
            time.sleep(0.5)
            voters = self.voters()
            if not voters:  # an election, which changes no voter
                print("no Leader for a moment", flush=True)
                time.sleep(3)
                self.dump()
                voters = self.voters()
            assert voters == set(expected), f"voters changed from {expected} to {voters}"

    def refuses(self, *names):
        """No client of these nodes gets a write confirmed for 10 seconds."""
        time.sleep(3)  # answers to earlier writes may still arrive
        before = [self.written_by.get(name, 0) for name in names]
        time.sleep(10)
        assert before == [self.written_by.get(name, 0) for name in names], f"{names} confirmed a write"

    def writes_continue(self, *names):
        for name in names or self.machines:
            before = self.written_by.get(name, 0)
            wait(20, lambda: self.written_by.get(name, 0) > before, f"a write through {name}")

    # --- clients ---

    def write(self, name, *statement):
        answer = json.loads(call(self.url(name), "/db/execute?raft_index", "POST", [list(statement)]))
        if any("error" in r for r in answer["results"]):
            raise ValueError(answer)
        return answer["raft_index"]

    def client(self, name):
        while not self.closing.wait(0.05):
            row = str(uuid.uuid4())
            try:
                unless_cancelled = "WHERE NOT EXISTS (SELECT 1 FROM cancelled WHERE id = ?)"
                index = self.write(name, f"INSERT INTO t SELECT ? {unless_cancelled}", row, row)
            except (OSError, ValueError, KeyError):
                self.pending.append((name, row))
                continue
            self.confirmed.append((row, index))
            self.written_by[name] = self.written_by.get(name, 0) + 1
            mine = [p for p in self.pending if p[0] == name]
            if mine:
                try:
                    self.resolve(name, mine[0])
                except (OSError, ValueError, KeyError):
                    pass  # still pending

    def resolve(self, name, pending):
        """Cancels a pending write, unless it took effect."""
        row = pending[1]
        unless_there = "WHERE NOT EXISTS (SELECT 1 FROM t WHERE id = ?)"
        self.write(name, f"INSERT OR IGNORE INTO cancelled SELECT ? {unless_there}", row, row)
        if self.rows(name, "SELECT id FROM cancelled WHERE id = ?", row):
            self.refused.append(row)
        else:
            self.late += 1
        self.pending.remove(pending)

    def resolve_all(self):
        try:
            for pending in list(self.pending):
                self.resolve(self.leader(), pending)
            return self.leader()
        except (OSError, ValueError, KeyError):
            return False

    def rows(self, name, *statement):
        path = "/db/query?level=strong"
        answer = json.loads(call(self.url(name), path, "POST", [list(statement)]))
        if answer.get("error") or "error" in answer["results"][0]:
            raise ValueError(answer)
        return {value[0] for value in answer["results"][0].get("values", [])}

    def check(self):
        """Voters changed one at a time, every confirmed write is in the cluster and no
        refused one is, and no two share a Raft index: two nodes that accepted writes at the same
        time would have used the same indexes."""
        self.closing.set()
        for client in self.clients:
            client.join()
        wait(120, self.resolve_all, "every pending write to be confirmed or cancelled")
        rows = self.rows(self.leader(), "SELECT id FROM t")
        assert not rows.intersection(self.refused), "a refused write took effect"
        lost = [row for row, _ in self.confirmed if row not in rows]
        assert self.confirmed, "no write was confirmed"
        assert not lost, f"{len(lost)} of {len(self.confirmed)} confirmed writes were lost"
        assert len({i for _, i in self.confirmed}) == len(self.confirmed), "two writes share a Raft index"
        for (before, _), (after, _) in itertools.pairwise(self.history):
            assert len(before ^ after) <= 1, f"voters changed from {before} to {after} at once"
        print(f"[{len(self.confirmed)} confirmed, {len(self.refused)} refused, ", end="")
        print(f"{self.late} confirmed late] ", end="", flush=True)

    def dump(self):
        print(f"\nvoters and Leader: {self.history}; now {self.leader()}: {self.nodes()}")
        for name in self.address:
            with open(f"{self.dir}/{name}.log") as log:
                print(f"--- {name}", *log.readlines()[-30:], sep="\n", flush=True)

    def close(self):
        self.closing.set()
        for manager in self.managers:
            manager.stopped.set()
        for process in self.processes.values():
            process.kill()
            process.wait()
        for thread in self.managers + self.clients:
            thread.join()
        for name in self.address:
            ip("netns", "del", name)
            for device in "eth0", "eth1", "eth2":
                subprocess.run(["ip", "link", "del", f"{device}-{name}"], stderr=subprocess.DEVNULL)
        shutil.rmtree(self.dir)


class LocationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        set_up_network()

    Location = Location

    def location(self, *machines, cloud=True):
        self.place = self.Location(*machines, cloud=cloud)
        self.addCleanup(self.place.close)
        self.place.start()
        return self.place

    def settled(self, *machines):
        """A Location whose machines all vote, together with the Cloud Node."""
        place = self.location(*machines)
        place.settles(*machines, CLOUD)
        return place

    def make_leader(self, name):
        if self.place.leader() != name:
            call(self.place.url(self.place.leader()), "/leader?wait", "POST", {"id": name})
        wait(10, lambda: self.place.leader() == name, f"{name} to become Leader")

    def make_cloud_leader(self):
        """The Cloud Node leads and, without its manager, does not give leadership back."""
        self.place.managers[-1].stopped.set()
        self.place.managers[-1].join()
        self.make_leader(CLOUD)

    def restore_cloud_manager(self):
        place = self.place
        place.managers.append(Manager(CLOUD, place.url(CLOUD), place.machines, place.leaving))
        place.managers[-1].start()

    def tearDown(self):
        if any(test is self for test, _ in self._outcome.result.failures + self._outcome.result.errors):
            self.place.dump()
        self.place.check()


def wait(seconds, condition, what, detail=lambda: ""):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if condition():
            return
        time.sleep(0.3)
    raise AssertionError(f"timed out waiting for {what}; now {detail()}")
