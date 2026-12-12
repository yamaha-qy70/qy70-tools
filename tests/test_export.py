"""Offline regression tests for QY70 song export."""

import hashlib
from pathlib import Path

import pytest

from qy70_tools.decoder import export_song_to_midi
from qy70_tools.sysex import (
    build_song_blocks,
    bulk_mode_off,
    bulk_mode_on,
    split_sysex,
)

FIXTURES = Path(__file__).parent / "fixtures"


def test_golden_midi_export():
    source = (FIXTURES / "reference.syx").read_bytes()
    expected = (FIXTURES / "reference-export.mid").read_bytes()

    assert hashlib.sha256(expected).hexdigest() == (
        "367aec794acd0d90bda36091719430edafc08e75aae2acc37aa019b6f90c81db"
    )

    result = export_song_to_midi(source, slot=20)

    assert result == expected


@pytest.mark.parametrize(
    "native",
    [
        bytes.fromhex("f0 00 c1 80 64 f2"),
        bytes.fromhex("f0 00 c1 3c 80 f2"),
        bytes.fromhex("f0 00 fa 3c 80 f2"),
        bytes.fromhex("f0 00 fb 07 80 f2"),
        bytes.fromhex("f0 00 fc 00 00 00 80 f2"),
        bytes.fromhex("f0 00 fd 80 f2"),
        bytes.fromhex("f0 00 fe 00 80 f2"),
        bytes.fromhex("f0 00 a0 80 c1 3c 64 f2"),
        bytes.fromhex("f0 00 d0 80 3c 64 f2"),
        bytes.fromhex("f0 00 e0 00 80 3c 64 f2"),
        bytes.fromhex("f0 00 f5 80 09 f2"),
        bytes.fromhex("f0 00 f5 30 89 f2"),
    ],
    ids=[
        "invalid-note",
        "invalid-velocity",
        "invalid-poly-pressure",
        "invalid-controller-value",
        "invalid-program",
        "invalid-channel-pressure",
        "invalid-pitch-bend",
        "invalid-tick-delay",
        "invalid-two-byte-gate",
        "invalid-three-byte-gate",
        "invalid-tempo-low-byte",
        "invalid-tempo-high-byte",
    ],
)
def test_invalid_native_event_rejected(native):
    source = (FIXTURES / "reference.syx").read_bytes()

    info = [
        packet for packet in split_sysex(source) if packet[6:9] == bytes([1, 19, 0x7F])
    ]

    malformed = b"".join(
        [
            bulk_mode_on(),
            *build_song_blocks(native, slot=20, track=0),
            *info,
            bulk_mode_off(),
        ]
    )

    with pytest.raises(ValueError):
        export_song_to_midi(malformed, slot=20)
