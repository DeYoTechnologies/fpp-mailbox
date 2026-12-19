# fpp-mailbox

FPP plugin that lets Claude operate this FPP through a **private GitHub repo** instead of a browser, so no
approval click is needed per action. The FPP checks the repo every 20 s; Claude never connects to the FPP.

```
Claude --git push--> ops repo: inbox/<id>.json
FPP mailbox --polls--> runs the command --one commit--> outbox/<id>.json (+ removes the inbox file)
Claude --git pull--> reads outbox/<id>.json
```

## Using it yourself
Anyone can install this plugin. Create your OWN private ops repo (with a README so it has a first commit) and a
fine-grained token for only that repo (Contents: read and write). Whoever can push to your ops repo - you, or an AI
assistant you give access - can run every command below on your FPP: start/stop playlists, upload files, restart
fppd, and move allowed plugins to tagged releases. Keep the ops repo private and its collaborators few.

## Safety model
- Only the commands below exist. **No shell.** Unknown commands are rejected and logged.
- `plugin_update` only moves an allowed plugin to a **named release** (a git tag, or an exact commit already on
  origin's main - never "latest"); the previous commit is saved so
  `plugin_rollback` restores it. The mailbox never updates itself (update it with Plugin Manager).
- `fpp_command` only for names in `allowed_fpp_commands`; `put_file` only into media folders
  (sequences, playlists, music, videos, effects, images, scripts) from `files/` in the ops repo.
- The GitHub token lives in `/home/fpp/media/config/fpp-mailbox.token` (mode 600), is never shown again by the
  page and never written to results or the log. Give it access to the ops repo only, Contents read+write.
- The service does not depend on fppd, so it still answers when fppd is down (read logs, restart fppd).

## Command file
`inbox/<id>.json` - id = file name without `.json`, letters/digits/`._-`, max 80 chars, unique
(e.g. `20261219-1712-status`). Files run in name order.
```json
{"cmd": "log_tail", "args": {"log": "house-scores", "lines": 200, "grep": "503"}}
```
Result `outbox/<id>.json`: `{"id","cmd","ok","received","finished","result" | "error","trace"}`.

| cmd | args | does |
|---|---|---|
| ping | - | liveness + mailbox version |
| status | - | fppd status (playlist, sequence, uptime...), FPP version, allowed plugins' git describe, free space |
| log_tail | log: fppd, house-scores, mailbox, apache-error, syslog, or journal:<service>; lines (<=2000); grep | last lines of a log |
| api_get | path: /api/... | any read-only FPP API GET (playlists, schedule, overlays, files...) |
| fpp_command | command, args[] | POST /api/command, allow-listed names only (Start Playlist, Stop Gracefully, Insert Playlist After Current, Overlay Model State...) |
| fppd_restart | - | restart fppd |
| service_restart | service | systemctl restart (allowed: the allowed plugins' services, e.g. fpp-house-scores) |
| plugin_info | plugin | head, tag, last 8 commits, rollback point |
| plugin_update | plugin, and tag OR commit (7-40 hex, must already be on origin's main) | fetch, reset to exactly that release, run scripts/fpp_install.sh |
| plugin_rollback | plugin | back to the commit before the last update (run again to undo) |
| put_file | kind, name, src (files/... in the ops repo), sha256 (optional) | copy a file into /home/fpp/media/<kind>/<name>, owned by fpp |
| house_scores_test | kind: touchdown or takeover | queue the House Scores test |

## Releasing plugin changes (gated updates)
Push to the plugin repo's main, then send `plugin_update {"plugin": "...", "commit": "<sha>"}` (or a `tag` if you
made one). Check with `plugin_info`; undo with `plugin_rollback`. Plugin Manager's "Update Now" still works
(it moves to the latest main).

## Install
FPP -> Content Setup -> Plugin Manager -> "Retrieve Plugin Info" with
`https://raw.githubusercontent.com/DeYoTechnologies/fpp-mailbox/main/pluginInfo.json`, Install.
Then Status/Control -> Mailbox: ops repo (`DeYoTechnologies/fpp-ops`), token, Save. The ops repo needs at least one commit
(create it with a README).

Config `/home/fpp/media/config/fpp-mailbox.json`, log `/home/fpp/media/logs/fpp-mailbox.log`.
