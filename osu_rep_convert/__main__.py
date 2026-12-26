# SPDX-License-Identifier: GPL-3.0-only
"""CLI and GUI entry point for `python -m osu_rep_convert`."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from osu_rep_convert.lazer_engine import convert_to_lazer
from osu_rep_convert.mod_policy import format_replay_mods
from osu_rep_convert.osr import Replay
from osu_rep_convert.stable_engine import convert_to_stable


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog='osu-rep-convert',
        description='Bidirectional osu! replay converter and metadata editor.',
    )
    parser.add_argument('replay', nargs='?', type=Path, help='Replay .osr file to open or convert')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--info', action='store_true', help='Print replay header summary as JSON')
    mode.add_argument('--to-stable', action='store_true', help='Convert replay to Stable format')
    mode.add_argument('--to-lazer', action='store_true', help='Rescore replay with osu!lazer')
    mode.add_argument('--edit', action='store_true', help='Save metadata-only edited copy')

    parser.add_argument('-o', '--output', type=Path, help='Output file (for --edit) or directory')
    parser.add_argument('--map', type=Path, help='Explicit .osu or .osz beatmap path')
    parser.add_argument('--target', choices=('V1', 'V2'), default='V2', help='Stable scoring ruleset')
    nf_grp = parser.add_mutually_exclusive_group()
    nf_grp.add_argument('--nf', '--append-nf', dest='nf', action='store_true', help='Enable No Fail mod')
    nf_grp.add_argument('--no-nf', action='store_true', help='Disable No Fail mod')
    cl_grp = parser.add_mutually_exclusive_group()
    cl_grp.add_argument('--cl', action='store_true', help='Enable Classic mod (Lazer)')
    cl_grp.add_argument('--no-cl', action='store_true', help='Disable Classic mod (Lazer)')
    parser.add_argument('--username', help='Override player username')
    hd_grp = parser.add_mutually_exclusive_group()
    hd_grp.add_argument('--hd', action='store_true', help='Enable Hidden mod')
    hd_grp.add_argument('--no-hd', action='store_true', help='Disable Hidden mod')
    parser.add_argument('--rate-mod', choices=('DT', 'NC'), help='Switch DT/NC mod')
    parser.add_argument('--convert-header', action='store_true', help='Convert Stable container header to Lazer in --edit')
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    cli_mode = args.info or args.to_stable or args.to_lazer or args.edit
    if not cli_mode:
        from osu_rep_convert.gui import main as gui_main

        gui_main([str(args.replay)] if args.replay else [])
        return 0

    if args.replay is None:
        parser.error('CLI mode requires a replay .osr path.')

    replay = Replay.open(args.replay)
    hd_override: bool | None = True if args.hd else (False if args.no_hd else None)
    nf_override: bool | None = True if args.nf else (False if args.no_nf else None)
    cl_override: bool | None = True if args.cl else (False if args.no_cl else None)

    if args.info:
        payload = {
            'path': str(replay.path),
            'format': 'stable' if replay.is_stable else 'lazer',
            'mode': replay.mode,
            'version': replay.version,
            'beatmap_hash': replay.beatmap_hash,
            'username': replay.username,
            'mods': format_replay_mods(replay),
            'legacy_mods': replay.legacy_mods,
            'timestamp': replay.timestamp,
            'stats': {
                'count300': replay.stats[0],
                'count100': replay.stats[1],
                'count50': replay.stats[2],
                'count_geki': replay.stats[3],
                'count_katu': replay.stats[4],
                'count_miss': replay.stats[5],
                'score': replay.stats[6],
                'max_combo': replay.stats[7],
                'perfect': bool(replay.stats[8]),
            },
        }
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return 0

    if args.to_stable:
        out_dir = args.output or replay.path.parent
        res = convert_to_stable(
            replay,
            out_dir,
            args.target,
            username=args.username,
            nf=nf_override,
            hd=hd_override,
            rate_mod=args.rate_mod,
            beatmap_path=args.map,
        )
        print(res.output_path)
        print(f'{res.mod_label} | score={res.stats[6]} | combo={res.stats[7]}x | '
              f'{res.stats[0]}/{res.stats[1]}/{res.stats[2]}/{res.stats[5]}')
        return 0

    if args.to_lazer:
        out_dir = args.output or replay.path.parent
        out_path = convert_to_lazer(
            replay,
            out_dir,
            username=args.username,
            hd=hd_override,
            cl=cl_override,
            nf=nf_override,
            rate_mod=args.rate_mod,
            beatmap_path=args.map,
        )
        print(out_path)
        return 0

    if args.edit:
        dest = args.output
        if dest is None:
            suffix = 'lazer_meta' if args.convert_header else 'edited'
            dest = replay.path.with_stem(f'{replay.path.stem}_{suffix}')
        if cl_override is not None:
            edit_cl = cl_override
        elif args.convert_header:
            edit_cl = False
        elif not replay.is_stable:
            edit_cl = replay.cl
        else:
            edit_cl = True
        saved = replay.save_edited(
            dest,
            username=replay.username if args.username is None else args.username,
            hd=replay.hd if hd_override is None else hd_override,
            cl=edit_cl,
            nf=nf_override,
            convert_to_lazer=args.convert_header,
            rate_mod=args.rate_mod,
            unique=(args.output is None),
        )
        print(saved)
        return 0

    return 0


if __name__ == '__main__':
    raise SystemExit(main())
