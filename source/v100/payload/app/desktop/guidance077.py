"""One guided path on the active monitor or startup check.

No device code here. A UI match can request an inspection, never a release.
The timeout route is strictly read-only. Actuation belongs only to severe074.
"""
import os
from desktop import position063, verify064, quick070, rapid071, progress070, plan070, timeout078
from desktop.widgets import tk, label, button, WHITE, BLUE, TEAL, AMBER, MUTED, INK, RED


def candidate(s):
    """Use only the supervised read-only path for communication incidents."""
    if quick070.home_pending(s):
        return False
    if timeout078.inspectable(s):
        return True
    if (not isinstance(s,dict) or s.get('state')!='fault' or s.get('recoveryRequired') is not True
            or s.get('mode')!='hardware-position-derived' or s.get('faultDevice')!='pump'
            or s.get('interruptedMotion')!='dispense' or s.get('requestedTargetUl')!=0
            or s.get('stopAttempted') is not True or s.get('stopAcknowledged') is not True
            or any(s.get(k) for k in ('stopWritePrevented','stopError','storageError','powerWarning',
                'postStopWarning','faultTransaction','primeCount','recoveryEventsDamaged'))):
        return False
    t=s.get('postStopReadback')
    a=position063.anomaly(s)
    return bool(isinstance(t,dict) and t.get('samples')==2 and t.get('reportedStopped') is True
        and type(t.get('pumpMotion')) is int and t['pumpMotion']==0 and not t.get('error')
        and a and a['raw']==26844 and a['targetRaw'] in (0,None) and a['port']==s.get('interruptedPort')
        and not verify064.motion_risk(s))


def eligible(app,s):
    if (not candidate(s) or getattr(app,'preview',True) is not False or app.busy()
            or not callable(getattr(app,'io',None)) or not rapid071.context(app,s)
            or any(getattr(app,k,False) for k in ('dialog060','closing060','exiting060','finished060'))):
        return False
    try:
        from run_record import validate_run_id
        record,rid=app.runner.record,s['runId']
        validate_run_id(rid)
        if timeout078.inspectable(s) and not quick070.pending_archive(record,rid):
            return False
        root=record.directory
        stamp=record.runs / (rid+'.progress.json')
        if (root!=app.path.parent.parent or record.runs.is_symlink() or record.marker.is_symlink()
                or stamp.is_symlink() or not stamp.is_file() or not record.interrupted(rid)
                or any((root/('manual-'+d+'.pending')).exists() for d in ('pump','valve'))):
            return False
        return True
    except (ValueError,OSError,KeyError,AttributeError,TypeError):
        return False


def _text(frame,text,color=MUTED,size=10,bold=False):
    w=label(frame,text,size,color,bold,wraplength=500,justify="left")
    w.pack(fill='x',pady=(1,4))
    w.bind('<Configure>',lambda e:w.configure(wraplength=max(140,e.width-6)))
    return w


def _context(record,s,T):
    """Use the sealed action order, never the editable workflow or a percent."""
    try:
        view=progress070.inspect(record,s['runId'])
        n=view['pending']
        if view['sealed'] and n is not None:
            r=view['rows'][n]
            if (r['index']==s['strokeIndex'] and r['direction']=='dispense' and
                    r['port']==s['interruptedPort'] and r['stepId']==s['stepId']):
                p=view['original']
                step,count,port=r['step'],len(p['steps']),r['port']
                title=next((i['name'][:32] for i in p['ports'] if i['id']==port),'')
                source=p['steps'][step-1].get('sourcePort')
                dest=T(f'第 {step}／{count} 步',f'Step {step} of {count}')
                if source and r['phase']=='delivery':
                    reagent=next((i['name'][:32] for i in p['ports'] if i['id']==source),'')
                    dest+=T(f'  ·  {reagent} 注入 P{port}',f'  ·  {reagent} into P{port}')
                else:
                    dest+=T(f'  ·  排至 P{port} {title}',f'  ·  Dispense to P{port} {title}')
                return dest,n==len(view['rows'])-1
    except (ValueError,OSError,AttributeError,KeyError,TypeError,IndexError,RecursionError,RuntimeError):
        pass
    return T('排液末端待核實','Dispense endpoint unverified'),None


def folder(record,rid):
    try:
        from bundle077 import location
        path=location(record,rid)
        if path.parent.is_dir() and path.parent.resolve(strict=True).parent.parent==record.directory.resolve(strict=True):
            return path
    except (OSError,ValueError,TypeError,RuntimeError,AttributeError):
        pass
    return None


def open_folder(app,rid):
    if app.busy():
        return
    try:
        path=folder(app.runner.record,rid)
        if path is None:
            raise ValueError
        if os.name=='nt':
            os.startfile(str(path.parent.absolute()),'open')
        else:
            app.notify(str(path.parent))
    except (OSError,ValueError,RuntimeError):
        app.notify(app.T('無法開啟診斷資料夾，請檢查本機紀錄。','Cannot open diagnostics. Check local storage.'),True)


def link(app,frame,rid):
    if not getattr(app,'preview',True) and folder(getattr(app.runner,'record',None),rid):
        w=button(frame,app.T('開啟診斷資料夾','Open diagnostics'),lambda:open_folder(app,rid),'flat')
        w.pack(side='left')
        return w


class Inline:
    """Install after the run worker has closed all ports. At most one automatic
    read per mount. Never carry actions or consent to a new panel or job."""
    def __init__(self,app,frame,s):
        from desktop import rc_panel, center074
        self.app,self.frame,self.rid=app,frame,s['runId']
        T=app.T
        self.context,self.last=_context(app.runner.record,s,T)
        if timeout078.incident(s):
            heading=T('排液末端通訊異常','Dispense communication issue')
        elif timeout078.candidate(s):
            heading=T('排液末端通訊逾時','Dispense read timed out')
        else:
            heading=T('排液末端異常','Dispense endpoint fault')
        self.title=_text(frame,heading,AMBER,15,True)
        _text(frame,self.context,INK,11,True)
        self.warning=None
        if timeout078.incident(s):
            if s.get("stopWritePrevented") is True:
                notice=T("當時未送出 STOP，請立即確認現場停機狀態。只會唯讀核對，不會自動解鎖。",
                         "STOP was not sent. Check physical stop immediately. Read-only checks. No automatic unlock.")
            else:
                notice=T("STOP 已收到回覆。將重新唯讀核對六輪，請確認現場停機狀態。",
                         "STOP acknowledged. Six fresh read-only checks. Verify physical stop on site.")
            self.warning=_text(frame,notice,RED if s.get("stopWritePrevented") else AMBER,11,True)
        self.body=tk.Frame(frame,bg=WHITE)
        self.body.pack(fill='x')
        self.panel=p=rc_panel.Panel(app,self.body,embedded=self)
        p.on_release077=self.released
        p.center074=center074.Guided(p)
        p.paint()
        self.footer=tk.Frame(frame,bg=WHITE)
        self.footer.pack(fill='x')
        self.advanced=button(self.footer,T('完整復原與備用方案','Full recovery and alternatives'),
                             self._advanced,'flat')
        self.advanced.pack(side='left')
        self.result=None
        self.diag=link(app,self.footer,self.rid)
        stats=s.get('dispenseDiagnostics') or {}
        if stats.get('issues') or s.get('diagnosticsReady') is False:
            _text(self.body,T('診斷資料未完整儲存。請保留原始紀錄並檢查儲存空間。',
                              'Diagnostics incomplete. Keep the original record and check storage.'),AMBER)
        app.root.after_idle(self.inspect)

    def _advanced(self):
        if rapid071.current(self.panel) and not self.panel.center074.confirming:
            self.app.go('recovery')

    def inspect(self):
        p=self.panel
        if p.center074.state!='idle' or not p.body.winfo_exists():
            return
        worker=getattr(self.app.runner,'thread',None)
        if worker is not None and worker.is_alive():
            self.app.root.after(150,self.inspect)
            return
        if (not p.center074._current() or not eligible(self.app,self.app.status)):
            p.center074.state='failed'
            p.center074.outcome=self.app.T('設備或紀錄已變更，請開啟完整復原核對。','Setup or records changed. Open full recovery.')
            p.paint()
            return
        # Consume at most one automatic opportunity on this process's
        # first startup inspection. Never arm a retry via a tab or redraw.
        a=self.app
        if (a.active=='gate' and a.stage060=='check' and a.status.get('restarted') is True
                and getattr(a,'startup_run081',None)==self.rid and not p.center074.timeout078
                and not getattr(a.runner,'_startup081_attempted',False)):
            a.runner._startup081_attempted=True
            p.center074.startup081=True
        p.center074.check()

    def released(self):
        a,T=self.app,self.app.T
        if self.result is not None or not self.body.winfo_exists():
            return
        if (self.panel.state!='released' or a.status.get('state')!='idle'
                or a.status.get('recoveryRequired') or not rapid071.current(self.panel)):
            return
        self.title.configure(text=T('機台復原完成  100%','Machine recovery complete  100%'),fg=TEAL)
        self.body.pack_forget()
        self.footer.pack_forget()
        if self.warning is not None:
            self.warning.pack_forget()
        self.result=box=tk.Frame(self.frame,bg=WHITE)
        box.pack(fill='x')
        port=a.status.get('valvePort')
        _text(box,T(f'已解鎖  ·  柱塞回讀 0 µL  ·  閥位 P{port}',
                    f'Unlocked  ·  Plunger 0 µL  ·  Valve P{port}'),TEAL,11,True)
        if self.panel.center074.auto081:
            self.title.configure(text=T("啟動核對 6／6，機台已自動解鎖",
                                        "Startup checks 6/6 · Automatically unlocked"))
            _text(box,T("未切閥或復位。下次操作前請確認實際零點及流路。若曾斷電或零點不明，請先核實機械零點。",
                        "No routing or homing. Check the physical reference and fluid path before use, especially after a power loss."),INK)
        if self.last is True:
            status=T('實驗已結束，最後一次排液量待核實','Run ended. Final dispense volume unverified.')
            detail=T('已無後續步驟。原紀錄保留為中斷，未補液或重跑。',
                     'No later steps. Original run remains interrupted. No dose repeated or resumed.')
        else:
            status=T('實驗仍列中斷，本次排液量待核實','Run interrupted. Dispensed volume unverified.')
            detail=T('未補液、未續跑。請先核對行程紀錄。','No repeat dose or resumption. Review the stroke record.')
        _text(box,status,AMBER,13,True)
        _text(box,detail,INK)
        if a.active=='gate':
            def next_check():
                if a.busy() or a.page is not self or a.active!='gate':
                    return
                a.back060()
                if self.panel.center074.auto081 and a.active=='gate' and a.page is not self:
                    a.read060()
            self.next=button(box,T('返回機台狀態確認','Back to machine check'),next_check,'primary')
        elif self.last is False:
            self.next=button(box,T('檢視剩餘行程','Review remaining actions'),lambda:plan070.open_review(a,self.rid),'primary')
        else:
            self.next=button(box,T('返回流程編輯','Back to editor'),lambda:a.go('protocol'),'primary')
        self.next.pack(fill='x',pady=(10,6))
        flag=getattr(a.runner.record,'_export_ok077',None)
        if flag==(self.rid,True):
            _text(box,T('已更新本次診斷 ZIP，包含排液通訊與復原紀錄。',
                        'Diagnostic ZIP updated with dispense traces and recovery events.'))
        else:
            _text(box,T('本次診斷資料未齊全。請檢查儲存空間、保留原始封存。舊版無逐次排液紀錄。',
                        'Diagnostics incomplete. Check storage and retain the archive. Earlier versions lack per-dispense traces.'),AMBER)
        self.diag=link(a,box,self.rid)

    def update(self,s,grade):
        p=self.panel
        if p.state=='released':
            return bool(self.result is not None and s.get('state')=='idle' and not s.get('recoveryRequired'))
        if s.get('runId')!=self.rid or not s.get('recoveryRequired'):
            return False
        state='disabled' if self.app.busy() or p.center074.confirming else 'normal'
        self.advanced.configure(state=state)
        if self.diag:
            self.diag.configure(state=state)
        p.tick()
        return True
