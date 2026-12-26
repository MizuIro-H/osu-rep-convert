# SPDX-License-Identifier: GPL-3.0-only
"""Unified single-window Tkinter desktop UI for osu-rep-convert."""

from __future__ import annotations

import lzma
import os
from pathlib import Path
from queue import Empty, Queue
import threading
from tkinter import BooleanVar, StringVar, Tk, filedialog, messagebox, ttk

from osu_rep_convert.beatmaps import BeatmapNotFound, find_lazer_engine, is_protected_game_dir
from osu_rep_convert.lazer_engine import LazerRescoreJob
from osu_rep_convert.mod_policy import format_replay_mods
from osu_rep_convert.osr import (
    LAZER_MULTIPLIER_V2_VERSION,
    RATE_MODS,
    SCORE_V2_LEGACY_BIT,
    Replay,
    compute_mod_score_ratio,
)
from osu_rep_convert.stable_engine import convert_to_stable

MODE_NAMES = ('osu!standard', 'osu!taiko', 'osu!catch', 'osu!mania')


class ReplayConverterApp:
    def __init__(self, root: Tk):
        self.root = root
        self.replay: Replay | None = None
        self.custom_dir: Path | None = None
        self.last_output: Path | None = None
        self.lazer_job: LazerRescoreJob | None = None
        self.lazer_options: tuple | None = None
        self.stable_busy = False
        self.stable_queue: Queue = Queue()
        self.stable_options: dict | None = None

        self.source_label = StringVar(value='尚未打开回放')
        self.summary_label = StringVar(value='')
        self.username = StringVar()
        self.hd = BooleanVar()
        self.nf = BooleanVar()
        self.rate_mod = StringVar()
        self.output_dir = StringVar()
        self.lazer_cl = BooleanVar(value=False)
        self.stable_target = StringVar(value='V2')
        self.meta_convert_lazer = BooleanVar(value=False)
        self.score_preview = StringVar(value='分数自动换算：按当前计分规则计算')
        self.status = StringVar(value='请选择一个 osu! Stable 或 Lazer 的 .osr 回放文件。')
        self.details = StringVar(value='')

        for var in (self.hd, self.nf, self.lazer_cl, self.meta_convert_lazer):
            var.trace_add('write', lambda *_args: self._update_score_preview())

        root.title('osu! 回放转换与编辑器')
        root.minsize(640, 560)
        root.columnconfigure(0, weight=1)
        root.rowconfigure(0, weight=1)
        root.protocol('WM_DELETE_WINDOW', self.close)
        root.bind('<Control-o>', lambda _e: self.open_file())
        root.bind('<Control-s>', lambda _e: self.save_metadata())

        panel = ttk.Frame(root, padding=20)
        panel.grid(sticky='nsew')
        panel.columnconfigure(0, weight=1)

        # Header
        header = ttk.Frame(panel)
        header.grid(row=0, column=0, sticky='ew')
        header.columnconfigure(0, weight=1)
        ttk.Label(header, text='osu! 回放转换与编辑器', font=('TkDefaultFont', 16, 'bold')).grid(
            row=0, column=0, sticky='w'
        )
        self.open_btn = ttk.Button(header, text='打开 .osr…', command=self.open_file)
        self.open_btn.grid(row=0, column=1, sticky='e')

        ttk.Label(
            panel,
            text='提示：本工具面向本地回放转换与整理，并非为作弊或回放分析设计（不修改时间戳与操作帧）。',
            foreground='#555555',
            wraplength=580,
        ).grid(row=1, column=0, sticky='w', pady=(4, 8))

        ttk.Label(panel, textvariable=self.source_label, font=('TkDefaultFont', 10, 'bold'), wraplength=580).grid(
            row=2, column=0, sticky='w', pady=(2, 2)
        )
        ttk.Label(panel, textvariable=self.summary_label, wraplength=580).grid(
            row=3, column=0, sticky='w', pady=(0, 12)
        )

        # Common settings
        common = ttk.LabelFrame(panel, text='通用编辑与输出位置', padding=12)
        common.grid(row=4, column=0, sticky='ew')
        common.columnconfigure(1, weight=1)

        ttk.Label(common, text='玩家名').grid(row=0, column=0, sticky='w', padx=(0, 10))
        self.name_entry = ttk.Entry(common, textvariable=self.username, state='disabled')
        self.name_entry.grid(row=0, column=1, columnspan=2, sticky='ew')

        ttk.Label(common, text='模组调整').grid(row=1, column=0, sticky='w', padx=(0, 10), pady=(10, 0))
        mod_row = ttk.Frame(common)
        mod_row.grid(row=1, column=1, columnspan=2, sticky='w', pady=(10, 0))
        self.hd_check = ttk.Checkbutton(mod_row, text='HD · Hidden', variable=self.hd, state='disabled')
        self.hd_check.pack(side='left', padx=(0, 14))
        self.nf_check = ttk.Checkbutton(mod_row, text='NF · No Fail', variable=self.nf, state='disabled')
        self.nf_check.pack(side='left', padx=(0, 14))
        ttk.Label(mod_row, text='倍速').pack(side='left', padx=(0, 6))
        self.rate_choice = ttk.Combobox(
            mod_row, textvariable=self.rate_mod, values=RATE_MODS, width=10, state='disabled'
        )
        self.rate_choice.pack(side='left')

        ttk.Label(common, text='输出目录').grid(row=2, column=0, sticky='w', padx=(0, 10), pady=(10, 0))
        out_row = ttk.Frame(common)
        out_row.grid(row=2, column=1, columnspan=2, sticky='ew', pady=(10, 0))
        out_row.columnconfigure(0, weight=1)
        ttk.Entry(out_row, textvariable=self.output_dir, state='readonly').grid(
            row=0, column=0, sticky='ew', padx=(0, 6)
        )
        self.reset_dir_btn = ttk.Button(out_row, text='源文件旁', command=self.use_source_dir, state='disabled')
        self.reset_dir_btn.grid(row=0, column=1, padx=(0, 6))
        self.pick_dir_btn = ttk.Button(out_row, text='更改位置…', command=self.pick_output_dir, state='disabled')
        self.pick_dir_btn.grid(row=0, column=2)

        # Action 1: Convert to Lazer
        lazer_box = ttk.LabelFrame(panel, text='转为 Lazer（使用本机 osu!lazer 引擎重算 · 保留原时间戳）', padding=12)
        lazer_box.grid(row=5, column=0, sticky='ew', pady=(12, 0))
        lazer_box.columnconfigure(0, weight=1)
        self.lazer_cl_check = ttk.Checkbutton(
            lazer_box, text='启用 CL · Classic 模组', variable=self.lazer_cl, state='disabled'
        )
        self.lazer_cl_check.grid(row=0, column=0, sticky='w')
        self.to_lazer_btn = ttk.Button(
            lazer_box, text='转为 Lazer 并保存', command=self.start_lazer, state='disabled'
        )
        self.to_lazer_btn.grid(row=0, column=1, sticky='e')

        # Action 2: Convert to Stable
        stable_box = ttk.LabelFrame(panel, text='转为 Stable（内置 C 离线判分引擎 · 仅 osu!standard）', padding=12)
        stable_box.grid(row=6, column=0, sticky='ew', pady=(10, 0))
        stable_box.columnconfigure(0, weight=1)
        stable_opts = ttk.Frame(stable_box)
        stable_opts.grid(row=0, column=0, sticky='w')
        self.sv2_radio = ttk.Radiobutton(
            stable_opts, text='ScoreV2', variable=self.stable_target, value='V2', state='disabled'
        )
        self.sv1_radio = ttk.Radiobutton(
            stable_opts, text='ScoreV1', variable=self.stable_target, value='V1', state='disabled'
        )
        self.sv2_radio.pack(side='left')
        self.sv1_radio.pack(side='left', padx=(10, 0))
        self.to_stable_btn = ttk.Button(
            stable_box, text='转为 Stable 并保存', command=self.start_stable, state='disabled'
        )
        self.to_stable_btn.grid(row=0, column=1, sticky='e')

        # Action 3: Metadata-only save
        meta_box = ttk.LabelFrame(panel, text='仅修改元数据（不重算 · 按游戏倍率自动换算分数）', padding=12)
        meta_box.grid(row=7, column=0, sticky='ew', pady=(10, 0))
        meta_box.columnconfigure(0, weight=1)
        meta_opts = ttk.Frame(meta_box)
        meta_opts.grid(row=0, column=0, sticky='w')
        self.meta_convert_check = ttk.Checkbutton(
            meta_opts,
            text='仅将容器头转为 lazer 格式',
            variable=self.meta_convert_lazer,
            command=self._sync_meta_format,
            state='disabled',
        )
        self.meta_convert_check.pack(side='left', padx=(0, 14))
        ttk.Label(meta_opts, textvariable=self.score_preview, foreground='#444444').pack(side='left')
        self.meta_save_btn = ttk.Button(
            meta_box, text='另存为…', command=self.save_metadata, state='disabled'
        )
        self.meta_save_btn.grid(row=0, column=1, sticky='e')

        # Progress & status
        self.bar = ttk.Progressbar(panel, mode='indeterminate')
        self.bar.grid(row=8, column=0, sticky='ew', pady=(14, 6))
        status_row = ttk.Frame(panel)
        status_row.grid(row=9, column=0, sticky='ew')
        status_row.columnconfigure(0, weight=1)
        ttk.Label(status_row, textvariable=self.status, wraplength=480).grid(row=0, column=0, sticky='w')
        self.open_out_btn = ttk.Button(
            status_row, text='打开输出文件夹', command=self.open_output_dir, state='disabled'
        )
        self.open_out_btn.grid(row=0, column=1, sticky='e', padx=(8, 0))
        ttk.Label(panel, textvariable=self.details, wraplength=580, justify='left').grid(
            row=10, column=0, sticky='w', pady=(4, 0)
        )

    @property
    def busy(self) -> bool:
        return self.lazer_job is not None or self.stable_busy

    def _set_controls_enabled(self, enabled: bool) -> None:
        r = self.replay
        state_if_loaded = ('normal' if (enabled and r is not None) else 'disabled')
        self.open_btn.configure(state='normal' if enabled else 'disabled')
        self.name_entry.configure(state=state_if_loaded)
        self.hd_check.configure(state=state_if_loaded)
        self.nf_check.configure(state=state_if_loaded)
        self.reset_dir_btn.configure(state=state_if_loaded)
        self.pick_dir_btn.configure(state=state_if_loaded)
        self.to_lazer_btn.configure(state=state_if_loaded)
        self.lazer_cl_check.configure(state=state_if_loaded)
        self.meta_save_btn.configure(state=state_if_loaded)

        has_rate = enabled and r is not None and r.rate_mod is not None
        self.rate_choice.configure(state='readonly' if has_rate else 'disabled')

        std_ready = 'normal' if (enabled and r is not None and r.mode == 0) else 'disabled'
        self.sv2_radio.configure(state=std_ready)
        self.sv1_radio.configure(state=std_ready)
        self.to_stable_btn.configure(state=std_ready)

        self.meta_convert_check.configure(
            state='normal' if (enabled and r is not None and r.is_stable) else 'disabled'
        )
        self.open_out_btn.configure(state='normal' if (enabled and self.last_output is not None) else 'disabled')

    def _update_score_preview(self) -> None:
        r = self.replay
        if r is None:
            self.score_preview.set('分数自动换算：按当前计分规则计算')
            return
        if self.nf.get() and r.has_sudden_death:
            self.score_preview.set('NF 与 SD / PF 互斥')
            return
        num, den = compute_mod_score_ratio(r, hd=self.hd.get(), nf=self.nf.get(), cl=self.lazer_cl.get())
        if r.is_stable:
            scheme = 'Stable V2' if (r.legacy_mods & SCORE_V2_LEGACY_BIT) else 'Stable V1 近似'
        else:
            scheme = 'Lazer V2' if r.version >= LAZER_MULTIPLIER_V2_VERSION else 'Lazer V1'
        if num == den:
            self.score_preview.set(f'分数保持不变（{scheme}）')
        else:
            ratio = float(num) / float(den)
            self.score_preview.set(f'自动倍率：×{ratio:g}（{scheme}）')

    def _sync_meta_format(self) -> None:
        if self.replay and self.replay.is_stable and self.meta_convert_lazer.get():
            self.lazer_cl.set(False)

    def _sync_output_dir(self) -> None:
        if self.custom_dir is not None:
            self.output_dir.set(str(self.custom_dir))
        elif self.replay is not None:
            self.output_dir.set(str(self.replay.path.parent))
        else:
            self.output_dir.set('')

    def _resolve_output_dir(self) -> Path | None:
        if self.replay is None:
            return None
        directory = self.custom_dir or self.replay.path.parent
        if is_protected_game_dir(directory):
            messagebox.showinfo(
                '请选择独立输出位置',
                '源文件位于游戏谱面目录内。请点击“更改位置…”选择其他文件夹。',
                parent=self.root,
            )
            return None
        return directory

    def _resolved_username(self) -> str | None:
        assert self.replay is not None
        text = self.username.get()
        if text != (self.replay.username or ''):
            return text.strip() or self.replay.username
        return self.replay.username

    def _resolved_rate_mod(self) -> str | None:
        value = self.rate_mod.get()
        return value if value in RATE_MODS else None

    def open_file(self) -> None:
        if self.busy:
            return
        name = filedialog.askopenfilename(
            parent=self.root,
            title='打开 osu! 回放',
            filetypes=[('osu! 回放', '*.osr'), ('所有文件', '*.*')],
        )
        if name:
            self.load_file(Path(name))

    def load_file(self, path: Path) -> None:
        try:
            replay = Replay.open(path)
        except (ValueError, OSError, lzma.LZMAError) as error:
            messagebox.showerror('打开失败', str(error), parent=self.root)
            return

        self.replay = replay
        self.last_output = None
        if replay.is_stable:
            fmt = 'Stable · ScoreV2' if (replay.legacy_mods & SCORE_V2_LEGACY_BIT) else 'Stable · ScoreV1'
        else:
            fmt = f'lazer (v{replay.version})'
        mode_name = MODE_NAMES[replay.mode]
        self.source_label.set(f'{path.name}  ·  {fmt}  ·  {mode_name}')
        n300, n100, n50, geki, katu, miss, score, combo, fc = replay.stats
        fc_text = ' · FC' if fc else ''
        self.summary_label.set(
            f'原模组：{format_replay_mods(replay)}   分数：{score:,}   连击：{combo:,}x{fc_text}\n'
            f'300 / 100 / 50 / Miss：{n300} / {n100} / {n50} / {miss}   Geki / Katu：{geki} / {katu}'
        )
        self.username.set(replay.username or '')
        self.hd.set(replay.hd)
        self.nf.set(replay.nf)
        self.lazer_cl.set(False if replay.is_stable else replay.cl)
        rm = replay.rate_mod
        self.rate_mod.set(rm['acronym'] if rm else '无 DT / NC')
        self.meta_convert_lazer.set(False)
        self.stable_target.set('V2')
        self._update_score_preview()
        self._sync_output_dir()
        self.details.set('')
        self.status.set('已载入。可调整设置后转为 Lazer、转为 Stable 或仅保存元数据。')
        self._set_controls_enabled(True)

    def use_source_dir(self) -> None:
        self.custom_dir = None
        self._sync_output_dir()

    def pick_output_dir(self) -> None:
        folder = filedialog.askdirectory(parent=self.root, title='选择输出文件夹', mustexist=True)
        if folder:
            self.custom_dir = Path(folder)
            self._sync_output_dir()

    def open_output_dir(self) -> None:
        if self.last_output is not None:
            try:
                if hasattr(os, 'startfile'):
                    os.startfile(self.last_output.parent)
            except OSError as exc:
                messagebox.showerror('无法打开文件夹', str(exc), parent=self.root)

    def save_metadata(self) -> None:
        if self.replay is None or self.busy:
            return
        source = self.replay.path
        convert = self.meta_convert_lazer.get()
        suffix = 'lazer_meta' if convert else 'edited'
        name = filedialog.asksaveasfilename(
            parent=self.root,
            title='另存 osu! 回放（不重算）',
            initialdir=str(self.custom_dir or source.parent),
            initialfile=f'{source.stem}_{suffix}.osr',
            defaultextension='.osr',
            filetypes=[('osu! 回放', '*.osr')],
            confirmoverwrite=True,
        )
        if not name:
            return
        dest = Path(name)
        try:
            saved = self.replay.save_edited(
                dest,
                username=self._resolved_username(),
                hd=self.hd.get(),
                cl=self.lazer_cl.get(),
                nf=self.nf.get(),
                convert_to_lazer=convert,
                rate_mod=self._resolved_rate_mod(),
            )
        except (ValueError, OSError, ArithmeticError, lzma.LZMAError) as error:
            messagebox.showerror('保存失败', str(error), parent=self.root)
            return
        self.last_output = saved
        self.status.set(f'已保存元数据副本：{saved.name}')
        self.details.set(str(saved))
        self.open_out_btn.configure(state='normal')

    # --- Forward conversion: Lazer rescore ---

    def _find_or_pick_lazer(self) -> Path | None:
        engine = find_lazer_engine()
        if engine is not None:
            return engine
        selected = filedialog.askopenfilename(
            parent=self.root,
            title='选择已安装的 osu!lazer 程序',
            filetypes=[('osu!lazer', 'osu!.exe')],
        )
        return Path(selected).parent if selected else None

    def start_lazer(self) -> None:
        if self.replay is None or self.busy:
            return
        output_dir = self._resolve_output_dir()
        if output_dir is None:
            return
        engine = self._find_or_pick_lazer()
        if engine is None:
            return
        dest = output_dir / f'{self.replay.path.stem}_lazer.osr'
        self.lazer_options = (
            self.replay,
            dest,
            engine,
            self._resolved_username(),
            self.hd.get(),
            self.lazer_cl.get(),
            self.nf.get(),
            self._resolved_rate_mod(),
        )
        self._launch_lazer(None)

    def _launch_lazer(self, beatmap: Path | None) -> None:
        assert self.lazer_options is not None
        replay, dest, engine, username, hd, cl, nf, rate_mod = self.lazer_options
        try:
            self.lazer_job = LazerRescoreJob(
                replay,
                dest,
                beatmap,
                engine,
                username=username,
                hd=hd,
                cl=cl,
                nf=nf,
                rate_mod=rate_mod,
                unique=True,
                simulation_step=1.0,
            )
        except (ValueError, OSError, ArithmeticError, lzma.LZMAError) as error:
            self.lazer_options = None
            self.status.set('Lazer 重算未开始。')
            messagebox.showerror('重算失败', str(error), parent=self.root)
            return

        self.last_output = None
        self.details.set('')
        self.status.set('正在查找谱面并进行 Lazer 重算…' if beatmap is None else '正在进行 Lazer 重算…')
        self._set_controls_enabled(False)
        self.bar.start(14)
        self.root.after(100, self._poll_lazer)

    def _poll_lazer(self) -> None:
        job = self.lazer_job
        if job is None:
            return
        missing = False
        error_text: str | None = None
        try:
            if not job.poll():
                self.root.after(100, self._poll_lazer)
                return
        except BeatmapNotFound as error:
            missing = True
            self.status.set(str(error))
        except (ValueError, OSError, TimeoutError) as error:
            error_text = str(error)
            self.status.set('Lazer 重算失败。')
        else:
            self.last_output = job.destination
            self.status.set(f'已保存 Lazer 回放：{job.destination.name}')
            self.details.set(str(job.destination))

        job.close()
        self.lazer_job = None
        self.bar.stop()
        self._set_controls_enabled(True)
        if missing and self.replay is not None:
            name = filedialog.askopenfilename(
                parent=self.root,
                title='本机未匹配谱面；请选择原版 .osu 或 .osz',
                initialdir=str(self.replay.path.parent),
                filetypes=[('osu! 谱面', ('*.osu', '*.osz')), ('所有文件', '*.*')],
            )
            if name:
                self._launch_lazer(Path(name))
                return
        self.lazer_options = None
        if error_text is not None:
            self.details.set(error_text)
            messagebox.showerror('重算失败', error_text, parent=self.root)

    # --- Reverse conversion: Stable ScoreV1 / ScoreV2 ---

    def start_stable(self) -> None:
        if self.replay is None or self.busy or self.replay.mode != 0:
            return
        output_dir = self._resolve_output_dir()
        if output_dir is None:
            return
        target = self.stable_target.get()
        if self.replay.is_stable:
            orig_type = 'V2' if (self.replay.legacy_mods & SCORE_V2_LEGACY_BIT) else 'V1'
            if orig_type != target and not messagebox.askyesno(
                '确认切换计分规则',
                f'源文件为 Stable Score{orig_type}。按所选 Score{target} 重新计算并另存？',
                parent=self.root,
            ):
                return

        self.stable_options = {
            'replay': self.replay,
            'output_dir': output_dir,
            'target': target,
            'username': self._resolved_username(),
            'nf': self.nf.get() if self.nf.get() != self.replay.nf else None,
            'hd': self.hd.get() if self.hd.get() != self.replay.hd else None,
            'rate_mod': self._resolved_rate_mod() if self.replay.rate_mod is not None else None,
        }
        self._launch_stable(None)

    def _launch_stable(self, beatmap: Path | None) -> None:
        assert self.stable_options is not None
        opts = dict(self.stable_options)
        opts['beatmap_path'] = beatmap
        self.stable_busy = True
        self.last_output = None
        self.details.set('')
        self._set_controls_enabled(False)
        self.bar.start(14)

        def worker() -> None:
            try:
                res = convert_to_stable(
                    **opts,
                    on_stage=lambda msg: self.stable_queue.put(('stage', msg)),
                )
            except BeatmapNotFound as exc:
                self.stable_queue.put(('missing', str(exc)))
            except Exception as exc:
                self.stable_queue.put(('error', str(exc) or type(exc).__name__))
            else:
                self.stable_queue.put(('done', res))

        threading.Thread(target=worker, daemon=True).start()
        self.root.after(80, self._poll_stable)

    def _poll_stable(self) -> None:
        while True:
            try:
                kind, value = self.stable_queue.get_nowait()
            except Empty:
                self.root.after(80, self._poll_stable)
                return
            if kind == 'stage':
                self.status.set(value)
                continue

            self.stable_busy = False
            self.bar.stop()
            self._set_controls_enabled(True)
            if kind == 'missing' and self.replay is not None:
                self.status.set(value)
                name = filedialog.askopenfilename(
                    parent=self.root,
                    title='本机未匹配谱面；请选择原版 .osu 或 .osz',
                    initialdir=str(self.replay.path.parent),
                    filetypes=[('osu! 谱面', ('*.osu', '*.osz')), ('所有文件', '*.*')],
                )
                if name:
                    self._launch_stable(Path(name))
                    return
                self.stable_options = None
                return
            self.stable_options = None
            if kind == 'error':
                self.status.set('Stable 转换失败。')
                self.details.set(value)
                messagebox.showerror('转换失败', value, parent=self.root)
            else:
                self.last_output = value.output_path
                n300, n100, n50, geki, katu, miss, score, combo, _fc = value.stats
                self.status.set(f'已保存 · {value.mod_label} · {score:,} 分 · {combo:,}x')
                self.details.set(
                    f'300 / 100 / 50 / Miss：{n300} / {n100} / {n50} / {miss}   '
                    f'Geki / Katu：{geki} / {katu}\n{value.output_path}'
                )
            return

    def close(self) -> None:
        if self.stable_busy:
            messagebox.showinfo('正在转换', '请等待当前 Stable 转换结束后再关闭窗口。', parent=self.root)
            return
        if self.lazer_job is not None:
            self.lazer_job.close()
            self.lazer_job = None
        self.root.destroy()


def main(argv: list[str] | None = None) -> None:
    import sys

    args = sys.argv[1:] if argv is None else argv
    root = Tk()
    app = ReplayConverterApp(root)
    if args:
        root.after_idle(app.load_file, Path(args[0]))
    root.mainloop()
