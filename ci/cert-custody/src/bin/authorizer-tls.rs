//! Reaches the two services that ask for the client certificate only by renegotiation, in their
//! test environments, with BoringSSL (ADR-0008). Each must refuse a request without a client
//! certificate and answer the same request with the test issuer's. Prints only HTTP statuses.
//! Usage: authorizer-tls CA_FILE   (CERT_PFX_PATH and CERT_PASSWORD name the A1 certificate;
//! without CERT_PFX_PATH, only the refusals are checked)

use std::io::{Read, Write};
use std::net::{TcpStream, ToSocketAddrs};
use std::path::Path;
use std::sync::Arc;
use std::time::Duration;

use akela_ci_cert_custody::{StoreKey, boringtls, env, file};

// HEAD of a DPS that does not exist, and the service's own WSDL: neither changes anything.
const SERVICES: [(&str, &str, &str); 2] = [
    (
        "Sefin Nacional (Produção Restrita)",
        "sefin.producaorestrita.nfse.gov.br",
        "HEAD /API/SefinNacional/dps/421660220000000000000000001000000000000001",
    ),
    (
        "Ambiente Nacional (test environment)",
        "hom1.nfe.fazenda.gov.br",
        "GET /NFeDistribuicaoDFe/NFeDistribuicaoDFe.asmx?wsdl",
    ),
];

type Client<'a> = Option<(Arc<dyn StoreKey>, &'a [u8])>;

fn status(host: &str, request: &str, ca: &Path, client: Client) -> Result<u16, String> {
    let timeout = Some(Duration::from_secs(60));
    let addr = (host, 443)
        .to_socket_addrs()
        .map_err(|e| e.to_string())?
        .next()
        .ok_or("no address")?;
    let tcp = TcpStream::connect_timeout(&addr, timeout.unwrap()).map_err(|e| e.to_string())?;
    tcp.set_read_timeout(timeout).map_err(|e| e.to_string())?;
    let mut tls = boringtls::connect(tcp, host, ca, client)?;
    write!(
        tls,
        "{request} HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n"
    )
    .map_err(|e| format!("write: {e}"))?;
    let mut head = Vec::new();
    let mut buf = [0; 512];
    while head.len() < 12 {
        match tls.read(&mut buf).map_err(|e| format!("read: {e}"))? {
            0 => break,
            n => head.extend_from_slice(&buf[..n]),
        }
    }
    if boringtls::renegotiations(&tls) != 1 {
        return Err("the service did not renegotiate once".into());
    }
    std::str::from_utf8(head.get(9..12).unwrap_or_default())
        .ok()
        .and_then(|s| s.parse().ok())
        .ok_or_else(|| "no HTTP status".into())
}

fn main() {
    let ca = std::env::args()
        .nth(1)
        .expect("usage: authorizer-tls CA_FILE");
    let ca = Path::new(&ca);
    let client = std::env::var_os("CERT_PFX_PATH").map(|pfx| {
        let (key, cert) =
            file::open(Path::new(&pfx), &env("CERT_PASSWORD")).expect("open the certificate");
        (Arc::new(key) as Arc<dyn StoreKey>, cert)
    });
    let mut failed = false;
    let mut check = |name: &str, what: &str, got: Result<u16, String>, ok: fn(u16) -> bool| {
        let pass = got.as_ref().is_ok_and(|s| ok(*s));
        println!(
            "{}: {name}, {what}: {got:?}",
            if pass { "OK" } else { "FAIL" }
        );
        failed |= !pass;
    };
    for (name, host, request) in SERVICES {
        check(
            name,
            "no client certificate",
            status(host, request, ca, None),
            |s| s == 403,
        );
        if let Some((key, cert)) = &client {
            check(
                name,
                "test issuer's certificate",
                status(host, request, ca, Some((key.clone(), cert))),
                |s| s != 403 && s < 500,
            );
        }
    }
    if failed {
        std::process::exit(1);
    }
}
