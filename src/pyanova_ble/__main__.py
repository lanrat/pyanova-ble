"""Find Anova cookers, or print one's details and state.

python -m pyanova_ble              # list nearby cookers
python -m pyanova_ble <address>    # print a cooker's details and state
"""

import asyncio
import sys

from bleak import BleakScanner

from . import LOCAL_NAME, AnovaBLE


async def _main(address: str | None) -> int:
    if address is None:
        devices = await BleakScanner.discover(timeout=10, return_adv=True)
        for device, adv in devices.values():
            if adv.local_name == LOCAL_NAME:
                print(device.address, adv.rssi)
        return 0
    found = await BleakScanner.find_device_by_address(address, timeout=20)
    if found is None:
        print(f"{address} not found", file=sys.stderr)
        return 1
    client = AnovaBLE(found)
    try:
        print(await client.async_get_device_info())
        print(await client.async_get_state())
    finally:
        await client.async_disconnect()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(_main(sys.argv[1] if len(sys.argv) > 1 else None)))
