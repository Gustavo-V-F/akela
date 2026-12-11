"""Networks that fail, alone or together with a machine (WI-2026-12-10-002)."""

import time

from location import CLOUD, LocationTest, call, wait


class Networks(LocationTest):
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
        place = self.location("f1", "f2", "f3", "f4", "f5")
        place.settles("f1", "f2", "f3", "f4", CLOUD)
        self.make_leader("f3")
        place.split(["f1", "f2", CLOUD], ["f3", "f4", "f5"])
        for path, method, name in (
            ("/promote", "POST", "f5"),
            ("/demote", "POST", "f1"),
            ("/remove", "DELETE", "f1"),
        ):
            with self.assertRaises(OSError):
                call(place.url("f3"), path, method, {"id": name})
        wait(30, lambda: place.leader() in ("f1", "f2"), "a Leader in the larger group")
        self.assertLessEqual({"f1", "f2", CLOUD}, place.voters())
        self.assertNotIn("f5", place.voters())

    def test_slow_internet(self):
        place = self.settled("f1", "f2")
        place.slow_internet("150ms", "10%")
        changes = len(place.history)
        time.sleep(30)
        self.assertTrue(all(leader in place.machines for _, leader in place.history[changes:]))
        place.writes_continue("f1", "f2")
