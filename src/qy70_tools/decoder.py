# SPDX-License-Identifier: GPL-3.0-or-later
# Adapted from QY70/QY100 Web Console qysong.js.
# Copyright (C) 2026 Doffu <https://qyexplorer.doffu.net/>
# Modified by n0mad on 2026-12-12

"""Decode native QY70 song data into Standard MIDI Files."""

import struct
from collections import defaultdict

from .backup import ALL_DUMP_PREFIX, validate_backup
from .sysex import (
    bulk_mode_off,
    bulk_mode_on,
    split_sysex,
    unpack_7bit,
    validate_bulk_block,
)


def _collect_tracks(data: bytes, slot: int) -> dict[int, bytes]:
    if not 1 <= slot <= 20:
        raise ValueError("Song slot must be between 1 and 20")

    all_dump = data.startswith(bulk_mode_on() + ALL_DUMP_PREFIX)
    if all_dump:
        packets = validate_backup(data)[2:-1]
    else:
        packets = split_sysex(data)
        if (
            len(packets) < 3
            or packets[0] != bulk_mode_on()
            or packets[-1] != bulk_mode_off()
        ):
            raise ValueError("Invalid QY70 bulk framing")
        packets = packets[1:-1]

    tracks = defaultdict(bytearray)

    for packet in packets:
        if not all_dump:
            validate_bulk_block(packet)

        kind, number, track = packet[6:9]
        if not all_dump:
            if kind != 1:
                raise ValueError("Unsupported song block type or model (expected QY70)")
            if number >= 20:
                raise ValueError("Invalid song block slot")
            if number != slot - 1:
                raise ValueError(
                    f"Single-song transfer does not match song slot {slot}"
                )

        if kind == 1 and number == slot - 1:
            packed = packet[9:-2]
            if len(packed) != 147:
                raise ValueError("Invalid native block size")

            tracks[track].extend(unpack_7bit(packed))

    return {k: bytes(v) for k, v in tracks.items()}


def _tempo_meta(bpm10: int) -> bytes:
    if not 250 <= bpm10 <= 3000:
        raise ValueError("Invalid native tempo")

    return b"\xff\x51\x03" + (600_000_000 // bpm10).to_bytes(3, "big")


def _signature(value: int) -> tuple[int, int]:
    numerator = ((value >> 3) & 15) + 1
    denominator = {4: 4, 2: 8, 1: 16}.get(value & 7)

    if value > 127 or denominator is None:
        raise ValueError("Invalid native time signature")

    return numerator, denominator


def _signature_meta(num: int, den: int) -> bytes:
    return bytes(
        [
            0xFF,
            0x58,
            4,
            num,
            den.bit_length() - 1,
            24,
            8,
        ]
    )


def _vlq(value: int) -> bytes:
    if not 0 <= value <= 0x0FFFFFFF:
        raise ValueError("Invalid MIDI variable-length value")

    result = [value & 127]
    value >>= 7

    while value:
        result.insert(0, (value & 127) | 128)
        value >>= 7

    return bytes(result)


def _decode_track(data: bytes, channel: int, *, tempo_only: bool = False) -> list:
    events = []
    tick = 0
    i = 0

    def take(count):
        nonlocal i
        if i + count > len(data):
            raise ValueError("Truncated native event")
        payload = data[i : i + count]
        i += count
        return payload

    def take_7bit(count):
        payload = take(count)

        if any(value > 127 for value in payload):
            raise ValueError("Invalid seven-bit native operand")

        return payload

    def emit(payload):
        payload = bytes(payload)

        if 0x80 <= payload[0] <= 0xEF and any(value > 127 for value in payload[1:]):
            raise ValueError("Invalid MIDI channel event data")

        events.append((tick, payload, False))

    while i < len(data):
        c = take(1)[0]

        if c == 0xF0:
            take(1)

        elif c == 0xF2:
            return events

        elif 0x80 <= c < 0xA0:
            tick += c & 31

        elif 0xA0 <= c < 0xC0:
            tick += ((c & 31) << 7) | take_7bit(1)[0]

        elif tempo_only and c != 0xF5:
            raise ValueError(f"Invalid tempo track opcode: 0x{c:02x}")

        elif 0xC0 <= c < 0xF0:
            gate = c & 15
            extra = (c >> 4) - 12

            for value in take_7bit(extra):
                gate = (gate << 7) | value

            note, velocity = take(2)

            if note > 127 or velocity > 127:
                raise ValueError("Invalid native note or velocity")

            emit([0x90 | channel, note, velocity])

            events.append(
                (
                    tick + gate,
                    bytes([0x80 | channel, note, 64]),
                    gate > 0,
                )
            )

        elif c in (0xFA, 0xFB, 0xFD, 0xFE):
            status, count = {
                0xFA: (0xA0, 2),
                0xFB: (0xB0, 2),
                0xFD: (0xD0, 1),
                0xFE: (0xE0, 2),
            }[c]

            emit(bytes([status | channel]) + take(count))

        elif c == 0xFC:
            kind, msb, lsb, program = take(4)

            if kind & 1:
                emit([0xB0 | channel, 0, msb])
                emit([0xB0 | channel, 32, lsb])

            emit([0xC0 | channel, program])

        elif c == 0xF3:
            kind, lsb, msb, _, value = take(5)
            nrpn = kind & 1

            emit([0xB0 | channel, 99 if nrpn else 101, msb])
            emit([0xB0 | channel, 98 if nrpn else 100, lsb])

            if kind & 0x20:
                emit([0xB0 | channel, 6, value])

        elif c == 0xF5:
            lo, hi = take_7bit(2)
            emit(_tempo_meta(lo | (hi << 7)))

        elif c == 0xF6:
            end = data.find(b"\xf7", i)

            if end < 0:
                raise ValueError("Unterminated embedded SysEx")

            payload = take(end - i + 1)
            if any(value > 127 for value in payload[:-1]):
                raise ValueError("Invalid embedded SysEx data")

            emit(b"\xf0" + _vlq(len(payload)) + payload)

        else:
            raise ValueError(f"Unknown native track opcode: 0x{c:02x}")

    raise ValueError("Missing native end-of-track marker")


def _decode_signatures(data: bytes) -> list:
    events = []
    tick = 0
    num, den = 4, 4
    i = 0

    while i < len(data):
        c = data[i]
        i += 1

        if c == 0xF2:
            return events

        if i >= len(data):
            raise ValueError("Truncated time signature track")

        value = data[i]
        i += 1

        if c == 0xF0:
            continue

        if 0xC0 <= c < 0xD0:
            if value > 127:
                raise ValueError("Invalid time signature measure delay")
            measures = ((c & 15) << 7) | value
            tick += measures * (1920 // den) * num

        elif c == 0xF7:
            num, den = _signature(value)
            events.append(
                (
                    tick,
                    _signature_meta(num, den),
                    False,
                )
            )

        else:
            raise ValueError("Unknown time signature opcode")

    raise ValueError("Incomplete time signature track")


def _event_rank(event) -> int:
    _, payload, off = event

    if payload[0] == 0xFF:
        return {0x03: 0, 0x51: 1, 0x58: 2}.get(payload[1], 3)

    return 4 if off else 5


def _write_smf(events: list) -> bytes:
    events.sort(key=lambda e: (e[0], _event_rank(e)))

    track = bytearray()
    previous = 0

    for tick, payload, _ in events:
        track.extend(_vlq(tick - previous))
        track.extend(payload)
        previous = tick

    track.extend(b"\x00\xff\x2f\x00")

    return (
        b"MThd"
        + struct.pack(">IHHH", 6, 0, 1, 480)
        + b"MTrk"
        + struct.pack(">I", len(track))
        + bytes(track)
    )


def export_song_to_midi(data: bytes, *, slot: int) -> bytes:
    """Export one QY70 song as a format 0, 480 PPQN SMF."""

    tracks = _collect_tracks(data, slot)
    info = tracks.get(0x7F, b"")

    if len(info) < 654:
        raise ValueError(f"Missing or incomplete song information for slot {slot}")

    events = []

    name = info[0x0A:0x12].split(b"\x00", 1)[0].rstrip()

    if name:
        events.append(
            (
                0,
                b"\xff\x03" + _vlq(len(name)) + name,
                False,
            )
        )

    tempos = _decode_track(tracks[0x1B], 0, tempo_only=True) if 0x1B in tracks else []

    signatures = _decode_signatures(tracks[0x1C]) if 0x1C in tracks else []

    if not any(e[0] == 0 for e in tempos):
        events.append(
            (
                0,
                _tempo_meta(int.from_bytes(info[:2], "big")),
                False,
            )
        )

    if not any(e[0] == 0 for e in signatures):
        events.append(
            (
                0,
                _signature_meta(*_signature(info[0x19])),
                False,
            )
        )

    events.extend(tempos)
    events.extend(signatures)

    for channel in range(16):
        if channel in tracks:
            events.extend(_decode_track(tracks[channel], channel))

    return _write_smf(events)
