"""V0.7.1 inline view of the existing recovery controller.

A single, explicit on-site attestation can only request the existing guarded
read-only release. No device driver or independent marker logic lives here.
"""
from desktop import quick070 as quick, devices, rc_steps, verify064
from desktop.widgets import tk, label, button, row, card, AMBER, TEAL, INK, WHITE, MUTED, RED, BLUE
import service_guard
import manual034


def reason(app,s,r=None):
    """Explain a veto, never grant permission or infer hardware state."""
    T=app.T
    if not isinstance(s,dict):
        return T("未取得本次中斷紀錄。","No record for this interruption.")
    if quick.home_pending(s):
        return T("P8 光電復位結果未核實。先前 STOP 無法證明復位已停止，請先在現場確認停穩。",
                 "P8 Hard Return unverified. A prior STOP cannot confirm it stopped. Verify physical stop first.")
    if r:
        if r.alarm:
            return T("設備有警報。請先處理現場異常。","Device alarm. Check the site.")
        if r.motion != 0:
            return T("最新回讀未確認停止，請立即檢查現場。","Latest read does not confirm stop. Check now.")
        if r.position!=0 or r.target!=0:
            return T(f"柱塞與目標為 {r.position}／{r.target} µL，尚未同時回零。",
                     f"Plunger and target {r.position}/{r.target} µL. Both must be zero.")
        if r.port!=s.get("interruptedPort"):
            return T("目前閥位與中斷時不同。","Valve no longer at the interrupted port.")
        if getattr(getattr(r,"_evidence",None),"speed",None)!=(s.get("postStopReview") or {}).get("speed"):
            return T("速度回讀與上次核對結果不同。","Speed differs from the original check.")
    if (verify064.motion_risk(s) or s.get("postStopWarning")):
        return T("停止後仍有運動疑慮，請立即確認現場。","Motion after STOP cannot be excluded. Inspect immediately.")
    if s.get("stopError") or not s.get("stopAcknowledged"):
        return T("沒有可核實的 STOP 回覆。","STOP acknowledgement unavailable.")
    if s.get("interruptedMotion")!="dispense" or s.get("requestedTargetUl")!=0:
        return T("本次並非排液回零中斷，請依原程序復原。","This was not a return to zero. Use standard recovery.")
    if s.get("zeroReview"):
        return T("本次曾有其他越界或零點核對未通過。","An earlier anomaly or failed zero check needs review.")
    if (s.get("positionAnomaly") or {}).get("raw")!=26844:
        return T("本次不符合單次 26844 的條件。","Not an isolated 26844 event.")
    if (s.get("postStopReadback") or {}).get("reportedStopped") is not True:
        return T("STOP 後缺少兩次停止回報。","Two stop readings were not confirmed.")
    if (s.get("postStopReview") or {}).get("state")!="verified":
        return T("STOP 後三輪零點與原閥位未通過核對。","Three post-STOP zero and port checks were not verified.")
    if s.get("storageError"):
        return T("紀錄未完整保存。請保留原始檔。","Could not save complete records. Preserve the files.")
    if getattr(app,"wiring",None)!="isolated":
        return T("需要原本的雙 USB 獨立接線。","Original separate USB connections required.")
    try:
        record=app.runner.record
        key=s["runId"]
        from run_record import validate_run_id
        validate_run_id(key)
        if service_guard.pending(record.directory) or any((record.directory/f).exists() for f in
                (manual034.PUMP_PENDING,manual034.PENDING)):
            return T("另有手動操作或復位待核對。","A manual action or reset also needs review.")
        if not rc_steps.mapped(app.project):
            return T("P8 廢液設定待核對。","Check the P8 waste assignment.")
        if (record.runs/(key+".recovery.jsonl")).exists():
            return T("這筆中斷已有復原紀錄，請核對上次結果。","A recovery record exists. Review its outcome.")
        if not (record.runs/(key+".progress.json")).is_file():
            return T("缺少 V0.7 起的行程封存。舊版實驗須用原復原程序。",
                     "No V0.7 stroke archive. Older runs require standard recovery.")
        if not context(app,s) and getattr(app,"project",None):
            return T("原本的 COM 埠、USB 配對或設備設定不符。","Original COM ports, USB pairing or settings differ.")
    except (AttributeError,ValueError,OSError,TypeError,KeyError):
        return T("無法核實原始中斷紀錄。","Original interruption not verified.")
    return T("原始紀錄、機台識別或核對條件不符，請保留鎖定並檢視明細。",
             "Records, equipment identity or release conditions differ. Keep locked and inspect details.")


def current(p):
    a=p.app
    if (a.busy() or getattr(a,"preview",True) is not False or getattr(a,"starting",False)
            or any(getattr(a,k,False) for k in ("closing060","finished060","dialog060","exiting060"))
            or getattr(a,"revision061",0)!=p.revision071 or not p.body.winfo_exists()):
        return False
    if not p.embedded071:
        return a.active=="recovery" and a.page is p
    owner=p.embedded071
    return ((a.active=="gate" and a.stage060=="check" and a.page is owner) or
            (a.active=="run" and a.stage060=="main" and getattr(a.page,"inline",None) is owner))


def context(app,history):
    if (app.wiring!="isolated" or not rc_steps.mapped(app.project) or
            getattr(app,"problem060","") and app.active=="gate"):
        return False
    try:
        from executor import connection_details
        return connection_details(devices.recovery_hardware(app))==history["interruptedConnection"]
    except (TypeError,AttributeError,KeyError,ValueError):
        return False


def activate(p, token, reading, receipt):
    """Only the affirmative control for this view can supply this token."""
    if (not current(p) or token is None or token is not p.ticket071 or p.state!="ready"
            or p.grade!=quick.REVIEW or p.action!="unlock" or reading is not p.reading
            or not receipt or p.quick_proof!=receipt):
        return
    p.ticket071=None
    if (not context(p.app,p.history) or p._routing()!=((False,"",(),("unlock",)),quick.REVIEW)
            or not quick.fresh(p.history,p.app,reading,receipt)):
        p.keep(p.T("核對資料已改變，請重新檢查。","Evidence changed. Recheck."))
        return
    p._approval=(reading,"unlock")
    p.clicked071=reading
    try:
        p._run("unlock")
    finally:
        p._approval=None
        p.clicked071=None


class Inline:
    """Mount a read-only recovery check in Run or the initial machine check."""
    def __init__(self,app,frame):
        self.app,self.frame=app,frame
        self.panel=None

    def update(self,s,grade):
        if self.panel is None:
            if (grade!=quick.REVIEW or not quick.related(s) or self.app.preview
                    or self.app.busy() or not context(self.app,s)
                    or any(getattr(self.app,k,False) for k in ("closing060","finished060","dialog060","exiting060"))):
                return False
            from desktop import rc_panel
            self.panel=rc_panel.Panel(self.app,self.frame,embedded=self)
            canvas=getattr(self.app,"canvas",None)
            if canvas is not None:
                canvas.yview_moveto(0)
        p=self.panel
        if p.state=="released":
            return not s.get("recoveryRequired") and s.get("state")=="idle"
        if s.get("runId")!=p.history.get("runId") or not s.get("recoveryRequired"):
            return False
        if p.state=="ready" and p.grade==quick.REVIEW and not self.app.busy() and (
                grade!=quick.REVIEW or not context(self.app,s) or
                not quick.fresh(p.history,self.app,p.reading,p.quick_proof)):
            p.keep(p.T("核對資料已改變。保留鎖定。","Evidence changed. Lock retained."))
        return True


def _note(parent,text,color=INK,size=10,bold=False):
    w=label(parent,text,size,color,bold,wraplength=560)
    w.pack(fill="x",pady=(2,4))
    w.bind("<Configure>",lambda ev:w.configure(wraplength=max(160,ev.width-6)))
    return w


def _status(parent,p,released):
    T=p.T
    box=row(parent,pady=(6,7))
    for i,(title,value,color) in enumerate((
            (T("設備","Machine"),T("已解除鎖定","Unlocked") if released else T("已鎖定","Locked"),
             TEAL if released else AMBER),
            (T("原實驗","Original run"),T("已中斷","Interrupted"),INK),
            (T("實際輸送量","Actual volume"),T("未確認","Unknown"),AMBER))):
        box.columnconfigure(i,weight=1,uniform="state")
        cell=tk.Frame(box,bg="#F2F6F8",padx=9,pady=5)
        cell.grid(row=0,column=i,sticky="nsew",padx=(0,4) if i<2 else 0)
        for caption,shade,size in ((title,MUTED,9),(value,color,11)):
            w=label(cell,caption,size,shade,size==11,wraplength=180)
            w.pack(fill="x")
            w.bind("<Configure>",lambda e,w=w:w.configure(wraplength=max(70,e.width-3)))


def _details(p,box):
    app,T,s=p.app,p.T,p.history
    group=tk.Frame(box,bg=WHITE)
    show=T("＋  查看核對明細","＋  Check details")
    hide=T("−  收合核對明細","−  Hide details")
    def toggle():
        if group.winfo_manager():
            group.pack_forget()
            details.configure(text=show)
            return
        if not group.winfo_children():
            ident=s.get("runId","")[:8]
            _note(group,T(f"中斷紀錄  {ident}   ·   原行程閥位 P{s.get('interruptedPort')}",
                          f"Interruption  {ident}   ·   Original port P{s.get('interruptedPort')}"),MUTED,9)
            _note(group,T("原始位置值 26844。STOP 後兩次回報停止，三輪原孔位零點核對相符。",
                          "Raw position 26844. Two stop reports and three zero checks at the original port after STOP."),MUTED,9)
            if p.reading is not None and p.sample_time:
                r=p.reading
                _note(group,T(f"唯讀紀錄 {p.sample_time}   ·   P{r.port}   ·   位置／目標 {r.position}／{r.target} µL   ·   運動 {r.motion}   ·   警報 {r.alarm}",
                              f"Check {p.sample_time}   ·   P{r.port}   ·   Position/target {r.position}/{r.target} µL   ·   Motion {r.motion}   ·   Alarm {r.alarm}"),MUTED,9)
            if not p.app.busy():
                from desktop import plan070
                if plan070.offer(app,s["runId"]):
                    button(group,T("行程明細","Strokes"),lambda:plan070.open_review(app,s["runId"]),"flat").pack(anchor="w")
                if p.state=="ready" and p.grade==quick.REVIEW:
                    if p.embedded071:
                        button(group,T("開啟復原頁","Recovery page"),lambda:app.go("recovery"),"flat").pack(anchor="w")
                    else:
                        r=p.reading
                        p.advanced=button(group,T("進階復原","Advanced recovery"),lambda:p._advanced(r),"flat")
                        p.advanced.pack(anchor="w")
        group.pack(fill="x")
        details.configure(text=hide)
    details=button(box,show,toggle,"flat")
    details.pack(anchor="w",pady=(2,0))


def paint(p):
    """One primary action, with the in-person conditions next to it."""
    a,T,s=p.app,p.T,p.history
    p.submit_button=p.hold=p.advanced=None
    p.selectors={}
    p.action=""
    p.consents=[]
    p.ticket071=None
    p.clicked071=None
    busy=p.state in ("idle","checking","working")
    done=p.state=="released"
    ready=p.state=="ready" and p.grade==quick.REVIEW and context(a,s)
    port=s.get("interruptedPort")
    index=s.get("strokeIndex")
    host=card(p.content)
    host.pack(fill="x",pady=(0,6))
    if done:
        title=T("機台復原完成  100%","Machine recovery complete  100%")
    elif busy:
        title=(T("解鎖前再次唯讀核對中","Rechecking before release") if p.state=="working"
               else T("正在核對停止狀態與原孔位","Checking stop and original port"))
    elif ready:
        title=T("第二級  ·  排液中斷，設備回報已停止","Level 2  ·  Dispense interrupted. Stop reported.")
    else:
        title=T("保留鎖定","Lock retained")
    _note(host,title,TEAL if done else BLUE if busy else AMBER if ready or p.state=="held" else RED,14,True)
    _note(host,T(f"第 {index} 行程   ·   原行程閥位 P{port}   ·   排液回零",
                 f"Stroke {index}   ·   Original port P{port}   ·   Return to zero"),MUTED,10)
    _status(host,p,done)
    if ready:
        p.action="unlock"
        _note(host,T(f"柱塞與目標 0／0 µL   ·   閥位 P{port}   ·   運動 0   ·   警報 0   ·   {p.sample_time}",
                     f"Plunger/target 0/0 µL   ·   P{port}   ·   Motion 0   ·   Alarm 0   ·   {p.sample_time}"),TEAL,10,True)
        _note(host,T("請確認兩機停穩、機械零點有效，X1 銘牌、接線與流路正確，且無異常發熱、異音或漏液。",
                     "Check both devices are stationary, the mechanical reference is valid, the X1 label, wiring and route are correct, with no overheating, unusual noise or leaks."),INK,11,True)
        _note(host,T("運動中曾斷電且未重建零點，或有任何疑慮，請保留鎖定。解鎖只會再次唯讀核對，不會補液或續跑。",
                     "Keep locked if power was lost during motion without restoring the reference, or if uncertain. Release repeats read-only checks. No dosing or restart."),AMBER)
        ticket=p.ticket071=object()
        sample,receipt=p.reading,p.quick_proof
        p.submit_button=button(host,T("已確認現場正常，解除鎖定","Site checked · Unlock"),
                     lambda:activate(p,ticket,sample,receipt),"start",takefocus=True)
        p.submit_button.pack(fill="x",ipady=5,pady=(4,6))
        tools=row(host,pady=0)
        p.hold=button(tools,T("保留鎖定","Keep locked"),p.keep)
        p.hold.pack(side="left")
        button(tools,T("重新檢查","Recheck"),p.recheck,"flat").pack(side="left",padx=6)
    elif done:
        from desktop import guidance077
        last=guidance077._context(a.runner.record,s,T)[1]
        if last:
            _note(host,T("實驗已結束，最後一次排液量待核實。沒有剩餘步驟，未補液、未切閥。",
                         "Run ended. Final dispense volume unverified. No remaining steps, dosing or valve movement."),AMBER,11,True)
        else:
            _note(host,T("未補液、未切閥，原實驗仍列中斷。請確認本次排液結果，再決定是否載入剩餘草稿。",
                         "No dosing or valve movement. The run remains interrupted. Verify the actual transfer before loading a draft."))
        if port==1 and s.get("phase") in ("delivery","chip_rinse"):
            _note(host,T("回零無法證明晶片收液量。結果不確定時，請勿補打或直接重跑。",
                         "Zero does not verify chip delivery. If uncertain, do not redose or rerun."),AMBER,10,True)
        from desktop import plan070
        if last:
            if a.stage060=="main":
                button(host,T("返回流程編輯","Back to editor"),lambda:a.go("protocol"),"primary").pack(fill="x",pady=(5,2))
            review_button=quick.offer(host,a,s.get("runId"))
            if review_button is not None:
                review_button.configure(style="Flat.TButton")
        elif getattr(p,"remainder071",None) is not None:
            _note(host,plan070.preview_next(p.remainder071,T),TEAL,10,True)
            quick.offer(host,a,s.get("runId"))
        else:
            _note(host,T("無法自動建立剩餘草稿，請比對原稿、核對實際輸送結果並保留紀錄。",
                         "No eligible remainder. Check the original workflow and actual transfer. Keep the record."),AMBER)
            if plan070.offer(a,s.get("runId")):
                button(host,T("檢視行程明細","Review strokes"),lambda:plan070.open_review(a,s["runId"]),"primary").pack(fill="x",pady=(4,0))
        if guidance077.folder(a.runner.record,s.get("runId")):
            guidance077.link(a,row(host,pady=(3,0)),s.get("runId"))
        if a.stage060=="check":
            button(host,T("回機台狀態確認","Machine check"),a.back060).pack(anchor="w",pady=(6,0))
        else:
            button(host,T("查看實驗紀錄","View run history"),lambda:a.go("history")).pack(anchor="w",pady=(6,0))
    elif busy:
        _note(host,T("不會移動設備。核對中可按 F12 取消。","No motion. Press F12 to cancel the check."),BLUE)
    else:
        _note(host,p.outcome or reason(a,s,p.reading),RED if p.state!="held" else AMBER,11,True)
        _note(host,quick.help_text(T),AMBER)
        if p.embedded071:
            button(host,T("檢查與復原","Check & recover"),lambda:a.go("recovery"),"primary").pack(fill="x",pady=4)
            foot=row(host,pady=0)
            button(foot,T("連線設定","Connections"),lambda:a.go("setup"),"flat").pack(side="left")
            button(foot,T("通訊診斷","Diagnostics"),lambda:a.go("diagnostics"),"flat").pack(side="left")
        else:
            button(host,T("重新檢查","Recheck"),p.recheck,"primary").pack(fill="x",pady=4)
    if not busy:
        _details(p,host)
