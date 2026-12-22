"""Diagnostics do not replace a motion receipt or block a STOP."""
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZipFile
from hashlib import sha256
import json

from run_record import encoded
import bundle077 as bundle
import test_tails077 as cases
import test_settled067 as recipe
from desktop import guidance077 as guide


class Bundle(TestCase):
    def execute(self):
        self.case=f=cases.TailIntegration()
        f.setUp()
        self.addCleanup(f.doCleanups)
        f.play([0,1,2,0,0],[recipe.infusion(condition=10,cycles=1),recipe.wash(cycles=2),
                            dict(recipe.wash(chip=True),id='rinse')])
        self.record=f.t.runner.record
        self.path=bundle.location(self.record,f.rid)
        self.rid=f.rid
        self.side=f.folder/'dispense-000004.json'
        self.original=self.record.read(self.rid)
        self.commands=tuple(f.t.commands)

    def intact(self):
        self.assertEqual(self.record.read(self.rid),self.original)
        self.assertEqual(self.original['archiveState'],'complete')
        self.assertEqual(self.commands,tuple(self.case.t.commands))
        self.assertFalse(self.record.marker.exists())

    def index(self):
        with ZipFile(self.path) as z:
            self.assertIsNone(z.testzip())
            self.assertEqual(json.loads(z.read('run.json')),self.original)
            return json.loads(z.read('index.json'))

    def test_all_successful_and_resolved_windows(self):
        self.execute()
        self.assertTrue(self.case.status['diagnosticsReady'])
        idx=self.index()
        self.assertTrue(idx['completeCapture'])
        self.assertEqual(idx['expectedDispenses'],5)
        self.assertEqual(idx['capturedDispenses'],5)
        self.assertEqual([item['reviewLevel'] for item in idx['dispenses']],[0,1,2,0,0])
        with ZipFile(self.path) as z:
            for i,d in zip(idx['dispenses'],self.case.docs):
                self.assertEqual(d,json.loads(z.read(i['file'])))
        self.intact()

    def test_mismatched_step_cannot_count(self):
        self.execute()
        d=json.loads(self.side.read_bytes())
        d['stepId']+='-wrong'
        d.pop('sha256')
        d['sha256']=sha256(encoded(d)).hexdigest()
        self.side.write_bytes(encoded(d))
        self.assertFalse(bundle.publish(self.record,self.rid))
        idx=self.index()
        self.assertFalse(idx['completeCapture'])
        self.assertEqual(idx['invalidFiles'],[self.side.name])
        self.intact()

    def test_missing_stroke_cannot_count(self):
        self.execute()
        self.side.unlink()
        self.assertFalse(bundle.publish(self.record,self.rid))
        self.assertFalse(self.index()['completeCapture'])
        self.intact()

    def test_disk_full_and_failed_republish_keep_prior_zip(self):
        self.execute()
        raw=self.path.read_bytes()
        with patch('bundle077.os.replace',side_effect=OSError('disk full')):
            self.assertFalse(bundle.publish(self.record,self.rid))
        self.assertEqual(self.path.read_bytes(),raw)
        self.assertEqual(list(self.side.parent.glob('*.part')),[])
        self.intact()

    def test_first_zip_unwritable_no_loss_of_raw_or_effect_on_completion(self):
        with patch('bundle077._write',side_effect=OSError('blocked')):
            self.execute()
        self.assertFalse(self.case.status['diagnosticsReady'])
        self.assertFalse(self.path.exists())
        self.assertTrue(self.side.exists())
        self.assertEqual(guide.folder(self.record,self.rid),self.path)
        self.assertIsNone(guide.folder(self.record,'../history'))
        self.intact()
