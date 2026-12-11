//! Throwaway agent: the operating system runs it as a service, and it runs `rqlited`.
//! Usage: akela-agent <rqlited> <data directory>

use std::{
    env, fs,
    path::PathBuf,
    process::{Child, Command},
    sync::mpsc::{Receiver, RecvTimeoutError},
    thread::sleep,
    time::Duration,
};

/// Keeps `rqlited` running until the system asks the agent to stop.
fn keep_running(stop: &Receiver<()>) -> Child {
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

#[cfg(windows)]
fn main() {
    service::start();
}

#[cfg(windows)]
mod service {
    use std::{ffi::OsString, sync::mpsc::channel, time::Duration};
    use windows_service::{
        define_windows_service,
        service::{
            ServiceControl, ServiceControlAccept, ServiceExitCode, ServiceState, ServiceStatus,
            ServiceType,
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
            ServiceControl::Interrogate => ServiceControlHandlerResult::NoError,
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
        let accepted = ServiceControlAccept::STOP | ServiceControlAccept::SHUTDOWN;
        report(ServiceState::Running, accepted);
        let rqlited = crate::keep_running(&rx);
        report(ServiceState::StopPending, ServiceControlAccept::empty());
        crate::shut_down(rqlited);
        report(ServiceState::Stopped, ServiceControlAccept::empty());
    }
}
