//! A loopback TLS 1.2 server (`openssl s_server`) that asks for the client certificate only by
//! renegotiation, after it reads the request, as Sefin Nacional and the Ambiente Nacional do.

use std::io::{Read, Write};
use std::net::{Ipv4Addr, TcpListener, TcpStream};
use std::path::Path;
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use crate::{StoreKey, boringtls, err, fixtures};

const TIMEOUT: Duration = Duration::from_secs(30);

struct Server {
    child: Child,
    stdin: ChildStdin,
    port: u16,
    log: Arc<Mutex<String>>,
}

impl Drop for Server {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

impl Server {
    fn start() -> Result<Self, String> {
        let dir = fixtures();
        // shortcut: the port may be taken before s_server binds it; acceptable on loopback in CI.
        let port = TcpListener::bind((Ipv4Addr::LOCALHOST, 0))
            .and_then(|l| l.local_addr())
            .map_err(err)?
            .port();
        let openssl = std::env::var("CUSTODY_OPENSSL").unwrap_or_else(|_| "openssl".into());
        let mut child = Command::new(openssl)
            .current_dir(&dir)
            .args(["s_server", "-accept", &port.to_string(), "-naccept", "1"])
            .args(["-cert", "server.crt.pem", "-key", "server.key.pem"])
            .args([
                "-CAfile",
                "ca.pem",
                "-verify_return_error",
                "-tls1_2",
                "-msg",
            ])
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .map_err(|e| format!("openssl s_server: {e}"))?;
        let log = Arc::new(Mutex::new(String::new()));
        let outputs: [Box<dyn Read + Send>; 2] = [
            Box::new(child.stdout.take().unwrap()),
            Box::new(child.stderr.take().unwrap()),
        ];
        for mut out in outputs {
            let log = log.clone();
            std::thread::spawn(move || {
                let mut buf = [0; 4096];
                while let Ok(n @ 1..) = out.read(&mut buf) {
                    log.lock()
                        .unwrap()
                        .push_str(&String::from_utf8_lossy(&buf[..n]));
                }
            });
        }
        let stdin = child.stdin.take().unwrap();
        let server = Server {
            child,
            stdin,
            port,
            log,
        };
        server.wait_for("ACCEPT")?;
        Ok(server)
    }

    fn log(&self) -> String {
        self.log.lock().unwrap().clone()
    }

    fn wait_for(&self, text: &str) -> Result<(), String> {
        let start = Instant::now();
        while !self.log().contains(text) {
            if start.elapsed() > TIMEOUT {
                return Err(format!("server never logged {text:?}:\n{}", self.log()));
            }
            std::thread::sleep(Duration::from_millis(20));
        }
        Ok(())
    }

    fn type_line(&mut self, line: &str) -> Result<(), String> {
        self.stdin
            .write_all(format!("{line}\n").as_bytes())
            .and_then(|()| self.stdin.flush())
            .map_err(err)
    }
}

/// Connects with BoringSSL and sends a request; the server then asks for the client certificate
/// by renegotiation and answers only once `key` has proven `cert_der`. `ca_file` is what the
/// client trusts.
pub fn client_auth(key: Arc<dyn StoreKey>, cert_der: &[u8], ca_file: &Path) -> Result<(), String> {
    let mut server = Server::start()?;
    let tcp = TcpStream::connect((Ipv4Addr::LOCALHOST, server.port)).map_err(err)?;
    tcp.set_read_timeout(Some(TIMEOUT)).map_err(err)?;
    let mut stream = boringtls::connect(tcp, "127.0.0.1", ca_file, Some((key, cert_der)))
        .map_err(|e| format!("client handshake: {e}"))?;
    stream.write_all(b"ping\n").map_err(err)?;
    server.wait_for("ping")?;
    if server.log().contains("CertificateRequest") {
        return Err("the server asked for the certificate before renegotiating".into());
    }
    server.type_line("R")?; // s_server: renegotiate and request the client certificate

    // The client answers the renegotiation inside read().
    let client = std::thread::spawn(move || -> Result<i32, String> {
        let mut buf = [0; 5];
        stream
            .read_exact(&mut buf)
            .map_err(|e| format!("client read: {e}"))?;
        if &buf != b"done\n" {
            return Err(format!("unexpected answer {buf:?}"));
        }
        Ok(boringtls::renegotiations(&stream))
    });
    let start = Instant::now();
    while !client.is_finished() && !server.log().contains(", CertificateVerify") {
        if start.elapsed() > TIMEOUT {
            break;
        }
        std::thread::sleep(Duration::from_millis(20));
    }
    if server.log().contains(", CertificateVerify") {
        // Fails when the server has already refused the certificate; the client's read says why.
        let _ = server.type_line("done");
    }
    let renegotiated = client
        .join()
        .map_err(|_| "client thread panicked".to_string())?
        .map_err(|e| format!("{e}; server:\n{}", server.log()))?;
    if renegotiated != 1 {
        return Err(format!("{renegotiated} renegotiations instead of 1"));
    }
    if !server.log().contains(", CertificateVerify") {
        return Err("the client never proved its key".into());
    }
    Ok(())
}
