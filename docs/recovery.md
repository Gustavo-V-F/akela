# Manual procedures and reconciliation

Roadmap 2.6, Work Item WI-2026-12-11-003. A throwaway prototype of "Take over as primary", Location disaster and reconciliation in `ci/recovery/`, run on OneDev against real rqlite v10.7.4 nodes on loopback. The prototype is not product code.

## Results

| Subject | Result | Tests |
| --- | --- | --- |
| Conditions for taking over | Refused while the Location Cluster has a majority and without a manager's credentials; before confirmation, the applied index of each reachable laptop is shown | `ci/recovery` |
| Taking over | A new single-node cluster from a copy of the chosen laptop, with generation `G1M07`, accepts writes; the laptop's previous data is moved aside | `ci/recovery` |
| Readable codes | Codes issued after takeover carry `G1M07` and never repeat one of the old generation | `ci/recovery` |
| The "last unit" example | The sale of the last unit confirmed only on the suspended primary is in the new cluster after reconciliation, with its old readable code | `ci/recovery` |
| Conflicts | The same last unit sold on both sides is not applied and goes to a manager; no record of the old primary is lost | `ci/recovery` |
| Old nodes | An old primary that resumes and machines of a destroyed Location that come back change nothing in the new cluster; a machine with old state moves it aside and then joins | `ci/recovery` |
| Location disaster | A new cluster from the Cloud Node's copy, with a new generation, accepts writes | `ci/recovery` |

## Findings

- **rqlite does not tell clusters apart.** Raft follows the highest term. Before ADR-0010, an old primary resuming from suspension took the new cluster's leadership, a replica restarted with its old state joined it, and the machines of a destroyed Location took the new cloud cluster's leadership. Each generation now has its own Raft port (ADR-0010), and RFC-0001 C-MANUAL-RECOVERY was restated: an old node must not change the new cluster, and a machine moves its old state aside before joining.
- **A copy can be taken from a replica without a Leader** (`/db/backup?noleader`), so the laptop that takes over copies its own data.
- **A stopped process is not a cut network.** The kernel keeps what was sent to a stopped rqlited and delivers it when it resumes, so the tests cut nodes off with a proxy instead.

## Limits

- Reconciliation compares the old primary with the copy, not with a log of operations: a sale is replayed as the same atomic batch, and a changed record is applied only if the new cluster still holds the copy's value. The product needs such a rule for each table. Records deleted on the old primary after the copy were not covered.
- An old node that tries to join on the new generation's port is accepted by rqlite; the agent is what keeps it out.
- The "Take over as primary" button, the Central Registry's disaster declaration and mutual TLS were not part of the test.

## Gate result

A Location whose sole voter is gone can take over from a laptop, a destroyed Location can be rebuilt from its Cloud Node, and the old primary's records are reconciled without loss, with ADR-0010 keeping old nodes away from the new cluster.
