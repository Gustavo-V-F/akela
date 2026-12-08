# Sourced by ci/fiscal-access.sh. Builds, signs and schema-validates one MDF-e, one NFC-e and one DPS for the
# authorizers' test environments (roadmap 1.3, WI-2026-12-07-001). Layouts: MOC MDF-e 3.00b and NF-e/NFC-e
# MOC 7.0 with NT 2025.001/2025.002, NFS-e Anexo I v1.01; schemas: the official packages downloaded below.
# Needs WORK (with cert.pem, key.pem and ca.pem), CNPJ, CERT_IE, xmlsec1, xmllint, curl, unzip and gzip.

# shortcut: fixed test addresses, vehicle and driver; the product takes them from the Location's data.
# The test issuer is an MEI (Simples Nacional) in São José (SC).
MUN_SC=4216602 XMUN_SC="SAO JOSE" MUN_AM=1302603 XMUN_AM=MANAUS

dv11() { # access-key check digit: modulo 11, weights 2..9 from the right, remainder 0 or 1 gives 0
	printf '%s\n' "$1" | awk '{s=0;w=2;for(i=length($0);i>0;i--){s+=substr($0,i,1)*w;w=(w==9)?2:w+1};r=s%11;print (r<2)?0:11-r}'
}
digits() { od -An -N8 -tu1 /dev/urandom | tr -s ' ' '\n' | grep . | awk '{printf "%d", $1 % 10}' | cut -c1-"$1"; }
# xmlsec1 signs a template appended to the document: RSA-SHA1, SHA-1 digest, enveloped + C14N, and only
# the end-entity certificate in KeyInfo (MOC: no X509IssuerSerial, X509SubjectName or chain).
sign() { # file node-namespace root-name reference-id [signed-node-name, default inf<root-name>]
	tmpl="<Signature xmlns=\"http://www.w3.org/2000/09/xmldsig#\"><SignedInfo><CanonicalizationMethod Algorithm=\"http://www.w3.org/TR/2001/REC-xml-c14n-20010315\"/><SignatureMethod Algorithm=\"http://www.w3.org/2000/09/xmldsig#rsa-sha1\"/><Reference URI=\"#$4\"><Transforms><Transform Algorithm=\"http://www.w3.org/2000/09/xmldsig#enveloped-signature\"/><Transform Algorithm=\"http://www.w3.org/TR/2001/REC-xml-c14n-20010315\"/></Transforms><DigestMethod Algorithm=\"http://www.w3.org/2000/09/xmldsig#sha1\"/><DigestValue/></Reference></SignedInfo><SignatureValue/><KeyInfo><X509Data><X509Certificate/></X509Data></KeyInfo></Signature>"
	sed "s|</$3>\$|$tmpl</$3>|" "$1" >"$1.tmpl"
	xmlsec1 --sign --lax-key-search --privkey-pem "$WORK/key.pem,$WORK/cert.pem" --id-attr:Id "$2:${5:-inf$3}" --output "$1" "$1.tmpl" 2>"$1.err" ||
		{ echo "FAIL: signing $3: $(cat "$1.err")"; return 1; }
	# xmlsec1 adds a declaration and line breaks inside base64 values; the authorizers accept neither.
	sed '1{/^<?xml/d}' "$1" | tr -d '\r\n' >"$1.flat" && mv "$1.flat" "$1"
}
schemas() { # downloads and unzips the official SVRS schema packages once
	[ -d "$WORK/xsd" ] && return
	mkdir -p "$WORK/xsd/mdfe" "$WORK/xsd/nfe"
	for p in "MDFE PL_MDFe_300b_NT012025_1.04.zip mdfe" "NFE PL_010i_v1.02.zip nfe"; do
		set -- $p
		curl -fsS --cacert "$WORK/ca.pem" -o "$WORK/xsd/$3.zip" \
			"https://dfe-portal.svrs.rs.gov.br/$1/DownloadArquivoEstatico/?sistema=$1&tipoArquivo=2&nomeArquivo=$2"
		unzip -q -o "$WORK/xsd/$3.zip" -d "$WORK/xsd/$3"
	done
	curl -fsS --cacert "$WORK/ca.pem" -o "$WORK/xsd/nfse.zip" \
		https://www.gov.br/nfse/pt-br/biblioteca/documentacao-tecnica/producao-restrita/esquemas-xsd-producao-restrita-20261124.zip
	unzip -q -o "$WORK/xsd/nfse.zip" -d "$WORK/xsd/nfse"
}
valid() { # file xsd-name: validates against the first schema of that name in the packages
	xsd=$(find "$WORK/xsd" -name "$2" | head -1)
	[ -n "$xsd" ] || { echo "FAIL: schema $2 not in the package"; return 1; }
	xmllint --noout --schema "$xsd" "$1" 2>"$1.xsd.err" || { echo "FAIL: $(basename "$1") against $2:"; grep -v 'validates$' "$1.xsd.err" | head -10; return 1; }
}

mdfe() { # writes the signed MDF-e to $WORK/mdfe.xml and sets MDFE_KEY
	aamm=$(date -u +%y%m) n=$(( $(date +%s) % 900000000 + 1 )) c=$(digits 8)
	base="42$aamm${CNPJ}58001$(printf %09d "$n")1$c"
	MDFE_KEY="$base$(dv11 "$base")"
	nfe_base="42$aamm${CNPJ}55001$(printf %09d "$n")1$(digits 8)"
	nfe_key="$nfe_base$(dv11 "$nfe_base")"
	cat >"$WORK/mdfe.xml" <<-EOF
	<MDFe xmlns="http://www.portalfiscal.inf.br/mdfe"><infMDFe versao="3.00" Id="MDFe$MDFE_KEY"><ide><cUF>42</cUF><tpAmb>2</tpAmb><tpEmit>2</tpEmit><mod>58</mod><serie>1</serie><nMDF>$n</nMDF><cMDF>$c</cMDF><cDV>$(dv11 "$base")</cDV><modal>1</modal><dhEmi>$DH_EMI</dhEmi><tpEmis>1</tpEmis><procEmi>0</procEmi><verProc>akela-ci</verProc><UFIni>SC</UFIni><UFFim>SC</UFFim><infMunCarrega><cMunCarrega>$MUN_SC</cMunCarrega><xMunCarrega>$XMUN_SC</xMunCarrega></infMunCarrega></ide><emit><CNPJ>$CNPJ</CNPJ><IE>$CERT_IE</IE><xNome>$XNOME</xNome><enderEmit><xLgr>RUA TESTE</xLgr><nro>1</nro><xBairro>CENTRO</xBairro><cMun>$MUN_SC</cMun><xMun>$XMUN_SC</xMun><UF>SC</UF></enderEmit></emit><infModal versaoModal="3.00"><rodo><veicTracao><placa>ABC1D23</placa><tara>5000</tara><condutor><xNome>MOTORISTA TESTE</xNome><CPF>12345678909</CPF></condutor><tpRod>02</tpRod><tpCar>02</tpCar><UF>SC</UF></veicTracao></rodo></infModal><infDoc><infMunDescarga><cMunDescarga>$MUN_SC</cMunDescarga><xMunDescarga>$XMUN_SC</xMunDescarga><infNFe><chNFe>$nfe_key</chNFe></infNFe></infMunDescarga></infDoc><tot><qNFe>1</qNFe><vCarga>10.00</vCarga><cUnid>01</cUnid><qCarga>10.0000</qCarga></tot></infMDFe><infMDFeSupl><qrCodMDFe>https://dfe-portal.svrs.rs.gov.br/mdfe/qrCode?chMDFe=$MDFE_KEY&amp;tpAmb=2</qrCodMDFe></infMDFeSupl></MDFe>
	EOF
	tr -d '\r\n' <"$WORK/mdfe.xml" >"$WORK/mdfe.tmp" && mv "$WORK/mdfe.tmp" "$WORK/mdfe.xml"
	sign "$WORK/mdfe.xml" http://www.portalfiscal.inf.br/mdfe MDFe "MDFe$MDFE_KEY" && schemas && valid "$WORK/mdfe.xml" mdfe_v3.00.xsd || return 1
	# The modal travels as xs:any; it has its own schema.
	sed 's|.*<rodo>|<rodo xmlns="http://www.portalfiscal.inf.br/mdfe">|;s|</rodo>.*|</rodo>|' "$WORK/mdfe.xml" >"$WORK/rodo.xml"
	valid "$WORK/rodo.xml" mdfeModalRodoviario_v3.00.xsd || return 1
}

encerra() { # MDF-e-key protocol: writes the signed encerramento event (110112) for that MDF-e to $WORK/enc.xml
	# Id: "ID" + tpEvento + key + nSeqEvento. Closed where the test MDF-e unloads (São José, SC), today.
	# dhEvento is taken now, not from DH_EMI, so it follows the authorization of an MDF-e sent seconds before.
	id="ID110112${1}001" dh="$(date -u -d "@$(( $(date +%s) - 10800 ))" +%Y-%m-%dT%H:%M:%S)-03:00"
	cat >"$WORK/enc.xml" <<-EOF
	<eventoMDFe xmlns="http://www.portalfiscal.inf.br/mdfe" versao="3.00"><infEvento Id="$id"><cOrgao>42</cOrgao><tpAmb>2</tpAmb><CNPJ>$CNPJ</CNPJ><chMDFe>$1</chMDFe><dhEvento>$dh</dhEvento><tpEvento>110112</tpEvento><nSeqEvento>1</nSeqEvento><detEvento versaoEvento="3.00"><evEncMDFe><descEvento>Encerramento</descEvento><nProt>$2</nProt><dtEnc>$(echo "$dh" | cut -c1-10)</dtEnc><cUF>42</cUF><cMun>$MUN_SC</cMun></evEncMDFe></detEvento></infEvento></eventoMDFe>
	EOF
	tr -d '\r\n' <"$WORK/enc.xml" >"$WORK/enc.tmp" && mv "$WORK/enc.tmp" "$WORK/enc.xml"
	sign "$WORK/enc.xml" http://www.portalfiscal.inf.br/mdfe eventoMDFe "$id" infEvento && schemas && valid "$WORK/enc.xml" eventoMDFe_v3.00.xsd || return 1
	# The event detail travels as xs:any; it has its own schema.
	sed 's|.*<evEncMDFe>|<evEncMDFe xmlns="http://www.portalfiscal.inf.br/mdfe">|;s|</evEncMDFe>.*|</evEncMDFe>|' "$WORK/enc.xml" >"$WORK/evenc.xml"
	valid "$WORK/evenc.xml" evEncMDFe_v3.00.xsd || return 1
}

nfce() { # writes the signed NFC-e to $WORK/nfce.xml and sets NFCE_KEY; QR code v3 online (NT 2025.001)
	aamm=$(date -u +%y%m) n=$(( $(date +%s) % 900000000 + 1 )) c=$(digits 8)
	base="13$aamm${CNPJ}65001$(printf %09d "$n")1$c"
	NFCE_KEY="$base$(dv11 "$base")"
	cat >"$WORK/nfce.xml" <<-EOF
	<NFe xmlns="http://www.portalfiscal.inf.br/nfe"><infNFe versao="4.00" Id="NFe$NFCE_KEY"><ide><cUF>13</cUF><cNF>$c</cNF><natOp>VENDA</natOp><mod>65</mod><serie>1</serie><nNF>$n</nNF><dhEmi>$DH_EMI</dhEmi><tpNF>1</tpNF><idDest>1</idDest><cMunFG>$MUN_AM</cMunFG><tpImp>4</tpImp><tpEmis>1</tpEmis><cDV>$(dv11 "$base")</cDV><tpAmb>2</tpAmb><finNFe>1</finNFe><indFinal>1</indFinal><indPres>1</indPres><procEmi>0</procEmi><verProc>akela-ci</verProc></ide><emit><CNPJ>$CNPJ</CNPJ><xNome>$XNOME</xNome><enderEmit><xLgr>RUA TESTE</xLgr><nro>1</nro><xBairro>CENTRO</xBairro><cMun>$MUN_AM</cMun><xMun>$XMUN_AM</xMun><UF>AM</UF><CEP>69000000</CEP><cPais>1058</cPais><xPais>BRASIL</xPais></enderEmit><IE>$CERT_IE</IE><CRT>1</CRT></emit><det nItem="1"><prod><cProd>1</cProd><cEAN>SEM GTIN</cEAN><xProd>NOTA FISCAL EMITIDA EM AMBIENTE DE HOMOLOGACAO - SEM VALOR FISCAL</xProd><NCM>94036000</NCM><CFOP>5102</CFOP><uCom>UN</uCom><qCom>1.0000</qCom><vUnCom>10.00</vUnCom><vProd>10.00</vProd><cEANTrib>SEM GTIN</cEANTrib><uTrib>UN</uTrib><qTrib>1.0000</qTrib><vUnTrib>10.00</vUnTrib><indTot>1</indTot></prod><imposto><ICMS><ICMSSN102><orig>0</orig><CSOSN>102</CSOSN></ICMSSN102></ICMS><IBSCBS><CST>000</CST><cClassTrib>000001</cClassTrib><gIBSCBS><vBC>10.00</vBC><gIBSUF><pIBSUF>0.1000</pIBSUF><vIBSUF>0.01</vIBSUF></gIBSUF><gIBSMun><pIBSMun>0.0000</pIBSMun><vIBSMun>0.00</vIBSMun></gIBSMun><vIBS>0.01</vIBS><gCBS><pCBS>0.9000</pCBS><vCBS>0.09</vCBS></gCBS></gIBSCBS></IBSCBS></imposto></det><total><ICMSTot><vBC>0.00</vBC><vICMS>0.00</vICMS><vICMSDeson>0.00</vICMSDeson><vFCP>0.00</vFCP><vBCST>0.00</vBCST><vST>0.00</vST><vFCPST>0.00</vFCPST><vFCPSTRet>0.00</vFCPSTRet><vProd>10.00</vProd><vFrete>0.00</vFrete><vSeg>0.00</vSeg><vDesc>0.00</vDesc><vII>0.00</vII><vIPI>0.00</vIPI><vIPIDevol>0.00</vIPIDevol><vPIS>0.00</vPIS><vCOFINS>0.00</vCOFINS><vOutro>0.00</vOutro><vNF>10.00</vNF></ICMSTot><IBSCBSTot><vBCIBSCBS>10.00</vBCIBSCBS><gIBS><gIBSUF><vDif>0.00</vDif><vDevTrib>0.00</vDevTrib><vIBSUF>0.01</vIBSUF></gIBSUF><gIBSMun><vDif>0.00</vDif><vDevTrib>0.00</vDevTrib><vIBSMun>0.00</vIBSMun></gIBSMun><vIBS>0.01</vIBS><vCredPres>0.00</vCredPres><vCredPresCondSus>0.00</vCredPresCondSus></gIBS><gCBS><vDif>0.00</vDif><vDevTrib>0.00</vDevTrib><vCBS>0.09</vCBS><vCredPres>0.00</vCredPres><vCredPresCondSus>0.00</vCredPresCondSus></gCBS></IBSCBSTot></total><transp><modFrete>9</modFrete></transp><pag><detPag><tPag>01</tPag><vPag>10.00</vPag></detPag></pag></infNFe><infNFeSupl><qrCode>https://sistemas.sefaz.am.gov.br/nfceweb-hom/consultarNFCe.jsp?p=$NFCE_KEY|3|2</qrCode><urlChave>www.sefaz.am.gov.br/nfce/consulta</urlChave></infNFeSupl></NFe>
	EOF
	tr -d '\r\n' <"$WORK/nfce.xml" >"$WORK/nfce.tmp" && mv "$WORK/nfce.tmp" "$WORK/nfce.xml"
	sign "$WORK/nfce.xml" http://www.portalfiscal.inf.br/nfe NFe "NFe$NFCE_KEY" && schemas && valid "$WORK/nfce.xml" nfe_v4.00.xsd
}

dps() { # writes the signed DPS to $WORK/dps.xml (layout: Anexo I SEFIN ADN DPS NFSe, Produção Restrita v1.01)
	# Id: "DPS" + municipality 7 + registration type (2 = CNPJ) + CNPJ 14 + series 5 + number 15. Series
	# 1 to 49999 is for the taxpayer's own software. Service 01.01.01 (systems development, LC 116/2003),
	# ISSQN taxable and not withheld, no estimate of total taxes. No IBSCBS group: it is optional in the DPS.
	# opSimpNac 2 (MEI): Sefin Nacional checks it against the Simples Nacional registry (E0160); an MEI may not
	# send regApTribSN (E0162).
	# versao 1.02 (NT 009, in Produção Restrita since 2026-12-07): Sefin Nacional rejects 1.00 and 1.01 with E1235.
	# shortcut: the published package (20261124) only knows 1.00 and 1.01, so a copy marked 1.01 is validated;
	# use the 1.02 package once gov.br publishes it.
	n=$(( $(date +%s) % 900000000 + 1 ))
	id="DPS${MUN_SC}2${CNPJ}00001$(printf %015d "$n")"
	cat >"$WORK/dps.xml" <<-EOF
	<DPS xmlns="http://www.sped.fazenda.gov.br/nfse" versao="1.02"><infDPS Id="$id"><tpAmb>2</tpAmb><dhEmi>$DH_EMI</dhEmi><verAplic>akela-ci</verAplic><serie>1</serie><nDPS>$n</nDPS><dCompet>$(echo "$DH_EMI" | cut -c1-10)</dCompet><tpEmit>1</tpEmit><finNFSe>0</finNFSe><cLocEmi>$MUN_SC</cLocEmi><prest><CNPJ>$CNPJ</CNPJ><regTrib><opSimpNac>2</opSimpNac><regEspTrib>0</regEspTrib></regTrib></prest><indDest>0</indDest><serv><locPrest><cLocPrestacao>$MUN_SC</cLocPrestacao></locPrest><cServ><cTribNac>010101</cTribNac><xDescServ>SERVICO DE TESTE EM PRODUCAO RESTRITA - SEM VALOR FISCAL</xDescServ></cServ></serv><valores><vServPrest><vServ>1.00</vServ></vServPrest><trib><tribMun><tribISSQN>1</tribISSQN><tpRetISSQN>1</tpRetISSQN></tribMun><totTrib><indTotTrib>0</indTotTrib></totTrib></trib></valores></infDPS></DPS>
	EOF
	tr -d '\r\n' <"$WORK/dps.xml" >"$WORK/dps.tmp" && mv "$WORK/dps.tmp" "$WORK/dps.xml"
	sign "$WORK/dps.xml" http://www.sped.fazenda.gov.br/nfse DPS "$id" && schemas || return 1
	sed 's|^<DPS \([^>]*\)versao="1.02"|<DPS \1versao="1.01"|' "$WORK/dps.xml" >"$WORK/dps101.xml"
	valid "$WORK/dps101.xml" DPS_v1.01.xsd || return 1
	# Unlike the SEFAZ services, Sefin Nacional requires the declaration (E1229 without it); it is outside the signature.
	{ printf '<?xml version="1.0" encoding="UTF-8"?>'; cat "$WORK/dps.xml"; } >"$WORK/dps.tmp" && mv "$WORK/dps.tmp" "$WORK/dps.xml"
}

# Brazil has no daylight saving time since 2019; a minute in the past avoids the "future date" rejection.
DH_EMI="$(date -u -d "@$(( $(date +%s) - 10860 ))" +%Y-%m-%dT%H:%M:%S)-03:00"
XNOME=$(openssl x509 -in "$WORK/cert.pem" -noout -subject -nameopt multiline | sed -n 's/.*commonName *= \(.*\):[0-9]\{14\}$/\1/p' | sed 's/&/\&amp;/g;s/</\&lt;/g;s/>/\&gt;/g' | cut -c1-60)
