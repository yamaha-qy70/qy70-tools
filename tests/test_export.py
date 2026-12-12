"""Offline regression tests for QY70 song export."""

import hashlib
import os
from pathlib import Path
from unittest.mock import Mock

import pytest

from qy70_tools import cli, serial
from qy70_tools.backup import ALL_DUMP_PREFIX, validate_backup
from qy70_tools.decoder import export_song_to_midi
from qy70_tools.smf import Event, parse_smf
from qy70_tools.sysex import (
    build_song_blocks,
    bulk_mode_off,
    bulk_mode_on,
    checksum,
    split_sysex,
    unpack_7bit,
)

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def reference_syx():
    return (FIXTURES / "reference.syx").read_bytes()


@pytest.fixture
def song_info(reference_syx):
    return [
        packet
        for packet in split_sysex(reference_syx)
        if packet[6:9] == bytes([1, 19, 0x7F])
    ]


def song_transfer(*packets):
    return b"".join([bulk_mode_on(), *packets, bulk_mode_off()])


def bulk_block(kind, slot, track, payload):
    size = len(payload)
    body = bytes([size >> 7, size & 127, kind, slot, track]) + payload
    return bytes.fromhex("f0 43 00 5f") + body + bytes([checksum(body), 0xF7])


@pytest.fixture
def all_dump(reference_syx, song_info):
    other_song = [bulk_block(1, 0, 0x7F, packet[9:-2]) for packet in song_info]
    return song_transfer(
        ALL_DUMP_PREFIX,
        *other_song,
        *split_sysex(reference_syx)[1:-1],
        bulk_block(2, 63, 0, bytes(147)),
        bulk_block(3, 0, 0, bytes(37)),
    )


def test_golden_midi_export(reference_syx):
    expected = (FIXTURES / "reference-export.mid").read_bytes()

    assert hashlib.sha256(expected).hexdigest() == (
        "367aec794acd0d90bda36091719430edafc08e75aae2acc37aa019b6f90c81db"
    )

    result = export_song_to_midi(reference_syx, slot=20)

    assert result == expected


def test_export_from_all_dump(all_dump):
    assert validate_backup(all_dump)
    assert (
        export_song_to_midi(all_dump, slot=20)
        == (FIXTURES / "reference-export.mid").read_bytes()
    )

    # Slot 1 has song information only, so no tracks from slot 20 leak in.
    events = parse_smf(export_song_to_midi(all_dump, slot=1))
    assert [event.meta_type for event in events] == [0x03, 0x51, 0x58, 0x2F]


@pytest.mark.parametrize("slot", [0, 21])
def test_export_rejects_out_of_range_slot(reference_syx, slot):
    with pytest.raises(ValueError, match="between 1 and 20"):
        export_song_to_midi(reference_syx, slot=slot)


def test_export_rejects_missing_song_slot(all_dump):
    with pytest.raises(ValueError, match="song information for slot 19"):
        export_song_to_midi(all_dump, slot=19)


def test_export_rejects_wrong_single_song_slot(reference_syx):
    with pytest.raises(ValueError, match="transfer does not match song slot 19"):
        export_song_to_midi(reference_syx, slot=19)


def test_export_rejects_incomplete_song_info(song_info):
    with pytest.raises(ValueError, match="incomplete song information for slot 20"):
        export_song_to_midi(song_transfer(*song_info[:-1]), slot=20)


@pytest.mark.parametrize(
    ("kind", "number", "size", "message"),
    [
        (0x11, 19, 147, "block type or model"),
        (4, 19, 147, "block type or model"),
        (2, 19, 147, "block type or model"),
        (1, 20, 147, "Invalid song block slot"),
        (1, 0, 147, "transfer does not match song slot 20"),
        (1, 19, 146, "Invalid native block size"),
        (1, 19, 148, "Invalid native block size"),
    ],
)
def test_export_rejects_invalid_song_block(kind, number, size, message, song_info):
    packet = bulk_block(kind, number, 0, bytes(size))
    with pytest.raises(ValueError, match=message):
        export_song_to_midi(song_transfer(*song_info, packet), slot=20)


@pytest.mark.parametrize(
    ("packet", "message"),
    [
        (bulk_block(2, 64, 0, bytes(147)), "Invalid backup song/pattern slot"),
        (bulk_block(0x11, 0, 0, bytes(147)), "Unsupported backup block type or model"),
        (ALL_DUMP_PREFIX, "Invalid packet length"),
    ],
)
def test_export_validates_all_dump_packets(all_dump, packet, message):
    source = all_dump[: -len(bulk_mode_off())] + packet + bulk_mode_off()

    with pytest.raises(ValueError, match=message):
        export_song_to_midi(source, slot=20)


def test_export_rejects_all_dump_without_setup(song_info):
    with pytest.raises(ValueError, match="missing setup data"):
        export_song_to_midi(song_transfer(ALL_DUMP_PREFIX, *song_info), slot=20)


def test_export_rejects_misplaced_all_dump_prefix(song_info):
    with pytest.raises(ValueError, match="Invalid packet length"):
        export_song_to_midi(song_transfer(*song_info, ALL_DUMP_PREFIX), slot=20)


@pytest.mark.parametrize(
    ("bad_bytes", "message"),
    [
        (b"", "bulk framing"),
        (b"\xf0", "Incomplete SysEx packet"),
        (b"\x00", "Expected SysEx start"),
    ],
)
def test_export_rejects_bad_framing(song_info, bad_bytes, message):
    with pytest.raises(ValueError, match=message):
        export_song_to_midi(bulk_mode_on() + b"".join(song_info) + bad_bytes, slot=20)


def test_export_rejects_bad_checksum(song_info):
    packet = song_info[0]
    bad_checksum = packet[:-2] + bytes([packet[-2] ^ 1, 0xF7])

    with pytest.raises(ValueError, match="checksum"):
        export_song_to_midi(song_transfer(bad_checksum, *song_info[1:]), slot=20)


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
        bytes.fromhex("f0 00 fc 01 80 00 00 f2"),
        bytes.fromhex("f0 00 fc 01 00 80 00 f2"),
        bytes.fromhex("f0 00 f3 20 80 00 00 00 f2"),
        bytes.fromhex("f0 00 f3 21 00 80 00 00 f2"),
        bytes.fromhex("f0 00 f3 21 00 00 00 80 f2"),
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
        "invalid-bank-msb",
        "invalid-bank-lsb",
        "invalid-rpn-lsb",
        "invalid-nrpn-msb",
        "invalid-nrpn-data-entry",
    ],
)
def test_invalid_native_event_rejected(native, song_info):
    malformed = song_transfer(*build_song_blocks(native, slot=20, track=0), *song_info)

    with pytest.raises(ValueError):
        export_song_to_midi(malformed, slot=20)


@pytest.mark.parametrize(
    "native",
    ["f0 00 c0 80 f7 1c f2", "f0 00 f7 9c f2"],
    ids=["invalid-measure-delay", "invalid-signature-byte"],
)
def test_invalid_signature_event_rejected(native, song_info):
    malformed = song_transfer(
        *build_song_blocks(bytes.fromhex(native), slot=20, track=0x1C), *song_info
    )

    with pytest.raises(ValueError, match="time signature"):
        export_song_to_midi(malformed, slot=20)


def test_invalid_info_signature_rejected(song_info):
    info = bytearray(b"".join(unpack_7bit(packet[9:-2]) for packet in song_info))
    info[0x19] |= 0x80
    malformed = song_transfer(*build_song_blocks(info, slot=20, track=0x7F))

    with pytest.raises(ValueError, match="time signature"):
        export_song_to_midi(malformed, slot=20)


def test_time_signatures_use_the_preceding_meter_for_measure_delays(song_info):
    signatures = bytes.fromhex("f0 80 f7 14 c0 02 f7 32 f2")  # 3/4, then 7/8.
    source = song_transfer(
        *build_song_blocks(signatures, slot=20, track=0x1C), *song_info
    )

    events = parse_smf(export_song_to_midi(source, slot=20))

    assert [event for event in events if event.meta_type == 0x58] == [
        Event(0, "meta", bytes([3, 2, 24, 8]), 0x58),
        Event(2880, "meta", bytes([7, 3, 24, 8]), 0x58),
    ]


def test_initial_meter_falls_back_to_info_when_track_has_no_events(song_info):
    info = bytearray(b"".join(unpack_7bit(packet[9:-2]) for packet in song_info))
    info[0x19] = 0x2A  # 6/8
    source = song_transfer(
        *build_song_blocks(bytes.fromhex("f0 00 f2"), slot=20, track=0x1C),
        *build_song_blocks(info, slot=20, track=0x7F),
    )

    events = parse_smf(export_song_to_midi(source, slot=20))

    assert [event for event in events if event.meta_type == 0x58] == [
        Event(0, "meta", bytes([6, 3, 24, 8]), 0x58)
    ]


@pytest.mark.parametrize(
    ("initial_event", "initial_tempo"),
    [("", "07 a1 20"), ("f5 20 06", "0b 71 b0")],
    ids=["info-tempo-fallback", "tick-zero-tempo-overrides-info"],
)
def test_tempo_change(song_info, initial_event, initial_tempo):
    # Change to 150 BPM at tick 480, preceded by the info tempo or 80 BPM.
    native = bytes.fromhex(f"f0 00 {initial_event} a3 60 f5 5c 0b f2")
    source = song_transfer(*build_song_blocks(native, slot=20, track=0x1B), *song_info)

    events = parse_smf(export_song_to_midi(source, slot=20))

    assert [event for event in events if event.meta_type == 0x51] == [
        Event(0, "meta", bytes.fromhex(initial_tempo), 0x51),
        Event(480, "meta", bytes.fromhex("06 1a 80"), 0x51),
    ]


@pytest.mark.parametrize("native", ["c1 3c 64", "fb 07 40", "f6 7e f7"])
def test_tempo_track_rejects_musical_events(native, song_info):
    source = song_transfer(
        *build_song_blocks(bytes.fromhex(f"f0 00 {native} f2"), slot=20, track=0x1B),
        *song_info,
    )

    with pytest.raises(ValueError, match="tempo track opcode"):
        export_song_to_midi(source, slot=20)


def test_signature_track_rejects_musical_events(song_info):
    source = song_transfer(
        *build_song_blocks(bytes.fromhex("f0 00 fb 07 40 f2"), slot=20, track=0x1C),
        *song_info,
    )

    with pytest.raises(ValueError, match="Unknown time signature opcode"):
        export_song_to_midi(source, slot=20)


def test_embedded_sysex_is_exported_at_its_event_tick(song_info):
    native = bytes.fromhex("f0 00 85 f6 7e 7f 09 01 f7 f2")
    source = song_transfer(*build_song_blocks(native, slot=20, track=0), *song_info)

    events = parse_smf(export_song_to_midi(source, slot=20))

    assert [event for event in events if event.kind == "sysex"] == [
        Event(5, "sysex", bytes.fromhex("7e 7f 09 01 f7"))
    ]


@pytest.mark.parametrize(
    ("native", "message"),
    [
        ("f0 00 f6 7e 7f 09 01 f2", "Unterminated embedded SysEx"),
        ("f0 00 f6 7e f0 7f f7 f2", "Invalid embedded SysEx data"),
        ("f0 00 f6 7e f8 7f f7 f2", "Invalid embedded SysEx data"),
        ("f0 00 f6 7e f2 f7", "Invalid embedded SysEx data"),
    ],
)
def test_invalid_embedded_sysex_rejected(native, message, song_info):
    source = song_transfer(
        *build_song_blocks(bytes.fromhex(native), slot=20, track=0), *song_info
    )

    with pytest.raises(ValueError, match=message):
        export_song_to_midi(source, slot=20)


def test_note_lengths_and_repeated_pitch_order_across_channels(song_info):
    melody = bytes.fromhex("f0 00 cf 3c 64 8f c0 3c 40 d1 00 3c 30 f2")
    drums = bytes.fromhex("f0 00 e0 10 00 24 5a f2")
    source = song_transfer(
        *build_song_blocks(drums, slot=20, track=9),
        *build_song_blocks(melody, slot=20, track=0),
        *song_info,
    )

    events = parse_smf(export_song_to_midi(source, slot=20))

    assert [
        (event.tick, event.data.hex(" ")) for event in events if event.kind == "chan"
    ] == [
        (0, "90 3c 64"),
        (0, "99 24 5a"),
        (15, "80 3c 40"),
        (15, "90 3c 40"),
        (15, "80 3c 40"),
        (15, "90 3c 30"),
        (143, "80 3c 40"),
        (2048, "89 24 40"),
    ]


def test_channel_events_preserve_data_and_source_order(song_info):
    native = bytes.fromhex(
        "f0 00 fb 07 60 fc 01 01 02 04 fc 00 00 00 05 "
        "f3 20 02 01 00 0c f3 21 05 18 00 40 f3 00 7f 7f 00 00 "
        "fa 3e 02 fd 30 fe 00 40 f2"
    )
    source = song_transfer(*build_song_blocks(native, slot=20, track=2), *song_info)

    events = parse_smf(export_song_to_midi(source, slot=20))

    assert [event.data.hex(" ") for event in events if event.kind == "chan"] == [
        "b2 07 60",
        "b2 00 01",
        "b2 20 02",
        "c2 04",
        "c2 05",
        "b2 65 01",
        "b2 64 02",
        "b2 06 0c",
        "b2 63 18",
        "b2 62 05",
        "b2 06 40",
        "b2 65 7f",
        "b2 64 7f",
        "a2 3e 02",
        "d2 30",
        "e2 00 40",
    ]


def test_track_event_can_span_interleaved_blocks_and_padding_is_ignored(song_info):
    native = b"\x80" * 127 + bytes.fromhex("c1 3c 64 f2 f1")
    first, second = build_song_blocks(native, slot=20, track=0)
    source = song_transfer(first, song_info[0], second, *song_info[1:])

    events = parse_smf(export_song_to_midi(source, slot=20))

    assert [event for event in events if event.kind == "chan"] == [
        Event(0, "chan", bytes.fromhex("90 3c 64")),
        Event(1, "chan", bytes.fromhex("80 3c 40")),
    ]


@pytest.mark.parametrize(
    ("native", "message"),
    [
        (b"\x00\xf2", "Unknown native track opcode"),
        (b"\x80" * 128, "Missing native end-of-track marker"),
        (b"\x80" * 127 + b"\xf3", "Truncated native event"),
        (bytes.fromhex("f5 79 01 f2"), "Invalid native tempo"),
    ],
)
def test_incomplete_or_unsupported_native_track_rejected(native, message, song_info):
    source = song_transfer(*build_song_blocks(native, slot=20, track=0), *song_info)

    with pytest.raises(ValueError, match=message):
        export_song_to_midi(source, slot=20)


@pytest.mark.parametrize("dump", ["reference_syx", "all_dump"], ids=["song", "all"])
def test_cli_export_matches_golden_offline(
    dump, request, tmp_path, monkeypatch, capsys
):
    hardware_io = Mock(side_effect=AssertionError("unexpected hardware I/O"))
    for operation in ("send_song", "capture_backup", "restore_backup"):
        monkeypatch.setattr(cli, operation, hardware_io)
    monkeypatch.setattr(serial, "_configure", hardware_io)
    source = tmp_path / "input.syx"
    original = request.getfixturevalue(dump)
    source.write_bytes(original)
    output = tmp_path / "song.mid"

    assert cli.main(["export", str(source), str(output), "--slot", "20"]) == 0

    midi = output.read_bytes()
    assert midi == (FIXTURES / "reference-export.mid").read_bytes()
    assert source.read_bytes() == original
    hardware_io.assert_not_called()
    captured = capsys.readouterr()
    assert "song 20" in captured.out
    assert str(output) in captured.out
    assert f"{len(midi)} bytes" in captured.out
    assert f"SHA-256 {hashlib.sha256(midi).hexdigest()}" in captured.out
    assert captured.err == ""


@pytest.mark.parametrize("existing", ["file", "dangling-symlink"])
def test_cli_export_does_not_overwrite(existing, tmp_path, capsys):
    output = tmp_path / "song.mid"
    if existing == "file":
        output.write_bytes(b"keep")
    else:
        output.symlink_to(tmp_path / "missing")

    assert (
        cli.main(
            ["export", str(FIXTURES / "reference.syx"), str(output), "--slot", "20"]
        )
        == 1
    )

    assert list(tmp_path.iterdir()) == [output]
    if existing == "file":
        assert output.read_bytes() == b"keep"
    else:
        assert output.is_symlink()
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Error:" in captured.err


@pytest.mark.parametrize(
    ("case", "slot", "message"),
    [
        ("malformed", "20", "Expected SysEx start"),
        ("absent-slot", "19", "song information for slot 19"),
        ("missing-file", "20", "input.syx"),
    ],
)
def test_cli_export_reports_invalid_input(
    case, slot, message, all_dump, tmp_path, capsys
):
    source = tmp_path / "input.syx"
    if case == "absent-slot":
        source.write_bytes(all_dump)
    elif case == "malformed":
        source.write_bytes(b"bad SysEx")
    output = tmp_path / "song.mid"

    assert cli.main(["export", str(source), str(output), "--slot", slot]) == 1

    assert not output.exists()
    assert not list(tmp_path.glob(".qy70-*"))
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Error:" in captured.err and message in captured.err
    assert "Traceback" not in captured.err


def test_cli_export_rejects_out_of_range_slot(tmp_path, capsys):
    output = tmp_path / "song.mid"
    with pytest.raises(SystemExit) as exc:
        cli.main(
            ["export", str(FIXTURES / "reference.syx"), str(output), "--slot", "21"]
        )

    assert exc.value.code == 2
    assert "argument --slot: invalid choice" in capsys.readouterr().err
    assert not output.exists()


def test_cli_export_cleans_up_on_write_failure(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(os, "fsync", Mock(side_effect=OSError("disk write failed")))
    output = tmp_path / "song.mid"

    assert (
        cli.main(
            ["export", str(FIXTURES / "reference.syx"), str(output), "--slot", "20"]
        )
        == 1
    )

    assert list(tmp_path.iterdir()) == []
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "disk write failed" in captured.err


def test_cli_export_help(capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main(["export", "--help"])

    assert exc.value.code == 0
    help_text = capsys.readouterr().out
    assert "--slot" in help_text
    assert "--port" not in help_text
    assert "--write" not in help_text
