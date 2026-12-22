"""Return monitor hand-off to one physical review, with real locks and in-memory RTU."""
import json
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import modbus
from desktop import recovery051, severe074
from test_center074 import SevereCenterRig
import test_center077 as guided


class HomeHandoff(SevereCenterRig, TestCase):
    attach = guided.GuidedCard.attach
    read = guided.GuidedCard.read
    switch = guided.GuidedCard.switch
    release = guided.GuidedCard.release

    def begin(self, **kwargs):
        c = self.read(**kwargs)
        self.switch(c)
        self.optical_switch()
        self.h.ask.return_value = True
        return c

    def home(self, **kwargs):
        c = self.begin(**kwargs)
        with patch.object(severe074, 'inspect', wraps=severe074.inspect) as reopen:
            c.submit_button.invoke()
            reopen.assert_not_called()
        self.assertEqual(c.action, 'resolve', self.h.w.labels())
        self.assertTrue(c.snapshot.home_receipt)
        self.assertTrue(recovery051.pending(self.t.root))
        self.assertIsNone(c.retry)
        self.assertFalse(c.consents or c.arm())
        self.h.ask.assert_called_once()
        self.check_lock(route=True, home=True)
        return c

    def still_held(self):
        self.assertTrue(recovery051.pending(self.t.root))
        self.page.on_release077.assert_not_called()
        self.assertFalse(list(self.t.root.glob('recovery051-*.review-*.json')))
        self.check_lock(route=True, home=True)

    def test_only_two_home_sample_pairs_before_one_live_confirmation(self):
        c = self.home()
        frames = self.t.rig.frames
        after = frames[frames.index(('COM4',modbus.write_request(128,4,65535))) + 1:]
        self.assertTrue(all(f[1] == 3 for _, f in after))
        for reg in (3,7):
            self.assertEqual(after.count(('COM4', modbus.read_request(128,reg,2))), 2)
            self.assertNotIn(('COM4', modbus.read_request(128,reg,1)), after)
        self.assertEqual(after.count(('COM5', modbus.read_request(128,1,2))), 2)
        report = json.loads(Path(c.snapshot.report).read_bytes())
        self.assertEqual(report['homeResultSHA256'],c.snapshot.home_receipt)
        self.assertEqual(report['homeStoppedZeroSamples'],2)
        self.assertEqual(report['nextAction'],'resolve')
        self.assertIs(report['release'], False)
        self.assertIn('機械零點', c.submit_button.cget('text'))
        self.assertIn('24 V', self.h.w.labels())
        at = len(frames)
        c.submit()
        c._run('resolve')
        self.assertEqual(len(frames), at)
        self.still_held()
        with patch.object(recovery051,'perform', wraps=recovery051.perform) as second_service:
            self.release(c, home=True)
            second_service.assert_not_called()
        self.assertEqual(frames[at:].count(('COM4',modbus.read_request(128,3,1))),3)
        review, = self.t.root.glob('recovery051-*.review-*.json')
        doc=json.loads(review.read_bytes())
        self.assertEqual((doc['samples'],doc['deviceWrites'],doc['resumed']), (3,0,False))
        self.assertTrue(doc['referenceConfirmed'] and doc['physicalStop'])

    def test_english_review_no_new_modal_or_motion(self):
        c = self.home(lang="en")
        self.assertIn('mechanical zero', c.submit_button.cget('text'))
        self.assertNotIn('復位',self.h.w.labels())
        self.release(c, home=True)
        self.h.ask.assert_called_once()

    def test_cancel_between_worker_completion_and_display_refuses_handoff(self):
        c = self.begin()
        def delayed(work,done):
            result=work()
            self.assertTrue(result.home_receipt)
            c.cancel.set()
            done(result)
        with patch.object(self.app,'io',side_effect=delayed):
            c.submit_button.invoke()
        self.assertEqual(c.state,'failed')
        self.assertIsNone(c.submit_button)
        self.still_held()

    def test_campaign_revision_and_stale_button_cannot_confirm(self):
        c = self.home()
        at=len(self.t.rig.frames)
        snapshot,ticket=c.snapshot,c._ticket
        self.page.paint()
        c._activate(snapshot,'resolve',ticket)
        with patch.object(self.app,'revision061',self.app.revision061+1):
            c.submit_button.invoke()
        self.assertEqual(len(self.t.rig.frames),at)
        self.still_held()

    def test_changed_project_does_not_start_release(self):
        c = self.home()
        at=len(self.t.rig.frames)
        self.app.project['name'] += 'changed'
        c.submit_button.invoke()
        self.assertEqual(len(self.t.rig.frames),at)
        self.assertIsNone(c.submit_button)
        self.still_held()

    def test_replaced_service_receipt_retains_both_locks(self):
        c = self.home()
        path, = self.t.root.glob('recovery051-*.result.json')
        path.write_bytes(path.read_bytes()+b' ')
        c.submit_button.invoke()
        self.assertEqual(c.state,'failed')
        self.still_held()

    def test_changed_report_is_not_a_valid_review(self):
        c = self.home()
        path=Path(c.snapshot.report)
        path.write_bytes(path.read_bytes()+b' ')
        c.submit_button.invoke()
        self.assertEqual(c.state,'failed')
        self.still_held()

    def test_nonzero_comparison_after_confirmation_retains_both_locks(self):
        c = self.home()
        self.t.pump[3]=26844
        c.submit_button.invoke()
        self.assertEqual(c.state,'failed')
        self.still_held()

    def test_changed_port_when_confirmed_retains_both_locks(self):
        c = self.home()
        self.t.valve.update({1:1,2:1})
        c.submit_button.invoke()
        self.assertEqual(c.state,'failed')
        self.still_held()

    def test_new_alarm_blocks_home_review(self):
        c = self.home()
        self.t.pump[31]=1
        c.submit_button.invoke()
        self.assertEqual(c.state,'failed')
        self.still_held()

    def test_motion_restart_after_home_requires_recheck(self):
        c = self.home()
        self.t.pump[8]=1
        c.submit_button.invoke()
        self.assertEqual(c.state,'failed')
        self.still_held()

    def test_adapter_change_after_home_blocks_release(self):
        c = self.home()
        self.t.rig.ports[0]['serial_number']='substituted'
        c.submit_button.invoke()
        self.assertEqual(c.state,'failed')
        self.still_held()

    def test_cancel_final_check_retains_latches_and_no_stop_or_home_write(self):
        c = self.home()
        def cancel(port,reg,width):
            if port=='COM4' and reg==3:
                self.app.stop()
        self.t.rig.on_read=cancel
        c.submit_button.invoke()
        self.assertEqual(c.state,'failed')
        self.still_held()
