"""Offline regression tests for the native QY70 MIDI converter."""

import hashlib
import struct
from pathlib import Path

import pytest

from qy70_tools.codec import convert_midi_to_song
from qy70_tools.smf import parse_smf
from qy70_tools.sysex import (
    bulk_mode_off,
    bulk_mode_on,
    unpack_7bit,
    validate_bulk_block,
)

FIXTURES = Path(__file__).parent / "fixtures"


def _midi(*tracks: bytes, division=480, fmt=None) -> bytes:
    if fmt is None:
        fmt = 0 if len(tracks) == 1 else 1
    return (
        b"MThd"
        + struct.pack(">IHHH", 6, fmt, len(tracks), division)
        + b"".join(b"MTrk" + struct.pack(">I", len(t)) + t for t in tracks)
    )


END = b"\x00\xff\x2f\x00"


def test_running_status_and_rescale():
    midi = _midi(bytes.fromhex("00 90 3c 64 78 3c 00") + END, division=240)
    events = parse_smf(midi)
    assert [(e.tick, e.data) for e in events if e.kind == "chan"] == [
        (0, b"\x90\x3c\x64"),
        (240, b"\x90\x3c\x00"),
    ]


def test_merge_tracks_stably():
    midi = _midi(bytes.fromhex("00 c0 01") + END, bytes.fromhex("00 c1 02") + END)
    assert [e.data for e in parse_smf(midi) if e.kind == "chan"] == [
        b"\xc0\x01",
        b"\xc1\x02",
    ]


@pytest.mark.parametrize(
    "midi",
    [
        b"",
        b"MThd",
        _midi(END, division=0),
        _midi(END, division=0xE728),
        _midi(END, fmt=2),
        _midi(b"\x00\x3c\x64"),
        _midi(b"\x00\x90\x3c"),
        _midi(b"\x81\x81\x81\x81\x00"),
    ],
)
def test_invalid_smf(midi):
    with pytest.raises(ValueError):
        parse_smf(midi)


def test_single_note_wire_encoding():
    midi = _midi(bytes.fromhex("00 90 3c 64 83 60 80 3c 00") + END)
    song = convert_midi_to_song(midi, slot=20)
    assert song.note_count == 1 and song.used_tracks == 1 and song.tempo == 120
    assert song.messages[0] == bulk_mode_on()
    assert song.messages[-1] == bulk_mode_off()
    track = song.messages[1]
    assert track[6:9] == bytes([1, 19, 0])
    assert unpack_7bit(track[9:-2]).startswith(bytes.fromhex("f0 00 d3 60 3c 64 f2"))
    for block in song.messages[1:-1]:
        validate_bulk_block(block)


def test_unmatched_note_rejected():
    with pytest.raises(ValueError, match="Unmatched"):
        convert_midi_to_song(_midi(b"\x00\x90\x3c\x64" + END), slot=1)


@pytest.mark.parametrize("slot", [0, 21])
def test_invalid_slot(slot):
    with pytest.raises(ValueError):
        convert_midi_to_song(_midi(END), slot=slot)


def test_hardware_verified_golden_reference():
    midi = (FIXTURES / "four-track-32bar.mid").read_bytes()
    reference = (FIXTURES / "reference.syx").read_bytes()
    assert (
        hashlib.sha256(midi).hexdigest()
        == "6095be491fe2c4d0826c4092125295bc9b7aa8037a1825edd16f1777ce958bea"
    )
    assert (
        hashlib.sha256(reference).hexdigest()
        == "075cf2b6e4d80960904e02ec63b41681f40bc63664300b0ce975198086515889"
    )
    result = convert_midi_to_song(midi, slot=20)
    assert (result.name, result.used_tracks, result.note_count, result.tempo) == (
        "Conductor",
        4,
        736,
        120,
    )
    assert len(result.messages) == 44
    assert result.data == reference


def test_mixed_event_oracle_hash():
    # Generated independently from the supplied upstream JS converter.
    conductor = (
        bytes.fromhex(
            "00 ff 03 04 54 65 73 74 00 ff 51 03 07 a1 20 "
            "00 ff 58 04 04 02 18 08 8f 00 ff 58 04 03 02 18 08"
        )
        + END
    )
    track = (
        bytes.fromhex(
            "00 f0 05 7e 7f 09 01 f7 00 b0 00 01 00 b0 20 02 "
            "00 c0 04 00 b0 65 00 00 b0 64 00 00 b0 06 02 "
            "00 90 3c 64 0f 80 3c 00 20 90 3e 64 81 00 80 3e 00 "
            "00 a0 3e 02 00 d0 30 00 e0 00 40"
        )
        + END
    )
    drums = bytes.fromhex("00 99 24 64 83 60 89 24 00") + END
    result = convert_midi_to_song(_midi(conductor, track, drums), slot=20)
    assert (
        hashlib.sha256(result.data).hexdigest()
        == "63084fab6c8ee6895c1992ad593f798ddede505926336e8ff7445746e09036e9"
    )
