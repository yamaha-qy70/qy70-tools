# SPDX-License-Identifier: GPL-3.0-or-later
"""POSIX transport for the QY70 TO HOST interface in PC-2 mode."""

import os
import termios
import time
from collections.abc import Sequence

from .sysex import bulk_mode_off, bulk_mode_on, validate_bulk_block

PACKET_DELAY = 0.1  # Hardware-tested conservative interval, not protocol minimum.


def _configure(fd: int) -> None:
    """Configure a dedicated serial device for raw 38400 baud, 8N1."""
    attrs = termios.tcgetattr(fd)
    attrs[0] = 0  # No input translation or software flow control.
    attrs[1] = 0  # No output processing.
    attrs[2] &= ~(
        termios.CSIZE
        | termios.PARENB
        | termios.PARODD
        | termios.CSTOPB
        | termios.CRTSCTS
        | termios.HUPCL
    )
    attrs[2] |= termios.CS8 | termios.CREAD | termios.CLOCAL
    attrs[3] = 0  # No canonical input, echo, or terminal signals.
    attrs[4] = attrs[5] = termios.B38400
    attrs[6][termios.VMIN] = 1
    attrs[6][termios.VTIME] = 0
    termios.tcsetattr(fd, termios.TCSANOW, attrs)


def _write_all(fd: int, data: bytes) -> None:
    remaining = memoryview(data)
    while remaining:
        written = os.write(fd, remaining)
        if written <= 0:
            raise OSError("Serial write made no progress")
        remaining = remaining[written:]


def validate_song_transfer(messages: Sequence[bytes], *, slot: int) -> None:
    """Reject anything other than a framed, single-slot QY70 song transfer."""
    if not 1 <= slot <= 20:
        raise ValueError("Song slot must be between 1 and 20")
    if (
        len(messages) < 8
        or messages[0] != bulk_mode_on()
        or messages[-1] != bulk_mode_off()
    ):
        raise ValueError("Missing or invalid bulk mode framing")
    info_count = 0
    for packet in messages[1:-1]:
        validate_bulk_block(packet)
        if len(packet) != 158 or packet[6:8] != bytes([1, slot - 1]):
            raise ValueError("Invalid QY70 song block size, model, or destination slot")
        track = packet[8]
        if track not in (*range(16), 0x1B, 0x1C, 0x7F):
            raise ValueError("Unsupported song track address")
        if track == 0x7F:
            info_count += 1
        elif info_count:
            raise ValueError("Song information must follow musical tracks")
    if info_count != 6:
        raise ValueError("Expected six song information blocks")


def send_song(
    port: str | os.PathLike[str], messages: Sequence[bytes], *, slot: int
) -> None:
    """Validate before opening the port, then send and drain each packet.

    No acknowledgement or readback is attempted. The serial configuration
    is left in PC-2-compatible mode. A failed transfer may be partial.
    """
    packets = tuple(messages)
    validate_song_transfer(packets, slot=slot)
    _send_packets(port, packets)


def _send_packets(port: str | os.PathLike[str], packets: Sequence[bytes]) -> None:
    """Send packets already validated by the calling operation."""
    fd = os.open(port, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
    try:
        _configure(fd)
        os.set_blocking(fd, True)
        for packet in packets:
            _write_all(fd, packet)
            termios.tcdrain(fd)
            time.sleep(PACKET_DELAY)
    finally:
        os.close(fd)
