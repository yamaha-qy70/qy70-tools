# SPDX-License-Identifier: GPL-3.0-or-later
"""Capture and restore QY70 All Bulk Dump files over POSIX serial."""

import math
import os
import select
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

from . import serial
from .sysex import bulk_mode_off, bulk_mode_on, split_sysex, validate_bulk_block

# Observed immediately after Bulk Mode ON in both verified All dumps.
ALL_DUMP_PREFIX = bytes.fromhex("F0 43 10 5F 08 02 00 00 F7")


def validate_backup(data: bytes) -> list[bytes]:
    """Check the observed All dump envelope and every QY70 data block.

    This is structural validation, not proof that the device sent every
    intended block. The protocol has no aggregate checksum or block count
    in the observed envelope.
    """
    packets = split_sysex(data)
    if (
        len(packets) < 4
        or packets[0] != bulk_mode_on()
        or packets[1] != ALL_DUMP_PREFIX
        or packets[-1] != bulk_mode_off()
    ):
        raise ValueError("Missing expected QY70 All Bulk Dump framing")
    has_setup = False
    for packet in packets[2:-1]:
        validate_bulk_block(packet)
        kind, slot, _track = packet[6:9]
        if kind not in (1, 2, 3):
            raise ValueError("Unsupported backup block type or model (expected QY70)")
        if kind == 1 and slot >= 20 or kind == 2 and slot >= 64:
            raise ValueError("Invalid backup song/pattern slot")
        if kind == 3:
            has_setup = True
    if not has_setup:
        raise ValueError("All Bulk Dump is missing setup data")
    return packets


class _Capture:
    """Incrementally remove observed realtime bytes and frame a full dump."""

    def __init__(self) -> None:
        self.data = bytearray()
        self.packet = bytearray()
        self.started = False
        self.leading_zero = False
        self.complete = False

    def feed(self, chunk: bytes) -> bool:
        for byte in chunk:
            if byte in (0xF8, 0xFE):
                continue
            if self.complete:
                # The dump ended; later live MIDI traffic is not part of it.
                break
            if not self.packet:
                if not self.started and byte == 0 and not self.leading_zero:
                    self.leading_zero = True
                    continue
                if byte != 0xF0:
                    raise ValueError("Unexpected serial byte outside SysEx packet")
                self.packet.append(byte)
            elif byte == 0xF7:
                self.packet.append(byte)
                message = bytes(self.packet)
                if not self.started:
                    if message != bulk_mode_on():
                        raise ValueError("Expected QY70 Bulk Mode ON")
                    self.started = True
                elif message == bulk_mode_on():
                    raise ValueError("Unexpected second Bulk Mode ON")
                self.data.extend(message)
                self.packet.clear()
                if message == bulk_mode_off():
                    self.complete = True
            elif byte < 0x80:
                self.packet.append(byte)
            else:
                raise ValueError("Unexpected status byte inside serial SysEx packet")
        return self.complete


def capture_backup(
    port: str | os.PathLike[str],
    *,
    timeout: float = 120,
    on_ready: Callable[[], None] | None = None,
) -> bytes:
    """Listen for a manually initiated All Bulk Dump, until its OFF marker."""
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("Timeout must be a finite positive number")
    capture = _Capture()
    fd = os.open(port, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
    try:
        serial._configure(fd)
        # Discard traffic queued before we ask the operator to start the dump.
        serial.termios.tcflush(fd, serial.termios.TCIFLUSH)
        deadline = time.monotonic() + timeout
        if on_ready is not None:
            on_ready()
        while not capture.complete:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([fd], [], [], remaining)[0]:
                raise TimeoutError("Timed out waiting for complete All Bulk Dump")
            try:
                chunk = os.read(fd, 4096)
            except BlockingIOError:
                continue
            if not chunk:
                raise OSError("Serial port closed during backup")
            capture.feed(chunk)
    finally:
        os.close(fd)
    data = bytes(capture.data)
    validate_backup(data)
    return data


def save_backup(path: Path, data: bytes) -> None:
    """Publish a validated backup atomically, without overwriting a file."""
    validate_backup(data)
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=path.parent, prefix=".qy70-", delete=False
        ) as temp:
            temp_path = Path(temp.name)
            temp.write(data)
            temp.flush()
            os.fsync(temp.fileno())
        os.link(temp_path, path)  # Atomic no-clobber publication on Linux.
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


def restore_backup(port: str | os.PathLike[str], data: bytes) -> None:
    """Validate the entire clean backup before opening the serial port."""
    packets = validate_backup(data)
    serial._send_packets(port, packets)
