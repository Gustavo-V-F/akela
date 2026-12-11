"""A simulated Location for the Membership Manager tests: one rqlite node per machine, each on its own
network namespace, plus the Cloud Node. Clients write through every node all the time.

Two networks: "eth0" carries the cluster's traffic and is the one the tests break; "eth1" is how the
tests and the managers talk to each node, and never breaks.
"""

import json
import shutil
import subprocess
import tempfile
import threading
import time
import uuid

from manager import CLOUD, Manager, call


def ip(*args, on=None):
    # nsenter instead of ip -n, which mounts /sys and the container forbids that.
    enter = ["nsenter", f"--net=/run/netns/{on}"] if on else []
    subprocess.run([*enter, "ip", *args], check=True)


def set_up_network():
    subprocess.run(["mount", "-t", "tmpfs", "tmpfs", "/run"], check=True)
    for bridge in "cluster", "tests":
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
        self.written_by = {}

    def start(self):
        for name in self.initial:
            self.add(name)

    def url(self, name):
        return f"http://10.8.0.{self.address[name]}:4001"

    def add(self, name):
        """Plugs a machine into the network and starts it; all but the first join as replicas."""
        number = self.address[name] = len(self.address) + 1
        ip("netns", "add", name)
        ip("link", "set", "lo", "up", on=name)
        for device, bridge, network in ("eth0", "cluster", "10.9.0"), ("eth1", "tests", "10.8.0"):
            ip("link", "add", f"{device}-{name}", "type", "veth", "peer", "name", device, "netns", name)
            ip("link", "set", f"{device}-{name}", "master", bridge, "up")
            ip("addr", "add", f"{network}.{number}/24", "dev", device, on=name)
            ip("link", "set", device, "up", on=name)
        # The previous test's machines had the same addresses.
        ip("neigh", "flush", "dev", "tests")
        if name != CLOUD and name not in self.machines:
            self.machines[:] = sorted([*self.machines, name])
        join = ["-join", "10.9.0.1:4002", "-raft-non-voter"] if number > 1 else []
        with open(f"{self.dir}/{name}.log", "a") as log:
            self.processes[name] = subprocess.Popen(
                ["nsenter", f"--net=/run/netns/{name}", "rqlited", "-node-id", name]
                + ["-http-addr", f"10.8.0.{number}:4001", "-raft-addr", f"10.9.0.{number}:4002"]
                + [*join, f"{self.dir}/{name}"],
                stdout=log,
                stderr=log,
            )
        if number == 1:
            wait(60, lambda: self.leader(), "the first machine to become Leader")
            self.write(name, "CREATE TABLE t (id TEXT PRIMARY KEY)")
        wait(60, lambda: name in self.nodes(), f"{name} to join")
        manager = Manager(name, self.url(name), self.machines)
        client = threading.Thread(target=self.client, args=(name,), daemon=True)
        self.managers.append(manager)
        self.clients.append(client)
        manager.start()
        client.start()

    def internet(self, up):
        """Restores or cuts every path between the machines and the Cloud Node."""
        for name in self.machines:
            for a, b in (name, CLOUD), (CLOUD, name):
                ip("route", "del" if up else "add", "blackhole", f"10.9.0.{self.address[b]}", on=a)

    # --- what the cluster says ---

    def leader_status(self):
        """The Leader's own status, or None."""
        for name in self.address:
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

    def settles(self, *expected):
        """The voters become exactly the expected ones and stay so for longer than any timeout."""
        wait(60, lambda: self.voters() == set(expected), f"voters {expected}", lambda: self.nodes())
        for _ in range(20):
            time.sleep(0.5)
            voters = self.voters()
            assert voters == set(expected), f"voters changed from {expected} to {voters}"

    def writes_continue(self):
        for name in self.machines:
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
                index = self.write(name, "INSERT INTO t VALUES (?)", row)
            except (OSError, ValueError, KeyError):
                continue  # not confirmed
            self.confirmed.append((row, index))
            self.written_by[name] = self.written_by.get(name, 0) + 1

    def check(self):
        """Every confirmed write is in the cluster, and no two share a Raft index: two nodes that
        accepted writes at the same time would have used the same indexes."""
        self.closing.set()
        for client in self.clients:
            client.join()
        wait(20, lambda: self.leader(), "a Leader")
        query = "/db/query?level=strong&q=SELECT+id+FROM+t"
        answer = json.loads(call(self.url(self.leader()), query))["results"][0]
        rows = {value[0] for value in answer.get("values", [])}
        lost = [row for row, _ in self.confirmed if row not in rows]
        assert self.confirmed, "no write was confirmed"
        assert not lost, f"{len(lost)} of {len(self.confirmed)} confirmed writes were lost"
        assert len({i for _, i in self.confirmed}) == len(self.confirmed), "two writes share a Raft index"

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
            for device in "eth0", "eth1":
                subprocess.run(["ip", "link", "del", f"{device}-{name}"], stderr=subprocess.DEVNULL)
        shutil.rmtree(self.dir)


def wait(seconds, condition, what, detail=lambda: ""):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if condition():
            return
        time.sleep(0.3)
    raise AssertionError(f"timed out waiting for {what}; now {detail()}")
