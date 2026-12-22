"""A completed run's final zero cannot cover later manual observations.

These are Tcl callbacks with in-memory Modbus transports only.
"""
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import modbus
from desktop import VERSION, history, pumpview, welcome060
from test_center074 import SevereCenterRig
from test_manual034 import NoDelayEvent


class ManualExit(SevereCenterRig, unittest.TestCase):
    def after_run(self):
        t = self.t
        t.runner.app_version = VERSION
        t.rig.on_read = None
        t.rig.filter = lambda *args: args[-1]
        completed = t.execute(state='completed')
        self.assertEqual(completed['archiveState'], 'complete')
        app = self.h.gate()
        app.page060('main', 'run')
        app.hardware_live = True
        app.poll()  # sets the real post-run zero hint and stores the history row
        self.assertTrue(app.checked_zero060)
        with patch.object(history.ttk.Treeview,'selection',return_value=('0',)), \
             patch.object(history.ttk.Treeview,'get_children',return_value=('0',)):
            app.page.current_action.invoke()
        self.assertEqual(app.active, 'history')
        app.go('manual')
        self.assertEqual(app.active, 'manual')
        self.enterContext(patch.object(modbus,'time',SimpleNamespace(
            monotonic=time.monotonic, sleep=lambda _:None)))
        self.enterContext(patch.object(pumpview,'Event',NoDelayEvent))
        return app

    def check_exit(self, app):
        # A manual operation does not rewrite the original run's endpoint.
        self.assertEqual(self.t.runner.snapshot()['pumpPositionUl'], 0)
        self.assertEqual(self.t.pump[3], 3)
        self.assertEqual(app.page.check.position, 3)
        recorded = list(self.t.rig.frames)
        self.h.w.tcl.createcommand('toplevel', self.h.w.make)
        with patch.object(welcome060,'_show'), patch.object(app,'_reset060') as home:
            app.close()
            home.assert_not_called()
        self.assertFalse(self.h.w.errors, self.h.w.errors)
        self.assertEqual(self.t.rig.frames, recorded)
        labels = self.h.w.labels()
        self.assertIn('要如何結束本次操作？', labels)
        self.assertNotIn('直接關閉，不再復位', labels)
        self.assertNotIn('結束時已核對回零', labels)

    def test_manual_draw_retires_completed_runs_zero(self):
        app = self.after_run()
        p = app.page
        p.verify.invoke()
        self.assertEqual(p.check.position, 0)
        before = len(self.t.commands)
        p.amount.set('3')
        with patch.object(p,'ask',return_value=True):
            p.draw.invoke()
        self.assertEqual(self.t.commands[before:], [('COM4',7,1),('COM4',4,3)])
        self.check_exit(app)

    def test_manual_read_of_changed_position_retires_zero_without_a_write(self):
        app = self.after_run()
        before = list(self.t.commands)
        self.t.pump.update({3:3,4:3,8:0})
        app.page.verify.invoke()
        self.assertEqual(before, self.t.commands)
        self.check_exit(app)
