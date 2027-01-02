# AnyPrintHub

**Your Anycubic printers in Home Assistant**

[Deutsch](README.md) · [Setup](#setup) · [Dashboard](#dashboard) · [Tests](#tests)

AnyPrintHub aims to fully replace `hass-anycubic_cloud_v3`, including every supported printer model and all printer controls. This alpha (`2.0.0-alpha.1`) runs independently with its own cloud client, authentication, sessions, MQTT over TLS and dashboard card. See the [migration matrix](docs/MIGRATION.md) and [development plan](docs/PLAN.md) for current coverage and outstanding work. Existing V1 entries and dashboards are left untouched.

**For isolated development instances.** No regular release yet. General application access for this integration is still unresolved. Setup stops before networking when authorized application credentials are missing. Automated tests use synthetic responses.

## Setup

1. Copy `custom_components/anyprinthub` to the corresponding directory in a separate Home Assistant test instance running Core 2026.10 or later. Use a separate test account. Concurrent sessions on the same account can displace one another. Keep production unchanged.
2. Supply only application credentials authorized for this software. Use the private JSON file `<config>/.storage/anyprinthub/application.json` or the HA process environment as described below. Restrict access to HA and protect backups. Never share credentials in source control or issues.
3. Restart the test instance. Open HA over HTTPS and select **Settings → Devices & services → Add integration → AnyPrintHub**. If the early V2 observer was installed, remove only that AnyPrintHub entry from your test instance first.
4. Choose **slicer** for an access token or, if configured, email and password. Browser verification, CAPTCHA and MFA require the official login. For **web** and **android**, supply your own valid session token. Android also requires the matching device ID. Both profiles have only been tested with synthetic data. Web only supports cloud polling.
5. Select printers. Leave all MQTT options clear for cloud polling only. Use **Reconfigure** to change the selection from the most recent cloud list. MQTT settings are under **Options**.

| Application credential | JSON string field | Environment variable |
| --- | --- | --- |
| Application identifier | `app_id` | `ANYPRINTHUB_APP_ID` |
| Cloud signing secret | `app_secret` | `ANYPRINTHUB_APP_SECRET` |
| OAuth client for optional password sign-in | `client_id` | `ANYPRINTHUB_CLIENT_ID` |

Setting any of these variables makes the HA process environment the sole source of application credentials. Incomplete configuration stops setup before any network request. Even personal access tokens require the application ID and signing secret.

HA reuses the verified session token at startup. With **slicer** you can store the access token in the local HA entry to request a fresh cloud session once per check after rejection. V2 verifies the account before saving the replacement and reconnects MQTT. Network errors and throttling retain the session. An expired access token requires signing in again. Reauthentication preserves your profile and printer selection and removes a previously stored access token if you clear the option. HA stores session, account and printer identifiers, MQTT preferences and any Android device ID locally. It discards the password. Protect HA and its backups.

### MQTT and certificates

Setup and options let you choose CA retrieval and MQTT separately. HA only reuses a cached CA if its SHA-256 fingerprint matches.

| Selection | What happens when you save |
|---|---|
| None | Cloud polling only |
| Slicer package only | Retrieve and verify the CA if needed. MQTT stays off or is turned off. |
| Slicer package and MQTT | Retrieve the CA from the Slicer package if needed. Test TLS before enabling MQTT. |
| Connect while printing | Requires MQTT. After the TLS check, connect when the cloud reports an active print on any selected printer. Disconnect on the first poll after 15 idle minutes. |
| Query light status on connection | Off by default. With MQTT, HA sends status query 1232 once per supported online printer after subscription confirmation. Reconnecting or a printer coming back online can trigger another query. This never switches lights. |
| MQTT only | Test TLS with the cached CA. If missing, HA requests it from the broker on port 8883 and verifies the chain and hostname on a second TLS connection. |

After enabling MQTT, choose always, while printing, while printing or drying, while any selected printer is online, or off (cloud only). Both activity modes include 15 minutes of idle time. In the three conditional modes the manual switch holds the connection open until turned off or reloaded. The reconnect button allows one attempt every five minutes and does not renew the cloud session. For account slicing reports, diagnostics include only the last reception time.

For a **package download**, HA retrieves the index and Linux package for [Anycubic Slicer Next](https://help.anycubic.com/en/software-and-app/anycubic-slicer-next-linux) over HTTPS. This temporarily needs up to 250 MiB plus 16 MiB of free space. HA checks the package size and SHA-256, reads the public CA matching the predetermined fingerprint and discards the package without installing it. Only the verified CA is saved to `.storage/anyprinthub/cloud-ca.pem`. Download permission applies once. HA never switches sources automatically on failure.

Anycubic sees your public IP address during retrieval. Neither CA retrieval nor the TLS test sends account data. Even with a cached CA, HA checks the broker certificate chain and hostname before saving the MQTT preference. The actual MQTT connection verifies both again. A verified CA remains cached if the broker rejects TLS.

Startup only checks the local cache. Revisit options if it is missing or damaged. MQTT remains off when verification fails. No client certificate or private key is shipped. For the MQTT connection only, V2 accepts SHA-1-signed server certificates by lowering the OpenSSL level to 0. The CA fingerprint, validity, hostname and TLS 1.2 or newer remain mandatory. HTTPS is unaffected. [Background and remaining risk, in German](docs/TLS.md#sha-1-ausnahme-für-mqtt)

**If the broker rejects the TLS handshake**, MQTT sign-in has not started yet. Leave all boxes clear and select **OK** to continue with cloud polling. Retry later in options. Sign-in and subscriptions succeeded on the international broker with the [SHA-1 exception](docs/TLS.md).

## Print assistant and firmware

- **Remaining time** uses the reported value first, then a slicer estimate or elapsed time and progress. Derived values show ≈ and their source. Paused jobs have no finish time.
- **Print queue** appears on supported printers. Admins can read the current list on demand. Queue names stay out of sensors and diagnostic exports.
- **Safeguards** lists reported switches. **Query AI status** sends 1242 once and waits for MQTT without starting the camera. Supported devices offer spaghetti and foreign object detection, sensitivity and automatic pause for spaghetti. **Refill** is specific to each ACE. **Flush volume** appears only for reported values.
- Changes are off by default. Enable them in AnyPrintHub’s MQTT options if needed. Admins with device access and active cloud and MQTT connections can review and confirm one change at a time. Safeguards and AI require an idle printer. Flush volume can also change during a verified print. Too little flushing may mix colors. Check the printer before taking further action if a change remains unconfirmed.

Open **Print assistant** in the printer view to check reported filament, belt, lost step, AI and completion photo settings. “On” means monitoring is enabled. Faults appear separately. Lights are locked while AI control is reported. Heating phases show measured and target temperatures. Filament changes show the reported unit and channel. Each printer and up to two ACE units show firmware versions and progress, including read-only update entities.

### Firmware updates

Choose **Print assistant → Firmware → Review update** on the printer. Check the printer name, unit and versions. Only an administrator can confirm one installation within 60 seconds. A slicer session, confirmed MQTT subscriptions, an idle printer and inactive dryers are required. If the device or version is unclear, use the vendor app. Firmware installation can restart the selected device. Keep power connected. An accepted request still needs confirmation from the device. Check the actual version before trying again, especially after an interrupted request. For the native HA dialog, choose **Continue in Home Assistant** after the safety check and confirm within the same time window. Other users and unattended calls without approval are blocked. The order guard survives HA restarts until the target is detected or 30 minutes elapse. No automatic retries. The installation flow has been simulated. Physical verification is pending.

### Dashboard preferences and checks

- **Printers**, **Appearance** and **HA devices** save names, order, default printer, layout, reading size, nozzle and bed units, and linked entities per browser and user. The default is used on initial selection. External switches, lights and cameras open the HA entity dialog on request. No automatic switching.
- **Filament → Usage** groups booked grams by current manufacturer, material, color or spool. The shopping list flags low spools and checks for matching material and RGB in stock. Check the actual product before substitution.
- **Diagnostics** records up to 15 minutes of selected API timings and MQTT categories in memory. Stop early or refresh to see the latest events. Export includes up to 120 samples without payloads. A reload clears the recording.
- **Migration → Notes** highlights differences in status values, file list attributes, units and state options. Direct automation and script references are checked on demand. Manually check templates, YAML and missing or disabled entities. The summary contains counts only.
- **Installation check** inspects the dashboard, local database, model, cloud, MQTT and HA backup metadata. A missing backup or one older than seven days needs review. This does not test restoration or publish a beta.


- **Dry** offers a slicer reference per ACE. Mixed materials use the lowest suggested temperature and then the shortest duration for a tie. Unknown loads suppress the suggestion. Check every spool's manufacturer instructions. Starting the dryer requires separate confirmation.
- **Skip objects** requests file details and the printer's current selection during a print. This requires admin access, a Slicer connection, MQTT and compatible firmware. Previously skipped objects stay selected. Review the names before confirming this permanent change. Check the printer after an uncertain result. The request is never retried automatically.
- **Save photo** downloads a frame from the open live view. Optionally capture one photo locally when the job reports completion. Keep the stream open and the browser visible. This does not start a camera in the background or use a cloud gallery.
- **Connection diagnostics → Download diagnostics** exports MQTT counters, failed status queries and up to 30 changes from the last 15 minutes for one printer. Only admins can export. Names, device IDs, paths and raw messages are excluded.

## Dashboard

Use the **gear** beside the bell to select a printer or open its device page in HA. **Costs** sets estimates per printer in this browser. **Diagnostics** shows cloud and MQTT status. **About AnyPrintHub** shows the version and change history.

Admins also see **Camera** for app status and updates and **Advanced → Migration** for entity mapping. The camera stays off. For FDM printers, **Filament** opens the existing spool manager. **Usage** separates the selected printer’s history from booked usage across the account. **Spools** shows recorded usage per spool and lets you edit its name, starting weight, remaining weight, low threshold and price per kilogram. Use **Slots** for a loaded spool or **Add spare spool** for unassigned stock. Filter the list by stock or low remaining weight. Assign spare spools to a compatible slot when loaded. Weight corrections do not count as consumption.

**Appearance** lets you hide individual sections in the printer view and restore them together. Choices are saved for this browser, HA user and printer. The status stays visible. **Diagnostics** shows admins the last 15 minutes of connection changes with troubleshooting tips.

Click the cube logo on the left to return to the overview. The right side of the header shows the integration version and a six-character package fingerprint above the navigation tabs. HA uses one build identifier for the panel, card and video module. Reload open tabs after updates.

- The internal rack and ACE appear one below the other. Feed information is independent of the extruder sensor. Refresh spools manually or enable the optional status query every three minutes. The material editor offers two gradient directions and day/night glow colors.
- File buttons request the root folder or first cloud page. Sensors count listed files, with `folders` and `more` indicating directories and additional pages. They stay unknown until queried and omit paths. Enable file names in the integration options to include up to 100 file names per source in the `file_names` attribute after a root listing. Check `truncated` and `more` before using it. This is off by default. Names may be visible to sensor readers and stored in HA history and backups. If the Kobra X reports a different request ID, a single unambiguous directory response is shown read-only. With a printer-generated ID, **Verify folder** compares another listing. Only root listings may omit the path. Two distinct response IDs, identical entries and a positive timestamp and size for the selected file are required. The folder is checked again before the confirmed operation. Ambiguous results stay locked. New print reviews default to leveling on supported printers. You can uncheck it. Existing automations keep their defaults.
- External jobs can reuse the last saved or associated geometry in memory for up to one hour when printer, file ID and name match. Alternatively select the matching local file, including single-plate `.gcode.3mf` with up to 100 MiB of G-code. Previewing never uploads to the cloud or starts a camera. On HTTP, the camera view recommends HTTPS before starting and still allows a manual connection attempt.
- In **Files**, preview a sliced `.3mf` locally. Pick a plate if there are several. This preview cannot upload or start a print. Unsliced models have no toolpath. History thumbnails can match different G-code extensions on the same printer and are for reference only.
- Saving and printing waits up to 25 seconds for the matching file, G-code project and material mapping. If indexing fails, inspect the saved file in the file manager. Do not upload again. A start request is never replayed.
- The **bell** lists up to 20 notifications per printer since the integration loaded. Select a notification to open the printer. The HA event `anyprinthub_event` includes `entity_id` and `type`. Alongside the job events below it covers `print_cloud_start` (cloud submission acknowledged, with `source`), `printer_error` (`code`), `drying_ended` (`box`), `filament_missing`, `material_shortage`, `mqtt_lost` and `mqtt_restored`. Choose recipients in your own HA automation for push alerts.
- **Statistics → Print costs** stores prices per kg of filament or litre of resin, average power and electricity rate in this browser per printer. Estimates only include jobs with matching units and duration. Rate changes recalculate historical estimates separately from spool records. Local and remote addresses use separate browser storage.
- Resin printers show reported exposure times, bottom layers and available resin volumes. Edit slicing parameters in Photon Workshop. Kobra 2 Plus, Photon M3 Premium, Mono M5, M5s Pro, M7, M7 Max, Photon P1 and P1 Max are recognized for **monitoring only** when the cloud reports matching model names.
- Observed transitions fire `anyprinthub_print` with `entity_id` and `type` set to `started`, `paused`, `resumed`, `finished`, `failed` or `cancelled`. Use `anyprinthub.start_printer_diagnostics` to record 15 minutes in memory and `anyprinthub.export_printer_diagnostics` with a response variable to retrieve the sanitized report.

Open **AnyPrintHub** in the HA sidebar. One dashboard is registered automatically across configured accounts. Reload the page if the entry is missing after an update. Navigation moves to the bottom on small screens. The panel follows HA light and dark mode.

- **Overview** shows accessible printers, status, reported temperatures and progress. Kobra 3 and Kobra X product illustrations were generated with AI using the V1 images as references. Color dots and slot details reflect the actual reported materials.
- **Printer** opens readings, controls and preview. Only **Start live view** starts the camera. Use the selector at the top to switch printers. Switching closes the current view and discards file selections.
- **Spools** shows FDM materials, colors, remaining amounts and inventory. Under **Files**, drop G-code or tap to choose it. Spool management, the file manager and native cameras require administrator rights. Listing local printer or USB directories requires confirmation.
- **Statistics** uses the selected printer’s local history. Success rate covers all completed jobs including cancellations and failures. The monthly chart ends with the most recent dated job. Missing duration and weight are excluded. The admin cost summary covers recorded spool usage across the current account.

### Card for custom dashboards

The integration loads its own card. Refresh the browser after the first setup. Select **Add card → AnyPrintHub** and choose the printer in the editor. No extra package or manual resource registration is needed. Existing cards from other integrations remain unchanged.

Each selected printer has a status sensor with readings as attributes. The card displays reported temperatures, ACE 2 Pro humidity, progress and statistics where available. Cloud and MQTT are shown separately. MQTT is ready only after all subscriptions are acknowledged. Offline printers hide readings.

The card shows temperature and supported humidity readings separately for ACE 1 (box ID 0) and ACE 2 (box ID 1). During cloud refresh, each MQTT reading takes priority for two minutes. MQTT reports without an unambiguous box ID leave ACE readings unchanged.

When a box reports its drying status, the card shows **Active** or **Off**. While drying, it displays target temperature, time remaining and, when units are clear, total duration and progress. A dash indicates missing details. For Kobra X, HA counts down a positive remaining time received over MQTT in one-minute steps. This is an estimate until the next report. Other models show the reported time. The display sends no printer commands.

The status sensor exposes `dry_status_is_drying` as a boolean, `dry_status_target_temperature` in °C and both `dry_status_remaining_time` and `dry_status_total_duration` in minutes. The second box uses the prefix `secondary_`. All three numbers are zero when drying is **Off**. Drying attributes are omitted when no status is available or the printer is offline.

The card shows the reported phase above the progress bar, even at 0%. MQTT reports can distinguish bed and nozzle heating, automatic leveling and Z offset calibration. When a heating target is available, the card shows current → target temperature. The `job_phase` attribute identifies the step while `job_state` keeps the broader state for automations. Without a matching report, brief phases between cloud checks may go unseen.

HA checks the printer list again after 60 seconds per account, or 30 seconds during preparation and printing. Idle and paused printers normally need details once a minute. Offline printers skip the detail request. A print start, finish, cancellation or transition between idle and busy schedules a shared follow-up after about 5 seconds. MQTT reports update the card immediately. Connection diagnostics show the regular account interval and the next check. Regular cloud polling sends no printer commands. Optional device status queries run separately.

### Printer view, print preview and history

- Tap the local model illustration for a larger view of the printer, firmware and available material slots. The card includes schematic artwork for supported models.
- During an active print the card shows a zoomable preview when the cloud provides an image for that exact job. The **Print preview** image entity is unavailable without an unambiguous match. A previous job's image is never substituted based on the filename.
- **Print history** shows the printer count reported by Anycubic on the left and locally saved jobs with a known outcome on the right. Counts can differ if the cloud no longer provides individual records. An empty view explains this case. **Older jobs** loads another twelve local entries. Tap a thumbnail to enlarge it. “≈” identifies a slicer estimate.
- **Printer camera** opens a preview for administrators with a recognized model, a video capability or detected camera and a connected cloud session. An explicitly absent camera stays hidden. A video capability alone does not confirm camera presence.
- In **Printer view**, switch printers beside the page title. Racks and ACE units appear below the preview and status, followed by device information and connection diagnostics. Expand **Hardware & lighting** while idle.
- While idle the preview shows the printer. Once a local direct print matches a job, the model grows on a virtual bed. Completed paths use mapped slot colors, falling back to file colors or teal. Future paths are translucent. Supports may be visible.
- **3D · Simulation** follows the reported layer. Nozzle position within that layer is simulated. Height-derived layers and the percentage fallback are marked as estimates. The animation stops on pause or when progress data is missing.
- Drag or use arrow keys to rotate. Zoom with +/− or Shift+wheel. Double-click, ↺ or Home resets the view. Pause inside the model only affects the simulation. Reduced motion disables simulated nozzle movement by default. File manager previews still show the complete object before printing.
- For a print started elsewhere, choose **3D from local file** when the current job is known. Select the actual matching .gcode or .gcode.gz file. A matching name cannot verify identical contents. HA processes the file locally and keeps the preview in memory. A missing preview falls back to the print image or an icon. No files are requested from the printer.
- For Kobra 3 and Kobra X on insecure HTTP, only clicking **Start live view** checks whether the optional local [AnyPrintHub Camera app](addons/anyprinthub_camera/README.md) is ready. Admins can choose **Install camera app** to add the AnyPrintHub GitHub repository to HA, install the app and start it via Supervisor. For a stopped app, choose **Start camera app**. Select **Start live view** again to open the camera. HTTPS keeps the direct browser connection. HTTP video travels unencrypted across your LAN. During setup, a moving bar, elapsed time and check marks show progress. A percentage appears when HA reports download progress. From app 0.2.1 HA pulls the prebuilt ARM64 or AMD64 image. On first startup the app downloads verified video libraries from Agora. Playback buffers about two seconds. Longer pauses show **Buffering video**, a disconnect offers **Reconnect**. Only a click opens another session.
- Only **Start live view** requests a session from Anycubic. The app receives encrypted Agora video and forwards it through HA to your browser. Use HTTPS without the app. Other models retain direct Agora or, on the Kobra 2 Max, Kinesis playback. The card waits up to five seconds for a busy cloud connection. It never automatically repeats an order after sending it. **Start legacy mode** and **Reconnect** each issue a new camera command. Closing the view, switching printers or hiding the tab stops playback. The card requests no microphone or webcam access.
- Optionally select an existing HA camera in the card editor under **Camera for live view**. **HA camera** or **Live view** opens it independently of the printer camera. Changing printers in the editor clears this assignment.

### Device status and diagnostics

The V5 overview supplements temperatures, print counts and device information after checking the printer, model and MQTT route. Existing cloud polling remains available when data is missing. **Device information** shows build volume and available profiles when reported. V2 checks hardware choices against the manufacturer's list. A reported choice alone does not grant write access.

In **Options**, you can enable five additional status queries separately alongside MQTT. All are off by default. These send read-only orders to supported online FDM printers after MQTT subscription confirmation. Temperature and fan queries run roughly every two minutes while idle and every 30 seconds when active. Camera, USB and ACE detection runs about every three minutes. Calibration and extruder checks use the shorter interval when active. Connection issues and server cooldowns may delay queries.

The card shows detected accessories, the last video event, calibration step, extruder status and filament presence when reported. The channel index follows the firmware. Checking the camera never starts a stream. Device faults include the manufacturer's description and Anycubic support links where available. Missing reports remain unknown. Diagnostics include query times and MQTT counters.

### Local print history

Open **Print details** for layer data, dimensions, infill, temperatures and estimated print time. V2 backfills available V5 details in the background when idle. Jobs without a matching identifier remain unchanged. The printer's total count alone cannot provide individual records.

After startup the integration imports available cloud projects for selected printers. It reconciles records after a print and every 15 minutes. Changing the printer selection or losing a cloud record does not erase stored jobs. Once the account has loaded, local history remains available during a cloud outage. After an HA restart, account setup must first succeed.

The file `anyprinthub/history.sqlite3` in the HA configuration directory contains the last reported count and available job details per account and printer. Details include filenames without paths, dates, duration, material, outcome and small local preview images. Active jobs appear in history only after their outcome is confirmed. Internal derived keys identify devices and jobs. Credentials and image URLs are excluded. Users who can read the printer status sensor can view its history.

Data is retained until manually removed, including after uninstalling the integration. Allow space for it and protect the file and backups. Stop HA Core before manually copying or restoring the file. A job cannot be reconstructed without an identifiable report or a cloud project.

### Device information

The icon next to the name shows the printer type. A cube indicates an uncertain identification. In the accessory overview a check mark means detected, a dash means disconnected and a question mark means no conclusive report yet. All icons load locally with the card.

Expand **Device information** to see the model, model number, technology and firmware. Detection uses the manufacturer’s model label and technical number independently of the printer nickname. Home Assistant shows the known model and firmware on the device page. The status sensor and integration diagnostics include the filtered `device_profile`.

**Printer-reported features** lists capabilities advertised by the manufacturer. The presence of a camera, ACE or USB drive is evaluated separately. **Unknown** means no reliable current report was received. Detection sends no printer commands and opens no camera. An advertised feature does not enable a control.

V2 distinguishes the Kobra variants, Photon Mono M5s and M7 Pro. Resin printers get individual sensors for reported exposure and layer parameters. The Kobra X rack is counted separately. Unknown models retain general job monitoring. Optional entities appear on the first relevant reading. Firmware changes trigger reevaluation. Missing accessories keep their existing registry entries.

### Print monitoring and automations

The compact idle view includes key readings and the last confirmed outcome. During a job the card adds the file name, layers, elapsed and remaining time, and estimated finish in the HA time zone. The estimate is hidden while paused. Speed, mode, part and auxiliary fan percentages, and chamber fan level appear when reported. The integration reads project details via HTTPS. Unknown modes retain their numeric codes.

The device page includes individual sensors for jobs, temperatures, statistics, speed and ACE. The enabled **Job name** sensor uses the file name without its directory. Depending on Recorder settings, names may appear in HA history and backups. Integration diagnostics exclude file names. Optional ACE and fan entities appear after the first matching reading. Three plate and nozzle hardware details are disabled by default.

For notifications, trigger on an off-to-on transition of Print finished, Print cancelled or Print failed. A paused print is still in progress. A busy printer alone does not confirm a job. If the last MQTT report is missing, HA checks the previously observed project during up to three regular refreshes after the printer goes idle. Only confirmed success is reported. The outcome stays in memory until a new job, reload or restart.

### Filament spools

On Kobra X, admins can tap an occupied slot with complete profile data to see its linked spool, remaining weight, recorded usage and price per kilogram. **Spool, brand & balance** opens the local inventory. **ACE bay controls** opens the existing ACE actions.

Preview manufacturer, material and color on manually editable spools. The local selection follows the AnycubicSlicerNext Kobra X 0.4 mm profiles. Generic is available for PETG. Choose a custom color, a gradient of two to four colors or transparent filament. Temperature references apply only to matching profiles with a 0.4 mm hardened steel nozzle. They never change the print temperature or G-code.

**Kobra X – Edit material profiles on the printer** is off by default in MQTT options. This permission covers the new profile editor. Saving requires an idle printer, admin and device access, MQTT, fresh slot data and confirmation. Unknown or read-only profiles stay locked. Check the local spool assignment after a change.

The card groups spools by holder and ACE. Each spool shows its slot number, reported color and material. **Fed** marks the bay reported by the individual unit. This alone cannot confirm which filament the printer is using. A dashed circle labeled **Empty** indicates an empty bay. **Unknown** indicates missing or ambiguous data.

| Configuration | Internal rack | ACE 1 | ACE 2 |
|---|---|---|---|
| Kobra X without ACE | 1–4 | – | – |
| Kobra X with ACE | 1–3 and ACE feed | 4–7 | 8–11 if present |
| Other models with ACE | – | 1–4 | 5–8 if present |

Other models without ACE can report a single external holder as slot 1. The fill ring shows an estimate only for occupied, automatically recognized ACE 2 Pro spools reporting a valid percentage. Missing values stay hidden. The display reads regular cloud and MQTT reports without sending printer commands.

The three sensors `material_rack_spools`, `ace_spools` and `secondary_ace_spools` are created per detected source and report `active`. Registered sensors report `unavailable` when their source is missing or the printer is offline. This replaces the previous `inactive` state for missing sources. Check automations that depend on this state. For automations, `spool_info` lists each bay with `local_slot`, `display_slot`, `spool_loaded`, `fed`, `material_type`, `color` (RGB) and `consumables_percent`. The display number is empty when `reserved_by_ace` is true. The raw `loaded_slot` index starts at 0, with -1 indicating no fed bay. Check the HA device page for the actual entity names.

### Spool manager

As an HA administrator open **Spools → Printer**, choose an occupied slot and create the spool. Use net filament weight without the empty reel. Enter starting and remaining weights separately for partial spools. Set a low-stock threshold and optional price in €/kg per spool.

- **Settings → Filament → Slots** opens the same manager. New spools inherit the reported material and color. Choose a manufacturer suggestion or type any brand. Product, custom spool ID, diameter (default 1.75 mm) and empty weight are stored locally. Spool IDs start with a letter (A–Z) or digit and allow up to 32 characters including periods, hyphens and underscores. Leave blank for an automatic ID. Custom IDs must be unique, including archived spools. Editing preserves all bookings.
- **Calculate remaining weight with scales** subtracts empty spool weight from gross weight. Choose **Apply**, check the result, then **Save locally**.
- Slots show whether an RFID was reported. When the slot changes without a unique match, choose **Check assignment** and verify the physical spool before confirming or creating a new one. Booking for that slot pauses until assignment. Local material and color corrections leave the printer profile unchanged. Check bookings manually when materials disagree.
- **Inventory** searches account spools by label, manufacturer, product, color, material or local ID. Edit remaining weight after weighing or record usage manually. Only usage increases the totals. Unassigned spools stay in stock. Archived spools can be restored.
- When moving a spool select it in its new slot. Without a unique tag, identical replacements can go unnoticed. A SKU, color or slot is not a serial number. Supported unique tags are linked using a local digest. Duplicate tags prevent automatic assignment.
- **Usage** shows booked amounts for today, the current month and all time across this account. Costs use the price at booking. Missing prices are flagged. Printer lifetime counters cover a different period.
- A tracked print with clear assignments is booked once on completion using slicer estimates (≈). Multicolor prints require a matching V2 cloud start. External single-color prints need one matching fed spool. Check cancelled jobs, missing data and mid-print swaps and book manually if needed. Historical imports do not deduct from newly created spools.
- File mass uses explicit mass units or complete per-color weights. Unitless totals are not treated as grams. The remaining balance is calculated, not measured.

Back up the local `anyprinthub/history.sqlite3` database with your print history. Local inventory actions send no printer orders.

### Hardware and live print settings

**Hardware** shows controls supported by the printer. The images illustrate the options. Use the material, diameter and plate type to identify a part. Tap an item, choose a value, then review the printer and both values before confirming.

- On the **Kobra X**, reported nozzle and plate profiles can be selected when idle. This changes the printer configuration. Check it matches the parts actually installed.
- **Camera light**, **Printhead light** and **Enclosure light** depend on the printer. In **Options**, you can enable **Query light status on connection** together with MQTT. After three minutes the card shows the last confirmed state with its time. The current HA light state remains unknown until another report arrives. Disconnecting clears the last reading. Opening the card sends no query. On and off are separate actions.
- **Adjust print** appears during a confirmed FDM print. Nozzle and bed targets require valid limits for that job. Speed options use the reported modes. Part, auxiliary and chamber fans appear individually when readings are available. Pausing, preparation and switching jobs lock print adjustments.

The card distinguishes pending and confirmed values. If feedback is missing, check the device first. Additional HA lights and selectors are disabled by default. Once enabled they can send commands without card confirmation. All writes have only been tested with simulated devices.

### Automation actions

Choose **Add action → AnyPrintHub** in HA, select one printer and enter a whole number. The printer must be online and actively printing. Available modes, temperature limits and fans depend on the current job. A Slicer or Android profile and an enabled status sensor are required. HA actions send without a separate confirmation dialog.

| Action under `anyprinthub` | Input | Meaning |
| --- | --- | --- |
| `change_print_speed_mode` | `speed_mode` | Mode number shown on the card |
| `change_print_target_nozzle_temperature` | `temperature` | Nozzle in °C |
| `change_print_target_hotbed_temperature` | `temperature` | Bed in °C |
| `change_print_fan_speed` | `speed` | Part fan in % |
| `change_print_aux_fan_speed` | `speed` | Auxiliary fan in % |
| `change_print_box_fan_speed` | `speed` | Chamber fan level |

Example action step. Replace `DEVICE_ID` using the device picker and choose a value suitable for the material. When adapting V1 automations, change the domain, select the device again and remove the old account and printer IDs.

```yaml
action: anyprinthub.change_print_fan_speed
data:
  device_id: "DEVICE_ID"
  speed: 60
response_variable: fan_result
```

For bed temperature use `anyprinthub.change_print_target_hotbed_temperature` with e.g. `temperature: 55` if supported by the job. The optional response includes the requested value and `status`. A status of `already_reported` means the printer already reported this value and nothing was sent. A status of `accepted` confirms cloud receipt. Wait for printer feedback on the card before making another change. Check the printer if the result is unclear. There is no automatic retry.

### ACE controls

Tap **Dry**, **Refill** or an occupied ACE spool. Check the printer, unit, display slot and local bay before confirming. The Kobra X profile editor supports occupied internal bays 1–3 and bay 4 without an ACE. The reserved ACE inlet and standalone external holder remain display-only.

- **Dry** accepts 40–55 °C and 30–720 minutes in this alpha. Check the manufacturer limits for every spool in the unit. HA administrators can select and save four account-wide presets. Saving a preset never starts drying. **Stop drying** affects the selected unit only.
- **Refill** shows the last reported setting per unit. Check for compatible replacement spools before enabling it.
- **Spool** opens a material selector, color palette and custom RGB picker for editable bays. Changes remain a local preview until confirmed.
- **Feed** requires supervision. Stay clear of moving and hot parts. Watch the printer and explicitly select **Finish feeding** when ready. V2 never sends this step automatically. **Retract** requires one unambiguous loaded path.

Controls require a supported session, HA control permissions and current, unambiguous readings. During a print only drying stop remains available. Cloud acceptance does not prove execution. Check the device before retrying an unconfirmed action. Restarting HA clears the pending feed step. In this case check and complete the operation at the printer.

Four preset buttons, a stop button and a refill switch per unit are disabled by default. Once enabled these HA entities can send commands **without a dialog**. All active ACE operations have only been tested with simulated responses.

### ACE actions in HA

Under **Add action → AnyPrintHub**, select one printer, one ACE unit and **bay 1–4 on that unit**. For example, on a Kobra X, slot 9 can be bay 2 of the second ACE. The card shows both numbers. The internal rack and reserved feed are not ACE targets.

- Nine material actions for PLA, PLA SE, PETG, ABS, ASA, PC, PA, PACF and HIPS use the HA color picker. They change the printer settings. Check the local assignment afterwards via **Spool, brand & balance**. Confirming a spool change preserves both balances.
- **Feed filament** starts with **Finish feeding** off. Check the feed at the printer. For the second step, select the same unit and bay with the finish switch on. **Retract filament** requires the actual loaded bay. HA actions have no extra dialog. Only operate motors under supervision.
- The card shows feedback by bay. Finishing has no distinct device confirmation. An optional response of `accepted` confirms cloud receipt only. Commands are never retried automatically.
- When migrating from V1 select the device again. Use 0 or 1 for `box_id`. Retraction also requires `slot_number`. Supply three RGB values in `color`. See the [migration matrix](docs/MIGRATION.md) for all eleven action names.

### Material alerts

The **Filament low** problem sensor turns on when an assigned spool reaches or falls below its threshold. With no known balances its state is unknown. To receive notifications, trigger on a change to **On**. Each print review with a known shortage fires `anyprinthub_material_shortage` with `entity_id` and `slots`. Each entry contains `slot` and `missing_g`. Choose recipients in your own automation.

For a shortage the card suggests a spool of the same material with enough stock for the whole slot requirement, preferring matching colors. Choose another loaded slot to review the mapping again. Fit and assign a spare from stock first. Suggestions never change spools or start prints automatically.

### Files and print preparation

When the file specifies colors, the card suggests spools based on material, color distance and known stock. Review, clear or change any selection. Different colors receive separate suggestions. Known variants in the same family, such as PLA High Speed for PLA, require an additional profile check and explicit approval. PETG for PLA and unrelated materials are blocked. Automation actions do not accept material substitutions.

Print checks compare nozzle diameter and build plate with unambiguous file metadata. Conflicts prevent starting. Check missing information manually. The final review includes material demand and stock. Selecting spools does not change sliced print parameters.

Open **Files** on the target printer's card as an HA administrator. Cloud storage and files belong to the entire account. Search and sorting apply to loaded files. Load more pages as needed. HA fetches previews without sharing the cloud session with the browser. Listings remain available in memory for up to ten minutes per connection and device.

- **Printer** and **USB** require MQTT and reported file management support. **Request folder** sends a real command for each directory. History previews only match the printer and filename.
- Open a file to see available duration, material and dimensions. Pick a loaded spool with matching material per color. If no color list is available, add spools in slicer order. Check single-spool material on the printer.
- Review available print options. Firmware may ignore options. For local and USB files, verify model compatibility and unchanged drive contents yourself.
- **Review print** checks your choices. After the safety confirmation, **Start print now** sends a real order. Confirmation expires after 60 seconds and can be used once. HA rechecks the device, idle state, spools and cloud file metadata. An accepted order does not prove that printing has started.

Starting is limited to known FDM models and print-ready G-code formats. Device commands have only been tested in simulations. Use under supervision only.

### Upload G-code or print directly

Open **Files → Cloud** and select or drop a print-ready `.gcode` or `.gcode.gz` file (up to 100 MiB, 256 MiB decompressed). The card first transfers it only to HA. One file can be staged per account. HA reads slicer comments and embedded thumbnails locally. Missing details stay unknown. Check the commands and printer profile yourself before starting.

- **Save to cloud** requires confirmation and saves the original file permanently with Anycubic without starting a print. Review the file for personal information before sending it.
- **Direct print** uses temporary Anycubic storage. Only **Start print now** uploads the file and requests automatic deletion with the print order. Actual removal by the provider remains unverified.
- Progress distinguishes the HA transfer from the cloud upload. **Cancel** is available during transfer. Completed actions cannot be undone. If cancelled or unconfirmed, check cloud storage and printer status before trying again.
- **Material needed** shows a swatch, approximate color name, material and projected remainder for each slot. Multiple colors using one spool are combined. Known shortages block the start. Verify unknown balances manually. Filament costs use €/kg when every selected spool has weight and pricing.
- **Delete file** acts on one file. Confirm its name and location. For printer storage and USB this authorizes a fresh listing and one delete order if the file still matches. Without the matching MQTT acknowledgment the result stays unconfirmed. Cloud deletion affects the whole account.

### File actions in Home Assistant

Under **Add action → AnyPrintHub**, select one printer. File actions are for HA administrators and trusted automations without a user context. **Saved confirmations apply on every run.** Supervise starts and check the profile, material and clear bed first. Deletions are permanent.

| Purpose | Action under `anyprinthub` |
| --- | --- |
| List a folder | `request_file_list_local`, `request_file_list_udisk` |
| Print from printer or USB | `print_file_local`, `print_file_udisk` |
| Upload and print | `print_and_upload_save_in_cloud`, `print_and_upload_no_cloud_save` |
| Delete | `delete_file_local`, `delete_file_udisk`, `delete_file_cloud` |

- **Folder** starts at the storage root, e.g. `/` or `/Models`. Every listing sends a printer command and requires MQTT. A response variable receives `source`, `path`, `count` and `items` with name, folder flag, size and date. File names may appear in HA traces.
- **Printing and deletion** require `confirmed: true`. Enter the exact file name with extension separately from the folder. Local and USB actions check the listing again and abort without a matching message ID. Matching metadata cannot guarantee identical content. Cloud deletion matches the name and file ID in the card’s detail view and affects the entire account.
- **Upload** uses HA’s file picker for one `.gcode` or `.gcode.gz` file up to 100 MiB. Each run requires a fresh upload. The first variant retains the file. The temporary variant requests deletion from Anycubic with the print order. An interrupted operation may leave a file in the account.
- **Slot order** follows slicer colors. Enter e.g. `4, 1` or use `slot_number: [4, 1]` in YAML. Leave empty for a single holder. Only enable supported options. Known shortages block printing. Check material manually for local and USB files when weights are missing.
- Optional responses report `accepted` for a print request or `deleted` after deletion confirmation. Verify actual printing at the device. Uncertain results are never retried automatically.

### Alpha print controls

Three HA buttons per printer provide pause, resume and cancel. They are **disabled by default**. Once enabled, pressing one can change or cancel a real print. Use only in a supervised test environment. V2 checks printer identity, project and state again before sending an order. Failed orders are never retried automatically. Check the actual state on the printer. Tests use simulated cloud responses. Native camera hardware validation remains pending.

### Connection diagnostics

Expand **Connection diagnostics** at the bottom of the card. Times use the browser's local time zone. The last successful printer list applies to the account, while the last usable MQTT report belongs to the selected printer. A dash means no report has arrived yet. If printer details fail, list readings remain available. The last error remains visible after recovery until the next error or reload. The two connection indicators show the current state.

**Received / processed** counts messages matched to this printer after subscription confirmation and the subset that supplied usable values. Acknowledgements and invalid messages also count as received. The card shows the time and type of the last message and the last processed report. HA diagnostics also include counts by type. Counters reset when the entry loads or the printer mapping changes. Diagnostics store no topics or raw payloads. Unknown types appear as `other`.

The card shows `status/workReport` as **Idle** or **Busy** while the printer is online and no specific job status is displayed. This device state alone does not confirm a print job. Diagnostics send no printer commands.

HA retains the session during throttling and respects both `Retry-After` and JSON rate-limit responses. The affected entry's cooldown survives a reload but resets on HA restart. The card shows the earliest next cloud check. The cooldown also applies to follow-up checks. Cloud fallback after MQTT disconnection respects the same cooldown. Broker refusal or certificate failure stops automatic MQTT retries.

Download diagnostics from the AnyPrintHub entry menu in **Settings → Devices & services**. The AnyPrintHub section contains fixed status and error categories, UTC times, available HTTP and MQTT codes and report times in printer selection order. HA adds system information and uses the entry identifier in the filename. Review both before sharing.

## Tests

The [camera add-on checks](addons/anyprinthub_camera/README.md) run separately using synthetic video. The app stays outside the integration ZIP.

Use Python 3.14 on Linux in a virtual environment.

```sh
python scripts/package.py
python -m unittest discover -s tests -p test_package.py
python -m pip install -r requirements-test.txt playwright
python -m playwright install chromium
python -m unittest discover -s tests -p test_core.py
python -m unittest discover -s tests -p test_transport.py
python -m unittest discover -s tests -p test_password_login.py
python -m unittest discover -s tests -p test_ca_store.py
python -m pytest -q tests/test_ha.py
python tests/card_browser.py
```

The TLS test creates temporary test certificates for loopback only. No account or physical printer is needed.

The package check builds a ZIP in memory and checks the file list and common key and certificate patterns. Use `python scripts/package.py --output anyprinthub.zip` to save a verified archive for manual installation in the HA configuration directory. The script refuses to overwrite an existing archive. Before distribution, also check the actual contents against locally used application credentials.

[GNU GPL v3](LICENSE)


## Migration, diagnostics and cameras

- Opening the overview or printer view does not check the camera app. Only **Start live view** checks the local app over HTTP. Setup and HTTPS guidance appear if needed. **Check again** never starts a stream. HTTPS skips app discovery.
- **Settings → Advanced → Migration** suggests prefixes from the HA registry, including disabled V1 entities. Type to filter or enter your own prefix. Choose the correct printer, preview the mapping, then search or filter by availability. Back up first. Each rename requires separate confirmation and only changes a V2 entity with a free target ID. Preview again and choose **Restore** to revert a recorded rename if the original ID is free. The local history database holds the rollback records. Check references in automations, YAML and dashboards.
- **Connection diagnostics** shows renewal availability, last renewal, light query status and directory checks. Slicer session recovery requires a previously saved access token. Rejected orders are never automatically repeated. Sign in again if access expires.
- **Print assistant → Firmware** separates printer and ACE versions, progress and readiness hints. Use **Review update** for eligible devices.
- The **resin** actions `change_print_on_time`, `change_print_off_time`, `change_print_bottom_time` and `change_print_bottom_layers` require an admin, an active M5s or M7 Pro print, a matching reported value and explicit confirmation. Enter seconds or whole bottom layers. Input limits are local checks. Verify the resin profile in Photon Workshop first. Physical validation is pending.

### Views, history and moving from V1

- **Settings → Layout** offers metric selection, accent colors, rounding and value scaling. Under **Use on other devices**, save the printer view to your HA user profile. Load it manually on the other device. Aliases and linked HA entities stay local.
- **Migration → Review mapping → Automation YAML** provides sample conditions and actions using current V2 IDs. Review placeholders and references after renames. No automation is modified.
- Additional V1 sensors report `busy`, `available`, `unknown` and `loaded` or `not loaded` for the last root listing. Enable **file names** to expose `file_info` with up to 100 entries, size in MB and cloud file ID or path and folder flag to sensor readers. Check `truncated`. V2 counters stay unchanged.
- **Diagnostics → Long-term health** shows observations over 24 hours, 7 or 30 days starting at installation. Figures cover account connections while HA is running and exclude scheduled MQTT standby. CPU measures HA Core process usage as a percentage of one core. Memory shows peak sampled resident size. Hourly aggregates are stored in the local history database every five minutes and at normal shutdown.
- **Files** reads sliced profiles for Photon Mono M5s (.pm5s) and Photon Mono M7 Pro (.pwsz) in the browser. Check layer height, times and bottom layers in Photon Workshop. This does not validate all layer images or approve the print. Start printing in Photon Workshop or on the printer.
