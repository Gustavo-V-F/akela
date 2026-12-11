"""Business rules without transactions (roadmap 2.4, WI-2026-12-11-001). Feasibility test, not product
code: many clients write through the three nodes of a real rqlite cluster at the same time.

Every rule is a constraint, so breaking it is an error, and rqlite undoes the whole batch on an error.
"""

import http.client
import json
import re
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor

CLIENTS = 30

SCHEMA = [
    "CREATE TABLE item (id TEXT PRIMARY KEY, stock INTEGER NOT NULL CHECK (stock >= 0))",
    "CREATE TABLE code (record TEXT PRIMARY KEY, type TEXT NOT NULL, seq INTEGER NOT NULL,"
    " code TEXT NOT NULL UNIQUE, UNIQUE (type, seq))",
    "CREATE TABLE fiscal (record TEXT PRIMARY KEY, series INTEGER NOT NULL, number INTEGER NOT NULL,"
    " UNIQUE (series, number))",
    "CREATE TABLE buyer (id TEXT PRIMARY KEY, document TEXT UNIQUE)",
]

# The next readable code of a type. A second write with the same record is an error.
CODE = (
    "INSERT INTO code SELECT ?, type, seq, 'L03-G1-' || type || printf('%06d', seq) FROM"
    " (SELECT ? AS type, 1 + COALESCE((SELECT MAX(seq) FROM code WHERE type = ?), 0) AS seq)"
)
NUMBER = (
    "INSERT INTO fiscal SELECT ?, ?, 1 + COALESCE((SELECT MAX(number) FROM fiscal WHERE series = ?), 0)"
)
TAKE = "UPDATE item SET stock = stock - 1 WHERE id = ?"
BUYER = "INSERT INTO buyer VALUES (?, ?)"


def code(key, kind):
    return [CODE, key, kind, kind]


def number(key, series):
    return [NUMBER, key, series, series]


def sale(key, *items):
    return [code(key, "P"), *([TAKE, item] for item in items), number(key, 1)]


def buyer(key, document):
    return [code(key, "C"), [BUYER, key, document]]


class Cluster:
    def __init__(self):
        self.dir = tempfile.mkdtemp()
        self.nodes = []
        for n in range(3):
            join = ["-join", "127.0.0.1:4002"] if n else []
            with open(f"{self.dir}/{n}.log", "w") as log:
                self.nodes.append(
                    subprocess.Popen(
                        ["rqlited", "-node-id", f"n{n}", "-http-addr", f"127.0.0.1:{4001 + 2 * n}"]
                        + ["-raft-addr", f"127.0.0.1:{4002 + 2 * n}", *join, f"{self.dir}/{n}"],
                        stdout=log,
                        stderr=log,
                    )
                )
            self.wait(lambda: self.status(0)["leader"]["node_id"] == "n0" and len(self.status(0)["nodes"]) > n)

    def wait(self, condition):
        for _ in range(100):
            try:
                if condition():
                    return
            except (OSError, ValueError, KeyError):
                pass
            time.sleep(0.3)
        raise AssertionError("the cluster did not form")

    def post(self, node, path, body):
        url = f"http://127.0.0.1:{4001 + 2 * node}{path}"
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(url, data, {"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return json.loads(response.read())
        except http.client.HTTPException as e:
            raise OSError(e) from e

    def status(self, node):
        return self.post(node, "/status", None)["store"]

    def write(self, node, statements):
        """Runs an atomic batch. Returns "" if it took effect, or the rule it would break. Without an
        answer, sends it again, with the same technical key, to the next node."""
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            try:
                answer = self.post(node, "/db/execute?transaction", statements)
                errors = [r["error"] for r in answer.get("results", []) if "error" in r]
                if answer.get("results") and not errors:
                    return ""
                broken = [e for e in errors if "constraint failed" in e]
                if broken:
                    return broken[0]
            except (OSError, ValueError):
                pass
            time.sleep(0.2)
            node = (node + 1) % 3
        raise AssertionError("no answer for a minute")

    def rows(self, sql, node=0):
        answer = self.post(node, "/db/query?level=strong", [sql])["results"][0]
        return [tuple(row) for row in answer.get("values", [])]

    def reset(self):
        for table in "item", "code", "fiscal", "buyer":
            self.write(0, [f"DROP TABLE IF EXISTS {table}"])
        assert self.write(0, SCHEMA) == ""

    def close(self):
        for node in self.nodes:
            node.kill()
            node.wait()
        shutil.rmtree(self.dir)


def at_once(client):
    """Runs client(0), client(1)... at the same moment and returns what each answered."""
    start = threading.Barrier(CLIENTS)

    def run(n):
        start.wait()
        return client(n)

    with ThreadPoolExecutor(CLIENTS) as pool:
        return list(pool.map(run, range(CLIENTS)))


def new():
    return str(uuid.uuid4())


class Rules(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cluster = Cluster()
        cls.addClassCleanup(cls.cluster.close)

    def setUp(self):
        self.cluster.reset()

    def stock(self, item, units):
        self.cluster.write(0, [["INSERT INTO item VALUES (?, ?)", item, units]])

    def sequence(self, sql):
        return sorted(value for value, in self.cluster.rows(sql))

    # --- stock ---

    def test_read_then_write_would_sell_twice(self):
        """Control: without the rule, these clients do sell the same unit twice."""
        self.stock("a", 1)
        read = threading.Barrier(CLIENTS)

        def client(n):
            free = self.cluster.rows("SELECT stock FROM item WHERE id = 'a'", n % 3)[0][0]
            read.wait()
            return free and self.cluster.write(n % 3, [["UPDATE item SET stock = ?", free - 1]]) == ""

        self.assertGreater(sum(at_once(client)), 1)

    def test_last_unit(self):
        for round in range(10):
            item = f"item{round}"
            self.stock(item, 1)
            answers = at_once(lambda n: self.cluster.write(n % 3, sale(new(), item)))
            self.assertEqual(answers.count(""), 1)
            self.assertEqual(self.cluster.rows(f"SELECT stock FROM item WHERE id = '{item}'"), [(0,)])

    def test_sale_without_all_the_items(self):
        self.stock("a", 100)
        self.stock("b", 0)
        answers = at_once(lambda n: self.cluster.write(n % 3, sale(new(), "a", "b")))
        self.assertNotIn("", answers)
        self.assertEqual(self.cluster.rows("SELECT stock FROM item WHERE id = 'a'"), [(100,)])
        self.assertEqual(self.cluster.rows("SELECT * FROM code"), [])
        self.assertEqual(self.cluster.rows("SELECT * FROM fiscal"), [])

    # --- codes and numbers ---

    def test_order_codes(self):
        at_once(lambda n: [self.cluster.write(n % 3, [code(new(), "P")]) for _ in range(10)])
        total = CLIENTS * 10
        self.assertEqual(self.sequence("SELECT seq FROM code"), list(range(1, total + 1)))
        codes = self.sequence("SELECT code FROM code")
        self.assertEqual(len(set(codes)), total)
        self.assertTrue(all(re.fullmatch(r"L03-G1-P\d{6}", c) for c in codes))

    def test_each_type_has_its_own_codes(self):
        at_once(lambda n: [self.cluster.write(n % 3, [code(new(), "PC"[n % 2])]) for _ in range(10)])
        for kind in "PC":
            seqs = self.sequence(f"SELECT seq FROM code WHERE type = '{kind}'")
            self.assertEqual(seqs, list(range(1, CLIENTS * 5 + 1)))

    def test_fiscal_numbers(self):
        at_once(lambda n: [self.cluster.write(n % 3, [number(new(), 1)]) for _ in range(10)])
        numbers = self.sequence("SELECT number FROM fiscal")
        self.assertEqual(numbers, list(range(1, CLIENTS * 10 + 1)))

    def test_each_series_has_its_own_numbers(self):
        at_once(lambda n: [self.cluster.write(n % 3, [number(new(), 1 + n % 2)]) for _ in range(10)])
        for series in 1, 2:
            numbers = self.sequence(f"SELECT number FROM fiscal WHERE series = {series}")
            self.assertEqual(numbers, list(range(1, CLIENTS * 5 + 1)))

    # --- CPF and CNPJ ---

    def test_same_document(self):
        for document in "cpf:52998224725", "cnpj:12ABC34501DE35":
            with self.subTest(document):
                answers = at_once(lambda n: self.cluster.write(n % 3, buyer(new(), document)))
                self.assertEqual(answers.count(""), 1)

    def test_no_document(self):
        answers = at_once(lambda n: self.cluster.write(n % 3, buyer(new(), None)))
        self.assertEqual(set(answers), {""})

    # --- failures ---

    def test_same_write_again(self):
        self.stock("a", 10)
        key = new()
        answers = at_once(lambda n: self.cluster.write(n % 3, sale(key, "a")))
        self.assertEqual(answers.count(""), 1)
        self.assertEqual(set(answers), {"", "UNIQUE constraint failed: code.record"})
        self.assertEqual(self.cluster.rows("SELECT stock FROM item"), [(9,)])
        self.assertEqual(self.sequence("SELECT seq FROM code"), [1])
        self.assertEqual(self.sequence("SELECT number FROM fiscal"), [1])

    def test_the_leader_dies(self):
        """The last test to run: a node stays dead."""
        units = 200
        self.stock("a", units)
        sold, registered = [], []
        documents = [f"cpf:{n}" for n in range(100)]

        def client(n):
            open_documents = list(documents)
            while True:
                key = new()
                answer = self.cluster.write(n % 3, sale(key, "a"))
                if "CHECK" in answer:
                    return
                sold.append(key)  # took effect now or in an earlier try of the same write
                if open_documents:
                    key, document = new(), open_documents.pop(0)
                    answer = self.cluster.write(n % 3, buyer(key, document))
                    if "buyer.document" not in answer:
                        registered.append(document)

        def kill():
            while len(sold) < units / 4:
                time.sleep(0.01)
            leader = self.cluster.status(0)["leader"]["node_id"]
            self.cluster.nodes[int(leader[1])].kill()

        killer = threading.Thread(target=kill)
        killer.start()
        at_once(client)
        killer.join()
        alive = next(n for n, node in enumerate(self.cluster.nodes) if node.poll() is None)
        rows = lambda sql: sorted(v for v, in self.cluster.rows(sql, alive))
        self.assertIn(False, [node.poll() is None for node in self.cluster.nodes])
        self.assertEqual(rows("SELECT stock FROM item"), [0])
        self.assertEqual(rows("SELECT record FROM code WHERE type = 'P'"), sorted(sold))
        self.assertEqual(rows("SELECT seq FROM code WHERE type = 'P'"), list(range(1, units + 1)))
        self.assertEqual(rows("SELECT number FROM fiscal"), list(range(1, units + 1)))
        self.assertEqual(rows("SELECT document FROM buyer"), sorted(registered))
        self.assertEqual(len(registered), len(set(registered)))


if __name__ == "__main__":
    unittest.main(verbosity=2)
