"""Prototype of "Take over as primary", Location disaster and reconciliation (roadmap 2.6,
WI-2026-12-11-003). Feasibility code, not product code. It talks to rqlite only through its HTTP API.
"""

import hashlib
import http.client
import json
import os
import shutil
import signal
import subprocess
import time
import urllib.request
import uuid

SCHEMA = [
    "CREATE TABLE setting (name TEXT PRIMARY KEY, value TEXT NOT NULL)",
    "CREATE TABLE machine (id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE, code TEXT NOT NULL UNIQUE)",
    "CREATE TABLE manager (name TEXT PRIMARY KEY, salt TEXT NOT NULL, hash TEXT NOT NULL)",
    "CREATE TABLE item (id TEXT PRIMARY KEY, stock INTEGER NOT NULL CHECK (stock >= 0))",
    "CREATE TABLE code (record TEXT PRIMARY KEY, generation TEXT NOT NULL, type TEXT NOT NULL,"
    " seq INTEGER NOT NULL, code TEXT NOT NULL UNIQUE, UNIQUE (generation, type, seq))",
    "CREATE TABLE sale (id TEXT PRIMARY KEY, item TEXT NOT NULL, machine TEXT NOT NULL)",
    "CREATE TABLE buyer (id TEXT PRIMARY KEY, phone TEXT NOT NULL)",
    # Records reconciliation could not apply, shown to a manager.
    "CREATE TABLE review (id TEXT PRIMARY KEY, tbl TEXT NOT NULL, row TEXT NOT NULL, reason TEXT NOT NULL)",
]

# The next readable code of a type, in the generation in force.
CODE = (
    "INSERT INTO code SELECT ?, g, ?, s, 'L03-' || g || '-' || ? || printf('%06d', s) FROM"
    " (SELECT g, 1 + COALESCE((SELECT MAX(seq) FROM code WHERE generation = g AND type = ?), 0) AS s"
    " FROM (SELECT value AS g FROM setting WHERE name = 'generation'))"
)
TAKE = "UPDATE item SET stock = stock - 1 WHERE id = ?"


def sale(key, item, machine):
    return [[CODE, key, "P", "P", "P"], ["INSERT INTO sale VALUES (?, ?, ?)", key, item, machine], [TAKE, item]]


class Refused(Exception):
    pass


class Node:
    """One rqlited on loopback: HTTP on `port`, Raft on `port + 1`. The other nodes reach its Raft port
    through `port + 2`, where the tests may put a cable they can unplug."""

    def __init__(self, name, port, home):
        self.name, self.http, self.raft, self.adv, self.home = name, port, port + 1, port + 2, home
        self.dir = f"{home}/{name}"
        self.url = f"http://127.0.0.1:{port}"
        self.process = None

    def start(self, join=None, voter=True):
        flags = ["-join", f"127.0.0.1:{join.adv}"] + ([] if voter else ["-raft-non-voter"]) if join else []
        with open(f"{self.home}/{self.name}.log", "a") as log:
            self.process = subprocess.Popen(
                ["rqlited", "-node-id", self.name, "-http-addr", f"127.0.0.1:{self.http}"]
                + ["-raft-addr", f"127.0.0.1:{self.raft}", "-raft-adv-addr", f"127.0.0.1:{self.adv}"]
                + [*flags, self.dir],
                stdout=log,
                stderr=log,
            )

    def stop(self):
        self.process.terminate()
        try:
            self.process.wait(20)
        except subprocess.TimeoutExpired:
            self.kill()

    def kill(self):
        if self.process:
            self.process.kill()
            self.process.wait()

    def suspend(self):
        self.process.send_signal(signal.SIGSTOP)

    def resume(self):
        self.process.send_signal(signal.SIGCONT)


def call(node, path, body=None, raw=None, timeout=5):
    data = raw if raw is not None else None if body is None else json.dumps(body).encode()
    kind = "application/octet-stream" if raw is not None else "application/json"
    request = urllib.request.Request(node.url + path, data, {"Content-Type": kind})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.read()
    except http.client.HTTPException as e:
        raise OSError(e) from e


def status(node):
    return json.loads(call(node, "/status"))["store"]


def leader_of(node):
    """The Leader this node sees, "" for none, None if the node does not answer."""
    try:
        return status(node)["leader"]["node_id"]
    except (OSError, ValueError, KeyError):
        return None


def applied(node):
    return int(status(node)["raft"]["applied_index"])


def caught_up(node, leader):
    return applied(node) >= int(status(leader)["raft"]["commit_index"])


def nodes_of(node):
    return {n["id"] for n in json.loads(call(node, "/nodes?nonvoters&ver=2"))["nodes"]}


def query(node, sql, *args, level="strong", timeout=5):
    answer = json.loads(call(node, f"/db/query?level={level}", [[sql, *args]], timeout=timeout))
    if answer.get("error") or not answer.get("results"):
        raise ValueError(answer)
    result = answer["results"][0]
    if "error" in result:
        raise ValueError(result["error"])
    return result.get("values", [])


def execute(node, statements):
    """Runs the statements as one atomic batch and returns rqlite's results."""
    return json.loads(call(node, "/db/execute?transaction", statements, timeout=10))["results"]


def must(results):
    errors = [r["error"] for r in results if "error" in r]
    if errors:
        raise ValueError(errors)
    return results


def wait(seconds, condition, what):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            if condition():
                return
        except (OSError, ValueError, KeyError):
            pass
        time.sleep(0.3)
    raise AssertionError(f"timed out waiting for {what}")


def hash_password(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 100_000).hex()


def has_majority(nodes):
    """Some node completes a read that only a Leader with a majority can serve."""
    for node in nodes:
        try:
            query(node, "SELECT 1", timeout=3)
            return True
        except (OSError, ValueError):
            pass
    return False


def candidates(nodes):
    """The applied index of each reachable laptop, shown before the manager confirms."""
    shown = {}
    for node in nodes:
        try:
            shown[node.name] = applied(node)
        except (OSError, ValueError, KeyError):
            pass
    return shown


def rebuild(node, generation, port):
    """Turns the node into a new single-node cluster from a copy of its own data, on the new
    generation's Raft port. Returns the copy."""
    copy = call(node, "/db/backup?noleader", timeout=30)
    if not copy.startswith(b"SQLite format 3"):
        raise ValueError("the backup is not a SQLite file")
    path = f"{node.home}/{node.name}-copy-{generation}.db"
    with open(path, "wb") as f:
        f.write(copy)
    node.stop()
    os.rename(node.dir, f"{node.dir}.before-{generation}")  # moved aside, never deleted
    node.raft = node.adv = port
    node.start()
    wait(30, lambda: leader_of(node) == node.name, f"{node.name} to lead its new cluster")
    call(node, "/boot", raw=copy, timeout=60)
    must(execute(node, [["UPDATE setting SET value = ? WHERE name = 'generation'", generation]]))
    return path


def take_over(laptop, reachable, manager, password, port):
    if has_majority(reachable):
        raise Refused("the Location Cluster has a majority")
    rows = query(laptop, "SELECT salt, hash FROM manager WHERE name = ?", manager, level="none")
    if not rows or hash_password(password, rows[0][0]) != rows[0][1]:
        raise Refused("wrong manager credentials")
    [[previous]] = query(laptop, "SELECT value FROM setting WHERE name = 'generation'", level="none")
    [[code]] = query(laptop, "SELECT code FROM machine WHERE name = ?", laptop.name, level="none")
    return rebuild(laptop, previous + code, port)


def disaster(cloud, generation, port):
    """The Cloud Node's copy becomes a new cluster in the cloud, with the generation the Central
    Registry issued."""
    return rebuild(cloud, generation, port)


def rejoin(node, leader, port):
    """What the agent does before joining a cluster: if its data belongs to another generation, it
    moves that data aside first. Then it joins as a replica on the generation's Raft port."""
    [[current]] = query(leader, "SELECT value FROM setting WHERE name = 'generation'")
    mine = query(node, "SELECT value FROM setting WHERE name = 'generation'", level="none")
    node.stop()
    if mine != [[current]]:
        os.rename(node.dir, f"{node.dir}.before-{current}")
    node.raft = node.adv = port
    node.start(join=leader, voter=False)


SALES = (
    "SELECT s.id, s.item, s.machine, c.generation, c.type, c.seq, c.code"
    " FROM sale s JOIN code c ON c.record = s.id"
)


def reconcile(old, copy, new, reader):
    """Applies to the new cluster every record created or changed on the old primary after the copy.
    A sale is replayed as the same atomic batch, keeping its readable code; a changed buyer is
    updated only if the new cluster still holds the copy's value. Whatever cannot be applied goes to
    review. Returns (applied, sent to review)."""
    reader.start()
    wait(30, lambda: leader_of(reader) == reader.name, "the reader to start")
    with open(copy, "rb") as f:
        call(reader, "/boot", raw=f.read(), timeout=60)
    base_sales = {r[0] for r in query(reader, "SELECT id FROM sale")}
    base_buyers = dict(query(reader, "SELECT id, phone FROM buyer"))
    reader.kill()
    shutil.rmtree(reader.dir)  # a throwaway copy
    new_sales = {r[0] for r in query(new, "SELECT id FROM sale")}
    new_buyers = dict(query(new, "SELECT id, phone FROM buyer"))
    applied = review = 0

    def to_review(table, row, reason):
        nonlocal review
        record = ["INSERT INTO review VALUES (?, ?, ?, ?)", str(uuid.uuid4()), table, json.dumps(row), reason]
        must(execute(new, [record]))
        review += 1

    for row in query(old, SALES, level="none"):
        key, item, machine, generation, kind, seq, code = row
        if key in base_sales or key in new_sales:
            continue
        results = execute(
            new,
            [
                ["INSERT INTO code VALUES (?, ?, ?, ?, ?)", key, generation, kind, seq, code],
                ["INSERT INTO sale VALUES (?, ?, ?)", key, item, machine],
                [TAKE, item],
            ],
        )
        errors = [r["error"] for r in results if "error" in r]
        if errors:
            to_review("sale", row, errors[0])
        else:
            applied += 1

    for key, phone in query(old, "SELECT id, phone FROM buyer", level="none"):
        if key not in base_buyers:
            if key in new_buyers:
                continue
            statement = ["INSERT INTO buyer VALUES (?, ?)", key, phone]
        elif phone != base_buyers[key]:
            if new_buyers.get(key) == phone:
                continue
            statement = ["UPDATE buyer SET phone = ? WHERE id = ? AND phone = ?", phone, key, base_buyers[key]]
        else:
            continue
        [result] = execute(new, [statement])
        if "error" in result or not result.get("rows_affected"):
            to_review("buyer", [key, phone], result.get("error", "changed on both sides"))
        else:
            applied += 1
    return applied, review
