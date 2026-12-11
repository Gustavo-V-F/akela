"""Membership Manager prototype (roadmap 2.3, WI-2026-12-10-002). Feasibility test, not product code.

One runs beside each node and talks only to that node. It acts only while the node is Leader, with
one change per round.
"""

import http.client
import json
import threading
import time
import urllib.request

CLOUD = "cloud"
CLOUD_LOSS = 3  # seconds without the cloud before shrinking
PROMOTION = 5  # seconds reachable before a node may vote
REMOVAL = 10  # seconds unreachable before a machine is removed
MAX_VOTERS = 5


def call(node_url, path, method="GET", body=None):
    """HTTP call to a node; raises OSError when it does not answer 200."""
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(node_url + path, data, {"Content-Type": "application/json"}, method=method)
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.read()
    except http.client.HTTPException as e:
        raise OSError(e) from e


def target(fixed, laptops, cloud):
    """Who should vote, given the usable machines in stability order and whether the cloud is there."""
    if cloud and len(fixed) + len(laptops) >= 2:
        local = fixed[: MAX_VOTERS - 1] if len(fixed) >= 2 else (fixed + laptops)[:2]
        return local[: len(local) // 2 * 2] + [CLOUD]
    primary = (fixed or laptops[:1])[:MAX_VOTERS]
    return primary if len(primary) % 2 else primary[:-1]


class Manager(threading.Thread):
    def __init__(self, name, url, machines, leaving):
        """machines: the Location's machine names in stability order, laptops starting with "l".
        leaving: the machines that gave notice of their departure."""
        super().__init__(daemon=True)
        self.node, self.url, self.machines, self.leaving = name, url, machines, leaving
        self.stopped = threading.Event()
        self.up, self.down = {}, {}  # when each node became reachable / unreachable

    def run(self):
        while not self.stopped.wait(0.3):
            try:
                self.round()
            except (OSError, ValueError, KeyError):
                pass  # the node is down, busy or not Leader any more: the next round reads the state again

    def round(self):
        if json.loads(call(self.url, "/status"))["store"]["raft"]["state"] != "Leader":
            self.up, self.down = {}, {}
            return
        nodes = {n["id"]: n for n in json.loads(call(self.url, "/nodes?ver=2&nonvoters&timeout=1s"))["nodes"]}
        now = time.monotonic()
        for name, n in nodes.items():
            (self.up if n["reachable"] else self.down).setdefault(name, now)
            (self.down if n["reachable"] else self.up).pop(name, None)
        voters = {name for name, n in nodes.items() if n["voter"]}

        if self.node == CLOUD:
            self.hand_over(m for m in self.machines if m in voters and nodes[m]["reachable"])
            return

        for name, since in self.down.items():
            if name != CLOUD and now - since > REMOVAL:
                call(self.url, "/remove", "DELETE", {"id": name})
                del self.down[name]
                return

        ready = lambda name: now - self.up.get(name, now) >= PROMOTION
        usable = [m for m in self.machines if m not in self.leaving and (m in voters or ready(m))]
        if CLOUD in voters:
            cloud = now - self.down.get(CLOUD, now) <= CLOUD_LOSS
        else:
            cloud = ready(CLOUD)
        wanted = target([m for m in usable if m[0] != "l"], [m for m in usable if m[0] == "l"], cloud)

        promote = [m for m in wanted if m not in voters]
        demote = [m for m in [CLOUD, *reversed(self.machines)] if m in voters and m not in wanted]
        demote.sort(key=lambda m: m not in self.leaving)
        for name in promote + demote if cloud else demote + promote:
            after = voters ^ {name}
            if 2 * sum(nodes[v]["reachable"] for v in after) <= len(after):
                continue  # this change would leave no majority
            if name == self.node:
                self.hand_over(m for m in wanted if m in voters and nodes[m]["reachable"])
            else:
                call(self.url, "/promote" if name in promote else "/demote", "POST", {"id": name})
            return

    def hand_over(self, candidates):
        for name in candidates:
            call(self.url, "/leader?wait", "POST", {"id": name})
            return


if __name__ == "__main__":  # the rules of RFC-0001, without nodes
    assert target(["f1"], [], True) == ["f1"]
    assert target(["f1", "f2", "f3"], [], True) == ["f1", "f2", CLOUD]
    assert target(["f1"], ["l1", "l2"], True) == ["f1", "l1", CLOUD]
    assert target(["f1", "f2", "f3", "f4"], ["l1"], False) == ["f1", "f2", "f3"]
    assert target([], ["l1", "l2"], False) == ["l1"]
