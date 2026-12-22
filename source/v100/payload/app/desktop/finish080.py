"""End a schedule without releasing equipment. No serial or actuation API."""
import outcome080
from desktop import guidance077, progress070, quick070
from desktop.widgets import tk, button, WHITE, INK, TEAL, AMBER


def sealed(record, s):
    """Reconcile the plan and sealed event at the point of display.

    No import, cached percentage, mutable editor project or stale UI row
    can be the source of a saved result. A service attempt supersedes
    this device-facing page, but never rewrites the experimental result.
    """
    if not outcome080.saved(s) or not guidance077.candidate(s):
        return False
    try:
        rid=s["runId"]
        path=record.runs/(rid+".recovery.jsonl")
        if path.exists() or path.is_symlink() or not record.interrupted(rid):
            return False
        view=progress070.inspect(record,rid)
        summary=view["summary"]
        return (view["sealed"] and view["pending"]==len(view["rows"])-1
                and view["completed"]==len(view["original"]["steps"])-1
                and view["rows"][-1]["index"]==s["strokeIndex"]==summary["strokeIndex"]
                and s["stepId"]==summary["stepId"] and s["interruptedPort"]==summary["interruptedPort"]
                and summary.get("scheduleOutcome")==outcome080.ENDED
                and outcome080.classify(view["original"],summary)==outcome080.ENDED)
    except progress070.handoff._BAD:
        return False


class EndPanel:
    """Visit-local choice. Only the secondary button opens guided recovery."""
    def __init__(self, app, frame, s, open_review):
        self.app, self.rid, self.open_review = app, s["runId"], open_review
        self.box=box=tk.Frame(frame,bg=WHITE)
        box.pack(fill="x")
        T, line=app.T, guidance077._text
        port=s["interruptedPort"]
        line(box,T("實驗排程已結束","Schedule ended"),INK,16,True)
        line(box,T(f"P{port} 最後一次排液量待核實",f"P{port} final dispense volume unverified"),AMBER,13,True)
        line(box,T("控制器回報已停止，位置仍異常。請在現場確認兩機停穩，勿依進度補液。",
                   "The controller reported a stop with an invalid position. Check both devices on site. Do not top up from the progress estimate."),INK)
        line(box,T("實驗紀錄已儲存。沒有後續步驟，未補液或重跑。",
                   "Run record saved. No remaining steps. No dose repeated."),TEAL,11,True)
        line(box,T("結束實驗會開啟本次紀錄。機台維持鎖定，下次操作前再復原即可。",
                   "End the experiment to view its record. The equipment stays locked until recovery before the next use."))
        self.end=button(box,T("結束實驗","End experiment"),self.finish,"primary")
        self.end.pack(fill="x",pady=(9,4))
        self.recover=button(box,T("機台復原","Recover equipment"),self.review,"normal")
        self.recover.pack(fill="x",pady=(1,4))

    def _current(self):
        a=self.app
        worker=getattr(a.runner,"thread",None)
        return (self.box.winfo_exists() and not a.busy() and a.active=="run" and a.stage060=="main"
                and getattr(a.page,"inline",None) is self and a.status.get("runId")==self.rid
                and not (worker and worker.is_alive()) and not quick070.home_pending(a.status)
                and not any(getattr(a,k,False) for k in ("dialog060","finished060","exiting060","closing060"))
                and outcome080.saved(a.status))

    def finish(self):
        if self._current():
            self.app.history_focus080=self.rid
            self.app.go("history")

    def review(self):
        if not self._current():
            return
        a=self.app
        if not guidance077.eligible(a,a.status) or not sealed(a.runner.record,a.status):
            a.go("recovery")
            return
        self.box.destroy()
        self.open_review()

    def update(self,s,grade):
        if not outcome080.saved(s) or s.get("runId")!=self.rid or not self.box.winfo_exists():
            return False
        state="disabled" if self.app.busy() else "normal"
        for action in (self.end,self.recover):
            action.configure(state=state)
        return True
