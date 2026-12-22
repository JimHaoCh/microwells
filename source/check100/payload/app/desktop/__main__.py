"""Read the most recent saved run on startup. The user chooses what to share."""
import os
from pathlib import Path
import sys
from desktop import VERSION


def run(base):
    import tkinter as tk
    from tkinter import ttk, filedialog, messagebox, font
    from desktop.ratepreview068 import open_preview
    from evidence068 import make_report, stamp
    root=tk.Tk()
    root.title('Microwell Check   /   V'+VERSION+'   ·   唯讀診斷')
    icon=Path(sys.executable).resolve().parent.parent.parent/'Microwell.ico'
    if sys.platform=='win32' and icon.exists():
        root.iconbitmap(default=str(icon))
    font.nametofont('TkDefaultFont').configure(family='Microsoft JhengHei UI',size=10)
    scale=max(1.,root.winfo_fpixels('1i')/96.)
    width=min(int(790*scale),root.winfo_screenwidth()-70)
    height=min(int(586*scale),root.winfo_screenheight()-95)
    root.geometry(f'{width}x{height}')
    root.minsize(min(width,540),min(height,385))
    ink,muted,teal,amber,white='#163248','#496579','#006E69','#914206','#FFFFFF'
    root.configure(bg=white,padx=20,pady=15)
    def row(**kw):
        w=tk.Frame(root,bg=white)
        w.pack(fill='x',**kw)
        return w
    def label(parent,text,size=10,color=ink,bold=False,**kw):
        w=tk.Label(parent,bg=white,fg=color,text=text,justify='left',anchor='w',
                   font=('Microsoft JhengHei UI',size,'bold' if bold else 'normal'))
        w.pack(**kw)
        return w
    def button(parent,text,command,primary=False,side='left'):
        w=tk.Button(parent,text=text,command=command,padx=11,pady=6,cursor='hand2',
                    bg=teal if primary else '#E7F0F4',fg=white if primary else ink,
                    relief='flat',activebackground='#CAEEEB',activeforeground=ink)
        w.pack(side=side,padx=(0,7))
        return w
    top=row()
    label(top,'Microwell Check',15,ink,True,side='left')
    label(top,'唯讀   /   不開啟 COM 埠',10,teal,True,side='right')
    controls=row(pady=(13,10))
    title=label(root,'讀取最近一次自動流程…',14,teal,True,fill='x')
    meta=label(root,'',10,muted,fill='x',pady=(2,10))
    foot=row(side='bottom',pady=(10,0))
    saved_label=label(root,'',9,muted,side='bottom',fill='x',pady=(9,0))
    area=tk.Frame(root,bg='#F2F7F9',padx=11,pady=9)
    area.pack(fill='both',expand=True)
    view=tk.Text(area,wrap='word',width=18,height=4,relief='flat',bg='#F2F7F9',fg=ink,
                 font=('Microsoft JhengHei UI',11),spacing1=4,spacing2=4,spacing3=7)
    scroll=ttk.Scrollbar(area,orient='vertical',command=view.yview)
    view.configure(yscrollcommand=scroll.set)
    scroll.pack(side='right',fill='y')
    view.pack(fill='both',expand=True)
    view.tag_configure('alert',foreground=amber)
    view.tag_configure('hint',foreground=muted)
    view.tag_configure('strong',foreground=teal)
    saved=None

    def fit(event):
        if event.widget==root:
            for item in (title,meta,saved_label):
                item.configure(wraplength=max(250,event.width-60))

    def show(lines):
        view.configure(state='normal')
        view.delete('1.0','end')
        for line in lines:
            tag='alert' if '越界' in line or '仍在' in line else 'strong' if '三組' in line else 'hint' if '無法確認' in line else 'body'
            view.insert('end',line+'\n',tag)
        view.configure(state='disabled')
        view.yview_moveto(0)

    def read(path=None):
        nonlocal saved
        saved=None
        reveal.configure(state='disabled')
        copy.configure(state='disabled')
        saved_label.configure(text='尚未產生報告')
        meta.configure(text='')
        title.configure(text='正在核對本機紀錄…',fg=teal)
        root.update_idletasks()
        try:
            result,saved=make_report(base,path)
        except Exception as exc:
            title.configure(text='尚未取得可判讀的完整紀錄',fg=amber)
            explanation=str(exc)
            if type(exc) not in (FileNotFoundError,ValueError) or not explanation or explanation[0].isascii():
                explanation='請核對檔案格式、存取權限與磁碟空間。原始檔案已保留。'
            show([explanation,'請在 Flow 自動流程完成或中斷處理結束後讀取。也可選擇先前匯出的流程紀錄 JSON 或旁錄 JSON。',
                  '本工具不會操作設備。舊版未保存的通訊無法事後補回。'])
            return
        state={'fault':'異常中斷','completed':'已完成','stopped':'使用者中止'}[result['state']]
        if result.get('scheduleOutcome')=='ended_unverified':
            state='末次排液量待核實'
        started=stamp(result['startedAt']).astimezone().strftime('%Y-%m-%d %H:%M:%S')
        title.configure(text=result['headline'],fg=teal if result['state']=='completed' else amber)
        meta.configure(text=f"{started}   ·   Flow {result['flow']}   ·   {state}   ·   {result['source']}   ·   {result['runId'][:8]}")
        show(result['notes'])
        hint = ('摘要已儲存。排液末段 5 秒的通訊請至 Flow「開啟診斷資料夾」查看 ZIP。'
                if result['flow'] in ('0.7.7','0.7.8','0.7.9','0.7.10','0.7.11','0.7.12','0.7.13','0.7.14','0.8.0','0.8.1','0.8.2','0.8.3','0.8.4','0.8.5','1.0.0') else '已在本機建立報告。請核對執行時間，只需回傳下列 JSON 檔。')
        saved_label.configure(text=hint+'\n'+saved.name)
        reveal.configure(state='normal')
        copy.configure(state='normal')

    def statistics():
        nonlocal saved
        saved=None
        reveal.configure(state='disabled')
        copy.configure(state='disabled')
        saved_label.configure(text='正在核對歷史統計檔…')
        title.configure(text='自動抽排統計',fg=teal)
        meta.configure(text=f'本機保留的 V0.7.0 至 V{VERSION} 紀錄')
        root.update_idletasks()
        try:
            from trend070 import export
            result,saved=export(base)
        except Exception:
            show(['無法讀取或匯出統計。請檢查本機紀錄、存取權限和磁碟空間。',
                  '按「讀取最新」可回到單次報告。'])
            saved_label.configure(text='尚未建立統計檔')
            title.configure(fg=amber)
            return
        show(result['notes'])
        saved_label.configure(text='已匯出跨流程統計。只需當次報告時，請按「讀取最新」。\n'+saved.name)
        reveal.configure(state='normal')
        copy.configure(state='normal')

    def choose():
        path=filedialog.askopenfilename(parent=root,title='選擇 Flow 匯出紀錄或旁錄',
                    filetypes=[('Flow JSON','*.json'),('Flow 本機事件檔','*.jsonl')])
        if path:
            read(path)

    def folder():
        if saved is not None:
            try:
                os.startfile(str(saved.parent))
            except (AttributeError,OSError):
                messagebox.showinfo('報告位置',str(saved),parent=root)

    def clipboard():
        if saved is not None:
            root.clipboard_clear()
            root.clipboard_append(str(saved))
            saved_label.configure(text='已複製完整路徑，可貼到上傳視窗的檔名欄。\n'+saved.name)

    button(controls,'讀取最新',read)
    button(controls,'選擇紀錄',choose)
    button(controls,'行程統計',statistics)
    button(controls,'流率換算預覽',lambda:open_preview(root,lambda a,b:a),side='right')
    reveal=button(foot,'開啟報告資料夾',folder,True)
    copy=button(foot,'複製檔案路徑',clipboard)
    button(foot,'關閉',root.destroy,side='right')
    root.bind('<Configure>',fit)
    root.after(100,read)
    root.mainloop()


def main():
    if len(sys.argv)!=1:
        return 2
    try:
        if sys.platform=='win32':
            import ctypes
            ctypes.windll.user32.SetProcessDPIAware()
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('Microwell.Check.071')
            for key in ('TK_LIBRARY','TCL_LIBRARY','TCLLIBPATH'):
                os.environ.pop(key,None)
        run(Path(os.environ['LOCALAPPDATA']))
    except Exception as e:
        if sys.platform=='win32':
            ctypes.windll.user32.MessageBoxW(None,'無法開啟唯讀工具。\n'+str(e),'Microwell Check',0x30)
        else:
            raise
        return 1
    return 0


if __name__=='__main__':
    raise SystemExit(main())
