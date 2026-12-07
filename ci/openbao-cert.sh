#!/bin/sh
# Proves a CI job read the e-CNPJ test certificate from OpenBao: the PKCS#12 opens with its password
# and its private key matches its certificate, and the issuer's state registration (IE) is present.
# Prints nothing from the certificate except its expiry, and nothing from the IE.
# Needs openssl, CERT_PFX_PATH, CERT_PASSWORD and CERT_IE.
set -eu
: "${CERT_PFX_PATH:?}" "${CERT_PASSWORD:?}" "${CERT_IE:?}"
# The IE goes into the XML as digits only.
case "$CERT_IE" in *[!0-9]*) echo "FAIL: the IE must hold digits only"; exit 1 ;; esac
p12() { openssl pkcs12 -in "$CERT_PFX_PATH" -passin env:CERT_PASSWORD "$@"; }

# Fails on a wrong password or a corrupt file; the pipelines below would hide that.
p12 -noout -nodes
key=$(p12 -nocerts -nodes | openssl pkey -pubout | openssl sha256)
crt=$(p12 -clcerts -nokeys | openssl x509 -pubkey -noout | openssl sha256)
[ "$key" = "$crt" ] || { echo "FAIL: the private key does not match the certificate"; exit 1; }
p12 -clcerts -nokeys | openssl x509 -noout -checkend 0 >/dev/null || { echo "FAIL: the certificate has expired"; exit 1; }
echo "OK: certificate, key and IE readable; $(p12 -clcerts -nokeys | openssl x509 -noout -enddate)"
