"""Machines and networks that fail (WI-2026-12-10-002)."""

import time

from location import CLOUD, LocationTest, call, wait
from manager import PROMOTION, REMOVAL


class Failures(LocationTest):
    def settled(self, *machines):
        """A Location whose machines all vote, together with the Cloud Node."""
        place = self.location(*machines)
        place.settles(*machines, CLOUD)
        return place

    def make_leader(self, name):
        if self.place.leader() != name:
            call(self.place.url(self.place.leader()), "/leader?wait", "POST", {"id": name})
        wait(10, lambda: self.place.leader() == name, f"{name} to become Leader")

    # --- a machine leaves ---

    def test_laptop_gives_notice(self):
        place = self.settled("f1", "l1")
        self.make_leader("l1")
        place.leaving.add("l1")
        wait(10, lambda: "l1" not in place.voters() and place.leader() == "f1", "l1 to be demoted")
        place.power_off("l1")
        place.settles("f1")
        place.writes_continue("f1")

    def test_machine_disappears(self):
        place = self.settled("f1", "f2")
        gone = time.monotonic()
        place.power_off("f2")
        wait(60, lambda: "f1" in place.nodes() and "f2" not in place.nodes(), "f2 to be removed")
        self.assertGreaterEqual(time.monotonic() - gone, REMOVAL)
        place.settles("f1")

    def test_short_absence_changes_nothing(self):
        place = self.settled("f1", "f2")
        self.make_leader("f1")
        changes = len(place.history)
        place.power_off("f2")
        time.sleep(REMOVAL / 3)
        place.power_on("f2")
        place.settles("f1", "f2", CLOUD)
        self.assertTrue(all(v == {"f1", "f2", CLOUD} for v, _ in place.history[changes:]))

    def test_cloud_node_is_never_removed(self):
        place = self.settled("f1", "f2")
        place.internet(False)
        place.settles("f1")
        time.sleep(REMOVAL * 2)
        self.assertIn(CLOUD, place.nodes())

    # --- a machine returns ---

    def test_removed_machine_returns_as_replica(self):
        place = self.settled("f1", "f2")
        place.power_off("f2")
        wait(60, lambda: "f1" in place.nodes() and "f2" not in place.nodes(), "f2 to be removed")
        place.power_on("f2")
        wait(30, lambda: "f2" in place.nodes(), "f2 to rejoin")
        self.assertFalse(place.nodes()["f2"])
        place.settles("f1", "f2", CLOUD)

    def test_no_vote_before_the_promotion_delay(self):
        place = self.location("f1")
        place.add("f2")
        time.sleep(PROMOTION / 2)
        place.power_off("f2")
        time.sleep(PROMOTION / 2)
        back = time.monotonic()
        place.power_on("f2")
        wait(60, lambda: "f2" in place.voters(), "f2 to vote")
        self.assertGreaterEqual(time.monotonic() - back, PROMOTION)

    def test_dead_voter_returns_as_follower(self):
        place = self.settled("f1", "f2")
        self.make_leader("f1")
        place.power_off("f1")
        wait(30, lambda: place.leader() == "f2", "f2 to become Leader")
        place.power_on("f1")
        place.settles("f1", "f2", CLOUD)
        self.assertEqual(place.leader(), "f2")
        place.writes_continue()

    # --- failures and leadership ---

    def test_voter_dies(self):
        place = self.settled("f1", "f2")
        self.make_leader("f1")
        place.power_off("f1")
        wait(30, lambda: place.leader() == "f2", "f2 to become Leader")
        place.writes_continue("f2")

    def test_cloud_node_becomes_leader(self):
        place = self.settled("f1", "f2")
        call(place.url(place.leader()), "/leader?wait", "POST", {"id": CLOUD})
        wait(20, lambda: any(leader == CLOUD for _, leader in place.history), "the Cloud Node to lead")
        wait(20, lambda: place.leader() in place.machines, "a local Leader")
        place.writes_continue()

    def test_internet_and_laptop_fail_and_the_internet_returns(self):
        place = self.settled("f1", "l1")
        place.internet(False)
        place.power_off("l1")
        place.refuses("f1", "l1", CLOUD)
        place.internet(True)
        place.writes_continue("f1")

    def test_internet_and_laptop_fail_and_the_laptop_returns(self):
        place = self.settled("f1", "l1")
        place.internet(False)
        place.power_off("l1")
        place.refuses("f1", "l1", CLOUD)
        place.power_on("l1")
        place.writes_continue("f1")

    def test_sole_voter_disappears_offline(self):
        place = self.settled("f1", "f2")
        place.internet(False)
        place.settles("f1")
        place.power_off("f1")
        place.refuses("f1", "f2", CLOUD)
        place.power_on("f1")  # for the final check

    def test_cloud_node_alone(self):
        place = self.settled("f1", "f2")
        place.internet(False)
        place.refuses(CLOUD)

    # --- bad networks ---

    def test_two_groups(self):
        place = self.settled("f1", "f2", "f3", "f4")
        place.split(["f1", "f2", CLOUD], ["f3", "f4"])
        place.refuses("f3", "f4")
        place.writes_continue("f1", "f2")

    def test_three_groups(self):
        place = self.settled("f1", "f2", "f3", "f4")
        place.split(["f1", "f2"], ["f3", "f4"], [CLOUD])
        place.refuses("f1", "f2", "f3", "f4", CLOUD)
        place.split()
        place.settles("f1", "f2", "f3", "f4", CLOUD)
        place.writes_continue()

    def test_smaller_group_cannot_change_voters(self):
        place = self.settled("f1", "f2", "f3", "f4")
        self.make_leader("f3")
        place.split(["f1", "f2", CLOUD], ["f3", "f4"])
        for path, method in ("/demote", "POST"), ("/remove", "DELETE"):
            with self.assertRaises(OSError):
                call(place.url("f3"), path, method, {"id": "f1"})
        wait(30, lambda: place.leader() in ("f1", "f2"), "a Leader in the larger group")
        self.assertLessEqual({"f1", "f2", CLOUD}, place.voters())

    def test_slow_internet(self):
        place = self.settled("f1", "f2")
        place.slow_internet()
        changes = len(place.history)
        time.sleep(30)
        self.assertTrue(all(leader in place.machines for _, leader in place.history[changes:]))
        place.writes_continue("f1", "f2")
