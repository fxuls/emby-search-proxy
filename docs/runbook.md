# Runbook

All commands assume `cd ~/homelab/emby-search-proxy`. API key for smoke tests:
the "Fx" key in Emby's `authentication.db` (see
Emby → Settings → API Keys). Never commit it.

## Deploying a change

1. Edit, then run the offline tests:
   ```bash
   python3 -m unittest discover -s tests
   ```
2. Try it on a side port without touching live traffic:
   ```bash
   docker build -q -t emby-searchfix:test searchfix/
   docker run -d --name searchfix-test --network emby_default --network-alias searchfix-test \
     -e EMBY_UPSTREAM=http://emby:8096 emby-searchfix:test
   sed 's/server searchfix:8080/server searchfix-test:8080/' nginx/default.conf > /tmp/test.conf
   docker run -d --name emby-proxy-test --network emby_default -p 8098:8096 \
     -v /tmp/test.conf:/etc/nginx/conf.d/default.conf:ro nginx:1.31-alpine
   EMBY_API_KEY=<key> scripts/smoke.py http://localhost:8098
   docker rm -f searchfix-test emby-proxy-test
   ```
3. Commit, then roll it out.
   - **searchfix code** (no Emby interruption; searches fall back to Emby for a few seconds):
     ```bash
     cd ~/docker/emby && docker compose build searchfix && docker compose up -d searchfix
     ```
   - **nginx config** (graceful reload, no dropped streams):
     ```bash
     docker exec emby-proxy nginx -t && docker exec emby-proxy nginx -s reload
     ```
     Check first that the container sees the edit:
     `docker exec emby-proxy grep -c '<new text>' /etc/nginx/conf.d/default.conf`.
     `default.conf` is a single-file bind mount, so an editor that saves by
     writing a new file (most do) leaves the container on the old copy, and
     the reload changes nothing. Then the only way in is to recreate the
     container (`docker compose up -d --force-recreate --no-deps emby-proxy`,
     a ~2 s blip that drops active streams), so do it when nothing is playing.
4. Verify: `EMBY_API_KEY=<key> scripts/smoke.py` (defaults to :8096).
5. If the compose services changed, update `deploy/compose-services.yml` to match.

## Cutover / rollback

Scripted in `scripts/cutover.sh`. Rollback needs only the backup
`~/docker/emby/docker-compose.yml.pre-searchproxy.bak`, the compose file from before the proxy.
The staged cutover file was removed after the 2026-09-30 cutover. To cut over
again after a rollback, recreate it from the live file plus `deploy/compose-services.yml`.

```bash
EMBY_API_KEY=<key> scripts/cutover.sh              # dry run: validates everything, shows who is playing
EMBY_API_KEY=<key> scripts/cutover.sh --apply      # refuses during playback unless --force
EMBY_API_KEY=<key> scripts/cutover.sh --rollback
```

`--apply` does the following, and restores the backup automatically if any step fails:
1. Installs the staged compose file (emby loses its `8096:8096` mapping; adds searchfix + emby-proxy).
2. Runs `docker compose build searchfix && docker compose up -d`. Emby is recreated, a ~30–60 s interruption.
3. Waits for :8096, then sets Emby `ProxyHeaderMode=AllAddresses` via the API.
4. Runs `scripts/smoke.py`, then, if `RELAY_CONTAINER`/`RELAY_PORT` are set, checks the remote path through that relay to :8096.

## Manual rollback (if the script itself can't run; ≈1 minute of Emby downtime)

```bash
cd ~/docker/emby
cp docker-compose.yml docker-compose.yml.with-searchproxy.bak
cp docker-compose.yml.pre-searchproxy.bak docker-compose.yml
docker compose up -d --remove-orphans     # emby gets :8096 back; proxy containers removed
```
Then set Emby → Settings → Network → *Read proxy headers* back to **No**.
Nothing else depends on the proxy.

Emergency: if nginx is wedged and you can't think, `docker restart emby-proxy`.

## Troubleshooting

| Symptom | Check |
|---|---|
| Emby unreachable on :8096 | `docker ps -a --filter name=emby-proxy`; `docker logs --tail 50 emby-proxy`. If nginx is fine, check Emby itself: `docker exec emby-proxy wget -qO- http://emby:8096/emby/System/Ping` |
| Search ordering looks like stock Emby | `docker logs --tail 20 emby-searchfix`. `skip` lines show requests it saw but didn't re-rank, and why (e.g. an explicit `sortby`). No lines at all means searchfix is down (nginx falls back to Emby) or the client doesn't search via `/Items`+`/ItemTypes` |
| A specific result ranks badly | Reproduce: `curl "http://localhost:8096/emby/Users/<uid>/Items?api_key=<key>&SearchTerm=<q>&Recursive=true&Limit=16"`. Add the case to `tests/test_rank.py`, tune `rank.py`, deploy |
| Remote playback errors | Not this proxy first: see gotchas.md "socat relay drops long connections". Then `docker logs emby-proxy` |
| Dashboard shows every client at 172.x | `ProxyHeaderMode` got reset. Set *Read proxy headers* to Yes |

## Search log

- File: `~/docker/emby/searchfix-data/searches.db` (owned by mc). Telegram: `/searches`,
  `/searches 30`, `/searches alexis`.
- Ad hoc: `sqlite3 -readonly ~/docker/emby/searchfix-data/searches.db "select datetime(ts,'unixepoch','localtime'), user_name, client, device, term, top_name from searches order by ts desc limit 20"`
  (no sqlite3 CLI on the host: use `python3 -c` with `sqlite3.connect(...?mode=ro, uri=True)`).
- Test traffic: send header `X-Searchfix-Test: 1` (smoke.py/eval.py do) or it lands in the log.

## Request log

nginx writes one line per API request to `/var/log/emby-requests/req-YYYY-MM-DD.log`
(host: `~/docker/emby/request-logs`, bind mount added in the compose file). Use it to see what a
client app actually asks Emby for (e.g. which query an Android TV app makes for an actor page).

- **Skipped:** video/audio/HLS streams, images, websockets, playback progress pings,
  `/System/Ping`, static web files. Everything else is logged.
- **Columns (tab-separated):** time (ISO 8601, **UTC**: the container has no timezone, so files
  roll over at 17:00/18:00 Mountain), client IP, app, device, method, URL, status, bytes,
  seconds, backend (`emby_up`/`searchfix_up`), user agent. App/device come from the
  `X-Emby-Authorization` header (`Client=`/`Device=`), else from the `X-Emby-Client` /
  `X-Emby-Device-Name` query args that most Emby apps send instead (URL-encoded as sent).
  Requests with no request line (a periodic empty connection nginx answers 400) are skipped.
- **Tokens:** `api_key`, `X-Emby-Token`, `X-MediaBrowser-Token`, `AccessToken` and `Token` query
  args are replaced with `REDACTED` (up to 3 per URL). The `X-Emby-Authorization` header itself is
  never logged. Request bodies are never logged.
- **Retention:** 14 days, host cron `find ~/docker/emby/request-logs -name "req-*.log" -mtime +13 -delete`.
- The directory is mode 777 because the nginx worker (uid 101) creates the files.
- A variable in the log path makes nginx check that `root` exists, hence `root /usr/share/nginx/html`
  in the server block (nothing is served from it). Without it nothing is logged and the error log
  fills with `testing "/etc/nginx/html" existence failed`.
- nginx's **error** log (`docker logs emby-proxy`) prints the full request line, tokens included,
  whenever it logs an error. That was already true before the request log.
- Off switch: replace the `access_log` line with `access_log off;`, `nginx -t`, reload.

## People signal

- Key: `.env` → `EMBY_API_KEY` (Emby API key "custom-search"). `chmod 600`, git-ignored.
  To rotate: create a new key in Emby → Settings → API Keys, edit `.env`,
  `cd ~/docker/emby && docker compose up -d searchfix`.
- Status: `docker exec emby-searchfix wget -qO- http://127.0.0.1:8080/health` → `ok people=69768 fuzzy=72508 searchlog=on`.
  `docker logs emby-searchfix | grep -E 'library:|fuzzy:'` shows index builds, snapshot loads and failures.
- Force a rebuild now: `docker restart emby-searchfix`. It loads the snapshot, then
  rebuilds when the snapshot is ≥6 h old; delete the volume file first to force it immediately.
- If Emby is down during a refresh, the old table is kept and it retries every 10 min.

## Measuring search quality

```bash
cd ~/homelab/emby-search-proxy
docker run --rm --network emby_default -v $PWD:/repo:ro -v emby_searchfix-data:/data:ro \
  -e EMBY_API_KEY=<key> -e EMBY_USER_ID=<admin user id> \
  python:3.12-alpine python /repo/scripts/eval.py --n 400 --variants --live
```
Run it before and after any weight change; add a CASES entry for every
"search looks wrong" report.

Whole-library check (every show/movie/collection searched for its own title;
~30 s, read-only, test traffic stays out of the search log):
```bash
set -a; . ./.env; set +a; scripts/selfsearch.py            # exit 1 = a title loses to something else
scripts/selfsearch.py --offline-only                         # rank.py only, no live searches
```
Runs nightly from cron (`~/homelab/scripts/search_selfcheck.sh`), Telegram alert on a confirmed loss. The volume is `emby_searchfix-data` (compose
prefixes the project name). A bare `searchfix-data` silently creates an empty one.

## Tuning knobs

| Where | Knob | Default |
|---|---|---|
| `rank.py` | `TYPE_ORDER`, `TYPE_PENALTY`, tier values | see design.md |
| env `CANDIDATE_POOL` | items fetched from Emby before trimming | 150 |
| env `UPSTREAM_TIMEOUT` | seconds to wait for Emby | 30 |
| env `LOG_SEARCH_TERMS` | `0` logs `term='-'` instead of the search text | 1 |
| env `PEOPLE_REFRESH_HOURS` | how often the library index (counts + names) is rebuilt | 6 |
| env `FUZZY` | `0` turns typo matching off | 1 |
| `fuzzy.py` | `MIN_SCORE`, `CANDIDATES` | 0.82, 150 |
| `rank.py` | `PERSON_BONUS_PER_DOUBLING`, `PERSON_BONUS_MAX` | 2, 6 |
| `rank.py` | `REPEAT_STEP`, `FREE_REPEATS`, `PARTIAL_WORD_PENALTY` | 2, 3, 2 |

## Home-row shuffle (1.9.0)

How it works and why: `docs/row-shuffle.md`. All settings are searchfix env vars in the compose file.

```bash
# see what it's doing
docker exec emby-searchfix wget -qO- http://127.0.0.1:8080/health     # ... rows=sigma0.4
docker logs --since 1h emby-searchfix 2>&1 | grep '^.\{20\}rows ' | tail
docker logs --since 1h emby-searchfix 2>&1 | grep 'rows  failed'      # should be empty

# change the nudge, or set ROW_SHUFFLE_SIGMA=0 (Emby's order) / ROW_SHUFFLE=0 (off)
cd ~/docker/emby && $EDITOR docker-compose.yml && docker compose up -d searchfix
```

## Stale home-row ids (1.10.0)

```bash
docker logs --since 1d emby-searchfix 2>&1 | grep '^.\{20\}stale' | tail   # "-> <new id>" = rescued, "unknown" = empty row
docker exec emby-searchfix wget -qO- http://127.0.0.1:8080/health          # ... stale=<ids remembered>
```
Off: `STALE_ROWS=0` in the compose file, then `docker compose up -d searchfix`.
"unknown" lines right after deploy are ids issued before searchfix started remembering; they
stop once those apps reload their home screen.

Full removal from the row path: delete the `/Sections/[^/]+/Items` line in the
`map` in `nginx/default.conf`, check the container sees it, then
`docker exec emby-proxy nginx -t && docker exec emby-proxy nginx -s reload`.
