# Membership Manager

Roadmap 2.3 gate, Work Item WI-2026-12-10-002. A prototype of the Membership Manager, tested against rqlite v10.7.4 in `ci/membership/` by the OneDev job `membership`. Each machine is a real `rqlited` on its own simulated network, and clients write through every node during every test. The prototype is not product code.

## Results

| Subject | Result | Tests |
| --- | --- | --- |
| Who votes, with and without the internet | As RFC-0001 C-ODD-VOTERS and C-OFFLINE-OPERATION require, in every combination tested, with at most five voters | `test_voters.py` |
| Machines that leave, die and return | As RFC-0001 C-DEPARTURE requires | `test_machines.py` |
| Cloud Node becomes Leader | It hands leadership to a local voter without operator action | `test_machines.py` |
| Internet and network failures | Only a group with more than half of all registered voters accepts writes or changes voters; without one, every group refuses | `test_networks.py` |
| Path to the cloud | One tunnel per machine, opened by the machine, lets the Cloud Node reach every local voter, survives the loss of either of two machines and carries the nodes' mutual TLS unchanged | `test_path.py` |

After every test, no two nodes had accepted writes at the same time, every confirmed write was still there, no refused write had taken effect and voters had changed one at a time.

## Measurements

Build #339, 2026-12-11.

| Measure | Result |
| --- | --- |
| Demotion window, 2 fixed machines + Cloud Node | 4.6 to 5.1 s, median 4.7 s |
| Demotion window, 4 fixed machines + Cloud Node | 4.6 to 5.9 s, median 4.8 s |
| Write, both machines up, cloud next door | median 9 ms, 95% under 25 ms |
| Write, both machines up, cloud 100 ms away | median 8 ms, 95% under 27 ms |
| Write, one of two machines down, cloud 100 ms away | median 110 ms, 95% under 117 ms |

- **Demotion window:** the time after the internet drops during which the voters are still being reduced. With 2 machines, losing one in this time stops the Location; with 4, losing two does. The prototype waits 3 s before it considers the cloud lost; the rest is detection and demotion.
- **Cloud vote:** it costs nothing while the local machines have a majority by themselves. When they do not, each write takes one round trip to the cloud more.

## Findings

- **A write without an answer may still take effect.** Raft may commit a write after its sender got an error. RFC-0001 C-LEADER-AUTHORITY now keeps it pending until it is found or its technical key is cancelled. The tests do this: a few such writes turned out to have taken effect, and none of those reported as refused did.
- **A slow machine can cause an election.** rqlite's Leader steps down after 500 ms without contact with a majority (`-raft-leader-lease-timeout`). Once, on a busy CI server, a 523 ms pause stopped writes for about 2 s, with no other failure. Slower machines may need a longer timeout.

## Limits

- One test failed once for a cause that was not found: a removed machine, started right after its removal, showed as a voter. The test now waits 10 s before starting it and passed in all six runs since.
- The tunnel of the prototype does not authenticate the machine that opens it. The nodes' mutual TLS still protects the data, but the product's tunnel needs a certificate of its own.
- Power, cable and suspend are simulated, and every node runs on one Linux server. Real machines and the other operating systems are tested in roadmap 2.5.

## Gate result

The voting rules of RFC-0001 work on rqlite, and ADR-0003 (network path) and ADR-0004 (removal) stand. RFC-0001 changed on the way: C-LEADER-AUTHORITY and C-DEGRADED-MODE now define what happens to a write without an answer.
