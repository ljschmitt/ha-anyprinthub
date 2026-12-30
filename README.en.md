# AnyPrintHub

**Your Any cubic printers in Home Assistant**

[Deutsch](README.md) · [Setup](#setup) · [Dashboard](#dashboard) · [Tests](#tests)

Independent community project for Anycubic printers. This V2 development build (`2.0.0-alpha.1`) has its own cloud client and bundled dashboard card. It replaces the observer. No accounts, entities, devices or cards are imported from the previous integration.

**For isolated development instances.** No regular release yet. General application access for this integration is still unresolved. Setup stops before networking when authorized application credentials are missing. Automated tests use synthetic responses.

## Setup

1. Copy `custom_components/anyprinthub` to the corresponding directory in a separate Home Assistant test instance running Core 2026.10 or later. Use a separate test account. Concurrent sessions on the same account can displace one another. Keep production unchanged.
2. Supply only application credentials authorized for this software in `<config>/.storage/anyprinthub/application.json`. This private JSON file requires string fields `app_id` and `app_secret` for cloud signatures. A compatible OAuth `client_id` is also required for password sign-in. These are application credentials, separate from a personal printer account. Restrict file access to HA and protect backups. Never share credentials in source control or issues.
3. Restart the test instance. Open HA over HTTPS and select **Settings → Devices & services → Add integration → AnyPrintHub**. If the early V2 observer was installed, remove only that AnyPrintHub entry from your test instance first.
4. Use a valid access token or, where available, email and password. Browser verification, CAPTCHA and MFA require the official login. The password is not persisted. HA stores the cloud session token, account identifier, selected printer identifiers and MQTT preference locally.
5. Select printers. Leave consent unchecked for cloud polling only. You can change this in integration options.

The cloud account is checked before creating or updating an entry. Reauthentication preserves the account and printer selection. Expired sessions may require a new login. Automatic OAuth refresh is not implemented.

### MQTT and certificates

After explicit consent, HA checks its local cache and retrieves the public CA from Anycubic’s international broker on port 8883 if needed. The operator sees your public IP address. The first TLS connection inspects the offered chain only. The CA must match a predetermined SHA-256 fingerprint. A second connection verifies the chain and hostname before HA saves the CA atomically. Credentials are only sent on the separate MQTT connection.

Startup only checks the local cache. Revisit options if it is missing or damaged. MQTT remains off when verification fails. No client certificate or private key is shipped. V2 keeps the default TLS security level, so older server certificates may be rejected.

## Dashboard

The integration loads its own card. Refresh the browser after the first setup. Select **Add card → AnyPrintHub** and choose the printer in the editor. No extra package or manual resource registration is needed. Existing cards from other integrations remain unchanged.

Each selected printer has a status sensor with readings as attributes. The card displays reported temperatures, ACE 2 Pro humidity, progress and statistics where available. Cloud and MQTT are shown separately. MQTT is ready only after all subscriptions are acknowledged. Offline printers hide readings.

This build sends no printer commands. Print start, ACE controls, plate and nozzle changes, cameras and a separate panel are not included. Displaying data does not establish full support for every model or region.

## Tests

Use Python 3.14 on Linux in a virtual environment.

```sh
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

[GNU GPL v3](LICENSE)
