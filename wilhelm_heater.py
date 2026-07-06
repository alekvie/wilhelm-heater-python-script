#!/usr/bin/env python3
"""
Unofficial BLE CLI for the Plantasjen/Plantagen Wilhelm heater.

The Wilhelm heater normally uses the SunKare mobile app. This tool controls
the heater directly over Bluetooth Low Energy. Other heaters using the same
SunKare/Teranovo BLE protocol may also work, but are not confirmed.
"""

"""
Wilhelm Heater BLE heater control utility.

Tested device:
  Model: W310-006-T
  Firmware: CHANGZHOU-SOUND-DRAGON-FW-3.1
  Hardware: TERANOVO-W31x-HW-3.0
  Default advertised name: WilhelmHeater1

First run with an existing/configured heater:
  python wilhelm_heater.py select

First run with a new/reset heater:
  python wilhelm_heater.py install

Daily use after select/install:
  python wilhelm_heater.py status
  python wilhelm_heater.py on 25
  python wilhelm_heater.py off

Change password:
  python wilhelm_heater.py password change OLD_PASSWORD NEW_PASSWORD
  This also updates the saved password in wilhelm_heater_config.json for the active profile.

Configuration:
  The selected heater, BLE address/id, name and password are stored in plaintext
  next to this script:
    ./wilhelm_heater_config.json

  This avoids having to pass --name, --address or --password each time.

  Override config location:
    python wilhelm_heater.py --config /path/to/config.json status
  or:
    export SUNKARE_CONFIG=/path/to/config.json

Security:
  The password is stored in plaintext by design. Do not commit your real config
  file to GitHub. Commit a config.example.json instead.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Sequence

from bleak import BleakClient, BleakScanner


DEFAULT_DEVICE_NAME = "WilhelmHeater1"

BASIC_UUID = "00008e01-a37d-e411-bedb-50ed7800a5a5"
CHANNEL_VALUE_UUID = "00008e02-a37d-e411-bedb-50ed7800a5a5"
CHANNEL_DEF_UUID = "00008e03-a37d-e411-bedb-50ed7800a5a5"
TIMER_UUID = "00008e09-a37d-e411-bedb-50ed7800a5a5"
NOTIFY_UUID = "00008e0a-a37d-e411-bedb-50ed7800a5a5"
SENSOR_UUID = "00008e0b-a37d-e411-bedb-50ed7800a5a5"

CONFIG_UUID = "00008d11-a37d-e411-bedb-50ed7800a5a5"

ACCESS_STATUS_UUID = "00009f01-a37d-e411-bedb-50ed7800a5a5"
ADMIN_PASSWORD_UUID = "00009f04-a37d-e411-bedb-50ed7800a5a5"
SUPER_PASSWORD_UUID = "00009f05-a37d-e411-bedb-50ed7800a5a5"
DEVICE_NAME_UUID = "00009f06-a37d-e411-bedb-50ed7800a5a5"

DEVICE_INFO_UUIDS = {
    "system_id": "00002a23-0000-1000-8000-00805f9b34fb",
    "model": "00002a24-0000-1000-8000-00805f9b34fb",
    "serial": "00002a25-0000-1000-8000-00805f9b34fb",
    "firmware": "00002a26-0000-1000-8000-00805f9b34fb",
    "hardware": "00002a27-0000-1000-8000-00805f9b34fb",
    "software": "00002a28-0000-1000-8000-00805f9b34fb",
    "manufacturer": "00002a29-0000-1000-8000-00805f9b34fb",
    "pnp_id": "00002a50-0000-1000-8000-00805f9b34fb",
}


def hx(data: bytes | bytearray | None) -> str:
    return "None" if data is None else bytes(data).hex("-")


def safe_text(data: bytes | bytearray | None) -> str:
    if not data:
        return ""
    return bytes(data).decode("utf-8", errors="replace").rstrip("\x00")


def bool_text(value: bool) -> str:
    return "true" if value else "false"


def yes_no(question: str, default: bool = False) -> bool:
    suffix = "[Y/n]" if default else "[y/N]"
    answer = input(f"{question} {suffix}: ").strip().lower()
    if not answer:
        return default
    return answer in ("y", "yes", "ja", "j")


def prompt_required(question: str) -> str:
    while True:
        value = input(question).strip()
        if value:
            return value


def has_admin_access(status: bytes) -> bool:
    return bool(status and (status[0] & 0x20))


def has_super_access(status: bytes) -> bool:
    return bool(status and (status[0] & 0x40))


def access_status_name(status: bytes) -> str:
    if not status:
        return "unknown"
    value = status[0]
    if value == 0x00:
        return "locked / no access"
    if value == 0x10:
        return "wrong password"

    parts = []
    if value & 0x20:
        parts.append("admin/full access")
    if value & 0x40:
        parts.append("super access")
    if value & 0x08:
        parts.append("reduced security level")
    if value & 0x80:
        parts.append("engineer mode")
    return " + ".join(parts) if parts else "unknown"


def resolve_config_path(path_arg: Optional[str] = None) -> Path:
    if path_arg:
        return Path(path_arg).expanduser()
    env = os.environ.get("SUNKARE_CONFIG")
    if env:
        return Path(env).expanduser()

    # Default: keep config next to this script.
    # This is convenient for a small single-folder CLI project.
    return Path(__file__).resolve().parent / "wilhelm_heater_config.json"


def load_config(path: Path) -> dict:
    if not path.exists():
        return {"default": None, "heaters": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {"default": None, "heaters": {}}
    if not isinstance(data, dict):
        return {"default": None, "heaters": {}}
    data.setdefault("default", None)
    data.setdefault("heaters", {})
    return data


def save_config(path: Path, config: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(config, indent=2, sort_keys=True), encoding="utf-8")


def get_profile(config: dict, profile: Optional[str]) -> tuple[Optional[str], dict]:
    selected = profile or config.get("default")
    if selected and selected in config.get("heaters", {}):
        return selected, dict(config["heaters"][selected])
    return selected, {}


def save_profile(
    path: Path,
    *,
    profile: str,
    name: str,
    address: Optional[str],
    password: Optional[str],
    set_default: bool = True,
):
    config = load_config(path)
    config.setdefault("heaters", {})
    config["heaters"][profile] = {
        "name": name,
        "address": address,
        "password": password,
    }
    if set_default:
        config["default"] = profile
    save_config(path, config)


@dataclass
class HeaterState:
    raw: bytes
    percent: int
    is_on: bool


@dataclass
class StandbyBleStatus:
    config: bytes
    disabled_when_heating_off: bool
    available_when_heating_off: bool


@dataclass
class TiltStatus:
    config: bytes
    sensor: bytes
    supported: bool
    sensitivity_percent: Optional[int]
    reset_bit_set: bool
    triggered: bool


class DeviceNotFound(RuntimeError):
    pass


class SunkareHeater:
    def __init__(
        self,
        *,
        name: str = DEFAULT_DEVICE_NAME,
        address: Optional[str] = None,
        password: Optional[str] = None,
        timeout: float = 6.0,
        verbose: bool = False,
    ):
        self.name = name
        self.address = address
        self.password = password
        self.timeout = timeout
        self.verbose = verbose
        self.client: Optional[BleakClient] = None

    async def __aenter__(self) -> "SunkareHeater":
        await self.connect()
        return self

    async def __aexit__(self, exc_type, exc, tb):
        await self.disconnect()

    def log(self, message: str):
        if self.verbose:
            print(message)

    async def scan(self):
        return await BleakScanner.discover(timeout=self.timeout)

    async def find_device(self):
        if self.address:
            self.log(f"Looking for address/id {self.address}...")
            try:
                device = await BleakScanner.find_device_by_address(self.address, timeout=self.timeout)
            except AttributeError:
                device = None

            if device is not None:
                return device

            # Fallback for older Bleak versions.
            devices = await self.scan()
            for device in devices:
                if device.address == self.address:
                    return device

            raise DeviceNotFound(f"Could not find address/id {self.address}")

        self.log(f"Looking for name {self.name}...")
        device = await BleakScanner.find_device_by_name(self.name, timeout=self.timeout)
        if device is None:
            raise DeviceNotFound(f"Could not find {self.name}")
        return device

    async def connect(self):
        device = await self.find_device()
        self.log(f"Found: {device.name} {device.address}")
        self.client = BleakClient(device, timeout=self.timeout)
        await self.client.connect()
        self.log("Connected")

    async def disconnect(self):
        if self.client is not None and self.client.is_connected:
            try:
                await self.client.disconnect()
            finally:
                self.client = None

    def require_client(self) -> BleakClient:
        if self.client is None or not self.client.is_connected:
            raise RuntimeError("Not connected")
        return self.client

    async def read(self, uuid: str) -> bytes:
        return bytes(await self.require_client().read_gatt_char(uuid))

    async def write(self, uuid: str, payload: bytes, *, response: bool = True):
        await self.require_client().write_gatt_char(uuid, payload, response=response)

    async def enable_notifications(self):
        try:
            await self.require_client().start_notify(NOTIFY_UUID, self._on_notify)
        except Exception as exc:
            self.log(f"Could not enable notifications: {type(exc).__name__}: {exc}")

    async def disable_notifications(self):
        try:
            await self.require_client().stop_notify(NOTIFY_UUID)
        except Exception:
            pass

    def _on_notify(self, sender, data: bytes):
        print(f"notify {sender}: {hx(data)}")

    async def access_status(self) -> bytes:
        return await self.read(ACCESS_STATUS_UUID)

    async def print_access_status(self) -> bytes:
        status = await self.access_status()
        print(f"9f01 access status: {hx(status)} ({access_status_name(status)})")
        return status

    async def unlock_admin(self):
        status = await self.access_status()

        if has_admin_access(status):
            self.log("Already has admin access")
            return

        if not self.password:
            raise RuntimeError("Password required. Use --password, SUNKARE_PASSWORD, or run install.")

        payload = bytes([0x00]) + self.password.encode("utf-8")
        self.log(f"Admin unlock write to 9f04: {hx(payload)}")
        await self.write(ADMIN_PASSWORD_UUID, payload)
        await asyncio.sleep(0.2)

        status = await self.access_status()
        if not has_admin_access(status):
            raise RuntimeError(f"Admin unlock failed. 9f01={hx(status)} ({access_status_name(status)})")

    async def verify_admin(self, password: str):
        payload = bytes([0x00]) + password.encode("utf-8")
        await self.write(ADMIN_PASSWORD_UUID, payload)
        await asyncio.sleep(0.2)
        status = await self.access_status()
        if not has_admin_access(status):
            raise RuntimeError(f"Admin verify failed. 9f01={hx(status)} ({access_status_name(status)})")
        return status

    async def verify_super(self, password: str):
        payload = bytes([0x00]) + password.encode("utf-8")
        await self.write(SUPER_PASSWORD_UUID, payload)
        await asyncio.sleep(0.2)
        status = await self.access_status()
        if not has_super_access(status):
            raise RuntimeError(f"Super verify failed. 9f01={hx(status)} ({access_status_name(status)})")
        return status

    async def create_first_password(self, new_password: str):
        payload = bytes([0x02]) + new_password.encode("utf-8")

        await self.write(SUPER_PASSWORD_UUID, payload)
        await asyncio.sleep(0.3)
        status = await self.access_status()
        if not has_super_access(status):
            raise RuntimeError(f"Expected super access after setting 9f05, got {hx(status)} ({access_status_name(status)})")

        await self.write(ADMIN_PASSWORD_UUID, payload)
        await asyncio.sleep(0.3)
        status = await self.access_status()
        if not has_admin_access(status):
            raise RuntimeError(f"Expected admin access after setting 9f04, got {hx(status)} ({access_status_name(status)})")

    async def change_password(self, old_password: str, new_password: str):
        await self.verify_super(old_password)

        payload = bytes([0x02]) + new_password.encode("utf-8")

        await self.write(SUPER_PASSWORD_UUID, payload)
        await asyncio.sleep(0.3)
        status = await self.access_status()
        if not has_super_access(status):
            raise RuntimeError(f"Expected super access after setting 9f05, got {hx(status)} ({access_status_name(status)})")

        await self.write(ADMIN_PASSWORD_UUID, payload)
        await asyncio.sleep(0.3)
        status = await self.access_status()
        if not has_admin_access(status):
            raise RuntimeError(f"Expected admin access after setting 9f04, got {hx(status)} ({access_status_name(status)})")

    async def read_state(self) -> HeaterState:
        await self.unlock_admin()
        data = await self.read(CHANNEL_VALUE_UUID)

        if len(data) >= 4 and data[0] == 0x00:
            percent = data[3]
            return HeaterState(raw=data, percent=percent, is_on=percent > 0)

        raise RuntimeError(f"Unexpected 8e02 state format: {hx(data)}")

    async def set_percent(self, percent: int):
        await self.unlock_admin()
        percent = max(0, min(100, int(percent)))

        if percent == 0:
            payload = bytes.fromhex("00 01 00 00")
        else:
            payload = bytes([0x00, 0x01, 0x01, percent])

        self.log(f"Heater write to 8e02: {hx(payload)}")
        await self.write(CHANNEL_VALUE_UUID, payload)
        await asyncio.sleep(0.2)

    async def off(self):
        await self.set_percent(0)

    async def get_name(self) -> str:
        await self.unlock_admin()
        return safe_text(await self.read(DEVICE_NAME_UUID))

    async def set_name(self, new_name: str):
        await self.unlock_admin()
        encoded = new_name.encode("utf-8")
        if len(encoded) > 16:
            raise RuntimeError("Use max 16 UTF-8 bytes for device name.")
        await self.write(DEVICE_NAME_UUID, encoded)
        await asyncio.sleep(0.2)

    async def read_config(self) -> bytes:
        await self.unlock_admin()
        return await self.read(CONFIG_UUID)

    async def write_config(self, config: bytes):
        await self.unlock_admin()
        await self.write(CONFIG_UUID, config)
        await asyncio.sleep(0.2)

    @staticmethod
    def decode_standby_ble(config: bytes) -> StandbyBleStatus:
        if len(config) < 4:
            raise RuntimeError(f"8d11 config too short: {hx(config)}")

        # Observed with official app:
        # Selecting "Bluetooth is disabled with heating off" sets byte[3] bit0 to 1.
        disabled_when_heating_off = bool(config[3] & 0x01)
        return StandbyBleStatus(
            config=config,
            disabled_when_heating_off=disabled_when_heating_off,
            available_when_heating_off=not disabled_when_heating_off,
        )

    async def standby_ble_status(self) -> StandbyBleStatus:
        return self.decode_standby_ble(await self.read_config())

    async def set_standby_ble_available(self, available: bool):
        config = bytearray(await self.read_config())
        if len(config) < 4:
            raise RuntimeError(f"8d11 config too short: {hx(config)}")

        if available:
            config[3] &= 0xFE
        else:
            config[3] |= 0x01

        await self.write_config(bytes(config))

    async def indicator_led_enabled(self) -> bool:
        config = await self.read_config()
        if len(config) < 1:
            raise RuntimeError(f"8d11 config too short: {hx(config)}")
        return bool(config[0] & 0x80)

    async def set_indicator_led_enabled(self, enabled: bool):
        config = bytearray(await self.read_config())
        if enabled:
            config[0] |= 0x80
        else:
            config[0] &= 0x7F
        await self.write_config(bytes(config))

    @staticmethod
    def tilt_supported_from_config(config: bytes) -> bool:
        return len(config) >= 1 and bool(config[0] & 0x02)

    @staticmethod
    def tilt_reset_bit_from_config(config: bytes) -> bool:
        return len(config) >= 1 and bool(config[0] & 0x10)

    @staticmethod
    def decode_tilt_sensitivity(config: bytes) -> Optional[int]:
        if len(config) < 2:
            return None
        raw = config[1]
        if raw == 0:
            return 0
        raw = max(60, min(159, raw))
        return 160 - raw

    @staticmethod
    def encode_tilt_sensitivity(percent: int) -> int:
        percent = max(0, min(100, int(percent)))
        if percent == 0:
            return 0
        return 160 - percent

    @staticmethod
    def tilt_triggered_from_sensor(sensor: bytes) -> bool:
        return len(sensor) >= 3 and sensor[2] > 0

    async def tilt_status(self) -> TiltStatus:
        await self.unlock_admin()
        config = await self.read(CONFIG_UUID)
        sensor = await self.read(SENSOR_UUID)
        return TiltStatus(
            config=config,
            sensor=sensor,
            supported=self.tilt_supported_from_config(config),
            sensitivity_percent=self.decode_tilt_sensitivity(config),
            reset_bit_set=self.tilt_reset_bit_from_config(config),
            triggered=self.tilt_triggered_from_sensor(sensor),
        )

    async def set_tilt_sensitivity(self, percent: int):
        config = bytearray(await self.read_config())
        if len(config) < 2:
            raise RuntimeError(f"8d11 config too short: {hx(config)}")
        config[1] = self.encode_tilt_sensitivity(percent)
        await self.write_config(bytes(config))

    async def reset_tilt(self):
        config = bytearray(await self.read_config())
        if len(config) < 1:
            raise RuntimeError(f"8d11 config too short: {hx(config)}")
        config[0] |= 0x10
        await self.write_config(bytes(config))

    async def read_device_info(self) -> dict[str, bytes]:
        result: dict[str, bytes] = {}
        for key, uuid in DEVICE_INFO_UUIDS.items():
            try:
                result[key] = await self.read(uuid)
            except Exception:
                pass
        return result

    async def dump(self):
        await self.unlock_admin()

        print("Access:")
        await self.print_access_status()

        print("\nGeneral power control:")
        for label, uuid in [
            ("8e01 basic", BASIC_UUID),
            ("8e03 channel definitions", CHANNEL_DEF_UUID),
            ("8e02 channel values", CHANNEL_VALUE_UUID),
            ("8e09 timer", TIMER_UUID),
            ("8e0b sensor", SENSOR_UUID),
        ]:
            try:
                print(f"{label}: {hx(await self.read(uuid))}")
            except Exception as exc:
                print(f"{label}: failed: {type(exc).__name__}: {exc}")

        print("\nConfig:")
        try:
            config = await self.read_config()
            standby = self.decode_standby_ble(config)
            print(f"8d11 config: {hx(config)}")
            print(f"Bluetooth available when heating off: {bool_text(standby.available_when_heating_off)}")
            print(f"Bluetooth disabled when heating off: {bool_text(standby.disabled_when_heating_off)}")
            print(f"indicator LED enabled: {bool_text(bool(config[0] & 0x80) if len(config) > 0 else False)}")
            print(f"tilt supported: {bool_text(self.tilt_supported_from_config(config))}")
            print(f"tilt sensitivity percent: {self.decode_tilt_sensitivity(config)}")
        except Exception as exc:
            print(f"8d11 config: failed: {type(exc).__name__}: {exc}")

        print("\nName:")
        try:
            print(f"9f06 name: {await self.get_name()!r}")
        except Exception as exc:
            print(f"9f06 name: failed: {type(exc).__name__}: {exc}")

        print("\nDevice information:")
        info = await self.read_device_info()
        for key, data in info.items():
            printable = safe_text(data)
            if printable:
                print(f"{key}: {printable!r} raw={hx(data)}")
            else:
                print(f"{key}: raw={hx(data)}")


def add_common_args(parser: argparse.ArgumentParser):
    parser.add_argument("--config", help="Config file path. Default: ./wilhelm_heater_config.json next to wilhelm_heater.py")
    parser.add_argument("--profile", help="Saved heater profile from config file")
    parser.add_argument("--name", help="BLE advertised device name")
    parser.add_argument("--address", help="BLE address/id. On macOS this is usually a CoreBluetooth UUID.")
    parser.add_argument("--password", help="Admin password. Can also use SUNKARE_PASSWORD or saved config password.")
    parser.add_argument("--timeout", type=float, default=6.0)
    parser.add_argument("-v", "--verbose", action="store_true")


def resolved_connection_args(args):
    config_path = resolve_config_path(getattr(args, "config", None))
    config = load_config(config_path)
    _, profile_data = get_profile(config, getattr(args, "profile", None))

    name = getattr(args, "name", None) or profile_data.get("name") or DEFAULT_DEVICE_NAME
    address = getattr(args, "address", None) or profile_data.get("address")
    password = (
        getattr(args, "password", None)
        or os.environ.get("SUNKARE_PASSWORD")
        or profile_data.get("password")
    )

    return name, address, password


def build_heater(args) -> SunkareHeater:
    name, address, password = resolved_connection_args(args)
    return SunkareHeater(
        name=name,
        address=address,
        password=password,
        timeout=getattr(args, "timeout", 6.0),
        verbose=getattr(args, "verbose", False),
    )


async def scan_devices(timeout: float):
    return await BleakScanner.discover(timeout=timeout)


def printable_devices(devices, all_devices: bool = False):
    filtered = [device for device in devices if all_devices or device.name]
    for idx, device in enumerate(filtered, start=1):
        print(f"{idx:2d}. {device.name!r} {device.address}")
    return filtered


async def choose_device(timeout: float, all_devices: bool = False):
    print(f"Scanning for BLE devices for {timeout:.0f} seconds...")
    devices = await scan_devices(timeout)
    filtered = printable_devices(devices, all_devices=all_devices)

    if not filtered:
        raise DeviceNotFound("No matching BLE devices found")

    while True:
        choice = input("\nChoose device number: ").strip()
        try:
            idx = int(choice)
        except ValueError:
            print("Enter a number.")
            continue
        if 1 <= idx <= len(filtered):
            return filtered[idx - 1]
        print("Invalid selection.")


async def scan_command(args):
    devices = await scan_devices(args.timeout)
    filtered = printable_devices(devices, all_devices=args.all)

    if args.select:
        if not filtered:
            raise DeviceNotFound("No matching BLE devices found")

        while True:
            choice = input("\nChoose device number to save as default: ").strip()
            try:
                idx = int(choice)
            except ValueError:
                print("Enter a number.")
                continue
            if 1 <= idx <= len(filtered):
                break
            print("Invalid selection.")

        device = filtered[idx - 1]
        config_path = resolve_config_path(args.config)
        password = args.password or os.environ.get("SUNKARE_PASSWORD")
        if password is None and yes_no("Save a password for this device now?", default=True):
            password = getpass.getpass("Password: ")

        profile = input(f"Profile name [{device.name or 'heater'}]: ").strip() or (device.name or "heater")
        save_profile(
            config_path,
            profile=profile,
            name=device.name or DEFAULT_DEVICE_NAME,
            address=device.address,
            password=password,
            set_default=True,
        )
        print(f"Saved profile {profile!r} as default in {config_path}")


async def select_command(args):
    config_path = resolve_config_path(args.config)

    print("Select Wilhelm heater")
    print("This scans for BLE devices, lets you choose one, stores its address/id,")
    print("and stores the password in plaintext in wilhelm_heater_config.json.\n")

    device = await choose_device(args.timeout, all_devices=args.all)
    print(f"\nSelected: {device.name!r} {device.address}")

    password = args.password
    if password is None and os.environ.get("SUNKARE_PASSWORD"):
        print("A password is available from SUNKARE_PASSWORD.")
        if yes_no("Use that password?", default=True):
            password = os.environ.get("SUNKARE_PASSWORD")

    if password is None:
        password = getpass.getpass("Password to save for this heater: ")

    verify = yes_no("Test password before saving?", default=True)

    final_name = device.name or DEFAULT_DEVICE_NAME

    if verify:
        heater = SunkareHeater(
            name=device.name or DEFAULT_DEVICE_NAME,
            address=device.address,
            password=password,
            timeout=args.timeout,
            verbose=args.verbose,
        )

        async with heater:
            print("Verifying password...")
            await heater.unlock_admin()
            print("Password verified")

            try:
                current_name = await heater.get_name()
                if current_name:
                    final_name = current_name
                    print(f"Device name: {current_name!r}")
            except Exception:
                pass

            if yes_no("Keep Bluetooth available when heating is off? This lets the heater be turned on later over BLE.", default=True):
                await heater.set_standby_ble_available(True)
                status = await heater.standby_ble_status()
                print(f"Bluetooth available when heating off: {bool_text(status.available_when_heating_off)}")
                print(f"Bluetooth disabled when heating off: {bool_text(status.disabled_when_heating_off)}")

    profile = input(f"Profile name [{final_name}]: ").strip() or final_name

    save_profile(
        config_path,
        profile=profile,
        name=final_name,
        address=device.address,
        password=password,
        set_default=True,
    )

    print(f"\nSaved profile {profile!r} as default in:")
    print(f"  {config_path}")
    print("\nNext commands:")
    print("  python wilhelm_heater.py status")
    print("  python wilhelm_heater.py on 10")
    print("  python wilhelm_heater.py off")


async def install_wizard(args):
    config_path = resolve_config_path(args.config)

    print("SunKare interactive install")
    print("This wizard scans for BLE devices, lets you choose one, sets password/name,")
    print("keeps Bluetooth available when heating is off, and saves the selected heater in a plaintext config file.")
    print("For a new heater, keep only the target heater powered if possible.\n")

    device = await choose_device(args.timeout, all_devices=args.all)
    print(f"\nSelected: {device.name!r} {device.address}")

    is_new = yes_no("Is this a new/reset heater where you need to set the first password?", default=False)

    if is_new:
        password = getpass.getpass("New password: ")
        password2 = getpass.getpass("Repeat new password: ")
        if password != password2:
            raise RuntimeError("Passwords did not match")
    else:
        password = getpass.getpass("Existing password: ")

    new_name = input("New device name, blank to keep current/default: ").strip()
    if new_name and len(new_name.encode("utf-8")) > 16:
        raise RuntimeError("Device name must be max 16 UTF-8 bytes")

    enable_standby_ble = yes_no("Keep BLE available when heating is off? Recommended", default=True)

    heater = SunkareHeater(
        name=device.name or DEFAULT_DEVICE_NAME,
        address=device.address,
        password=password,
        timeout=args.timeout,
        verbose=args.verbose,
    )

    async with heater:
        if is_new:
            print("\nCreating first password...")
            await heater.create_first_password(password)
            print("Password created")
        else:
            print("\nVerifying password...")
            await heater.unlock_admin()
            print("Password verified")

        current_name = await heater.get_name()
        print(f"Current device name: {current_name!r}")

        final_name = current_name or device.name or DEFAULT_DEVICE_NAME
        if new_name:
            print(f"Setting name to {new_name!r}...")
            await heater.set_name(new_name)
            final_name = new_name
            print("Name written")

        print("Setting Bluetooth when heating off...")
        await heater.set_standby_ble_available(enable_standby_ble)
        standby = await heater.standby_ble_status()
        print(f"Bluetooth available when heating off: {bool_text(standby.available_when_heating_off)}")
        print(f"Bluetooth disabled when heating off: {bool_text(standby.disabled_when_heating_off)}")

        state = await heater.read_state()
        print(f"State: raw={hx(state.raw)} percent={state.percent} state={'on' if state.is_on else 'off'}")

    default_profile = final_name
    profile = input(f"\nProfile name to save [{default_profile}]: ").strip() or default_profile

    # Store the selected address for this machine. Also store final name so the
    # config is still readable and can be reused manually on other hosts.
    save_profile(
        config_path,
        profile=profile,
        name=final_name,
        address=device.address,
        password=password,
        set_default=True,
    )

    print(f"\nSaved profile {profile!r} as default in:")
    print(f"  {config_path}")
    print("\nNext commands:")
    print("  python wilhelm_heater.py status")
    print("  python wilhelm_heater.py on 10")
    print("  python wilhelm_heater.py off")
    print("\nIf you publish this project on GitHub, do not commit your real config.json.")


async def config_command(args):
    config_path = resolve_config_path(args.config)

    if args.config_command == "path":
        print(config_path)
        return

    config = load_config(config_path)

    if args.config_command == "show":
        print(json.dumps(config, indent=2, sort_keys=True))
        return

    if args.config_command == "profiles":
        default = config.get("default")
        heaters = config.get("heaters", {})
        if not heaters:
            print("No saved profiles")
            return
        for name, entry in heaters.items():
            marker = "*" if name == default else " "
            address = entry.get("address")
            devname = entry.get("name")
            has_password = entry.get("password") is not None
            print(f"{marker} {name}: device_name={devname!r} address={address!r} password_saved={has_password}")
        return

    if args.config_command == "use":
        if args.profile_name not in config.get("heaters", {}):
            raise RuntimeError(f"No such profile: {args.profile_name}")
        config["default"] = args.profile_name
        save_config(config_path, config)
        print(f"Default profile set to {args.profile_name!r}")
        return


async def with_heater(args, func):
    heater = build_heater(args)
    async with heater:
        return await func(heater)


async def main_async(argv: Optional[Sequence[str]] = None):
    parser = argparse.ArgumentParser(description="Wilhelm Heater BLE heater utility")
    add_common_args(parser)

    sub = parser.add_subparsers(dest="command", required=True)

    select_p = sub.add_parser("select", help="Select an existing heater and save address/password")
    select_p.add_argument("--all", action="store_true", help="Show unnamed BLE devices too")

    install_p = sub.add_parser("install", help="Interactive setup wizard for new/reset or full setup")
    install_p.add_argument("--all", action="store_true", help="Show unnamed BLE devices too")

    scan_p = sub.add_parser("scan")
    scan_p.add_argument("--all", action="store_true", help="Show unnamed BLE devices too")
    scan_p.add_argument("--select", action="store_true", help="Choose a scanned device and save it as default")

    cfg_p = sub.add_parser("config")
    cfg_sub = cfg_p.add_subparsers(dest="config_command", required=True)
    cfg_sub.add_parser("path")
    cfg_sub.add_parser("show")
    cfg_sub.add_parser("profiles")
    cfg_use = cfg_sub.add_parser("use")
    cfg_use.add_argument("profile_name")

    sub.add_parser("dump")
    sub.add_parser("status")
    sub.add_parser("off")
    sub.add_parser("get-name")
    sub.add_parser("info")

    on_p = sub.add_parser("on")
    on_p.add_argument("percent", type=int)
    on_p.add_argument("--notify", action="store_true", help="Show BLE notifications while setting power")

    set_name_p = sub.add_parser("set-name")
    set_name_p.add_argument("new_name")

    standby_p = sub.add_parser("standby-ble", help="Control whether Bluetooth is available when heating is off")
    standby_sub = standby_p.add_subparsers(dest="standby_command", required=True)
    standby_sub.add_parser("status")
    standby_sub.add_parser("enable")
    standby_sub.add_parser("disable")

    led_p = sub.add_parser("indicator-led")
    led_sub = led_p.add_subparsers(dest="led_command", required=True)
    led_sub.add_parser("status")
    led_sub.add_parser("enable")
    led_sub.add_parser("disable")

    tilt_p = sub.add_parser("tilt")
    tilt_sub = tilt_p.add_subparsers(dest="tilt_command", required=True)
    tilt_sub.add_parser("status")
    tilt_sens_p = tilt_sub.add_parser("sensitivity")
    tilt_sens_p.add_argument("percent", nargs="?", type=int)
    tilt_sub.add_parser("reset")

    password_p = sub.add_parser("password")
    password_sub = password_p.add_subparsers(dest="password_command", required=True)
    password_sub.add_parser("status")
    verify_admin_p = password_sub.add_parser("verify-admin")
    verify_admin_p.add_argument("password")
    verify_super_p = password_sub.add_parser("verify-super")
    verify_super_p.add_argument("password")
    create_p = password_sub.add_parser("create")
    create_p.add_argument("new_password")
    change_p = password_sub.add_parser("change")
    change_p.add_argument("old_password")
    change_p.add_argument("new_password")

    setup_p = sub.add_parser("setup-new", help="Non-interactive new/reset heater setup")
    setup_p.add_argument("--new-password", required=True)
    setup_p.add_argument("--new-name")
    setup_p.add_argument("--standby-ble", action="store_true", help="Keep Bluetooth available when heating is off")
    setup_p.add_argument("--save-profile", help="Save profile name after setup")

    args = parser.parse_args(argv)

    if args.command == "select":
        await select_command(args)
        return

    if args.command == "install":
        await install_wizard(args)
        return

    if args.command == "scan":
        await scan_command(args)
        return

    if args.command == "config":
        await config_command(args)
        return

    async def command(heater: SunkareHeater):
        if args.command == "dump":
            await heater.dump()

        elif args.command == "status":
            state = await heater.read_state()
            print(f"raw={hx(state.raw)} percent={state.percent} state={'on' if state.is_on else 'off'}")

        elif args.command == "on":
            if args.notify:
                await heater.enable_notifications()
            await heater.set_percent(args.percent)
            if args.notify:
                await asyncio.sleep(0.8)
            state = await heater.read_state()
            print(f"raw={hx(state.raw)} percent={state.percent} state={'on' if state.is_on else 'off'}")
            if args.notify:
                await heater.disable_notifications()

        elif args.command == "off":
            await heater.set_percent(0)
            await asyncio.sleep(0.2)
            state = await heater.read_state()
            print(f"raw={hx(state.raw)} percent={state.percent} state={'on' if state.is_on else 'off'}")

        elif args.command == "get-name":
            print(await heater.get_name())

        elif args.command == "set-name":
            await heater.set_name(args.new_name)
            print(f"name set to {args.new_name!r}")
            print("Run install or scan --select again to update the saved config if needed.")

        elif args.command == "info":
            info = await heater.read_device_info()
            for key, data in info.items():
                printable = safe_text(data)
                if printable:
                    print(f"{key}: {printable!r} raw={hx(data)}")
                else:
                    print(f"{key}: raw={hx(data)}")

        elif args.command == "standby-ble":
            if args.standby_command == "status":
                status = await heater.standby_ble_status()
            elif args.standby_command == "enable":
                await heater.set_standby_ble_available(True)
                status = await heater.standby_ble_status()
            elif args.standby_command == "disable":
                await heater.set_standby_ble_available(False)
                status = await heater.standby_ble_status()
            else:
                raise RuntimeError("Unknown standby-ble command")

            print(f"8d11 config: {hx(status.config)}")
            print(f"Bluetooth available when heating off: {bool_text(status.available_when_heating_off)}")
            print(f"Bluetooth disabled when heating off: {bool_text(status.disabled_when_heating_off)}")

        elif args.command == "indicator-led":
            if args.led_command == "status":
                print(bool_text(await heater.indicator_led_enabled()))
            elif args.led_command == "enable":
                await heater.set_indicator_led_enabled(True)
                print(f"indicator LED enabled: {bool_text(await heater.indicator_led_enabled())}")
            elif args.led_command == "disable":
                await heater.set_indicator_led_enabled(False)
                print(f"indicator LED enabled: {bool_text(await heater.indicator_led_enabled())}")

        elif args.command == "tilt":
            if args.tilt_command == "status":
                ts = await heater.tilt_status()
                print(f"8d11 config: {hx(ts.config)}")
                print(f"8e0b sensor: {hx(ts.sensor)}")
                print(f"tilt supported: {bool_text(ts.supported)}")
                print(f"tilt sensitivity percent: {ts.sensitivity_percent}")
                print(f"tilt reset bit currently set: {bool_text(ts.reset_bit_set)}")
                print(f"tilt triggered: {bool_text(ts.triggered)}")
            elif args.tilt_command == "sensitivity":
                if args.percent is None:
                    ts = await heater.tilt_status()
                    print(f"tilt sensitivity percent: {ts.sensitivity_percent}")
                else:
                    await heater.set_tilt_sensitivity(args.percent)
                    ts = await heater.tilt_status()
                    print(f"tilt sensitivity percent: {ts.sensitivity_percent}")
            elif args.tilt_command == "reset":
                print("Resetting tilt alarm. Only do this when the heater is physically upright and safe.")
                await heater.reset_tilt()
                ts = await heater.tilt_status()
                print(f"tilt triggered: {bool_text(ts.triggered)}")
                print(f"8d11 config: {hx(ts.config)}")
                print(f"8e0b sensor: {hx(ts.sensor)}")

        elif args.command == "password":
            if args.password_command == "status":
                await heater.print_access_status()
            elif args.password_command == "verify-admin":
                await heater.verify_admin(args.password)
                print("admin password verified")
            elif args.password_command == "verify-super":
                await heater.verify_super(args.password)
                print("super password verified")
            elif args.password_command == "create":
                await heater.create_first_password(args.new_password)
                print("first password created")
            elif args.password_command == "change":
                await heater.change_password(args.old_password, args.new_password)
                print("password changed")

                config_path = resolve_config_path(args.config)
                config = load_config(config_path)
                profile_name = args.profile or config.get("default")

                if profile_name and profile_name in config.get("heaters", {}):
                    config["heaters"][profile_name]["password"] = args.new_password
                    save_config(config_path, config)
                    print(f"saved new password for profile {profile_name!r} in {config_path}")
                else:
                    print("No saved profile found, so config was not updated.")
                    print("Run python wilhelm_heater.py select to save the new password.")

        elif args.command == "setup-new":
            await heater.create_first_password(args.new_password)
            print("password created")

            heater.password = args.new_password
            await heater.unlock_admin()

            final_name = args.new_name or heater.name
            if args.new_name:
                await heater.set_name(args.new_name)
                print(f"name set to {args.new_name!r}")

            if args.standby_ble:
                await heater.set_standby_ble_available(True)
                print("Bluetooth available when heating off enabled")

            print("setup-new completed")
            print("Power-cycle the heater, then test status/on/off.")

            if args.save_profile:
                config_path = resolve_config_path(args.config)
                save_profile(
                    config_path,
                    profile=args.save_profile,
                    name=final_name,
                    address=heater.address,
                    password=args.new_password,
                    set_default=True,
                )
                print(f"Saved profile {args.save_profile!r} in {config_path}")

    await with_heater(args, command)


def main():
    try:
        asyncio.run(main_async())
    except DeviceNotFound as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        print("", file=sys.stderr)
        print("If the heater is off and Bluetooth when heating off is disabled, it may not advertise.", file=sys.stderr)
        print("Turn the heater on using the official app or physical controls, then run:", file=sys.stderr)
        print("  python wilhelm_heater.py standby-ble enable", file=sys.stderr)
        print("", file=sys.stderr)
        print("You can also run:", file=sys.stderr)
        print("  python wilhelm_heater.py scan", file=sys.stderr)
        print("  python wilhelm_heater.py install", file=sys.stderr)
        raise SystemExit(2)
    except KeyboardInterrupt:
        print("\nInterrupted", file=sys.stderr)
        raise SystemExit(130)
    except Exception as exc:
        print(f"ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        raise SystemExit(1)


if __name__ == "__main__":
    main()