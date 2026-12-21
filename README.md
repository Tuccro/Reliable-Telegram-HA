# Reliable Telegram

![Reliable Telegram](custom_components/reliable_telegram/brand/icon.png)

Keep Home Assistant notifications through a network outage. A failed connection such as `httpx.ConnectError` normally ends a Telegram action. Reliable Telegram saves the rendered request locally and lets a background worker deliver it through your existing [Telegram bot](https://www.home-assistant.io/integrations/telegram_bot/).

**A successful action means that Home Assistant saved your request to the queue.** Telegram may receive it later. Delivery can fail permanently, and retries can produce duplicates. There is no exactly-once guarantee.

## Installation

Target versions are Home Assistant Core 2026.10.4 through 2026.12.x, with tests on 2026.10.4 and a separate startup and schema check on 2026.12.3. Development uses Python 3.14. The integration adds no runtime packages.

1. Configure the official Telegram bot integration and its allowed chats. Test a regular `telegram_bot.send_message` in **Developer tools → Actions**.
2. Install using one of the methods below and restart Home Assistant.
3. Open **Settings → Devices & services → Add integration → Reliable Telegram**. Confirm setup. One queue handles all configured bots. No additional token is needed.
4. Use **Configure** on the integration to adjust its options. The entity and action descriptions are available in English and Ukrainian.

### HACS custom repository

Once these files are published on GitHub, open HACS, choose **Custom repositories** from the menu, enter `https://github.com/Tuccro/Reliable-Telegram-HA` and select **Integration**. Add the repository, search for **Reliable Telegram**, and download it. This procedure does not require a listing in the default HACS catalog.

### Manual installation

Copy the complete [reliable_telegram directory](custom_components/reliable_telegram) into the Home Assistant configuration directory. Check that `config/custom_components/reliable_telegram/manifest.json` exists alongside the Python modules, translations and brand directory. Do not copy the repository root into `custom_components`.

## Migrate actions

For sends and numeric edits, replace `telegram_bot.` with `reliable_telegram.` in the action name. Keep the configuration entry ID of the **official bot**. Replace the sample IDs below with real values.

```yaml
action: reliable_telegram.send_message
data:
  config_entry_id: "<existing_config_entry_id>"
  chat_id:
    - -1001234567890
  message: "Power restored at {{ now().strftime('%H:%M') }}"
  max_attempts: 0
```

```yaml
action: reliable_telegram.edit_message
data:
  config_entry_id: "<existing_config_entry_id>"
  chat_id: -1001234567890
  message_id: "3"
  message: "Voltage {{ states('sensor.voltage') }} V"
  max_attempts: 2
```

Home Assistant renders Jinja once. Each retry uses the captured values, including timestamps, titles, keyboards and buttons. The official bot still applies its current defaults to omitted fields.

- Specify a Telegram notify `entity_id` or list of entities, or use `config_entry_id` with `chat_id`. A send accepts one chat ID or a list. An edit accepts a single numeric chat ID per direct target. Entity targets resolve to bot and chat IDs before storage. Duplicate destinations in a single call are combined.
- If only one bot exists it can be inferred. With no explicit targets the first configured chat of the selected bot is used. Prefer explicit destinations. Empty target lists, missing bots, unresolved notify entities and ambiguous bot selections are rejected. The official bot checks chat permissions at delivery.
- Both actions support `message`, `title`, `parse_mode`, `inline_keyboard` and `disable_web_page_preview`. Sends also support `keyboard`, `resize_keyboard`, `one_time_keyboard`, `disable_notification`, `reply_to_message_id`, `message_thread_id` and `message_tag`. The queue forwards these to the official action.
- Replace legacy `target` with `chat_id` and remove deprecated `timeout`. Use a positive numeric `message_id` for edits. The bot's `last` lookup changes with intervening messages and can disappear on restart.
- Remove `response_variable`. A queued send cannot immediately return Telegram message IDs. If later actions need an ID, consider an automation listening for the official `telegram_sent` event with a distinct `message_tag`. A subsequent edit runs independently and can overtake pending sends.

## Retry settings

| Option or action field | Send | Edit |
| --- | ---: | ---: |
| Maximum attempts, `max_attempts` | 0 (unlimited) | 3 |
| First retry, `initial_delay` | 5 s | 5 s |
| Delay ceiling, `max_delay` | 300 s | 300 s |
| Backoff factor, `multiplier` | 2 | 2 |
| Persistence | Always | Always |

The UI has separate attempt limits for sends and edits and shared delay defaults. All four fields can be overridden independently on either action. The wrapper strips them before calling Telegram. The first call counts as attempt one. A budget of **1** disables retries, **3** allows two retries, and **0** continues until success or a permanent failure. Use a finite budget for messages where duplication is especially costly.

```yaml
action: reliable_telegram.send_message
data:
  entity_id: notify.my_telegram_chat
  message: "Backup completed"
  max_attempts: 4
  initial_delay: 10
  max_delay: 90
  multiplier: 1.5
```

For attempt number *n* starting at 1, the retry delay is the smaller of the ceiling and `initial_delay × multiplier^(n−1)`, adjusted by up to 10% random jitter and clamped between one second and the ceiling. Defaults give roughly 5, 10, 20, 40, 80, 160 and then 270–300 seconds. Telegram's exposed `retry_after` is a minimum even above the ceiling. It also pauses new dispatches for that bot, including manual retries. Calls already in flight may finish.

Attempt limits accept 0–1,000,000. Delays are whole seconds from 1 to 86,400 with the initial delay at most the ceiling. The multiplier ranges from 1 to 100. New requests capture the effective policy. Editing the options leaves existing budgets and schedules intact, including when retrying failed items.

## Queue behavior

The [design notes](ARCHITECTURE.md) explain the Core APIs, exception propagation and storage choice.

1. The action validates and snapshots the request, splitting sends into one item per chat. Admission is atomic across destinations. A capacity or write failure raises an action error.
2. One scheduler records attempts before dispatch and waits for completion, new work or the next deadline. It runs up to four sends and two edits concurrently. Each call to the official action is awaited, with a 90-second timeout.
3. Sends are FIFO within a bot and chat, across topics. Power lost, restored and lost again produce three distinct notifications in order. A waiting send holds later sends to that chat. Other chats can proceed. A successful destination is removed independently, and a permanent or exhausted failure releases the next item.
4. By default, the newest pending edit replaces older ones for the same bot, chat and message ID. It receives a fresh budget. An earlier call already on the network may still succeed. The worker waits for it to finish before starting its replacement and ignores obsolete retries. Disable **Keep only the latest pending edit** for sequential edits.
5. Home Assistant saves a private, versioned JSON snapshot at `<config>/reliable_telegram.<entry_id>.json` using atomic file replacement in its executor. Reloads and restarts preserve counters, retry schedules and bot cooldowns. An interrupted attempt counts as ambiguous and consumes its recorded attempt. Unreadable or unsupported snapshots stop setup to protect the file.

The queue holds **1,000** pending destinations by default, including active records. The failed collection retains **100** records. Both limits are configurable from 1 to 10,000. Lowering capacity preserves accepted work and prevents growth above the new limit. Reducing failed retention takes effect on the next failure. The oldest failures are evicted with a warning. Complete snapshots favor modest notification traffic. Larger queues, long messages and slow storage increase write time.

## Delivery outcomes

| Observation | Behavior |
| --- | --- |
| DNS, connection failure, connection timeout, HTTP 5xx, temporarily unloaded bot or missing action | Retry within budget |
| HTTP 429 or Telegram flood control | Retry using backoff and any exposed wait period |
| Invalid credentials, denied chat, invalid parameters, deleted or non-editable message | Reject invalid input early or retain a permanent failure |
| Telegram reports “Message is not modified” for an edit | Count as success |
| Read timeout, interrupted write or response, unknown error | Treat as ambiguous and retry within budget |

The worker checks chained exceptions and structured status information, with limited text matching when details are lost. Telegram setup failures may surface only as an unloaded entry. Correct a bot authentication problem in the official integration. Opaque errors can retry indefinitely under an unlimited policy.

**A duplicate is possible.** Telegram has no idempotency key for `send_message`. Telegram may accept a message before a timeout, crash or loss of the local completion record. The worker holds completed results in memory and retries saving them if disk writes fail. Restarting during that window can replay the attempt. A finite budget can also run out while delivery remains uncertain. Do not rely on this integration as the sole channel for emergency alerts.

## Monitoring and management

The Reliable Telegram device exposes diagnostic sensors. Entity IDs below are typical for an English installation.

| Sensor suffix after `sensor.reliable_telegram_` | Meaning |
| --- | --- |
| `pending_messages` | Outstanding destinations, including active attempts |
| `failed_messages` | Retained failures including superseded edits |
| `sent_messages` | Successful operations, including edits and unchanged edits |
| `retry_count` | Automatic or accelerated attempts after the first within each budget |
| `last_success` | Most recent successful completion time |
| `last_error` | Most recent delivery failure category, retained after recovery |
| `oldest_pending_message_age` | Seconds since creation, zero when empty, refreshed on changes and every minute |

These are historical measurements. A previous success cannot establish current connectivity. Consider an alert over a separate channel when the oldest age exceeds your tolerance or the failed count rises.

Run administrative actions in **Developer tools → Actions**. They take no parameters and apply across all bots.

| Action | Effect |
| --- | --- |
| `reliable_telegram.retry_pending` | Make waiting records due now. Keep budgets, ordering and bot cooldowns. |
| `reliable_telegram.retry_failed` | Append eligible failures with fresh attempt counters and original policies. Reject the whole replay if it will not fit. Older edits superseded by later updates stay archived. Replays can duplicate messages. |
| `reliable_telegram.clear_failed` | Permanently delete all retained failures including superseded edits. Pending messages and historical counters remain. |

**Removing the integration deletes the queue file**, including pending messages and history. Disable or reload the entry to keep it.

## Privacy and troubleshooting

- The integration never requests the bot token. Keep secrets out of messages and buttons. A guard rejects common bot-token patterns. Rendered messages, IDs and parameters are stored in plaintext with private file permissions. Protect the config directory, automation traces and backups. Restoring an old backup can replay deliveries.
- Download diagnostics from the integration entry for counts, settings and sanitized error categories. Logs throttle repeated warnings by category for five minutes. Enable diagnostic logging in options and set `custom_components.reliable_telegram` to debug to see operation types and attempt numbers. Other components and Core debug traces may record service data.
- **Queue growing** — Check the official bot entry, network and allowed chats. A failed head blocks sends to that chat. After recovery use `retry_pending`. A bot cooldown still applies.
- **Action rejected** — Check target IDs, the policy, free disk space, file permissions and capacity. Fix the problem and submit again. An enqueue error requires attention from the originating automation.
- **Failures accumulating** — Check bot permissions, formatting and numeric message IDs before using `retry_failed`. Replaying an invalid payload repeats the same error. Send a corrected request separately.
- **Snapshot error** — Preserve the original file and resolve permissions or restore a known-good backup while Home Assistant is stopped. Check the installed integration version before attempting recovery.

## Manual verification

1. Use a test chat and a unique message. Confirm the sent counter rises and the queue empties.
2. Temporarily disable the official bot entry, keeping Reliable Telegram enabled. Queue two sends to an explicit bot and chat, then two edits to one existing message. Use unlimited attempts for this exercise.
3. Reload Reliable Telegram. Confirm three pending items remain. Re-enable the bot and call `retry_pending`. Verify the sends arrive in order and the newest edit wins.
4. Test a disallowed chat with `max_attempts: 1`. Verify the failed count increases. Only clear failures if all retained records are disposable.

## Development

Use a clean Python 3.14 virtual environment.

```sh
python -m pip install -r requirements-test.txt
PTB_TIMEDELTA=1 python -m pytest
ruff check .
ruff format --check .
```

Tests use real Home Assistant service registration, config entries, local snapshots and mocked Telegram calls. The [workflow](.github/workflows/validate.yml) runs a separate Core 2026.12.3 smoke test, hassfest and the HACS repository validator. Before publishing, set the GitHub description, topics and issue tracker per the [HACS requirements](https://www.hacs.xyz/docs/publish/start/).

[MIT license](LICENSE)
