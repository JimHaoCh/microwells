"""Real Tk callbacks, temporary settings and in-memory RTU devices only."""
from unittest import TestCase

import test_ui036


class PositionControl(TestCase):
    setUp = test_ui036.OperatorTest.setUp
    tearDown = test_ui036.OperatorTest.tearDown
    wait = test_ui036.OperatorTest.wait
    commands = test_ui036.OperatorTest.commands

    def prepare(self, position=34):
        self.rig.words["COM4"].update({3: position, 4: position, 7: 1})
        p = self.panel
        p.set_pos.invoke()
        p.amount.set("125")
        self.assertTrue(p.go_pos.instate(("disabled",)))
        p.verify.invoke()
        self.wait()
        self.assertEqual(p.check.position, position)
        self.assertFalse(self.commands)
        self.assertTrue(p.go_pos.winfo_ismapped())
        self.assertFalse(p.draw.winfo_ismapped() or p.push.winfo_ismapped())
        self.assertTrue(p.draw.instate(("disabled",)) and p.push.instate(("disabled",)))
        return p

    def test_vendor_positions_derive_direction_and_delta(self):
        p = self.prepare()
        for before, goal, verb, delta in [(34,125,"抽液",91), (125,250,"抽液",125), (250,0,"排液",250)]:
            p.amount.set(str(goal))
            self.assertTrue(p.go_pos.instate(("!disabled",)), p.preview["text"])
            description = f"{verb} {delta} µL"
            change = f"{before} → {goal} µL"
            self.assertIn(description, p.preview["text"])
            self.assertIn(change, p.preview["text"])
            p.go_pos.invoke()
            self.assertTrue(p.set_pos.instate(("disabled",)))
            self.assertIn(description, self.ask.call_args.args[1])
            self.assertIn(change, self.ask.call_args.args[1])
            self.wait()
            self.assertEqual(p.check.position, goal)
            self.assertTrue(p.go_pos.instate(("disabled",)))
        self.assertEqual(self.commands, [("COM4",4,125), ("COM4",4,250), ("COM4",4,0)])

    def test_bad_target_or_equal_target_never_writes(self):
        self.panel.config["usableCapacityUl"] = 180.5
        p = self.prepare()
        for raw in ("", " ", "-1", "0.2", "34", "034", "181", "250", "251", "9999", "1e2"):
            p.amount.set(raw)
            self.assertTrue(p.go_pos.instate(("disabled",)), raw)
            p.go_pos.invoke()
        p.amount.set("180")
        self.assertTrue(p.go_pos.instate(("!disabled",)))
        self.ask.return_value = False
        p.go_pos.invoke()
        self.assertFalse(self.commands)
        self.assertEqual(self.ask.call_count, 1)

    def test_change_must_not_reinterpret_existing_values(self):
        p = self.prepare(0)
        p.set_pos.invoke()
        self.assertFalse(p.amount.get())
        self.assertTrue(p.go_pos.instate(("disabled",)))
        p.amount.set("100")
        self.assertTrue(p.draw.instate(("!disabled",)))
        p.set_pos.invoke()
        self.assertFalse(p.amount.get())
        self.assertTrue(p.go_pos.instate(("disabled",)))
        p.amount.set("125")
        p.dial.choose(2)
        self.root.update()
        self.assertTrue(p.go_pos.instate(("disabled",)))
        p.clear_preview.invoke()
        self.root.update()
        self.assertTrue(p.go_pos.instate(("!disabled",)))
        self.assertFalse(self.commands)

    def test_stale_snapshot_does_not_write(self):
        p = self.prepare()
        self.rig.words["COM4"].update({3: 40, 4: 40})
        p.go_pos.invoke()
        self.wait()
        self.assertIsNone(p.check)
        self.assertFalse(self.commands)

    def test_pending_stop_or_unmatched_target_blocks_absolute_mode(self):
        p = self.prepare()
        self.rig.words["COM4"][4] = 100
        p.go_pos.invoke()
        self.wait()
        self.assertIsNone(p.check)
        self.assertFalse(self.commands)
        p.pump_pending.write_text("{}",encoding="ascii")
        p.sync()
        self.assertTrue(p.set_pos.instate(("disabled",)))
        self.assertTrue(p.go_pos.instate(("disabled",)))

    def test_english_target_zero_and_higher_rate(self):
        self.app.set_lang("en")
        self.root.update()
        self.panel = self.app.page
        p = self.prepare()
        p.amount.set("0")
        p.rate.current(1)
        self.assertIn("Dispense 34 µL", p.preview["text"])
        p.go_pos.invoke()
        self.wait()
        self.assertIn("120 µL/min", self.ask.call_args.args[1])
        self.assertEqual(self.commands, [("COM4",7,2), ("COM4",4,0)])
        self.assertEqual(p.check.position, 0)
