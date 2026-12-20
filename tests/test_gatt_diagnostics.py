"""Tests for parsed proxy GATT inventory diagnostics."""

import unittest
from types import SimpleNamespace

from hunter_btt.bluetooth.gatt_diagnostics import (
    build_gatt_inventory,
    log_backend_gatt_inventory,
)


class GattInventoryDiagnosticTests(unittest.TestCase):
    def setUp(self):
        self.service = SimpleNamespace(
            uuid="0000ff80-0000-1000-8000-00805f9b34fb",
            handle=0x0012,
            end_handle=0x0068,
            characteristics=[
                SimpleNamespace(
                    uuid="0000ffa1-0000-1000-8000-00805f9b34fb",
                    handle=0x005E,
                    properties=["read", "write"],
                    descriptors=[
                        SimpleNamespace(
                            uuid="00002803-0000-1000-8000-00805f9b34fb",
                            handle=0x0063,
                        ),
                        SimpleNamespace(
                            uuid="0000ffa5-0000-1000-8000-00805f9b34fb",
                            handle=0x0064,
                        ),
                        SimpleNamespace(
                            uuid="00002902-0000-1000-8000-00805f9b34fb",
                            handle=0x0065,
                        ),
                    ],
                ),
                SimpleNamespace(
                    uuid="0000ff83-0000-1000-8000-00805f9b34fb",
                    handle=0x0019,
                    properties=["read", "write"],
                    descriptors=[],
                ),
            ],
        )

    def test_inventory_preserves_handles_properties_and_descriptor_ownership(
        self,
    ):
        records = build_gatt_inventory([self.service])
        joined = "\n".join(records)
        self.assertIn("service uuid=0000ff80", joined)
        self.assertIn("characteristic uuid=0000ff83", joined)
        self.assertIn("handle=0x0019 properties=read,write", joined)
        self.assertIn(
            "descriptor uuid=0000ffa5-0000-1000-8000-00805f9b34fb "
            "handle=0x0064 owner_uuid=0000ffa1-0000-1000-8000-00805f9b34fb "
            "owner_handle=0x005E",
            joined,
        )

    def test_inventory_logs_native_ff83_and_ffa5_presence(self):
        backend = SimpleNamespace(
            _feature_flags=255,
            _device_info=SimpleNamespace(esphome_version="2026.12.1"),
        )
        with self.assertLogs(
            "hunter_btt.bluetooth.gatt_diagnostics", level="INFO"
        ) as logs:
            log_backend_gatt_inventory([self.service], backend, stage="initial")
        output = "\n".join(logs.output)
        self.assertIn("stage=initial", output)
        self.assertIn("proxy_esphome_version=2026.12.1", output)
        self.assertIn(
            "uuid=0000ff83-0000-1000-8000-00805f9b34fb present=True", output
        )
        self.assertIn(
            "uuid=0000ffa5-0000-1000-8000-00805f9b34fb present=False", output
        )
        self.assertIn("handle=0x0064 owner_uuid=0000ffa1", output)


if __name__ == "__main__":
    unittest.main()
