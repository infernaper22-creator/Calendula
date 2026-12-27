# JP config guide (`data/jp/client_config.json`)

The JP server (`./start-server.sh --region jp`) reads only
`server/data/jp/client_config.json`. It never reads Global's
`server/client_config.json`, and Global never reads this file. The Global
file is documented in [CONFIG_GUIDE.md](CONFIG_GUIDE.md).

Values reload when you save the file (the server checks its mtime), so you
don't need to restart the server. Code changes still need a restart. Keys that
start with `_` are comments and are ignored. A missing or malformed file falls
back to the defaults below.

JP runs Global's handlers on its own data, so a key means the same thing in
both regions. This guide lists only the keys that matter for JP. Champions
Meetings are out of scope for JP for now.

## Keys

| key | type | default | meaning |
|---|---|---|---|
| `servertime` | int (unix) \| `"now"` \| null | frozen capture day | Server time. `"now"` uses the real clock (the JP file ships with this). A fixed int moves the in-game day (new-day popup, daily resets). |
| `resource_version` | string | `""` | Resource version echoed to the client, in JP's `version:hash` form (for example `"10020950:TQiUvY4C9J4N"`). It must match the installed JP client, or the client re-downloads or refuses to start. |
| `app_version` | string | `"1.35.1"` | App version reported in room-match race data. Set it to the JP client's version. |
| `auth_enforce` | bool | false | When true, a request whose crypto-header sid doesn't match the account's issued sid is rejected. |
| `maintenance` | bool | false | When true, every endpoint answers result code 101 and the client shows "Under Maintenance". |
| `feature_maintenance` | string[] | `[]` | Puts single features under maintenance. The names are the same as Global's (see CONFIG_GUIDE.md), for example `gacha`, `shop`, `present`. |
| `payment_mode` | `"instant"` \| `"receipt"` \| `"off"` | `"instant"` | Carat store. `instant` credits on payment/start, `receipt` credits on payment/finish, `off` shows the catalog only. |
| `visible_gacha_ids` | int[] | null | Optional server-wide allow-list controlled by the Admin Panel → Gacha banners window. `null` (default) keeps the existing visibility rules; a list shows only the selected banner IDs, including historic banners, and overrides date/age visibility filters. An empty list hides every banner. Applies on the next `gacha/index` request without restarting. |
| `banner_max_age_days` | int (days) \| null | null | Limits which banners `gacha/index` lists. Null = every banner. `30` = only banners still running at some point in the last 30 days of servertime (master `end_date` ≥ servertime − 30 days). Open-ended and upcoming banners, config-only banners, and banners forced with `"on": true` in `gacha_odds.json` always stay listed. Only affects the list: a hidden banner can still be pulled by id. |
| `force_ssr_rate` | int 0-100 \| null | null | Testing knob: overrides the gacha SSR tier rate. |
| `force_failure_rate` | int 0-100 \| null | null | Testing knob: every training shows and rolls this failure %. |
| `force_training_gain` | int \| null | null | Testing knob: every stat and skill points on every training pinned to this value. |
| `training_gain_multiplier` | number \| null | null | Testing knob: scales the real formula's stat and skill-point gains (energy cost unchanged), e.g. `2` doubles them. Stat caps still apply. Ignored while `force_training_gain` is set. |
| `tp_recovery_seconds` / `rp_recovery_seconds` | int | 600 / 7200 | Seconds to regenerate one TP / RP. |
| `team_trials_rp_cost` | int | 1 | RP cost of one Team Trials run. |
| `tp_refill_carat_cost` / `rp_refill_carat_cost` | int | see `app/handlers/stamina.py` | Carat price of a paid refill. |
| `tp_refill_amount` / `rp_refill_amount` | int | see `app/handlers/stamina.py` | Amount a paid refill restores. 0 fills the pool. |
| `legend_race_ids` | int[] \| null | null | Admin Panel → Events. Selects one or more periodic Legend Races. Null uses the real schedule; an empty list disables this feature's periodic races. |
| `legend_race_force` | bool | false | When true, selected periodic Legend Races ignore their master start/end dates. |
| `story_event_id` / `story_event_force` | int \| null / bool | null / false | Selects one Prize Derby story event; force allows a historical event. Some date-gated story bonus subfeatures may still follow their own master dates. |
| `transfer_event_id` / `transfer_event_force` | int \| null / bool | null / false | Selects one Transfer Event; force also exposes its detail rows outside their dates. |
| `limited_exchange_id` / `limited_exchange_force` | int \| null / bool | null / false | Selects one Limited Shop campaign; force ignores its campaign dates. |
| `serial_codes` | object | `{}` | Serial codes the gift-code screen accepts (see `app/handlers/galleries.py`). |

## Login resource metadata

Every successful JP `load/index` reply refreshes `res_version` from the
regional `resource_version` configuration and `release_card_array` from
the active master via the same catalogue function as `note/index` and
`card/get_release_card_array`. This is independent of Global's
`trainer_notes_experiment` mode. Existing catalogue selection rules are
unchanged.

Keep the configured version, installed client resources and regional master
compatible. There is no need to edit `seeds/load_index_fresh.json` or existing
account snapshots. The adjustment changes the response only; it does not
grant cards or change progress. If a valid configured version is unavailable,
the previous login version is retained; if the catalogue query fails, the
previous catalogue is retained and a warning is logged. The next successful
login retries the query. This corrects stale metadata, not necessarily
missing character portraits; validate those separately with the JP client.

## Diagnose blank portraits (opt-in)

The metadata refresh fixes stale login metadata, not necessarily blank card
portraits. Do not edit the inventory or delete client resources to diagnose
this. For a read-only comparison, select at most 12 numeric card IDs from the
admin catalogue (one working owned card, one faulty owned card, and if
possible one locked card), then start JP from the repository root:

```powershell
$env:UMA_JP_CARD_DIAGNOSTICS = "100701,114501,114601" # replace example IDs
.\start-jp.ps1
```

If IDs are unknown, use `recent` instead to select a small oldest/newest
sample from the login response. Explicit IDs are preferable for comparisons
and for testing locked catalogue entries. Reopen the game, go to the list
with the blank portrait, close the server, then extract the local lines:

```powershell
Select-String -Path .\server\logs\server_jp.log -SimpleMatch "[JP CARD META]" |
    Select-Object -Last 4
Remove-Item Env:UMA_JP_CARD_DIAGNOSTICS -ErrorAction SilentlyContinue
```

These lines report only selected card/character metadata before JP schema
completion and just before response serialization, master rarity/dress
references, and release membership. No account IDs, authentication headers
or full account state are logged. Absence of a dress from the cloth list
is diagnostic evidence only; it is not proof of a portrait failure or an
instruction to grant an outfit. If the records agree, compare the local
client's texture lookup/error log for the two card IDs. These API replies do
not supply portrait textures.

### Investigation status (2026-12-26)

At source commit `7b515b9`, both JP captures have a successful HTTP status
on `card/get_release_card_array`. The client resource header changed from
`10020710:TQGECzfDiG9F` to `10021525:TRJ77bD8YjNt`, which agrees with
the configured version; the user reported the symptom persisted. Both
catalogue envelopes declare the same uncompressed length (1544 bytes).
The encrypted capture does not establish whether the IDs or actual
response login fields match. No graphics requests or texture errors are
present in these local API captures.

The seed and JP login schema use the same five basic owned-card fields as
the shared gacha and admin creation paths. Shared shop/card-unlock persists
a card without `create_time` (although it returns that time in the grant);
JP schema completion inserts a captured default for absent timestamps.
New character rows from these shared paths also omit JP-specific fields.
Admin grants do not add card-specific clothes like the gacha path does;
the shop grant advertises a cloth ID differently. These are source-level
differences, not yet established causes of the blank portrait. At that stage the diagnostic
did not change these paths; the subsequent owner report below confirms
the affected IDs, but not the client texture lookup.

### JP owned-card metadata repair (2026-12-26)

The subsequent owner diagnostic on version `10021525` confirmed that cards
`107501`, `114901`, and `114401` were owned, released, at rarity 5 and
talent 7, but their rarity-derived outfits were missing from the saved
cloth list. Their character rows lacked both color fields and creation
timestamps; schema completion supplied an unrelated captured timestamp.
The working starter cards had complete character metadata.

JP now uses a shared owned-card initializer/normalizer
(`app/card_metadata.py`) for gacha (including prize exchanges), shop/card
unlock and admin give/edit. At each successful login, after collection
seeding and within the existing save path, it reconciles the three owned
containers. It uses only JP's active master `card_data` and
`card_rarity_data`, requires the current owned rarity to exist, and appends
only distinct card-specific outfits (IDs ≥1000) at or below that rarity.
It does not fabricate a card-ID outfit for alternate cards. Existing shared
uniforms and user-selected dresses are not changed. Locked cards, pieces,
skills already present, rarity, talent, currency, fans, affinity, career,
and support cards remain unchanged. Global retains its previous behavior.

Missing color fields are initialized to zero. Missing character dates are
derived from the earliest known owned-card date; missing legacy card dates
use the known character/sibling date or, if none exists, the repair time.
These fallback dates are not reconstructed historical acquisition times.
Existing nonempty dates and colors are preserved. Missing master records
or a failed lookup do not cause guessed dress grants; retry at next login.
No one-time marker, manual migration, client cache reset, or re-grant is
needed. The next login repairs old saves and repeated logins are idempotent.
The empty `card_dress_array` is not altered because the starter comparison
also had an empty array.

Validation: 9 targeted repair tests plus 5 existing diagnostic tests
passed against a synthetic regional master, real temporary SQLite state,
the JP login schema, and actual gacha/shop/admin operations (admin
catalogue and save callbacks mocked in the operation test). The complete
server/client login and visual rendering require the owner's installation.
Correct metadata is not proof that the white portraits are fixed. Re-run
the opt-in diagnostics with `107501,114901,114401,100701,104101,105201` and
check the portraits in the client. If the images are still white with
complete metadata, investigate the client texture/load selection separately.

## Gacha files are shared with Global

`gacha_banners.json` and `gacha_odds.json` are read from `server/data/`, not
`server/data/jp/`, so both regions use the same files. Their format is in
CONFIG_GUIDE.md. Banner ids differ between the two master.mdb files, so an
exact-id section written for Global has no effect on JP. A `"*"` section
applies to both regions.

## JP panel: per-card potential, English labels and banner selection

The owner's client test associated white portraits with setting the global
maximum awakening on JP cards that did not have that tier released. The
panel now calculates each card's maximum from its own `talent_group_id`
and released `card_talent_level_upgrade_item` rows, using the same wall
clock as JP's existing talent upgrade handler. Bulk “max” is per card;
numeric values are clamped on the backend, and the single-card editor
only offers valid levels. The date filter now handles numeric text and ISO dates explicitly instead
of comparing incompatible SQLite storage classes. Older per-group target
level rows are supported. Unknown maxima allow keeping the current value
or choosing Lv1; unknown groups are never repaired.

**Real master verification (repository HEAD `42569ae`, 2026-12-27):**
`masterJP.mdb` has 643 non-internal tables and 278 card rows (276 with
positive rarity). Of 2,837 JP talent-upgrade rows, 2,760 use an empty TEXT
value in the INTEGER-declared `start_date` column; 77 use integers.
The original SQL date predicate returned only seven card IDs. The current
Python implementation correctly returns 276 caps (269 at Lv5, seven at
Lv7) at the audit date, including 107501, 114901 and 114401 at Lv5. The two
unmatched rows have zero rarity/group and are not in the trainee catalogue.
The installed master remains authoritative at runtime. Inspect its actual
schema without reading saves:

```powershell
cd server
python -m app.card_potential --master "C:\path\to\JP\master.mdb"
```
 Login repairs proven excess levels in the
current save and clamps hint levels only when above the corrected tier's
limit. Valid levels, skill IDs, items, currencies, fans, career and support
cards are not changed. No source master or Global save is rewritten.

English display uses the Global text master where it has a matching row,
then the installed UmaTL/Hachimi `text_data_dict.json` label categories,
then existing GameTora cached English label metadata. Entries missing a
translation keep the JP original (no fabricated names). The panel retains
JP aliases for searching trainee and support lists. To specify a dictionary
explicitly, set `UMA_JP_TRANSLATIONS` to the file or its containing folder
before starting the panel, or place the dictionary in
`admin_panel/cache/jp_translations/text_data_dict.json`. Restart the panel
after replacing it. The game master is not changed. Credits: [UmaTL/Hachimi
English translations](https://github.com/UmaTL/hachimi-tl-en) and
[GameTora](https://gametora.com/umamusume).

JP artwork has a separate cache at `admin_panel/cache/icons/banner/jp/`.
The panel prioritizes JP PNGs and labels legacy same-ID previews as region
unverified. Legacy and Global files remain untouched.

**Verified JP source (2026-12-27):** the repository master has 724 gacha
rows; 579 have a type-1 banner association, all with
`banner_image_id = gacha_data.id + 100000`. GameTora uses the gacha ID
rather than the graphic ID in its public JP URL. For example, 30487 links
to graphic 130487 but the public URL
`https://gametora.com/images/umamusume/gacha/img_bnr_gacha_30487.png`
returned HTTP 200, image/png, 46,485 bytes, and a valid 512×188 PNG.
HEAD requests for 30486 and 50255 also returned HTTP 200 image/png.
The site's robots.txt allowed the image path at verification; public
access does not grant copyright permission. Use only previews you are
authorized to use, and respect the current site policy.

The explicit refresh now imports any supplied local artwork first and
downloads missing JP previews incrementally (10 requests per launcher
invocation, minimum 3-second spacing, no background fetches). It checks
robots.txt before each network batch, refuses unexpected redirects, caches
404s for 30 days by exact source URL, stops on 403/429 or network/format
errors, validates PNG chunks and dimensions, and replaces files atomically.
Existing valid images are never re-downloaded. Only the 579 verified
master associations are candidates in this snapshot; unassociated offers
are not guessed. The following command is opt-in:

```powershell
.\start-jp.ps1 --sync-jp-banner-art
```

To fill the cache without restarting the server (use the actual installed
JP master path), or inspect candidates without network access:

```powershell
.\server\.venv\Scripts\python.exe tools/import_gacha_banner_art.py --region jp --master "D:\Steam\steamapps\common\UmamusumePrettyDerby_Jpn\UmamusumePrettyDerby_Jpn_Data\Persistent\master\master.mdb" --limit 20
.\server\.venv\Scripts\python.exe tools/import_gacha_banner_art.py --region jp --master masterJP.mdb --dry-run
```

For offline-only import, pass `--jp-art-dir` pointing to authorized PNGs
named by gacha ID. No artwork is committed to the repository.

The JP server now considers direct pools and `gacha_odds_id` references in
the catalogue, uses the same indirect pool when resolving a banner, and
expands selected step-up ladder IDs to their rungs so advancement does not
become unpullable. The panel refuses banners without a known pool and the
server respects explicit selections over its own date/age/odds visibility
rules; ticket and already-used one-time offer restrictions remain. The JP index applies the explicit selection again after response adaptation,
before serialization; the associated step-up and pickup arrays are filtered
with it. Administrative writes verify readback through the Scout config
loader. Check `JP Scout wire: selected=... sent=...` after reopening Scout.
If the wire IDs match but the displayed IDs differ, client rendering remains
unverified; no client or installed master is modified.

## JP direct HTTPS diagnosis (Fiddler Classic)

The launcher listens on `https://127.0.0.1:8444` and the existing JP
side channel normally uses local port 8090. The plugin's legacy default
URL is different; the saved address must match the running listener.
While JP is running, use a second PowerShell window:

```powershell
.\start-jp.ps1 --diagnose-jp-connection
```

With the same server process running, collect one report with Fiddler
closed, one open, and one closed again. Do not restart the server between
reports. Use `--redirect-config "C:\path\to\redirect.cfg"` if necessary.

The read-only command does not start a second server. It performs three
independent direct HTTPS requests to GET /; no API payload is sent.
Each sample reports TCP, certificate identity/hostname verification,
HTTP status, elapsed milliseconds by phase, and the final stage.
TCP and TLS each have a 3-second timeout; HTTP has an independent
10-second total send/read deadline. Three attempts can take approximately
48 seconds in the worst case, plus the separate local checks.
`direct_https` is the first sample (compatible with the old report);
`direct_https_samples` and `direct_https_successes` describe all three.
`arming_tcp` and `arming_http` distinguish opening the side-channel socket
from receiving HTTP there: GET / normally returns 404, never calls /arm,
and does not read or send session credentials. Proxy indicators describe
Windows/Python settings only; the probes use direct sockets regardless.
No certificate validation, trust store, proxy or plugin configuration is
modified. There are no official API requests.

| Result | Interpretation |
| --- | --- |
| TCP false | No accessible listener at the configured port at that instant. |
| TCP true, TLS false | TLS/identity failure, not an HTTP diagnosis. |
| TLS true, stage http, timeout | Connection and TLS completed, but the HTTP response was not received within the deadline. |
| HTTP 405/404 | HTTP router answered; this does not prove that the game client uses this route. |
| Arming TCP true, HTTP 404 | The local arming HTTP handler is responsive; does not prove game-side arming. |

The launcher now prints the JP launcher PID and spawned Uvicorn child PID
and the launcher interpreter version. On Windows venv forwarding processes
can make the process list look duplicated. Verify actual listener ownership
before inferring multiple server workers:

```powershell
Get-NetTCPConnection -LocalPort 8444,8090 -State Listen |
    Select-Object LocalAddress,LocalPort,OwningProcess
Get-CimInstance Win32_Process |
    Where-Object { $_.Name -match 'python' } |
    Select-Object ProcessId,ParentProcessId,Name
```

Compare those IDs with the Uvicorn startup message and check the server
console for GET / access entries during diagnostics, and POST entries when
the client is opened. Do not share session headers, keys or other private
request contents. The diagnosis runtime field refers to the diagnostic
process, not the listener interpreter.

### Investigation from 162678a (2026-12-27)

Observed on the owner's Windows machine: both ports listen, TCP and
verified TLS succeed with and without Fiddler; one GET / returned 405
with Fiddler and one timed out without it. The original probe inherited
the three-second socket timeout for HTTP as well as TLS; a delayed
response reproduced that symptom without any proxy. Separate HTTP
timing and repeated samples correct the diagnostic ambiguity.

The launch path selects the same Uvicorn command regardless of WinINET
or Fiddler state (JP app, regional TLS, loopback); no proxy condition was
found. Uvicorn handles GET / itself through the FastAPI router; JP's
POST dispatch and its game transport are not invoked by this diagnostic.
The arming service uses an independent HTTP server thread. Reading the
existing plugin source shows the arming connection uses a separate TCP
socket; a listening port alone does not establish that game arming
succeeded. No plugin or security mechanisms were modified.

A separate reproducible HTTP event-loop hazard was found in the shared
calibration monitor: after 30 seconds it read the regional configuration
synchronously, including file I/O and a threading RLock. A held config
lock stalled unrelated async work on both regional contexts in the old
implementation. The eligibility check now runs via asyncio.to_thread;
the configuration predicates, region context, subprocess scheduling,
calibration cadence and persistence are unchanged. This is a demonstrated
blocking path, not proof it caused the owner's specific timeout.

Validation: 36 focused JP tests passed with the real repository master
where applicable, isolated regional data and synthetic local TLS/HTTP.
The scheduler regression failed against the pre-change function in both
regional contexts, then passed with the fix. Generic Uvicorn/FastAPI
verified HTTPS returned 405 with proxy environment absent/present/absent;
a synthetic delayed HTTP response reproduced a read timeout after TLS.
Full JP app integration could not run in this environment because its
lz4 dependency was unavailable. Windows/Fiddler and the actual game
client were not run here. The exact Fiddler dependency remains unproven;
do not infer it from a successful probe or disable security controls.

### Client-side transport follow-up (2026-12-27, base 769e7e5)

Owner's second report with Fiddler closed: 3/3 direct TLS + HTTP
responses (405 in 19, 5 and 4 ms), side-channel TCP open and GET /
404, proxy inactive, saved Redirect configuration matching. The game
still failed. This proves local HTTPS availability at the sampled times,
not that the game client reached the application.

Static review:
- Both regions use the same plugin's managed POST URL hook
  (`try_install_post` / `hk_post`); the JP code additionally has a
  separate startup-dependent native hook and arming side channel.
  The menu distinguishes hook installation failure from arming failure.
  The URL hook's counter is not a network acknowledgement.
- The plugin's arming exchange uses its own TCP socket, not an HTTP
  proxy. A GET / 404 does not establish that the real arming exchange
  occurred. There is no Fiddler condition in the examined path.
- The existing certificate hook is specific to a Windows certificate
  policy API. Successful Python TLS with its explicit CA does not establish
  that the client's Windows TLS implementation uses the same trust path.
  Neither that hook nor certificate verification, native hooks, encrypted
  transport, game/session data or proxy settings have been changed.
- Global and JP have distinct POST dispatch/transport functions.
  Ordinary HTTPS GET / exercises neither game transport. The local
  server initially had no redacted arrival observation before routing;
  the side channel suppressed normal HTTP request logging entirely.

A demonstrated diagnostic defect was corrected: Python stripped an
initial UTF-8 BOM from `redirect.cfg`, unlike the plugin's Rust parser.
If the BOM precedes `enabled=1`, Python incorrectly reported enabled.
An empty duplicate server assignment is ignored by the plugin, but was
previously interpreted as an empty address in the diagnostic; uppercase
HTTPS scheme normalization also differed. The report now matches these
behaviors and exposes `utf8_bom` without rewriting the file. The report
still describes saved settings, not the live in-memory plugin state.
There is no evidence that the owner's actual file contained a BOM.

A new optional diagnostic collects only fixed marker counts from at most
256 KiB of the existing Hachimi log (automatically checks two conventional
locations, or use `--redirect-log "C:\path\to\hachimi.log"`). No raw log
lines, URLs, paths, request data, credentials or IDs are returned. Counts
can be historical; do not infer current hook state from them alone.

For a real arrival comparison, stop JP once, then start with:

```powershell
.\start-jp.ps1 --trace-jp-connection
```

With the same server running, start the game with Fiddler closed and
attempt connection. Record the time. Then close the game, open Fiddler,
start the game and retry. In another PowerShell window:

```powershell
Get-Content .\server\logs\server_jp.log -Tail 300 |
    Select-String 'JP-CONNECTION'
.\start-jp.ps1 --diagnose-jp-connection
```

Default INFO logging is required. The tracing option is temporary per
launch (no configuration or persistence writes apart from existing
rotating logs); normal JP startup and Global do not enable it. The
trace reports only fixed tokens, local observation IDs, method class,
HTTP status and duration. No raw URL, header, body, session, credential
or query value is added to the trace. Share only lines tagged
`JP-CONNECTION` and the JSON report, not entire logs.

| Trace while attempting game login | What it establishes |
| --- | --- |
| No side-channel arm arrival and no HTTPS POST arrival | Neither request reached the local HTTP handlers. |
| Side-channel arm arrival/200, no HTTPS POST arrival | Side-channel handler selected a 200 response; HTTPS POST not observed by ASGI. |
| HTTPS POST arrival, 400 response | HTTP reached application; consult existing server error classification locally. |
| HTTPS POST arrival, no response/end | Application has not yet finished; timing and subsequent logs matter. |
| HTTPS POST 200 response | Application sent a response to the ASGI server; not proof the client accepted or received it. |

Three diagnostic GETs and side-channel GET / (kind=other) are expected
and are not game traffic. No cross-channel correlation of individual
requests is claimed. The exact Windows/Fiddler dependency remains
unproven; do not change trust or security settings based on these tests.

Validation: 40 focused JP tests passed (including the existing master
and TLS tests), with synthetic ASGI request/response, redaction, regional
opt-in and saved-config/log cases. The actual Windows game, Fiddler,
native hooks and real arming exchange were not executed here; the full
JP app still requires the unavailable lz4 dependency. This update
corrects diagnostic defects and adds observability, not a confirmed
client connectivity repair.

### TLS trust follow-up (2026-12-27, base ac1e0b7)

The owner's A/B trace shows arming at 12:29:54 (200, no HTTPS
POST), then at 12:30:36 (200, followed by six HTTPS POST responses
with status 200 across the successful Fiddler session). Further arming
requests at 12:30:49 and 12:30:56 also returned 200. The diagnostic
GET / samples completed in 18, 6 and 6 ms. The log-tail summary has
one JP plugin-load marker, one POST hook installation marker, one
first redirect marker, one armed marker, and one certificate-hook
failure marker. The configuration is reported enabled and matches
the listener, without BOM. The latest report was collected with
Fiddler enabled; the marker counts are historical, not tied to the
failing client process.

Source review of `plugin/hachimi_redirect/src/lib.rs`: the certificate
hook is **not** an IL2CPP method. Both regions call
`install_cert_hook`, which resolves the Windows native
`crypt32!CertVerifyCertificateChainPolicy`; the existing signature
uses the system ABI and the arguments of the Win32 API. The managed
POST hook is a separate installation. The existing certificate path
can override policy errors; repairing or expanding that behavior
would not be a valid TLS trust fix. This patch leaves the DLL and
all client-side security/transport code unchanged.

Microsoft's API documents that the function return value indicates
whether the policy could be evaluated, not whether the certificate
passed; certificate policy results are reported separately in the
status structure. The two failure log branches (export resolution
or interception failure) previously collapsed into the same
diagnostic marker. The summary now distinguishes them and reports
the last certificate hook event in the bounded log tail, still
without exposing raw log lines.

References:
- https://learn.microsoft.com/en-us/windows/win32/api/wincrypt/nf-wincrypt-certverifycertificatechainpolicy
- https://docs.python.org/3/library/ssl.html#ssl.SSLContext.load_default_certs
- https://learn.microsoft.com/en-us/dotnet/api/system.net.security.sslstream.authenticateasclient

The launcher generates a self-signed public certificate valid for
the local addresses. It does not install a trust anchor. The old
HTTPS check supplied that certificate to Python's SSL context as an
explicit trust input; it could therefore succeed independently of
Windows' normal certificate trust. A regression now demonstrates
that the very same listener can return 405 with explicit trust, yet
fail certificate verification with default trust. This proves a
diagnostic gap, not that the owner's Windows certificate is rejected.

Run the existing command with Fiddler closed and the same JP server
running; no server restart or DLL replacement is needed:

```powershell
.\start-jp.ps1 --diagnose-jp-connection
```

New fields:
- `direct_https.trust_source=configured_pem`: explicit local trust,
  retaining hostname and exact certificate identity checks.
- `default_trust_https`: normal Python default trust context,
  including Windows stores on Windows and applicable OpenSSL defaults.
  Certificate verification errors report the verification code/message.
- `windows_native_tls`: standard Windows/.NET SslStream handshake
  to loopback with default certificate validation, no callback,
  followed by exact leaf comparison. No HTTP request. The child
  process is bounded to 10 seconds; native availability/failures are
  separately reported. It is not a probe of Unity or its in-process
  hooks. Normal OS certificate chain processing remains enabled.
- `redirect_log.last_certificate_hook_event`: last recognized
  certificate-hook status in the bounded log tail, not current process
  proof. The counts distinguish missing export, failed installation,
  and successful installation.

The PEM identity comparison now explicitly selects the leaf, allowing
a certificate file with intermediate certificates rather than treating
a complete PEM chain as one DER object.

| Explicit PEM | Default/native TLS | Interpretation |
| --- | --- | --- |
| succeeds | verification fails | Local listener is reachable but its certificate is not accepted by that normal trust path. |
| succeeds | native succeeds | The native probe accepts the same leaf; a client-specific failure remains possible. |
| succeeds | native unavailable or times out | No native trust conclusion. |
| fails | any | Check certificate/endpoint identity and listener configuration first. |

A legitimate deployment uses a certificate for the exact local endpoint
issued by a development PKI whose trust the owner or administrator has
explicitly approved. The launcher already reuses the JP pair in
`server/certs/jp.cert.pem` and `server/certs/jp.key.pem`, so an existing
approved certificate chain and matching private key may be supplied by
the owner without touching Global's separate pair. Back up the existing
JP pair before any manual replacement. Keep the private key local; do
not commit it. The certificate must be valid for the loopback IP,
within its validity period, and suitable for server authentication.
Never install an unknown root, disable certificate verification,
accept mismatched identities or use a game-specific verification
bypass. No trust store or certificates are changed automatically by this
diagnostic or patch.

Validation: 43 focused JP tests passed with isolated scratch data and
the real repository master where applicable. A synthetic TLS listener
reproduced explicit-trust success, default-trust rejection, then
default-trust success with a deliberately selected temporary CA input.
Native probe output handling, rejection, identity mismatch, timeout and
certificate log marker distinction were tested with mocks. Windows/.NET,
actual Hachimi DLL, Fiddler and the game client were not executed here;
the definitive cause of the owner's failure is still unconfirmed.

### Explicit JP Windows local TLS setup (2026-12-27, base 63974ee)

The owner's subsequent report with Fiddler closed establishes a real
trust failure: three explicit-PEM HTTPS requests returned 405, but the
normal Python TLS context rejected the self-signed listener
(`SSLCertVerificationError`, verify code 18) and the standard Windows
SslStream probe returned AuthenticationException. The log-tail marker
distinguishes a native hook installation failure (1) from a missing
crypt32 export (0); the arming listener and POST hook were reported
operational. The plugin's native installer calls the Hachimi-provided
interceptor and records a zero trampoline as failure. The reason for that
zero is not available in the log (e.g. unavailable interceptor or
interception failure); it is not an IL2CPP signature error. We do not
attempt to make the existing policy-error override work, patch its
signature, or relax TLS checks. Instead, use a properly issued and
explicitly trusted local certificate, with ordinary chain and hostname
validation.

**One-time setup (Windows, same user account as the client):**

1. Stop the JP server; close Fiddler and the game.
2. Run from the repository root:

```powershell
.\start-jp.ps1 --setup-jp-local-tls
```

3. Review the displayed SHA-256 fingerprint and approve only your
   locally generated development CA. The command modifies the
   Windows **CurrentUser Root** trust store only after explicit approval.
   Windows can display a separate certificate trust confirmation;
   decline if the identity/fingerprint is unexpected. Never share the
   private key or install a CA from a third party. Root trust affects
   other applications using the same account's trust store; it is not
   an application-specific trust store.
4. The setup command exits without starting the server. Start JP as
   usual:

```powershell
.\start-jp.ps1
```

5. With JP running and Fiddler closed, verify:

```powershell
.\start-jp.ps1 --diagnose-jp-connection
```

Expected: `jp_local_tls_enabled=true`, explicit configured-CA TLS 405,
`default_trust_https.trusted_local_certificate=true` and
`windows_native_tls.trusted_local_certificate=true`. These verify
the actual certificate and normal trust paths, not the success of the
game client. Then attempt the game connection. Do not ignore a failure
or change verification settings.

The dedicated directory `server/certs/jp-local-tls/` is gitignored.
It contains only the public CA, the leaf certificate and the leaf
private key plus an activation marker on successful trust setup.
The self-signed CA has a 400-day lifetime, CA path length zero,
critical name constraints for localhost and 127.0.0.1/32, and
server-authentication usage. The 365-day end-entity certificate is
issued once with exact DNS localhost and IP 127.0.0.1 SANs, server
authentication EKU and no CA signing capability. The randomly generated
CA signing key is never serialized or retained. The CA's name constraints
are an additional defense, not a guarantee of how every trust-anchor
implementation enforces constraints. Protect the leaf private key and
the local project directory. This is for this local listener, not a
general-purpose development CA or a remote host.

Setup validates signatures, identities, subject alternative names,
constraints, usages, certificate dates and key pairing before trust
activation. It uses the approved SHA-256 fingerprint to add only the
exact generated public CA, without a machine-wide install or permanent
proxy, firewall, registry proxy, game-client, or Hachimi DLL change.
A repeated setup reuses the same valid pair rather than issuing another
root. Normal startup does not import certificates; with activation
present it validates and uses the dedicated JP pair. Existing legacy JP
and Global certificate/key pairs remain untouched. Diagnostics use the
dedicated CA as explicit trust input, but still compare the actual
server leaf and separately check ordinary OS trust.

**Rollback:** stop JP and run
`.\start-jp.ps1 --remove-jp-local-tls`. Review/approve removal of the
same exact CA from CurrentUser Root. The command clears the activation
marker after confirming the trust operation, leaves the generated files
for audit/reuse and restores legacy JP selection. No other CA is removed.
If Windows refuses the trust mutation or times out, no automatic retry
or startup takes place; inspect the exact fingerprint in Windows
certificate management. If a trust mutation succeeds but activation
cannot be written, the CA may still be in the store: use the removal
command before deleting/moving any bundle files. Expiry is deliberately
not renewed silently: remove the old trust first, archive the complete
inactive bundle elsewhere under your own control, then run explicit
setup again.

Microsoft documentation for the user store:
https://learn.microsoft.com/en-us/powershell/module/pki/import-certificate

Validation: 47 focused JP tests passed in isolated scratch storage,
including a generated constrained CA plus leaf with real local TLS,
explicit CA trust success, untrusted default rejection and trusted
default success, generated bundle reuse, legacy/Global byte preservation,
invalid bundle refusal, approval/failure sequencing, exact fingerprint
and current-user store command tests. The Windows trust store operations
were mocked; no real user store, game client or Fiddler was modified in
the test environment. Confirm actual Windows trust and game login using
the commands above. No game inventory, progress, sessions or transport
implementation changed.
