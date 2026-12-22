"""Actual I/O worker handoff and the next user action, with in-memory replies."""
import time
import unittest
from unittest.mock import patch
import test_startup081 as cases
from desktop import application, session060, welcome060
from test_manual034 import NoDelayEvent


class Gate081(unittest.TestCase):
    def setUp(self):
        self.case=c=cases.Startup081()
        self.addCleanup(c.doCleanups)
        c.mount()
        self.app=c.app

    def test_actual_thread_and_queue_at_startup(self):
        a,c=self.app,self.case
        # Restore normal worker and event-loop poll. No Tcl calls from the worker.
        a.io=application.Application.io.__get__(a)
        c.inspect()
        end=time.monotonic()+8
        while a.pending and time.monotonic()<end:
            time.sleep(.01)
            a.poll()
        self.assertFalse(a.pending)
        c.released()
        self.assertEqual(len(c.t.rig.frames)-c.before,66)

    def test_exit_immediately_after_success_offers_no_home(self):
        a,c=self.app,self.case
        c.inspect()
        c.released()
        before=list(c.t.rig.frames)
        c.w.tcl.createcommand('toplevel', c.w.make)
        with patch.object(welcome060,'_show'),patch.object(a,'_reset060') as home:
            a.close()
            home.assert_not_called()
        self.assertIn('直接關閉，不再復位',c.w.labels())
        self.assertEqual(c.w.errors,[])
        self.assertEqual(before,c.t.rig.frames)

    def test_next_station_check_does_not_default_to_homing(self):
        a,c=self.app,self.case
        c.inspect()
        c.released()
        with patch.object(session060,'Event',NoDelayEvent):
            a.page.next.invoke()
        self.assertEqual(c.w.errors,[])
        self.assertEqual(a.active,'gate')
        self.assertEqual(a.reading060['position'],0)
        self.assertFalse(a.reading060['pending'])
        self.assertEqual(a.continue_button060.cget('text'),'繼續執行')
        self.assertNotIn('建議',a.home_button060.cget('text'))
        self.assertTrue(all(tx[1]==3 for _,tx in c.t.rig.frames[c.before:]))
        c.prompt.assert_not_called()
