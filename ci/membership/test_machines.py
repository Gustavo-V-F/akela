"""Machines that leave, die and return (WI-2026-12-10-002)."""

import time

from location import CLOUD, LocationTest, wait
from manager import PROMOTION, REMOVAL, Manager


class Machines(LocationTest):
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
        place.settles("f1")
        self.assertNotIn("f2", place.nodes())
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
        # Its manager starts later, or it would give leadership back before the test sees it.
        place.managers[-1].stopped.set()
        place.managers[-1].join()
        self.make_leader(CLOUD)
        place.managers.append(Manager(CLOUD, place.url(CLOUD), place.machines, place.leaving))
        place.managers[-1].start()
        wait(20, lambda: place.leader() in place.machines, "a local Leader")
        place.writes_continue()
