"""Native desktop shell. Tk owns all UI transitions, including confirmed starts."""
import json
from queue import Queue, Empty
from threading import Event, Thread
from tkinter import filedialog, messagebox
from copy import deepcopy
from pathlib import Path

import executor
import hardware
import service_guard
import manual034
from desktop import (VERSION, editor, history, devices, model, tools, tubing, dashboard,
                     monitor, storage, migration, manualview, shell040)
from desktop.errors import message as error_message
from desktop.widgets import (tk, ttk, BG, WHITE, INK, MUTED, LINE, TEAL, BLUE, PALE,
                             RED, FONT, theme, label, button, clock)

from desktop import session060, welcome060, naming060, resume060, rc_steps, responsive061

PAGES = {
    "prepare": ("準備清單","Preflight",dashboard.prepare),
    "diagnostics": ("進階診斷", "Diagnostics", shell040.diagnostics),
    "home": ("實驗總覽", "Overview", dashboard.build),
    "protocol": ("流程編輯", "Protocol", editor.build),
    "manual": ("單獨測試", "Manual tests", manualview.build),
    "run": ("執行監控", "Monitor", monitor.build),
    "history": ("實驗紀錄", "History", history.build),
    "settings": ("設備設定", "Settings", shell040.settings),
    "recovery": ("檢查與復原", "Recovery", shell040.recovery),
    "tubing": ("管路配置", "Tubing", tubing.build),
    "tools": ("校正與液量", "Calibration", tools.build),
    "setup": ("設備與孔位", "Devices", devices.build),
    "acceptance": ("驗收紀錄", "Device tests", tools.acceptance),
}


class Application(session060.Session):
    stage060="check"
    def __init__(self, root, state, runner):
        self.preview = False
        self.root, self.runner = root, runner
        self.path = state / "Desktop" / "workspace.json"
        self.project, self.data, recovered = storage.load_workspace(self.path)
        self._dismissed_run = None
        self.lang = self.data.get("lang", "zh")
        self.wiring = self.data.get("wiring", "isolated")
        if "home" not in self.data:
            self.data["home"] = True
        self.selected_step_id = None
        self.status = runner.snapshot()
        self.sim, self.last_sim = None, None
        self.io_queue, self.pending = Queue(), False
        self.test_cancel, self.test_log = None, []
        self.pump_active = self.homing051 = False
        self.transient_pairing = None
        self.reviewing, self.hardware_live = False, False
        self.guard = self.callback = None
        self.undo_stack, self.redo_stack = [], []
        self.init060()
        self.root.title("Microwell Flow   ·   " + VERSION + "   /   HARDWARE")
        self.root.configure(bg=BG)
        self.root.minsize(min(860,root.winfo_screenwidth()-28), min(570,root.winfo_screenheight()-82))
        self.root.geometry(f"{min(1380,root.winfo_screenwidth()-24)}x{min(880,root.winfo_screenheight()-95)}")
        self.trail061=[]
        self.scroll061={}
        self.displayed061=None
        self.groups061=[]
        self.hints061=None
        self.revision061=0
        self.sizing061=theme(root,self.data.get("zoom061",100))
        self.sizing061.changed=self.resize061
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.root.bind_all("<MouseWheel>", self.wheel, add="+")
        for key, action in (("o", self.open), ("s", self.export), ("z", self.undo), ("y", self.redo)):
            root.bind("<Control-" + key + ">", lambda e, fn=action: self.shortcut(e, fn))
        root.bind("<F12>", lambda e: self.stop() if self.hardware_live or self.test_cancel else None)
        # One cold-launch opportunity only. A restored backup or returning
        # from the editor must never arm automatic release.
        self.startup_run081 = (self.status.get("runId") if self.status.get("restarted") is True
                               and not recovered and not self.problem060 else None)
        self.starting = True
        try:
            self.shell()
            self.refresh()
        finally:
            self.starting = False
        if recovered:
            messagebox.showwarning("Microwell Flow Desktop", self.T(
                "已從上一份有效備份還原工作區。請重新核對流程、管路與設備設定。",
                "Restored the last valid workspace backup. Recheck the protocol, tubing and devices."),
                parent=root)
        self.poll_job060=root.after(100, self.poll)
        self.schedule060()

    def shortcut(self, event, fn):
        if self.stage060 == "main" and event.widget.winfo_toplevel() == self.root and self.root.grab_current() is None:
            fn()
            return "break"

    def T(self, zh, en):
        return zh if self.lang == "zh" else en

    def notify(self, text, error=False):
        self.message.configure(text=str(text).replace("\n", "  "), fg=RED if error else MUTED)

    def error(self, text):
        text = error_message(self.lang, text)
        self.notify(text, True)
        messagebox.showerror("Microwell Flow", str(text), parent=self.root)

    def dirty(self, guard):
        self.guard = guard

    def on_tick(self, fn):
        self.callback = fn

    def back061(self):
        """Navigation retains all busy/unsaved-edit guards of go()."""
        if self.stage060=="main" and self.trail061:
            self.go(self.trail061[-1])

    def remember061(self):
        if self.displayed061 and self.canvas.winfo_exists():
            self.scroll061[self.displayed061]=(self.canvas.xview()[0],self.canvas.yview()[0])

    def resize061(self):
        if not hasattr(self,"inner") or not self.inner.winfo_exists():
            return
        if self.stage060=="main":
            self.fit_header()
        scale=self.sizing061.scale
        pad=10 if self.sizing061.width<1100 else min(32,round(19*scale))
        self.inner.configure(padx=pad,pady=round(.72*pad))
        self.layout()

    def shell(self):
        self.remember061()
        self._new_shell061=True
        if self.stage060!="main":
            self.trail061.clear()
        self.groups061=[]
        self.hints061=None
        for old in self.root.winfo_children():
            old.destroy()
        T = self.T
        if self.stage060=="main":
            shell040.mount(self,PAGES)
        else:
            welcome060.mount(self)
            bar=self.stop_btn.master
            self.zoom061=responsive061.text_control(bar,self)
            self.zoom061.pack(side="right",before=self.indicator,padx=(8,0))
        area = tk.Frame(self.root, bg=BG)
        area.pack(fill="both", expand=True)
        self.canvas = tk.Canvas(area, bg=BG, highlightthickness=0, bd=0)
        vertical = ttk.Scrollbar(area, command=self.canvas.yview)
        horizontal = ttk.Scrollbar(area, orient="horizontal", command=self.canvas.xview)
        vertical.pack(side="right", fill="y")
        self.canvas.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set, yscrollincrement=16)
        self.canvas.pack(fill="both", expand=True)
        self.inner = tk.Frame(self.canvas, bg=BG, padx=20, pady=15)
        self.window = self.canvas.create_window(0,0, anchor="nw", window=self.inner)
        measured=[0,0]
        def layout(_=None):
            w = self.canvas.winfo_width()
            if w<10:return
            if self.hints061 is not None:
                self.hints061(w)
            for group in self.groups061:
                group.fit(w-2*self.inner.winfo_pixels(self.inner["padx"]),self.sizing061.scale)
            # Only retain horizontal scrolling for forms larger than their
            # smallest reflowed width. Let wrapped hints shrink on resize.
            width = w if measured[1] else max(w, self.inner.winfo_reqwidth())
            if width > w and not horizontal.winfo_manager():
                horizontal.pack(side="bottom",fill="x",before=self.canvas)
            elif width <= w and horizontal.winfo_manager():
                horizontal.pack_forget()
            self.canvas.itemconfigure(self.window, width=width)
            self.canvas.configure(scrollregion=self.canvas.bbox("all"))
        def resized(event):
            if event.width>10 and measured[0]!=event.width:
                measured[0]=event.width
                measured[1]+=1
                request=measured[1]
                def finish(last=None, attempts=0):
                    if measured[1]!=request or not area.winfo_exists():
                        return
                    size=(self.inner.winfo_reqwidth(),self.inner.winfo_reqheight())
                    if size!=last and attempts<14:
                        self.root.after_idle(lambda:finish(size,attempts+1))
                        return
                    measured[1]=0
                    layout()
                self.root.after_idle(finish)
            layout()
        self.canvas.bind("<Configure>", resized)
        self.inner.bind("<Configure>", layout)
        self.layout = layout

    def wheel(self, event):
        try:
            if event.widget.winfo_toplevel() != self.root or isinstance(
                    event.widget,(ttk.Combobox,ttk.Treeview,tk.Text,tk.Listbox)):
                return
            self.canvas.yview_scroll(-int(event.delta / 120) * 3, "units")
        except (tk.TclError, AttributeError):
            pass

    def refresh(self):
        if not self._new_shell061:
            self.remember061()
        self._new_shell061=False
        was=self.displayed061
        key=(self.stage060,self.active)
        if self.stage060=="main" and was and was[0]=="main" and key!=was:
            if self.active in self.trail061:
                self.trail061=self.trail061[:self.trail061.index(self.active)]
            elif was[1] in PAGES:
                self.trail061.append(was[1])
        self.displayed061=key
        self.revision061+=1
        revision=self.revision061
        self.groups061=[]
        self.hints061=None
        self.callback = self.guard = None
        for w in self.inner.winfo_children():
            w.destroy()
        if self.stage060=="main":
            shell040.highlight(self)
        self.canvas.yview_moveto(0)
        self.canvas.xview_moveto(0)
        if self.stage060!="main" and self.active not in ("gate","names","working"):
            button(self.inner,self.T("‹  回機台狀態確認","‹  Machine check"),self.back060).pack(anchor="w",pady=(0,8))
        elif self.stage060=="main" and self.active in ("setup","acceptance","tubing","tools","diagnostics"):
            shell040.back(self,self.inner,PAGES[self.active])
        special={"gate":welcome060.gate,"names":naming060.build,"working":welcome060.working}
        build=special.get(self.active) or PAGES[self.active][2]
        self.page=build(self,self.inner)
        if self.active in ("acceptance","tubing","protocol","history","tools"):
            self.hints061=responsive061.text_limits(self.inner)
        if self.active in ("protocol","history"):
            responsive061.fit_tables(self.inner)
        if self.active in ("names","gate","settings"):
            self.groups061=responsive061.paired_cards(self.inner)
        self.resize061()
        saved=self.scroll061.get(key)
        def restore(last=None, attempts=0):
            if self.revision061!=revision or not self.canvas.winfo_exists():
                return
            self.layout_if_open()
            if saved and any(saved) and self.stage060=="main" and self.active not in ("run","recovery"):
                # Nested grids request their full height over several idle
                # layout passes. Restore only once that size stabilises.
                size=self.inner.winfo_reqwidth(),self.inner.winfo_reqheight()
                if size!=last and attempts<16:
                    self.root.after_idle(lambda:restore(size,attempts+1))
                    return
                self.canvas.xview_moveto(saved[0])
                self.canvas.yview_moveto(saved[1])
        self.root.after_idle(restore)
        self.indicate()

    def layout_if_open(self):
        if self.canvas.winfo_exists():
            self.layout()

    def indicate(self):
        T = self.T
        auto_home = self.hardware_live and self.status.get("autoP8Homing")
        self._auto_home_visible = bool(auto_home)
        if auto_home:
            txt, tone = T("P8 光電復位中","P8 Hard Return"), RED
        elif self.hardware_live:
            txt, tone = T("實機執行中","Hardware running"), RED
        elif self.homing051:
            txt, tone = T("強制復位監看中","Homing monitor"), RED
        elif self.pump_active:
            txt, tone = T("幫浦測試中","Pump test"), RED
        elif self.test_cancel:
            txt, tone = (T("唯讀核對中","Checking"),BLUE) if getattr(self,"read_only071",False) else (T("手動測試中","Testing"), BLUE)
        elif shell040.unresolved(self):
            txt, tone = T("待核對","Review"), RED
        elif self.pending:
            txt, tone = T("讀取中","Working"), BLUE
        else:
            txt, tone = T("待機","Idle"), TEAL
        self.indicator.configure(text=txt, fg=tone)
        if self.stage060=="main":
            shell040.update(self)
        for command, btn in self.edits.items():
            available = not self.busy() and not (
                (command == self.undo and not self.undo_stack) or
                (command == self.redo and not self.redo_stack))
            btn.configure(state="normal" if available else "disabled")
        self.stop_btn.configure(text=T("取消後續  F12","Cancel rest  F12") if auto_home else
                                T("停止執行  F12","Stop run  F12") if self.hardware_live else
                                T("取消監看  F12","Cancel monitor  F12") if self.homing051 else
                                T("停止幫浦  F12","Stop pump  F12") if self.pump_active else
                                T("取消通訊  F12","Cancel I/O  F12") if self.test_cancel else
                                T("停止  F12","Stop  F12"))

        if self.stage060=="working":
            self.stop_btn.configure(text=T("復位中 · 勿中斷","Do not interrupt"),state="disabled")
        if self.stage060=="main":
            self.update_strip060()

    def live(self):
        if (self._dismissed_run and self._dismissed_run == self.status.get("runId")
                and self.status.get("state") not in executor.ACTIVE and not self.status.get("recoveryRequired")):
            return executor.Runner.idle_status()
        return self.status

    def _draft_changed(self):
        if getattr(self,"stage060",None)=="check":
            self.reading060=self.resume_offer060=None
        if getattr(self,"resume_source060",None) and not resume060.unchanged(self.resume_source060.get("candidate"),self.project):
            self.resume_source060=None
            self.data.pop("continued060",None)
        if getattr(self,"user060",None):
            self.user060=self.project.get("experiment",{}).get("operator") or self.user060
            self.operators060=[self.user060]+[n for n in self.operators060 if n!=self.user060][:39]
            self.data["operators060"]=self.operators060
            self.data["handover060"]=dict(operator=self.user060,name=self.project["name"],time=session060.stamp(),exit="active")
            self.persist()
        # Keep archived records and the controller recovery latch intact.
        self.last_sim = None
        self._dismissed_run = self.status.get("runId")
        self.return_prime = None
        self.refresh()

    def busy(self):
        return bool(self.hardware_live or self.pending or self.reviewing)

    def allowed(self):
        if self.busy():
            self.notify(self.T("請先完成目前操作。", "Finish the active operation first."), True)
            return False
        return not self.guard or self.guard()

    def set_lang(self, lang):
        if lang == self.lang or not self.allowed():
            return
        self.data["lang"] = self.lang = lang
        self.persist()
        self.shell()
        self.refresh()

    def go(self, key):
        if getattr(self,"stage060","main")!="main":
            if self.stage060!="check":
                return
            review_manual=key=="manual" and shell040.unresolved(self)
            if key not in ("setup","diagnostics","recovery") and not review_manual:
                return
            if self.allowed():
                self.reading060=self.resume_offer060=None
                self.active=key
                self.refresh()
            return
        if self.allowed():
            if key == "tubing" and self.active == "protocol":
                tubing.follow_selection(self)
            if key in ("manual","recovery","setup"):
                self.just_reset060=False
                self.reading060=None
            self.active = key
            self.refresh()

    def persist(self):
        try:
            storage.save(self.path, self.project, self.data)
            return True
        except Exception as err:
            self.error(self.T("無法儲存本機草稿，請另行匯出。", "Cannot save the local draft. Export a copy.") + "\n" + str(err))
            return False

    def _save_revision(self, project, wiring):
        before = self.project, self.wiring
        self.project = project
        self.wiring = self.data["wiring"] = wiring
        previous=self.data.get("continued060")
        if previous and self.resume_source060 and not resume060.unchanged(self.resume_source060.get("candidate"),self.project):
            self.data.pop("continued060",None)
        if self.persist():
            if self.project.get("hardware")!=before[0].get("hardware") or self.wiring!=before[1]:
                self.reading060=None
                self.checked_zero060=self.just_reset060=False
            return True
        if previous:
            self.data["continued060"]=previous
        self.project, self.wiring = before
        self.data["wiring"] = self.wiring
        return False

    def commit(self, project, *, reset=False, wiring=None):
        if self.busy():
            return False
        if getattr(self,"stage060",None)=="main" and not rc_steps.mapped(project):
            self.error(self.T("P8 須保留為廢液。","P8 must stay assigned to waste."))
            return False
        before = self.project, self.wiring
        if not self._save_revision(project, self.wiring if wiring is None else wiring):
            return False
        self.undo_stack = [] if reset else (self.undo_stack + [before])[-40:]
        self.redo_stack.clear()
        self._draft_changed()
        self.notify(self.T("已儲存本機草稿。","Draft saved locally."))
        return True

    def _restore(self, source, target):
        if source and self.allowed():
            prior, wiring = source[-1]
            changed = wiring != self.wiring or any(
                prior["hardware"].get(k) != self.project["hardware"].get(k)
                for k in ("pump","valve","usbPairing"))
            if changed and not messagebox.askyesno("Microwell Flow",
                    self.T("此操作將同時恢復接線模式與連線設定。執行前請重新核對設備。是否繼續？",
                           "Restore wiring and connections together? Verify the devices before starting."),
                    default="no", parent=self.root):
                return
            before = self.project, self.wiring
            if self._save_revision(prior, wiring):
                target.append(before)
                source.pop()
                self._draft_changed()

    def undo(self):
        self._restore(self.undo_stack, self.redo_stack)

    def redo(self):
        self._restore(self.redo_stack, self.undo_stack)

    def open(self):
        if not self.allowed():
            return
        path = filedialog.askopenfilename(parent=self.root, filetypes=[("JSON", "*.json")])
        if not path:
            return
        try:
            f = Path(path)
            if f.stat().st_size > 16 * 1024 * 1024:
                raise ValueError(self.T("檔案過大。","File too large."))
            text = f.read_text(encoding="utf-8-sig")
            raw = json.loads(text)
            if isinstance(raw, dict) and raw.get("format") != "microwell-workflow":
                if migration.import_extra(self,raw):
                    return
            p = model.parse(text)
            p.setdefault("experiment", editor.fresh_experiment())
            if self.user060:
                p["experiment"]["operator"]=self.user060
            if not self.preview and any(p["hardware"][k].get("port","").upper() in ("COM904","COM905") for k in ("pump","valve")):
                raise ValueError(self.T("此檔案使用保留的連接埠，無法匯入實機設定。", "This file contains reserved ports and cannot be imported for hardware use."))
            prompt = self.T("取代目前草稿及連線設定？開始前請重新核對兩個 COM 埠。",
                            "Replace draft and connections? Recheck both COM ports before starting.")
            if messagebox.askyesno(self.T("開啟流程","Load workflow"),
                    f"{p['name']}\n\n" + prompt, parent=self.root, default="no"):
                old_page, self.active = self.active, "protocol"
                if not self.commit(p):
                    self.active = old_page
        except Exception as err:
            self.error(err)

    def export(self):
        if not self.allowed():
            return
        try:
            safe_project=deepcopy(self.project)
            text = model.serialize(safe_project)
            path = filedialog.asksaveasfilename(parent=self.root, defaultextension=".json",
                                                filetypes=[("JSON","*.json")], initialfile="Microwell_Workflow.json")
            if path:
                storage.save_file(storage.require_export_path(path, self.path.parent.parent), text)
                self.notify(self.T("已匯出流程。","Workflow exported."))
        except Exception as err:
            self.error(err)

    def io(self, work, done):
        """Only one read, pairing, recovery or standalone STOP in flight."""
        if self.busy():
            return
        # A new hardware interaction invalidates the previous run's zero
        # for exit prompts, even when its result is unavailable. File-only
        # history browsing is independent of the controller.
        if self.active!="history" and self.status.get("state")=="completed":
            self.checked_zero060=False
        self.pending = True
        self.indicate()
        def execute():
            try:
                value = work()
            except Exception as err:
                self.io_queue.put((None, err))
            else:
                self.io_queue.put((done, value))
        try:
            Thread(target=execute, name="desktop-io", daemon=True).start()
        except Exception as err:
            self.pending = self.pump_active = self.homing051 = False
            self.test_cancel = None
            self.indicate()
            self.error(err)

    def confirm_step(self):
        now = self.live()
        checkpoint = now.get("checkpoint")
        if not checkpoint or now.get("state") != "running":
            return
        try:
            self.runner.confirm(now["runId"], checkpoint["stepId"])
            self.status = self.runner.snapshot()
        except (executor.ExecutionError, ValueError) as err:
            self.error(err)

    def start(self, project):
        # No network or queued commands. Only this event loop can start a job.
        if not self.allowed():
            return
        self.status = self.runner.snapshot()
        if shell040.unresolved(self):
            self.go("recovery")
            return
        if getattr(self,"stage060","main")!="main":
            return
        candidate = deepcopy(project)
        from desktop import plan070
        if not plan070.confirm_repeat(self,candidate):
            return
        folder = self.path.parent.parent
        try:
            from desktop import rate_policy
            issue = rate_policy.explain(candidate, self.lang)
            if issue:
                raise ValueError(issue)
            plan = model.plan(candidate)
            config = candidate["hardware"]
            executor.validate_connection(config, self.wiring)
            if (folder / manual034.PENDING).exists():
                raise ValueError("Review the pending valve selection in Manual tests.")
            if (folder / manual034.PUMP_PENDING).exists():
                raise ValueError("Review the pending pump stroke in Manual tests.")
        except Exception as exc:
            self.error(exc)
            return
        wiring, lang = self.wiring, self.lang
        # Only the two-adapter X1 profile needs a live, single-use identity check.
        if wiring != "isolated":
            self._review_start(candidate, plan)
            return
        if not devices.x1_candidate(config, wiring):
            self.io(lambda: manual034._bindings(config),
                    lambda binding: self._review_start(candidate, plan, binding=binding))
            return
        cancel = self.test_cancel = Event()
        self.notify(self.T("正在唯讀核對兩台設備。核對後才會顯示啟動確認。", 
                           "Reading both devices before the start review. No movement yet."))

        def reviewed(report):
            self.test_cancel = None
            self.indicate()
            self.test_log.append(report.text(lang))
            if cancel.is_set():
                self.notify(self.T("已取消核對，未啟動流程。", "Verification cancelled. No run started."))
                return
            if not report.passed or not report.check:
                self.error(report.summary)
                return
            check = report.check
            if not check.position:
                self.error("P0 is the reset position. Select a working port in Manual tests before starting.")
                return
            if check.compatibility and check.pump != (128, 4, 512, 256, 0):
                self.error("Verify the X1 profile, original USB adapters and working port before starting.")
                return
            origin=getattr(self,"resume_source060",None)
            if origin and (not resume060.unchanged(origin["candidate"],candidate)
                           or not check.compatibility or check.position!=origin["port"]
                           or check.binding!=origin["original"]["hardware"]["usbPairing"]):
                self.error(self.T("原實驗設備、孔位或流程已變更，請重新核對。","Resume devices, port or draft changed. Review again."))
                return
            self._review_start(candidate, plan, check if check.compatibility else None, check.binding)

        self.io(lambda: manual034.run(config, wiring, folder, cancel, lang), reviewed)

    def _review_start(self, candidate, plan, x1_check=None, binding=None):
        self.reviewing = True
        try:
            service_guard.require_clear(self.path.parent.parent, self.T)
            from desktop import rate_policy
            issue = rate_policy.explain(candidate, self.lang)
            if issue:
                raise ValueError(issue)
            ack = monitor.review(self, candidate, plan, x1_check=x1_check)
            if not ack:
                return
            if "autoP8Home" in ack and (ack["autoP8Home"] is not True
                                        or not monitor.can_offer_auto_home(self, candidate, plan, x1_check)):
                raise ValueError(self.T("本次 P8 自動光電復位條件不符，請重新核對。",
                                        "P8 auto Hard Return is unavailable. Review this run again."))
            if "autoCommResume" in ack and (ack["autoCommResume"] is not True
                                            or not monitor.can_offer_auto_comm(self, candidate, plan, x1_check)):
                raise ValueError(self.T("本次通訊異常後自動續跑條件不符，請重新核對。",
                                        "Auto-resume after communication faults is unavailable. Review this run again."))
            if "autoP1WasteRecovery" in ack and (
                    ack["autoP1WasteRecovery"] is not True or ack.get("confirmX1") is not True
                    or not monitor.can_offer_auto_p1_waste(self, candidate, plan, x1_check)
                    or (binding if binding is not None else candidate["hardware"].get("usbPairing")) != x1_check.binding):
                raise ValueError(self.T("本次 P1 轉 P8 復原條件不符，請重新核對。",
                                        "P1 to P8 recovery is unavailable. Review this run again."))
            if not self.consume060():
                return
            transient = binding is not None and "usbPairing" not in candidate["hardware"]
            if binding is not None:
                candidate["hardware"]["usbPairing"] = deepcopy(binding)
            if x1_check is not None:
                # Do not change the editable draft or saved pairing.
                # A workflow file cannot grant permission for this X1 profile.
                if ack.pop("confirmX1", False) is not True:
                    raise ValueError("Verify the X1 profile, original USB adapters and working port before starting.")
                self.status = self.runner.start(candidate, ack, x1_check=x1_check)
            else:
                self.status = self.runner.start(candidate, ack)
            self.transient_pairing = (self.status["runId"], deepcopy(binding)) if transient else None
            self.last_sim = None
            self.hardware_live = True
            self.resume_source060=None
            self.data.pop("continued060",None)
            self.just_reset060=False
            self.checked_zero060=False
            self.reading060=None
        except Exception as exc:
            self.error(exc)
            return
        finally:
            self.reviewing = False
        self.active = "run"
        self.refresh()
        self.notify(self.T("實機執行中　·　按 F12 可要求停止。", "Hardware running   ·   Press F12 to request a stop."))

    def stop(self):
        if getattr(self,"stage060",None)=="working":
            self.notify(self.T("強制復位無法中斷，請持續監看。","Hard Return cannot be interrupted. Keep monitoring."),True)
            return
        if self.test_cancel:
            self.test_cancel.set()
            if getattr(self,"read_only071",False):
                self.notify(self.T("已要求取消唯讀核對，請等待結果。","Read-only check cancellation requested. Wait for the result."),True)
                return
            if self.homing051:
                self.notify(self.T("已要求取消監看。已送出的強制復位無法用 F12 停止，請在現場確認設備狀態。",
                                   "Monitor cancellation requested. F12 cannot stop a Hard Return already sent. Check the pump in person."), True)
                return
            if self.pump_active:
                self.notify(self.T("已要求停止。正在核對柱塞位置。", 
                                   "Stop requested. Checking plunger position."), True)
                return
            self.notify(self.T("已要求取消後續通訊。已送出的切閥動作仍可能完成。",
                               "Cancelling further I/O. A sent selection may still complete."), True)
            return
        if self.hardware_live:
            # The runner alone owns motion cancellation and the STOP acknowledgement.
            home = self.status.get("autoP8Homing")
            self.status = self.runner.stop()
            if self.callback:
                self.callback()
            if home or self.status.get("autoP8Homing") or self.status.get("autoP8HomeUnconfirmed"):
                self.notify(self.T("已要求取消後續流程。F12 無法中止已送出的復位，請在現場確認停穩。",
                                   "Cancellation requested. F12 cannot stop a sent Hard Return. Check for physical stop."), True)
                return
            self.notify(self.T("已要求停止，請核對停機狀態。",
                               "Stop requested. Verify the stopped state."), True)
            return
        if self.pending or self.reviewing:
            self.notify(self.T("通訊中，尚未送出停止指令。", "Communication busy. STOP was not sent."), True)
            return
        if self.preview:
            self.notify(self.T("目前沒有進行中的動作。", "No action in progress."))
            return
        c = deepcopy(self.project["hardware"])
        try:
            params = devices.connection_guard(c, self.wiring, "pump", self.T)
            binding = devices.stop_binding(self, c)
        except (ValueError, KeyError) as err:
            self.error(err)
            return
        desc = self.T("向已套用的幫浦送出停止指令？請核對連接埠與站號。",
                      "Send STOP to the saved pump? Verify the port and address.")
        if service_guard.pending(self.path.parent.parent):
            desc += self.T("\n強制復位期間幫浦不接受停止指令，請確認實際狀態。",
                           "\nThe pump ignores STOP during Hard Return. Verify the physical state.")
        if not messagebox.askyesno("Microwell Flow", f"{desc}\n{params['port']}  ·  ID {params['address']}",
                                   parent=self.root, default="no"):
            return

        def received(result):
            ok = result.get("command_acknowledged") is True
            self.notify((self.T("幫浦已回覆 STOP，請人工確認設備已停止。",
                                "STOP acknowledged. Check the pump physically.") if ok else
                         self.T("未確認 STOP，請立即檢查設備。","STOP not confirmed. Check devices.")), True)
        self.io(lambda: hardware.stop_pump(**params, usb_pairing=binding), received)

    def poll(self):
        try:
            self.messages060()
            if self.pending:
                try:
                    done, result = self.io_queue.get_nowait()
                except Empty:
                    return
                self.pending = False
                self.status = self.runner.snapshot()
                self.indicate()
                if done:
                    done(result)
                    if self.finished060:
                        return
                else:
                    self.pump_active = self.homing051 = False
                    self.test_cancel = None
                    self.indicate()
                    self.error(result)
            if self.hardware_live:
                self.status = self.runner.snapshot()
                if (self.status["state"] in executor.ACTIVE
                        and getattr(self, "_auto_home_visible", False) != bool(self.status.get("autoP8Homing"))):
                    self.indicate()
                if self.status["state"] not in executor.ACTIVE:
                    self.hardware_live = False
                    # The immutable result may arrive before asynchronous
                    # diagnostics settle. Poll the closing worker once more.
                    self.finalizing077 = self.status.get("runId")
                    self.checked_zero060=bool(self.status["state"]=="completed" and self.status.get("pumpPositionUl")==0)
                    if history.add(self, self.status):
                        self.persist()
                    self.indicate()
                    if self.status.get("recoveryRequired"):
                        from desktop import quick070
                        from desktop import guidance077
                        from outcome080 import saved as schedule_saved
                        if schedule_saved(self.status):
                            self.notify(self.T("排程已結束，末次排液量待核實。機台仍鎖定。",
                                               "Schedule ended. Final volume unverified. Equipment locked."))
                        elif self.status.get("autoP8HomeUnconfirmed"):
                            self.notify(self.T("P8 復位結果未核實，請先在現場確認兩機停穩，再開啟「檢查與復原」。",
                                               "P8 Hard Return unverified. Check both devices physically before opening Recovery."),True)
                        elif self.active=="run" and guidance077.eligible(self,self.status):
                            self.notify(self.T("排液中斷，請留在本頁等候唯讀核對。","Dispense interrupted. Stay here for a read-only check."),True)
                        elif self.active=="run" and quick070.level(self.status)==quick070.REVIEW:
                            self.notify(self.T("排液中斷，請留在此頁確認設備狀態。","Dispense interrupted. Review the machine on this page."),True)
                        else:
                            self.notify(self.T("狀態未確認，請開啟「檢查與復原」。",
                                               "Open Recovery to review the interruption."), True)
            if getattr(self,'finalizing077',None):
                worker=getattr(self.runner,'thread',None)
                if not worker or not worker.is_alive():
                    rid,self.finalizing077=self.finalizing077,None
                    if self.status.get('runId')==rid and not self.hardware_live:
                        last=self.runner.snapshot()
                        if last.get('runId')==rid:
                            self.status=last
            if self.callback:
                self.callback()
            if self.stage060=="main":
                self.update_strip060()
                if self.active in ("run","recovery"):
                    shell040.location(self)
            if self.closing060 and not self.busy():
                self.closing060=False
                self.root.after_idle(self.close)
        finally:
            if not self.finished060 and self.root.winfo_exists():
                self.poll_job060=self.root.after(200, self.poll)

