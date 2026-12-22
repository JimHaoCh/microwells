"""Session transitions. Only the Tk thread may approve motion or change pages."""
from copy import deepcopy
from datetime import datetime
from queue import Queue, Empty
from threading import Event
from tkinter import messagebox
from uuid import uuid4

import executor
import manual034
import pump036
import service_guard
from desktop import (welcome060 as welcome, position063, naming060, editor, storage, model, shell040,
                     station060 as station, pending060 as old, resume060 as resume, rc_steps)
from desktop.errors import message


def stamp():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _probe(args):
    project, wiring, folder, runner, cancel, lang = args
    active = runner.snapshot().get("recoveryRequired")
    locked = (active or service_guard.pending(folder) or any(
        (folder / k).exists() for k in (manual034.PENDING,pump036.PENDING)))
    legacy = bool(locked and not station.blocked(folder))
    read = (old.inspect_pending if legacy else station.inspect_station)(*args)
    read.update(time=datetime.now().strftime("%H:%M:%S"),pending=legacy,
                station_lock=bool(not legacy and read["blocked"]))
    offer = resume.preview(runner,project,wiring,lang) if active else None
    if offer and offer["eligible"] and (read["port"]!=offer["port"] or read["position"] or read["target"]):
        offer.update(eligible=False,reason=pump036.Report(lang).tr(
            "目前孔位或零點不符，無法接續。","Port or zero mismatch. Cannot resume."))
    return read,offer


def _healthy(r):
    return bool(r and not r["moving"] and not r["alarm"] and r["port"]==r["valve_target"])


def _zero(r):
    return _healthy(r) and r["position"]==r["target"]==0 and not r["blocked"]


def _equal(a,b):
    return a and b and a["_reading"]==b["_reading"] and all(
        a.get(k)==b.get(k) for k in ("pending","station_lock","phase","can_reset","blocked"))


def _backup(path,project):
    if project["steps"]:
        name=datetime.now().strftime("%Y%m%d-%H%M%S-")+uuid4().hex[:8]+".json"
        storage.save_file(path.parent/"SavedDrafts"/name,model.serialize(project))


class Session:
    def init060(self):
        self.stage060="check"
        self.active="gate"
        self.operators060=[n for n in self.data.get("operators060",[]) if isinstance(n,str) and n.strip()][:40]
        if not self.operators060:
            for row in self.data.get("history",[])[:40]:
                op=(row.get("experiment") or {}).get("operator")
                if op and op not in self.operators060:
                    self.operators060.append(op)
        self.resume060=self.keep060=self.pump_only060=False
        self.reading060=self.resume_offer060=self.resume_source060=None
        self.problem060=""
        self.exiting060=self.closing060=self.finished060=self.dialog060=False
        self.queue060=Queue()
        self.just_reset060=False
        self.user060=None
        self.initial060=not self.path.exists()
        self.checked_zero060=False
        self.session_identity060=None
        self.initial060=self.initial060 or self.data.get("first060") is True
        if self.initial060:
            self.data["first060"]=True
        if self.data.get("continued060") is not None:
            try:
                self.project,self.data,self.resume_source060=resume.restore_draft(
                    self.path,self.project,self.data,self.runner)
            except (ValueError,OSError,TypeError,KeyError,RecursionError):
                self.problem060=self.T("上次接續資訊無法核對。僅保留舊稿，重新建立空白流程。",
                                       "Continuation proof invalid. The old draft will be archived. Start a blank draft.")
                _backup(self.path,self.project)
                self.project=editor.blank_project(self.project,self.T)
                self.data.pop("continued060",None)
                self.data["first060"]=self.initial060=True

    def identity060(self,r):
        c=r["_reading"]._evidence.check
        return (deepcopy(c.binding),c.pump,c.valve,c.capacity)

    def check_identity060(self,r):
        if self.session_identity060 and self.identity060(r)!=self.session_identity060:
            raise ValueError(self.T("與本次確認的設備或 USB 接線不符。請回到機台狀態重新核對。",
                                    "Devices or USB adapters changed. Return to Machine check."))

    def page060(self,phase,page):
        self.stage060=phase
        self.active=page
        self.callback=self.guard=None
        self.shell()
        self.refresh()

    def back060(self):
        if not self.allowed():
            return
        self.pump_only060=False
        self.checked_zero060=False
        self.reading060=self.resume_offer060=None
        self.problem060=""
        self.page060("check","gate")

    def schedule060(self):
        # Inspect only previously configured ports. Never move hardware at launch.
        cfg=self.project["hardware"]
        if not self.problem060 and all(cfg[k]["port"].strip() for k in ("pump","valve")) and not shell040.unresolved(self):
            self.root.after_idle(self._first_read060)

    def _first_read060(self):
        if self.active=="gate" and not self.busy() and not self.reading060 and not self.dialog060:
            self.read060()

    def _arguments060(self,cancel):
        return (deepcopy(self.project),self.wiring,self.path.parent.parent,self.runner,cancel,self.lang)

    def _work060(self,job,done,*,motion=False,approved_draft=False):
        if self.busy() or self.finished060:
            return
        cancel=Event()
        self.test_cancel=cancel
        self.homing051=motion
        args=self._arguments060(cancel)
        def work():
            try:
                return job(args),None
            except Exception as exc:
                return None,exc
        def receive(pair):
            result,exc=pair
            self.test_cancel=None
            self.homing051=False
            self.status=self.runner.snapshot()
            self.indicate()
            if exc is not None or (cancel.is_set() and not (approved_draft and result and result[1] is not None)):
                self.problem060=message(self.lang,exc) if exc is not None else self.T(
                    "已取消檢查。請確認設備狀態。","Check cancelled. Inspect the equipment.")
                self.reading060=self.resume_offer060=None
                self.exiting060=False
                self.checked_zero060=False
                if self.stage060=="working":
                    self.page060("check","gate")
                elif self.active=="gate":
                    self.refresh()
                if exc is not None:
                    self.error(self.problem060)
                return
            done(result)
        self.io(work,receive)
        if not self.pending and self.stage060=="working" and not self.homing051 and not self.finished060:
            self.exiting060=False
            self.page060("check","gate")

    def read060(self):
        if self.active!="gate" or self.busy():
            return
        self.reading060=self.resume_offer060=None
        self.problem060=self.T("正在唯讀核對兩台設備…","Reading both devices…")
        self.refresh()
        self._work060(_probe,self.received060)

    def received060(self,result):
        self.reading060,self.resume_offer060=result
        if self.resume_source060 and not self.resume_offer060 and not self.reading060.get("pending"):
            self.resume_offer060=dict(self.resume_source060)
            self.resume_offer060["reason"]=self.T(
                "已保留接續草稿，請核對原孔位及零點後手動啟動。",
                "Continuation draft saved. Verify port and zero before starting manually.")
        if not self.reading060["_reading"]._evidence.check.standalone:
            self.session_identity060=self.identity060(self.reading060)
        self.test_log.append(self.reading060.get("trace",""))
        self.problem060=""
        if not rc_steps.mapped(self.project):
            self.problem060=self.T("請至連線設定核實 P8 廢液指派。","Verify the P8 waste assignment in Connections.")
        self.refresh()

    def review_reset060(self):
        r=self.reading060
        T=self.T
        if self.busy() or not r or not r.get("station_lock"):
            return
        if not messagebox.askyesno(T("唯讀核對","Read-only review"),T(
            "請核實已停穩，實際閥位與柱塞位置均符合回讀。若已送出復位，請確認機械零點。只核對，不重送。是否結案？",
            "Verify physical stop, port and plunger position. If homing was sent, confirm physical zero. Review without retry?"),
            parent=self.root,default="no"):
            return
        def review(args):
            station.review_station(*args,r,confirmed=True)
            return _probe(args)
        self._work060(review,self.received060)

    def single060(self):
        if self.busy() or self.active!="gate":
            return
        T=self.T
        if not messagebox.askyesno(T("柱泵單接","Standalone pump"),T(
            "僅供實體未接八通閥的柱泵。將先唯讀核對，只開放柱泵測試。是否繼續？",
            "For a physically isolated pump only. Verify read-only and enter pump tests?"),parent=self.root,default="no"):
            return
        def verify(args):
            p,w,f,run,cancel,lang=args
            if run.snapshot().get("recoveryRequired") or service_guard.pending(f):
                raise ValueError(T("請先完成中斷復原。","Review the interrupted action first."))
            marker=f/pump036.PENDING
            if marker.exists():
                pending=old.inspect_pending(*args)
                if (pending["_reading"]._evidence.check.standalone and pending["kind"]=="manual"
                        and not pending["alarm"] and not pending["moving"]):
                    return pending
                raise ValueError(T("請先核對原行程。","Review the original stroke first."))
            rep=pump036.run(p["hardware"],w,f,cancel,lang,standalone=True)
            if not rep.passed or not rep.check:
                raise ValueError(rep.summary)
            return rep
        def enter(rep):
            self.test_log.append(rep["trace"] if isinstance(rep,dict) else rep.text(self.lang))
            self.pump_only060=True
            self.page060("single","manual")
        self._work060(verify,enter)

    def continue060(self):
        if self.busy() or self.active!="gate":
            return
        prior,offer=self.reading060,self.resume_offer060
        T=self.T
        if not _healthy(prior) or prior["position"]!=prior["target"] or prior.get("station_lock"):
            return
        if self.resume_source060 and (prior["port"]!=self.resume_source060["port"] or prior["position"]):
            self.error(T("原孔位或零點已變動，請重新核對。","Original port or zero changed. Check the devices."))
            return
        pending=prior["pending"]
        if pending:
            if not offer or not offer["eligible"]:
                return
            if not messagebox.askyesno(T("接續實驗","Resume experiment"),
                    offer["reason"]+"\n\n"+T(
                    "請核實原機台及接線、實際停機、孔位與機械零點均未改變。是否結案原紀錄並載入剩餘步驟？此操作不會啟動設備。",
                    "Confirm the original devices, connections, physical stop, port and valid zero. Close the old record and load remaining steps without motion?"),
                    parent=self.root,default="no"):
                return
        before_data=deepcopy(self.data)
        def recheck(args):
            now,fresh=_probe(args)
            if not _equal(now,prior):
                raise ValueError(T("設備已變動，請重新檢查。","Devices changed. Read again."))
            if pending:
                if not fresh or fresh!=offer:
                    raise ValueError(T("原行程已變動。","Run record changed."))
                p,w,folder,runner,cancel,lang=args
                _backup(self.path,p)
                staged=resume.stage_draft(self.path,p,before_data,offer)
                try:
                    resume.approve(runner,p,w,offer,cancel,lang,confirmed=True)
                except Exception:
                    if runner.snapshot().get("recoveryRequired"):
                        storage.save(self.path,p,before_data)
                        raise
                    # A released marker must never restore the full prior protocol.
                    resume.restore_draft(self.path,*staged,runner)
                return now,staged
            return now,None
        def done(pair):
            now,draft=pair
            if draft is not None:
                self.resume_source060=offer
                self.project,self.data=draft
                self.undo_stack.clear()
                self.redo_stack.clear()
                self.initial060=False
            self.session_identity060=self.identity060(now)
            self.checked_zero060=(now["position"]==now["target"]==0)
            self.just_reset060=False
            self._name060(keep=not self.initial060)
        self._work060(recheck,done,approved_draft=True)

    def _name060(self,keep):
        self.released_port081=None
        self.keep060=keep
        self.resume060=bool(self.resume_source060 and keep)
        self.page060("names","names")

    def finish_names060(self,ports,operator):
        if self.busy() or self.stage060!="names" or self.active!="names":
            return
        if shell040.unresolved(self):
            self.back060()
            return
        T=self.T
        before=deepcopy(self.data)
        try:
            naming060.check(ports,operator,T,self.project["ports"] if self.resume060 else None)
            draft=deepcopy(self.project) if self.keep060 else editor.blank_project(self.project,T)
            draft.setdefault("experiment",editor.fresh_experiment())["operator"]=operator
            draft["ports"]=deepcopy(ports)
            if draft["ports"]!=self.project["ports"]:
                draft.pop("inventory",None)
            model.validate(draft,allow_empty=True)
            if not self.keep060 and not self.initial060:
                _backup(self.path,self.project)
            ops=[operator]+[name for name in self.operators060 if name!=operator][:39]
            self.data.pop("first060",None)
            self.data["operators060"]=ops
            self.data["handover060"]=dict(operator=operator,name=draft["name"],exit="active",time=stamp())
            if not self.resume060:
                self.data.pop("continued060",None)
            storage.save(self.path,draft,self.data)
        except Exception as exc:
            self.data=before
            self.error(T("無法套用。請核對既有流程與孔位功能。","Cannot apply. Check steps and port roles.")+"\n"+str(exc))
            return
        self.initial060=False
        self.user060=operator
        self.operators060=ops
        self.project=draft
        self.undo_stack.clear()
        self.redo_stack.clear()
        self._dismissed_run=self.status.get("runId")
        self.page060("main","protocol")

    def _progress060(self,text):
        self.queue060.put(("progress",text))

    def _physical060(self,cancel):
        reply=Queue(maxsize=1)
        self.queue060.put(("physical",reply))
        while not cancel.is_set():
            try:
                return reply.get(timeout=.15)
            except Empty:
                continue
        return False

    def messages060(self):
        while True:
            try:
                kind,value=self.queue060.get_nowait()
            except Empty:
                break
            if kind=="physical":
                ok=False
                try:
                    if self.stage060=="working" and self.homing051:
                        ok=messagebox.askyesno(self.T("中斷紀錄結案","Close interrupted record"),self.T(
                            "已回讀 P8、位置與目標皆為 0 µL。請在現場確認兩機已停穩並達機械零點，是否結案？",
                            "P8 and 0 / 0 µL read back. Have you verified physical stop and mechanical zero?"),
                            parent=self.root,default="no") is True
                finally:
                    value.put(ok)
            elif self.stage060=="working":
                self.progress060.configure(text=value)

    def start_reset060(self):
        if self.active=="gate" and not self.busy() and not self.dialog060:
            r=self.reading060
            if not _healthy(r) or not r.get("can_reset"):
                return
            self.dialog060=True
            try:
                if welcome.ask_motion(self,False) is True:
                    self._reset060(False,r)
            finally:
                self.dialog060=False

    def _reset060(self,closing,previous=None):
        T=self.T
        if self.busy() or self.pump_only060:
            return
        from desktop import quick070
        if quick070.related(self.runner.snapshot()):
            self.notify(T("請先至檢查與復原核對越界紀錄。","Review the out-of-range interruption in Check & recovery first."), True)
            return
        self.exiting060=closing
        self.checked_zero060=False
        self.page060("working","working")
        def action(args):
            r=previous
            if r is None:
                r,_=_probe(args)
            if closing:
                self.check_identity060(r)
            if not _healthy(r) or r["station_lock"] or not r.get("can_reset"):
                raise ValueError(T("無法確認復位條件。請先重新檢查或使用進階復原。",
                                   "Cannot verify reset conditions. Read devices or open recovery."))
            if r["pending"]:
                out=old.reset_pending(*args,r,self._progress060,confirmed=True,
                                      confirm_zero=lambda:self._physical060(args[4]))
            else:
                out=station.reset_station(*args,r,self._progress060,confirmed=True)
            if not _zero(out) or out["port"]!=8:
                raise ValueError(T("P8 或零點未確認，請核對設備。","P8 or zero unverified. Inspect the equipment."))
            return out
        def complete(result):
            self.session_identity060=self.identity060(result)
            self.test_log.append(result.get("trace",""))
            self.reading060=self.resume_offer060=self.resume_source060=None
            self.data.pop("continued060",None)
            self.checked_zero060=self.just_reset060=True
            if closing:
                self.finish_exit060("clean")
            else:
                self._name060(False)
        self._work060(action,complete,motion=True)

    def consume060(self):
        """Persist the end of continuation eligibility *before* any unrelated write."""
        if self.data.get("continued060") is not None:
            prior=self.data.pop("continued060")
            if not self.persist():
                self.data["continued060"]=prior
                return False
        self.resume_source060=None
        self.checked_zero060=False
        return True

    def finish_exit060(self,mode):
        if self.finished060 or self.busy():
            return
        prior=self.data.get("handover060",{})
        self.data["handover060"]=dict(operator=self.user060 or prior.get("operator") or
            self.project.get("experiment",{}).get("operator",""),name=self.project["name"],exit=mode,time=stamp())
        if not self.persist() and not messagebox.askyesno("Microwell Flow",
                self.T("草稿未儲存。仍要關閉嗎？","Draft not saved. Exit anyway?"),default="no",parent=self.root):
            self.exiting060=False
            self.page060("check","gate")
            return
        self.runner.shutdown()
        self.finished060=True
        if getattr(self,"poll_job060",None):
            self.root.after_cancel(self.poll_job060)
        self.root.destroy()

    def close(self):
        if self.finished060 or self.dialog060:
            return
        T=self.T
        if (self.stage060=="working" or self.homing051
                or (self.hardware_live and self.runner.snapshot().get("autoP8Homing") is True)):
            self.notify(T("程序尚未結束，請勿中斷。","Operation in progress. Do not interrupt."),True)
            return
        if self.pending or self.reviewing or self.hardware_live or self.runner.snapshot()["state"] in executor.ACTIVE:
            if self.test_cancel or self.hardware_live:
                self.stop()
                if self.hardware_live and (self.status.get("autoP8Homing") or self.status.get("autoP8HomeUnconfirmed")):
                    # The worker may have committed the return since the snapshot.
                    return
                self.closing060=True
            self.notify(T("請等待操作停止並核對設備。","Wait for the operation to stop and check equipment."),True)
            return
        self.dialog060=True
        try:
            if self.guard and not self.guard():
                return
            allow_zero=self.checked_zero060 and not shell040.unresolved(self)
            action=welcome.exit_choice(self,allow_zero)
            if action=="skip":
                self.finish_exit060("skip")
            elif action=="reset" and not self.pump_only060:
                if welcome.ask_motion(self,True) is True:
                    self._reset060(True)
            elif action=="zero" and allow_zero:
                def check(args):
                    r,_=_probe(args)
                    self.check_identity060(r)
                    if not _zero(r) or r["pending"]:
                        raise ValueError(T("無法確認零點。請檢查設備或選擇強制復位。","Zero not verified. Check devices or select Hard Return."))
                    return r
                self._work060(check,lambda r:self.finish_exit060("clean"))
        finally:
            self.dialog060=False

    def update_strip060(self):
        if not hasattr(self,"strip060"):
            return
        T=self.T
        status=self.status
        note=T("上次核對","Last check")
        port=pos=None
        invalid=position063.short_notice(status,T,compact=True)
        checking=""
        if self.hardware_live:
            # Use the same age and validity rules as the diagram. While an
            # endpoint is under review, a cached zero must not look confirmed.
            from desktop.flowstate import frame
            from desktop.monitor import _returning
            live=frame(status)
            port,pos=live.valve,live.piston
            note=T("執行回報","Run")
            if status.get("autoP8Homing"):
                invalid=""
                checking=T("P8 光電復位中","P8 Hard Return")
            elif status.get("pumpVerification")=="reviewing_zero":
                checking=T("零點核對中","Checking zero")
            elif _returning(status):
                checking=T("回零確認中","Checking zero return")
            elif status.get("state")=="running" and status.get("pumpVerification")=="checking_release":
                checking=T("停穩核對中","Checking stop")
            elif status.get("pumpVerification")=="rechecking":
                checking=T("正在重新讀取","Rechecking")
            elif status.get("state")=="stopping":
                checking=T("停機待核實","Stop unconfirmed")
            elif pos is None:
                checking=T("等待回讀","Awaiting readback")
        elif status.get("autoP8HomeUnconfirmed") and status.get("recoveryRequired"):
            note=T("中斷紀錄","Interruption")
            invalid=T("P8 復位未核實","P8 return unverified")
        elif self.active=="manual":
            invalid=""
            sample=getattr(self.page,"check",None)
            if sample:
                pos=sample.position
                port=sample.port
        elif self.reading060 and not self.pending:
            invalid=""
            pos=self.reading060.get("position")
            port=self.reading060.get("port")
        elif self.active=="run" and status.get("state")=="completed":
            port=status.get("valvePort")
            pos=status.get("pumpPositionUl")
        elif invalid:
            note=T("中斷紀錄","Interruption")
        reading=f"P{port}" if port is not None else "—"
        amount=invalid or checking or (f"{pos} µL" if pos is not None else "—")
        # Ports and wiring belong to Devices. Never label an idle reading as live.
        owner=T("操作者 ","Operator ")+welcome._short(self.user060,18) if self.user060 else ""
        report=note+"   "+reading+"   /   "+amount
        if invalid or self.hardware_live or self.active in ("manual","run","recovery"):
            text=report if invalid or checking or port is not None or pos is not None else owner
        else:
            text=owner
        if self.strip060.cget("text")!=text:
            self.strip060.configure(text=text)
