"""What the Cloud Node's vote costs (WI-2026-12-10-002). Prints the numbers; the delays of this
prototype's own timeouts, such as CLOUD_LOSS, are part of them."""

import statistics
import time
import uuid

from location import CLOUD, LocationTest, wait


class Measurements(LocationTest):
    def demotion_window(self, machines, voters):
        """Seconds from the loss of the internet until only the offline voters vote."""
        place = self.settled(*machines)
        seconds = []
        for _ in range(5):
            start = time.monotonic()
            place.internet(False)
            while place.voters() != set(voters):
                time.sleep(0.05)
                self.assertLess(time.monotonic() - start, 60)
            seconds.append(time.monotonic() - start)
            place.internet(True)
            wait(60, lambda: place.voters() == {*machines, CLOUD}, "the voters to be restored")
        print(
            f"\ndemotion window with {len(machines)} fixed machines: "
            f"{min(seconds):.1f} to {max(seconds):.1f} s, median {statistics.median(seconds):.1f} s",
            flush=True,
        )

    def test_demotion_window_with_two_machines(self):
        self.demotion_window(["f1", "f2"], ["f1"])

    def test_demotion_window_with_four_machines(self):
        self.demotion_window(["f1", "f2", "f3", "f4"], ["f1", "f2", "f3"])

    def write_latency(self, what):
        """Milliseconds of one write after another on the Leader, for 5 seconds."""
        milliseconds = []
        end = time.monotonic() + 5
        while time.monotonic() < end:
            start = time.monotonic()
            self.place.write("f1", "INSERT INTO t VALUES (?)", str(uuid.uuid4()))
            milliseconds.append(1000 * (time.monotonic() - start))
        p95 = statistics.quantiles(milliseconds, n=20)[-1]
        print(
            f"\nwrite latency {what}: median {statistics.median(milliseconds):.0f} ms, "
            f"95% under {p95:.0f} ms, {len(milliseconds)} writes",
            flush=True,
        )

    def test_write_latency(self):
        place = self.settled("f1", "f2")
        self.make_leader("f1")
        place.closing.set()  # no other client writes meanwhile
        time.sleep(1)
        self.write_latency("with both machines up, cloud next door")
        place.slow_internet("50ms", "0%")
        time.sleep(1)
        self.write_latency("with both machines up, cloud 100 ms away")
        place.power_off("f2")
        time.sleep(2)
        self.write_latency("with one machine down, cloud 100 ms away")
        self.assertEqual(place.leader(), "f1")
        self.assertEqual(place.voters(), {"f1", "f2", CLOUD})
