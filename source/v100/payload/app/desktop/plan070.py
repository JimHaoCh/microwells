"""Local progress panel. No device API, no start or unlock authority."""
from datetime import datetime
import tkinter as tk
from tkinter import ttk,messagebox
from run_record import validate_run_id
from desktop import progress070 as progress, quick070, responsive061 as sizing, verify064
from desktop.widgets import WHITE,MUTED,TEAL,AMBER,INK,RED,button,label,row


def offer(app, run_id=None):
    """Presence is not eligibility. Validation is repeated on approval."""
    try:
        rec=app.runner.record
        key=progress.latest(rec) if run_id is None else run_id
        validate_run_id(key)
        return (not getattr(app,"preview",False) and not rec.runs.is_symlink()
                and (rec.runs/(key+".progress.json")).is_file())
    except (AttributeError,OSError,ValueError,TypeError):
        return False


def confirm_repeat(app,candidate):
    """Warn when the *whole original* would run again after a reviewed fault."""
    if not hasattr(app,"project") or getattr(app,"preview",False):
        return True
    damaged=False
    try:
        rec=app.runner.record
        key=progress.latest(rec)
        if key is None or not (offer(app,key) or completed(app,key)):
            return True
        if (rec.runs/(key+".manifest.json")).is_file() and not offer(app,key):
            return True
        try:
            view=progress.inspect(rec,key)
            damaged=not view["sealed"]
            if not damaged and not view["summary"].get("positionAnomaly"):
                return True
            original=view["original"]
        except progress.handoff._BAD:
            damaged=True
            _,original,_=progress.handoff._snapshot(lambda suffix:rec.runs/(key+suffix),key)
        # Changes of operator, run name or inventory do not make the same
        # sequence a different set of transfers.
        if original["steps"]!=candidate["steps"]:
            return True
    except progress.handoff._BAD:
        if not damaged:
            return True
    if damaged:
        return messagebox.askyesno(app.T("前次行程無法核對","Previous transfers unknown"),
            app.T("前次紀錄不完整，無法判定哪些行程已執行。繼續會從第一步開始，可能重複輸送。確定已核對現場並要開始新實驗？",
                  "Prior records are incomplete. Starting at step one could repeat a transfer. Have you checked the site and decided to start a new experiment?"),
            parent=app.root,default="no") is True
    return messagebox.askyesno(app.T("確認重新開始","Confirm new run"),
        app.T("這是上次中斷的完整流程，已做過的抽排也會重做。若要檢視剩餘草稿，請選「否」並開啟實驗紀錄。確定要從第一步重新開始新實驗？",
        "This full workflow includes previously attempted transfers. Choose No and open History for stroke review. Start a new experiment from the first step?"),
        parent=app.root,default="no") is True


def _display(view,T,decided=False):
    """Present controller endpoints separately from the requested volume."""
    names={"aspirate":T("抽液","Draw"),"dispense":T("排液","Dispense"),
           "wait":T("等待","Wait"),"checkpoint":T("人工確認","Confirm")}
    for r in view["rows"]:
        s=view["original"]["steps"][r["step"]-1]
        action=names[r["direction"]]
        if r["direction"] in ("wait","checkpoint"):
            action+="  "+s["label"]
        elif r["phase"]=="conditioning":
            action=T("預洗","Condition ")+action
        elif r["phase"]=="chip_rinse":
            action=T("晶片清洗","Rinse ")+action
        elif r["phase"]=="wash":
            action=T("清洗","Wash ")+action
        state=r["state"]
        note={"verified":T("已核實","Verified"),"future":T("尚未執行","Not started"),
              "unknown":T("無法判定","Unknown"),"pending":T("待判定","Unverified")}[state]
        if r.get("reviewed"):
            note=T("零點複核通過","Zero rechecked")
        if r.get("volumeUnverified"):
            note=T("液量待核實","Vol. unverified")
        if state=="pending" and decided:
            note=T("人工已判定","Operator reviewed")
        if r["index"]:
            amount=str(r["nominal"])
            end=str(r["actual"]) if r["actual"] is not None else "—"
        else:
            amount=f'{s["durationSec"]} s' if r['direction']=='wait' else "—"
            end="—"
        yield (str(r["step"]),str(r["index"] or "—"),action,
               f'P{r["port"]}' if r["port"] else "—",amount,end,note)


def _explain(view,candidate,approved,T):
    s=view["summary"]
    i=view["pending"]
    if view["completedSeal"] and s.get("state")=="completed":
        if verify064.comm_count(s) or verify064.diverted_count(s):
            return T("排程完成。","Schedule complete. ") + verify064.comm_note(T,s),MUTED
        return T("已完成。回讀位置只代表控制器數值。","Completed. Endpoints are controller readings."),TEAL
    if not view["sealed"]:
        return T("缺少完整結尾，只顯示已保存的紀錄。無法判定未記錄的動作，請勿重送。",
                 "Missing final evidence. Saved entries only. Unrecorded actions are unknown. Do not repeat."),RED
    if i is None:
        return T("若步驟已完整結束，請從機台狀態確認核對接續資格。","Use Machine check for a verified step boundary."),MUTED
    r=view["rows"][i]
    if r["direction"]=="aspirate":
        return T(f"第 {r['index']} 行程抽液中斷。核對 P{r['port']} 液體、原目標 {r['requested']} µL 和目前位置，勿補抽或直接排液。",
                 f"Draw {r['index']} interrupted. Check liquid at P{r['port']}, target {r['requested']} µL and current position. Do not repeat or dispense."),AMBER
    if approved:
        return T("已保存人工判定。原實驗仍為中斷，未追認輸送量。","Decision saved. The old run remains interrupted. No delivery credited."),TEAL
    if candidate is None:
        return T("只供檢視。請確認已核對解鎖、原紀錄及機台設定一致。無完整證據時不可推定本步已完成。",
                 "View only. Check recovery and original configuration. Missing evidence cannot establish completion."),AMBER
    if r["port"]==1:
        return T("P1 實際輸送量待確認。只有獨立核實該次晶片輸送結果，才可接受本行程。若不確定，請保留原紀錄，勿補打。",
                 "P1 volume is uncertain. Accept only with independent evidence of chip delivery. If unsure, keep the record. Do not compensate."),AMBER
    return T("請核實 P8 廢液流路、實際排出結果和剩餘空間。僅憑回到零點無法確認排廢成功。",
             "Verify the P8 waste line, discharge and remaining capacity. A zero reading alone does not prove discharge."),AMBER


def _adopt(app,view,*,approved=False):
    from desktop import session060,shell040
    if app.busy() or app.stage060 not in ("main","check") or shell040.unresolved(app):
        raise ValueError("Not ready for review.")
    T=app.T
    op=getattr(app,"user060",None) or app.project.get("experiment",{}).get("operator","")
    draft=progress.approve(app.runner,view,app.project,app.wiring,observed=True,operator=op,load_only=approved)
    if not draft["steps"]:
        app.notify(T("已保存人工判定，沒有剩餘步驟。","Decision saved. No steps remain."))
        return
    session060._backup(app.path,app.project)
    if "usbPairing" not in app.project["hardware"]:
        draft["hardware"].pop("usbPairing",None)
    if op and draft.get("experiment"):
        draft["experiment"]["operator"]=op
    if not app.commit(draft,reset=True):
        raise ValueError("Workspace unchanged")
    app.checked_zero060=app.just_reset060=False
    app.reading060=app.resume_offer060=None
    if app.stage060=="main":
        app.active="protocol"
        app.refresh()
    else:
        app.page060("check","gate")
    app.notify(T("已載入剩餘草稿。請重新核對設備與等待時間，再手動啟動。",
                 "Remainder loaded. Check devices and timing before a manual start."))


def preview_next(plan,T,approved=False):
    """Describe the proposed remainder, never imply it will run automatically."""
    if plan is None:
        return ""
    steps=plan["steps"]
    if not steps:
        return T("沒有剩餘步驟。僅保存人工判定。","No remaining steps. Only the decision will be saved.")
    from desktop.monitor import _step_caption
    item=steps[0]
    caption=_step_caption(T,item)
    if item["type"] in ("wash","chip_rinse"):
        count=int(item["cycles"])
        caption+=T(f"  ·  {count} 輪",f"  ·  {count} cycle(s)")
    if item["type"]=="infuse" and item.get("conditioningCycles"):
        caption=T(f"預洗至 P{item['wastePort']}，再注入",f"Condition to P{item['wastePort']}, then infuse")
    if item["type"]=="wait":
        caption+=T("（重新計時）"," (restarts in full)")
    intro=T("已核准的草稿","Reviewed draft") if approved else T("若確認本次排液結果","If this transfer is verified")
    return intro+T(f"  ·  剩餘 {len(steps)} 步。下一步為 {caption}",f"  ·  {len(steps)} step(s) left. Next is {caption}")


def open_review(app,run_id=None):
    if app.busy() or getattr(app,"preview",False):
        return
    T=app.T
    try:
        rec=app.runner.record
        view=progress.inspect(rec,progress.latest(rec) if run_id is None else run_id)
        plan=progress.propose(rec,view,app.project,app.wiring)
        approved=progress.reviewed(rec,view,plan)
        # The workspace is normally different after loading the draft.
        # A historical decision is visible but does not restore eligibility.
        if plan is None and view["sealed"] and view["pending"] is not None and (
                rec.runs/(view["id"]+".review070.json")).is_file():
            old=progress._remaining(view,view["rows"][view["pending"]])
            approved=progress.reviewed(rec,view,old)
        stamp=datetime.fromisoformat(view["started"]).astimezone().strftime("%Y-%m-%d  %H:%M")
        title=T("行程與剩餘草稿","Stroke review")
        win=tk.Toplevel(app.root,bg=WHITE,padx=16,pady=14)
        win.withdraw()
        win.title(title)
        win.transient(app.root)
        win.bind("<Escape>",lambda e:win.destroy())
        wrap=max(300,min(700,win.winfo_screenwidth()-120))
        label(win,title,14,INK,True).pack(anchor="w")
        label(win,stamp+"    "+view["id"][:8]+"    "+view["original"]["name"],10,MUTED,
              wraplength=wrap).pack(anchor="w",pady=(2,7))
        tip,color=_explain(view,plan,approved,T)
        label(win,tip,10,color,True,wraplength=wrap).pack(fill="x",pady=(0,6))
        next_hint=preview_next(plan,T,approved)
        if next_hint:
            label(win,next_hint,10,INK,True,wraplength=wrap).pack(fill="x",pady=(0,6))
        footer=row(win)
        footer.pack_configure(side="bottom")
        button(footer,T("關閉","Close"),win.destroy,"flat").pack(side="left")
        if plan is not None and not (approved and not plan["steps"]):
            pending=view["rows"][view["pending"]]
            chip=pending["port"]==1
            title2=(T("載入已核准草稿","Load reviewed draft") if approved else
                T("確認晶片輸送結果","Review chip delivery") if chip else T("確認排廢結果","Review waste discharge"))
            n=len(plan["steps"])
            next_text=(T(f"將備份原稿並載入剩餘 {n} 步。本行程不會再執行，請重新確認庫存和等待時間。",f"Back up the draft and load {n} remaining steps. This stroke will be excluded. Check inventory and timing.") if n else
                       T("這是最後一個行程。只儲存人工判定，不建立空白流程。","Last stroke. Save only the decision, without creating an empty draft."))
            def confirm():
                prompt=T(f"第 {pending['step']} 步，第 {pending['index']} 行程，P{pending['port']}。\n",
                         f"Step {pending['step']}, stroke {pending['index']}, P{pending['port']}.\n")
                if not approved:
                    prompt+=T("現場已停穩、零點有效、無異常發熱，且已獨立確認本次晶片輸送結果？" if chip else
                              "現場已停穩、零點有效、無異常發熱，且已確認本次排廢完成與廢液流路？",
                              "Physical stop, valid zero, no overheating and independently verified chip delivery?" if chip else
                              "Physical stop, valid zero, no overheating, correct waste path and verified discharge?")
                prompt+="\n"+T("解鎖後未再操作泵閥或更動管路，且已核對庫存？","No intervening device or tubing changes since release, and inventory checked?")
                prompt+="\n\n"+next_text+"\n"+T("保留原中斷紀錄，不啟動設備。若不確定，請選「否」。","Keeps the original fault. No motion. Choose No if unsure.")
                if messagebox.askyesno(title2,prompt,parent=win,default="no") is not True:
                    return
                win.destroy()
                try:
                    _adopt(app,view,approved=approved)
                except Exception:
                    app.error(T("紀錄或設備設定已變動，或無法儲存。請檢視原紀錄，未啟動設備。",
                                "Evidence changed or save failed. Review the original record. No start."))
            button(footer,title2,confirm,"review").pack(side="right")
        label(win,T("規劃量為原設定，終點為已核實的柱塞位置。實際輸送量須另行確認。",
                    "Planned amounts and verified piston endpoints do not establish delivery."),9,MUTED,wraplength=wrap).pack(side="bottom",fill="x",pady=5)
        frame=tk.Frame(win,bg=WHITE)
        frame.pack(fill="both",expand=True)
        cols=("step","stroke","action","port","amount","end","state")
        tree=ttk.Treeview(frame,columns=cols,show="headings",height=min(10,max(4,len(view["rows"]))),selectmode="browse")
        names=[T("步驟","Step"),T("行程","Stroke"),T("操作","Action"),T("孔位","Port"),T("規劃量／時間","Plan µL / s"),T("終點 µL","End µL"),T("狀態","Status")]
        for key,title,w in zip(cols,names,[50,60,165,56,108,91,146]):
            tree.heading(key,text=title)
            tree.column(key,width=int(w*sizing.scale_of(win)),minwidth=w,anchor="w" if key in ("action","state") else "center")
        for side,orient in (("right","vertical"),("bottom","horizontal")):
            bar=ttk.Scrollbar(frame,orient=orient,command=tree.yview if side=="right" else tree.xview)
            if side=="right":tree.configure(yscrollcommand=bar.set)
            else:tree.configure(xscrollcommand=bar.set)
            bar.pack(side=side,fill="y" if side=="right" else "x")
        tree.pack(fill="both",expand=True)
        tree.tag_configure("verified",foreground=TEAL)
        tree.tag_configure("pending",foreground=AMBER,background="#FFF2D9")
        for i,vals in enumerate(_display(view,T,approved)):
            tree.insert("", "end",iid=str(i),values=vals,tags=(view["rows"][i]["state"],))
        win.update_idletasks()
        w=min(win.winfo_reqwidth(),max(360,win.winfo_screenwidth()-72))
        h=min(win.winfo_reqheight(),max(320,win.winfo_screenheight()-104))
        x=max(0,(win.winfo_screenwidth()-w)//2)
        y=max(0,(win.winfo_screenheight()-h)//2-18)
        win.geometry(f"{w}x{h}+{x}+{y}")
        win.deiconify()
        win.grab_set()
        if view["pending"] is not None:
            tree.see(str(view["pending"]))
    except Exception:
        if "win" in locals():
            win.destroy()
        app.error(T("無法核對行程紀錄，請保留原檔。","Stroke record unavailable or inconsistent. Keep the original files."))


def completed(app,rid):
    try:
        validate_run_id(rid)
        path=app.runner.record.runs/(rid+".snapshot.json")
        if path.is_symlink() or path.parent.is_symlink():
            return False
        with path.open("rb") as fp:
            prefix=fp.read(240)
            return any(b'"appVersion": "'+v+b'"' in prefix for v in (b"0.7.0",b"0.7.1",b"0.7.2",b"0.7.3",b"0.7.4",b"0.7.5",b"0.7.6",b"0.7.7",b"0.7.8",b"0.7.9",b"0.7.10",b"0.7.11",b"0.7.12",b"0.7.13",b"0.7.14",b"0.8.0",b"0.8.1",b"0.8.2",b"0.8.3",b"0.8.4",b"0.8.5",b"1.0.0"))
    except (AttributeError,TypeError,OSError,ValueError):
        return False
