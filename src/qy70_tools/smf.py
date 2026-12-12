# SPDX-License-Identifier: GPL-3.0-or-later
# Adapted from QY70/QY100 Web Console smf.js.
# Copyright (C) 2026 Doffu <https://qyexplorer.doffu.net/>
# Python adaptation with explicit bounds and format validation.
# Modified by n0mad on 2026-12-11
"""Parse PPQN-based Standard MIDI Files into absolute 480-PPQN events."""

import struct
from dataclasses import dataclass

QY_PPQ = 480


@dataclass(frozen=True)
class Event:
    tick: int
    kind: str
    data: bytes
    meta_type: int | None = None


class _Reader:
    def __init__(self, data: bytes):
        self.data = data
        self.pos = 0

    def take(self, n: int) -> bytes:
        if n < 0 or self.pos + n > len(self.data):
            raise ValueError("Truncated MIDI data")
        result = self.data[self.pos : self.pos + n]
        self.pos += n
        return result

    def byte(self) -> int:
        return self.take(1)[0]

    def vlq(self) -> int:
        value = 0
        for _ in range(4):
            b = self.byte()
            value = (value << 7) | (b & 0x7F)
            if b < 128:
                return value
        raise ValueError("Invalid MIDI variable-length quantity")


def parse_smf(data: bytes) -> list[Event]:
    """Read format 0/1 SMF, merging tracks stably at 480 ticks per quarter."""
    r = _Reader(data)
    if r.take(4) != b"MThd":
        raise ValueError("Not a Standard MIDI File")
    header = r.take(int.from_bytes(r.take(4), "big"))
    if len(header) < 6:
        raise ValueError("Invalid MIDI header length")
    fmt, count, division = struct.unpack(">HHH", header[:6])
    if fmt not in (0, 1) or count == 0 or (fmt == 0 and count != 1):
        raise ValueError("Only MIDI formats 0 and 1 are supported")
    if not division or division & 0x8000:
        raise ValueError("Only positive PPQN timing is supported (not SMPTE)")

    events: list[Event] = []
    tracks = 0
    while tracks < count:
        tag = r.take(4)
        chunk = r.take(int.from_bytes(r.take(4), "big"))
        if tag != b"MTrk":
            continue
        tracks += 1
        tr = _Reader(chunk)
        tick = 0
        running = None
        while tr.pos < len(chunk):
            tick += tr.vlq()
            scaled = (tick * QY_PPQ + division // 2) // division
            b = tr.byte()
            if b == 0xFF:
                running = None
                meta = tr.byte()
                payload = tr.take(tr.vlq())
                events.append(Event(scaled, "meta", payload, meta))
            elif b in (0xF0, 0xF7):
                running = None
                payload = tr.take(tr.vlq())
                if (
                    b == 0xF7
                    or not payload
                    or payload[-1] != 0xF7
                    or any(x >= 128 for x in payload[:-1])
                ):
                    raise ValueError(
                        "Split/escaped or malformed MIDI SysEx is unsupported"
                    )
                events.append(Event(scaled, "sysex", payload))
            else:
                if b >= 128:
                    if b >= 0xF0:
                        raise ValueError("Unsupported MIDI status byte")
                    running = b
                    first = b""
                else:
                    if running is None:
                        raise ValueError("MIDI running status without status byte")
                    first = bytes([b])
                size = 1 if running & 0xF0 in (0xC0, 0xD0) else 2
                payload = first + tr.take(size - len(first))
                if any(x >= 128 for x in payload):
                    raise ValueError("Invalid MIDI channel data byte")
                events.append(Event(scaled, "chan", bytes([running]) + payload))
    # Python sort is stable: ties preserve source track and event order.
    return sorted(events, key=lambda event: event.tick)
