import pytest

from hypothesis import given
from hypothesis import strategies as st

from qy70_tools.sysex import checksum
from qy70_tools.sysex import bulk_mode_on, bulk_mode_off
from qy70_tools.sysex import pack_7bit
from qy70_tools.sysex import unpack_7bit
from qy70_tools.sysex import build_song_blocks
from qy70_tools.sysex import split_sysex
from qy70_tools.sysex import validate_bulk_block


def test_empty_checksum():
    assert checksum(b"") == 0


def test_known_checksum():
    assert checksum(bytes.fromhex("01 13 01 13 00")) == 0x58


def test_checksum_boundary():
    assert checksum(bytes([127])) == 1
    assert checksum(bytes([127, 1])) == 0


@given(st.binary())
def test_checksum_range(data):
    assert 0 <= checksum(data) <= 127


@given(st.binary())
def test_checksum_invariant(data):
    assert (sum(data) + checksum(data)) % 128 == 0


def test_bulk_mode_on():
    assert bulk_mode_on() == bytes.fromhex(
        "F0 43 10 5F 00 00 00 01 F7"
    )


def test_bulk_mode_off():
    assert bulk_mode_off() == bytes.fromhex(
        "F0 43 10 5F 00 00 00 00 F7"
    )


def test_pack_empty():
    assert pack_7bit(b"") == b""


def test_pack_single_byte():
    assert pack_7bit(b"\xff") == b"\x7f\x40"


def test_pack_full_group():
    assert pack_7bit(b"\xff" * 7) == b"\x7f" * 8


def test_pack_qy70_block():
    assert pack_7bit(bytes(128)) == bytes(147)


@given(st.binary())
def test_pack_length(data):
    assert len(pack_7bit(data)) == (len(data) * 8 + 6) // 7


@given(st.binary())
def test_pack_midi_safe(data):
    assert all(b < 128 for b in pack_7bit(data))


def test_unpack_empty():
    assert unpack_7bit(b"") == b""


def test_unpack_single_byte():
    assert unpack_7bit(b"\x7f\x40") == b"\xff"


def test_unpack_full_group():
    assert unpack_7bit(b"\x7f" * 8) == b"\xff" * 7


def test_unpack_qy70_block():
    assert unpack_7bit(bytes(147)) == bytes(128)


@given(st.binary())
def test_pack_unpack_roundtrip(data):
    assert unpack_7bit(pack_7bit(data)) == data


from pathlib import Path
from qy70_tools.sysex import build_song_block


def test_build_empty_song_block():
    packet = build_song_block(
        bytes(128), slot=20, track=0
    )

    expected = (
        bytes.fromhex("F0 43 00 5F 01 13 01 13 00")
        + bytes(147)
        + bytes.fromhex("58 F7")
    )

    assert packet == expected


def test_build_song_block_against_reference():
    reference = (
        Path(__file__).parent / "fixtures" / "reference.syx"
    ).read_bytes()

    # Skip the nine-byte Bulk Mode ON message.
    expected = reference[9:167]

    native_data = unpack_7bit(expected[9:-2])

    actual = build_song_block(
        native_data,
        slot=20,
        track=expected[8],
    )

    assert actual == expected


@pytest.mark.parametrize("size", [0, 127, 129])
def test_build_song_block_invalid_size(size):
    with pytest.raises(ValueError):
        build_song_block(bytes(size), slot=1, track=0)


@pytest.mark.parametrize("slot", [0, 21])
def test_build_song_block_invalid_slot(slot):
    with pytest.raises(ValueError):
        build_song_block(bytes(128), slot=slot, track=0)


@pytest.mark.parametrize("track", [-1, 128])
def test_build_song_block_invalid_track(track):
    with pytest.raises(ValueError):
        build_song_block(bytes(128), slot=1, track=track)


def test_build_song_blocks_empty():
    assert build_song_blocks(
        b"", slot=1, track=0
    ) == []


def test_build_song_blocks_exact():
    data = bytes(range(128))

    assert build_song_blocks(data, slot=1, track=0) == [
        build_song_block(data, slot=1, track=0)
    ]


def test_build_song_blocks_partial():
    first = bytes(range(128))
    last = b"\xff"

    packets = build_song_blocks(
        first + last, slot=20, track=9
    )

    assert packets == [
        build_song_block(first, slot=20, track=9),
        build_song_block(
            last + bytes(127), slot=20, track=9
        ),
    ]

def test_split_sysex_empty():
    assert split_sysex(b"") == []


def test_split_sysex_single():
    packet = bulk_mode_on()
    assert split_sysex(packet) == [packet]


def test_split_sysex_multiple():
    packets = [
        bulk_mode_on(),
        build_song_block(bytes(128), slot=1, track=0),
        bulk_mode_off(),
    ]

    assert split_sysex(b"".join(packets)) == packets


def test_split_sysex_reference():
    data = (
        Path(__file__).parent / "fixtures" / "reference.syx"
    ).read_bytes()

    packets = split_sysex(data)

    assert len(packets) == 44
    assert b"".join(packets) == data


@pytest.mark.parametrize("data", [
    b"\x00\xf0\x43\xf7",
    b"\xf0\x43",
    b"\xf0\x43\xf0\x43\xf7",
    b"\xf0\x90\xf7",
    b"\xf7",
])

def test_split_sysex_malformed(data):
    with pytest.raises(ValueError):
        split_sysex(data)


def test_validate_bulk_block_valid():
    packet = build_song_block(bytes(128), slot=1, track=0)

    validate_bulk_block(packet)


def test_validate_bulk_block_checksum():
    packet = bytearray(
        build_song_block(bytes(128), slot=1, track=0)
    )
    packet[10] ^= 1

    with pytest.raises(ValueError, match="checksum"):
        validate_bulk_block(bytes(packet))


def test_validate_bulk_block_length():
    packet = build_song_block(bytes(128), slot=1, track=0)
    truncated = packet[:-3] + packet[-2:]

    with pytest.raises(ValueError, match="length"):
        validate_bulk_block(truncated)


def test_validate_bulk_block_header():
    packet = bytearray(
        build_song_block(bytes(128), slot=1, track=0)
    )
    packet[3] = 0x4C

    with pytest.raises(ValueError, match="header"):
        validate_bulk_block(bytes(packet))


def test_validate_bulk_block_reference():
    data = (
        Path(__file__).parent / "fixtures" / "reference.syx"
    ).read_bytes()

    packets = split_sysex(data)

    for packet in packets[1:-1]:
        validate_bulk_block(packet)
