# Fiscal test-environment access

Roadmap 1.3, WI-2026-12-07-001. The `fiscal-access` CI job (`ci/fiscal-access.sh`) reads the test issuer's e-CNPJ A1 certificate from OpenBao (ADR-0007) and sends one request to each authorizer's test environment, authenticated with that certificate in mutual TLS. Server certificates are verified against the ICP-Brasil chain published by ITI.

Only NFS-e offers a REST API. The others are SOAP 1.2 without a SOAP header, and the authorities publish no REST or GraphQL alternative (MOC NF-e/NFC-e, CT-e 4.00 and MDF-e 3.00). Each SOAP body wrapper's namespace is read from the service's own WSDL.

Status and access results from OneDev build #155, 2026-12-07 (UTC-3):

| Document | Authorizer (test environment) | Request | Answer |
| --- | --- | --- | --- |
| NF-e | SVRS | `NFeStatusServico4`, cUF 42 | cStat 107, Servico em Operacao |
| NFC-e | SEFAZ-AM (`homnfce.sefaz.am.gov.br`) | `NFeStatusServico4`, cUF 13 | cStat 107, Servico em Operacao |
| CT-e | SVRS | `CTeStatusServicoV4`, cUF 42 | cStat 107, Servico em Operacao |
| MDF-e | SVRS | `MDFeStatusServico` 3.00 | cStat 107, Servico em Operacao |
| Recipient acknowledgement | Ambiente Nacional (`hom1.nfe.fazenda.gov.br`) | `NFeDistribuicaoDFe`, `distNSU` from 0 | cStat 137, Nenhum documento localizado |
| NFS-e | Sefin Nacional, Produção Restrita | REST `HEAD /API/SefinNacional/dps/{id}` for a DPS that does not exist, with and without a client certificate; the API specification named by the docs page | HTTP 404 with the test certificate, HTTP 403 without one; the specification lists `/dps/{id}` (build #203) |

Authorization tries, from the manual `fiscal-authorize` job (`ci/fiscal-access.sh authorize`, documents built and signed by `ci/fiscal-docs.sh` and validated against the official SVRS and gov.br/nfse schema packages):

| Document | Authorizer (test environment) | Request | Answer | Build |
| --- | --- | --- | --- | --- |
| MDF-e | SVRS | `MDFeRecepcaoSinc` 3.00, own cargo (`tpEmit` 2), road, SC to SC | cStat 100, Autorizado o uso do MDF-e | #161 |
| MDF-e | SVRS | `MDFeRecepcaoEvento` 3.00, encerramento (110112) of the MDF-e from #161, which a 611 rejection named as still open | cStat 135, Evento registrado e vinculado ao MDF-e | #228 |
| MDF-e | SVRS | `MDFeRecepcaoSinc` 3.00, a new MDF-e, then its encerramento | cStat 100, then cStat 135 | #228 |
| NFC-e | SEFAZ-AM homologação (`homnfce.sefaz.am.gov.br/nfce-services/`) | `NFeAutorizacao4`, synchronous, QR code v3, IBS/CBS groups | cStat 104 (batch) and 203, Rejeicao: Emissor nao habilitado para emissao da NF-e | #167 |
| NFC-e | SEFAZ-AM developer homologação (`homnfce.sefaz.am.gov.br/nfce-services-nac/`) | `NfeAutorizacao` with the `nfeCabecMsg` header (cUF 13, versaoDados 4.00), same document | cStat 104 (batch) and 100, Autorizado o uso da NF-e | #211 |
| NFS-e | Sefin Nacional, Produção Restrita | REST `POST /API/SefinNacional/nfse`, DPS layout 1.02 (GZip + Base64 in `dpsXmlGZipB64`), MEI issuer in São José (SC), service 01.01.01 | HTTP 201 with `chaveAcesso`: NFS-e generated | #242 |

What the answers settle:
- An SC issuer may authorize MDF-e at SVRS's test environment without prior credentialing.
- SEFAZ-AM has two NFC-e homologação environments. The main one rejects an issuer without an AM registration (203). The developer one (portalnfce.sefaz.am.gov.br/desenvolvedor/ambiente-de-homologacao-para-desenvolvedores) takes issuers from any UF without credentialing and authorized the NFC-e (cStat 100). Its service predates the 4.00 WSDLs and requires the `nfeCabecMsg` SOAP header; without it, it answers HTTP 500 (build #161). The SEFAZ-RS fallback through GS1 Brasil is not needed.
- In 2026 the test environments require the IBS/CBS groups on NFC-e (rejection 1115 without them), even for CRT 1.
- Sefin Nacional generates NFS-e for the test issuer in Produção Restrita. Even there it checks the DPS against real registries: the Simples Nacional option must match the issuer's registration (E0160 for "not opting" from an MEI) and the issuer's municipality must be its own. A different tax regime therefore needs a different real issuer, signing with its own certificate or through a procuração to Akela's CNPJ (rule E0718).
- Produção Restrita requires DPS layout 1.02 (NT 009) since 2026-12-07 and rejects 1.00 and 1.01 with E1235, although the published schema package (20261124) lists only those two; the job validates a copy marked 1.01 until the 1.02 package is published. It also requires the XML declaration (E1229 without it), which the SEFAZ services refuse.

Limits:
- SVRS refuses a second open MDF-e for the same plate, issuer type and unloading UF (611, which names the open key and protocol). The `fiscal-authorize` job closes every MDF-e it authorizes, and first closes one a 611 names.
- The Ambiente Nacional answers 656 (Consumo Indevido) when the distribution query repeats within an hour with nothing new.
- The status job's NFS-e answer is an HTTP status only: `HEAD` carries no body. Two checks give the 404 its meaning: the same request without a client certificate gets 403, so Sefin Nacional accepted the test certificate; and the API specification, read with that certificate from the URL its docs page names (`/SefinNacional/swagger/docs/v1`), lists `/dps/{id}`, so the 404 is a missing DPS, not a missing route.
- Answers are printed with digit runs of 14 or more redacted, since access keys contain the CNPJ. Build #167's log, from before this redaction, shows the CNPJ inside an access key.
