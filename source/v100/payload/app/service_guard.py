"""Persistent interlock for a recovery command whose outcome needs review.

A marker can predate every other latch, including when a recovery action
was initiated with the controller idle. Only recovery051 can archive it.
"""
from pathlib import Path
import stat

PENDING = "recovery051.pending"
REVIEW = "Open Check & recovery to verify the previous recovery action first."
REVIEW_ZH = "上一次復原操作尚待核對，請先開啟「檢查與復原」。"


def pending(folder):
    """Allow a new workspace, but never interpret unreadable or linked state as clear."""
    try:
        root = Path(folder)
        try:
            mode = root.lstat().st_mode
        except FileNotFoundError:
            # A first launch may precede creation of the workspace.
            return False
        if not stat.S_ISDIR(mode) or getattr(root, "is_junction", lambda: False)():
            return True
        try:
            (root / PENDING).lstat()  # includes dangling symlinks, directories and empty files
        except FileNotFoundError:
            return False
        return True
    except (OSError, TypeError, ValueError, RuntimeError):
        return True


def require_clear(folder, tr):
    if pending(folder):
        raise ValueError(tr(REVIEW_ZH, REVIEW))
