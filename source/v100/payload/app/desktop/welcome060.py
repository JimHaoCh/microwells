"""Views for the mandatory handover, read-only connection review and exit."""
from datetime import datetime
from desktop.widgets import (tk, WHITE, INK, MUTED, TEAL, RED, LINE, AMBER,
                             button, label, card, row, fmt)
from desktop import VERSION, position063, shell040, recovery051, station060, verify064, quick070

NAVY = "#122c45"


def mount(app):
    T = app.T
    bar = tk.Frame(app.root, bg=NAVY, padx=22, pady=12)
    bar.pack(fill="x")
    app.stop_btn = button(bar,T("停止  F12","Stop  F12"),app.stop,"danger")
    app.stop_btn.pack(side="right")
    button(bar,T("English","繁中"),lambda:app.set_lang(T("en","zh")),"normal",width=-5).pack(side="right",padx=12)
    app.indicator = label(bar,"",10,"#b3f2ed",True,bg=WHITE,padx=10,pady=6)
    app.indicator.pack(side="right")
    label(bar,"Microwell",16,WHITE,True).pack(side="left")
    label(bar,"Flow",16,"#68ded6").pack(side="left",padx=(5,10))
    label(bar,"V"+VERSION,11,WHITE,True).pack(side="left",padx=(0,4))

    app.nav, app.nav_frames, app.edits = {}, {}, {}
    foot = tk.Frame(app.root,bg=WHITE,padx=18,pady=7)
    foot.pack(side="bottom",fill="x")
    app.message = label(foot,T("實機控制  ·  啟動時不會自動切閥或移動柱塞。",
                              "Hardware control  ·  No motion at startup."),9,MUTED)
    app.message.pack(side="left",fill="x",expand=True)
    app.message.bind("<Configure>",lambda e:e.widget.configure(wraplength=max(160,e.width-12)))


def _short(value,n=38):
    text = " ".join(str(value or "—").split())
    return text if len(text)<=n else text[:n-1]+"…"


def _wrap(parent,text,tone=MUTED,*,size=10,bold=False,pady=0):
    line=label(parent,text,size,tone,bold,wraplength=540)
    line.pack(fill="x",pady=pady)
    line.bind("<Configure>",lambda e:e.widget.configure(wraplength=max(130,e.width-8)))
    return line


def _item(parent,ix,title,value,note="",tone=INK):
    cell=tk.Frame(parent,bg=WHITE,padx=12,pady=4)
    cell.grid(row=0,column=ix,sticky="nsew",padx=(0 if ix==0 else 1,0))
    parent.columnconfigure(ix,weight=1,uniform="item")
    _wrap(cell,title,size=9).configure(wraplength=152)
    _wrap(cell,value,tone,size=14,bold=True,pady=(1,0)).configure(wraplength=176)
    if note:
        _wrap(cell,note,AMBER if tone in (AMBER,RED) else MUTED,size=9).configure(wraplength=165)


def _fit_heading(width,badge,title,up_next):
    # Use actual measured fonts. Place the destination on a separate line
    # before a translation, high DPI or a narrow window can truncate it.
    span=sum(w.winfo_reqwidth() for w in (badge,title,up_next))+36
    if width < span:
        up_next.grid_configure(row=1,column=1,columnspan=2,sticky="w",pady=(3,0))
    else:
        up_next.grid_configure(row=0,column=2,columnspan=1,sticky="e",pady=0)


def steps_bar(parent,T,stage):
    """These are setup stages only. They are independent of run progress."""
    bar=row(parent,pady=(4,13))
    bar.columnconfigure(1,weight=1)
    badge=label(bar,T(f"準備 {stage+1} / 2",f"Setup {stage+1} / 2"),10,TEAL,True,
                bg="#ddf2ef",padx=9,pady=5)
    badge.grid(row=0,column=0,padx=(0,12))
    labels=(T("機台狀態確認","Machine check"),T("孔位與操作者","Ports & operator"),T("流程編輯","Editor"))
    title=label(bar,labels[stage],18,INK,True)
    title.grid(row=0,column=1,sticky="w")
    up_next=label(bar,T("下一步  ","Next  ")+labels[stage+1]+"  ›",10,MUTED)
    up_next.grid(row=1,column=1,columnspan=2,sticky="w",pady=(3,0))
    bar.bind("<Configure>",lambda e:_fit_heading(e.width,badge,title,up_next))
    return bar


def _tools(app,parent,reading,show_setup,needs_review):
    """Toggling local details never probes ports, changes the draft or moves hardware."""
    T=app.T
    hw=app.project["hardware"]
    box=card(parent)
    def toggle():
        if box.winfo_manager():
            box.pack_forget()
            reveal.configure(text=closed)
        else:
            box.pack(fill="x",pady=(4,0))
            reveal.configure(text=T("−  收合進階工具","−  Hide advanced tools"))
    closed=T("＋  連線與進階工具","＋  Connections & advanced tools")
    reveal=button(parent,closed,toggle,"flat")
    reveal.pack(anchor="w",pady=(10,0))
    parts=[]
    for key,name in (("pump",T("柱塞幫浦","Pump")),("valve",T("八通閥","Valve"))):
        parts.append(name+"  "+(hw[key]["port"] or T("尚未指定","Not assigned")))
    parts.append(T("可用容量  ","Usable capacity  ")+fmt(hw["usableCapacityUl"])+" µL")
    if reading:
        parts.append(T("柱塞目標  ","Pump target  ")+fmt(reading["target"])+" µL")
    _wrap(box,"    ·    ".join(parts),size=10,pady=(0,6))
    controls=row(box,pady=0)
    entries=[]
    if not show_setup:
        entries.append((T("連線設定","Connections"),lambda:app.go("setup")))
    entries.append((T("通訊診斷","Diagnostics"),lambda:app.go("diagnostics")))
    if not needs_review:
        entries.append((T("進階復原","Advanced recovery"),lambda:app.go("recovery")))
    entries.append((T("柱泵單接測試","Pump only"),app.single060))
    for i,(text,fn) in enumerate(entries):
        controls.columnconfigure(i%2,weight=1,uniform="tool")
        button(controls,text,fn).grid(row=i//2,column=i%2,sticky="ew",pady=3,padx=3)


def gate(app,parent):
    T, r, hw = app.T, app.reading060, app.project["hardware"]
    locked = shell040.unresolved(app)
    steps_bar(parent,T,0)
    connected=all(hw[k]["port"].strip() for k in ("pump","valve"))
    folder=app.path.parent.parent
    prior_home=recovery051.pending_home_port(folder)
    needs_review=bool(prior_home or (r and (r.get("station_lock") or
                      (r.get("pending") and not r.get("can_reset") and not (app.resume_offer060 or {}).get("eligible")))))
    grade=quick070.level(app.status) if locked and not prior_home else quick070.NORMAL
    if grade==quick070.REVIEW and not quick070.pending_archive(app.runner.record,app.status["runId"]):
        grade=quick070.HOLD
    quick=(grade==quick070.REVIEW and connected and not app.problem060
           and not recovery051.pending(folder) and not (r and r.get("station_lock")))
    if quick and r and (r["alarm"] or r["moving"] or r["port"]!=app.status.get("interruptedPort")
                        or r["target"]!=0 or r["position"]!=0):
        quick,grade=False,quick070.HOLD
    from desktop import rapid071
    if quick and not rapid071.context(app,app.status):
        quick,grade=False,quick070.HOLD
    if quick and not app.busy():
        view=rapid071.Inline(app,parent)
        if view.update(app.status,grade):
            app.home_button060=app.continue_button060=None
            return view
    if grade==quick070.HOLD and connected and r is None and not app.problem060:
        from desktop import guidance077
        if guidance077.eligible(app,app.status):
            app.home_button060=app.continue_button060=None
            section=card(parent)
            section.pack(fill='x')
            view=guidance077.Inline(app,section,app.status)
            app.on_tick(lambda:view.update(app.status,grade))
            return view
    if quick or (connected and quick070.related(app.status) and not prior_home):
        needs_review=True
    good=bool(r and not r["alarm"] and not r["moving"])
    port=r["port"] if r else None
    devices=card(parent)
    devices.pack(fill="x")
    show_setup=not connected or bool(app.problem060 and not prior_home)
    if locked and not prior_home and app.status.get("recoveryRequired"):
        warning=verify064.motion_warning(T,app.status)
        if not warning and not app.status.get("postStopReview"):
            previous=verify064.motion(app.status.get("postStopReadback"))
            if previous.get("pumpMotion")==1:
                warning=T("STOP 後仍回報運動，請立即檢查。","Post-STOP report showed motion. Check immediately.")
        if warning:
            _wrap(devices,T("上次紀錄  ·  ","Previous run  ·  ")+warning,RED,bold=True,size=11,pady=(0,7))
    if r:
        strip=tk.Frame(devices,bg=LINE)
        strip.pack(fill="x",pady=(0,8))
        name=next((p["name"] for p in app.project["ports"] if p["id"]==port),None)
        port_note = (T("復位位置，不能排液","Home position. No draining.") if port == 0
                     else _short(name,24) if port else T("未確認工作孔位","Port unverified"))
        motion=T("回報停止","Stopped · reported") if good else (
               T("運動中","Moving") if r["moving"] else T("有警報","Alarm"))
        _item(strip,0,T("運動狀態","Motion"),motion,
              T("警報 ","Alarm ")+str(r["alarm"]) if r["alarm"] else T("無警報","No alarm"),
              TEAL if good else RED)
        _item(strip,1,T("閥門位置","Valve"),"P"+str(port) if port is not None else "—",
              port_note,TEAL if port else AMBER)
        mismatch=r["target"]!=r["position"]
        _item(strip,2,T("柱塞位置","Plunger"),fmt(r["position"])+" µL",
              T("目標 ","Target ")+fmt(r["target"])+" µL" if mismatch else T("與目標相符","Matches target"),
              AMBER if mismatch else INK)
    prior=app.data.get("handover060",{})
    hist=next((v for v in app.data.get("history",[]) if v.get("mode")=="hardware"),{})
    who=prior.get("operator") or (hist.get("experiment") or {}).get("operator") or app.project.get("experiment",{}).get("operator")
    prev=prior.get("exit")
    outcome=T("未結案","Review required") if locked else {
        "clean":T("正常關閉","Closed normally"),"skip":T("略過復位","Reset skipped"),
        "active":T("上次未正常關閉","Unexpected exit")
    }.get(prev,T("尚無關閉紀錄","No exit record"))
    # Session context helps distinguish an interruption from a fresh run.
    # Eliminate the empty previous-session card on first use.
    hand=tk.Frame(parent,bg=parent.cget("bg"))
    if prior or hist or locked:
        hand.pack(fill="x",pady=(9,0))
    when=prior.get("time") or hist.get("endedAt") or hist.get("at") or ""
    try: when=datetime.fromisoformat(when).astimezone().strftime("%Y-%m-%d %H:%M")
    except (TypeError,ValueError): when="—"
    items=[T("操作者 ","Operator ")+_short(who,22),_short(prior.get("name") or hist.get("name"),32),when]
    if app.resume_offer060 and app.resume_offer060.get("completed") is not None:
        items.append(T("已完成 ","Completed ")+str(app.resume_offer060["completed"])+T(" 步"," steps"))
    elif locked and app.status.get("lastCompletedStepId"):
        last=app.status["lastCompletedStepId"]
        number=next((i for i,step in enumerate(app.project["steps"],1) if step["id"]==last),None)
        if number:
            items.append(T(f"最後完成第 {number} 步",f"Last completed step {number}"))
    if prior or hist or locked:
        summary=T("上次操作  ","Last session  ")+outcome
        if prior or hist:
            if not locked and prev=="clean" and not app.resume_offer060:
                items=items[:1]
            summary+="    ·    "+"    ·    ".join(items)
        elif len(items)>3:
            summary+="    ·    "+items[-1]
        _wrap(hand,summary,AMBER if locked or prev in ("skip","active") else MUTED,
              bold=locked or prev in ("skip","active"))
    if locked and app.status.get("interruptedMotion") and not prior_home:
        entry=app.status
        src=entry.get("interruptedPort")
        action={"aspirate":T("抽液","Aspiration"),"dispense":T("排液","Dispense"),
                "select":T("切閥","Selection")}.get(entry["interruptedMotion"],"")
        fault=entry.get("faultTransaction") or {}
        reason=T("通訊未回覆","No reply") if fault.get("noReply") else T("上次動作中斷","Interrupted")
        trace=T("上次紀錄  ","Prior run  ")+(f"P{src}  " if src else "")+action+"  ·  "+reason
        invalid=position063.short_notice(entry,T)
        if invalid:
            trace+="  ·  "+invalid
        elif entry.get("pumpTargetUl") is not None:
            trace+=T("  ·  最後位置／目標  ","  ·  Last position / target  ")+fmt(entry.get("pumpPositionUl"))+" / "+fmt(entry.get("pumpTargetUl"))+" µL"
        _wrap(hand,trace,AMBER,bold=True,pady=(4,0))
    detail=app.problem060
    if prior_home:
        prior=T(f"上次 P{prior_home} 強制復位尚未核實。", f"Previous Hard Return at P{prior_home} is unverified. ")
        if port == 0:
            prior+=T("目前閥回報 P0，不可排液。", "The valve now reports P0. Do not drain. ")
        elif port is not None and port != prior_home:
            prior+=T(f"目前閥回報 P{port}，請勿切回原孔。", f"The valve now reports P{port}. Do not switch back. ")
        if r and not good:
            prior+=T("設備回報運動中或有警報。請先確認實際狀態，勿重送復位。",
                     "Motion or alarm reported. Check the devices first. Do not repeat homing.")
        else:
            prior+=T("確認兩機停穩後，按「核對上次復位結果」。勿重送復位。",
                     "Once both devices are stationary, select Review last Hard Return. Do not repeat homing.")
        if prior_home != 8:
            prior+=T(" 若原孔接試劑或晶片，請檢查回流。"," Check for backflow if the original port led to a reagent or chip.")
        detail="\n".join(filter(None,(detail,prior)))
    if not detail:
        if not r:
            detail=(T("請先設定幫浦與八通閥的 COM 埠，再按「重新檢查」。","Assign both COM ports, then select Read devices.")
                    if not all(hw[k]["port"] for k in ("pump","valve")) else
                    T("按「重新檢查」讀取兩台設備，核對後選擇操作方式。","Select Read devices to check both instruments."))
        elif app.resume_offer060:
            detail=app.resume_offer060["reason"]
        elif r.get("station_lock"):
            detail=T("上次復位結果待確認。請先確認停機並唯讀核對。","Previous reset unverified. Check physical stop and review readbacks.")
        elif r.get("pending"):
            detail=r.get("detail") or T("有未完成的動作，請先完成核對。","Review the interrupted action.")
        elif r["port"]==0:
            detail=T("P0 是閥門復位位置，不能排液。請先核對工作孔位。","P0 is not an outlet. Verify a working port before delivery.")
        elif r["target"]!=r["position"]:
            detail=T("位置與目標不符。未確認的抽排量不會自動補打。","Position mismatch. No automatic redosing.")
        elif r["position"]>0:
            detail=T("柱泵尚有餘量，繼續執行會保留位置。自動流程必須從 0 µL 啟動。",
                     "Pump not empty. Continue preserves position. Automatic runs require zero.")
        elif good:
            detail=T("確認兩機已停穩，再選擇如何開始。","Confirm both devices are stationary before choosing an action.")
    if not r and locked and not app.problem060 and not prior_home and connected:
        detail=T("有未結案的操作。請先確認兩機停穩，再按「重新檢查」。此步驟只讀取狀態。",
                 "Unresolved operation. Verify both devices are stopped, then select Read devices. This is read-only.")
    if quick:
        detail=quick070.label(T,grade)+T("。上次 STOP 後回報零點。確認停穩且無異常發熱後，按「快速復原核對」。不會移動或續跑。",
                    ". Previous post-STOP reads returned zero. Verify physical stop and no overheating before Quick recovery check. No motion or resume.")
    elif grade == quick070.HOLD and position063.anomaly(app.status):
        detail=quick070.label(T,grade)+"  "+rapid071.reason(app,app.status)+" "+detail+" "+quick070.help_text(T)
    if locked:
        notice=recovery051.pending_home_notice(folder,T)
        if notice and notice not in detail:
            detail+="\n"+notice
    if r and not good and not prior_home:
        warning=T("設備回報運動中或有警報。請先確認現場狀態，勿要求復位。",
                  "Motion or alarm reported. Check the equipment. Do not request a reset.")
        detail="\n".join(filter(None,(warning,detail)))
    _wrap(devices,detail,RED if grade==quick070.HOLD or (r and not good) else AMBER if locked or app.problem060
          or (r and (port==0 or r["target"]!=r["position"] or r["position"]>0)) else INK,
          bold=True,size=11)
    actions=row(devices,pady=(8,0))
    if r:
        label(actions,T("回讀時間  ","Read at  ")+r["time"],9,MUTED).pack(side="right")
    if show_setup:
        button(actions,T("連線設定","Connections"),lambda:app.go("setup"),
               "primary" if not connected and not needs_review else "normal").pack(side="left",padx=(0,8))
    read=button(actions,T("重新檢查","Read devices"),app.read060,
                "primary" if connected and not needs_review and not good else "normal")
    if connected:
        read.pack(side="left",padx=(0,8))
    if needs_review:
        station=bool(r and r.get("station_lock") and not prior_home)
        caption=T("唯讀核對復位結果","Review reset outcome") if station else (
            T("核對上次復位結果  ›","Review last Hard Return  ›") if prior_home else T("檢查與復原  ›","Check & recover  ›"))
        if quick:
            caption=T("快速復原核對","Quick recovery check")
        button(actions,caption,app.review_reset060 if station else lambda:app.go("recovery"),
               "review",state="disabled" if app.busy() else "normal").pack(side="left")
    choices=tk.Frame(parent,bg=parent.cget("bg"))
    for i in range(2):
        choices.columnconfigure(i,weight=1,uniform="action")
    def choice(ix,title,action,note,can):
        frame=card(choices)
        frame.grid(row=0,column=ix,sticky="nsew",padx=(0,6) if ix==0 else (6,0))
        b=button(frame,title,action,"danger" if ix==0 and can else "primary" if ix==1 and can and (not can_reset or recovered081) else "normal",state="normal" if can else "disabled")
        b.pack(fill="x",ipady=6)
        hint=label(frame,note,9,MUTED,wraplength=285)
        hint.pack(fill="x",pady=(8,0))
        hint.bind("<Configure>",lambda e:hint.configure(wraplength=max(e.width-8,180)))
        return b
    available=good and not prior_home and not r.get("station_lock") and not quick070.related(app.status)
    can_reset=available and r.get("can_reset",True)
    recovered081=(available and not locked and port in range(1,9)
                  and getattr(app,"released_port081",None)==port
                  and not app.resume_offer060 and r["position"]==r["target"]==0)
    can_keep=available and r["target"]==r["position"] and (
        not locked or bool(app.resume_offer060 and app.resume_offer060["eligible"]))
    if can_reset or can_keep:
        choices.pack(fill="x",pady=(12,0))
    reset_title=(T("強制復位並排空液體","Drain & home") if recovered081 else
                 T("強制復位並排空液體（建議）","Drain & home (recommended)"))
    app.home_button060=choice(0,reset_title,app.start_reset060,
           T("先切換並確認 P8 廢液孔，再排空、重建零點並建立空白流程。","Verify the route to P8, drain and home, then start with a blank draft."),can_reset)
    next_note=(T("請先確認實際停穩、流路及機械零點。若曾斷電且零點不明，請先復原。此選項不啟動設備。",
                 "Check physical stop, routing and zero before continuing. If the reference was lost, recover first. No motion.")
               if recovered081 else T("不移動閥門或柱塞。核對孔位與流程後，由你決定何時啟動。",
                                       "No valve or pump motion. Review the map and steps before starting manually."))
    app.continue_button060=choice(1,T("繼續執行","Continue"),app.continue060,next_note,can_keep)
    if not locked and not app.busy():
        quick070.offer(parent,app)
    _tools(app,parent,r,show_setup,needs_review)
    if app.busy() or not connected:
        read.configure(state="disabled")
    return read


def working(app,parent):
    T=app.T
    box=card(parent)
    box.pack(fill="x",pady=(28,14))
    label(box,T("復位並關閉","Home and close") if app.exiting060 else T("機台狀態確認","Machine check"),16,INK,True).pack(anchor="w")
    label(box,T("程序進行中，請勿中斷連線、關閉電源或離開現場。","Stay at the instrument. Do not interrupt power or disconnect devices."),11,RED,True,wraplength=680).pack(anchor="w",pady=(12,10))
    app.progress060=label(box,T("正在核對設備…","Verifying hardware…"),11,TEAL,wraplength=680)
    app.progress060.pack(fill="x",pady=12)


def _show(app,win,negative):
    win.transient(app.root)
    win.resizable(False,False)
    from desktop.responsive061 import fit_dialog
    fit_dialog(win,app.root)
    win.deiconify()
    win.grab_set()
    negative.focus_set()
    app.root.wait_window(win)


def ask_motion(app,closing):
    """Use an explicit modal: native Windows MB_YESNO can disable X and Escape."""
    T=app.T
    win=tk.Toplevel(app.root,bg=WHITE)
    win.withdraw()
    win.title(T("強制復位確認","Confirm Hard Return"))
    tk.Frame(win,bg=RED,height=5).pack(fill="x")
    frame=tk.Frame(win,bg=WHITE,padx=24,pady=20)
    frame.pack(fill="both",expand=True)
    label(frame,T("接下來的強制復位程序無法中斷。是否確認執行？",
                  "Hard Return cannot be interrupted once sent. Proceed?"),
          15,RED,True,wraplength=445).pack(fill="x",pady=(0,13))
    label(frame,T("程式將先切至 P8，回讀確認後隨即執行一次強制復位並排空。",
                  "The valve will be routed to P8. Once verified, the pump will drain and home once.")+
          (T("完成核對後關閉程式。"," The app closes after verification.") if closing else ""),
          11,INK,True,wraplength=445).pack(fill="x")
    label(frame,T("請確認兩機停穩、原接線正確、管路已充液且無壓、可安全切閥，P8 通往開放且容量足夠的廢液容器。",
                  "Check both devices are stopped, the original connections are correct, lines are primed and unpressurized, switching is safe and P8 leads to open waste with capacity."),
          10,MUTED,wraplength=445).pack(fill="x",pady=12)
    label(frame,T("請全程在場。F12 或關閉視窗都無法停止已送出的強制復位。",
                  "Stay at the instrument. Neither F12 nor closing the window can stop homing."),
          10,AMBER,True,wraplength=420,bg="#fff4e5",padx=12,pady=9).pack(fill="x")
    result=[False]
    def decide(yes):
        result[0]=yes is True
        win.destroy()
    buttons=row(frame,pady=(17,0))
    yes=button(buttons,T("是，執行強制復位","Yes, start Hard Return"),lambda:decide(True),"danger")
    yes.pack(side="right")
    no=button(buttons,T("否，取消","No, cancel"),lambda:decide(False))
    no.pack(side="right",padx=(0,8))
    win.protocol("WM_DELETE_WINDOW",lambda:decide(False))
    win.bind("<Escape>",lambda e:decide(False))
    _show(app,win,no)
    return result[0]


def exit_choice(app,allow_zero=False):
    T=app.T
    win=tk.Toplevel(app.root)
    win.withdraw()
    win.title(T("結束 Microwell Flow","Exit Microwell Flow"))
    win.configure(bg=WHITE)
    frame=tk.Frame(win,bg=WHITE,padx=24,pady=20)
    frame.pack(fill="both",expand=True)
    label(frame,T("要如何結束本次操作？","End this session?"),15,INK,True).pack(anchor="w")
    folder=app.path.parent.parent
    previous=bool(recovery051.pending_home_port(folder) or station060.blocked(folder))
    from desktop import finish080
    snapshot=app.runner.snapshot()
    interrupted=quick070.related(snapshot)
    saved=not previous and interrupted and finish080.sealed(app.runner.record,snapshot)
    why=(T("上次復位尚未核實。請取消並唯讀核對。強制關閉仍保留鎖定，無法停止已送出的復位。",
           "Previous reset unverified. Cancel to review. Forced exit keeps the lock and cannot stop homing.") if previous else
         T("一般結束會先核對 P8、排空並復位。略過復位將保留機台現況與未結案紀錄。",
           "A normal shutdown verifies P8 and homes the pump. Skipping leaves unresolved records intact."))
    if interrupted and not previous:
        why=T("柱塞越界仍待核對。請取消關閉，先至「檢查與復原」核對停機、流路與零點。強制關閉不會復位、停機或解除鎖定。",
              "Out-of-range reading unresolved. Cancel and verify stop, route and reference in Check & recovery. Forced exit does not home, stop or unlock the devices.")
    complete=(allow_zero and not previous and not interrupted and not app.pump_only060
              and snapshot.get("state")=="completed" and snapshot.get("archiveState")=="complete"
              and not any(snapshot.get(k) for k in ("primeCount","storageError","powerWarning",
                                                   "error","recoveryRequired","autoP8HomeUnconfirmed"))
              and snapshot.get("pumpPositionUl")==snapshot.get("pumpTargetUl")==snapshot.get("pumpMotion")==0)
    if complete:
        why=T("實驗已完成，結束時已核對回零。直接關閉不會再讀取設備或復位。請先確認現場已停穩。",
              "Run completed with zero verified at the endpoint. Closing directly skips further reads and homing. Check both devices have stopped.")
    after_auto=(getattr(app,"released_port081",None) in range(1,9) and app.stage060=="check"
                and app.active=="gate" and snapshot.get("state")=="idle" and not previous
                and not shell040.unresolved(app) and getattr(getattr(app,"page",None),"result",None) is not None)
    if after_auto:
        why=T("已完成啟動唯讀核對。確認現場已停穩後可直接關閉，不再切閥或復位。",
              "Startup checks passed. Once stopped on site, close without routing or homing.")
    if saved:
        why=T("排程已結束，末次排液量待核實。請確認現場已停穩。關閉只保留紀錄與機台鎖定，不會切閥或復位。",
              "Schedule ended. Final volume unverified. Check both devices have stopped. Closing keeps the record and lock without routing or homing.")
    if getattr(app,"closing060",False):
        why+=T(" 已要求停止。取消關閉不會自動續跑。"," A stop was requested. Cancelling exit does not resume the run.")
    label(frame,why,10,AMBER if previous or interrupted else MUTED,wraplength=415).pack(fill="x",pady=(8,14))
    if app.pump_only060:
        label(frame,T("柱泵單接模式無法透過 P8 復位。請先確認柱泵已停穩。",
                      "P8 homing is unavailable in pump-only mode. Check that the pump has stopped."),
              10,AMBER,True,wraplength=415).pack(fill="x",pady=(0,10))
    result=["cancel"]
    def choose(value):
        result[0]=value
        win.destroy()
    choices=[]
    if complete or after_auto:
        choices.append(("skip",T("直接關閉，不再復位","Close without another reset"),"primary"))
    if not app.pump_only060 and not previous and not interrupted:
        if allow_zero and not complete:
            choices.append(("zero",T("確認零點有效，核對 0 µL 後關閉","Reference valid · verify zero and close"),"primary"))
        choices.append(("reset",T("強制復位並關閉","Hard Return and close"),"normal" if allow_zero else "danger"))
    if saved:
        choices.append(("skip",T("關閉程式並保留機台鎖定","Close and keep equipment locked"),"primary"))
    elif not complete and not after_auto:
        choices.append(("skip",T("忽略復位並強制關閉","Skip reset and force close"),"normal"))
    choices.append(("cancel",T("取消","Cancel"),"flat"))
    for key,text,style in choices:
        b=button(frame,text,lambda k=key:choose(k),style)
        b.pack(fill="x",pady=3)
    win.protocol("WM_DELETE_WINDOW",lambda:choose("cancel"))
    win.bind("<Escape>",lambda e:choose("cancel"))
    _show(app,win,b)
    return result[0]
