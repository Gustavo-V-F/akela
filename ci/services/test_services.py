"""rqlite and the agent as services of the operating system, what the agent learns from it, and how a
voting laptop hands over its vote before it leaves (ADR-0009, WI-2026-12-11-002).

Usage, as administrator: test_services.py <directory with akela-agent and rqlited> <data directory>
"""

import json
import pathlib
import platform
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

SYSTEM = platform.system()
PROGRAMS, DATA = map(pathlib.Path, sys.argv[1:3])
EXE = ".exe" if SYSTEM == "Windows" else ""
AGENT = [str(PROGRAMS / f"akela-agent{EXE}"), str(PROGRAMS / f"rqlited{EXE}"), str(DATA)]

UNIT = pathlib.Path("/etc/systemd/system/akela-agent.service")
# KillMode=mixed: the stop signal goes only to the agent; what is left when it ends is killed.
BUS = "unix:path=/run/akela-bus"  # stands in for the system bus, where UPower and logind are simulated
UNIT_TEXT = f"""[Service]
Environment=DBUS_SYSTEM_BUS_ADDRESS={BUS}
ExecStart={" ".join(AGENT)}
Restart=always
RestartSec=1
KillMode=mixed
[Install]
WantedBy=multi-user.target
"""

PLIST = pathlib.Path("/Library/LaunchDaemons/akela-agent.plist")
# ExitTimeOut: without it, launchd killed the agent about 5 s after asking it to stop.
PLIST_TEXT = f"""<?xml version="1.0" encoding="UTF-8"?>
<plist version="1.0"><dict>
<key>Label</key><string>akela-agent</string>
<key>ProgramArguments</key><array>{"".join(f"<string>{a}</string>" for a in AGENT)}</array>
<key>RunAtLoad</key><true/>
<key>KeepAlive</key><true/>
<key>ExitTimeOut</key><integer>20</integer>
</dict></plist>
"""

WINDOWS_SERVICE = [
    ["sc.exe", "create", "akela-agent", "start=", "auto", "binPath=", " ".join(AGENT)],
    ["sc.exe", "failure", "akela-agent", "reset=", "0", "actions=", "restart/1000"],
]


def run(*cmd):
    subprocess.run(cmd, check=True)


def wait(what, condition, seconds=60):
    end = time.monotonic() + seconds
    while not (value := condition()):
        if time.monotonic() > end:
            raise AssertionError(f"not in {seconds} s: {what}")
        time.sleep(0.5)
    return value


def pids(name):
    if SYSTEM == "Windows":
        cmd = ["tasklist", "/FI", f"IMAGENAME eq {name}.exe", "/FO", "CSV", "/NH"]
        lines = subprocess.check_output(cmd, text=True).splitlines()
        return {line.split('","')[1] for line in lines if line.startswith('"')}
    out = subprocess.run(["pgrep", "-x", name], stdout=subprocess.PIPE, text=True).stdout
    return set(out.split())


def kill(pid):
    run(*(["taskkill", "/F", "/PID", pid] if SYSTEM == "Windows" else ["kill", "-9", pid]))


def call(path, body=None, inside=(), port=4001):
    data = [] if body is None else ["-H", "Content-Type: application/json", "-d", json.dumps(body)]
    cmd = [*inside, "curl", "-s", "-f", "-m", "10", *data, f"http://127.0.0.1:{port}{path}"]
    done = subprocess.run(cmd, stdout=subprocess.PIPE, text=True)
    return done.stdout if done.returncode == 0 else None


def ready(inside=()):
    wait("rqlite ready", lambda: call("/readyz", inside=inside) is not None)


def write(inside=()):
    """Adds one row and returns how many there are."""
    reply = call(
        "/db/request?level=linearizable",
        ["CREATE TABLE IF NOT EXISTS t (x INTEGER)", "INSERT INTO t VALUES (1)", "SELECT COUNT(*) FROM t"],
        inside=inside,
    )
    return json.loads(reply)["results"][-1]["values"][0][0]


def start():
    if SYSTEM == "Linux":
        run("systemctl", "start", "akela-agent")
    elif SYSTEM == "Darwin":
        run("launchctl", "bootstrap", "system", str(PLIST))
    else:
        run("sc.exe", "start", "akela-agent")


def stop():
    if SYSTEM == "Linux":
        run("systemctl", "stop", "akela-agent")
    elif SYSTEM == "Darwin":
        run("launchctl", "bootout", "system/akela-agent")
    else:
        run("sc.exe", "stop", "akela-agent")
    # By port, not by name: the departure tests run other rqlited nodes on the same machine.
    wait("both stopped", lambda: not pids("akela-agent") and call("/readyz") is None)


def events():
    path = DATA / "events"
    return path.read_text().splitlines() if path.exists() else []


def expect(seen, line):
    """Waits for an event containing line among those after the first seen ones, and returns it."""
    return wait(line, lambda: next((e for e in events()[seen:] if line in e), None), seconds=30)


MOCK = "org.freedesktop.DBus.Mock"
LOGIND = "org.freedesktop.login1.Manager"
bus = None  # Linux: the private bus where UPower and logind are simulated


def logind():
    return bus.get_object("org.freedesktop.login1", "/org/freedesktop/login1")


def unplug(test):
    """Makes the system report that the machine runs on battery."""
    if SYSTEM == "Linux":
        upower = bus.get_object("org.freedesktop.UPower", "/org/freedesktop/UPower")
        upower.Set("org.freedesktop.UPower", "OnBattery", True, dbus_interface="org.freedesktop.DBus.Properties")
        test.addCleanup(upower.Set, "org.freedesktop.UPower", "OnBattery", False, dbus_interface="org.freedesktop.DBus.Properties")
    elif SYSTEM == "Darwin":
        ups = subprocess.Popen([str(PROGRAMS / "ups")], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        test.addCleanup(ups.kill)

        def set_state(state):
            ups.stdin.write(state + "\n")
            ups.stdin.flush()
            test.assertEqual(ups.stdout.readline().strip(), f"{state}: 0")

        # The fake UPS outlived its helper and kept the Mac on battery for the next tests.
        test.addCleanup(set_state, "ac")
        for state in "ac", "battery":
            set_state(state)
    else:
        test.skipTest("a Windows runner cannot be unplugged, nor given a fake battery without a restart")


ADDRESS = "10.99.0.1"  # the machine's address on the Location network


def join_network(test):
    """Gives the machine an address on the Location network; returns how to take it away."""
    if SYSTEM == "Linux":
        run("ip", "link", "add", "akela0", "type", "dummy")
        run("ip", "addr", "add", f"{ADDRESS}/24", "dev", "akela0")
        run("ip", "link", "set", "akela0", "up")
        leave = ["ip", "link", "del", "akela0"]
    elif SYSTEM == "Darwin":
        run("ifconfig", "lo0", "alias", ADDRESS, "255.255.255.255")
        leave = ["ifconfig", "lo0", "-alias", ADDRESS]
    else:
        # A new virtual adapter, as a new network: changing the runner's own card cut it off from
        # GitHub, and an address on the loopback interface raised no event.
        run("docker", "network", "create", "-d", "nat", "--subnet", "10.99.0.0/24", "--gateway", ADDRESS, "akela")
        leave = ["docker", "network", "rm", "akela"]
    left = []

    def leave_network():
        if not left:
            left.append(run(*leave))

    test.addCleanup(leave_network)
    return leave_network


def setUpModule():
    global bus
    if SYSTEM == "Linux":
        UNIT.write_text(UNIT_TEXT)
        run("systemctl", "daemon-reload")
        processes = [subprocess.Popen(["dbus-daemon", "--session", f"--address={BUS}", "--nofork"])]
        wait("the bus", lambda: pathlib.Path("/run/akela-bus").exists())
        for template in "upower", "logind":
            env = {"DBUS_SYSTEM_BUS_ADDRESS": BUS, "PATH": "/usr/bin:/bin"}
            cmd = ["python3", "-m", "dbusmock", "--system", "--template", template]
            processes.append(subprocess.Popen(cmd, env=env))
        unittest.addModuleCleanup(lambda: [p.terminate() for p in processes])
        import dbus

        bus = dbus.bus.BusConnection(BUS)
        for name in "org.freedesktop.UPower", "org.freedesktop.login1":
            wait(name, lambda: bus.name_has_owner(name))
    elif SYSTEM == "Darwin":
        PLIST.write_text(PLIST_TEXT)
    else:
        for cmd in WINDOWS_SERVICE:
            run(*cmd)


class Events(unittest.TestCase):
    """The runners have no battery and cannot sleep: Linux simulates UPower and logind on a private
    bus, macOS adds a fake UPS, and Windows can only show that it reports the current power source."""

    def setUp(self):
        self.seen = len(events())
        start()
        self.addCleanup(stop)
        ready()

    def expect(self, line):
        return expect(self.seen, line)

    def test_the_power_source_is_known(self):
        self.expect("power: ac")

    def test_unplugging_is_seen(self):
        self.expect("power: ac")
        unplug(self)
        self.expect("power: battery")

    def test_the_agent_watches_for_suspend(self):
        self.expect("suspend: watching")

    @unittest.skipUnless(SYSTEM == "Linux", "only logind can be simulated; macOS and Windows runners cannot sleep")
    def test_suspend_waits_for_the_agent(self):
        self.expect("suspend: watching")
        self.assertEqual(len(logind().ListInhibitors(dbus_interface=LOGIND)), 1)
        logind().EmitSignal(LOGIND, "PrepareForSleep", "b", [True], dbus_interface=MOCK)
        self.expect("suspend: coming")
        wait("lock released", lambda: not logind().ListInhibitors(dbus_interface=LOGIND))
        logind().EmitSignal(LOGIND, "PrepareForSleep", "b", [False], dbus_interface=MOCK)

    def test_a_network_change_is_seen(self):
        join_network(self)
        self.expect(f"network: up {ADDRESS}")


class Departure(unittest.TestCase):
    """A Location with a fixed machine, a voting laptop (the agent's node) and the Cloud Node, all on
    this runner. However the laptop leaves, it must stop voting before it disappears, and within the
    5 s logind gives by default (InhibitDelayMaxSec), the shortest wait of the three systems."""

    @classmethod
    def setUpClass(cls):
        cls.dir = pathlib.Path(tempfile.mkdtemp())
        rqlited = str(PROGRAMS / f"rqlited{EXE}")
        cls.others = []
        cls.addClassCleanup(cls.clean_up)  # also when setUpClass fails
        # -join takes the Raft address of a node.
        for name, port, join in ("f1", 4011, []), ("cloud", 4021, ["-join", "127.0.0.1:4012"]):
            addresses = ["-http-addr", f"127.0.0.1:{port}", "-raft-addr", f"127.0.0.1:{port + 1}"]
            cmd = [rqlited, "-node-id", name, *addresses, *join, str(cls.dir / name)]
            log = open(cls.dir / f"{name}.log", "w")
            cls.others.append(subprocess.Popen(cmd, stdout=log, stderr=log))
            wait(name, lambda: call("/readyz", port=port) is not None)
        DATA.mkdir(parents=True, exist_ok=True)
        (DATA / "cluster").write_text(f"l1 127.0.0.1:4012 {ADDRESS.rsplit('.', 1)[0]}.")

    @classmethod
    def clean_up(cls):
        (DATA / "cluster").unlink(missing_ok=True)
        shutil.rmtree(DATA / "node", ignore_errors=True)  # the single-node tests start afresh
        for process in cls.others:
            process.kill()
            process.wait()

    def setUp(self):
        self.seen = len(events())
        start()
        self.addCleanup(stop)
        wait("the laptop in the Location Cluster", lambda: self.laptop() is not None)
        call("/promote", {"id": "l1"}, port=4011)
        wait("the laptop voting", lambda: self.laptop() is True)

    def laptop(self):
        """Whether the laptop votes, as the fixed machine sees it; None while it is not a member."""
        reply = call("/nodes?ver=2&nonvoters", port=4011)
        nodes = {n["id"]: n for n in json.loads(reply)["nodes"]} if reply else {}
        return nodes.get("l1", {}).get("voter")

    def departed(self, reason):
        line = expect(self.seen, f"departure: {reason},")
        self.assertIn("demoted true", line)
        self.assertLess(int(line.split(" in ")[1].split()[0]), 5000)
        self.assertIs(self.laptop(), False)

    def test_unplugging(self):
        unplug(self)
        self.departed("unplugged")

    def test_leaving_the_network(self):
        leave = join_network(self)
        expect(self.seen, f"network: up {ADDRESS}")
        leave()
        self.departed("left the network")

    @unittest.skipUnless(SYSTEM == "Linux", "only logind can be simulated; macOS and Windows runners cannot sleep")
    def test_suspend_waits_for_the_vote(self):
        expect(self.seen, "suspend: watching")
        logind().EmitSignal(LOGIND, "PrepareForSleep", "b", [True], dbus_interface=MOCK)
        wait("lock released", lambda: not logind().ListInhibitors(dbus_interface=LOGIND))
        self.assertIs(self.laptop(), False)  # already when the system may sleep
        self.departed("suspend")
        logind().EmitSignal(LOGIND, "PrepareForSleep", "b", [False], dbus_interface=MOCK)

    @unittest.skipUnless(SYSTEM == "Linux", "only logind can be simulated")
    def test_shutdown_waits_for_the_vote(self):
        expect(self.seen, "suspend: watching")
        logind().EmitSignal(LOGIND, "PrepareForShutdown", "b", [True], dbus_interface=MOCK)
        wait("lock released", lambda: not logind().ListInhibitors(dbus_interface=LOGIND))
        self.assertIs(self.laptop(), False)  # already when the system may shut down
        self.departed("shutdown")

    def test_stopping_the_service(self):
        """What every system does to its services when it shuts down."""
        stop()
        self.addCleanup(start)  # for the stop of setUp
        self.departed("stopping")
        self.assertEqual((DATA / "stopped").read_text(), "rqlited was running")


class ClockReport(unittest.TestCase):
    def test_a_clock_outside_the_certificate_is_reported(self):
        # Valid only in 2099: to this machine's clock, as to one 73 years behind.
        DATA.mkdir(parents=True, exist_ok=True)
        shutil.copy(pathlib.Path(__file__).with_name("future-cert.pem"), DATA / "cert.pem")
        self.addCleanup((DATA / "cert.pem").unlink)
        seen = len(events())
        start()
        self.addCleanup(stop)
        expect(seen, "clock: this machine's clock")


class Services(unittest.TestCase):
    def setUp(self):
        start()
        self.addCleanup(stop)
        ready()
        self.rows = write()

    def tearDown(self):
        print((DATA / "rqlited.err").read_text(errors="replace")[-300:], flush=True)

    def test_rqlited_comes_back_after_dying(self):
        (old,) = pids("rqlited")
        kill(old)
        wait("a new rqlited", lambda: pids("rqlited") - {old})
        ready()
        self.assertEqual(write(), self.rows + 1)

    def test_the_agent_comes_back_after_dying(self):
        (old,) = pids("akela-agent")
        kill(old)
        wait("a new agent", lambda: pids("akela-agent") - {old})
        ready()
        self.assertEqual(write(), self.rows + 1)

    def test_a_dead_agent_leaves_no_second_rqlited(self):
        (agent,), (rqlited,) = pids("akela-agent"), pids("rqlited")
        kill(agent)
        wait("a new rqlited", lambda: pids("rqlited") - {rqlited})
        ready()
        self.assertEqual(len(pids("rqlited")), 1)
        self.assertNotIn(rqlited, pids("rqlited"))

    def test_stopping_the_service_stops_rqlited_after_the_vote(self):
        (DATA / "stopped").unlink(missing_ok=True)
        stop()
        self.addCleanup(start)  # for the stop of setUp
        self.assertEqual((DATA / "stopped").read_text(), "rqlited was running")


class Boot(unittest.TestCase):
    """Nobody logs in and nobody starts the service. The runners cannot restart, so a container does;
    macOS has no containers, so launchd only loads the service again."""

    def container(self, *args):
        run("docker", "run", "-d", "--name", "boot", "-v", f"{PROGRAMS}:{PROGRAMS}", *args)
        self.addCleanup(run, "docker", "rm", "-f", "boot")
        return ["docker", "exec", "boot"]

    def check(self, inside, restart):
        ready(inside)
        rows = write(inside)
        restart()
        ready(inside)
        self.assertEqual(write(inside), rows + 1)

    @unittest.skipUnless(SYSTEM == "Linux", "Linux")
    def test_linux(self):
        inside = self.container("--privileged", "--stop-signal=SIGRTMIN+3", "boot-linux")
        run("docker", "cp", str(UNIT), f"boot:{UNIT}")
        wait("systemd", lambda: not subprocess.call([*inside, "systemctl", "daemon-reload"]))
        run(*inside, "systemctl", "enable", "--now", "akela-agent")
        self.check(inside, lambda: run("docker", "restart", "boot"))

    @unittest.skipUnless(SYSTEM == "Windows", "Windows")
    def test_windows(self):
        # Nano Server: the smallest Windows image; its cmd.exe stays open while it has a terminal.
        # Its default user may not manage services.
        image = "mcr.microsoft.com/windows/nanoserver:ltsc2025"
        inside = self.container("-it", "--user", "ContainerAdministrator", image)
        for cmd in *WINDOWS_SERVICE, ["sc.exe", "start", "akela-agent"]:
            run(*inside, *cmd)
        self.check(inside, lambda: run("docker", "restart", "boot"))

    @unittest.skipUnless(SYSTEM == "Darwin", "macOS")
    def test_macos(self):
        def restart():
            stop()
            start()

        start()
        self.addCleanup(stop)
        self.check((), restart)


if __name__ == "__main__":
    unittest.main(argv=sys.argv[:1], verbosity=2)
