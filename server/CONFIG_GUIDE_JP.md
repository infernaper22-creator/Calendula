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

## Gacha files are shared with Global

`gacha_banners.json` and `gacha_odds.json` are read from `server/data/`, not
`server/data/jp/`, so both regions use the same files. Their format is in
CONFIG_GUIDE.md. Banner ids differ between the two master.mdb files, so an
exact-id section written for Global has no effect on JP. A `"*"` section
applies to both regions.
