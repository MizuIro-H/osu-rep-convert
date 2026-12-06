# SPDX-License-Identifier: GPL-3.0-only
import os
import tempfile
import threading
from pathlib import Path
from queue import Empty, Queue
from tkinter import Tk, BooleanVar, StringVar, filedialog, messagebox, ttk

from mod_policy import NF, V2, names, target_mods
from replay_format import Replay, STABLE_VERSION
from sv2_core import exact_map, simulate, SONGS, LAZER_FILES

def save_replay(source, stats, mods, directory):
    if not directory.is_dir():
        raise ValueError('请选择已存在的输出文件夹。')
    if any(directory.resolve().is_relative_to(p.parent.resolve()) for p in (SONGS, LAZER_FILES)):
        raise ValueError('请选择游戏安装和数据目录以外的输出文件夹。')
    payload = source.stable_bytes(stats, mods)
    with tempfile.NamedTemporaryFile(prefix='.sv2-', suffix='.tmp', dir=directory, delete=False) as file:
        temporary = Path(file.name)
    try:
        temporary.write_bytes(payload)
        written = Replay.read(temporary)
        if written.stats != stats or written.mods != mods or written.frames != source.frames:
            raise RuntimeError('导出的成绩或输入帧与计算结果不一致。')
        for number in range(1, 10000):
            suffix = '' if number == 1 else f'_{number}'
            nf = '_NF' if mods & NF else ''
            score_type = 'SV2' if mods & V2 else 'SV1'
            output = directory / f'{source.path.stem}_Stable_{score_type}{nf}_EXPERIMENT{suffix}.osr'
            try:
                # On Windows rename fails if the destination exists.
                temporary.rename(output)
                return output
            except FileExistsError:
                continue
        raise FileExistsError('同名输出文件过多，请另选文件夹。')
    finally:
        temporary.unlink(missing_ok=True)

def calculate(source, directory, append_nf, target, events):
    try:
        mods = target_mods(source, append_nf, target)
        events.put(('stage', '正在按 MD5 查找相同谱面…'))
        beatmap = exact_map(source.beatmap.lower())
        native = source.metadata is None
        version = source.version if native else STABLE_VERSION
        if native:
            original_type = 'V2' if source.mods & V2 else 'V1'
            events.put(('stage', f'正在重放原生 Stable Score{original_type} 成绩…'))
            try:
                original_stats, original = simulate(source, beatmap, source.mods, version)
            except OverflowError:
                if target == 'V1':
                    raise
                raise ValueError('原生 V1 的重算分数超过 int32 上限，无法与源成绩核对。') from None
            if original['Failed'] or original_stats != source.stats:
                raise ValueError(f'Stable Score{original_type} 原成绩未能由原 Mod 完整重现，已停止保存。')
        events.put(('stage', f'正在按 Stable Score{target} 判定并计算…'))
        if native and source.mods == mods:
            stats, details = original_stats, original
        else:
            stats, details = simulate(source, beatmap, mods, version)
        observed = sum(source.stats[:3]) + source.stats[5]
        if observed != details['Objects']:
            raise ValueError(f"源回放只记录了 {observed} 个物件判定，谱面共有 {details['Objects']} 个。")
        if details['Failed']:
            raise ValueError('回放按目标规则计算未通过。')
        if native and original_type == target and mods != source.mods:
            same_judgements = stats[:6] + stats[7:] == original_stats[:6] + original_stats[7:]
            if not same_judgements or (target == 'V2' and stats[6] != original_stats[6]):
                raise ValueError('追加 NF 后的判定、连击或 V2 总分出现意外差异，已停止保存。')
        events.put(('stage', '正在保存新的本地回放…'))
        output = save_replay(source, stats, mods, directory)
        events.put(('done', (stats, output, f'Score{target} · {names(mods)}')))
    except Exception as exc:
        msg = str(exc)
        if msg == 'Exact .osu missing from local beatmaps':
            msg = '本机 Stable 和 Lazer 谱库中均未找到 MD5 完全匹配的谱面。'
        elif isinstance(exc, TimeoutError) or type(exc).__name__ == 'TimeoutExpired':
            msg = '判分引擎超过 150 秒未返回。'
        events.put(('error', msg or type(exc).__name__))

class Window:
    def __init__(self, root):
        self.root = root
        self.queue = Queue()
        self.busy = False
        self.last_output = None
        self.source = StringVar()
        self.destination = StringVar()
        self.append_nf = BooleanVar(value=False)
        self.target = StringVar(value='V2')
        self.custom_dir = None
        self.status = StringVar(value='请选择 Lazer 或 Stable 的 .osr。')
        self.details = StringVar()
        root.title('Stable ScoreV1 / ScoreV2 · 离线实验版')
        root.minsize(640, 390)
        root.columnconfigure(0, weight=1)
        panel = ttk.Frame(root, padding=20)
        panel.grid(sticky='nsew')
        panel.columnconfigure(0, weight=1)
        ttk.Label(panel, text='Stable ScoreV1 / ScoreV2', font=('Segoe UI', 17, 'bold')).grid(row=0,column=0,columnspan=3,sticky='w')
        ttk.Label(panel, text='离线实验版 · osu!standard · NM / HD / HR / EZ / DT / NC / HT / FL / SO / NF / SD / PF\n支持默认设置及兼容组合；滑条尾等细节仍可能与 Stable 有差异。', justify='left').grid(row=1,column=0,columnspan=3,sticky='w',pady=(2,14))
        ttk.Label(panel,text='Lazer 或 Stable 回放').grid(row=2,column=0,sticky='w')
        self.src_entry = ttk.Entry(panel,textvariable=self.source)
        self.src_entry.grid(row=3,column=0,columnspan=2,sticky='ew',padx=(0,8))
        self.browse = ttk.Button(panel,text='选择回放…',command=self.pick)
        self.browse.grid(row=3,column=2,sticky='ew')
        ttk.Label(panel,text='输出文件夹').grid(row=4,column=0,sticky='w',pady=(10,0))
        ttk.Entry(panel,textvariable=self.destination,state='readonly').grid(row=5,column=0,sticky='ew',padx=(0,8))
        self.reset = ttk.Button(panel,text='源文件旁',command=self.use_source_dir)
        self.reset.grid(row=5,column=1,padx=(0,8))
        self.choose = ttk.Button(panel,text='更改位置…',command=self.select_dir)
        self.choose.grid(row=5,column=2,sticky='ew')
        choices = ttk.Frame(panel)
        choices.grid(row=6,column=0,columnspan=3,sticky='w',pady=(12,0))
        ttk.Label(choices,text='输出计分').pack(side='left',padx=(0,10))
        self.v2 = ttk.Radiobutton(choices,text='Stable ScoreV2',variable=self.target,value='V2')
        self.v1 = ttk.Radiobutton(choices,text='Stable ScoreV1',variable=self.target,value='V1')
        self.v2.pack(side='left')
        self.v1.pack(side='left',padx=10)
        actions = ttk.Frame(panel)
        actions.grid(row=7,column=0,columnspan=3,sticky='w',pady=(16,10))
        self.start = ttk.Button(actions,text='转换并保存',command=self.begin)
        self.start.pack(side='left')
        self.show = ttk.Button(actions,text='打开输出文件夹',state='disabled',command=self.open_output)
        self.show.pack(side='left',padx=8)
        self.nf = ttk.Checkbutton(actions, text='追加 NF（No Fail）', variable=self.append_nf)
        self.nf.pack(side='left',padx=8)
        self.bar = ttk.Progressbar(panel,mode='indeterminate')
        self.bar.grid(row=8,column=0,columnspan=3,sticky='ew')
        ttk.Label(panel,textvariable=self.status,wraplength=596).grid(row=9,column=0,columnspan=3,sticky='w',pady=(7,3))
        ttk.Label(panel,textvariable=self.details,wraplength=596,justify='left').grid(row=10,column=0,columnspan=3,sticky='w')
        self.inputs = (self.src_entry,self.start,self.browse,self.choose,self.reset,self.nf,self.v2,self.v1)
        self.source.trace_add('write',self.sync_directory)
        root.protocol('WM_DELETE_WINDOW',self.close)

    def sync_directory(self,*_):
        value = self.source.get().strip().strip('"')
        self.destination.set(str(self.custom_dir or (Path(value).parent if value else '')))
    def use_source_dir(self):
        self.custom_dir = None
        self.sync_directory()
    def select_dir(self):
        folder = filedialog.askdirectory(parent=self.root,title='选择输出文件夹',mustexist=True)
        if folder:
            self.custom_dir = Path(folder)
            self.sync_directory()
    def pick(self):
        name = filedialog.askopenfilename(parent=self.root,title='选择 Lazer 或 Stable 回放',filetypes=[('osu! 回放','*.osr')])
        if name:
            self.source.set(name)
    def close(self):
        if self.busy:
            messagebox.showinfo('正在转换','请等待当前转换结束后关闭窗口。',parent=self.root)
        else:
            self.root.destroy()
    def open_output(self):
        if self.last_output:
            try:
                os.startfile(self.last_output.parent)
            except OSError as exc:
                messagebox.showerror('无法打开文件夹',str(exc),parent=self.root)
    def begin(self):
        path = Path(self.source.get().strip().strip('"'))
        if path.suffix.lower() != '.osr' or not path.is_file():
            messagebox.showerror('无法转换','请选择一个存在的 .osr 文件。',parent=self.root)
            return
        directory = self.custom_dir or path.parent
        if any(directory.resolve().is_relative_to(p.parent.resolve()) for p in (SONGS, LAZER_FILES)):
            messagebox.showinfo('请选择输出位置','源文件位于游戏目录。请用“更改位置”选择独立的输出文件夹。',parent=self.root)
            return
        try:
            source = Replay.read(path)
        except Exception as exc:
            messagebox.showerror('无法读取回放',str(exc),parent=self.root)
            return
        target = self.target.get()
        if source.metadata is None:
            original_type = 'V2' if source.mods & V2 else 'V1'
            if original_type != target and not messagebox.askyesno(
                '确认切换计分规则',
                f'源文件为 Stable Score{original_type}。按所选 Score{target} 重新判定并另存？',
                parent=self.root,
            ):
                return
        self.busy = True
        self.last_output = None
        self.details.set('')
        for widget in (*self.inputs,self.show):
            widget.configure(state='disabled')
        self.bar.start(14)
        threading.Thread(target=calculate,args=(source,directory,self.append_nf.get(),target,self.queue),daemon=True).start()
        self.root.after(80,self.poll)
    def poll(self):
        while True:
            try:
                kind,value = self.queue.get_nowait()
            except Empty:
                self.root.after(90,self.poll)
                return
            if kind=='stage':
                self.status.set(value)
                continue
            self.busy = False
            self.bar.stop()
            for widget in self.inputs:
                widget.configure(state='normal')
            if kind=='error':
                self.status.set('转换失败')
                self.details.set(value)
                messagebox.showerror('转换失败',value,parent=self.root)
            else:
                stats,self.last_output,mod_names = value
                n300,n100,n50,geki,katu,miss,score,combo,fc = stats
                self.status.set(f'已保存 · {mod_names} · {score:,} 分 · {combo:,}x')
                self.details.set(f'300 / 100 / 50 / Miss　{n300} / {n100} / {n50} / {miss}　　Geki / Katu　{geki} / {katu}\n{self.last_output}')
                self.show.configure(state='normal')
            return

if __name__=='__main__':
    app = Tk()
    Window(app)
    app.mainloop()

