# SPDX-License-Identifier: GPL-3.0-or-later
import os
import pty
import select
import termios
from unittest.mock import Mock

import pytest

from qy70_tools import cli, serial
from qy70_tools.codec import convert_midi_to_song
from qy70_tools.sysex import build_song_block

# Format 0, 480 PPQN, middle C for one beat.
MIDI = bytes.fromhex(
    "4d546864 00000006 0000 0001 01e0 "
    "4d54726b 0000000d 00 90 3c 64 83 60 80 3c 00 00 ff 2f 00"
)


@pytest.fixture
def song():
    return convert_midi_to_song(MIDI, slot=20)


@pytest.fixture
def midi_file(tmp_path):
    path = tmp_path / "input.mid"
    path.write_bytes(MIDI)
    return path


def test_validate_transfer(song):
    serial.validate_song_transfer(song.messages, slot=20)


def test_reject_wrong_slot(song):
    with pytest.raises(ValueError, match="destination"):
        serial.validate_song_transfer(song.messages, slot=19)


def test_reject_incomplete_transfer(song):
    with pytest.raises(ValueError, match="framing"):
        serial.validate_song_transfer(song.messages[:-1], slot=20)


def test_reject_missing_info(song):
    with pytest.raises(ValueError, match="information"):
        serial.validate_song_transfer(song.messages[:-2] + song.messages[-1:], slot=20)


def test_reject_unsupported_track(song):
    block = build_song_block(bytes(128), slot=20, track=0x42)
    with pytest.raises(ValueError, match="track"):
        serial.validate_song_transfer(
            song.messages[:1] + (block,) + song.messages[1:], slot=20
        )


def test_invalid_transfer_does_not_open_port(song, monkeypatch):
    opening = Mock(side_effect=AssertionError("must not open"))
    monkeypatch.setattr(serial.os, "open", opening)
    with pytest.raises(ValueError):
        serial.send_song("/unused", song.messages, slot=1)
    opening.assert_not_called()


def test_write_all_handles_short_writes(monkeypatch):
    received = bytearray()

    def partial(fd, data):
        received.extend(data[:2])
        return min(2, len(data))

    monkeypatch.setattr(serial.os, "write", partial)
    serial._write_all(0, b"abcde")
    assert received == b"abcde"


def test_write_all_no_progress(monkeypatch):
    monkeypatch.setattr(serial.os, "write", lambda fd, data: 0)
    with pytest.raises(OSError, match="no progress"):
        serial._write_all(0, b"a")


def test_serial_pty_exact_bytes_and_pacing(song, monkeypatch):
    master, slave = pty.openpty()
    sleeps = []
    monkeypatch.setattr(serial.time, "sleep", sleeps.append)
    try:
        serial.send_song(os.ttyname(slave), song.messages, slot=20)
        actual = bytearray()
        while len(actual) < len(song.data):
            assert select.select([master], [], [], 1)[0], "PTY receive timed out"
            actual.extend(os.read(master, 4096))
        assert actual == song.data
        assert sleeps == [0.1] * len(song.messages)
        attrs = termios.tcgetattr(slave)
        assert attrs[4:6] == [termios.B38400] * 2
        assert attrs[0] == attrs[1] == attrs[3] == 0
        assert attrs[2] & termios.CSIZE == termios.CS8
        assert not attrs[2] & (termios.PARENB | termios.CSTOPB | termios.CRTSCTS)
    finally:
        os.close(master)
        os.close(slave)


def test_convert_is_offline(song, midi_file, tmp_path, monkeypatch):
    sender = Mock(side_effect=AssertionError("must not send"))
    monkeypatch.setattr(cli, "send_song", sender)
    output = tmp_path / "song.syx"
    assert cli.main(["convert", str(midi_file), str(output), "--slot", "20"]) == 0
    assert output.read_bytes() == song.data
    sender.assert_not_called()


def test_convert_does_not_overwrite(midi_file, tmp_path):
    output = tmp_path / "song.syx"
    output.write_bytes(b"keep")
    assert cli.main(["convert", str(midi_file), str(output), "--slot", "20"]) == 1
    assert output.read_bytes() == b"keep"


def test_import_requires_explicit_write(midi_file, monkeypatch):
    sender = Mock()
    monkeypatch.setattr(cli, "send_song", sender)
    with pytest.raises(SystemExit) as exc:
        cli.main(["import", str(midi_file), "--slot", "20", "--port", "/unused"])
    assert exc.value.code == 2
    sender.assert_not_called()


def test_import_passes_exact_packets(song, midi_file, monkeypatch):
    sender = Mock()
    monkeypatch.setattr(cli, "send_song", sender)
    assert (
        cli.main(
            ["import", str(midi_file), "--slot", "20", "--port", "/unused", "--write"]
        )
        == 0
    )
    sender.assert_called_once_with("/unused", song.messages, slot=20)


def test_import_reports_failure(midi_file, monkeypatch, capsys):
    monkeypatch.setattr(cli, "send_song", Mock(side_effect=OSError("failed")))
    assert (
        cli.main(
            ["import", str(midi_file), "--slot", "20", "--port", "/unused", "--write"]
        )
        == 1
    )
    captured = capsys.readouterr()
    assert "Transmission complete" not in captured.out
    assert "failed" in captured.err


def test_import_rejects_non_tty(midi_file, tmp_path, capsys):
    port = tmp_path / "not-tty"
    port.write_bytes(b"untouched")
    assert (
        cli.main(
            ["import", str(midi_file), "--slot", "20", "--port", str(port), "--write"]
        )
        == 1
    )
    assert port.read_bytes() == b"untouched"
    assert "Error:" in capsys.readouterr().err
