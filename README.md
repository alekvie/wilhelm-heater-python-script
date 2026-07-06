# Wilhelm Heater Python CLI

Unofficial Python command-line tool for controlling the **Wilhelm** terrace heater from **Plantasjen / Plantagen** over Bluetooth Low Energy.

The Wilhelm heater normally uses the **SunKare** mobile app. This tool talks directly to the same BLE protocol. Other heaters using the same SunKare/Teranovo protocol may work, but this has only been tested with Wilhelm.

## Tested device

```text
Product: Wilhelm terrace infrared heater
Store: Plantasjen / Plantagen
Article number: 541591
Power: 0-2000 W
Default BLE name: Wilhelm Heater
Tested with: two physical heaters
```

## Install

Python 3.10+ is recommended.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

On Windows PowerShell:

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

## Quick start

Scan for heaters:

```bash
python wilhelm_heater.py scan
```

Run interactive setup:

```bash
python wilhelm_heater.py install
```

Check status:

```bash
python wilhelm_heater.py status
```

Turn on at 50 %:

```bash
python wilhelm_heater.py on 50
```

Turn off:

```bash
python wilhelm_heater.py off
```

## Common commands

```bash
python wilhelm_heater.py scan
python wilhelm_heater.py install
python wilhelm_heater.py select
python wilhelm_heater.py status
python wilhelm_heater.py on 25
python wilhelm_heater.py off
python wilhelm_heater.py get-name
python wilhelm_heater.py set-name "Wilhelm Terrasse 1"
python wilhelm_heater.py indicator-led status
python wilhelm_heater.py indicator-led enable
python wilhelm_heater.py indicator-led disable
python wilhelm_heater.py standby-ble status
python wilhelm_heater.py standby-ble enable
python wilhelm_heater.py password change
python wilhelm_heater.py dump
```

## Config

The tool stores profiles in the same folder as the script:

```text
wilhelm_heater_config.json
```

This file can contain the heater password in plain text. Do not commit it to GitHub.

Example:

```json
{
  "active": "terrace1",
  "profiles": {
    "terrace1": {
      "name": "Wilhelm Terrasse 1",
      "address": "AA:BB:CC:DD:EE:FF",
      "password": "your-heater-password"
    }
  }
}
```

## Notes

Recommended heater setting:

```text
Bluetooth available when heating is off: enabled
```

That allows the heater to be turned on again over BLE after it has been turned off.

Normal off is done by setting heat to 0 %. The heater remains reachable over BLE when the setting above is enabled.

## Safety

This controls a 2000 W heater. Use only when the heater is installed safely. Do not expose control scripts or saved passwords to other users.

## Disclaimer

This project is unofficial and not affiliated with Plantasjen, Plantagen, SunKare, Changzhou Liangdi or Teranovo.
