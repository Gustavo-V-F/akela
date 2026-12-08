#!/bin/sh
# Roadmap 1.3 (WI-2026-12-07-001): sends one test request to each authorizer's test environment,
# authenticated in mutual TLS with the e-CNPJ test certificate, and prints each authorizer's answer.
# Prints nothing from the certificate, its password, the CNPJ or the IE.
# Needs curl, openssl, unzip, CERT_PFX_PATH and CERT_PASSWORD.
set -eu
: "${CERT_PFX_PATH:?}" "${CERT_PASSWORD:?}"
umask 077
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT

p12() { openssl pkcs12 -in "$CERT_PFX_PATH" -passin env:CERT_PASSWORD "$@"; }
p12 -clcerts -nokeys -out "$WORK/cert.pem"
p12 -nocerts -nodes -out "$WORK/key.pem"
# An e-CNPJ's subject CN ends with ":<CNPJ>".
CNPJ=$(openssl x509 -in "$WORK/cert.pem" -noout -subject -nameopt multiline | sed -n 's/.*commonName *= .*:\([0-9]\{14\}\)$/\1/p')
[ -n "$CNPJ" ] || { echo "FAIL: no CNPJ in the certificate's CN"; exit 1; }

# SEFAZ servers use ICP-Brasil server certificates, which the system store lacks; hom1.nfe.fazenda.gov.br
# sends no intermediate, so its issuer comes from the AIA URL and is trusted only through the GlobalSign root.
curl -fsS -o "$WORK/icp.zip" https://acraiz.icpbrasil.gov.br/credenciadas/CertificadosAC-ICP-Brasil/ACcompactado.zip
mkdir "$WORK/icp" && unzip -q "$WORK/icp.zip" -d "$WORK/icp"
curl -fsS http://secure.globalsign.com/cacert/acserproar46ovtlsca2025.crt | openssl x509 -inform DER >"$WORK/serpro.pem"
{ cat "${SYSTEM_CA:-/etc/ssl/certs/ca-certificates.crt}" "$WORK/serpro.pem"; for f in "$WORK"/icp/*; do tr -d '\r' <"$f"; echo; done; } >"$WORK/ca.pem"

call() { # url content-type [body-file]: prints the HTTP status, writes the response to $WORK/resp
	set -- "$1" "$2" "${3:-}"
	if [ -n "$3" ]; then data="--data-binary @$3"; else data=""; fi
	# shellcheck disable=SC2086
	curl -sS -m 60 --cert "$WORK/cert.pem" --key "$WORK/key.pem" --cacert "$WORK/ca.pem" \
		-H "Content-Type: $2" $data -o "$WORK/resp" -w '%{http_code}' "$1" || true
}

fails=0
soap() { # name url header-xml body-xml
	envelope="<?xml version=\"1.0\" encoding=\"utf-8\"?><soap12:Envelope xmlns:soap12=\"http://www.w3.org/2003/05/soap-envelope\">"
	[ -z "$3" ] || envelope="$envelope<soap12:Header>$3</soap12:Header>"
	printf '%s<soap12:Body>%s</soap12:Body></soap12:Envelope>' "$envelope" "$4" >"$WORK/req.xml"
	http=$(call "$2" 'application/soap+xml; charset=utf-8' "$WORK/req.xml")
	cstat=$(grep -o '<cStat>[0-9]*</cStat>' "$WORK/resp" 2>/dev/null | head -1 | tr -dc '0-9' || true)
	motivo=$(grep -o '<xMotivo>[^<]*</xMotivo>' "$WORK/resp" 2>/dev/null | head -1 | sed 's/<[^>]*>//g' || true)
	if [ -n "$cstat" ]; then
		echo "OK: $1: HTTP $http, cStat $cstat, xMotivo: $motivo"
	else
		fault=$(grep -o '<[a-z:]*Text[^>]*>[^<]*<' "$WORK/resp" 2>/dev/null | head -1 | sed 's/<[^>]*>//;s/<$//' || true)
		echo "FAIL: $1: HTTP $http, no cStat; ${fault:-$(head -c 300 "$WORK/resp" 2>/dev/null | tr -d '\r\n')}"
		fails=$((fails + 1))
	fi
}

NFE='http://www.portalfiscal.inf.br/nfe'
soap "NF-e status (SVRS)" https://nfe-homologacao.svrs.rs.gov.br/ws/NfeStatusServico/NfeStatusServico4.asmx "" \
	"<nfeDadosMsg xmlns=\"$NFE/wsdl/NFeStatusServico4\"><consStatServ xmlns=\"$NFE\" versao=\"4.00\"><tpAmb>2</tpAmb><cUF>42</cUF><xServ>STATUS</xServ></consStatServ></nfeDadosMsg>"
soap "NFC-e status (SEFAZ-AM)" https://homnfce.sefaz.am.gov.br/nfce-services/services/NfeStatusServico4 "" \
	"<nfeDadosMsg xmlns=\"$NFE/wsdl/NFeStatusServico4\"><consStatServ xmlns=\"$NFE\" versao=\"4.00\"><tpAmb>2</tpAmb><cUF>13</cUF><xServ>STATUS</xServ></consStatServ></nfeDadosMsg>"
CTE='http://www.portalfiscal.inf.br/cte'
soap "CT-e status (SVRS)" https://cte-homologacao.svrs.rs.gov.br/ws/CTeStatusServicoV4/CTeStatusServicoV4.asmx "" \
	"<cteDadosMsg xmlns=\"$CTE/wsdl/CTeStatusServicoV4\"><consStatServCTe xmlns=\"$CTE\" versao=\"4.00\"><tpAmb>2</tpAmb><cUF>42</cUF><xServ>STATUS</xServ></consStatServCTe></cteDadosMsg>"
MDFE='http://www.portalfiscal.inf.br/mdfe'
soap "MDF-e status (SVRS)" https://mdfe-homologacao.svrs.rs.gov.br/ws/MDFeStatusServico/MDFeStatusServico.asmx \
	"<mdfeCabecMsg xmlns=\"$MDFE/wsdl/MDFeStatusServico\"><cUF>42</cUF><versaoDados>3.00</versaoDados></mdfeCabecMsg>" \
	"<mdfeDadosMsg xmlns=\"$MDFE/wsdl/MDFeStatusServico\"><consStatServMDFe xmlns=\"$MDFE\" versao=\"3.00\"><tpAmb>2</tpAmb><xServ>STATUS</xServ></consStatServMDFe></mdfeDadosMsg>"
soap "Recipient documents (Ambiente Nacional)" https://hom1.nfe.fazenda.gov.br/NFeDistribuicaoDFe/NFeDistribuicaoDFe.asmx "" \
	"<nfeDistDFeInteresse xmlns=\"$NFE/wsdl/NFeDistribuicaoDFe\"><nfeDadosMsg><distDFeInt xmlns=\"$NFE\" versao=\"1.01\"><tpAmb>2</tpAmb><cUFAutor>42</cUFAutor><CNPJ>$CNPJ</CNPJ><distNSU><ultNSU>000000000000000</ultNSU></distNSU></distDFeInt></nfeDadosMsg></nfeDistDFeInteresse>"

# NFS-e: a query for an access key that cannot exist; any HTTP answer from Sefin Nacional proves access.
KEY=00000000000000000000000000000000000000000000000000
http=$(call "https://sefin.producaorestrita.nfse.gov.br/API/SefinNacional/nfse/$KEY" 'application/json')
body=$(head -c 300 "$WORK/resp" 2>/dev/null | tr -d '\r\n')
if [ "$http" != 000 ]; then echo "OK: NFS-e (Sefin Nacional, Produção Restrita): HTTP $http, $body"
else echo "FAIL: NFS-e (Sefin Nacional, Produção Restrita): no HTTP answer"; fails=$((fails + 1)); fi

[ "$fails" -eq 0 ] || { echo "$fails authorizer(s) gave no answer"; exit 1; }
