# SPDX-License-Identifier: GPL-3.0-or-later
import os
import pty
import select
from unittest.mock import Mock

import pytest

from qy70_tools import backup, cli, serial
from qy70_tools.sysex import build_song_block, bulk_mode_off, bulk_mode_on, checksum


def block(kind, slot, track, payload):
    size = len(payload)
    body = bytes([size >> 7, size & 127, kind, slot, track]) + payload
    return bytes.fromhex("F0 43 00 5F") + body + bytes([checksum(body), 0xF7])


@pytest.fixture
def packets():
    return [
        bulk_mode_on(),
        backup.ALL_DUMP_PREFIX,
        build_song_block(bytes(128), slot=20, track=0),
        block(2, 63, 0, bytes(147)),
        block(3, 0, 0, bytes(37)),
        bulk_mode_off(),
    ]


@pytest.fixture
def dump(packets):
    return b"".join(packets)


def test_validate_backup(dump, packets):
    assert backup.validate_backup(dump) == packets


@pytest.mark.parametrize(
    "fault",
    [
        "missing_end",
        "missing_prefix",
        "missing_setup",
        "bad_checksum",
        "wrong_model",
        "song_slot",
        "pattern_slot",
        "stray_byte",
        "nested_on",
    ],
)
def test_invalid_backup(packets, fault):
    if fault == "missing_end":
        packets.pop()
    elif fault == "missing_prefix":
        packets.pop(1)
    elif fault == "missing_setup":
        packets.pop(-2)
    elif fault == "bad_checksum":
        p = bytearray(packets[2])
        p[10] ^= 1
        packets[2] = bytes(p)
    elif fault == "wrong_model":
        packets[2] = block(0x11, 0, 0, bytes(147))
    elif fault == "song_slot":
        packets[2] = block(1, 20, 0, bytes(147))
    elif fault == "pattern_slot":
        packets[3] = block(2, 64, 0, bytes(147))
    elif fault == "stray_byte":
        packets.insert(3, b"\x00")
    elif fault == "nested_on":
        packets.insert(3, bulk_mode_on())
    with pytest.raises(ValueError):
        backup.validate_backup(b"".join(packets))


def test_capture_incremental_realtime(dump):
    c = backup._Capture()
    stream = b"\x00\xf8" + b"\xfe".join(bytes([b]) for b in dump) + b"\xf8"
    for b in stream:
        c.feed(bytes([b]))
    assert c.complete and bytes(c.data) == dump


@pytest.mark.parametrize(
    "stream", [b"\x01", b"\xf0\x90", b"\xf0\x43\xf7", bulk_mode_on() + b"\x00"]
)
def test_capture_rejects_unexpected_data(stream):
    with pytest.raises(ValueError):
        backup._Capture().feed(stream)


def test_capture_pty(dump):
    master, slave = pty.openpty()
    try:

        def ready():
            raw = b"\x00\xf8" + b"\xfe".join(bytes([b]) for b in dump)
            assert os.write(master, raw) == len(raw)

        assert (
            backup.capture_backup(os.ttyname(slave), timeout=1, on_ready=ready) == dump
        )
    finally:
        os.close(master)
        os.close(slave)


def test_capture_timeout_pty():
    master, slave = pty.openpty()
    try:
        with pytest.raises(TimeoutError):
            backup.capture_backup(
                os.ttyname(slave),
                timeout=0.02,
                on_ready=lambda: os.write(master, bulk_mode_on()),
            )
    finally:
        os.close(master)
        os.close(slave)


def test_restore_pty(dump, packets, monkeypatch):
    master, slave = pty.openpty()
    sleeps = []
    monkeypatch.setattr(serial.time, "sleep", sleeps.append)
    try:
        backup.restore_backup(os.ttyname(slave), dump)
        received = bytearray()
        while len(received) < len(dump):
            assert select.select([master], [], [], 1)[0]
            received.extend(os.read(master, 4096))
        assert received == dump
        assert sleeps == [0.1] * len(packets)
    finally:
        os.close(master)
        os.close(slave)


def test_bad_restore_never_opens_port(monkeypatch):
    opening = Mock(side_effect=AssertionError("must not open"))
    monkeypatch.setattr(serial.os, "open", opening)
    with pytest.raises(ValueError):
        backup.restore_backup("/unused", bulk_mode_on())
    opening.assert_not_called()


def test_save_backup_no_overwrite(tmp_path, dump):
    target = tmp_path / "backup.syx"
    backup.save_backup(target, dump)
    assert target.read_bytes() == dump
    with pytest.raises(FileExistsError):
        backup.save_backup(target, dump)
    assert list(tmp_path.iterdir()) == [target]


def test_invalid_backup_not_saved(tmp_path):
    target = tmp_path / "backup.syx"
    with pytest.raises(ValueError):
        backup.save_backup(target, b"bad")
    assert not target.exists()


def test_cli_backup(tmp_path, dump, monkeypatch):
    capture = Mock(return_value=dump)
    monkeypatch.setattr(cli, "capture_backup", capture)
    target = tmp_path / "backup.syx"
    assert cli.main(["backup", str(target), "--port", "/unused"]) == 0
    assert target.read_bytes() == dump
    assert capture.call_count == 1
    assert cli.main(["backup", str(target), "--port", "/unused"]) == 1
    assert capture.call_count == 1


def test_cli_timeout_leaves_no_file(tmp_path, monkeypatch):
    monkeypatch.setattr(
        cli, "capture_backup", Mock(side_effect=TimeoutError("incomplete"))
    )
    target = tmp_path / "backup.syx"
    assert cli.main(["backup", str(target), "--port", "/unused"]) == 1
    assert not target.exists()


def test_cli_restore_requires_write(tmp_path, dump, monkeypatch):
    target = tmp_path / "backup.syx"
    target.write_bytes(dump)
    sender = Mock()
    monkeypatch.setattr(cli, "restore_backup", sender)
    with pytest.raises(SystemExit) as exc:
        cli.main(["restore", str(target), "--port", "/unused"])
    assert exc.value.code == 2
    sender.assert_not_called()
    assert cli.main(["restore", str(target), "--port", "/unused", "--write"]) == 0
    sender.assert_called_once_with("/unused", dump)


def test_cli_verify_offline(tmp_path, dump, monkeypatch):
    target = tmp_path / "backup.syx"
    target.write_bytes(dump)
    sender = Mock()
    monkeypatch.setattr(cli, "restore_backup", sender)
    assert cli.main(["verify", str(target)]) == 0
    sender.assert_not_called()
