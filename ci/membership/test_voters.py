"""Who votes, with and without the internet (WI-2026-12-10-002)."""

import time
import unittest

from location import CLOUD, Location, set_up_network
from manager import CLOUD_LOSS


def setUpModule():
    set_up_network()


class Voters(unittest.TestCase):
    def location(self, *machines, cloud=True):
        self.place = Location(*machines, cloud=cloud)
        self.addCleanup(self.place.close)
        self.place.start()
        return self.place

    def tearDown(self):
        # After every test: no confirmed write was lost and no two nodes accepted writes at once.
        self.place.check()

    # --- with the internet ---

    def test_three_fixed_machines(self):
        place = self.location("f1", "f2", "f3")
        place.settles("f1", "f2", CLOUD)
        self.assertIn("f3", place.nodes())

    def test_six_fixed_machines(self):
        place = self.location("f1", "f2", "f3", "f4", "f5", "f6")
        place.settles("f1", "f2", "f3", "f4", CLOUD)
        self.assertLessEqual({"f5", "f6"}, set(place.nodes()))

    def test_one_fixed_machine_and_one_laptop(self):
        self.location("f1", "l1").settles("f1", "l1", CLOUD)

    def test_one_fixed_machine(self):
        place = self.location("f1")
        place.settles("f1")
        self.assertIn(CLOUD, place.nodes())

    def test_two_laptops(self):
        self.location("l1", "l2").settles("l1", "l2", CLOUD)

    def test_one_laptop(self):
        place = self.location("l1")
        place.settles("l1")
        self.assertIn(CLOUD, place.nodes())

    def test_new_fixed_machine_takes_the_laptops_vote(self):
        place = self.location("f1", "l1")
        place.settles("f1", "l1", CLOUD)
        place.add("f2")
        place.settles("f1", "f2", CLOUD)

    # --- without the internet ---

    def test_no_cloud_node(self):
        self.location("f1", "f2", "f3", "f4", cloud=False).settles("f1", "f2", "f3")

    def test_four_fixed_machines_offline(self):
        place = self.location("f1", "f2", "f3", "f4")
        place.settles("f1", "f2", "f3", "f4", CLOUD)
        place.internet(False)
        place.settles("f1", "f2", "f3")
        place.writes_continue()

    def test_one_fixed_machine_and_one_laptop_offline(self):
        place = self.location("f1", "l1")
        place.settles("f1", "l1", CLOUD)
        place.internet(False)
        place.settles("f1")
        place.writes_continue()

    def test_two_laptops_offline(self):
        place = self.location("l1", "l2")
        place.settles("l1", "l2", CLOUD)
        place.internet(False)
        place.settles("l1")
        place.writes_continue()

    def test_internet_returns(self):
        place = self.location("f1", "f2")
        place.settles("f1", "f2", CLOUD)
        place.internet(False)
        place.settles("f1")
        place.internet(True)
        place.settles("f1", "f2", CLOUD)

    def test_short_outage_changes_nothing(self):
        place = self.location("f1", "f2")
        place.settles("f1", "f2", CLOUD)
        place.internet(False)
        time.sleep(CLOUD_LOSS / 3)
        place.internet(True)
        place.settles("f1", "f2", CLOUD)


if __name__ == "__main__":
    unittest.main(verbosity=2)
