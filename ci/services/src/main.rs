//! Throwaway agent: the operating system runs it as a service, and it runs `rqlited`.
//! Usage: akela-agent <rqlited> <data directory>

use std::{
    env, fs,
    io::Write,
    path::PathBuf,
    process::{Child, Command},
    sync::mpsc::{Receiver, RecvTimeoutError},
    thread::sleep,
    time::Duration,
};

/// Appends one line to the events file the tests read.
fn event(line: &str) {
    let dir = PathBuf::from(env::args_os().nth(2).unwrap());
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
                Ok(if_watch::IfEvent::Down(net)) => event(&format!("network: down {net}")),
                Err(e) => event(&format!("network: error {e}")),
            }
        }
    });
}

/// Keeps `rqlited` running until the system asks the agent to stop.
fn keep_running(stop: &Receiver<()>) -> Child {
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
        Command::new(&args[0])
            .args(["-node-id", "1", "-http-addr", "127.0.0.1:4001"])
            .args(["-raft-addr", "127.0.0.1:4002"])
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

/// Records whether `rqlited` was still running after the time the vote takes to be handed over.
fn shut_down(mut rqlited: Child) {
    sleep(Duration::from_secs(5));
    let alive = rqlited.try_wait().unwrap().is_none();
    let log = PathBuf::from(env::args_os().nth(2).unwrap()).join("stopped");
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
    use zbus::{blocking::Proxy, zvariant::OwnedFd};

    pub fn watch_power() -> zbus::Result<()> {
        let bus = zbus::blocking::Connection::system()?;
        let upower = Proxy::new(
            &bus,
            "org.freedesktop.UPower",
            "/org/freedesktop/UPower",
            "org.freedesktop.UPower",
        )?;
        let report = |on_battery: bool| {
            crate::event(if on_battery {
                "power: battery"
            } else {
                "power: ac"
            })
        };
        report(upower.get_property("OnBattery")?);
        std::thread::spawn(move || {
            for change in upower.receive_property_changed::<bool>("OnBattery") {
                if let Ok(on_battery) = change.get() {
                    report(on_battery);
                }
            }
        });

        let logind = Proxy::new(
            &bus,
            "org.freedesktop.login1",
            "/org/freedesktop/login1",
            "org.freedesktop.login1.Manager",
        )?;
        let inhibit = || -> zbus::Result<OwnedFd> {
            logind.call(
                "Inhibit",
                &("sleep:shutdown", "akela", "hand over the vote", "delay"),
            )
        };
        let mut lock = Some(inhibit()?);
        crate::event("suspend: watching");
        for signal in logind.receive_signal("PrepareForSleep")? {
            if signal.body().deserialize::<bool>()? {
                // The real agent hands over its vote here, then lets the system sleep.
                crate::event("suspend: coming");
                lock = None;
            } else {
                lock = Some(inhibit()?);
                crate::event("suspend: over");
            }
        }
        drop(lock);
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
        sync::atomic::{AtomicU32, Ordering},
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

    extern "C" fn power_source_changed(_: *mut c_void) {
        unsafe {
            let snapshot = IOPSCopyPowerSourcesInfo();
            let source = CFString::wrap_under_get_rule(IOPSGetProvidingPowerSourceType(snapshot));
            let on_ac = source.to_string() == "AC Power";
            crate::event(if on_ac { "power: ac" } else { "power: battery" });
            CFRelease(snapshot);
        }
    }

    extern "C" fn system_power(_: *mut c_void, _: u32, message: u32, argument: *mut c_void) {
        if message == SYSTEM_WILL_SLEEP {
            // The real agent hands over its vote here, then lets the Mac sleep.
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
                ServiceControlHandlerResult::NoError
            }
            ServiceControl::PowerEvent(PowerEventParam::Suspend) => {
                // The real agent hands over its vote here, then lets Windows sleep.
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
