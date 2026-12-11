#!/bin/sh
# Writes to OUT the certificates that verify the authorizers' servers.
# Usage: fiscal-ca.sh OUT   (needs curl, openssl and unzip)
set -eu
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
# SEFAZ servers use ICP-Brasil server certificates, which the system store lacks; hom1.nfe.fazenda.gov.br
# sends no intermediate, so its issuer comes from the AIA URL and is trusted only through the GlobalSign root.
curl -fsS -o "$work/icp.zip" https://acraiz.icpbrasil.gov.br/credenciadas/CertificadosAC-ICP-Brasil/ACcompactado.zip
mkdir "$work/icp" && unzip -q "$work/icp.zip" -d "$work/icp"
curl -fsS http://secure.globalsign.com/cacert/acserproar46ovtlsca2025.crt | openssl x509 -inform DER >"$work/serpro.pem"
{ cat "${SYSTEM_CA:-/etc/ssl/certs/ca-certificates.crt}" "$work/serpro.pem"; for f in "$work"/icp/*; do tr -d '\r' <"$f"; echo; done; } >"$1"
