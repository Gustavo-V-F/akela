"""A path to the cloud that only the Location opens, with mutual TLS between the nodes (ADR-0003)."""

import os
import subprocess
import sys

from location import CLOUD, Location, LocationTest, ip, wait

TUNNEL = [sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "tunnel.py")]

# Run inside the Cloud Node's network: does this address accept a TLS connection with these files?
CONNECT = """
import socket, ssl, sys
address, ca, *pair = sys.argv[1:]
context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
context.load_verify_locations(ca)
if pair:
    context.load_cert_chain(*pair)
try:
    tls = context.wrap_socket(socket.create_connection((address, 4002), 5), server_hostname=address)
    tls.settimeout(3)
    tls.recv(1)
except TimeoutError:
    print("accepted")  # the node waits for a request
except ssl.SSLError as e:
    print("refused", e)
"""


class SeparateCloud(Location):
    """The Cloud Node is on another network, with no way to the Location's addresses but the tunnel:
    on its side, those addresses belong to the gateway."""

    def __init__(self, *machines, cloud=True):
        super().__init__(*machines, cloud=cloud)
        self.tunnels = {}
        self.openssl("-keyout", "ca.key", "-out", "ca.crt", "-subj", "/CN=ca")

    def openssl(self, *args):
        new = ["openssl", "req", "-x509", "-nodes", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256"]
        subprocess.run([*new, *args], cwd=self.dir, check=True, capture_output=True)

    def raft(self, name):
        return f"10.10.0.{self.address[name]}" if name == CLOUD else super().raft(name)

    def plug(self, name):
        super().plug(name)
        self.connect(name, "eth2", "internet", "10.10.0")
        self.openssl(
            *("-keyout", f"{name}.key", "-out", f"{name}.crt", "-subj", f"/CN={name}"),
            *("-CA", "ca.crt", "-CAkey", "ca.key"),
            *("-addext", f"subjectAltName=IP:{self.raft(name)}"),
            *("-addext", "extendedKeyUsage=serverAuth,clientAuth"),
        )
        if name == CLOUD:
            ip("link", "set", "eth0", "down", on=CLOUD)
            for machine in self.machines:
                ip("addr", "add", self.raft(machine), "dev", "lo", on=CLOUD)
            machines = [self.raft(machine) for machine in self.machines]
            self.tunnels[CLOUD] = self.tunnel(CLOUD, "gateway", self.raft(CLOUD), *machines)
            for machine in self.machines:
                self.open_tunnel(machine)

    def tunnel(self, name, *args):
        return subprocess.Popen(["nsenter", f"--net=/run/netns/{name}", *TUNNEL, *args])

    def open_tunnel(self, machine):
        self.tunnels[machine] = self.tunnel(machine, "machine", self.raft(CLOUD), self.raft(machine))

    def certificate(self, name):
        files = [self.file(f"{name}.crt"), self.file(f"{name}.key"), self.file("ca.crt")]
        flags = ["-node-cert", "-node-key", "-node-ca-cert"]
        return [x for pair in zip(flags, files) for x in pair] + ["-node-verify-client"]

    def file(self, name):
        return f"{self.dir}/{name}"

    def power_off(self, name):
        super().power_off(name)
        self.tunnels[name].kill()

    def power_on(self, name):
        super().power_on(name)
        if name != CLOUD and name in self.tunnels:
            self.open_tunnel(name)

    def connects(self, machine, *pair):
        """What a machine answers to a TLS connection from the Cloud Node's network."""
        pair = [self.file(name) for name in pair]
        command = [sys.executable, "-c", CONNECT, self.raft(machine), self.file("ca.crt"), *pair]
        enter = ["nsenter", f"--net=/run/netns/{CLOUD}"]
        return subprocess.run([*enter, *command], check=True, capture_output=True, text=True).stdout

    def close(self):
        for tunnel in self.tunnels.values():
            tunnel.kill()
            tunnel.wait()
        super().close()


class Path(LocationTest):
    Location = SeparateCloud

    def test_cloud_node_reaches_every_machine(self):
        place = self.settled("f1", "f2")
        place.writes_continue("f1", "f2", CLOUD)
        # As Leader, the Cloud Node must open connections to every machine.
        self.make_cloud_leader()
        place.writes_continue("f1", "f2", CLOUD)
        self.restore_cloud_manager()
        wait(20, lambda: place.leader() in place.machines, "a local Leader")
        place.writes_continue("f1", "f2", CLOUD)

    def test_first_machine_lost(self):
        place = self.settled("f1", "f2")
        place.power_off("f1")
        wait(30, lambda: place.leader() == "f2", "f2 to become Leader")
        place.writes_continue("f2", CLOUD)

    def test_second_machine_lost(self):
        place = self.settled("f1", "f2")
        place.power_off("f2")
        wait(30, lambda: place.leader() == "f1", "f1 to become Leader")
        place.writes_continue("f1", CLOUD)

    def test_mutual_tls(self):
        place = self.settled("f1", "f2")
        for machine in place.machines:
            self.assertIn("refused", place.connects(machine))
            self.assertIn("accepted", place.connects(machine, f"{CLOUD}.crt", f"{CLOUD}.key"))
