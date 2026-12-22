"""Navigation for the hardware controller."""
from desktop.widgets import (tk, ttk, BG, WHITE, INK, MUTED, LINE, TEAL, BLUE, AMBER,
                             PALE, RED, FONT, label, button, row, card)
from desktop import responsive061 as display
import manual034, pump036, service_guard
import sys

NAVY, LIT, ACTIVE, SEA = "#102D40", "#D0DFE6", "#116763", "#72DED0"
ICONS = dict(home="\ue80f", protocol="\ue8fd", manual="\ue9e9", run="\ue9d9", history="\ue81c",
             settings="\ue713", recovery="\ue90f", setup="\ue950", tubing="\ue8ce", tools="\ue9d2",
             acceptance="\ue9d5", open="\ue8e5", create="\ue710", play="\ue768", device="\ue7f4")

def unresolved(app):
    folder=app.path.parent.parent
    return bool(app.status.get("recoveryRequired") or service_guard.pending(folder) or any((folder/f).exists()
                for f in (manual034.PENDING,pump036.PENDING)))

def icon(parent,which,color=TEAL,size=15):
    return tk.Label(parent,text=ICONS[which] if sys.platform=="win32" else "•",fg=color,bg=parent.cget("bg"),bd=0,
                    font=display.scaled_font(parent, ("Segoe MDL2 Assets",size)),padx=1,pady=1)

def mount(a,pages):
    """A single task bar stays above the scroll area, including on small screens."""
    from desktop import VERSION
    T=a.T
    a.page_names061={key:T(*values[:2]) for key,values in pages.items()}
    rail=a.rail061=tk.Frame(a.root,bg=NAVY,padx=10,pady=12)
    rail.pack(side="left",fill="y")
    brand=row(rail,pady=(0,1))
    logo=label(brand,"Microwell",14,WHITE,True,font=("Segoe UI",14,"bold"))
    logo.pack(side="left", padx=(5,0))
    flow=label(brand,"Flow",14,SEA,font=("Segoe UI",14))
    flow.pack(side="left",padx=(3,6))
    label(rail,"V"+VERSION,10,SEA,True).pack(fill="x",padx=5,pady=(0,6))
    tk.Frame(rail,bg="#2C485B",height=1).pack(fill="x",pady=(0,9))
    def rail_button(text, fn):
        b=tk.Button(rail,text=text,bg=NAVY,fg=LIT,bd=0,relief="flat",highlightthickness=1,
                    highlightbackground=NAVY,highlightcolor=SEA,activebackground=ACTIVE,
                    activeforeground=WHITE,cursor="hand2",pady=4,
                    font=display.scaled_font(rail,(FONT,10)),command=fn)
        b.pack(side="bottom",fill="x",pady=(2,0))
        return b
    rail_button(T("結束程式","Exit"),a.close)
    a.language065=rail_button(T("English","繁中"),lambda:a.set_lang(T("en","zh")))
    a.zoom061=display.text_control(rail,a)
    a.zoom061.configure(style="Rail.TMenubutton")
    a.zoom061.pack(side="bottom",fill="x",pady=(5,0))
    tk.Frame(rail,bg="#2C485B",height=1).pack(side="bottom",fill="x",pady=(5,0))
    a.nav={}; a.nav_frames={}
    for key in ("protocol","run","manual","history","settings","recovery"):
        border=tk.Frame(rail,bg=NAVY,padx=4)
        border.pack(side="bottom" if key in ("settings","recovery") else "top",fill="x",pady=2)
        symbol=icon(border,key,LIT,13)
        b=tk.Button(border,text=a.page_names061[key],bg=NAVY,fg=LIT,bd=0,highlightthickness=1,
                    highlightbackground=NAVY,highlightcolor=SEA,
                    activebackground="#23495C",activeforeground=WHITE,anchor="w",
                    padx=10,pady=9,relief="flat",font=display.scaled_font(rail,(FONT,11,"bold")),
                    cursor="hand2",command=lambda k=key:a.go(k))
        b.pack(side="left",fill="x",expand=True)
        symbol.configure(cursor="hand2")
        symbol.bind("<Button-1>",lambda e,btn=b:btn.invoke())
        if key=="recovery":a.quick=b
        else:a.nav[key]=b
        a.nav_frames[key]=(border,symbol)

    h=tk.Frame(a.root,bg=WHITE,padx=12,pady=8)
    h.pack(fill="x")
    # Pack from the safety end first. The breadcrumb can shrink, STOP cannot.
    a.stop_btn=button(h,T("停止  F12","Stop  F12"),a.stop,"danger",width=-9)
    a.stop_btn.pack(side="right",padx=(10,0))
    a.indicator=label(h,"",10,TEAL,True)
    a.indicator.pack(side="right",padx=(6,3))
    a.banner=label(h,T("實機控制","HARDWARE"),9,"#774509",True,bg="#FFF2DB",padx=7,pady=4)
    a.banner.pack(side="right",padx=(5,1))
    a.editbar=bar=tk.Frame(h,bg=WHITE)
    a.edits={}
    tools=a.file065=ttk.Menubutton(h,text=T("檔案與編輯","File & edit"),takefocus=True)
    menu=tk.Menu(tools,tearoff=False)
    for title,cmd,shortcut in [(T("開啟","Open"),a.open,"Ctrl+O"),(T("匯出","Export"),a.export,"Ctrl+S"),
                               (T("復原","Undo"),a.undo,"Ctrl+Z"),(T("重做","Redo"),a.redo,"Ctrl+Y")]:
        # Keep the same dynamic guards for both menu and keyboard use.
        proxy=button(bar,title,cmd,"flat",width=-3)
        a.edits[cmd]=proxy
        menu.add_command(label=title,accelerator=shortcut,command=proxy.invoke)
    def available():
        for i,b in enumerate(a.edits.values()):
            menu.entryconfigure(i,state="disabled" if b.instate(["disabled"]) else "normal")
    menu.configure(postcommand=available)
    tools.configure(menu=menu)
    tools.edit_menu=menu
    trail=tk.Frame(h,bg=WHITE)
    trail.pack(side="left",fill="x",expand=True)
    a.previous061=tk.Button(trail,relief="flat",borderwidth=0,fg=BLUE,bg=WHITE,
                            activebackground=PALE,activeforeground=BLUE,cursor="hand2",
                            anchor="w",padx=0,highlightthickness=1,highlightbackground=WHITE,
                            highlightcolor=TEAL,font=display.scaled_font(trail,(FONT,10)),command=a.back061)
    a.breadcrumb061=label(trail,"",11,INK,True)
    a.breadcrumb061.pack(side="left",fill="x",expand=True)
    def fit(_=None):
        scale=display.scale_of(rail)
        compact=rail.winfo_toplevel().winfo_width()<1090*scale
        short=rail.winfo_height()<585*scale
        ismall=compact or short
        for key,b in {**a.nav,"recovery":a.quick}.items():
            s=a.nav_frames[key][1]
            if compact and s.winfo_manager():s.pack_forget()
            if not compact and not s.winfo_manager():s.pack(side="left",padx=(6,0),before=b)
            n=1 if short else (7 if compact else 10)
            if rail.winfo_pixels(b["pady"])!=n:b.configure(pady=n,padx=6 if ismall else 10)
        name="MW" if compact else "Microwell"
        if str(logo["text"])!=name:logo.configure(text=name)
        pad=5 if ismall else 10
        if rail.winfo_pixels(rail["padx"])!=pad:rail.configure(padx=pad,pady=pad)
        if a.active=="protocol" and not tools.winfo_manager():
            tools.pack(side="right",before=trail,padx=(2,6))
        elif a.active!="protocol" and tools.winfo_manager():
            tools.pack_forget()
        # Under heavy zoom, reserve the available width for the current step.
        room=h.winfo_width()-sum(w.winfo_reqwidth() for w in (a.stop_btn,a.banner,a.indicator))-68
        if a.active=="protocol":room-=tools.winfo_reqwidth()
        narrow=room<round(325*scale)
        width=2 if narrow else 0
        if str(a.previous061.cget("width"))!=str(width):a.previous061.configure(width=width)
        wrap=max(90,room-(round(31*scale) if narrow else a.previous061.winfo_reqwidth() if a.trail061 else 0))
        if str(a.breadcrumb061.cget("wraplength"))!=str(wrap):a.breadcrumb061.configure(wraplength=wrap)
    a.fit_header=fit
    h.bind("<Configure>",fit)
    rail.bind("<Configure>",fit)
    tk.Frame(a.root,bg=LINE,height=1).pack(fill="x")
    foot=tk.Frame(a.root,bg=WHITE,padx=14,pady=5)
    foot.pack(side="bottom",fill="x")
    a.strip060=label(foot,"",9,MUTED,anchor="e",justify="right",wraplength=270)
    a.strip060.pack(side="right",padx=(8,0))
    a.message=label(foot,"",9,MUTED,wraplength=560)
    a.message.pack(side="left",fill="x",expand=True)
    a.message.bind("<Configure>",lambda e:a.message.configure(wraplength=max(95,e.width-10)))
    tk.Frame(a.root,bg=LINE,height=1).pack(side="bottom",fill="x")


def location(a):
    """Show the operator's current task even when its page has scrolled."""
    T=a.T
    if a.trail061:
        prev=a.page_names061.get(a.trail061[-1])
        state="disabled" if a.busy() else "normal"
        caption="‹  "+prev+"    /  "
        if str(a.previous061["text"])!=caption or str(a.previous061["state"])!=state:
            a.previous061.configure(text=caption,state=state)
        if not a.previous061.winfo_manager():
            a.previous061.pack(side="left",before=a.breadcrumb061,padx=(0,4))
    else:
        a.previous061.pack_forget()
    title=a.page_names061.get(a.active,"")
    if a.active in ("run","recovery"):
        s=a.live()
        if s.get("state") in ("running","fault","stopped","stopping","interrupted"):
            source=s.get("projectSnapshot") or ({} if s.get("restarted") else a.project)
            step=next((i for i,row in enumerate(source.get("steps",()),1) if row["id"]==s.get("stepId")),None)
            phase=s.get("interruptedMotion") or s.get("motion") or s.get("phase")
            port=s.get("interruptedPort") or s.get("motionPort")
            verb={"aspirate":T("抽液","Aspirate"),"dispense":T("排液","Dispense"),
                  "wait":T("等待","Hold"),"select":T("切閥","Select"),
                  "checkpoint":T("人工確認","Confirm")}.get(phase,"")
            from outcome080 import saved as schedule_saved
            if a.active=="run" and schedule_saved(s):
                verb=T("排程已結束","Schedule ended")
            elif s.get("autoP8Homing"):
                port,verb=8,T("光電復位中","Hard Return")
            elif s.get("autoP8HomeUnconfirmed"):
                port,verb=8,T("復位未核實","Return unverified")
            detail=" ".join(x for x in (T(f"第 {step} 步", f"Step {step}") if step else "",
                                         f"P{port}" if port and verb else "",verb) if x)
            if detail:
                title+="  /  "+detail
            if a.active=="recovery" and s.get("recoveryRequired"):
                title+="  /  "+T("待核對","Review")
    if str(a.breadcrumb061["text"])!=title:
        a.breadcrumb061.configure(text=title)


def highlight(a):
    k=a.active if a.active in a.nav_frames else "settings"
    for name,b in {**a.nav,"recovery":a.quick}.items():
        f,i=a.nav_frames[name]
        fg,bg=(WHITE,ACTIVE) if name==k else (LIT,NAVY)
        f.configure(bg=bg); i.configure(bg=bg,fg=fg);b.configure(bg=bg,fg=fg,highlightbackground=bg)
    location(a)
    a.fit_header()


def update(a):
    busy=a.busy()
    pending = unresolved(a) if not busy else False
    # Keep the stop control in a fixed place even while editing an idle draft.
    alert=busy or pending or a.active in ("manual","recovery") or bool(a.test_cancel)
    a.stop_btn.configure(style="Danger.TButton" if alert else "Standby.TButton")
    if pending:
        a.indicator.configure(text=a.T("待核對","Review"),fg=RED)
    if a.active!="recovery":
        f,i=a.nav_frames["recovery"]
        bg,fg=("#7B4507",WHITE) if pending else (NAVY,LIT)
        f.configure(bg=bg);i.configure(bg=bg,fg=fg)
        a.quick.configure(fg=fg,bg=bg,highlightbackground=bg)
    a.fit_header()
    location(a)


def back(app,parent,info):
    # Do not duplicate the task bar when the last page is already Settings.
    show_settings=not app.trail061 or app.trail061[-1]!="settings"
    if not show_settings and app.active!="tubing":
        return
    b=row(parent,pady=(0,6))
    if show_settings:
        button(b,app.T("‹  設備設定","‹  Settings"),lambda:app.go("settings"),"flat").pack(side="left")
    if app.active=="tubing":
        button(b,app.T("單獨測試","Manual"),lambda:app.go("manual")).pack(side="right")

def recovery(app,parent):
    app.recovery_example = None
    from desktop import rc_panel
    return rc_panel.build(app, parent)

def settings(app,parent):
    """Direct destinations. Details stay on the page that owns the action."""
    T=app.T
    def route(key,tab=None):
        if key=="tools":app.tool_tab=tab
        if key=="tubing":app.tube_view=tab
        app.go(key)
    groups=(
        (T("實驗準備","Preparation"),(
            (T("管路配置","Tubing"),"tubing","route"),
            (T("試劑與廢液","Inventory"),"tools","stock"),
            (T("分段排氣","Priming"),"tubing","prime"),
            (T("實驗總覽","Overview"),"home",None))),
        (T("機台與維護","Device management"),(
            (T("設備與孔位","Devices and ports"),"setup",None),
            (T("檢查與復原","Check & recover"),"recovery",None),
            (T("進階診斷","Diagnostics"),"diagnostics",None),
            (T("校正與管路紀錄","Calibration"),"tools","dead"),
            (T("驗收紀錄","Device tests"),"acceptance",None))))
    holder=row(parent,pady=0)
    for index,(title,items) in enumerate(groups):
        holder.columnconfigure(index,weight=1,uniform="tools")
        section=card(holder,title)
        section.grid(column=index,row=0,sticky="new",padx=(0,7) if not index else (7,0))
        for text,key,sub in items:
            tk.Frame(section,bg=LINE,height=1).pack(fill="x",pady=(3,2))
            line=row(section,pady=0)
            action=lambda k=key,s=sub:route(k,s)
            jump=label(line,"›",15,TEAL,True,cursor="hand2")
            jump.pack(side="right",padx=5)
            jump.bind("<Button-1>",lambda event,fn=action:fn())
            tk.Button(line,text=text,command=action,fg=INK,bg=WHITE,
                      activeforeground=TEAL,activebackground=PALE,anchor="w",relief="flat",
                      highlightthickness=1,highlightbackground=WHITE,highlightcolor=TEAL,
                      borderwidth=0,padx=3,pady=8,cursor="hand2",
                      font=display.scaled_font(line,(FONT,11))).pack(side="left",fill="x",expand=True)

def _diagnostic_text(app):
    """Group the worker's RTU tail separately from manual and commissioning logs."""
    from run_record import validate_run_id
    import wire063
    T = app.T
    try:
        uid, rows = app.runner.diagnostic_trace()
        validate_run_id(uid)
        if app.status.get("runId") not in (None, uid):
            rows = []
        rows = wire063.checked(rows)
    except (AttributeError, ValueError, TypeError, RuntimeError, OSError):
        rows = []
    manual = "\n".join(str(s) for s in app.test_log)
    lines = [T("【自動流程 · 原始通訊】", "[Automatic run · raw RTU]")]
    if rows:
        lines += [f"run_id  {uid}",
                  T(f"保留尾端 {len(rows)} 筆交易（最多 {wire063.LIMIT} 筆） · UTC",
                    f"Latest {len(rows)} exchanges (limit {wire063.LIMIT}) · UTC"),
                  T("TX 為驅動程式回報的寫入資料，RX 為實際讀取的資料。結果 ok 僅代表封包通過檢查。",
                    "TX reflects driver-reported writes. RX shows bytes read. ok refers to the frame check only.")]
        for item in rows:
            seq, port = item["seq"], item["port"]
            tx = item["txHex"]
            if tx is None:
                tx = T("[寫入長度不明]", "[write length unknown]")
            if "requestHex" in item:
                lines.append(f'#{seq}  {port}  '+T("原請求", "Intended request")+"  "+item["requestHex"])
            lines.append(f'{item["txAt"]}  {port} TX  {tx or "[]"}  #{seq}')
            lines.append(f'{item["endAt"]}  {port} RX  {item["rxHex"] or "[]"}  #{seq}  '
                         f'{item["result"]}  {item["elapsedUs"]/1000:.3f} ms')
    else:
        lines.append(T("目前沒有可用的自動流程原始封包。其他實驗請至「實驗紀錄」匯出 JSON。",
                       "No automatic RTU trace available. For other runs export JSON from History."))
    lines += ["", T("【本次啟動 · 手動操作與機台核對】", "[Current session · manual and device checks]"),
              manual or T("尚無紀錄。","No entries.")]
    return "\n".join(lines), bool(rows or manual)


def diagnostics(app,parent):
    from datetime import datetime
    from desktop import storage
    from tkinter import filedialog
    T=app.T
    unit=card(parent,T("通訊診斷","Hardware session log"),
              T("自動流程與手動核對分開列出。請依時間與實驗編號核對，分享前請留意設備識別資訊。",
                "Check the run ID and timestamps. Review device identifiers before sharing."))
    unit.pack(fill="x")
    value, available = _diagnostic_text(app)
    def save():
        if app.busy() or not available:
            return
        path=filedialog.asksaveasfilename(parent=app.root,defaultextension=".txt",initialfile="Microwell_076_Hardware_Diagnostics.txt")
        if path:
            try:
                stamp = datetime.now().astimezone().isoformat(timespec="seconds")
                storage.save_file(storage.require_export_path(path,app.path.parent.parent),
                                  f"HARDWARE\nexported  {stamp}\n{value}\n")
            except Exception as exc:app.error(exc)
    bar=row(unit)
    if getattr(app,"stage060","main")=="main":
        button(bar,T("單獨測試","Manual tests"),lambda:app.go("manual")).pack(side="left")
    button(bar,T("匯出紀錄","Export log"),save,"primary",state="normal" if available else "disabled").pack(side="right")
    body=row(unit)
    text=tk.Text(body,font=display.scaled_font(body,("Consolas",10)),height=21,width=76,wrap="word",bg="#f5f8fc",fg=INK,relief="flat",padx=12,pady=10)
    sc=ttk.Scrollbar(body,command=text.yview); sc.pack(side="right",fill="y")
    text.config(yscrollcommand=sc.set);text.pack(side="left",fill="both",expand=True)
    text.insert("1.0",value)
    text.configure(state="disabled")
