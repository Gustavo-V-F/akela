"""rqlite and the agent as services of the operating system, and what the agent learns from it
(ADR-0009, WI-2026-12-11-002).

Usage, as administrator: test_services.py <directory with akela-agent and rqlited> <data directory>
"""

import json
import pathlib
import platform
import subprocess
import sys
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


def call(path, *sql, inside=()):
    body = ["-H", "Content-Type: application/json", "-d", json.dumps(sql)] if sql else []
    cmd = [*inside, "curl", "-s", "-f", "-m", "10", *body, f"http://127.0.0.1:4001{path}"]
    done = subprocess.run(cmd, stdout=subprocess.PIPE, text=True)
    return done.stdout if done.returncode == 0 else None


def ready(inside=()):
    wait("rqlite ready", lambda: call("/readyz", inside=inside) is not None)


def write(inside=()):
    """Adds one row and returns how many there are."""
    reply = call(
        "/db/request?level=linearizable",
        "CREATE TABLE IF NOT EXISTS t (x INTEGER)",
        "INSERT INTO t VALUES (1)",
        "SELECT COUNT(*) FROM t",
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
    wait("both stopped", lambda: not pids("akela-agent") and not pids("rqlited"))


def setUpModule():
    if SYSTEM == "Linux":
        UNIT.write_text(UNIT_TEXT)
        run("systemctl", "daemon-reload")
    elif SYSTEM == "Darwin":
        PLIST.write_text(PLIST_TEXT)
    else:
        for cmd in WINDOWS_SERVICE:
            run(*cmd)


class Events(unittest.TestCase):
    """The runners have no battery and cannot sleep: Linux simulates UPower and logind on a private
    bus, macOS adds a fake UPS, and Windows can only show that it reports the current power source."""

    @classmethod
    def setUpClass(cls):
        if SYSTEM == "Linux":
            cls.bus_processes = [
                subprocess.Popen(["dbus-daemon", "--session", f"--address={BUS}", "--nofork"]),
            ]
            wait("the bus", lambda: pathlib.Path("/run/akela-bus").exists())
            for template in "upower", "logind":
                env = {"DBUS_SYSTEM_BUS_ADDRESS": BUS, "PATH": "/usr/bin:/bin"}
                cmd = ["python3", "-m", "dbusmock", "--system", "--template", template]
                cls.bus_processes.append(subprocess.Popen(cmd, env=env))
            import dbus

            cls.bus = dbus.bus.BusConnection(BUS)
            for name in "org.freedesktop.UPower", "org.freedesktop.login1":
                wait(name, lambda: cls.bus.name_has_owner(name))

    @classmethod
    def tearDownClass(cls):
        for process in getattr(cls, "bus_processes", ()):
            process.terminate()

    def setUp(self):
        self.seen = len(self.events())
        start()
        self.addCleanup(stop)
        ready()

    def events(self):
        path = DATA / "events"
        return path.read_text().splitlines() if path.exists() else []

    def expect(self, line):
        wait(line, lambda: any(line in e for e in self.events()[self.seen :]), seconds=30)

    def test_the_power_source_is_known(self):
        self.expect("power: ac")

    def test_unplugging_is_seen(self):
        self.expect("power: ac")
        if SYSTEM == "Linux":
            upower = self.bus.get_object("org.freedesktop.UPower", "/org/freedesktop/UPower")
            upower.Set("org.freedesktop.UPower", "OnBattery", True, dbus_interface="org.freedesktop.DBus.Properties")
        elif SYSTEM == "Darwin":
            ups = subprocess.Popen([str(PROGRAMS / "ups")], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
            self.addCleanup(ups.kill)
            for state in "ac", "battery":
                ups.stdin.write(state + "\n")
                ups.stdin.flush()
                self.assertEqual(ups.stdout.readline().strip(), f"{state}: 0")
        else:
            self.skipTest("a Windows runner cannot be unplugged, nor given a fake battery without a restart")
        self.expect("power: battery")

    def test_the_agent_watches_for_suspend(self):
        self.expect("suspend: watching")

    @unittest.skipUnless(SYSTEM == "Linux", "only logind can be simulated; macOS and Windows runners cannot sleep")
    def test_suspend_waits_for_the_agent(self):
        self.expect("suspend: watching")
        logind = self.bus.get_object("org.freedesktop.login1", "/org/freedesktop/login1")
        manager = "org.freedesktop.login1.Manager"
        self.assertEqual(len(logind.ListInhibitors(dbus_interface=manager)), 1)
        logind.EmitSignal(manager, "PrepareForSleep", "b", [True], dbus_interface="org.freedesktop.DBus.Mock")
        self.expect("suspend: coming")
        wait("lock released", lambda: not logind.ListInhibitors(dbus_interface=manager))

    def test_a_network_change_is_seen(self):
        address = "10.99.0.1"
        if SYSTEM == "Linux":
            run("ip", "link", "add", "akela0", "type", "dummy")
            self.addCleanup(run, "ip", "link", "del", "akela0")
            run("ip", "addr", "add", f"{address}/24", "dev", "akela0")
            run("ip", "link", "set", "akela0", "up")
        elif SYSTEM == "Darwin":
            run("ifconfig", "lo0", "alias", address, "255.255.255.255")
            self.addCleanup(run, "ifconfig", "lo0", "-alias", address)
        else:
            nic = "(Get-NetRoute -DestinationPrefix 0.0.0.0/0 | Select-Object -First 1).InterfaceIndex"
            add = f"New-NetIPAddress -InterfaceIndex {nic} -IPAddress {address} -PrefixLength 32 -SkipAsSource $true"
            run("powershell", "-NoProfile", "-Command", add)
            remove = f"Remove-NetIPAddress -IPAddress {address} -Confirm:$false"
            self.addCleanup(run, "powershell", "-NoProfile", "-Command", remove)
        self.expect(f"network: up {address}")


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
        image = "mcr.microsoft.com/windows/servercore:ltsc2025"
        inside = self.container(image, "ping", "-t", "127.0.0.1")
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
