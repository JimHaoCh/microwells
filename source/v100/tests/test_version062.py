"""Release-level behaviour of chip exchange, restart and persisted diagnostics."""
import unittest
import json
from desktop import VERSION, monitor
import executor
import test_exchange061 as exchange
import test_motion061 as motion

class Release(unittest.TestCase):
    def _current(self, method, version=VERSION):
        t=exchange.ChipExchange(method)
        self.addCleanup(t.doCleanups)
        t.setUp()
        self.addCleanup(t.tearDown)
        t.runner.app_version=version
        getattr(t,method)()
        records=list((t.root/'runs').glob('*.snapshot.json'))
        self.assertEqual(len(records),1)
        self.assertEqual(json.loads(records[0].read_bytes())['appVersion'],version)

    def test_chip_exchange_still_uses_two_separate_transfers(self):
        self._current('test_complete_transfers_and_timed_hold')

    def test_bypass_wash_is_unchanged(self):
        self._current('test_direct_waste_not_changed')

    def test_new_run_restart_at_verified_boundary(self):
        self._current('test_restart_after_rinse_confirmed_boundary')

    def test_new_run_restart_requires_complete_post_stop_proof(self):
        self._current('test_resume_denied_if_post_stop_unverified')

    def test_069_restart_at_verified_boundary(self):
        self._current('test_restart_after_rinse_confirmed_boundary', version='0.6.9')

    def test_069_restart_requires_complete_post_stop_proof(self):
        self._current('test_resume_denied_if_post_stop_unverified', version='0.6.9')

    def test_068_restart_at_verified_boundary(self):
        self._current('test_restart_after_rinse_confirmed_boundary', version='0.6.8')

    def test_068_restart_requires_complete_post_stop_proof(self):
        self._current('test_resume_denied_if_post_stop_unverified', version='0.6.8')

    def test_067_restart_at_verified_boundary(self):
        self._current('test_restart_after_rinse_confirmed_boundary', version='0.6.7')

    def test_067_restart_requires_complete_post_stop_proof(self):
        self._current('test_resume_denied_if_post_stop_unverified', version='0.6.7')

    def test_066_restart_at_verified_boundary(self):
        self._current('test_restart_after_rinse_confirmed_boundary', version='0.6.6')

    def test_066_restart_requires_complete_post_stop_proof(self):
        self._current('test_resume_denied_if_post_stop_unverified', version='0.6.6')

    def test_065_restart_at_verified_boundary(self):
        self._current('test_restart_after_rinse_confirmed_boundary', version='0.6.5')

    def test_065_restart_requires_complete_post_stop_proof(self):
        self._current('test_resume_denied_if_post_stop_unverified', version='0.6.5')

    def test_064_restart_at_verified_boundary(self):
        self._current('test_restart_after_rinse_confirmed_boundary', version='0.6.4')

    def test_064_restart_requires_complete_post_stop_proof(self):
        self._current('test_resume_denied_if_post_stop_unverified', version='0.6.4')

    def test_063_restart_at_verified_boundary(self):
        self._current('test_restart_after_rinse_confirmed_boundary', version='0.6.3')

    def test_063_restart_requires_complete_post_stop_proof(self):
        self._current('test_resume_denied_if_post_stop_unverified', version='0.6.3')

    def test_062_restart_at_verified_boundary(self):
        self._current('test_restart_after_rinse_confirmed_boundary', version='0.6.2')

    def test_062_restart_requires_complete_post_stop_proof(self):
        self._current('test_resume_denied_if_post_stop_unverified', version='0.6.2')

    def _reload(self, fault, reason):
        case=motion.Endpoint()
        self.addCleanup(case.doCleanups)
        case.setUp()
        t=case.t
        t.runner.app_version=VERSION
        status=case.run_case(fault=fault,next_read=lambda port,reg,reply:b'' if port=='COM4' else reply)
        self.assertEqual(status["pumpEndpointCheck"]["reason"],reason)
        count=len(t.rig.frames)
        restored=executor.Runner(storage=t.root,app_version=VERSION)
        self.addCleanup(restored.shutdown)
        state=restored.snapshot()
        self.assertTrue(state['recoveryRequired'])
        self.assertEqual(state['strokeIndex'],1)
        self.assertEqual(state['pumpEndpointCheck'],status['pumpEndpointCheck'])
        self.assertEqual(monitor._endpoint_reason(state),reason)
        self.assertEqual(len(t.rig.frames),count)

    def test_119_stopped_timeout_distinguishable_after_restart(self):
        self._reload("stuck","stalled_short")

    def test_119_silence_distinguishable_after_restart(self):
        self._reload("silent","recheck_failed")
