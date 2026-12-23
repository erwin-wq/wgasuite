# Security

## Secrets

- Commit geen echte wachtwoorden, tokens, client secrets of API keys.
- Gebruik `.env` lokaal en commit alleen `.env.example`.
- De voorbeeldwaarden zijn development placeholders en moeten per omgeving worden vervangen.

## Sessies en access tokens

- Access tokens zijn HS256-tokens met `sub`, `exp` (standaard `AUTH_TOKEN_EXPIRES_MINUTES=480`,
  8 uur) en een cryptografisch willekeurige `jti` (`secrets.token_urlsafe(16)`). Daardoor zijn twee
  logins van dezelfde gebruiker in dezelfde seconde altijd verschillende tokens met een eigen
  session binding; reauthenticatie-grants en guarded-mutation-bevestigingen zijn nooit tussen
  parallelle sessies deelbaar.
- Tokens zonder geldige `jti` (minimaal 16 tekens) worden geweigerd. Tokens van vóór deze wijziging
  verlopen dus direct; gebruikers loggen opnieuw in. Gezien de levensduur van maximaal 8 uur is
  geen overgangsperiode nodig.
- Er is geen server-side logout- of revocatielijst: een token blijft geldig tot `exp`. Een
  toekomstige revocatie kan op `jti` sleutelen.

## Connectoren

- De Google Workspace connector ondersteunt een echte, read-only Directory API-connection test,
  customer-scoped user-directory, exacte user/alias lookup, bevestigde Gmail delegate create/remove
  en bevestigde Google Groups direct-membership changes via service accounts met Domain-Wide
  Delegation. Bevestigde user suspension en veilig beperkte reactivation zijn eveneens beschikbaar.
- Service-account JSON staat buiten database, API-responses, frontend, logs en git.
- De file provider partitioneert credentials op organization-id en accepteert alleen opaque
  references; het runtimepad wordt read-only gemount.
- Elke feature moet scopes expliciet en minimaal aanvragen. Clients worden niet tussen tenants of
  scope-sets gecachet.
- Directory listing gebruikt uitsluitend de bestaande `admin.directory.user.readonly` scope,
  verifieert Google's `customerId` op ieder resultaat en bewaart geen profielen, zoekwaarden of
  opaque page tokens. Auditmetadata bevat alleen veilige filtercategorieën en aantallen.
- Organizational Units reads gebruiken uitsluitend `admin.directory.orgunit.readonly` nadat de
  customer-id via de canonical delegated administrator is vastgesteld. De list-call gebruikt
  expliciet `allIncludingParent`; caller-supplied customer-id en OU-paden worden niet aanvaard.
  Duplicate, orphaned en cyclic hierarchieën falen gesloten en OU-data wordt niet opgeslagen of
  tussen tenants gecachet.
- Bevestigde OU-create en description-update writes gebruiken apart uitsluitend
  `admin.directory.orgunit`. Description-update hervalideert immutable OU-ID, pad, parent en
  huidige beschrijving, beschermt root en de Workspace Guests-subtree en stuurt alleen het
  `description` veld. Confirmations zijn digest-only, kort geldig en atomisch single-use; exact
  één write gebruikt nul retries. Alleen begrensde read-only `orgunits.get` reconciliation is
  toegestaan na een ambigu resultaat. Beschrijvingen en tokens worden niet geaudit.
- Reverse user-group listing gebruikt alleen de bestaande user- en group-readonly scopes. Omdat
  `groups.list(userKey)` geen `customer` accepteert, wordt iedere kandidaat eerst met immutable ID
  en primary email in de geverifieerde customer-scope bevestigd en daarna met `members.get` als
  direct lid gevalideerd. Externe/indirecte resultaten lekken niet door; fan-out is begrensd tot 25
  kandidaten en 50 verificatiecalls en wordt niet gecachet of opgeslagen.
- License-inventory reads (LIC-001.1) gebruiken `apps.licensing`, waarvoor Google geen read-only
  variant heeft. De scope staat in een eigen scope-set met een aparte read-only client-factory;
  WGASuite roept alleen `licenseAssignments.listForProduct` en `licenseAssignments.get` aan
  (`num_retries=0`). Tenant-overzichten bevatten alleen aantallen; licentiegegevens worden niet
  opgeslagen en audits bevatten alleen aggregaten.
- Het read-only user-securitypanel (DIR-001.4) gebruikt `admin.directory.user.security`, waarvoor
  Google geen read-only variant heeft. De scope staat in een eigen scope-set met een aparte,
  customer-admin-gated client-factory (`for_user_security_reads`); WGASuite roept alleen
  `tokens.list`, `asps.list` en `verificationCodes.list` aan (één batch, `num_retries=0`, expliciete
  field masks). Tests bewaken dat die module nooit een delete/insert/invalidate/generate-methode
  aanroept.
- Schrijven met diezelfde scope (DIR-001.5) loopt uitsluitend via een aparte, customer-admin-gated
  factory (`for_user_security_writes`) en de module `google_workspace_user_security_writes`: per
  bevestiging precies één `tokens.delete` (één client-ID) of `asps.delete` (één code-ID),
  `num_retries=0`, na reauthenticatie, preview met state-fingerprint, getypte bevestiging en een
  herlezing onder een advisory lock op de gebruiker. Doelen met een beheerdersrol vereisen de rol
  platform-admin; het gedelegeerde subject, de eigen account, het service-account, gasten,
  gearchiveerde en verwijderde gebruikers zijn altijd beschermd. `verificationCodes.generate/
  invalidate`, `users.signOut` en `twoStepVerification.turnOff` blijven buiten scope (statische
  testbewaking). Audits bevatten alleen gebruikers-ID, operatie en het item-ID (client-ID of
  code-ID, geen geheimen); nooit token- of wachtwoordmateriaal.
- **Backup-verificatiecodes zijn geheimen.** WGASuite vraagt ze op met `fields=items(kind)`, zodat
  Google de codewaarden niet eens meestuurt, en telt alleen het aantal. Codewaarden worden nooit
  teruggegeven, gelogd, geaudit, opgeslagen of in de UI getoond; een test bewijst dit voor response,
  logs en auditpayloads, ook als Google de field mask zou negeren. Audits van dit panel bevatten
  alleen aantallen en sectiestatussen (geen client-ID's, app-namen of scopes).
- License-writes (LIC-001.2) gebruiken dezelfde scope via een aparte, customer-admin-gated
  `for_licensing_writes` factory en sturen per bevestiging precies één
  `licenseAssignments.insert`/`patch`/`delete` (`num_retries=0`), alleen voor gereviewde
  per-user SKU's. Bevestigingen zijn digest-only, eenmalig en gebonden aan tenant, connector-ID en
  -revisie, sessie, doelgebruiker en een fingerprint van diens licenties voor het product. Remove en
  reassign vereisen daarnaast SKU-gebonden reauthenticatie en een getypte bevestiging. Audits
  bevatten alleen ID's, product/SKU-ID's en uitkomsten.
- OU-delete (DIR-003.7) gebruikt de nieuwe, optionele read-only scope
  `admin.directory.device.chromeos.readonly` in een eigen scope-set en admin-gated factory, alleen
  voor een begrensde `chromeosdevices.list` van één OU. Verwijderen kan alleen als WGASuite bewijst
  dat de OU leeg is (gebruikers, sub-OU's, ChromeOS-apparaten, OU-gebonden admin-toewijzingen);
  "niet te controleren" blokkeert altijd. Daarnaast een customer-scoped super-admin als
  gedelegeerd subject, reauthenticatie, getypte bevestiging en precies één `orgunits.delete`
  (`num_retries=0`). Audits bevatten alleen status en aantallen per controle.
- Gmail delegate reads gebruiken alleen `gmail.settings.basic`; create/delete gebruiken apart
  alleen `gmail.settings.sharing`. De mailboxeigenaar wordt pas geïmpersoneerd nadat actor,
  organization, Google `customerId` en canonical identity zijn gevalideerd.
- Gmail writes vereisen een korte, eenmalige server-side confirmation, worden vlak voor uitvoering
  opnieuw gevalideerd en worden na onduidelijke netwerkfouten nooit automatisch herhaald. Alleen
  actor/tenant/operation/identity-gebonden, begrensde `delegates.list` reconciliation is toegestaan.
- Groups reads gebruiken alleen `admin.directory.group.readonly`; bevestigde membership writes
  gebruiken apart alleen `admin.directory.group.member`. Group-eigendom wordt met de geverifieerde
  Google `customerId` bewezen, niet met domeinsuffixen. Alleen canonical interne users zijn
  mutabel; owner-, nested-, external-, customer-wide en herkende special-group memberships zijn
  read-only.
- Groups writes gebruiken dezelfde korte, actor/tenant/operation/identity-gebonden one-time
  confirmations. Timeouts worden nooit automatisch opnieuw verzonden; alleen begrensde,
  direct-only `members.list` reconciliation is toegestaan en bewijst toestand, niet causaliteit.
- Connection-testresultaten en lookup-audit events bevatten alleen gesaniteerde foutcodes en
  minimale metadata; zoekadressen, ruwe Google-responses en profielen worden niet opgeslagen.
- OAuth tokens mogen niet in git, logs of onbeveiligde JSON velden terechtkomen.
- Delegate-audits bevatten minimale canonical mailboxidentiteiten voor onderzoek, maar nooit
  credentials, confirmation tokens, headers, ruwe Google-responses of volledige profielen.
  Mutation-timeouts en latere reconciliation krijgen afzonderlijke audit-events met dezelfde
  veilige correlation-id; het oorspronkelijke fout-event wordt niet overschreven.
- Group-audits bevatten geen credentials, confirmation tokens, headers of ruwe Google-responses.
  Mutation- en reconciliation-events blijven afzonderlijk zodat het oorspronkelijke onbekende
  resultaat behouden blijft.
- User-status reads en writes gebruiken afzonderlijk `admin.directory.user.readonly` en
  `admin.directory.user`. Alleen customer-admins kunnen muteren; canonical immutable ID en Google
  `customerId` worden opnieuw gevalideerd. Admin-, DWD-, self-, service-, archived/deleted en
  onbekend/Google-gesuspendeerde accounts zijn fail-closed beschermd.
- User-status confirmations zijn vijf minuten geldig, atomisch single-use en gebonden aan actor,
  customer, organization, connector, Google customer, user-id, action en verwachte status. De
  database bevat alleen het SHA-256 token-digest en veilige metadata. Eén `users.update` wijzigt
  uitsluitend `suspended`; timeouts leiden alleen tot begrensde read-only `users.get`
  reconciliation en nooit tot een herhaalde write.
- User-status audits gebruiken immutable target-ID en veilige state/outcome/correlation metadata;
  confirmation tokens, userprofielen, credentials en ruwe Google-responses worden niet opgeslagen.
- Praktische profielupdates en primary-email-renames zijn afzonderlijke immutable-ID workflows.
  Alleen allowlisted work fields worden geaccepteerd. De server leest volledige Google arrays
  tijdelijk om verborgen persoonlijke en overige records te behouden; die waarden verlaten de
  service niet en worden niet opgeslagen of geaudit. Bevestigingen bewaren alleen digests en
  veldnamen. Administrator-, DWD-subject-, service-, self-, guest-, archived- en deleted-accounts
  zijn beschermd; onvolledige role-assignment evidence blokkeert de mutatie. Elke uitvoering doet
  maximaal één `users.update` zonder automatische retry en gebruikt alleen read-only reconciliation.
- Password-reset en de afzonderlijke next-login-setting zijn immutable-ID workflows voor alleen
  onbevoorrechte standaardaccounts. Ze vereisen recente server-side WGASuite-reauthenticatie die
  aan actor, exacte bearer-session, tenant, connectorrevision, target en operation is gebonden,
  plus Google `USERS_RESET_PASSWORD`, `USERS_FORCE_PASSWORD_CHANGE`, `USERS_RETRIEVE` en
  `ORGANIZATION_UNITS_RETRIEVE` waar toepasselijk. Het nieuwe wachtwoord komt uitsluitend in de
  eenmalige execution-request en nooit in preview, database, audit, foutdetails of reconciliation.
  Een ambigu resetresultaat blijft onbekend: `users.get` kan het wachtwoord niet bewijzen en de
  applicatie retryt niet en authenticeert nooit als de target-user.
- De deleted-user inventory (GW-006.3) is read-only (`users.list` met `showDeleted=true` en de
  read-only user scope), tenant-gebonden en alleen voor customer-admins; audits bevatten alleen
  aantallen. Het restore-venster is een schatting (20 dagen na `deletionTime`); Google is leidend.
- User-delete is een afzonderlijke immutable-ID workflow voor alleen onbevoorrechte
  standaardaccounts. Super/delegated admins, houders van admin-rollen, het DWD-subject, de
  handelende beheerder, de connector-service-identity, guests en gearchiveerde accounts zijn nooit
  verwijderbaar. Vereist zijn een eigen reauthenticatie-grant (purpose
  `google_workspace_user_delete`) gebonden aan actor, bearer-session, tenant, connectorrevision,
  target en operation, Google `USERS_DELETE` en `USERS_RETRIEVE`, een expliciete
  data-impact-bevestiging (WGASuite draagt geen data over) en een getypte bevestiging. Precies één
  `users.delete` zonder retry; een ambigu resultaat wordt `unknown` en alleen read-only
  gereconcilieerd. Reconciliatie is conclusief (niet meer actief → `reconciled`, nog actief na het
  begrensde venster → `failed`) en een `executing`-bevestiging ouder dan de lease van 10 minuten
  is reconcilieerbaar, zodat een target niet permanent geblokkeerd raakt. Een `platform_admin` kan
  een onopgeloste delete/restore/wachtwoord-bevestiging via de correlation-ID read-only sluiten
  (`.../users/unresolved-changes/resolve`, getypte bevestiging `ACKNOWLEDGE UNKNOWN`, geaudit,
  tenant-gebonden, zonder Google-write of retry).
- Een onopgeloste suspend/reactivate, OU-verplaatsing, profielwijziging, hernoeming of user-alias
  kan door elke customer admin van de organisatie worden gesloten via de correlation-ID
  (`.../users/changes/resolve-unknown`, getypte bevestiging `ACKNOWLEDGE UNKNOWN`, geaudit,
  tenant-gebonden), ook na het verlopen van de confirmation. Dit is één read-only observatie zonder
  Google-write of retry. Een andere conclusie dan "gevraagde toestand zichtbaar" kan pas na de
  execution lease van 10 minuten, en een
  ontbrekende user telt alleen met customer-scoped `USERS_RETRIEVE` of super-adminbewijs.
- User-restore (undelete) is een aparte workflow met een eigen reauthenticatie-grant (purpose
  `google_workspace_user_undelete`) en een eigen getypte bevestiging (`RESTORE <adres>`); delete-
  en restore-goedkeuringen zijn niet uitwisselbaar. Restore vereist de hoogste WGASuite-rol
  (`platform_admin`) op alle restore-endpoints en is alleen mogelijk als het DWD-subject door Google
  als super-admin wordt gerapporteerd (user-record én customer-scoped super-admin-rol). Voormalige
  admins mogen worden teruggezet, met een expliciete waarschuwing dat beheerrechten kunnen
  terugkomen (onbekende admin-flags worden als mogelijke admin behandeld; audit legt alleen de
  categorie vast). Het DWD-subject, de handelende beheerder en de connector-service-identity zijn
  beschermd; buiten het geschatte venster of bij onbekende
  `deletionTime` wordt niets geprobeerd; een adres dat in gebruik is (user, user-alias, Google
  group of group-alias via `groups.get` met de read-only group scope) of geclaimd is blokkeert.
  Het verwijderde account wordt op immutable ID gevonden, met begrensde paging als Google de
  `query` negeert (cap → fail-closed `google_deleted_user_lookup_incomplete`). De
  doel-OU wordt op ID geverifieerd (nooit Workspace Guests). Precies één `users.undelete` zonder
  retry; WGASuite claimt nooit dat data volledig is hersteld.

## Applicatiebeveiliging

- De huidige development-authenticatie en rollenfoundation zijn niet geschikt als productie
  identity management. Voeg voor productie sterkere authenticatie, accountbeheer, rate limiting en
  session policies toe.
- Valideer DREAD-waarden server-side; huidige API beperkt waarden tot 0 t/m 10.
- Houd database-migraties reviewbaar en klein.
- Beperk CORS per omgeving via `BACKEND_CORS_ORIGINS`.

## Synthetische data cleanup

- Een cleanup-reviewplan is read-only, maximaal 30 minuten geldig en op zichzelf nooit toestemming
  om data te verwijderen. Exacte UUID's en audit/customer-koppelingen blijven in genegeerde,
  private bestanden met directorymodus `0700` en bestandsmodus `0600`.
- De offline executor mag niet als API, UI-actie, scheduler of automatische job worden aangeboden.
  Uitvoering vereist een aparte menselijke goedkeuring, volledig database/credential-backupherstel,
  expliciete UUID-selecties en de volledige plan-digestbevestiging.
- Uitvoering gebruikt één `SERIALIZABLE` PostgreSQL-transactie, een transactionele advisory lock en
  row locks. Iedere drift of lockconflict weigert en rolt terug. Na een ambigu commitresultaat is
  alleen read-only reconciliation toegestaan; nooit automatisch opnieuw uitvoeren.
- Google-credentialvolumes en Workspace-API's maken geen deel uit van cleanup. Audit-events blijven
  bestaan en alleen hun verwijzing naar een verwijderde, goedgekeurde synthetische customer wordt
  via de bestaande foreign key losgekoppeld.
- Zie `docs/SYNTHETIC_DATA_CLEANUP.md` voor het volledige operator- en herstelproces.

## Logging

- Log geen request bodies met gevoelige informatie.
- Log geen secrets of connector credentials.
- Voeg audit logging toe voor assessment- en finding-wijzigingen zodra gebruikersbeheer bestaat.

## CI/CD

- GitLab CI en GitHub Actions voeren backend lint/tests en frontend audit/lint/tests/build uit.
- Frontend CI controleert npm dependencies; secret scans worden tijdens public-readiness reviews
  uitgevoerd.
- Gebruik CI secrets/variables voor echte omgevingsconfiguratie en print die waarden nooit.
- Zie `/SECURITY.md` voor het publieke disclosurebeleid. GitHub Private Vulnerability Reporting moet
  vóór publicatie als repositorysetting worden ingeschakeld.
