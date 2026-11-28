# FFA5 GATT discovery findings

## Android ATT database

The Android btsnoop capture identifies the FFA5 characteristic as:

| Attribute | ATT handle | Evidence |
|---|---:|---|
| Characteristic declaration | 99 (0x0063) | `12 64 00 A5 FF` |
| FFA5 characteristic value | 100 (0x0064) | UUID `0xFFA5` |
| Client Characteristic Configuration Descriptor | 101 (0x0065) | UUID `0x2902` |

The five-byte declaration decodes to properties `0x12` (Read + Notify), value handle `0x0064`, and 16-bit UUID `0xFFA5`. The declaration is valid: characteristic declarations carry a 2-byte UUID when the characteristic UUID is 16-bit, and a 16-byte UUID when it is 128-bit.

## ESPHome decoded API response

With ESPHome proxy 2026.11.0, the `bleak_esphome.backend.client` debug record `Got services: ESPHomeBluetoothGATTServices(...)` already contains the malformed grouping. The FF80 service contains FFA1 at characteristic value handle 94, and the FFA1 descriptor list contains:

| Handle | UUID | Android meaning |
|---:|---|---|
| 95 | 0x2803 | Characteristic declaration |
| 96 | 0xFF9F | Characteristic value |
| 97 | 0x2803 | Characteristic declaration |
| 98 | 0xFFA4 | Characteristic value |
| 99 | 0x2803 | FFA5 characteristic declaration |
| 100 | 0xFFA5 | FFA5 characteristic value |
| 101 | 0x2902 | FFA5 CCCD |

In Android's ATT database, handles 99–101 belong to the FFA5 characteristic. In the decoded ESPHome API object, those entries are represented as descriptors owned by FFA1. The response reports 45 native characteristics and no FFA5 characteristic object.

This is the decoded `ESPHomeBluetoothGATTServices` API response, not a capture of raw protobuf bytes on the wire. It establishes that the malformed hierarchy exists before bleak-esphome converts the response into Bleak objects. It does not by itself distinguish ESP-IDF's GATT discovery/cache result from ESPHome's service-response construction or serialization.

An explicit cache clear removed both the bleak-esphome host service/MTU LRU entries and the proxy GATT cache. The subsequent fresh discovery returned the same 45-characteristic grouping, so the observed problem is not explained by a stale host LRU entry or a one-time proxy cache entry.

## Integration behavior

The integration reads declaration handle 99, parses the five-byte value, and reconstructs a Bleak FFA5 characteristic at value handle 100 with Read + Notify properties and a CCCD at handle 101. It does not mutate Bleak's native service collection or guess that FFA0/FFA1 are aliases for FF83.

The live FFA5 read succeeds and its six-byte client ID is used to build the FF81 initialization payload. FF81 initialization succeeds. FFA5 notification registration fails at characteristic handle 100 with ESPHome GATT error 135 (Illegal parameter). This is the initial proxy notification-registration operation; it is not evidence that a write to CCCD handle 101 failed. The other eight notification subscriptions succeed.

FFA5 notification failure remains nonfatal. The integration must preserve the live FFA5 read and FF81 initialization path, and must not attempt a manual CCCD write as a substitute for notification registration.

## Upstream report

The decoded response and Android ATT comparison have been reported upstream in [ESPHome issue #23471](https://github.com/esphome/esphome/issues/23471).

## Regression coverage

`tests/test_gatt_attribute_recovery.py` covers the exact Android five-byte declaration `12 64 00 A5 FF`, the existing 19-byte 128-bit declaration form, and reconstruction using declaration/value/CCCD handles 99/100/101. `tests/test_manager_initialization.py` verifies that initialization reads FFA5 immediately before building and writing FF81, and blocks FF81 if the FFA5 value is missing or invalid.
