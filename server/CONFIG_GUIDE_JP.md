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
URL is different (`https://127.0.0.2`, port 443); its actual configured
URL is not visible from the repository. While the JP server is running,
run this from a second PowerShell window:

```powershell
.\start-jp.ps1 --diagnose-jp-connection
```

Run it once with Fiddler closed and once with Fiddler open. If the
Hachimi configuration is elsewhere, pass its actual path using
`--redirect-config "C:\path\to\redirect.cfg"`.
The command does not start another server. It checks TCP, verifies the
direct TLS peer against `server/certs/jp.cert.pem` (including hostname and
certificate identity), sends a harmless GET /, checks port 8090 and reports
proxy flags and whether the saved redirect address matches the listener.
It does not read account credentials, modify proxy settings or trust stores,
disable TLS verification, send an official API request, or edit the plugin.

If direct TLS succeeds with Fiddler closed (HTTP 404 or 405 is fine), the
local server listener and its certificate are functioning; that does not
prove Unity is using the same route. Compare the proxy indicators and
redirect config, then check the server log for arriving client requests.
If direct TLS fails, the reported TCP/certificate error narrows the cause.
A definitive Windows/client-side cause has not been demonstrated remotely.

Regression evidence: 32 focused JP tests, including the actual repository
master, synthetic PNG/HTTP branches and local verified TLS with a temporary
certificate. GameTora sample verified in memory; no game client was run.
