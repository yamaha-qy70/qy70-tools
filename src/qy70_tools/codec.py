# SPDX-License-Identifier: GPL-3.0-or-later
# Adapted from QY70/QY100 Web Console smf.js.
# Copyright (C) 2026 Doffu <https://qyexplorer.doffu.net/>
# Python adaptation for QY70 only; uses existing Python SysEx primitives.
# Modified by n0mad on 2026-12-11
"""Encode SMF events into native QY70 song blocks without hardware I/O."""

from collections import defaultdict, deque
from dataclasses import dataclass

from .smf import Event, parse_smf
from .sysex import build_song_blocks, bulk_mode_off, bulk_mode_on

# Default imported-song information record from upstream.
_INFO_TEMPLATE = bytes.fromhex(
    "04b0000000000000fefe202020202020202000007f7e00407f1cff00000c00400000000000000000007f000000000000"
    "000000000000000000000000000000000000000000000000000000000000000000000000000000000002000000000000"
    "64646464646464646464646464646464404040404040404040404040404040407f7f7f7f7f7f7f7f7f7f7f7f7f7f7f7f"
    "000000000000000000000000000000002828282828282828282828282828282800000000000000000000000000000000"
    "404040404040404040404040404040404040404040404040404040404040404040404040404040404040404040404040"
    "404040404040404040404040404040404040404040404040404040404040404042424242424242424242424242424242"
    "7f7f000040404040404040404040404040404040404040404040404040404040404040404f4b747f667f5d7f6e7b5b5c"
    "60696b6e4f4b747f667f5d7f6e7b5b5c60696b6e404040404040404040404d4d4d222e2e404040404040404040404d4d"
    "4d222e2e7f7f207f20207f7f7f7f2020207f7f7f7f7f207f20207f7f7f7f2020207f7f7f7f7f7f7f7f7f7f7f7f7f7f7f"
    "7f7f7f7f7f7f7f7f7f7f7f7f7f7f7f7f7f7f7f7f40404040404040404040404040404040404040404040404040404040"
    "404040404040404040404040404040404040404040404040404040404040404040404040404040404040404040404040"
    "40404040404040404040404040404040404040400100120a080d31410006364d6a00000500000d05068313881388004a"
    "00200000007f000000000000000000000000000000006464646464646464646464646464646464646464646464646464"
    "646464646464000000000000000000000000000000000000000000000000"
)


@dataclass(frozen=True)
class SongConversion:
    messages: tuple[bytes, ...]
    name: str | None
    used_tracks: int
    note_count: int
    tempo: float

    @property
    def data(self) -> bytes:
        return b"".join(self.messages)


class _TrackWriter:
    def __init__(self):
        self.data = bytearray(b"\xf0\x00")
        self.last = 0

    def event(self, tick: int, payload: bytes) -> None:
        delay = tick - self.last
        if delay < 0:
            raise ValueError("Track events must be time ordered")
        self.last = tick
        while delay >= 32:
            step = min(delay, 4095)
            self.data.extend((0xA0 | (step >> 7), step & 127))
            delay -= step
        if delay:
            self.data.append(0x80 | delay)
        self.data.extend(payload)

    def finish(self) -> bytes:
        return bytes(self.data) + b"\xf2"


def _note_head(gate: int) -> bytes:
    if not 0 <= gate <= 0x3FFFF:
        raise ValueError("Note duration exceeds QY70 gate encoding")
    if gate < 16:
        return bytes([0xC0 | gate])
    if gate < 2048:
        return bytes([0xD0 | (gate >> 7), gate & 127])
    return bytes([0xE0 | (gate >> 14), (gate >> 7) & 127, gate & 127])


def _encode_track(events: list[Event]) -> bytes:
    if not events:
        return b""
    # Pair notes FIFO, including repeated pitches. Reject unfinished notes.
    pending: dict[int, deque[int]] = defaultdict(deque)
    gates: dict[int, int] = {}
    for index, event in enumerate(events):
        if event.kind != "chan":
            continue
        data = event.data
        kind = data[0] & 0xF0
        if kind == 0x90 and data[2] > 0:
            pending[data[1]].append(index)
        elif kind in (0x80, 0x90) and pending[data[1]]:
            start = pending[data[1]].popleft()
            gates[start] = event.tick - events[start].tick
    if any(pending.values()):
        raise ValueError("Unmatched MIDI Note On")

    w = _TrackWriter()
    bank_msb = bank_lsb = None
    rpn, nrpn = [0, 0], [0, 0]
    mode = None
    for index, event in enumerate(events):
        tick, data = event.tick, event.data
        if event.kind == "sysex":
            w.event(tick, b"\xf6" + data)
            continue
        if event.kind == "tempo":
            w.event(tick, b"\xf5" + data)
            continue
        kind = data[0] & 0xF0
        if index in gates:
            w.event(tick, _note_head(gates[index]) + data[1:])
        elif kind in (0x80, 0x90):
            continue
        elif kind in (0xA0, 0xD0, 0xE0):
            opcode = {0xA0: 0xFA, 0xD0: 0xFD, 0xE0: 0xFE}[kind]
            w.event(tick, bytes([opcode]) + data[1:])
        elif kind == 0xC0:
            if bank_msb is not None and bank_lsb is not None:
                w.event(tick, bytes([0xFC, 1, bank_msb, bank_lsb, data[1]]))
            else:
                if bank_msb is not None:
                    w.event(tick, bytes([0xFB, 0, bank_msb]))
                elif bank_lsb is not None:
                    w.event(tick, bytes([0xFB, 32, bank_lsb]))
                w.event(tick, bytes([0xFC, 0, 0, 0, data[1]]))
            bank_msb = bank_lsb = None
        elif kind == 0xB0:
            cc, value = data[1:]
            if cc == 0:
                bank_msb = value
            elif cc == 32:
                bank_lsb = value
            elif cc in (101, 100, 99, 98):
                is_nrpn = cc in (99, 98)
                pair = nrpn if is_nrpn else rpn
                pair[0 if cc in (101, 99) else 1] = value
                mode = 1 if is_nrpn else 0
                if cc in (100, 98) and value == 127:
                    w.event(tick, bytes([0xF3, mode, 127, 127, 0, 0]))
                    mode = None
            elif cc == 6 and mode is not None:
                pair = nrpn if mode else rpn
                w.event(tick, bytes([0xF3, 0x20 | mode, pair[1], pair[0], 0, value]))
            else:
                w.event(tick, bytes([0xFB, cc, value]))
    return w.finish()


def _signature_byte(num: int, den: int) -> int:
    if not 1 <= num <= 16 or den not in (4, 8, 16):
        raise ValueError("Unsupported QY70 time signature")
    return ((num - 1) << 3) | (16 // den)


def _encode_signatures(sigs: list[tuple[int, int, int]]) -> bytes:
    if not sigs:
        return b""
    result = bytearray(b"\xf0\x00")
    last, num, den = 0, 4, 4
    for tick, next_num, next_den in sigs:
        measure_ticks = (1920 // den) * num
        measures, remainder = divmod(tick - last, measure_ticks)
        if remainder or not 0 <= measures <= 2047:
            raise ValueError(
                "Time signature change is not representable as QY70 measure delay"
            )
        if measures:
            result.extend((0xC0 | (measures >> 7), measures & 127))
        result.extend((0xF7, _signature_byte(next_num, next_den)))
        last, num, den = tick, next_num, next_den
    return bytes(result) + b"\xf2"


def convert_midi_to_song(data: bytes, *, slot: int) -> SongConversion:
    """Convert format 0/1 SMF into a complete QY70 song SysEx transfer."""
    if not 1 <= slot <= 20:
        raise ValueError("Song slot must be between 1 and 20")
    channels: list[list[Event]] = [[] for _ in range(16)]
    tempos: list[Event] = []
    sigs: list[tuple[int, int, int]] = []
    name = None
    tempo0 = None
    sig0 = None
    for e in parse_smf(data):
        if e.kind == "chan":
            channels[e.data[0] & 15].append(e)
        elif e.kind == "sysex":
            channels[0].append(e)
        elif e.meta_type == 0x51:
            if len(e.data) != 3 or int.from_bytes(e.data, "big") == 0:
                raise ValueError("Invalid MIDI tempo event")
            tempo = max(250, min(3000, 600_000_000 // int.from_bytes(e.data, "big")))
            if e.tick == 0 and tempo0 is None:
                tempo0 = tempo
            tempos.append(Event(e.tick, "tempo", bytes([tempo & 127, tempo >> 7])))
        elif e.meta_type == 0x58:
            if len(e.data) < 2:
                raise ValueError("Invalid MIDI time signature event")
            num, den = e.data[0], 2 ** e.data[1]
            _signature_byte(num, den)
            if e.tick == 0 and sig0 is None:
                sig0 = (num, den)
            if (e.tick, num, den) != (0, 4, 4):
                sigs.append((e.tick, num, den))
        elif e.meta_type == 0x03 and name is None:
            name = e.data.decode("latin-1")

    info = bytearray(_INFO_TEMPLATE)
    initial = tempo0 if tempo0 is not None else 1200
    info[:2] = initial.to_bytes(2, "big")
    info[0x19] = _signature_byte(*(sig0 or (4, 4)))
    if name:
        info[0x0A:0x12] = bytes(
            ord(c) if 32 <= ord(c) <= 127 else 35 for c in name[:8].ljust(8)
        )

    messages = [bulk_mode_on()]
    tracks = 0
    notes = 0
    for channel, events in enumerate(channels):
        encoded = _encode_track(events)
        if encoded:
            tracks += 1
            messages.extend(build_song_blocks(encoded, slot=slot, track=channel))
        notes += sum(
            e.kind == "chan" and e.data[0] & 0xF0 == 0x90 and e.data[2] > 0
            for e in events
        )
    for track, encoded in (
        (0x1B, _encode_track(tempos)),
        (0x1C, _encode_signatures(sigs)),
        (0x7F, bytes(info)),
    ):
        messages.extend(build_song_blocks(encoded, slot=slot, track=track))
    messages.append(bulk_mode_off())
    return SongConversion(tuple(messages), name, tracks, notes, initial / 10)
