"""Tcl widget contract tests. No COM port, plug-and-play scan or native display."""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import Mock, patch

from desktop import application, model, welcome060, naming060
import test_headless050 as view_fixture


class FocusedEntry(TestCase):
    setUp=view_fixture.HardwareViews.setUp
    tearDown=view_fixture.HardwareViews.tearDown

    def create(self,lang="zh"):
        self.app=app=application.Application(self.widgets.root,self.root_dir,self.runner)
        if lang=="en":
            app.set_lang(lang)
        return app

    def visible(self):
        result={}
        def visit(parent):
            for child in parent.winfo_children():
                if not child.winfo_manager():
                    continue
                text=self.widgets.options[str(child)].get("-text")
                if text:
                    result[str(text)]=child
                visit(child)
        visit(self.app.inner)
        return result

    def hardware(self,**changes):
        app=self.app
        hw=app.project["hardware"]
        hw["pump"]["port"]="COM4"
        hw["valve"]["port"]="COM5"
        app.reading060=dict(dict(port=1,valve_target=1,position=0,target=0,alarm=0,time="14:12:13",
                                 moving=False,pending=False,can_reset=True),**changes)
        app.refresh()

    def test_no_blank_metrics_or_actions_before_assignment(self):
        a=self.create()
        view=self.visible()
        self.assertIn("準備 1 / 2",view)
        self.assertIn("機台狀態確認",view)
        self.assertIn("連線設定",view)
        self.assertNotIn("上次操作"," ".join(view))
        self.assertNotIn("柱塞位置",view)
        self.assertNotIn("重新檢查",view)
        self.assertNotIn("繼續執行",view)
        self.assertTrue(a.home_button060.instate(("disabled",)))
        self.assertTrue(a.continue_button060.instate(("disabled",)))
        with patch.object(a,"go") as navigate:
            view["連線設定"].invoke()
            navigate.assert_called_once_with("setup")

    def test_read_only_disclosure_preserves_ready_values(self):
        a=self.create()
        self.hardware()
        normal=self.visible()
        self.assertIn("回報停止",normal)
        self.assertIn("0 µL",normal)
        self.assertIn("P1",normal)
        self.assertIn("繼續執行",normal)
        self.assertIn("強制復位並排空液體（建議）",normal)
        self.assertNotIn("COM4"," ".join(normal))
        self.assertNotIn("通訊診斷",normal)
        self.assertNotIn("柱泵單接測試",normal)
        old=deepcopy((a.project,a.reading060))
        with patch.object(a,"io",side_effect=AssertionError("Unexpected command")):
            normal["＋  連線與進階工具"].invoke()
            expanded=self.visible()
            for token in ("COM4","COM5","柱泵單接測試","進階復原","通訊診斷","柱塞目標"):
                self.assertIn(token," ".join(expanded))
            expanded["−  收合進階工具"].invoke()
        self.assertEqual(set(self.visible()),set(normal))
        self.assertEqual((a.project,a.reading060),old)

    def test_connected_gate_offers_only_read_before_decisions(self):
        a=self.create("en")
        self.hardware()
        a.reading060=None
        a.read060=Mock()
        a.refresh()
        view=self.visible()
        self.assertIn("Setup 1 / 2",view)
        self.assertIn("Read devices",view)
        self.assertNotIn("Continue",view)
        self.assertNotIn("Drain & home (recommended)",view)
        view["Read devices"].invoke()
        a.read060.assert_called_once_with()

    def test_alarm_and_motion_always_precede_actions(self):
        a=self.create()
        self.hardware(alarm=2,moving=True)
        text=" ".join(self.visible())
        for message in ("設備回報運動中或有警報","警報 2","運動中","重新檢查"):
            self.assertIn(message,text)
        self.assertNotIn("繼續執行",text)
        self.assertTrue(a.continue_button060.instate(("disabled",)))
        self.assertTrue(a.home_button060.instate(("disabled",)))

    def test_mismatch_remains_visible_with_confirmation_preserved(self):
        a=self.create()
        self.hardware(position=119,target=120)
        text=" ".join(self.visible())
        for message in ("位置與目標不符","未確認的抽排量不會自動補打","119 µL","目標 120 µL"):
            self.assertIn(message,text)
        self.assertTrue(a.continue_button060.instate(("disabled",)))
        with patch.object(welcome060,"ask_motion",return_value=False) as ask:
            a.home_button060.invoke()
            ask.assert_called_once_with(a,False)

    def test_unverified_reset_action_always_visible(self):
        a=self.create("en")
        self.hardware(port=0,station_lock=True,can_reset=False)
        view=self.visible()
        self.assertIn("Review reset outcome",view)
        self.assertIn("Home position. No draining.",view)
        self.assertNotIn("Continue",view)
        self.assertIn("Previous reset unverified"," ".join(view))
        self.assertTrue(a.home_button060.instate(("disabled",)))

    def test_prior_interruption_keeps_handover_and_recovery_above_details(self):
        a=self.create()
        a.status.update(recoveryRequired=True,interruptedMotion="dispense",interruptedPort=1,
                        pumpPositionUl=26844,pumpTargetUl=0,pumpMotion=1)
        a.data["handover060"]=dict(exit="active",operator="Sam",name="ABC")
        self.hardware(pending=True,can_reset=False)
        view=self.visible()
        text=" ".join(view)
        for msg in ("未結案","Sam","ABC","原始值 26844","檢查與復原","P1","排液"):
            self.assertIn(msg,text)
        self.assertNotIn("26844 µL",text)
        self.assertNotIn("繼續執行",view)

    def names(self):
        a=self.app
        a.finish_names060=Mock()
        a.page060("names","names")
        return a.page

    def test_default_map_uses_no_edit_grid_and_operator_is_required(self):
        a=self.create()
        p=self.names()
        self.assertIsInstance(p,naming060.Naming)
        view=self.visible()
        self.assertIn("準備 2 / 2",view)
        self.assertIn("✓ 使用預設",view)
        self.assertIn("P8 固定為廢液孔。",view)
        self.assertEqual(p.dial.names,{v["id"]:v["name"] for v in model.default_project("zh")["ports"]})
        self.assertFalse(p.assignments.winfo_manager())
        self.assertFalse(p.preview.winfo_manager())
        self.assertNotIn("顯示名稱",view)
        p.submit.invoke()
        self.assertIn("操作者",p.feedback["text"])
        a.finish_names060.assert_not_called()
        p.operator.set("亞莉")
        p.submit.invoke()
        a.finish_names060.assert_called_once_with(model.default_project("zh")["ports"],"亞莉")

    def test_custom_cache_language_and_reserved_port(self):
        a=self.create()
        project=deepcopy(a.project)
        p=self.names()
        p.operator.set("Alice")
        p.custom.invoke()
        self.assertIn("顯示名稱",self.visible())
        self.assertTrue(p.dial.editable)
        self.assertEqual(p.functions[8]["state"],"disabled")
        p.names[3].set("Buffer")
        p.functions[3].set("清洗")
        p.defaults.invoke()
        self.assertNotIn("顯示名稱",self.visible())
        p.custom.invoke()
        self.assertEqual(p.names[3].get(),"Buffer")
        # The recorder has no native event queue, so emulate the Destroy
        # callback before the language switch as Tk would do.
        p.detach()
        a.set_lang("en")
        p=a.page
        self.assertIn("Display name",self.visible())
        self.assertEqual(p.functions[3].get(),"Wash")
        self.assertEqual(p.names[3].get(),"Buffer")
        self.assertEqual(p.operator.get(),"Alice")
        self.assertEqual(a.project,project)
        p.submit.invoke()
        self.assertEqual(a.finish_names060.call_args.args[0][2],dict(id=3,role="wash",name="Buffer"))

    def test_retained_assignment_visible_before_customization(self):
        a=self.create("en")
        a.keep060=True
        a.project["ports"][2].update(name="Buffer",role="wash")
        p=self.names()
        self.assertFalse(p.assignments.winfo_manager())
        self.assertIn("Buffer",self.visible())
        self.assertIn("Wash",self.visible())
        p.custom.invoke()
        self.assertTrue(p.assignments.winfo_manager())
        self.assertFalse(p.preview.winfo_manager())
        self.assertEqual(p.names[3].get(),"Buffer")
        self.assertEqual(p.functions[3].get(),"Wash")

    def test_resume_preview_is_immutable_and_uses_original_order(self):
        a=self.create()
        a.resume060=True
        a.project["ports"].reverse()
        original=deepcopy(a.project["ports"])
        p=self.names()
        self.assertIn("續跑 · 已保留原孔位",self.visible())
        self.assertNotIn("自行命名",self.visible())
        p.change(True)
        p.change(False)
        self.assertFalse(p.dial.editable)
        self.assertFalse(p.assignments.winfo_manager())
        self.assertTrue(p.preview.winfo_manager())
        p.operator.set("小林")
        p.submit.invoke()
        a.finish_names060.assert_called_once_with(original,"小林")
        p.names[1].set("other")
        p.submit.invoke()
        self.assertEqual(a.finish_names060.call_count,1)
        self.assertIn("原孔位",p.feedback["text"])

    def test_previous_late_motion_alert_stays_above_the_fold(self):
        a=self.create()
        a.status.update(recoveryRequired=True,postStopReadback=dict(samples=2,pumpMotion=0,reportedStopped=True),
                        postStopReview=dict(last=dict(motion=1)))
        a.refresh()
        view=" ".join(self.visible())
        self.assertIn("上次紀錄  ·  STOP 後末筆仍回報運動，請立即檢查。",view)
        self.assertNotIn("回報停止",view)
        a.status["postStopReview"]["last"]["motion"]=65535
        a.refresh()
        self.assertIn("運動值無法辨識"," ".join(self.visible()))

    def test_connection_settings_directly_reachable_when_required_by_warning(self):
        a=self.create()
        a.problem060="請至連線設定核實 P8 廢液指派。"
        self.hardware(can_reset=False)
        self.assertIn("連線設定",self.visible())
        self.assertIn(a.problem060,self.visible())

    def test_english_setup_has_a_visible_connection_and_next_destination(self):
        a=self.create("en")
        gate=self.visible()
        for tag in ("Setup 1 / 2","Machine check","Next  Ports & operator  ›","Connections"):
            self.assertIn(tag,gate)
        self.assertEqual(gate["Connections"]["style"],"Primary.TButton")
        self.assertNotIn("Read devices",gate)
        with patch.object(a,"go") as navigate:
            gate["Connections"].invoke()
            navigate.assert_called_once_with("setup")
        self.names()
        for tag in ("Setup 2 / 2","Ports & operator","Next  Editor  ›"):
            self.assertIn(tag,self.visible())

    def test_setup_destination_reflows_for_large_measured_text(self):
        badge,title,destination=Mock(),Mock(),Mock()
        badge.winfo_reqwidth.return_value=172
        title.winfo_reqwidth.return_value=368
        destination.winfo_reqwidth.return_value=315
        welcome060._fit_heading(820,badge,title,destination)
        self.assertEqual(destination.grid_configure.call_args.kwargs["row"],1)
        welcome060._fit_heading(1000,badge,title,destination)
        self.assertEqual(destination.grid_configure.call_args.kwargs["row"],0)
