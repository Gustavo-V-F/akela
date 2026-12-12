//! Throwaway agent: the operating system runs it as a service, and it runs `rqlited`.
//! Usage: akela-agent <rqlited> <data directory>
//! A file "cluster" in the data directory makes it a laptop of a Location Cluster:
//! "<node id> <address of a node to join> <prefix of the Location network's addresses>".

use std::{
    env, fs,
    io::{Read, Write},
    net::TcpStream,
    path::PathBuf,
    process::{Child, Command},
    sync::mpsc::{Receiver, RecvTimeoutError},
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};

/// Reports when this machine's clock is outside its certificate's validity: with a validity of
/// months or years, a wrong clock is the likely cause.
fn check_clock() {
    let Ok(file) = fs::read(data_dir().join("cert.pem")) else {
        return;
    };
    let Ok((_, pem)) = x509_parser::pem::parse_x509_pem(&file) else {
        return event("clock: the certificate cannot be read");
    };
    let Ok(certificate) = pem.parse_x509() else {
        return event("clock: the certificate cannot be read");
    };
    let validity = certificate.validity();
    let (from, until) = (validity.not_before, validity.not_after);
    let now = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap()
        .as_secs() as i64;
    if now < from.timestamp() || now > until.timestamp() {
        event(&format!(
            "clock: this machine's clock ({now}) is outside its certificate's validity ({from} to {until}); check the clock"
        ));
    }
}

fn data_dir() -> PathBuf {
    PathBuf::from(env::args_os().nth(2).unwrap())
}

fn cluster() -> Option<(String, String, String)> {
    let text = fs::read_to_string(data_dir().join("cluster")).ok()?;
    let mut words = text.split_whitespace().map(String::from);
    Some((words.next()?, words.next()?, words.next()?))
}

/// Takes this machine's vote away through its own node, which passes the request to the Leader.
/// The product asks the Membership Manager instead; this measures the path from the system's notice.
fn demote(reason: &str) {
    let Some((id, ..)) = cluster() else { return };
    let started = Instant::now();
    let body = format!(r#"{{"id":"{id}"}}"#);
    let ask = || -> std::io::Result<String> {
        let address = ([127, 0, 0, 1], 4001).into();
        let mut node = TcpStream::connect_timeout(&address, Duration::from_secs(1))?;
        node.set_read_timeout(Some(Duration::from_secs(4)))?;
        let length = body.len();
        write!(
            node,
            "POST /demote HTTP/1.1\r\nHost: localhost\r\nContent-Type: application/json\r\n"
        )?;
        write!(
            node,
            "Content-Length: {length}\r\nConnection: close\r\n\r\n{body}"
        )?;
        let mut reply = String::new();
        node.read_to_string(&mut reply)?;
        Ok(reply)
    };
    // Retried for up to 4 s: the node may not know the Leader yet, or be busy.
    let mut last = String::new();
    let demoted = loop {
        match ask() {
            Ok(reply) if reply.starts_with("HTTP/1.1 200") => break true,
            Ok(reply) => {
                last = reply
                    .lines()
                    .last()
                    .unwrap_or_default()
                    .chars()
                    .take(120)
                    .collect()
            }
            Err(e) => last = e.to_string(),
        }
        if started.elapsed() > Duration::from_secs(4) {
            break false;
        }
        std::thread::sleep(Duration::from_millis(100));
    };
    let ms = started.elapsed().as_millis();
    if !demoted {
        event(&format!("departure: {reason}, last answer: {last}"));
    }
    event(&format!(
        "departure: {reason}, demoted {demoted} in {ms} ms"
    ));
}

/// Appends one line to the events file the tests read.
fn event(line: &str) {
    let dir = data_dir();
    fs::create_dir_all(&dir).unwrap(); // the Windows service reports before rqlited starts
    let path = dir.join("events");
    let mut file = fs::OpenOptions::new()
        .create(true)
        .append(true)
        .open(path)
        .unwrap();
    writeln!(file, "{line}").unwrap();
}

/// Reports every local address the system adds or removes.
fn watch_network() {
    use futures::StreamExt;
    smol::block_on(async {
        let mut watcher = if_watch::smol::IfWatcher::new().unwrap();
        while let Some(change) = watcher.next().await {
            match change {
                Ok(if_watch::IfEvent::Up(net)) => event(&format!("network: up {net}")),
                Ok(if_watch::IfEvent::Down(net)) => {
                    event(&format!("network: down {net}"));
                    if cluster()
                        .is_some_and(|(.., prefix)| net.addr().to_string().starts_with(&prefix))
                    {
                        demote("left the network");
                    }
                }
                Err(e) => event(&format!("network: error {e}")),
            }
        }
    });
}

/// Keeps `rqlited` running until the system asks the agent to stop.
fn keep_running(stop: &Receiver<()>) -> Child {
    check_clock();
    std::thread::spawn(watch_network);
    #[cfg(target_os = "linux")]
    std::thread::spawn(|| {
        if let Err(e) = linux::watch_power() {
            event(&format!("power: error {e}"));
        }
    });
    #[cfg(target_os = "macos")]
    std::thread::spawn(macos::watch_power);
    let args: Vec<PathBuf> = env::args_os().skip(1).map(PathBuf::from).collect();
    fs::create_dir_all(&args[1]).unwrap();
    let start = || {
        let (id, join) = cluster().map_or(("1".into(), None), |(id, join, _)| (id, Some(join)));
        Command::new(&args[0])
            .args(["-node-id", &id, "-http-addr", "127.0.0.1:4001"])
            .args(["-raft-addr", "127.0.0.1:4002"])
            .args(join.iter().flat_map(|join| ["-join", join.as_str()]))
            .arg(args[1].join("node"))
            .stdout(fs::File::create(args[1].join("rqlited.log")).unwrap())
            .stderr(fs::File::create(args[1].join("rqlited.err")).unwrap())
            .spawn()
            .unwrap()
    };
    let mut rqlited = start();
    while let Err(RecvTimeoutError::Timeout) = stop.recv_timeout(Duration::from_millis(500)) {
        if rqlited.try_wait().unwrap().is_some() {
            rqlited = start();
        }
    }
    rqlited
}

/// Hands over the vote, then records whether `rqlited` was still running, and stops it.
fn shut_down(mut rqlited: Child) {
    demote("stopping");
    let alive = rqlited.try_wait().unwrap().is_none();
    let log = data_dir().join("stopped");
    fs::write(
        log,
        if alive {
            "rqlited was running"
        } else {
            "rqlited was gone"
        },
    )
    .unwrap();
    let _ = rqlited.kill();
    rqlited.wait().unwrap();
}

#[cfg(unix)]
fn main() {
    let (tx, rx) = std::sync::mpsc::channel();
    let mut signals = signal_hook::iterator::Signals::new([signal_hook::consts::SIGTERM]).unwrap();
    std::thread::spawn(move || signals.forever().for_each(|_| tx.send(()).unwrap()));
    shut_down(keep_running(&rx));
}

/// UPower tells AC power; logind tells suspend and waits while the agent holds a delay lock.
#[cfg(target_os = "linux")]
mod linux {
    use std::sync::{Arc, Mutex};
    use zbus::{blocking::Proxy, zvariant::OwnedFd};

    fn inhibit(logind: &Proxy) -> zbus::Result<OwnedFd> {
        let why = ("sleep:shutdown", "akela", "hand over the vote", "delay");
        logind.call("Inhibit", &why)
    }

    pub fn watch_power() -> zbus::Result<()> {
        let bus = zbus::blocking::Connection::system()?;
        let upower = Proxy::new(
            &bus,
            "org.freedesktop.UPower",
            "/org/freedesktop/UPower",
            "org.freedesktop.UPower",
        )?;
        let on_battery: bool = upower.get_property("OnBattery")?;
        crate::event(if on_battery {
            "power: battery"
        } else {
            "power: ac"
        });
        std::thread::spawn(move || {
            for change in upower.receive_property_changed::<bool>("OnBattery") {
                match change.get() {
                    Ok(true) => {
                        crate::event("power: battery");
                        crate::demote("unplugged");
                    }
                    Ok(false) => crate::event("power: ac"),
                    Err(_) => {}
                }
            }
        });

        let logind = Proxy::new(
            &bus,
            "org.freedesktop.login1",
            "/org/freedesktop/login1",
            "org.freedesktop.login1.Manager",
        )?;
        // logind waits for the lock to be released before suspending or shutting down.
        let lock = Arc::new(Mutex::new(Some(inhibit(&logind)?)));
        crate::event("suspend: watching");
        let (shutdown, shutdown_lock) = (logind.clone(), lock.clone());
        std::thread::spawn(move || {
            for signal in shutdown
                .receive_signal("PrepareForShutdown")
                .into_iter()
                .flatten()
            {
                if signal.body().deserialize::<bool>().unwrap_or(false) {
                    crate::demote("shutdown");
                    crate::event("shutdown: coming");
                    shutdown_lock.lock().unwrap().take();
                }
            }
        });
        for signal in logind.receive_signal("PrepareForSleep")? {
            if signal.body().deserialize::<bool>()? {
                crate::demote("suspend");
                crate::event("suspend: coming");
                lock.lock().unwrap().take();
            } else {
                *lock.lock().unwrap() = Some(inhibit(&logind)?);
                crate::event("suspend: over");
            }
        }
        Ok(())
    }
}

/// IOKit tells which source powers the Mac and announces sleep.
#[cfg(target_os = "macos")]
mod macos {
    use core_foundation::{
        base::{CFRelease, CFTypeRef, TCFType},
        runloop::{CFRunLoop, CFRunLoopSource, CFRunLoopSourceRef, kCFRunLoopDefaultMode},
        string::{CFString, CFStringRef},
    };
    use std::{
        ffi::c_void,
        sync::atomic::{AtomicBool, AtomicU32, Ordering},
    };

    #[link(name = "IOKit", kind = "framework")]
    unsafe extern "C" {
        fn IOPSNotificationCreateRunLoopSource(
            callback: extern "C" fn(*mut c_void),
            context: *mut c_void,
        ) -> CFRunLoopSourceRef;
        fn IOPSCopyPowerSourcesInfo() -> CFTypeRef;
        fn IOPSGetProvidingPowerSourceType(snapshot: CFTypeRef) -> CFStringRef;
        fn IORegisterForSystemPower(
            refcon: *mut c_void,
            port: *mut *mut c_void,
            callback: extern "C" fn(*mut c_void, u32, u32, *mut c_void),
            notifier: *mut u32,
        ) -> u32;
        fn IONotificationPortGetRunLoopSource(port: *mut c_void) -> CFRunLoopSourceRef;
        fn IOAllowPowerChange(kernel_port: u32, notification: isize) -> i32;
    }

    const CAN_SYSTEM_SLEEP: u32 = 0xe000_0270;
    const SYSTEM_WILL_SLEEP: u32 = 0xe000_0280;
    static ROOT_PORT: AtomicU32 = AtomicU32::new(0);
    static ON_AC: AtomicBool = AtomicBool::new(true);

    extern "C" fn power_source_changed(_: *mut c_void) {
        unsafe {
            let snapshot = IOPSCopyPowerSourcesInfo();
            let source = CFString::wrap_under_get_rule(IOPSGetProvidingPowerSourceType(snapshot));
            let on_ac = source.to_string() == "AC Power";
            crate::event(if on_ac { "power: ac" } else { "power: battery" });
            if ON_AC.swap(on_ac, Ordering::SeqCst) && !on_ac {
                crate::demote("unplugged");
            }
            CFRelease(snapshot);
        }
    }

    extern "C" fn system_power(_: *mut c_void, _: u32, message: u32, argument: *mut c_void) {
        if message == SYSTEM_WILL_SLEEP {
            crate::demote("suspend");
            crate::event("suspend: coming");
        }
        if message == CAN_SYSTEM_SLEEP || message == SYSTEM_WILL_SLEEP {
            unsafe { IOAllowPowerChange(ROOT_PORT.load(Ordering::SeqCst), argument as isize) };
        }
    }

    pub fn watch_power() {
        let run_loop = CFRunLoop::get_current();
        unsafe {
            let power =
                IOPSNotificationCreateRunLoopSource(power_source_changed, std::ptr::null_mut());
            run_loop.add_source(
                &CFRunLoopSource::wrap_under_create_rule(power),
                kCFRunLoopDefaultMode,
            );
            power_source_changed(std::ptr::null_mut());

            let (mut port, mut notifier) = (std::ptr::null_mut(), 0);
            let root = IORegisterForSystemPower(
                std::ptr::null_mut(),
                &mut port,
                system_power,
                &mut notifier,
            );
            if root == 0 {
                crate::event("suspend: error");
            } else {
                ROOT_PORT.store(root, Ordering::SeqCst);
                let sleep = IONotificationPortGetRunLoopSource(port);
                run_loop.add_source(
                    &CFRunLoopSource::wrap_under_get_rule(sleep),
                    kCFRunLoopDefaultMode,
                );
                crate::event("suspend: watching");
            }
        }
        CFRunLoop::run_current();
    }
}

#[cfg(windows)]
fn main() {
    service::start();
}

#[cfg(windows)]
mod service {
    use std::{ffi::OsString, os::windows::io::AsRawHandle, sync::mpsc::channel, time::Duration};
    use windows_service::{
        define_windows_service,
        service::{
            PowerBroadcastSetting, PowerEventParam, PowerSource, ServiceControl,
            ServiceControlAccept, ServiceExitCode, ServiceState, ServiceStatus, ServiceType,
        },
        service_control_handler::{ServiceControlHandlerResult, register},
    };

    define_windows_service!(ffi_main, main);

    pub fn start() {
        windows_service::service_dispatcher::start("akela-agent", ffi_main).unwrap();
    }

    fn main(_: Vec<OsString>) {
        // Windows kills every process of the job, including rqlited, when the agent dies.
        let job = win32job::Job::create().unwrap();
        let mut limits = job.query_extended_limit_info().unwrap();
        limits.limit_kill_on_job_close();
        job.set_extended_limit_info(&limits).unwrap();
        job.assign_current_process().unwrap();

        let (tx, rx) = channel();
        let handle = register("akela-agent", move |control| match control {
            ServiceControl::Stop | ServiceControl::Shutdown => {
                let _ = tx.send(());
                ServiceControlHandlerResult::NoError
            }
            // Windows tells AC power through the setting registered below, and announces suspend.
            ServiceControl::PowerEvent(PowerEventParam::PowerSettingChange(
                PowerBroadcastSetting::AcdcPowerSource(source),
            )) => {
                let on_ac = matches!(source, PowerSource::Ac);
                crate::event(if on_ac { "power: ac" } else { "power: battery" });
                if !on_ac {
                    crate::demote("unplugged");
                }
                ServiceControlHandlerResult::NoError
            }
            ServiceControl::PowerEvent(PowerEventParam::Suspend) => {
                crate::demote("suspend");
                crate::event("suspend: coming");
                ServiceControlHandlerResult::NoError
            }
            ServiceControl::Interrogate | ServiceControl::PowerEvent(_) => {
                ServiceControlHandlerResult::NoError
            }
            _ => ServiceControlHandlerResult::NotImplemented,
        })
        .unwrap();
        let report = |current_state, controls_accepted| {
            let status = ServiceStatus {
                service_type: ServiceType::OWN_PROCESS,
                current_state,
                controls_accepted,
                exit_code: ServiceExitCode::Win32(0),
                checkpoint: 0,
                wait_hint: Duration::from_secs(20),
                process_id: None,
            };
            handle.set_service_status(status).unwrap();
        };
        let accepted = ServiceControlAccept::STOP
            | ServiceControlAccept::SHUTDOWN
            | ServiceControlAccept::POWER_EVENT;
        report(ServiceState::Running, accepted);
        crate::event("suspend: watching");
        let registered = unsafe {
            windows_sys::Win32::System::Power::RegisterPowerSettingNotification(
                handle.as_raw_handle(),
                &windows_sys::Win32::System::SystemServices::GUID_ACDC_POWER_SOURCE,
                windows_sys::Win32::UI::WindowsAndMessaging::DEVICE_NOTIFY_SERVICE_HANDLE,
            )
        };
        if registered == 0 {
            crate::event("power: error");
        }
        let rqlited = crate::keep_running(&rx);
        report(ServiceState::StopPending, ServiceControlAccept::empty());
        crate::shut_down(rqlited);
        report(ServiceState::Stopped, ServiceControlAccept::empty());
    }
}
