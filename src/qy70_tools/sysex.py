# SPDX-License-Identifier: GPL-3.0-or-later
# Protocol reference: Doffu's QY70/QY100 Web Console.
# https://qyexplorer.doffu.net/

"""Yamaha QY70 System Exclusive protocol primitives."""


def checksum(data: bytes) -> int:
    """Calculate the Yamaha seven-bit checksum."""
    return (-sum(data)) % 128

def bulk_mode_on() -> bytes:
    """Enable QY70 bulk transfer mode."""
    return bytes.fromhex("F0 43 10 5F 00 00 00 01 F7")


def bulk_mode_off() -> bytes:
    """Disable QY70 bulk transfer mode."""
    return bytes.fromhex("F0 43 10 5F 00 00 00 00 F7")

def pack_7bit(data: bytes) -> bytes:
    """Pack eight-bit data into an MSB-first seven-bit stream."""
    result = bytearray()
    accumulator = 0
    bits = 0

    for byte in data:
        accumulator = (accumulator << 8) | byte
        bits += 8

        while bits >= 7:
            bits -= 7
            result.append((accumulator >> bits) & 0x7F)

        accumulator &= (1 << bits) - 1

    if bits:
        result.append((accumulator << (7 - bits)) & 0x7F)

    return bytes(result)

def unpack_7bit(data: bytes) -> bytes:
    """Unpack an MSB-first seven-bit stream into eight-bit data."""
    result = bytearray()
    accumulator = 0
    bits = 0

    for byte in data:
        accumulator = (accumulator << 7) | (byte & 0x7F)
        bits += 7

        while bits >= 8:
            bits -= 8
            result.append((accumulator >> bits) & 0xFF)

        accumulator &= (1 << bits) - 1

    return bytes(result)

def build_song_block(data: bytes, *, slot: int, track: int) -> bytes:
    """Build a QY70 song data SysEx packet from a native block.

    Adapted from buildSongBlocks() in smf.js.
    Copyright (C) 2026 Doffu.
    """
    if len(data) != 128:
        raise ValueError("Song block must contain exactly 128 bytes")

    if not 1 <= slot <= 20:
        raise ValueError("Song slot must be between 1 and 20")

    if not 0 <= track <= 127:
        raise ValueError("Track address must be between 0 and 127")

    payload = pack_7bit(data)

    count = len(payload)
    byte_count = bytes([
        (count >> 7) & 0x7F,
        count & 0x7F,
    ])

    address = bytes([0x01, slot - 1, track])

    body = byte_count + address + payload

    return (
        bytes.fromhex("F0 43 00 5F")
        + body
        + bytes([checksum(body), 0xF7])
    )


def build_song_blocks(data: bytes, *, slot: int, track: int) -> list[bytes]:
    """Encode native track data as a sequence of QY70 SysEx packets.

    Adapted from buildSongBlocks() in smf.js.
    Copyright (C) 2026 Doffu.
    """
    packets = []

    for offset in range(0, len(data), 128):
        block = data[offset:offset + 128]
        block = block.ljust(128, b"\x00")

        packets.append(
            build_song_block(block, slot=slot, track=track)
        )

    return packets


def split_sysex(data: bytes) -> list[bytes]:
    """Split a clean SysEx stream into individual messages.

    Raise ValueError if the stream contains malformed,
    incomplete or unexpected data.
    """
    packets = []
    start = None

    for offset, byte in enumerate(data):
        if start is None:
            if byte != 0xF0:
                raise ValueError(
                    f"Expected SysEx start at offset {offset}"
                )
            start = offset

        elif byte == 0xF7:
            packets.append(data[start:offset + 1])
            start = None

        elif byte >= 0x80:
            raise ValueError(
                f"Unexpected status byte at offset {offset}"
            )

    if start is not None:
        raise ValueError("Incomplete SysEx packet")

    return packets


def validate_bulk_block(packet: bytes) -> None:
    """Validate the structural integrity of a QY bulk data packet."""
    if len(packet) < 11:
        raise ValueError("Invalid packet length")

    if packet[:4] != bytes.fromhex("F0 43 00 5F"):
        raise ValueError("Invalid bulk packet header")

    if packet[-1] != 0xF7:
        raise ValueError("Missing SysEx terminator")

    if any(byte >= 0x80 for byte in packet[4:-1]):
        raise ValueError("Invalid seven-bit data")

    declared_length = (packet[4] << 7) | packet[5]
    actual_length = len(packet[9:-2])

    if declared_length != actual_length:
        raise ValueError("Bulk payload length mismatch")

    if checksum(packet[4:-2]) != packet[-2]:
        raise ValueError("Invalid bulk packet checksum")
