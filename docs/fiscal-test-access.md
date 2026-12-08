# Fiscal test-environment access

Roadmap 1.3, WI-2026-12-07-001. The `fiscal-access` CI job (`ci/fiscal-access.sh`) reads the test issuer's e-CNPJ A1 certificate from OpenBao (ADR-0007) and sends one request to each authorizer's test environment, authenticated with that certificate in mutual TLS. Server certificates are verified against the ICP-Brasil chain published by ITI.

Only NFS-e offers a REST API. The others are SOAP 1.2 without a SOAP header, and the authorities publish no REST or GraphQL alternative (MOC NF-e/NFC-e, CT-e 4.00 and MDF-e 3.00). Each SOAP body wrapper's namespace is read from the service's own WSDL.

Results from OneDev build #155, 2026-12-07 (UTC-3):

| Document | Authorizer (test environment) | Request | Answer |
| --- | --- | --- | --- |
| NF-e | SVRS | `NFeStatusServico4`, cUF 42 | cStat 107, Servico em Operacao |
| NFC-e | SEFAZ-AM (`homnfce.sefaz.am.gov.br`) | `NFeStatusServico4`, cUF 13 | cStat 107, Servico em Operacao |
| CT-e | SVRS | `CTeStatusServicoV4`, cUF 42 | cStat 107, Servico em Operacao |
| MDF-e | SVRS | `MDFeStatusServico` 3.00 | cStat 107, Servico em Operacao |
| Recipient acknowledgement | Ambiente Nacional (`hom1.nfe.fazenda.gov.br`) | `NFeDistribuicaoDFe`, `distNSU` from 0 | cStat 137, Nenhum documento localizado |
| NFS-e | Sefin Nacional, Produção Restrita | REST `HEAD /API/SefinNacional/dps/{id}` for a DPS that does not exist | HTTP 404 |

Limits:
- A status query does not check whether the issuer may issue there. Whether SC issuers need prior credentialing before MDF-e authorization at SVRS, and whether the regular SEFAZ-AM NFC-e test environment authorizes documents from an issuer without an AM state registration, is settled only by an authorization request in 2.2. SEFAZ-AM also documents a separate developer environment (fixed CSC `0123456789`, IdCSC `000001`) whose published URLs are for versions before 4.00.
- The NFS-e answer is an HTTP status only: `HEAD` carries no body, so the 404 shows that Sefin Nacional accepted the certificate and served the request, not a documented error code.
