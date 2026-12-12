"""Manual procedures and reconciliation (roadmap 2.6, WI-2026-12-11-003). Feasibility test, not
product code: real rqlite nodes on loopback, one per machine.

Takeover: a Location of laptops whose primary laptop "p" is the sole voter, with two replicas.
Before "p" is suspended, "l2" is cut off, then "l1" too, so the primary alone holds the sale of
the last unit of item X ("the last unit" example), a changed buyer and twenty new buyers. A cut is a
cable unplugged: each node's Raft traffic passes through a proxy that can stop forwarding. A
stopped process would not do, because the kernel keeps what was sent to it and delivers it later.

Disaster: "p" and "l1" vote together with the Cloud Node, and both machines are destroyed.
"""

import json
import os
import shutil
import socket
import tempfile
import threading
import time
import unittest
import uuid

from recover import (
    SCHEMA,
    Node,
    Refused,
    applied,
    candidates,
    caught_up,
    disaster,
    execute,
    has_majority,
    hash_password,
    leader_of,
    must,
    nodes_of,
    query,
    reconcile,
    sale,
    take_over,
    wait,
)

PASSWORD = "manager password"
GENERATION = "SELECT value FROM setting WHERE name = 'generation'"


class Cable(threading.Thread):
    """Forwards the node's advertised Raft port to its real one while plugged."""

    def __init__(self, node):
        super().__init__(daemon=True)
        self.node, self.plugged, self.open = node, True, []
        self.server = socket.create_server(("127.0.0.1", node.adv))
        self.server.settimeout(0.2)
        self.closed = threading.Event()

    def run(self):
        while not self.closed.is_set():
            try:
                inbound, _ = self.server.accept()
            except OSError:
                continue
            if not self.plugged:
                inbound.close()
                continue
            try:
                outbound = socket.create_connection(("127.0.0.1", self.node.raft), timeout=2)
            except OSError:
                inbound.close()
                continue
            outbound.settimeout(None)
            self.open += [inbound, outbound]
            for a, b in (inbound, outbound), (outbound, inbound):
                threading.Thread(target=self.pump, args=(a, b), daemon=True).start()

    def pump(self, source, target):
        try:
            while data := source.recv(65536):
                target.sendall(data)
        except OSError:
            pass
        for s in source, target:
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def unplug(self):
        self.plugged = False
        for s in self.open:
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            s.close()
        self.open = []

    def plug(self):
        self.plugged = True

    def close(self):
        self.closed.set()
        self.unplug()
        self.server.close()
        self.join()


class Recovery(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.home, True)
        self.started = []

    def node(self, name, port):
        node = Node(name, port, self.home)
        node.cable = Cable(node)
        node.cable.start()
        self.addCleanup(node.cable.close)
        self.addCleanup(node.kill)
        self.started.append(node)
        return node

    def seed(self, leader, machines):
        must(execute(leader, [[s] for s in SCHEMA]))
        salt = os.urandom(16).hex()
        must(
            execute(
                leader,
                [
                    ["INSERT INTO setting VALUES ('generation', 'G1')"],
                    *[["INSERT INTO machine VALUES (?, ?, ?)", str(uuid.uuid4()), n, c] for n, c in machines],
                    ["INSERT INTO manager VALUES (?, ?, ?)", "manager", salt, hash_password(PASSWORD, salt)],
                    ["INSERT INTO item VALUES ('X', 1)"],
                    ["INSERT INTO item VALUES ('Y', 5)"],
                    ["INSERT INTO buyer VALUES ('B', '1')"],
                    *sale("S0", "Y", leader.name),
                ],
            )
        )

    def tearDown(self):
        if any(test is self for test, _ in self._outcome.result.failures + self._outcome.result.errors):
            for node in self.started:
                try:
                    with open(f"{self.home}/{node.name}.log") as log:
                        print(f"--- {node.name}", *log.readlines()[-30:], sep="\n", flush=True)
                except OSError:
                    pass


class Takeover(Recovery):
    def setUp(self):
        super().setUp()
        self.p, self.l1, self.l2 = self.node("p", 4101), self.node("l1", 4111), self.node("l2", 4121)
        self.reader = self.node("reader", 4191)
        self.p.start()
        wait(30, lambda: leader_of(self.p) == "p", "p to lead")
        self.seed(self.p, [("p", "M01"), ("l1", "M07"), ("l2", "M08")])
        for replica in self.l1, self.l2:
            replica.start(join=self.p, voter=False)
        wait(30, lambda: caught_up(self.l1, self.p) and caught_up(self.l2, self.p), "the replicas")
        self.l2.cable.unplug()
        must(execute(self.p, [["INSERT INTO buyer VALUES ('B0', '0')"]]))
        wait(30, lambda: caught_up(self.l1, self.p), "l1")
        self.l1.cable.unplug()
        # Only the primary has what follows.
        must(execute(self.p, sale("S1", "X", "p")))
        must(execute(self.p, [["UPDATE buyer SET phone = '2' WHERE id = 'B'"]]))
        must(execute(self.p, [["INSERT INTO buyer VALUES (?, ?)", f"B{i}", str(i)] for i in range(1, 21)]))

    def suspend_primary(self):
        self.p.suspend()
        wait(30, lambda: not has_majority([self.l1, self.l2]), "the majority to be gone")

    def take_over(self):
        self.suspend_primary()
        return take_over(self.l1, [self.l1, self.l2], "manager", PASSWORD)

    def reconcile(self, copy):
        self.p.resume()  # l1 stays unplugged, so the old primary cannot reach it
        return reconcile(self.p, copy, self.l1, self.reader)

    def test_takeover_refused_with_majority(self):
        with self.assertRaises(Refused):
            take_over(self.l1, [self.p, self.l1, self.l2], "manager", PASSWORD)
        self.assertFalse(os.path.exists(f"{self.l1.dir}.before-G1M07"))

    def test_takeover_refused_without_manager_credentials(self):
        self.suspend_primary()
        with self.assertRaises(Refused):
            take_over(self.l1, [self.l1, self.l2], "manager", "wrong password")
        self.assertFalse(os.path.exists(f"{self.l1.dir}.before-G1M07"))
        self.assertIsNone(self.l1.process.poll())

    def test_takeover_shows_applied_index_of_each_laptop(self):
        self.suspend_primary()
        shown = candidates([self.l1, self.l2])
        self.assertEqual(shown, {"l1": applied(self.l1), "l2": applied(self.l2)})
        self.assertGreater(shown["l1"], shown["l2"])

    def test_takeover_creates_new_cluster_that_accepts_writes(self):
        self.take_over()
        self.assertEqual(leader_of(self.l1), "l1")
        self.assertEqual(nodes_of(self.l1), {"l1"})
        must(execute(self.l1, sale("S2", "Y", "l1")))
        self.assertEqual(query(self.l1, "SELECT stock FROM item WHERE id = 'Y'"), [[3]])
        self.assertEqual(query(self.l1, "SELECT phone FROM buyer WHERE id = 'B0'"), [["0"]])

    def test_takeover_generation_is_previous_plus_machine_code(self):
        self.take_over()
        self.assertEqual(query(self.l1, GENERATION), [["G1M07"]])

    def test_takeover_moves_previous_data_aside(self):
        self.suspend_primary()
        before = set(os.listdir(self.l1.dir))
        take_over(self.l1, [self.l1, self.l2], "manager", PASSWORD)
        self.assertTrue(before)
        self.assertLessEqual(before, set(os.listdir(f"{self.l1.dir}.before-G1M07")))

    def test_old_primary_with_old_raft_state_refused(self):
        self.take_over()
        self.l1.cable.plug()
        self.p.resume()  # wakes up still leading the old cluster
        time.sleep(15)
        self.assertEqual(leader_of(self.l1), "l1")
        self.assertEqual(nodes_of(self.l1), {"l1"})
        must(execute(self.l1, [["INSERT INTO buyer VALUES ('N', 'n')"]]))
        self.assertEqual(query(self.l1, "SELECT id FROM sale WHERE id = 'S1'"), [])
        self.assertEqual(query(self.l1, GENERATION), [["G1M07"]])

    def test_old_replica_with_old_raft_state_refused(self):
        self.take_over()
        self.l1.cable.plug()
        self.l2.cable.plug()
        self.l2.stop()
        self.l2.start(join=self.l1, voter=False)
        time.sleep(15)
        self.assertEqual(leader_of(self.l1), "l1")
        self.assertEqual(nodes_of(self.l1), {"l1"})

    def test_node_joins_after_raft_state_reset(self):
        self.take_over()
        self.l1.cable.plug()
        self.l2.cable.plug()
        self.l2.stop()
        os.rename(self.l2.dir, f"{self.l2.dir}.before-G1M07")
        self.l2.start(join=self.l1, voter=False)
        wait(30, lambda: "l2" in nodes_of(self.l1), "l2 to join")
        wait(30, lambda: caught_up(self.l2, self.l1), "l2 to catch up")
        self.assertEqual(query(self.l2, GENERATION, level="none"), [["G1M07"]])

    def test_codes_after_takeover_carry_new_generation(self):
        self.take_over()
        must(execute(self.l1, sale("S2", "Y", "l1")))
        [[code]] = query(self.l1, "SELECT code FROM code WHERE record = 'S2'")
        self.assertEqual(code, "L03-G1M07-P000001")
        self.p.resume()
        old = {r[0] for r in query(self.p, "SELECT code FROM code", level="none")}
        self.assertNotIn(code, old)

    def test_last_unit_sold_only_on_old_primary_reconciled(self):
        copy = self.take_over()
        self.reconcile(copy)
        self.assertEqual(query(self.l1, "SELECT code FROM code WHERE record = 'S1'"), [["L03-G1-P000002"]])
        self.assertEqual(query(self.l1, "SELECT item FROM sale WHERE id = 'S1'"), [["X"]])
        self.assertEqual(query(self.l1, "SELECT stock FROM item WHERE id = 'X'"), [[0]])

    def test_record_changed_on_old_primary_reconciled(self):
        copy = self.take_over()
        self.reconcile(copy)
        self.assertEqual(query(self.l1, "SELECT phone FROM buyer WHERE id = 'B'"), [["2"]])

    def test_record_breaking_business_rule_goes_to_manager(self):
        copy = self.take_over()
        must(execute(self.l1, sale("S2", "X", "l1")))  # the same last unit, sold on the new side
        self.reconcile(copy)
        self.assertEqual(query(self.l1, "SELECT id FROM sale WHERE id = 'S1'"), [])
        self.assertEqual(query(self.l1, "SELECT stock FROM item WHERE id = 'X'"), [[0]])
        [[row, reason]] = query(self.l1, "SELECT row, reason FROM review WHERE tbl = 'sale'")
        self.assertEqual(json.loads(row)[0], "S1")
        self.assertIn("CHECK constraint failed", reason)

    def test_no_record_of_old_primary_lost(self):
        copy = self.take_over()
        must(execute(self.l1, sale("S2", "X", "l1")))
        must(execute(self.l1, [["UPDATE buyer SET phone = '3' WHERE id = 'B'"]]))
        self.reconcile(copy)
        review = {(t, json.loads(r)[0]) for t, r in query(self.l1, "SELECT tbl, row FROM review")}
        sales = {r[0] for r in query(self.l1, "SELECT id FROM sale")}
        buyers = dict(query(self.l1, "SELECT id, phone FROM buyer"))
        for [key] in query(self.p, "SELECT id FROM sale", level="none"):
            self.assertTrue(key in sales or ("sale", key) in review, key)
        for key, phone in query(self.p, "SELECT id, phone FROM buyer", level="none"):
            self.assertTrue(buyers.get(key) == phone or ("buyer", key) in review, key)
        self.assertEqual(review, {("sale", "S1"), ("buyer", "B")})


class Disaster(Recovery):
    def setUp(self):
        super().setUp()
        self.p, self.l1, self.cloud = self.node("p", 4101), self.node("l1", 4111), self.node("cloud", 4131)
        self.p.start()
        wait(30, lambda: leader_of(self.p) == "p", "p to lead")
        self.seed(self.p, [("p", "M01"), ("l1", "M07")])
        for node in self.l1, self.cloud:
            node.start(join=self.p)
        wait(30, lambda: caught_up(self.l1, self.p) and caught_up(self.cloud, self.p), "the voters")
        self.p.kill()
        self.l1.kill()
        wait(30, lambda: not has_majority([self.cloud]), "the majority to be gone")

    def test_new_cluster_from_cloud_node_copy(self):
        disaster(self.cloud, "G2")
        self.assertEqual(leader_of(self.cloud), "cloud")
        self.assertEqual(nodes_of(self.cloud), {"cloud"})
        self.assertEqual(query(self.cloud, GENERATION), [["G2"]])
        must(execute(self.cloud, sale("S2", "Y", "cloud")))
        self.assertEqual(query(self.cloud, "SELECT stock FROM item WHERE id = 'Y'"), [[3]])

    def test_nodes_of_destroyed_location_refused(self):
        disaster(self.cloud, "G2")
        self.p.start()  # both come back with the old cluster's state, a majority of its voters
        self.l1.start()
        try:
            wait(30, lambda: leader_of(self.p) in ("p", "l1"), "the old machines to elect")
            old = self.p if leader_of(self.p) == "p" else self.l1
            must(execute(old, [["INSERT INTO buyer VALUES ('OLD', 'old')"]]))
        except (AssertionError, OSError, ValueError) as e:
            print(f"[the old machines wrote nothing: {e}] ", end="", flush=True)
        time.sleep(15)
        self.assertEqual(leader_of(self.cloud), "cloud")
        self.assertEqual(nodes_of(self.cloud), {"cloud"})
        must(execute(self.cloud, [["INSERT INTO buyer VALUES ('N', 'n')"]]))
        self.assertEqual(query(self.cloud, "SELECT id FROM buyer WHERE id = 'OLD'"), [])
        self.assertEqual(query(self.cloud, GENERATION), [["G2"]])


if __name__ == "__main__":
    unittest.main(verbosity=2)
