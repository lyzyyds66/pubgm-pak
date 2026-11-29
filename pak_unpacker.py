#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""pubgm.pak 解包工具（PUBG Mobile 系 UE4 Pak, magic 0x506E0406, pak v14）

GUI 用法：  python pak_unpacker.py
命令行：    python pak_unpacker.py --cli <pak文件> <输出目录> [--filter 关键字]
"""
import os
import sys
import time
import queue
import fnmatch
import threading
import traceback
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

import paklib

APP_TITLE = "PAK 解包工具 · PUBG Mobile v14 (0x506E0406)"
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ROW_LIMIT = 3000

COMPRESSION_NAMES = {0: "无", 1: "Zlib", 6: "Zstd", 8: "Oodle", 9: "ZstdDict"}


def fmt_size(n):
    if n < 1024:
        return "%d B" % n
    if n < 1024 * 1024:
        return "%.1f KB" % (n / 1024)
    if n < 1024 * 1024 * 1024:
        return "%.2f MB" % (n / 1024 / 1024)
    return "%.2f GB" % (n / 1024 / 1024 / 1024)


def enc_name(e):
    if not e.benc:
        return "-"
    m = e.eflag
    if m == 1:
        return "XOR"
    if m in (2, 4):
        return "SM4"
    if m == 16:
        return "SP"
    if (m & 32) == 32:
        return "SM4"
    if m in (19, 20):
        return "DYN"
    return "0x%X" % m


def safe_relpath(name):
    name = name.replace("\\", "/")
    parts = []
    for p in name.split("/"):
        p = p.strip()
        if not p or p == ".":
            continue
        if p == "..":
            p = "_"
        p = "".join(c if c not in '<>:"|?*' else "_" for c in p)
        parts.append(p)
    return "/".join(parts) if parts else "unnamed.bin"


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(APP_TITLE)
        self.geometry("1180x740")
        self.minsize(900, 560)
        self.pak = None
        self.pak_path = None
        self.rows = []            # filtered entries currently displayed
        self.worker = None
        self.cancel_flag = threading.Event()
        self.msgq = queue.Queue()

        self.out_dir = tk.StringVar(value=os.path.join(BASE_DIR, "Unpacked"))
        self.filter_var = tk.StringVar()
        self.status_var = tk.StringVar(value="请打开一个 .pak 文件")
        self.info_var = tk.StringVar(value="未加载")
        self.count_var = tk.StringVar(value="")
        self.skip_existing = tk.BooleanVar(value=True)
        self.smart_order = tk.BooleanVar(value=True)
        self.checked = set()      # entry.index 的集合

        self._build_style()
        self._build_ui()
        self.after(100, self._poll_queue)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    # ------------------------------------------------------------ UI ----
    def _build_style(self):
        st = ttk.Style(self)
        try:
            st.theme_use("vista")
        except Exception:
            pass
        st.configure("Treeview", rowheight=24, font=("Microsoft YaHei UI", 9))
        st.configure("Treeview.Heading", font=("Microsoft YaHei UI", 9, "bold"))
        st.configure("Title.TLabel", font=("Microsoft YaHei UI", 13, "bold"))
        st.configure("Info.TLabel", font=("Microsoft YaHei UI", 9), foreground="#444")
        st.configure("Big.TButton", font=("Microsoft YaHei UI", 10, "bold"), padding=(12, 6))

    def _build_ui(self):
        top = ttk.Frame(self, padding=(12, 10))
        top.pack(fill="x")
        ttk.Label(top, text="PAK 解包工具", style="Title.TLabel").pack(side="left")
        ttk.Label(top, text="  PUBG Mobile 系 UE4 Pak (v14)", style="Info.TLabel").pack(side="left", padx=(4, 0))
        self.btn_open = ttk.Button(top, text="打开 PAK…", style="Big.TButton", command=self.open_pak)
        self.btn_open.pack(side="right")

        info = ttk.Frame(self, padding=(12, 0))
        info.pack(fill="x")
        ttk.Label(info, textvariable=self.info_var, style="Info.TLabel").pack(anchor="w")

        bar = ttk.Frame(self, padding=(12, 8))
        bar.pack(fill="x")
        ttk.Label(bar, text="过滤:").pack(side="left")
        ent = ttk.Entry(bar, textvariable=self.filter_var, width=46)
        ent.pack(side="left", padx=(4, 8))
        ent.bind("<Return>", lambda e: self.refresh_list())
        self.filter_var.trace_add("write", lambda *a: self._schedule_filter())
        ttk.Button(bar, text="应用", command=self.refresh_list).pack(side="left")
        ttk.Label(bar, text="支持 * ? 通配符，多个用空格/;分隔", style="Info.TLabel").pack(side="left", padx=8)
        ttk.Label(bar, textvariable=self.count_var, style="Info.TLabel").pack(side="left", padx=4)

        selbar = ttk.Frame(self, padding=(12, 0, 12, 6))
        selbar.pack(fill="x")
        ttk.Label(selbar, text="勾选:", style="Info.TLabel").pack(side="left")
        ttk.Button(selbar, text="全选(当前过滤)", command=self.check_all).pack(side="left", padx=(4, 4))
        ttk.Button(selbar, text="反选", command=self.check_invert).pack(side="left", padx=4)
        ttk.Button(selbar, text="清空", command=self.check_clear).pack(side="left", padx=4)
        ttk.Label(selbar, text="（也可点每行左侧方框，或 Ctrl/Shift 多选；解包取并集）",
                  style="Info.TLabel").pack(side="left", padx=8)

        mid = ttk.Frame(self, padding=(12, 0))
        mid.pack(fill="both", expand=True)
        cols = ("check", "path", "size", "comp", "enc")
        self.tree = ttk.Treeview(mid, columns=cols, show="headings", selectmode="extended")
        self.tree.heading("check", text="选")
        self.tree.heading("path", text="路径", command=lambda: self.sort_by("path"))
        self.tree.heading("size", text="原始大小", command=lambda: self.sort_by("size"))
        self.tree.heading("comp", text="压缩", command=lambda: self.sort_by("comp"))
        self.tree.heading("enc", text="加密", command=lambda: self.sort_by("enc"))
        self.tree.column("check", width=38, anchor="center", stretch=False)
        self.tree.column("path", width=720, anchor="w")
        self.tree.column("size", width=110, anchor="e", stretch=False)
        self.tree.column("comp", width=80, anchor="center", stretch=False)
        self.tree.column("enc", width=80, anchor="center", stretch=False)
        vs = ttk.Scrollbar(mid, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vs.set)
        self.tree.pack(side="left", fill="both", expand=True)
        vs.pack(side="right", fill="y")
        self.tree.bind("<Double-1>", self._show_entry)
        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        self.tree.bind("<Button-1>", self._on_tree_click)
        self.sort_col = "path"
        self.sort_rev = False

        bottom = ttk.Frame(self, padding=(12, 10))
        bottom.pack(fill="x")
        ttk.Label(bottom, text="输出目录:").pack(side="left")
        ttk.Entry(bottom, textvariable=self.out_dir).pack(side="left", fill="x", expand=True, padx=4)
        ttk.Button(bottom, text="浏览…", command=self.choose_dir).pack(side="left", padx=(0, 8))
        ttk.Checkbutton(bottom, text="跳过已存在", variable=self.skip_existing).pack(side="left", padx=(0, 8))
        ttk.Checkbutton(bottom, text="自动修正多块顺序", variable=self.smart_order).pack(side="left", padx=(0, 8))
        self.btn_extract_sel = ttk.Button(bottom, text="解包选中内容", command=self.extract_selected)
        self.btn_extract_sel.pack(side="left", padx=4)
        self.btn_extract_all = ttk.Button(bottom, text="全部解包", style="Big.TButton", command=self.extract_all)
        self.btn_extract_all.pack(side="left", padx=(4, 0))
        self.btn_cancel = ttk.Button(bottom, text="停止", command=self.cancel, state="disabled")
        self.btn_cancel.pack(side="left", padx=4)

        prog = ttk.Frame(self, padding=(12, 0, 12, 8))
        prog.pack(fill="x")
        self.pb = ttk.Progressbar(prog, mode="determinate")
        self.pb.pack(fill="x")
        ttk.Label(self, textvariable=self.status_var, style="Info.TLabel", padding=(12, 0, 12, 8)).pack(fill="x")

    # ------------------------------------------------------- loading ----
    def open_pak(self):
        path = filedialog.askopenfilename(
            title="选择 pak 文件",
            filetypes=[("Pak files", "*.pak"), ("All files", "*.*")])
        if not path:
            return
        self.load_pak(path)

    def load_pak(self, path):
        self.status_var.set("正在解析 %s …" % os.path.basename(path))
        self.update_idletasks()
        try:
            if self.pak:
                self.pak.close()
            t0 = time.time()
            pak = paklib.Pak(path, progress=self._pak_progress)
            dt = time.time() - t0
        except Exception as ex:
            self.pak = None
            self.info_var.set("未加载")
            self.status_var.set("打开失败: %s" % ex)
            messagebox.showerror("打开失败", "%s\n\n%s" % (ex, traceback.format_exc(limit=2)))
            return
        self.pak = pak
        self.pak_path = path
        self.checked.clear()
        total = sum(e.size for e in pak.entries)
        self.info_var.set(
            "文件: %s\n版本: %d    Magic: 0x%08X    条目: %s    文件表: %s    合计: %s    挂载点: %r"
            % (os.path.basename(path), pak.version, pak.magic, f"{len(pak.entries):,}",
               f"{len(pak.file_list):,}", fmt_size(total), pak.mount))
        self.status_var.set("已加载（%.2f 秒）。索引 SHA1 校验：%s"
                            % (dt, "通过" if getattr(pak, 'hash_ok', True) else "未通过"))
        self.title("%s — %s" % (APP_TITLE, os.path.basename(path)))
        self.refresh_list()

    def _pak_progress(self, kind, msg):
        if kind == "warning":
            self.status_var.set("提示: " + msg)

    # --------------------------------------------------------- list ----
    def _schedule_filter(self):
        if hasattr(self, "_filter_job"):
            self.after_cancel(self._filter_job)
        self._filter_job = self.after(250, self.refresh_list)

    def sort_by(self, col):
        if getattr(self, "sort_col", "path") == col:
            self.sort_rev = not self.sort_rev
        else:
            self.sort_col = col
            self.sort_rev = col in ("size",)
        self.refresh_list()

    @staticmethod
    def _split_patterns(text):
        text = text.replace(";", " ").replace(",", " ")
        return [p for p in text.lower().split() if p]

    @staticmethod
    def _match_patterns(name, patterns):
        low = name.lower()
        for p in patterns:
            if "*" in p or "?" in p or "[" in p:
                if fnmatch.fnmatchcase(low, p):
                    return True
            elif p in low:
                return True
        return False

    def refresh_list(self):
        self.tree.delete(*self.tree.get_children())
        self.rows = []
        if not self.pak:
            self.count_var.set("")
            return
        patterns = self._split_patterns(self.filter_var.get())
        matched = [e for e in self.pak.entries
                   if not patterns or self._match_patterns(self.pak.full_name(e), patterns)]
        col = getattr(self, "sort_col", "path")
        rev = getattr(self, "sort_rev", False)
        if col == "size":
            matched.sort(key=lambda e: e.size, reverse=rev)
        elif col == "comp":
            matched.sort(key=lambda e: e.cm, reverse=rev)
        elif col == "enc":
            matched.sort(key=lambda e: (e.benc, e.eflag), reverse=rev)
        else:
            matched.sort(key=lambda e: self.pak.full_name(e).lower(), reverse=rev)
        self.rows = matched
        for idx, e in enumerate(matched[:ROW_LIMIT]):
            self.tree.insert("", "end", iid=str(idx),
                             values=("☑" if e.index in self.checked else "☐",
                                     self.pak.full_name(e), fmt_size(e.size),
                                     COMPRESSION_NAMES.get(e.cm, str(e.cm)), enc_name(e)))
        total = len(matched)
        shown = min(total, ROW_LIMIT)
        arrow = " ↓" if rev else " ↑"
        names = {"path": "路径", "size": "原始大小", "comp": "压缩", "enc": "加密"}
        if total > shown:
            self.count_var.set("匹配 {:,} 条，仅显示前 {:,} 条，请用过滤缩小范围（{}排序{}）"
                               .format(total, shown, names.get(col, col), arrow))
        else:
            self.count_var.set("匹配 {:,} 条（{}排序{}）".format(total, names.get(col, col), arrow))
        self._update_status()

    def _on_tree_click(self, event):
        if self.tree.identify_region(event.x, event.y) != "cell":
            return None
        if self.tree.identify_column(event.x) != "#1":
            return None
        iid = self.tree.identify_row(event.y)
        if not iid:
            return None
        self._toggle_check(iid)
        return "break"

    def _toggle_check(self, iid):
        try:
            e = self.rows[int(iid)]
        except Exception:
            return
        if e.index in self.checked:
            self.checked.discard(e.index)
        else:
            self.checked.add(e.index)
        self.tree.set(iid, "check", "☑" if e.index in self.checked else "☐")
        self._update_status()

    def _refresh_visible_checks(self):
        for iid in self.tree.get_children():
            try:
                e = self.rows[int(iid)]
            except Exception:
                continue
            self.tree.set(iid, "check", "☑" if e.index in self.checked else "☐")

    def check_all(self):
        if not self.pak:
            return
        for e in self.rows:
            self.checked.add(e.index)
        self._refresh_visible_checks()
        self._update_status()

    def check_invert(self):
        if not self.pak:
            return
        for e in self.rows:
            if e.index in self.checked:
                self.checked.discard(e.index)
            else:
                self.checked.add(e.index)
        self._refresh_visible_checks()
        self._update_status()

    def check_clear(self):
        self.checked.clear()
        self._refresh_visible_checks()
        self._update_status()

    def _update_status(self):
        n = len(self.checked)
        size = 0
        if self.pak and n:
            size = sum(e.size for e in self.pak.entries if e.index in self.checked)
        sel = len(self.tree.selection())
        msg = "已勾选 {:,} 项，合计 {}".format(n, fmt_size(size))
        if sel:
            msg += "；列表选中 {:,} 项（解包取并集）".format(sel)
        self.status_var.set(msg)

    def _on_select(self, event=None):
        self._update_status()

    def _selected_entries(self):
        if not self.pak:
            return []
        sel_iids = set(self.tree.selection())
        out = [e for e in self.pak.entries if e.index in self.checked]
        seen = {e.index for e in out}
        for i, e in enumerate(self.rows):
            if str(i) in sel_iids and e.index not in seen:
                out.append(e)
                seen.add(e.index)
        return out

    def _show_entry(self, event=None):
        sel = self._selected_entries()
        if not sel:
            return
        e = sel[0]
        messagebox.showinfo("条目信息",
                            "路径: %s\n大小: %s (%d)\n压缩: %s\n加密: %s (flag=%d)\n块数: %d\n偏移: 0x%X"
                            % (self.pak.full_name(e), fmt_size(e.size), e.size,
                               COMPRESSION_NAMES.get(e.cm, str(e.cm)), enc_name(e), e.eflag,
                               len(e.blocks), e.offset))

    # ---------------------------------------------------- extraction ----
    def choose_dir(self):
        d = filedialog.askdirectory(title="选择输出目录", initialdir=self.out_dir.get() or ".")
        if d:
            self.out_dir.set(os.path.abspath(d))

    def extract_selected(self):
        sel = self._selected_entries()
        if not sel:
            messagebox.showinfo("提示", "请先勾选（或选中）要解包的条目。")
            return
        self._start_extract(sel)

    def extract_all(self):
        if not self.pak:
            messagebox.showinfo("提示", "请先打开一个 pak 文件。")
            return
        if not messagebox.askyesno("确认", "将解包全部 {:,} 个条目（原始合计 {}）到:\n{}\n\n继续？"
                                   .format(len(self.pak.entries),
                                           fmt_size(sum(e.size for e in self.pak.entries)),
                                           self.out_dir.get())):
            return
        self._start_extract(list(self.pak.entries))

    def cancel(self):
        self.cancel_flag.set()
        self.status_var.set("正在停止…")

    def _start_extract(self, entries):
        if self.worker and self.worker.is_alive():
            messagebox.showinfo("提示", "已有解包任务在运行。")
            return
        outdir = self.out_dir.get().strip()
        if not outdir:
            messagebox.showinfo("提示", "请选择输出目录。")
            return
        os.makedirs(outdir, exist_ok=True)
        self.cancel_flag.clear()
        self.btn_extract_all.configure(state="disabled")
        self.btn_extract_sel.configure(state="disabled")
        self.btn_open.configure(state="disabled")
        self.btn_cancel.configure(state="normal")
        self.pb.configure(maximum=len(entries), value=0)
        self.worker = threading.Thread(target=self._extract_worker,
                                       args=(list(entries), outdir, self.skip_existing.get(), self.smart_order.get()),
                                       daemon=True)
        self.worker.start()

    def _extract_worker(self, entries, outdir, skip_existing, smart):
        ok = err = skipped = 0
        total_bytes = 0
        log_path = os.path.join(outdir, "unpack_errors.log")
        log = open(log_path, "w", encoding="utf-8")
        t0 = time.time()
        try:
            for i, e in enumerate(entries, 1):
                if self.cancel_flag.is_set():
                    break
                rel = safe_relpath(self.pak.full_name(e))
                dst = os.path.join(outdir, rel.replace("/", os.sep))
                try:
                    if skip_existing and os.path.exists(dst) and os.path.getsize(dst) == e.size:
                        skipped += 1
                    else:
                        os.makedirs(os.path.dirname(dst) or outdir, exist_ok=True)
                        data = self.pak.read_entry(e, smart=smart)
                        with open(dst, "wb") as f:
                            f.write(data)
                        total_bytes += len(data)
                        ok += 1
                except Exception as ex:
                    err += 1
                    log.write("%s\t%s\n" % (rel, ex))
                if i % 25 == 0 or i == len(entries):
                    self.msgq.put(("progress", i, len(entries), ok, err, skipped, total_bytes, time.time() - t0))
        finally:
            log.close()
        self.msgq.put(("done", ok, err, skipped, total_bytes, time.time() - t0, self.cancel_flag.is_set()))

    def _poll_queue(self):
        try:
            while True:
                msg = self.msgq.get_nowait()
                if msg[0] == "progress":
                    _, i, n, ok, err, skipped, nbytes, dt = msg
                    self.pb.configure(value=i)
                    self.status_var.set(
                        "解包中 %s/%s  成功 %s  失败 %s  跳过 %s  已写入 %s  (%.0f 文件/秒)"
                        % (f"{i:,}", f"{n:,}", f"{ok:,}", f"{err:,}", f"{skipped:,}",
                           fmt_size(nbytes), ok / dt if dt > 0 else 0))
                elif msg[0] == "done":
                    _, ok, err, skipped, nbytes, dt, cancelled = msg
                    self.pb.configure(value=self.pb["maximum"] if not cancelled else self.pb["value"])
                    self.btn_extract_all.configure(state="normal")
                    self.btn_extract_sel.configure(state="normal")
                    self.btn_open.configure(state="normal")
                    self.btn_cancel.configure(state="disabled")
                    self.status_var.set(
                        "%s：成功 %s，失败 %s，跳过 %s，写入 %s，用时 %.1f 秒"
                        % ("已停止" if cancelled else "完成", f"{ok:,}", f"{err:,}", f"{skipped:,}",
                           fmt_size(nbytes), dt))
                    if err:
                        messagebox.showwarning("部分失败", "有 %d 个文件失败，详见:\n%s"
                                               % (err, os.path.join(self.out_dir.get(), "unpack_errors.log")))
        except queue.Empty:
            pass
        self.after(100, self._poll_queue)

    def _on_close(self):
        self.cancel_flag.set()
        try:
            if self.pak:
                self.pak.close()
        except Exception:
            pass
        self.destroy()


# ------------------------------------------------------------------ CLI ----
def cli(argv):
    if len(argv) < 3:
        print("用法: python pak_unpacker.py --cli <pak文件> <输出目录> [--filter 关键字]")
        return 2
    pak_path, outdir = argv[1], argv[2]
    needle = ""
    if "--filter" in argv:
        needle = argv[argv.index("--filter") + 1]
    pak = paklib.Pak(pak_path, progress=lambda k, m: print("[%s] %s" % (k, m)))
    print("版本 %d, 条目 %d, 文件表 %d, 挂载点 %r"
          % (pak.version, len(pak.entries), len(pak.file_list), pak.mount))
    patterns = App._split_patterns(needle)
    entries = [e for e in pak.entries
               if not patterns or App._match_patterns(pak.full_name(e), patterns)]
    print("待解包 %d 个" % len(entries))
    os.makedirs(outdir, exist_ok=True)
    ok = err = 0
    for i, e in enumerate(entries, 1):
        rel = safe_relpath(pak.full_name(e))
        dst = os.path.join(outdir, rel.replace("/", os.sep))
        try:
            os.makedirs(os.path.dirname(dst) or outdir, exist_ok=True)
            with open(dst, "wb") as f:
                f.write(pak.read_entry(e))
            ok += 1
        except Exception as ex:
            err += 1
            print("FAIL %s: %s" % (rel, ex))
        if i % 200 == 0 or i == len(entries):
            print("  %d/%d" % (i, len(entries)), flush=True)
    print("完成: 成功 %d, 失败 %d -> %s" % (ok, err, os.path.abspath(outdir)))
    return 0


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    if len(sys.argv) > 1 and sys.argv[1] == "--cli":
        return cli(sys.argv[1:])
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    App().mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
