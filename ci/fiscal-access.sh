#!/bin/sh
# Roadmap 1.3 (WI-2026-12-07-001): sends one test request to each authorizer's test environment,
# authenticated in mutual TLS with the e-CNPJ test certificate, and prints each authorizer's answer.
# Prints nothing from the certificate, its password, the CNPJ or the IE.
# Needs curl, openssl, unzip, gzip, jq, xmlsec1, xmllint, CERT_PFX_PATH, CERT_PASSWORD and CERT_IE.
set -eu
: "${CERT_PFX_PATH:?}" "${CERT_PASSWORD:?}" "${CERT_IE:?}"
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
# Every service below is SOAP 1.2 with no SOAP header: the authorities offer no REST or GraphQL API for
# them (MOC NF-e/NFC-e, CT-e 4.00 and MDF-e 3.00 at moc.sped.fazenda.pr.gov.br). The body wrapper's
# namespace (@NS@ below) is read from the service's own WSDL instead of being guessed.
soap() { # name url body-with-@NS@ [header-with-@NS@]
	http=$(call "$2?wsdl" 'text/xml')
	ns=$(grep -o 'targetNamespace="[^"]*"' "$WORK/resp" 2>/dev/null | head -1 | cut -d'"' -f2 || true)
	if [ -z "$ns" ]; then echo "FAIL: $1: WSDL not readable (HTTP $http)"; fails=$((fails + 1)); return; fi
	hdr=""; [ -z "${4:-}" ] || hdr="<soap12:Header>$4</soap12:Header>"
	printf '<?xml version="1.0" encoding="utf-8"?><soap12:Envelope xmlns:soap12="http://www.w3.org/2003/05/soap-envelope">%s<soap12:Body>%s</soap12:Body></soap12:Envelope>' \
		"$(printf '%s' "$hdr" | sed "s|@NS@|$ns|")" "$(printf '%s' "$3" | sed "s|@NS@|$ns|")" >"$WORK/req.xml"
	http=$(call "$2" 'application/soap+xml; charset=utf-8' "$WORK/req.xml")
	cstat=$(grep -o '<cStat>[0-9]*</cStat>' "$WORK/resp" 2>/dev/null | head -1 | tr -dc '0-9' || true)
	# Every cStat/xMotivo pair: an authorization answer has one for the batch and one for the document.
	# Rejections may quote access keys, which contain the CNPJ, so long digit runs are redacted.
	motivo=$(grep -o '<cStat>[0-9]*</cStat>\|<xMotivo>[^<]*</xMotivo>' "$WORK/resp" 2>/dev/null |
		awk -F'[<>]' '$2=="cStat" {s=$3} $2=="xMotivo" {printf "%scStat %s %s", sep, s, $3; sep="; "}' | sed -E 's/[0-9]{14,}/<redacted>/g' || true)
	if [ -n "$cstat" ]; then
		echo "OK: $1: HTTP $http, wsdl ns $ns, answer: $motivo"
	else
		fault=$(grep -o '<[a-z:]*Text[^>]*>[^<]*<' "$WORK/resp" 2>/dev/null | head -1 | sed 's/<[^>]*>//;s/<$//' || true)
		echo "FAIL: $1: HTTP $http, wsdl ns $ns, no cStat; ${fault:-$(head -c 300 "$WORK/resp" 2>/dev/null | tr -d '\r\n')}" | sed -E 's/[0-9]{14,}/<redacted>/g'
		fails=$((fails + 1))
	fi
}

NFE='http://www.portalfiscal.inf.br/nfe'
SEFIN=https://sefin.producaorestrita.nfse.gov.br/API/SefinNacional
if [ "${1:-status}" = status ]; then
# URLs: dfe-portal.svrs.rs.gov.br/{Nfe,Cte,Mdfe}/Servicos and portalnfce.sefaz.am.gov.br/desenvolvedor/enderecos-webservices.
soap "NF-e status (SVRS)" https://nfe-homologacao.svrs.rs.gov.br/ws/NfeStatusServico/NfeStatusServico4.asmx \
	"<nfeDadosMsg xmlns=\"@NS@\"><consStatServ xmlns=\"$NFE\" versao=\"4.00\"><tpAmb>2</tpAmb><cUF>42</cUF><xServ>STATUS</xServ></consStatServ></nfeDadosMsg>"
soap "NFC-e status (SEFAZ-AM)" https://homnfce.sefaz.am.gov.br/nfce-services/services/NfeStatusServico4 \
	"<nfeDadosMsg xmlns=\"@NS@\"><consStatServ xmlns=\"$NFE\" versao=\"4.00\"><tpAmb>2</tpAmb><cUF>13</cUF><xServ>STATUS</xServ></consStatServ></nfeDadosMsg>"
soap "CT-e status (SVRS)" https://cte-homologacao.svrs.rs.gov.br/ws/CTeStatusServicoV4/CTeStatusServicoV4.asmx \
	"<cteDadosMsg xmlns=\"@NS@\"><consStatServCTe xmlns=\"http://www.portalfiscal.inf.br/cte\" versao=\"4.00\"><tpAmb>2</tpAmb><cUF>42</cUF><xServ>STATUS</xServ></consStatServCTe></cteDadosMsg>"
# MDF-e 3.00's status request has no cUF; the SOAP header was discontinued in MOC 3.00b.
soap "MDF-e status (SVRS)" https://mdfe-homologacao.svrs.rs.gov.br/ws/MDFeStatusServico/MDFeStatusServico.asmx \
	"<mdfeDadosMsg xmlns=\"@NS@\"><consStatServMDFe xmlns=\"http://www.portalfiscal.inf.br/mdfe\" versao=\"3.00\"><tpAmb>2</tpAmb><xServ>STATUS</xServ></consStatServMDFe></mdfeDadosMsg>"
soap "Recipient documents (Ambiente Nacional)" https://hom1.nfe.fazenda.gov.br/NFeDistribuicaoDFe/NFeDistribuicaoDFe.asmx \
	"<nfeDistDFeInteresse xmlns=\"@NS@\"><nfeDadosMsg><distDFeInt xmlns=\"$NFE\" versao=\"1.01\"><tpAmb>2</tpAmb><cUFAutor>42</cUFAutor><CNPJ>$CNPJ</CNPJ><distNSU><ultNSU>000000000000000</ultNSU></distNSU></distDFeInt></nfeDadosMsg></nfeDistDFeInteresse>"

# NFS-e is REST. HEAD /dps/{id} answers any caller with a valid certificate (Manual Contribuintes Emissor
# Público API v1.2); the id (municipality 7, registration type 1, CNPJ 14, series 5, number 15) is of a DPS
# that does not exist. HEAD has no body, so two more checks show what the status means: the same request
# without a client certificate must not be served, and the API specification must list the route.
DPS="42166022${CNPJ}00001000000000000001"
http=$(curl -sS -m 60 -I --cert "$WORK/cert.pem" --key "$WORK/key.pem" --cacert "$WORK/ca.pem" -o /dev/null -w '%{http_code}' "$SEFIN/dps/$DPS" || true)
nocert=$(curl -sS -m 60 -I --cacert "$WORK/ca.pem" -o /dev/null -w '%{http_code}' "$SEFIN/dps/$DPS" 2>/dev/null || true)
if [ "$http" != 000 ] && [ "$nocert" != "$http" ]; then
	echo "OK: NFS-e (Sefin Nacional, Produção Restrita): HTTP $http with the test certificate, HTTP $nocert without a client certificate"
else echo "FAIL: NFS-e (Sefin Nacional, Produção Restrita): HTTP $http with the test certificate, HTTP $nocert without"; fails=$((fails + 1)); fi

# The docs page (ReDoc with redoc-try) names the specification in initTry({ openApi: '...' }).
spec() { curl -sS -m 60 --cert "$WORK/cert.pem" --key "$WORK/key.pem" --cacert "$WORK/ca.pem" -o "$WORK/$1" -w '%{http_code}' "$2" || true; }
dhttp=$(spec docs.html "$SEFIN/docs/index")
url=$(grep -o "openApi: *['\"][^'\"]*" "$WORK/docs.html" 2>/dev/null | head -1 | sed "s/^[^'\"]*['\"]//" || true)
case "$url" in https://sefin.producaorestrita.nfse.gov.br/*) shttp=$(spec api.json "$url") ;; *) shttp="not fetched" ;; esac # never another host
if [ "$shttp" = 200 ] && grep -q '"paths"' "$WORK/api.json"; then
	routes=$(grep -o '"/[^"]*"[[:space:]]*:' "$WORK/api.json" | cut -d'"' -f2 | sort -u | tr '\n' ' ')
	if printf '%s' "$routes" | grep -q '/dps/{[^}]*}'; then echo "OK: NFS-e API specification ($url) lists the DPS route; routes: $routes"
	else echo "FAIL: NFS-e API specification ($url) has no /dps/{id} route; routes: $routes"; fails=$((fails + 1)); fi
else echo "FAIL: NFS-e API specification not read (docs page HTTP $dhttp, spec URL '${url:-none}', HTTP $shttp)"; fails=$((fails + 1)); fi


else
# MDF-e, NFC-e and NFS-e: one authorization request each, since a status query cannot show whether the issuer
# may issue there. A rejection is an answer too; only a missing cStat counts as a failure.
. "$(dirname "$0")/fiscal-docs.sh"
# An MDF-e stays open until its encerramento event, and SVRS refuses another one for the same plate and
# unloading UF while it is (611, which names the open key and protocol). Each run closes what it
# authorizes, and first closes an MDF-e left open by an earlier run.
MDFE_WS=https://mdfe-homologacao.svrs.rs.gov.br/ws
mdfe_send() {
	soap "MDF-e authorization (SVRS)" "$MDFE_WS/MDFeRecepcaoSinc/MDFeRecepcaoSinc.asmx" \
		"<mdfeDadosMsg xmlns=\"@NS@\">$(gzip -c "$WORK/mdfe.xml" | base64 -w0)</mdfeDadosMsg>"
	last=$(grep -o '<cStat>[0-9]*' "$WORK/resp" 2>/dev/null | tail -1 | tr -dc '0-9' || true)
}
mdfe_close() { # key protocol
	if encerra "$1" "$2"; then
		soap "MDF-e encerramento (SVRS)" "$MDFE_WS/MDFeRecepcaoEvento/MDFeRecepcaoEvento.asmx" "<mdfeDadosMsg xmlns=\"@NS@\">$(cat "$WORK/enc.xml")</mdfeDadosMsg>"
	else fails=$((fails + 1)); fi
}
if mdfe; then
	mdfe_send
	if [ "$last" = 611 ]; then
		open=$(grep -o 'Encerrada:[0-9]\{44\}' "$WORK/resp" | head -1 | cut -d: -f2 || true)
		prot=$(grep -o 'NroProtocolo:[0-9]*' "$WORK/resp" | head -1 | cut -d: -f2 || true)
		if [ -n "$open" ] && [ -n "$prot" ]; then
			mdfe_close "$open" "$prot"
			if mdfe; then mdfe_send; else fails=$((fails + 1)); fi
		else echo "FAIL: MDF-e: 611 without the open MDF-e's key and protocol"; fails=$((fails + 1)); fi
	fi
	if [ "$last" = 100 ]; then mdfe_close "$MDFE_KEY" "$(grep -o '<nProt>[0-9]*' "$WORK/resp" | tail -1 | tr -dc '0-9')"; fi
else fails=$((fails + 1)); fi
if nfce; then
	ENVI="<enviNFe xmlns=\"$NFE\" versao=\"4.00\"><idLote>1</idLote><indSinc>1</indSinc>$(cat "$WORK/nfce.xml")</enviNFe>"
	# SEFAZ-AM's developer homologação takes any issuer in the country without credentialing
	# (portalnfce.sefaz.am.gov.br/desenvolvedor/ambiente-de-homologacao-para-desenvolvedores); its main
	# homologação answers 203 to an issuer without an AM registration. The developer service predates the
	# 4.00 WSDLs and so still requires the nfeCabecMsg SOAP header.
	soap "NFC-e authorization (SEFAZ-AM developer environment)" https://homnfce.sefaz.am.gov.br/nfce-services-nac/services/NfeAutorizacao \
		"<nfeDadosMsg xmlns=\"@NS@\">$ENVI</nfeDadosMsg>" \
		"<nfeCabecMsg xmlns=\"@NS@\"><cUF>13</cUF><versaoDados>4.00</versaoDados></nfeCabecMsg>"
else fails=$((fails + 1)); fi
# NFS-e: one DPS sent to POST /nfse, GZip + Base64 in the JSON field that Sefin Nacional's own
# specification (the URL its docs page names) declares for that request.
if dps; then
	curl -sS -m 60 --cert "$WORK/cert.pem" --key "$WORK/key.pem" --cacert "$WORK/ca.pem" -o "$WORK/api.json" \
		https://sefin.producaorestrita.nfse.gov.br/SefinNacional/swagger/docs/v1 || true
	ref=$(jq -r '.paths["/nfse"].post | ((.parameters // [])[] | select(.in == "body") | .schema), (.requestBody.content // {} | .[].schema) | ."$ref" // empty' "$WORK/api.json" 2>/dev/null | head -1 || true)
	field=$(jq -r --arg r "${ref#'#/'}" 'getpath($r | split("/")) | .properties // {} | keys[]' "$WORK/api.json" 2>/dev/null | grep -i dps | head -1 || true)
	if [ -z "$field" ]; then echo "FAIL: NFS-e authorization: no DPS field for POST /nfse in the specification (body schema '${ref:-none}')"; fails=$((fails + 1))
	else
		jq -n --arg f "$field" --arg v "$(gzip -c "$WORK/dps.xml" | base64 -w0)" '{($f): $v}' >"$WORK/dps.json"
		http=$(call "$SEFIN/nfse" application/json "$WORK/dps.json")
		answer=$(jq -c '[.. | objects | with_entries(select(.key | test("^(codigo|descricao|complemento|chaveAcesso|idDps)$"; "i"))) | select(length > 0)]' "$WORK/resp" 2>/dev/null ||
			head -c 300 "$WORK/resp" 2>/dev/null | tr -d '\r\n' || true)
		if [ "$http" != 000 ] && [ -n "$answer" ]; then echo "OK: NFS-e authorization (Sefin Nacional, Produção Restrita): HTTP $http, field $field, answer: $answer" | sed -E 's/[0-9]{14,}/<redacted>/g'
		else echo "FAIL: NFS-e authorization (Sefin Nacional, Produção Restrita): HTTP $http, no answer"; fails=$((fails + 1)); fi
	fi
else fails=$((fails + 1)); fi
fi
[ "$fails" -eq 0 ] || { echo "$fails authorizer(s) gave no answer"; exit 1; }
