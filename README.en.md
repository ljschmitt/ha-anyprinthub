# AnyPrintHub

**Your Any cubic printers in Home Assistant**

[Deutsch](README.md) · [Development plan](#next-steps) · [Tests](#tests)

Independent community project for Anycubic printers. This is the source tree for V2, targeting `2.0.0-alpha.1`. There is no installable release yet. Keep using [Anycubic Cloud](https://github.com/ljschmitt/hass-anycubic_cloud_v3) for production.

## Current functionality

The optional observer reads existing printer states in the same Home Assistant instance. It adds a separate status sensor per selected printer. The sensor reports online, offline or unavailable when its source is missing. While online it exposes available readings as attributes.

- Job phase, progress, nozzle and bed temperatures
- Primary and secondary ACE temperatures and reported primary ACE humidity
- Print count, total print time and material usage with source units
- Build plate type, nozzle material and diameter

The observer uses the device registry. It reads no credentials or print files, opens no second session, sends no commands and leaves existing entities alone. Data freshness depends on the source. Online status does not establish MQTT connectivity.

## Try it in isolation

Use a separate development instance with a printer configured in the previous integration and its online sensor enabled. The observer currently needs that source. Automated tests work without a configured printer.

1. Copy only `custom_components/anyprinthub` to the corresponding directory in your test instance. Keep the existing integration folder intact.
2. Restart the test instance. Select **Settings → Devices & services → Add integration → AnyPrintHub**.
3. Choose a printer. Inspect the new sensor in **Developer tools → States**. Repeat for additional printers.
4. To remove an observer, delete only its AnyPrintHub entry.

## Next steps

1. Independent cloud and MQTT access through an authorized sign-in method. The connection lifecycle already handles attempts and subscription acknowledgements in isolation. No broker is connected yet.
2. Detect printer capabilities from confirmed reports. Test write access separately per model and accessory.
3. Add a panel and bundled card. Test a reversible migration of devices, entities and dashboard settings.

The alpha has no automatic migration, direct vendor login or printer controls. Previous application credentials and private keys are excluded.

## Tests

Run the offline core suite with Python 3.14.

```sh
python -m unittest discover -s tests -p test_core.py -v
```

The TLS suite opens local connections with synthetic SHA-1 certificates and also needs `openssl`. Anycubic signs its MQTT certificates with SHA-1, so only the TLS context intended for them lowers the OpenSSL level to `SECLEVEL=0`. The CA, validity and hostname are still verified, with TLS 1.2 as the minimum. The context is not connected to a broker yet. No certificates or keys are included.

```sh
python -m unittest discover -s tests -p test_tls.py -v
```

The HA suite uses synthetic printers on a separate Linux test environment with Python 3.14.

```sh
python -m pip install -r requirements-test.txt
python -m pytest -q tests/test_ha.py
```

Keep tokens, passwords, raw logs, device identifiers and private URLs out of issues.

[GNU GPL v3](LICENSE)
