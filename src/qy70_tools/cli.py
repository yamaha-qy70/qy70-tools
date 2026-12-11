# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline conversion and explicit hardware song import."""
import argparse
import hashlib
import sys
import termios
from pathlib import Path

from .codec import convert_midi_to_song
from .serial import send_song, validate_song_transfer


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="qy70-tools", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    convert = commands.add_parser("convert", help="Convert MIDI to SysEx offline")
    convert.add_argument("midi", type=Path)
    convert.add_argument("output", type=Path, help="New .syx file (will not overwrite)")
    convert.add_argument("--slot", type=int, choices=range(1, 21), required=True)
    imp = commands.add_parser("import", help="Convert and write MIDI to QY70")
    imp.add_argument("midi", type=Path)
    imp.add_argument("--slot", type=int, choices=range(1, 21), required=True)
    imp.add_argument("--port", required=True, help="POSIX serial device path")
    imp.add_argument("--write", action="store_true", required=True,
                     help="Confirm that the destination song may be overwritten")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        song = convert_midi_to_song(args.midi.read_bytes(), slot=args.slot)
        validate_song_transfer(song.messages, slot=args.slot)
        print(f"Song {args.slot:02d}: {song.name or '(unnamed)'}; "
              f"{song.used_tracks} tracks, {song.note_count} notes, {song.tempo:g} BPM")
        print(f"{len(song.messages)} packets, {len(song.data)} bytes; "
              f"SHA-256 {hashlib.sha256(song.data).hexdigest()}")
        if args.command == "convert":
            with args.output.open("xb") as output:
                output.write(song.data)
            print(f"Saved {args.output}")
        else:
            print(f"Writing song slot {args.slot} through {args.port}. "
                  "Destination may be overwritten.", flush=True)
            send_song(args.port, song.messages, slot=args.slot)
            print("Transmission complete. Verify playback and song contents on the QY70.")
    except KeyboardInterrupt:
        print("Interrupted; a hardware transfer may be incomplete.", file=sys.stderr)
        return 130
    except (ValueError, OSError, termios.error) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        if args.command == "import":
            print("If transmission began, the destination may be incomplete.", file=sys.stderr)
        return 1
    return 0
