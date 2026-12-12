# Location Agent on each operating system

Roadmap 2.5 gate, Work Item WI-2026-12-11-002. A throwaway agent in `ci/services/` and a clock test in `ci/clock/`, run on GitHub Actions runners with Windows Server 2025, macOS and Ubuntu 24.04, against rqlite v10.7.4. The agent is not product code.

## Results

| Subject | Result | Tests |
| --- | --- | --- |
| rqlite and the agent as services | On all three systems, the agent is the only service; it starts rqlited, restarts it when it dies, and stops it after handing over the vote. Both start with the machine, without a login, as ADR-0009 decides | `ci/services` |
| What the agent learns from the system | The current power source, network changes and the suspend notice, on all three systems; unplugging on Linux and macOS | `ci/services` |
| Departure of a voting laptop | Unplugging, leaving the Location network, suspend and shutdown each take its vote away in under 5 s, before it disappears | `ci/services` |
| A clock a day wrong | A machine a day behind or ahead keeps voting over mutual TLS, when certificates start their validity before they are issued | `ci/clock` |
| Technical keys under a wrong clock | No key repeated when the clock went back a day, nor on two machines with the same stopped clock | `ci/clock` |
| Clock outside the certificate | The agent reports the clock as the cause | `ci/services` |

## Findings

- **rqlited is not a Windows service by itself.** The agent runs as the service and starts rqlited (ADR-0009).
- **launchd stops a service after about 5 s.** The agent needs `ExitTimeOut` to hand over its vote on macOS.
- **rqlite publishes no macOS build.** Akela builds it from source.
- **A demotion right after a promotion may be refused.** Repeating it for up to 4 s always succeeded; the agent must retry.
- **Certificates must start their validity before they are issued.** Otherwise a machine whose clock is behind refuses them as not yet valid. RFC-0001 C-MTLS now requires a clock up to a day wrong to work.
- **The uuid crate holds the last time when the clock goes back,** so keys stay unique and in order.

## Limits

- No runner has a battery, a lid or suspend. Linux simulates UPower and logind, and macOS uses a fake UPS. Not proven on real hardware: whether a laptop's network goes down before it hands over its vote when it suspends, the suspend notice on macOS and Windows, and the unplug notice on Windows.
- The start with the machine is a container restart on Linux and Windows, and a reload of the service on macOS.
- Installers were not tested, by decision of the project owner. Offline packaging is left to the public download step.

## Gate result

The Location Agent can run rqlite as a service and hand over a laptop's vote before it leaves on Windows, macOS and Linux, and ADR-0009 stands. RFC-0001 changed on the way: C-INSTALLATION was added, and C-MTLS now requires a clock up to a day wrong to work.
