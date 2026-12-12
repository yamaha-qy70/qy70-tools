# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline conversion, hardware song import, and QY70 backup/restore."""

import argparse
import hashlib
import sys
import termios
from pathlib import Path

from .backup import capture_backup, restore_backup, save_backup, validate_backup
from .codec import convert_midi_to_song
from .decoder import export_song_to_midi
from .fileio import write_new_file
from .serial import send_song, validate_song_transfer


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="qy70-tools", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    convert = commands.add_parser("convert", help="Convert MIDI to SysEx offline")
    convert.add_argument("midi", type=Path)
    convert.add_argument("output", type=Path, help="New .syx file (will not overwrite)")
    convert.add_argument("--slot", type=int, choices=range(1, 21), required=True)
    export = commands.add_parser("export", help="Export a QY70 song to MIDI offline")
    export.add_argument("input", type=Path, help="QY70 All Bulk Dump or song .syx file")
    export.add_argument("output", type=Path, help="New .mid file (will not overwrite)")
    export.add_argument("--slot", type=int, choices=range(1, 21), required=True)
    imp = commands.add_parser("import", help="Convert and write MIDI to QY70")
    imp.add_argument("midi", type=Path)
    imp.add_argument("--slot", type=int, choices=range(1, 21), required=True)
    imp.add_argument("--port", required=True, help="POSIX serial device path")
    imp.add_argument(
        "--write",
        action="store_true",
        required=True,
        help="Confirm that the destination song may be overwritten",
    )
    backup = commands.add_parser(
        "backup", help="Capture a manually initiated All Bulk Dump"
    )
    backup.add_argument("output", type=Path, help="New .syx file (will not overwrite)")
    backup.add_argument("--port", required=True)
    backup.add_argument(
        "--timeout",
        type=float,
        default=120,
        help="Total capture timeout in seconds (default 120)",
    )
    restore = commands.add_parser("restore", help="Write a validated All Bulk Dump")
    restore.add_argument("input", type=Path)
    restore.add_argument("--port", required=True)
    restore.add_argument(
        "--write",
        action="store_true",
        required=True,
        help="Confirm that device data may be overwritten",
    )
    verify = commands.add_parser("verify", help="Validate a full backup offline")
    verify.add_argument("input", type=Path)
    return parser


def _backup_summary(data: bytes) -> None:
    packets = validate_backup(data)
    print(
        f"{len(packets)} packets, {len(data)} bytes; "
        f"SHA-256 {hashlib.sha256(data).hexdigest()}"
    )


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "export":
            midi = export_song_to_midi(args.input.read_bytes(), slot=args.slot)
            write_new_file(args.output, midi)
            print(
                f"Saved song {args.slot:02d} to {args.output} "
                f"({len(midi)} bytes, SHA-256 {hashlib.sha256(midi).hexdigest()})"
            )
            return 0
        if args.command == "backup":
            if args.output.exists() or args.output.is_symlink():
                raise FileExistsError(f"Output already exists: {args.output}")
            data = capture_backup(
                args.port,
                timeout=args.timeout,
                on_ready=lambda: print(
                    "Ready. On QY70: Utility > Bulk Dump > All; start the dump now.",
                    flush=True,
                ),
            )
            save_backup(args.output, data)
            _backup_summary(data)
            print(f"Saved {args.output}")
            return 0
        if args.command in ("restore", "verify"):
            data = args.input.read_bytes()
            _backup_summary(data)
            if args.command == "restore":
                print(
                    f"Restoring bulk data through {args.port}. Device data may be overwritten.",
                    flush=True,
                )
                restore_backup(args.port, data)
                print(
                    "Transmission complete. Verify device contents or capture a fresh backup."
                )
            else:
                print("Backup structure and packet checksums valid.")
            return 0
        song = convert_midi_to_song(args.midi.read_bytes(), slot=args.slot)
        validate_song_transfer(song.messages, slot=args.slot)
        print(
            f"Song {args.slot:02d}: {song.name or '(unnamed)'}; "
            f"{song.used_tracks} tracks, {song.note_count} notes, {song.tempo:g} BPM"
        )
        print(
            f"{len(song.messages)} packets, {len(song.data)} bytes; "
            f"SHA-256 {hashlib.sha256(song.data).hexdigest()}"
        )
        if args.command == "convert":
            with args.output.open("xb") as output:
                output.write(song.data)
            print(f"Saved {args.output}")
        else:
            print(
                f"Writing song slot {args.slot} through {args.port}. "
                "Destination may be overwritten.",
                flush=True,
            )
            send_song(args.port, song.messages, slot=args.slot)
            print(
                "Transmission complete. Verify playback and song contents on the QY70."
            )
    except KeyboardInterrupt:
        print("Interrupted; a hardware transfer may be incomplete.", file=sys.stderr)
        return 130
    except (ValueError, OSError, termios.error) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        if args.command in ("import", "restore"):
            print(
                "If transmission began, the destination may be incomplete.",
                file=sys.stderr,
            )
        return 1
    return 0
