"""Windowed launcher. The installed shortcut invokes the isolated GUI executable."""
import ctypes
import os
from pathlib import Path
import sys
import traceback

from desktop import VERSION


def report_problem(text):
    if sys.platform == "win32":
        ctypes.windll.user32.MessageBoxW(None, str(text), "Microwell Flow Desktop", 0x30)
    elif sys.stderr:
        print(text, file=sys.stderr)


def unique(name):
    if sys.platform != "win32":
        return True
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
    kernel.CreateMutexW.restype = wintypes.HANDLE
    ctypes.set_last_error(0)
    # Hold through process exit. These names are shared with the two prior releases.
    handle = kernel.CreateMutexW(None, False, name)
    err = ctypes.get_last_error()
    if not handle:
        raise ctypes.WinError(err)
    return err != 183


def run(base):
    if sys.platform == "win32":
        ctypes.windll.user32.SetProcessDPIAware()
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Microwell.Flow.061")
        # Do not inherit Tcl paths from a different Windows Python distribution.
        for key in ("TK_LIBRARY", "TCL_LIBRARY", "TCLLIBPATH"):
            os.environ.pop(key, None)
    import tkinter as tk
    import executor
    from desktop.application import Application
    from desktop import rc_start
    path = rc_start.resolve_workspace(base, False)
    rc_start.check_driver()
    root = tk.Tk()
    root.geometry("+12+12")
    icon = Path(sys.executable).resolve().parent.parent.parent / "Microwell.ico"
    if sys.platform == "win32" and icon.exists():
        root.iconbitmap(default=str(icon))
    runner = executor.Runner(storage=path, app_version=VERSION)

    def event_error(ex, value, tb):
        error = "".join(traceback.format_exception(ex, value, tb))
        # A failing view must not take the stop path away from the operator.
        if runner.snapshot()["state"] in executor.ACTIVE:
            runner.stop()
        current_app = getattr(root, "_active_controller", None)
        if current_app is not None and current_app.test_cancel is not None:
            current_app.test_cancel.set()
        root.report_callback_exception = tk.Tk.report_callback_exception.__get__(root)
        try:
            path.mkdir(parents=True, exist_ok=True)
            (path / "desktop-error.txt").write_text(error, encoding="utf-8")
        finally:
            report_problem("介面發生錯誤，請確認設備狀態。Check equipment status.\n" + str(value))
            root.report_callback_exception = event_error
    root.report_callback_exception = event_error
    app = Application(root, path, runner)
    root._active_controller = app
    root.mainloop()


def main():
    # Retired diagnostic switches must never accidentally start the controller.
    if len(sys.argv) != 1:
        return 2
    try:
        from run_record import state_directory
        if not all(unique(name) for name in ("MicrowellFlow.Controller.021", "MicrowellFlow.Preview.040")):
            report_problem("Microwell Flow 已開啟。請先完成操作，再關閉舊視窗。\nClose the other Microwell Flow window after operations finish.")
            return 2
        run(state_directory().parent)
        return 0
    except Exception as exc:
        report_problem("無法開啟桌面版，原始資料已保留。Unable to open Microwell Flow.\n" + str(exc))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
