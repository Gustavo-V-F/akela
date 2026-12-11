//! Negative controls: the signature check and the TLS server reject a key that does not match
//! the certificate, so a passing store test means the store's own key did the work.

use std::sync::Arc;
use std::sync::atomic::{AtomicUsize, Ordering};

use akela_ci_cert_custody::{
    Hash, StoreKey, boring_renegotiation_auth, file, fixtures, reneg_server, sign_and_verify,
    tls12_client_auth,
};

fn wrong_key_with_issuer_cert() -> (file::FileKey, Vec<u8>) {
    let (wrong, _) = file::open(&fixtures().join("removal.p12"), "test").unwrap();
    let (_, cert) = file::open(&fixtures().join("issuer.p12"), "test").unwrap();
    (wrong, cert)
}

#[test]
fn signature_from_another_key_is_rejected() {
    let (key, cert) = wrong_key_with_issuer_cert();
    assert!(sign_and_verify(&key, &cert).is_err());
}

#[test]
fn tls_client_with_another_key_is_rejected() {
    let (key, cert) = wrong_key_with_issuer_cert();
    assert!(tls12_client_auth(Arc::new(key), &cert).is_err());
}

#[test]
fn boring_client_with_another_key_is_rejected() {
    let (key, cert) = wrong_key_with_issuer_cert();
    let e = boring_renegotiation_auth(Arc::new(key), &cert).unwrap_err();
    // The client did present the certificate and sign; the server is who refused it.
    assert!(e.contains(", CertificateVerify"), "{e}");
}

struct CountingKey(AtomicUsize);

impl StoreKey for CountingKey {
    fn sign(&self, _: Hash, _: &[u8]) -> Result<Vec<u8>, String> {
        self.0.fetch_add(1, Ordering::SeqCst);
        Err("must not be asked to sign".into())
    }
}

#[test]
fn boring_client_refuses_untrusted_server() {
    let (_, cert) = wrong_key_with_issuer_cert();
    let key = Arc::new(CountingKey(AtomicUsize::new(0)));
    // The client trusts another certificate instead of the CA that signed the server's.
    let trusted = fixtures().join("issuer.crt.pem");
    let e = reneg_server::client_auth(key.clone(), &cert, &trusted).unwrap_err();
    assert!(
        e.starts_with("client handshake") && e.contains("CERTIFICATE_VERIFY_FAILED"),
        "{e}"
    );
    assert_eq!(key.0.load(Ordering::SeqCst), 0);
}
