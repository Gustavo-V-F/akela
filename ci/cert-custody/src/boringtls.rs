//! TLS 1.2 to the fiscal authorizers with BoringSSL (ADR-0008): some ask for the client
//! certificate only by renegotiation, and the issuer's key signs inside its store.

use std::net::TcpStream;
use std::path::Path;
use std::sync::Arc;

use boring::ssl::{
    PrivateKeyMethod, PrivateKeyMethodError, SslConnector, SslMethod, SslRef,
    SslSignatureAlgorithm, SslStream, SslVersion,
};
use foreign_types_shared::{ForeignType, ForeignTypeRef};

use crate::{Hash, StoreKey, err};

struct StoreSigner(Arc<dyn StoreKey>);

impl PrivateKeyMethod for StoreSigner {
    fn sign(
        &self,
        _ssl: &mut SslRef,
        input: &[u8],
        algorithm: SslSignatureAlgorithm,
        output: &mut [u8],
    ) -> Result<usize, PrivateKeyMethodError> {
        if algorithm != SslSignatureAlgorithm::RSA_PKCS1_SHA256 {
            return Err(PrivateKeyMethodError::FAILURE);
        }
        let sig = self
            .0
            .sign(Hash::Sha256, input)
            .map_err(|_| PrivateKeyMethodError::FAILURE)?;
        output
            .get_mut(..sig.len())
            .ok_or(PrivateKeyMethodError::FAILURE)?
            .copy_from_slice(&sig);
        Ok(sig.len())
    }

    // Only RSA key exchange on the server side decrypts; a client never does.
    fn decrypt(
        &self,
        _ssl: &mut SslRef,
        _input: &[u8],
        _output: &mut [u8],
    ) -> Result<usize, PrivateKeyMethodError> {
        Err(PrivateKeyMethodError::FAILURE)
    }

    // sign() never returns RETRY, so there is nothing to complete.
    fn complete(
        &self,
        _ssl: &mut SslRef,
        _output: &mut [u8],
    ) -> Result<usize, PrivateKeyMethodError> {
        Err(PrivateKeyMethodError::FAILURE)
    }
}

/// Connects to `host` over `tcp`, verifying its certificate against `ca_file`, ready to present
/// `cert_der` signed by `key` when the server asks for it, even by renegotiation.
pub fn connect(
    tcp: TcpStream,
    host: &str,
    ca_file: &Path,
    client: Option<(Arc<dyn StoreKey>, &[u8])>,
) -> Result<SslStream<TcpStream>, String> {
    let mut builder = SslConnector::builder(SslMethod::tls()).map_err(err)?;
    builder
        .set_min_proto_version(Some(SslVersion::TLS1_2))
        .map_err(err)?;
    // Renegotiation does not exist in TLS 1.3.
    builder
        .set_max_proto_version(Some(SslVersion::TLS1_2))
        .map_err(err)?;
    builder.set_ca_file(ca_file).map_err(err)?;
    if let Some((key, cert_der)) = client {
        builder
            .set_certificate_der_unchecked(cert_der)
            .map_err(err)?;
        builder.set_private_key_method(StoreSigner(key));
    }
    let connector = builder.build();
    let prefs = [boring_sys::SSL_SIGN_RSA_PKCS1_SHA256 as u16];
    // SAFETY: the context is alive and `prefs` is copied before the call returns.
    let ok = unsafe {
        boring_sys::SSL_CTX_set_signing_algorithm_prefs(
            connector.context().as_ptr(),
            prefs.as_ptr(),
            prefs.len(),
        )
    };
    if ok != 1 {
        return Err("SSL_CTX_set_signing_algorithm_prefs failed".into());
    }
    let ssl = connector
        .configure()
        .map_err(err)?
        .into_ssl(host)
        .map_err(err)?;
    // SAFETY: `ssl` is alive; the mode only takes effect after the first handshake, which has
    // already verified the server's certificate.
    unsafe {
        boring_sys::SSL_set_renegotiate_mode(
            ssl.as_ptr(),
            boring_sys::ssl_renegotiate_mode_t::ssl_renegotiate_freely,
        );
    }
    ssl.setup_connect(tcp).handshake().map_err(err)
}

/// How many renegotiations this connection completed.
pub fn renegotiations(stream: &SslStream<TcpStream>) -> i32 {
    // SAFETY: the stream keeps its SSL alive.
    unsafe { boring_sys::SSL_total_renegotiations(stream.ssl().as_ptr()) }
}
